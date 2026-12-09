"""Single-process FIFO scheduler. Subscription tokens are bearer capabilities."""

from __future__ import annotations
import os
import math
import logging
import time
import random
import secrets
import threading
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import timezone
from email.utils import parsedate_to_datetime


log = logging.getLogger("gems.upstream")
DIAGNOSTIC_HEADERS = ("server", "cf-mitigated", "cf-ray", "retry-after", "content-type")
RATE_WINDOW = 60  # seconds covered by the rolling request count in warnings


def describe(response):
    """One line about a refused response: status, the headers that tell a Cloudflare
    challenge from a rate limit or an origin refusal, and a body excerpt (after Reithan's #14)."""
    parts = [str(response.status_code)]
    headers = getattr(response, "headers", None) or {}
    for name in DIAGNOSTIC_HEADERS:
        value = headers.get(name) if hasattr(headers, "get") else None
        if isinstance(value, str) and value:
            parts.append(f"{name}={value}")
    text = getattr(response, "text", "")
    if isinstance(text, str) and text:
        parts.append(f"body={' '.join(text[:200].split())!r}")
    return " ".join(parts)


def setting(name, default, minimum=1):
    return max(minimum, int(os.getenv("GEMS_" + name, default)))


class Busy(Exception):
    pass


class Blocked(RuntimeError):
    """The source (or Cloudflare in front of it) is refusing requests; we are cooling down."""


@dataclass(eq=False)
class Job:
    key: tuple
    created: float = field(default_factory=time.monotonic)
    state: str = "queued"
    completed: int = 0
    total: int = 0  # pages this search expects to fetch; shrinks as sorts run out
    deadline: float = 0
    ended: float = 0
    subscribers: int = 0
    result: dict | None = None
    error: str = ""
    done: threading.Event = field(default_factory=threading.Event)


class Scheduler:
    def __init__(self, run):
        self.run = run
        self.lock = threading.RLock()
        self.queue = deque()
        self.by_key = {}
        self.tokens = {}
        self.active = 0
        self.counts = Counter()
        self.capacity = setting("QUEUE_CAPACITY", 16)
        self.workers = setting("ACTIVE_SEARCHES", 1)
        self.queue_ttl = setting("QUEUE_TTL", 300)
        self.status_ttl = setting("STATUS_TTL", 120)
        self.budget = setting("JOB_TIMEOUT", 240)

    def finish(self, job, state):
        job.ended = time.monotonic()
        job.state = state
        self.by_key.pop(job.key, None)
        job.done.set()

    def clean(self):
        now = time.monotonic()
        for job in list(self.queue):
            if now - job.created >= self.queue_ttl:
                self.queue.remove(job)
                self.finish(job, "expired")
        for token, (job, _) in list(self.tokens.items()):
            if job.ended and now - job.ended >= self.status_ttl:
                del self.tokens[token]

    def submit(self, key, sort):
        with self.lock:
            self.clean()
            job = self.by_key.get(key)
            if len(self.tokens) >= setting("MAX_SUBSCRIPTIONS", 1024):
                raise Busy
            if job:
                self.counts["coalesced"] += 1
            else:
                if len(self.queue) >= self.capacity:
                    raise Busy
                job = self.by_key[key] = Job(key)
                self.queue.append(job)
            token = secrets.token_urlsafe(30)
            self.tokens[token] = job, sort
            job.subscribers += 1
            if self.active < self.workers and self.queue:
                self.active += 1
                threading.Thread(target=self.worker, daemon=True).start()
            return token, job

    def worker(self):
        while True:
            with self.lock:
                self.clean()
                if not self.queue:
                    self.active -= 1
                    return
                job = self.queue.popleft()
                job.state = "running"
                job.deadline = time.monotonic() + self.budget
            try:
                job.result = self.run(job)
                state = "completed"
            except Exception as exc:
                job.error = str(exc)
                state = "failed"
            with self.lock:
                if state == "failed":
                    self.counts["failures"] += 1
                self.finish(job, state)

    def detach(self, token):
        with self.lock:
            sub = self.tokens.pop(token, None)
            if sub:
                job, _ = sub
                job.subscribers -= 1
                if job.state == "queued" and not job.subscribers:
                    self.queue.remove(job)
                    self.finish(job, "cancelled")
            return bool(sub)


class UpstreamGate:
    """Every upstream request goes through here: a concurrency limit, a minimum
    gap between request starts, and a shared pause after throttling or a block."""

    def __init__(self, label="Upstream"):
        self.label = label  # the source's name in messages and logs
        self.slots = threading.BoundedSemaphore(setting("UPSTREAM_WORKERS", 8))
        self.lock = threading.Lock()
        self.until = self.next_start = 0
        self.events = 0
        self.retries = setting("RETRIES", 2, 0)
        # At most one request start per interval across all searches.
        self.interval = setting("UPSTREAM_INTERVAL_MS", 500, 0) / 1000
        # A block (403 or a Cloudflare challenge) pauses all upstream traffic,
        # doubling on consecutive blocks until a request succeeds again.
        self.ban_base = setting("BAN_COOLDOWN", 900)
        self.ban_max = setting("BAN_COOLDOWN_MAX", 14400)
        self.bans = 0
        self.started = deque()  # request start times within RATE_WINDOW

    def recent(self):
        """Requests started in the last RATE_WINDOW seconds (call with the lock held)."""
        cutoff = time.monotonic() - RATE_WINDOW
        while self.started and self.started[0] < cutoff:
            self.started.popleft()
        return len(self.started)

    def cooldown(self):
        """Seconds until upstream requests may start again after a pause."""
        with self.lock:
            return max(0.0, self.until - time.monotonic())

    def blocked(self, wait):
        minutes = max(1, math.ceil(wait / 60))
        return Blocked(
            f"{self.label} is limiting our requests. Searches resume in about {minutes} min."
        )

    def is_block(self, response):
        mitigated = getattr(response, "headers", {}).get("cf-mitigated")
        return response.status_code == 403 or (
            isinstance(mitigated, str) and bool(mitigated)
        )

    def retry_delay(self, header, attempt):
        try:
            delay = float(header)
            if not math.isfinite(delay):
                raise ValueError
            return max(0, delay)
        except (TypeError, ValueError):
            try:
                date = parsedate_to_datetime(header)
                return max(
                    0,
                    date.replace(tzinfo=date.tzinfo or timezone.utc).timestamp()
                    - time.time(),
                )
            except (TypeError, ValueError, OverflowError):
                return min(setting("BACKOFF_MAX", 30), 2**attempt + random.random())

    def request(self, send, deadline):
        for attempt in range(self.retries + 1):
            with self.slots:
                while True:
                    now = time.monotonic()
                    with self.lock:
                        delay = max(self.until, self.next_start) - now
                        if now + max(0, delay) >= deadline:
                            if self.until > now:
                                raise self.blocked(self.until - now)
                            raise TimeoutError(
                                "Search time budget exhausted. Try again later."
                            )
                        if delay <= 0:
                            self.next_start = now + self.interval
                            self.started.append(now)
                            break
                    time.sleep(min(delay, 1))
                response = send(deadline - now)
                if self.is_block(response):
                    with self.lock:
                        pause = min(self.ban_max, self.ban_base * 2**self.bans)
                        self.bans += 1
                        self.until = max(self.until, time.monotonic() + pause)
                        self.events += 1
                        recent = self.recent()
                    log.warning(
                        "%s blocked a request: %s [%d requests in last %ds]; "
                        "pausing all %s requests for %ds (block #%d in a row)",
                        self.label, describe(response), recent, RATE_WINDOW, self.label, pause, self.bans)
                    raise self.blocked(pause)
                if response.status_code != 429:
                    if response.status_code >= 400:
                        with self.lock:
                            recent = self.recent()
                        log.warning("%s request failed: %s [%d requests in last %ds]",
                                    self.label, describe(response), recent, RATE_WINDOW)
                    response.raise_for_status()
                    with self.lock:
                        self.bans = 0
                    return response
                pause = self.retry_delay(response.headers.get("Retry-After"), attempt)
                with self.lock:
                    self.until = max(self.until, time.monotonic() + pause)
                    self.events += 1
                    recent = self.recent()
                log.warning("%s rate limited a request: %s [%d requests in last %ds]; "
                            "pausing %.1fs", self.label, describe(response), recent, RATE_WINDOW, pause)
        raise RuntimeError(f"{self.label} is rate limiting searches. Please retry later.")

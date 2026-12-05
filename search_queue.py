"""Single-process FIFO scheduler. Subscription tokens are bearer capabilities."""

from __future__ import annotations
import os
import math
import time
import random
import secrets
import threading
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import timezone
from email.utils import parsedate_to_datetime


def setting(name, default, minimum=1):
    return max(minimum, int(os.getenv("GEMS_" + name, default)))


class Busy(Exception):
    pass


@dataclass(eq=False)
class Job:
    key: tuple
    created: float = field(default_factory=time.monotonic)
    state: str = "queued"
    completed: int = 0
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
    def __init__(self):
        self.slots = threading.BoundedSemaphore(setting("UPSTREAM_WORKERS", 8))
        self.lock = threading.Lock()
        self.until = self.next_start = 0
        self.events = 0
        self.retries = setting("RETRIES", 2, 0)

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
                            raise TimeoutError(
                                "Search time budget exhausted. Try again later."
                            )
                        if delay <= 0:
                            if now < self.until + 2:
                                self.next_start = now + 0.15
                            break
                    time.sleep(min(delay, 1))
                response = send(deadline - now)
                if response.status_code != 429:
                    response.raise_for_status()
                    return response
                pause = self.retry_delay(response.headers.get("Retry-After"), attempt)
                with self.lock:
                    self.until = max(self.until, time.monotonic() + pause)
                    self.events += 1
        raise RuntimeError("Chub is rate limiting searches. Please retry later.")

import logging
import threading
import time
from collections import Counter

import pytest
from conftest import FakeResponse

import app

NODES = [{'name': 'one', 'fullPath': 'a/one', 'n_favorites': 10, 'nChats': 50, 'nMessages': 1000,
          'starCount': 60, 'topics': ['x']}]
N_SORTS = len(app.SORT_STRATEGIES)


def recording_get(response):
    """Fake requests.get that records (sort, page) for every call."""
    calls = []
    lock = threading.Lock()

    def fake_get(url, params=None, **kwargs):
        with lock:
            calls.append((params['sort'], int(params['page'])))
        return response
    return fake_get, calls


def query(client, **params):
    params.setdefault('query', 'q')
    return client.get('/api/query', query_string=params)


def pages_per_sort(calls):
    return Counter(sort for sort, _ in calls)


@pytest.mark.parametrize('count, expected_pages', [
    (250, 2),                                     # ceil(250 / 200)
    (app.API_PER_PAGE, 1),                         # exactly one full page
    (0, 1),                                        # nothing matches: page 1 only
    (None, app.PAGES_PER_SORT),                    # Chub didn't say: fetch everything
    ('582', app.PAGES_PER_SORT),                   # malformed: fetch everything
    (10 ** 6, app.PAGES_PER_SORT),                 # huge: capped
])
def test_pages_follow_match_count(client, monkeypatch, count, expected_pages):
    fake_get, calls = recording_get(FakeResponse(200, NODES, count=count))
    monkeypatch.setattr(app.requests, 'get', fake_get)
    r = query(client)
    assert r.status_code == 200
    assert len(calls) == N_SORTS * expected_pages
    assert pages_per_sort(calls) == {s: expected_pages for s in app.SORT_STRATEGIES}
    assert sorted({pg for _, pg in calls}) == list(range(1, expected_pages + 1))
    assert len(app._search_cache) == 1


def test_count_250_sends_12_calls_not_72(client, monkeypatch):
    fake_get, calls = recording_get(FakeResponse(200, NODES, count=250))
    monkeypatch.setattr(app.requests, 'get', fake_get)
    assert query(client).status_code == 200
    assert len(calls) == 12


def test_failed_page_one_falls_back_to_all_pages_for_that_sort(client, monkeypatch):
    failing_sort = app.SORT_STRATEGIES[0]
    calls = []

    def fake_get(url, params=None, **kwargs):
        calls.append((params['sort'], int(params['page'])))
        if params['sort'] == failing_sort and params['page'] == '1':
            return FakeResponse(500)
        return FakeResponse(200, NODES, count=250)
    monkeypatch.setattr(app.requests, 'get', fake_get)
    r = query(client)
    assert r.status_code == 200
    per_sort = pages_per_sort(calls)
    assert per_sort[failing_sort] == app.PAGES_PER_SORT
    assert all(per_sort[s] == 2 for s in app.SORT_STRATEGIES[1:])
    assert app._search_cache == {}  # partial result (#9)


def test_concurrent_chub_requests_never_exceed_cap(client, monkeypatch):
    lock = threading.Lock()
    state = {'now': 0, 'max': 0}

    def fake_get(*args, **kwargs):
        with lock:
            state['now'] += 1
            state['max'] = max(state['max'], state['now'])
        time.sleep(0.01)
        with lock:
            state['now'] -= 1
        return FakeResponse(200, NODES)  # no count: all 72 pages
    monkeypatch.setattr(app.requests, 'get', fake_get)
    assert app.SEARCH_FETCH_WORKERS > app.CHUB_MAX_CONCURRENT_REQUESTS
    assert query(client).status_code == 200
    assert state['max'] == app.CHUB_MAX_CONCURRENT_REQUESTS


def test_showcase_shares_the_cap(monkeypatch):
    lock = threading.Lock()
    state = {'now': 0, 'max': 0}

    def fake_get(*args, **kwargs):
        with lock:
            state['now'] += 1
            state['max'] = max(state['max'], state['now'])
        time.sleep(0.02)
        with lock:
            state['now'] -= 1
        return FakeResponse(200, NODES)
    monkeypatch.setattr(app.requests, 'get', fake_get)
    assert app.SHOWCASE_FETCH_WORKERS > app.CHUB_MAX_CONCURRENT_REQUESTS
    app.get_showcase_data()
    assert state['max'] == app.CHUB_MAX_CONCURRENT_REQUESTS


def test_non_200_warning_includes_rolling_count(client, monkeypatch, caplog):
    monkeypatch.setattr(app.requests, 'get', lambda *a, **k: FakeResponse(500))
    with caplog.at_level(logging.WARNING, logger=app.app.logger.name):
        query(client)
    msgs = [r.getMessage() for r in caplog.records if 'Chub fetch non-200' in r.getMessage()]
    assert msgs
    assert all(f'Chub requests in last {app.CHUB_RATE_WINDOW_SECONDS}s' in m for m in msgs)
    # page 1 of all sorts plus the fallback pages: every one is counted
    assert app._chub_recent_requests() == N_SORTS * app.PAGES_PER_SORT


def test_rolling_count_drops_old_requests(monkeypatch):
    app._chub_request_times.extend([time.monotonic() - app.CHUB_RATE_WINDOW_SECONDS - 1] * 3)
    app._chub_request_times.append(time.monotonic())
    assert app._chub_recent_requests() == 1


def test_block_logs_one_summary_warning(client, monkeypatch, caplog):
    monkeypatch.setattr(app.requests, 'get', lambda *a, **k: FakeResponse(403))
    with caplog.at_level(logging.WARNING, logger=app.app.logger.name):
        assert query(client, query='lizard').status_code == 502
    msgs = [r.getMessage() for r in caplog.records if 'Chub search blocked' in r.getMessage()]
    assert len(msgs) == 1
    assert "query='lizard'" in msgs[0] and 'status=403' in msgs[0]
    assert 'requests completed' in msgs[0] and 'in flight' in msgs[0]
    assert f'Chub requests in last {app.CHUB_RATE_WINDOW_SECONDS}s' in msgs[0]


def test_showcase_all_failed_logs_summary(monkeypatch, caplog):
    monkeypatch.setattr(app.requests, 'get', lambda *a, **k: FakeResponse(503))
    with caplog.at_level(logging.WARNING, logger=app.app.logger.name):
        app.get_showcase_data()
    msgs = [r.getMessage() for r in caplog.records if 'Showcase refresh: all' in r.getMessage()]
    assert len(msgs) == 1
    assert f'Chub requests in last {app.CHUB_RATE_WINDOW_SECONDS}s' in msgs[0]

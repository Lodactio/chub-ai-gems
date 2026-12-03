import logging
import time

import pytest
from conftest import FakeResponse

import app

TOTAL_JOBS = len(app.SORT_STRATEGIES) * app.PAGES_PER_SORT
CF_HEADERS = {'Server': 'cloudflare', 'CF-Mitigated': 'challenge', 'CF-RAY': 'abc123-SJC',
              'Content-Type': 'text/html; charset=UTF-8'}
CF_BODY = '<!DOCTYPE html>\n<html>  <title>Just a moment...</title>'


def counting_get(response, latency=0.02):
    """Fake requests.get that counts calls. The latency stands in for the network,
    so workers can't drain the whole queue before the first result is handled."""
    calls = []

    def fake_get(*args, **kwargs):
        calls.append(1)
        time.sleep(latency)
        return response
    return fake_get, calls


def query(client, **params):
    params.setdefault('query', 'q')
    return client.get('/api/query', query_string=params)


def test_non_200_warning_includes_cf_headers_and_body(client, monkeypatch, caplog):
    fake_get, _ = counting_get(FakeResponse(403, headers=CF_HEADERS, text=CF_BODY))
    monkeypatch.setattr(app.requests, 'get', fake_get)
    with caplog.at_level(logging.WARNING, logger=app.app.logger.name):
        query(client)
    msgs = [r.getMessage() for r in caplog.records if 'non-200' in r.getMessage()]
    assert msgs
    assert ': 403 ' in msgs[0]
    assert 'cf-mitigated=challenge' in msgs[0]
    assert 'cf-ray=abc123-SJC' in msgs[0]
    assert "body='<!DOCTYPE html> <html> <title>Just a moment...</title>'" in msgs[0]


def test_showcase_non_200_warning_includes_diagnostics(monkeypatch, caplog):
    monkeypatch.setattr(app.requests, 'get', lambda *a, **k: FakeResponse(403, headers=CF_HEADERS, text=CF_BODY))
    with caplog.at_level(logging.WARNING, logger=app.app.logger.name):
        app.get_showcase_data()
    msgs = [r.getMessage() for r in caplog.records if 'Showcase fetch non-200' in r.getMessage()]
    assert msgs and 'cf-mitigated=challenge' in msgs[0] and 'Just a moment' in msgs[0]


@pytest.mark.parametrize('status', [403, 429])
def test_block_stops_search_early_returns_502_and_caches_nothing(client, monkeypatch, status):
    fake_get, calls = counting_get(FakeResponse(status))
    monkeypatch.setattr(app.requests, 'get', fake_get)
    r = query(client)
    assert r.status_code == 502
    assert f'HTTP {status}' in r.get_json()['error']
    assert 'Retry-After' not in r.headers
    # in-flight fetches may finish, but queued ones are cancelled
    assert len(calls) <= 2 * app.SEARCH_FETCH_WORKERS < TOTAL_JOBS
    assert app._search_cache == {}


@pytest.mark.parametrize('status', [403, 429])
def test_block_passes_retry_after_through(client, monkeypatch, status):
    monkeypatch.setattr(app.requests, 'get', lambda *a, **k: FakeResponse(status, headers={'Retry-After': '30'}))
    r = query(client)
    assert r.status_code == 502
    assert r.headers['Retry-After'] == '30'


def test_block_after_some_successes_still_fails_fast(client, monkeypatch):
    def flaky(url, params=None, **kwargs):
        if params['page'] == '1':
            return FakeResponse(200, [{'name': 'one', 'fullPath': 'a/one'}])
        return FakeResponse(403)
    monkeypatch.setattr(app.requests, 'get', flaky)
    r = query(client)
    assert r.status_code == 502
    assert app._search_cache == {}


def test_all_500_is_not_treated_as_block(client, monkeypatch):
    fake_get, calls = counting_get(FakeResponse(500))
    monkeypatch.setattr(app.requests, 'get', fake_get)
    r = query(client)
    assert r.status_code == 502
    assert r.get_json()['error'] == 'Could not connect to Chub API.'
    assert len(calls) == TOTAL_JOBS
    assert app._search_cache == {}

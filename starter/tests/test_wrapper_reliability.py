"""Offline deadline and billing tests for /v1/validate."""
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from tests.helpers import assert_envelope
from wrapper import app as api

HEADERS = {"X-Org-Id": "demo", "X-Submission-Id": "retry-1"}
BODY = {"registration_number": "27BRKN2014PC481"}
DONE = {"state": "DONE", "entity": None}


def validate(wrapper):
    return wrapper.post("/v1/validate", headers=HEADERS, json=BODY)


def total(wrapper):
    return wrapper.get("/v1/billing", headers=HEADERS).json()["total"]


@pytest.fixture
def transport(wrapper, monkeypatch):
    # Keep the wrapper fixture's API client but replace the provider TestClient,
    # which ignores timeout settings. Advance virtual time only inside this module.
    class Clock:
        now = 0.0

        def __init__(self):
            self.calls = []
            self.delays = []

        async def pause(self, delay):
            self.delays.append(delay)
            self.now += delay

        def dispatch(self, request):
            self.calls.append(request)
            return self.handler(request)

    clock = Clock()
    monkeypatch.setattr(api, "_now", lambda: clock.now)
    monkeypatch.setattr(api, "_pause", clock.pause)
    with httpx.Client(transport=httpx.MockTransport(clock.dispatch)) as client:
        monkeypatch.setattr(api, "http", client)
        yield clock


def test_attempt_and_total_deadlines(wrapper, transport):
    def fail(request):
        transport.now += request.extensions["timeout"]["connect"]
        raise httpx.ConnectTimeout("no connection")

    transport.handler = fail
    assert_envelope(validate(wrapper), http_status=504, error_code="REGISTRY_TIMEOUT", billed=False)
    assert [r.extensions["timeout"]["connect"] for r in transport.calls] == [3.5, 3.5, 3.25]
    assert transport.delays == [0.25, 0.5]
    assert transport.now == 11
    assert total(wrapper) == "0.00"


@pytest.mark.parametrize("error", [httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ConnectError])
def test_retry_once_then_replay(wrapper, transport, error):
    delivered = []

    def recover(request):
        if len(transport.calls) == 1:
            raise error("before sending")
        delivered.append(request)
        return httpx.Response(200, json=DONE)

    transport.handler = recover
    assert_envelope(validate(wrapper), http_status=200, error_code="NO_MATCH", billed=True)
    assert_envelope(validate(wrapper), http_status=200, error_code="NO_MATCH", billed=False, replayed=True)
    assert len(transport.calls) == 2
    assert len({r.headers["X-Call-Id"] for r in transport.calls}) == 2
    assert len(delivered) == 1
    assert total(wrapper) == "6.00"


def test_connection_exhaustion(wrapper, transport):
    def fail(request):
        raise httpx.ConnectError("offline")

    transport.handler = fail
    assert_envelope(validate(wrapper), http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    assert len(transport.calls) == 3
    assert total(wrapper) == "0.00"


@pytest.mark.parametrize("status,payload,expected,code", [
    (429, {}, 429, "REGISTRY_THROTTLED"),
    (200, {"state": "FAILED", "code": "E388"}, 429, "REGISTRY_THROTTLED"),
    (200, {"state": "DONE", "entity": {}}, 502, "REGISTRY_FAILURE"),
    (503, {}, 502, "REGISTRY_FAILURE"),
])
def test_delivered_response_is_final(wrapper, transport, status, payload, expected, code):
    transport.handler = lambda request: httpx.Response(status, json=payload)
    assert_envelope(validate(wrapper), http_status=expected, error_code=code, billed=False)
    assert len(transport.calls) == 1
    assert total(wrapper) == "0.00"


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.WriteTimeout])
def test_uncertain_delivery_requires_fresh_request(wrapper, transport, error):
    def uncertain(request):
        raise error("delivery unknown")

    transport.handler = uncertain
    assert_envelope(validate(wrapper), http_status=504, error_code="REGISTRY_TIMEOUT", billed=False)
    assert len(transport.calls) == 1
    assert total(wrapper) == "0.00"
    transport.handler = lambda request: httpx.Response(200, json=DONE)
    assert_envelope(validate(wrapper), http_status=200, error_code="NO_MATCH", billed=True)
    assert transport.calls[0].headers["X-Call-Id"] != transport.calls[1].headers["X-Call-Id"]


def test_late_result_cannot_charge(wrapper, transport, monkeypatch):
    # Ignore HTTPX's timeout deliberately. The outer attempt timer must still fire.
    monkeypatch.setattr(api, "ATTEMPT_SECONDS", 0.1)
    release, finished = threading.Event(), threading.Event()

    def blocked(request):
        release.wait(2)
        finished.set()
        return httpx.Response(200, json=DONE)

    transport.handler = blocked
    try:
        assert_envelope(validate(wrapper), http_status=504, error_code="REGISTRY_TIMEOUT", billed=False)
        assert not finished.is_set()
    finally:
        release.set()
    assert finished.wait(1)
    assert len(transport.calls) == 1
    assert total(wrapper) == "0.00"


def test_waiter_has_own_budget(wrapper, transport, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def blocked(request):
        entered.set()
        release.wait(2)
        return httpx.Response(200, json=DONE)

    transport.handler = blocked
    with ThreadPoolExecutor(1) as pool:
        owner = pool.submit(validate, wrapper)
        try:
            assert entered.wait(1)
            monkeypatch.setattr(api, "REQUEST_SECONDS", 0.1)
            assert_envelope(validate(wrapper), http_status=504, error_code="REGISTRY_TIMEOUT", billed=False)
        finally:
            release.set()
        assert_envelope(owner.result(1), http_status=200, error_code="NO_MATCH", billed=True)
    assert len(transport.calls) == 1
    assert total(wrapper) == "6.00"


def test_total_timer_interrupts_backoff(wrapper, transport, monkeypatch):
    import asyncio

    monkeypatch.setattr(api, "REQUEST_SECONDS", 0.4)
    started = []

    async def stalled_delay(delay):
        started.append(delay)
        await asyncio.sleep(1)

    def fail(request):
        raise httpx.ConnectError("before sending")

    monkeypatch.setattr(api, "_pause", stalled_delay)
    transport.handler = fail
    assert_envelope(validate(wrapper), http_status=504, error_code="REGISTRY_TIMEOUT", billed=False)
    assert started == [0.25]
    assert len(transport.calls) == 1
    assert total(wrapper) == "0.00"


def open_circuit(wrapper, transport):
    transport.handler = lambda request: httpx.Response(503)
    for _ in range(3):
        assert_envelope(validate(wrapper), http_status=502, error_code="REGISTRY_FAILURE", billed=False)


def assert_down(response):
    assert_envelope(response, http_status=503, error_code="REGISTRY_DOWN", billed=False)


def test_open_circuit_preserves_replays_and_validation(wrapper, transport):
    transport.handler = lambda request: httpx.Response(200, json=DONE)
    saved = {**HEADERS, "X-Submission-Id": "saved"}
    wrapper.post("/v1/validate", headers=saved, json=BODY)
    open_circuit(wrapper, transport)
    assert_down(validate(wrapper))
    assert_down(wrapper.post("/v1/validate", headers={"X-Org-Id": "other"}, json=BODY))
    replay = wrapper.post("/v1/validate", headers=saved, json=BODY)
    assert_envelope(replay, http_status=200, error_code="NO_MATCH", billed=False, replayed=True)
    conflict = wrapper.post("/v1/validate", headers=saved, json={**BODY, "purpose": "other"})
    assert conflict.status_code == 409
    assert wrapper.post("/v1/validate", headers=HEADERS, json={}).status_code == 400
    assert len(transport.calls) == 4
    assert total(wrapper) == "6.00"


def test_failed_probe_restarts_cooldown(wrapper, transport):
    open_circuit(wrapper, transport)
    transport.now = 29.9
    assert_down(validate(wrapper))
    transport.now = 30
    assert_envelope(validate(wrapper), http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    transport.now = 59
    assert_down(validate(wrapper))
    assert len(transport.calls) == 4
    assert total(wrapper) == "0.00"
    transport.now = 60
    transport.handler = lambda request: httpx.Response(200, json=DONE)
    assert_envelope(validate(wrapper), http_status=200, error_code="NO_MATCH", billed=True)
    assert wrapper.post("/v1/validate", headers={"X-Org-Id": "demo"}, json=BODY).status_code == 200
    assert len(transport.calls) == 6


def test_single_recovery_probe(wrapper, transport):
    open_circuit(wrapper, transport)
    transport.now = 30
    entered, release = threading.Event(), threading.Event()

    def probe(request):
        entered.set()
        assert release.wait(2)
        return httpx.Response(200, json=DONE)

    transport.handler = probe
    with ThreadPoolExecutor(1) as pool:
        owner = pool.submit(validate, wrapper)
        try:
            assert entered.wait(1)
            assert_down(wrapper.post("/v1/validate", headers={"X-Org-Id": "demo"}, json=BODY))
        finally:
            release.set()
        assert owner.result(1).status_code == 200
    assert len(transport.calls) == 4
    assert total(wrapper) == "6.00"


@pytest.mark.parametrize("error,status,calls", [(httpx.ReadTimeout, 504, 3), (httpx.ConnectError, 502, 9)])
def test_breaker_counts_logical_failures(wrapper, transport, error, status, calls):
    def fail(request):
        raise error("offline")

    transport.handler = fail
    for _ in range(3):
        assert validate(wrapper).status_code == status
    assert_down(validate(wrapper))
    assert len(transport.calls) == calls
    assert total(wrapper) == "0.00"


@pytest.mark.parametrize("status,body", [(429, {}), (200, {"state": "FAILED", "code": "E214"})])
def test_reachable_registry_resets_failure_streak(wrapper, transport, status, body):
    for _ in range(3):
        transport.handler = lambda request: httpx.Response(503)
        assert validate(wrapper).status_code == 502
        assert validate(wrapper).status_code == 502
        transport.handler = lambda request: httpx.Response(status, json=body)
        assert validate(wrapper).status_code == (429 if status == 429 else 502)
    assert len(transport.calls) == 9


def test_late_success_cannot_close_newly_opened_circuit(wrapper, transport):
    entered, release = threading.Event(), threading.Event()

    def slow(request):
        entered.set()
        assert release.wait(2)
        return httpx.Response(200, json=DONE)

    transport.handler = slow
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(wrapper.post, "/v1/validate", headers={"X-Org-Id": "demo"}, json=BODY)
        try:
            assert entered.wait(1)
            open_circuit(wrapper, transport)
        finally:
            release.set()
        assert pending.result(1).status_code == 200
    assert_down(validate(wrapper))
    assert len(transport.calls) == 4

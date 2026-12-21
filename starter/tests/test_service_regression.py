"""Ticket 5823 and /screen compatibility checks, through the public API."""
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from service import app as service_app
from tests.helpers import assert_envelope

HEADERS = {"X-Org-Id": "demo", "X-Submission-Id": "check-1"}
PC = "27BRKN2014PC481"
LL = "33DNBR2017LL219"
NO_MATCH = "33TNBY2011PC310"


def screen(service, number=PC, headers=HEADERS, **fields):
    return service.post("/screen", headers=headers, json={"registration_number": number, **fields})


def ledger(service, headers=HEADERS):
    return service.get("/charge-log", headers=headers).json()


def test_llp_schema_and_date(service):
    result = assert_envelope(screen(service, LL), http_status=200, error_code=None, billed=True)
    assert result["data"] == {
        "registration_number": LL, "entity_name": "QUORVIN TEXTILES LLP",
        "incorporated_on": "17/03/2017", "entity_status": "LIVE",
    }


def test_outage_then_recovery(service, provider, caplog):
    caplog.set_level(logging.INFO, logger="regcheck")
    provider.post("/_mode/outage")
    assert_envelope(screen(service), http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    assert ledger(service) == []
    assert "Service Unavailable" not in caplog.text
    provider.post("/_mode/normal")
    assert_envelope(screen(service), http_status=200, error_code=None, billed=True)
    assert len(ledger(service)) == 1


def test_e214_retries_never_charge(service):
    responses = [screen(service, "24VRDL2019PC777") for _ in range(5)]
    assert ledger(service) == []
    for response in responses:
        assert_envelope(response, http_status=502, error_code="REGISTRY_FAILURE", billed=False)


def test_sensitive_logs(service, caplog):
    caplog.set_level(logging.INFO, logger="regcheck")
    screen(service, director_name="Example Director")
    for secret in (PC, "Example Director", "HaldenCorporateData", "EntityName"):
        assert secret not in caplog.text


@pytest.mark.parametrize("number,code", [(PC, None), (NO_MATCH, "NO_MATCH")], ids=["found", "no-match"])
def test_replay_and_isolation(service, provider, number, code):
    first = assert_envelope(screen(service, number), http_status=200, error_code=code, billed=True)
    for _ in range(4):
        replay = screen(service, " " + number.lower() + " ")
        assert replay.json() == {**first, "billed": False, "replayed": True}
    assert provider.get("/_usage").json()["billable_calls"] == 1
    assert ledger(service) == [{"org_id": "demo", "submission_id": "check-1", "amount": 6.0}]
    other = {**HEADERS, "X-Org-Id": "other"}
    assert_envelope(screen(service, number, other), http_status=200, error_code=code, billed=True)
    assert len(ledger(service, other)) == len(ledger(service)) == 1


def test_normalized_input_and_conflicts(service, provider, monkeypatch):
    sent = []
    post = provider.post

    def capture(url, **kwargs):
        sent.append(kwargs["json"])
        return post(url, **kwargs)

    monkeypatch.setattr(provider, "post", capture)
    result = screen(service, " " + PC.lower(), director_name="Example")
    assert sent == [{"brn": PC}]
    assert result.json()["data"]["registration_number"] == PC
    assert result.json()["data"]["incorporated_on"] == "17/03/2014"
    assert_envelope(screen(service, director_name="Example "), http_status=409,
                    error_code="SUBMISSION_CONFLICT", billed=False)
    assert_envelope(screen(service, "bad"), http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert len(sent) == len(ledger(service)) == 1


@pytest.mark.parametrize("headers,content", [
    ({}, json.dumps({"registration_number": PC})), (HEADERS, ""), (HEADERS, "{"),
    (HEADERS, "[]"), (HEADERS, "{}"), (HEADERS, '{"registration_number":"bad"}'),
    (HEADERS, json.dumps({"registration_number": PC, "director_name": 1})),
], ids=["org", "empty", "json", "array", "missing", "format", "director"])
def test_bad_request(service, provider, monkeypatch, headers, content):
    calls = []
    monkeypatch.setattr(provider, "post", lambda *a, **kw: calls.append(kw))
    response = service.post("/screen", headers=headers, content=content)
    assert not calls
    assert_envelope(response, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert ledger(service) == []


@pytest.mark.parametrize("mode,number,status,code", [
    ("normal", "00BRKN2014PC481", 400, "MALFORMED_REQUEST"),
    ("ratelimit", PC, 429, "REGISTRY_THROTTLED"),
    ("malformed", PC, 502, "REGISTRY_FAILURE"),
], ids=["rejected", "throttle", "truncated"])
def test_provider_errors(service, provider, mode, number, status, code):
    provider.post("/_mode/" + mode)
    assert_envelope(screen(service, number), http_status=status, error_code=code, billed=False)
    assert ledger(service) == []


@pytest.mark.parametrize("payload", [
    {"state": "DONE"}, {"state": "DONE", "entity": {}}, {"state": "OTHER", "entity": None},
    {"state": "DONE", "entity": {"EntityName": "Example", "IncorpDate": "31/02/2020", "EntityStatus": "LIVE"}},
], ids=["missing", "incomplete", "unknown", "date"])
def test_unusable_reply(service, monkeypatch, payload):
    monkeypatch.setattr(service_app.http, "post", lambda *a, **kw: httpx.Response(200, json=payload))
    result = screen(service)
    assert ledger(service) == []
    assert_envelope(result, http_status=502, error_code="REGISTRY_FAILURE", billed=False)


@pytest.mark.parametrize("fails", [False, True])
def test_concurrent_requests(service, monkeypatch, fails):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def post(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
            if fails:
                return httpx.Response(503)
        return httpx.Response(200, json={"state": "DONE", "entity": None})

    monkeypatch.setattr(service_app.http, "post", post)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(screen, service)
        assert entered.wait(3)
        waiting = pool.submit(screen, service)
        try:
            conflict = pool.submit(screen, service, LL).result(3)
            assert_envelope(conflict, http_status=409, error_code="SUBMISSION_CONFLICT", billed=False)
        finally:
            release.set()
        assert_envelope(first.result(), http_status=502 if fails else 200,
                        error_code="REGISTRY_FAILURE" if fails else "NO_MATCH", billed=not fails)
        assert_envelope(waiting.result(), http_status=200, error_code="NO_MATCH", billed=fails, replayed=not fails)
    assert len(calls) == (2 if fails else 1)
    assert len(ledger(service)) == 1


def test_no_submission_id(service):
    headers = {"X-Org-Id": "demo"}
    for _ in range(2):
        assert_envelope(screen(service, headers=headers), http_status=200, error_code=None, billed=True)
    assert ledger(service) == [{"org_id": "demo", "submission_id": None, "amount": 6.0}] * 2


@pytest.mark.parametrize("error,status,code", [
    (httpx.ReadTimeout, 504, "REGISTRY_TIMEOUT"),
    (httpx.ConnectError, 502, "REGISTRY_FAILURE"),
])
def test_transport_error(service, monkeypatch, error, status, code):
    def fail(*args, **kwargs):
        raise error("unavailable")

    monkeypatch.setattr(service_app.http, "post", fail)
    assert_envelope(screen(service), http_status=status, error_code=code, billed=False)
    assert ledger(service) == []


def test_parallel_replay(service, provider):
    with ThreadPoolExecutor(5) as pool:
        responses = list(pool.map(screen, [service] * 5))
    assert sum(r.json()["billed"] for r in responses) == 1
    assert sum(r.json().get("replayed", False) for r in responses) == 4
    assert len(ledger(service)) == provider.get("/_usage").json()["billable_calls"] == 1


def test_invalid_unicode_cannot_be_charged_or_cached(service, monkeypatch):
    entity = {"EntityName": "\ud800", "IncorpDate": "17/03/2014", "EntityStatus": "LIVE"}
    raw = json.dumps({"state": "DONE", "entity": entity})
    with monkeypatch.context() as patch:
        patch.setattr(service_app.http, "post", lambda *a, **kw: httpx.Response(200, content=raw))
        response = screen(service)
        assert ledger(service) == []
        assert_envelope(response, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    assert_envelope(screen(service), http_status=200, error_code=None, billed=True)


def test_throttle_in_successful_http_response(service, monkeypatch):
    reply = httpx.Response(200, json={"state": "FAILED", "code": "E388"})
    monkeypatch.setattr(service_app.http, "post", lambda *a, **kw: reply)
    assert_envelope(screen(service), http_status=429, error_code="REGISTRY_THROTTLED", billed=False)
    assert ledger(service) == []


def test_charge_log_requires_org(service):
    response = service.get("/charge-log")
    assert response.status_code == 422
    assert "detail" in response.json()

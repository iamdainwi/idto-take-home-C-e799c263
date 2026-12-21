"""Tests for Part 1 wrapper service (POST /v1/validate and GET /v1/billing)."""

from concurrent.futures import ThreadPoolExecutor
import importlib
import json
import logging
import threading

import httpx
import pytest

from tests.helpers import assert_envelope

VALID_REG = "27BRKN2014PC481"
LL_REG = "33DNBR2017LL219"
PB_REG = "27FNWK2016PB253"
NO_MATCH_REG = "33TNBY2011PC310"
STRUCK_OFF_REG = "27BRKN2014PC555"
E214_REG = "24VRDL2019PC777"
E117_REG = "00BRKN2014PC481"


def test_validate_happy_path_pc_and_purpose_excluded(wrapper, provider, monkeypatch):
    captured_payloads = []
    orig_post = provider.post

    def spy_post(url, *args, **kwargs):
        captured_payloads.append((kwargs.get("json"), kwargs.get("headers")))
        return orig_post(url, *args, **kwargs)

    monkeypatch.setattr(provider, "post", spy_post)

    resp = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": "  27brkn2014pc481 ", "purpose": "vendor onboarding"},
    )
    body = assert_envelope(resp, http_status=200, error_code=None, billed=True)
    assert body["data"] == {
        "registration_number_masked": "27**********481",
        "entity_name": "QUORVIN TEXTILES PRIVATE LIMITED",
        "incorporated_on": "2014-03-17",
        "entity_status": "LIVE",
    }
    assert "purpose" not in json.dumps(body)
    assert len(captured_payloads) == 1
    sent_json, sent_headers = captured_payloads[0]
    assert sent_json == {"brn": VALID_REG}
    assert "purpose" not in sent_json
    assert sent_headers["X-Call-Id"]
    assert provider.get("/_usage").json()["billable_calls"] == 1


def test_validate_normalizes_llp_and_pb_and_struck_off(wrapper):
    ll_resp = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo"},
        json={"registration_number": LL_REG},
    )
    ll_body = assert_envelope(ll_resp, http_status=200, error_code=None, billed=True)
    assert ll_body["data"] == {
        "registration_number_masked": "33**********219",
        "entity_name": "QUORVIN TEXTILES LLP",
        "incorporated_on": "2017-03-17",
        "entity_status": "LIVE",
    }

    pb_resp = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo"},
        json={"registration_number": PB_REG},
    )
    pb_body = assert_envelope(pb_resp, http_status=200, error_code=None, billed=True)
    assert pb_body["data"] == {
        "registration_number_masked": "27**********253",
        "entity_name": "QUORVIN TEXTILES LIMITED",
        "incorporated_on": "2016-03-17",
        "entity_status": "LIVE",
    }

    so_resp = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo"},
        json={"registration_number": STRUCK_OFF_REG},
    )
    so_body = assert_envelope(so_resp, http_status=200, error_code=None, billed=True)
    assert so_body["data"]["entity_status"] == "STRUCK_OFF"


def test_validate_no_match(wrapper, provider):
    resp = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo"},
        json={"registration_number": NO_MATCH_REG},
    )
    body = assert_envelope(resp, http_status=200, error_code="NO_MATCH", billed=True)
    assert body["data"] is None
    assert provider.get("/_usage").json()["billable_calls"] == 1


@pytest.mark.parametrize(
    "headers,content",
    [
        ({}, json.dumps({"registration_number": VALID_REG}).encode()),
        ({"X-Org-Id": "   "}, json.dumps({"registration_number": VALID_REG}).encode()),
        ({"X-Org-Id": "org_demo"}, b""),
        ({"X-Org-Id": "org_demo"}, b"not json"),
        ({"X-Org-Id": "org_demo"}, b'{"registration_number": NaN}'),
        ({"X-Org-Id": "org_demo"}, b'["27BRKN2014PC481"]'),
        ({"X-Org-Id": "org_demo"}, b"{}"),
        ({"X-Org-Id": "org_demo"}, json.dumps({"registration_number": 12345}).encode()),
        ({"X-Org-Id": "org_demo"}, json.dumps({"registration_number": VALID_REG, "purpose": 99}).encode()),
        ({"X-Org-Id": "org_demo"}, json.dumps({"registration_number": "SHORT"}).encode()),
        ({"X-Org-Id": "org_demo"}, json.dumps({"registration_number": "27BRKN2014PC4810"}).encode()),
        ({"X-Org-Id": "org_demo"}, json.dumps({"registration_number": "2712342014PC481"}).encode()),
    ],
)
def test_validate_malformed_requests_return_envelope_400(wrapper, provider, headers, content):
    resp = wrapper.post("/v1/validate", headers=headers, content=content)
    assert_envelope(resp, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert provider.get("/_usage").json()["billable_calls"] == 0


def test_validate_provider_rejects_number_e117(wrapper, provider):
    resp = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-e117"},
        json={"registration_number": E117_REG},
    )
    assert_envelope(resp, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert provider.get("/_usage").json()["billable_calls"] == 0


def test_validate_throttled_429_and_200_e388(wrapper, provider, monkeypatch):
    provider.post("/_mode/ratelimit")
    resp = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-429"},
        json={"registration_number": VALID_REG},
    )
    assert_envelope(resp, http_status=429, error_code="REGISTRY_THROTTLED", billed=False)

    # Also handle documented HTTP 200 + E388 variant from PROVIDER_DOCS.md
    e388_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"state": "FAILED", "code": "E388", "note": "Too many requests"},
            headers={"Retry-After": "3"},
        )
    )
    wrapper_mod = importlib.import_module("wrapper.app")
    monkeypatch.setattr(wrapper_mod, "http", httpx.Client(transport=e388_transport))
    resp2 = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-429"},
        json={"registration_number": VALID_REG},
    )
    assert_envelope(resp2, http_status=429, error_code="REGISTRY_THROTTLED", billed=False)


def test_validate_provider_failures_return_502_unbilled(wrapper, provider, monkeypatch):
    # 503 outage
    provider.post("/_mode/outage")
    r_outage = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-err"},
        json={"registration_number": VALID_REG},
    )
    assert_envelope(r_outage, http_status=502, error_code="REGISTRY_FAILURE", billed=False)

    # malformed truncated JSON
    provider.post("/_mode/malformed")
    r_malformed = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-err"},
        json={"registration_number": VALID_REG},
    )
    assert_envelope(r_malformed, http_status=502, error_code="REGISTRY_FAILURE", billed=False)

    # E214 failure
    provider.post("/_mode/normal")
    r_214 = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-err"},
        json={"registration_number": E214_REG},
    )
    assert_envelope(r_214, http_status=502, error_code="REGISTRY_FAILURE", billed=False)

    # Unusable payload schema
    bad_schema_transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"state": "DONE", "entity": {"EntityName": "X"}})
    )
    wrapper_mod = importlib.import_module("wrapper.app")
    orig_http = wrapper_mod.http
    monkeypatch.setattr(wrapper_mod, "http", httpx.Client(transport=bad_schema_transport))
    r_bad_schema = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-err"},
        json={"registration_number": VALID_REG},
    )
    assert_envelope(r_bad_schema, http_status=502, error_code="REGISTRY_FAILURE", billed=False)

    # Errors are not remembered: repeat with same X-Submission-Id succeeds once provider recovers
    monkeypatch.setattr(wrapper_mod, "http", orig_http)
    r_ok = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-err"},
        json={"registration_number": VALID_REG},
    )
    assert_envelope(r_ok, http_status=200, error_code=None, billed=True)


def test_submission_replay_conflict_and_org_isolation(wrapper, provider):
    r1 = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": VALID_REG, "purpose": "vendor onboarding"},
    )
    b1 = assert_envelope(r1, http_status=200, error_code=None, billed=True)

    # Same org, same submission id, normalized registration_number matches -> replay
    r_replay = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": " 27brkn2014pc481 ", "purpose": "vendor onboarding"},
    )
    b_replay = assert_envelope(r_replay, http_status=200, error_code=None, billed=False, replayed=True)
    assert b_replay["data"] == b1["data"]
    assert provider.get("/_usage").json()["billable_calls"] == 1

    # Different purpose -> 409 SUBMISSION_CONFLICT
    r_diff_purpose = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": VALID_REG, "purpose": "Vendor Onboarding"},
    )
    assert_envelope(r_diff_purpose, http_status=409, error_code="SUBMISSION_CONFLICT", billed=False)

    # Different registration number -> 409 SUBMISSION_CONFLICT
    r_diff_reg = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": LL_REG, "purpose": "vendor onboarding"},
    )
    assert_envelope(r_diff_reg, http_status=409, error_code="SUBMISSION_CONFLICT", billed=False)

    # Validation runs BEFORE submission-id lookup -> invalid body with known submission id gets 400
    r_invalid = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": "BAD"},
    )
    assert_envelope(r_invalid, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    r_missing_org = wrapper.post(
        "/v1/validate",
        headers={"X-Submission-Id": "s-1"},
        json={"registration_number": VALID_REG},
    )
    assert_envelope(r_missing_org, http_status=400, error_code="MALFORMED_REQUEST", billed=False)

    # Different org with the same submission id gets independent validation and charge
    r_other_org = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_other", "X-Submission-Id": "s-1"},
        json={"registration_number": LL_REG},
    )
    b_other = assert_envelope(r_other_org, http_status=200, error_code=None, billed=True)
    assert b_other["data"]["entity_name"] == "QUORVIN TEXTILES LLP"
    assert provider.get("/_usage").json()["billable_calls"] == 2

    # NO_MATCH replay is also remembered
    r_nm1 = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-nm"},
        json={"registration_number": NO_MATCH_REG},
    )
    assert_envelope(r_nm1, http_status=200, error_code="NO_MATCH", billed=True)
    r_nm2 = wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-nm"},
        json={"registration_number": NO_MATCH_REG},
    )
    assert_envelope(r_nm2, http_status=200, error_code="NO_MATCH", billed=False, replayed=True)
    assert provider.get("/_usage").json()["billable_calls"] == 3


def test_billing_endpoint_format_and_isolation(wrapper, provider):
    # Missing X-Org-Id returns envelope 400
    r_missing = wrapper.get("/v1/billing")
    assert_envelope(r_missing, http_status=400, error_code="MALFORMED_REQUEST", billed=False)

    # Empty billing for org
    r_empty = wrapper.get("/v1/billing", headers={"X-Org-Id": "org_demo"})
    assert r_empty.status_code == 200
    assert r_empty.json() == {"org_id": "org_demo", "currency": "INR", "total": "0.00", "charges": []}

    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": VALID_REG},
    )
    # Replay should not add a charge
    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-1"},
        json={"registration_number": VALID_REG},
    )
    # NO_MATCH without submission id adds a charge
    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo"},
        json={"registration_number": NO_MATCH_REG},
    )
    # Failed request (E214) should not add a charge
    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-err"},
        json={"registration_number": E214_REG},
    )
    # Other org charge stays isolated
    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_other", "X-Submission-Id": "s-1"},
        json={"registration_number": LL_REG},
    )

    billing_demo = wrapper.get("/v1/billing", headers={"X-Org-Id": "org_demo"}).json()
    assert billing_demo == {
        "org_id": "org_demo",
        "currency": "INR",
        "total": "12.00",
        "charges": [
            {"submission_id": "s-1", "error_code": None, "amount": "6.00"},
            {"submission_id": None, "error_code": "NO_MATCH", "amount": "6.00"},
        ],
    }

    billing_other = wrapper.get("/v1/billing", headers={"X-Org-Id": "org_other"}).json()
    assert billing_other == {
        "org_id": "org_other",
        "currency": "INR",
        "total": "6.00",
        "charges": [
            {"submission_id": "s-1", "error_code": None, "amount": "6.00"},
        ],
    }


def test_inflight_submission_waits_and_replays_once(wrapper, monkeypatch):
    wrapper_mod = importlib.import_module("wrapper.app")
    entered = threading.Event()
    release = threading.Event()
    calls = 0

    def slow_handler(request):
        nonlocal calls
        calls += 1
        entered.set()
        assert release.wait(timeout=5)
        return httpx.Response(
            200,
            json={
                "state": "DONE",
                "entity": {
                    "EntityName": "QUORVIN TEXTILES PRIVATE LIMITED",
                    "IncorpDate": "17/03/2014",
                    "EntityStatus": "LIVE",
                },
                "ref": "HCD-PC481",
                "source": "HaldenCorporateData",
            },
        )

    monkeypatch.setattr(wrapper_mod, "http", httpx.Client(transport=httpx.MockTransport(slow_handler)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut1 = pool.submit(
            wrapper.post,
            "/v1/validate",
            headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-flight"},
            json={"registration_number": VALID_REG},
        )
        assert entered.wait(timeout=5)
        fut2 = pool.submit(
            wrapper.post,
            "/v1/validate",
            headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-flight"},
            json={"registration_number": "27brkn2014pc481"},
        )
        # Give second request a moment to reach in_flight.done.wait() before releasing provider
        threading.Event().wait(0.05)
        release.set()
        r1 = fut1.result(timeout=5)
        r2 = fut2.result(timeout=5)

    assert calls == 1
    assert_envelope(r1, http_status=200, error_code=None, billed=True)
    assert_envelope(r2, http_status=200, error_code=None, billed=False, replayed=True)
    assert wrapper.get("/v1/billing", headers={"X-Org-Id": "org_demo"}).json()["total"] == "6.00"


def test_inflight_submission_retries_if_first_errors(wrapper, monkeypatch):
    wrapper_mod = importlib.import_module("wrapper.app")
    entered = threading.Event()
    release = threading.Event()
    calls = 0

    def fail_then_succeed(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            assert release.wait(timeout=5)
            return httpx.Response(503, text="<html>Service Unavailable</html>")
        return httpx.Response(
            200,
            json={
                "state": "DONE",
                "entity": {
                    "EntityName": "QUORVIN TEXTILES PRIVATE LIMITED",
                    "IncorpDate": "17/03/2014",
                    "EntityStatus": "LIVE",
                },
            },
        )

    monkeypatch.setattr(wrapper_mod, "http", httpx.Client(transport=httpx.MockTransport(fail_then_succeed)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut1 = pool.submit(
            wrapper.post,
            "/v1/validate",
            headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-retry"},
            json={"registration_number": VALID_REG},
        )
        assert entered.wait(timeout=5)
        fut2 = pool.submit(
            wrapper.post,
            "/v1/validate",
            headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-retry"},
            json={"registration_number": VALID_REG},
        )
        threading.Event().wait(0.05)
        release.set()
        r1 = fut1.result(timeout=5)
        r2 = fut2.result(timeout=5)

    assert calls == 2
    assert_envelope(r1, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    assert_envelope(r2, http_status=200, error_code=None, billed=True)
    assert wrapper.get("/v1/billing", headers={"X-Org-Id": "org_demo"}).json()["total"] == "6.00"


def test_logs_never_contain_sensitive_data(wrapper, provider, caplog):
    caplog.set_level(logging.DEBUG)

    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-log-1"},
        json={"registration_number": VALID_REG, "purpose": "secret-purpose-text"},
    )
    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-log-2"},
        json={"registration_number": "27BADREG1234567"},
    )
    provider.post("/_mode/outage")
    wrapper.post(
        "/v1/validate",
        headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-log-3"},
        json={"registration_number": LL_REG},
    )

    text = caplog.text
    assert VALID_REG not in text
    assert LL_REG not in text
    assert "27BADREG1234567" not in text
    assert "HaldenCorporateData" not in text
    assert "QUORVIN TEXTILES" not in text
    assert "Please try again shortly" not in text
    assert "<h2>" not in text
    assert "secret-purpose-text" not in text

    wrapper_logs = "\n".join(r.getMessage() for r in caplog.records if r.name == "wrapper")
    assert "Service Unavailable" not in wrapper_logs
    assert "27**********481" in wrapper_logs


@pytest.mark.parametrize("first_fails", [False, True])
def test_inflight_submission_conflict_on_different_body(wrapper, monkeypatch, first_fails):
    wrapper_mod = importlib.import_module("wrapper.app")
    entered = threading.Event()
    release = threading.Event()

    calls = []

    def slow_handler(request):
        calls.append(request)
        entered.set()
        assert release.wait(timeout=5)
        if first_fails and len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "state": "DONE",
                "entity": {
                    "EntityName": "QUORVIN TEXTILES PRIVATE LIMITED",
                    "IncorpDate": "17/03/2014",
                    "EntityStatus": "LIVE",
                },
            },
        )

    monkeypatch.setattr(wrapper_mod, "http", httpx.Client(transport=httpx.MockTransport(slow_handler)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut1 = pool.submit(
            wrapper.post,
            "/v1/validate",
            headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-conflict"},
            json={"registration_number": VALID_REG, "purpose": "onboarding"},
        )
        assert entered.wait(timeout=5)
        fut2 = pool.submit(
            wrapper.post,
            "/v1/validate",
            headers={"X-Org-Id": "org_demo", "X-Submission-Id": "s-conflict"},
            json={"registration_number": VALID_REG, "purpose": "renewal"},
        )
        try:
            r2 = fut2.result(timeout=3)
            assert_envelope(r2, http_status=409, error_code="SUBMISSION_CONFLICT", billed=False)
        finally:
            release.set()
        r1 = fut1.result(timeout=5)

    assert len(calls) == 1
    headers = {"X-Org-Id": "org_demo", "X-Submission-Id": "s-conflict"}
    if first_fails:
        assert_envelope(r1, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
        assert wrapper.get("/v1/billing", headers=headers).json()["charges"] == []
        # A new request after the failure may reuse the ID with a different body.
        retry = wrapper.post(
            "/v1/validate", headers=headers,
            json={"registration_number": VALID_REG, "purpose": "renewal"},
        )
        assert_envelope(retry, http_status=200, error_code=None, billed=True)
        assert len(calls) == 2
    else:
        assert_envelope(r1, http_status=200, error_code=None, billed=True)
    assert wrapper.get("/v1/billing", headers=headers).json()["total"] == "6.00"


def test_health_endpoint(wrapper):
    resp = wrapper.get("/v1/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    assert resp.json()["billed"] is False



@pytest.mark.parametrize("submission_id", [None, "retry-unusable"])
def test_unencodable_entity_never_charged_or_cached(wrapper, monkeypatch, submission_id):
    headers = {"X-Org-Id": "org_demo"}
    if submission_id:
        headers["X-Submission-Id"] = submission_id
    body = {"registration_number": VALID_REG}
    bad_entity = {"EntityName": "\ud800", "IncorpDate": "17/03/2014", "EntityStatus": "LIVE"}
    raw = json.dumps({"state": "DONE", "entity": bad_entity})
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=raw))
    with httpx.Client(transport=transport) as client, monkeypatch.context() as patch:
        patch.setattr(importlib.import_module("wrapper.app"), "http", client)
        response = wrapper.post("/v1/validate", headers=headers, json=body)
        assert_envelope(response, http_status=502, error_code="REGISTRY_FAILURE", billed=False)

    assert wrapper.get("/v1/billing", headers=headers).json()["charges"] == []
    retry = wrapper.post("/v1/validate", headers=headers, json=body)
    assert_envelope(retry, http_status=200, error_code=None, billed=True)
    assert wrapper.get("/v1/billing", headers=headers).json()["total"] == "6.00"


def test_logs_exclude_untrusted_headers_and_provider_fields(wrapper, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="wrapper")
    headers = {"X-Org-Id": "Private Director", "X-Submission-Id": VALID_REG}
    payload = {"state": "Sensitive Name", "code": LL_REG}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport) as client:
        monkeypatch.setattr(importlib.import_module("wrapper.app"), "http", client)
        response = wrapper.post("/v1/validate", headers=headers, json={"registration_number": VALID_REG})
        assert_envelope(response, http_status=502, error_code="REGISTRY_FAILURE", billed=False)

    assert "provider_reply" in caplog.text
    for secret in (*headers.values(), *payload.values()):
        assert secret not in caplog.text

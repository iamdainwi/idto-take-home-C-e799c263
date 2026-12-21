"""Registry check service v2. Keep the original /screen and /charge-log formats."""

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime

import httpx
from fastapi import FastAPI, Header, Request
from starlette.concurrency import run_in_threadpool

from common.envelope import SUCCESS_CODES, envelope

PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://127.0.0.1:9000")
PRICE_PER_CHECK = 6.00
REGISTRATION = re.compile(r"[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}")
log = logging.getLogger("regcheck")
app = FastAPI(title="Registry check service v2")
http = httpx.Client(timeout=45)


@dataclass(frozen=True)
class Result:
    code: str | None
    message: str
    data: dict | None = None


FAILURE = Result("REGISTRY_FAILURE", "The registry lookup could not be completed.")
THROTTLED = Result("REGISTRY_THROTTLED", "Too many requests.")
INVALID = Result("MALFORMED_REQUEST", "Invalid registry check request.")

Key = tuple[str, str]
STATE_LOCK = threading.Lock()
LEDGER: list[dict] = []
SUBMISSIONS: dict[Key, tuple[bytes, Result]] = {}
IN_FLIGHT: dict[Key, tuple[bytes, threading.Event]] = {}


def reject_constant(value: str):
    raise ValueError("Invalid JSON constant")


def parse_reply(body, number: str) -> Result:
    if not isinstance(body, dict):
        return FAILURE
    if body.get("state") == "FAILED":
        if body.get("code") == "E117":
            return INVALID
        if body.get("code") == "E388":
            return THROTTLED
        return FAILURE
    if body.get("state") != "DONE" or "entity" not in body:
        return FAILURE
    entity = body["entity"]
    if entity is None:
        return Result("NO_MATCH", "No company matches this registration number.")
    if not isinstance(entity, dict):
        return FAILURE

    name = entity.get("EntityName", entity.get("entity_name"))
    raw_date = entity.get("IncorpDate", entity.get("incorp_date"))
    status = entity.get("EntityStatus", entity.get("entity_status"))
    if not all(isinstance(v, str) and v.strip() for v in (name, raw_date, status)):
        return FAILURE
    fmt = "%d/%m/%Y" if "/" in raw_date else "%Y-%m-%d"
    date = datetime.strptime(raw_date, fmt)
    return Result(None, "Company found.", {
        "registration_number": number,
        "entity_name": name,
        "incorporated_on": f"{date.day:02d}/{date.month:02d}/{date.year:04d}",
        "entity_status": status,
    })


def lookup(number: str) -> Result:
    # Provider keys are partner-wide. Never forward a customer's submission ID.
    call_id = str(uuid.uuid4())
    try:
        response = http.post(
            f"{PROVIDER_URL}/api/v3/entity/fetch",
            json={"brn": number}, headers={"X-Call-Id": call_id},
        )
        log.info("source_reply call_id=%s http=%d", call_id, response.status_code)
        if response.status_code == 429:
            return THROTTLED
        if response.status_code != 200:
            return FAILURE
        return parse_reply(response.json(parse_constant=reject_constant), number)
    except httpx.TimeoutException:
        return Result("REGISTRY_TIMEOUT", "The registry lookup timed out.")
    except (httpx.HTTPError, ValueError, RecursionError):
        return FAILURE


def lookup_and_book(org: str, submission: str | None, number: str, fingerprint: bytes):
    result = lookup(number)
    log.info("screen_result code=%s", result.code)
    if result.code not in SUCCESS_CODES:
        return envelope(result.code, result.message, billed=False)

    # Render before committing. An invalid Unicode value must never incur a charge.
    try:
        response = envelope(result.code, result.message, result.data, billed=True)
    except UnicodeError:
        return envelope(FAILURE.code, FAILURE.message, billed=False)

    with STATE_LOCK:
        LEDGER.append({"org_id": org, "submission_id": submission, "amount": PRICE_PER_CHECK})
        if submission is not None:
            SUBMISSIONS[(org, submission)] = (fingerprint, result)
    log.info("charge_booked amount=%.2f", PRICE_PER_CHECK)
    return response


def check(org: str, submission: str | None, number: str, fingerprint: bytes):
    if submission is None:
        return lookup_and_book(org, None, number, fingerprint)

    key = (org, submission)
    while True:
        with STATE_LOCK:
            saved = SUBMISSIONS.get(key)
            pending = IN_FLIGHT.get(key)
            if saved is None and pending is None:
                done = threading.Event()
                IN_FLIGHT[key] = (fingerprint, done)
                break
            if (saved or pending)[0] != fingerprint:
                return envelope("SUBMISSION_CONFLICT", "Submission ID used with different input.")
            if saved:
                result = saved[1]
                return envelope(result.code, result.message, result.data, billed=False, replayed=True)
            waiter = pending[1]
        # Recheck after waking. A failed attempt leaves no result to replay.
        waiter.wait()

    try:
        return lookup_and_book(org, submission, number, fingerprint)
    finally:
        with STATE_LOCK:
            del IN_FLIGHT[key]
            done.set()


@app.post("/screen")
async def screen(request: Request):
    org = request.headers.get("X-Org-Id", "").strip()
    submission = request.headers.get("X-Submission-Id", "").strip() or None
    try:
        body = json.loads((await request.body()).decode("utf-8"), parse_constant=reject_constant)
        if not org or not isinstance(body, dict) or not isinstance(body.get("registration_number"), str):
            raise ValueError
        number = body["registration_number"].strip().upper()
        if not REGISTRATION.fullmatch(number):
            raise ValueError
        if body.get("director_name") is not None and not isinstance(body["director_name"], str):
            raise ValueError
        body["registration_number"] = number
        # Compare every field without retaining director names in the submission index.
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).digest()
    except (ValueError, RecursionError):
        return envelope(INVALID.code, INVALID.message, billed=False)
    return await run_in_threadpool(check, org, submission, number, fingerprint)


@app.get("/charge-log")
def charges(x_org_id: str = Header(...)):
    with STATE_LOCK:
        return [row for row in LEDGER if row["org_id"] == x_org_id.strip()]

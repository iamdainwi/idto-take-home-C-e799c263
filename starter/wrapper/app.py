import asyncio
from concurrent.futures import Future
from datetime import datetime
from decimal import Decimal
import json
import logging
import os
import re
import threading
import time
import uuid

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from anyio import to_thread

from common.envelope import SUCCESS_CODES, envelope

PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://127.0.0.1:9000")
PRICE_PER_CHECK = Decimal("6.00")
REG_PATTERN = re.compile(r"[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}")

log = logging.getLogger("wrapper")
if not log.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="Wrapper Service", version="1.0.0")
ATTEMPT_SECONDS = 3.5
REQUEST_SECONDS = 11.0
RETRY_DELAYS = (0.25, 0.5)
http = httpx.Client(timeout=ATTEMPT_SECONDS)
_now = time.monotonic
_pause = asyncio.sleep

STATE_LOCK = threading.Lock()
LEDGER: list[dict] = []
SUBMISSIONS: dict[tuple[str, str], dict] = {}
IN_FLIGHT: dict[tuple[str, str], tuple[str, Future[None]]] = {}


def mask_registration_number(reg_no: str) -> str:
    """Keep first 2 and last 3 characters; mask the middle 10 with asterisks."""
    return f"{reg_no[:2]}{'*' * 10}{reg_no[-3:]}"


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"Invalid JSON constant: {token}")


def _extract_org_id(request: Request) -> str | None:
    raw = request.headers.get("X-Org-Id")
    org_id = raw.strip() if raw else ""
    return org_id or None


def _extract_submission_id(request: Request) -> str | None:
    raw = request.headers.get("X-Submission-Id")
    if raw is None:
        return None
    submission_id = raw.strip()
    return submission_id or None


def _first_nonempty_str(mapping: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key in mapping:
            value = mapping[key]
            if isinstance(value, str) and value.strip():
                return value.strip()
            return None
    return None


def _normalize_date(raw_date: str) -> str | None:
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw_date, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _parse_entity(entity: object) -> dict | None:
    if not isinstance(entity, dict):
        return None
    name = _first_nonempty_str(entity, ("EntityName", "entity_name"))
    incorp_raw = _first_nonempty_str(entity, ("IncorpDate", "incorp_date"))
    status = _first_nonempty_str(entity, ("EntityStatus", "entity_status"))
    if not name or not incorp_raw or not status:
        return None
    incorporated_on = _normalize_date(incorp_raw)
    if not incorporated_on:
        return None
    return {
        "entity_name": name,
        "incorporated_on": incorporated_on,
        "entity_status": status,
    }


def _post(reg_no: str, call_id: str, expires: float) -> httpx.Response:
    # Worker queue time counts too. Never start an expired request.
    remaining = expires - _now()
    if remaining <= 0:
        raise TimeoutError
    return http.post(
        f"{PROVIDER_URL}/api/v3/entity/fetch",
        json={"brn": reg_no},
        headers={"X-Call-Id": call_id},
        timeout=remaining,
    )


class CircuitBreaker:
    """One circuit per wrapper process. Ignore late results from earlier generations."""

    def __init__(self, threshold=3, cooldown=30.0):
        self.threshold = threshold
        self.cooldown = cooldown
        self.lock = threading.Lock()
        self.generation = 0
        self.failures = 0
        self.open_until = None
        self.probing = False

    def admit(self) -> int | None:
        with self.lock:
            if self.open_until is not None:
                if self.probing or _now() < self.open_until:
                    return None
                self.probing = True
            return self.generation

    def finish(self, generation: int, unavailable: bool):
        with self.lock:
            if generation != self.generation:
                return
            if unavailable:
                self.failures += 1
                if self.probing or self.failures >= self.threshold:
                    self.open_until = _now() + self.cooldown
                    self.generation += 1
                    log.warning("registry_circuit_open")
            else:
                self.failures = 0
                self.open_until = None
                if self.probing:
                    log.info("registry_circuit_closed")
            self.probing = False


breaker = CircuitBreaker()


async def _call_provider(reg_no: str, deadline: float):
    generation = breaker.admit()
    if generation is None:
        return "REGISTRY_DOWN", "The registry is temporarily unavailable.", None

    # Count a logical lookup once, after retries. Release a probe even on cancellation.
    unavailable = True
    try:
        response, call_id, elapsed_ms = await _fetch(reg_no, deadline)
        unavailable = 500 <= response.status_code < 600
        return _map_response(reg_no, response, call_id, elapsed_ms)
    except httpx.TimeoutException as exc:
        raise TimeoutError from exc
    except httpx.HTTPError:
        return "REGISTRY_FAILURE", "The registry lookup could not be completed.", None
    finally:
        breaker.finish(generation, unavailable)


async def _fetch(reg_no: str, deadline: float) -> tuple[httpx.Response, str, int]:
    for attempt in range(len(RETRY_DELAYS) + 1):
        started = _now()
        expires = min(deadline, started + ATTEMPT_SECONDS)
        if expires <= started:
            raise TimeoutError
        call_id = str(uuid.uuid4())
        try:
            # HTTPX timeouts apply per I/O phase. Bound the whole attempt as well.
            async with asyncio.timeout(expires - started):
                resp = await to_thread.run_sync(
                    _post, reg_no, call_id, expires, abandon_on_cancel=True
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            # Only retry failures known to precede delivery of the request.
            if _now() >= deadline:
                raise TimeoutError from exc
            if attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt]
            if _now() + delay >= deadline:
                raise TimeoutError from exc
            log.warning("provider_retry call_id=%s delay=%s", call_id, delay)
            await _pause(delay)
            continue

        if _now() >= expires:
            raise TimeoutError
        return resp, call_id, int((_now() - started) * 1000)


def _map_response(reg_no: str, resp: httpx.Response, call_id: str, elapsed_ms: int):
    if resp.status_code == 429:
        log.warning("provider_throttled call_id=%s http=429 elapsed_ms=%d",
                    call_id, elapsed_ms)
        return "REGISTRY_THROTTLED", "The registry provider rate limited the request.", None

    if resp.status_code != 200:
        log.warning("provider_error call_id=%s http=%d elapsed_ms=%d",
                    call_id, resp.status_code, elapsed_ms)
        return "REGISTRY_FAILURE", "The registry lookup could not be completed.", None

    try:
        payload = resp.json(parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        log.warning("provider_malformed_json call_id=%s elapsed_ms=%d",
                    call_id, elapsed_ms)
        return "REGISTRY_FAILURE", "The registry provider returned an unreadable response.", None

    if not isinstance(payload, dict):
        log.warning("provider_non_object call_id=%s elapsed_ms=%d",
                    call_id, elapsed_ms)
        return "REGISTRY_FAILURE", "The registry provider returned an unreadable response.", None

    state = payload.get("state")
    code = payload.get("code")
    log.info("provider_reply call_id=%s http=%d elapsed_ms=%d",
             call_id, resp.status_code, elapsed_ms)

    if state == "FAILED":
        if code == "E117":
            return "MALFORMED_REQUEST", "Registration number was rejected by the registry.", None
        if code == "E388":
            return "REGISTRY_THROTTLED", "The registry provider rate limited the request.", None
        return "REGISTRY_FAILURE", "The registry lookup could not be completed.", None

    if state != "DONE" or "entity" not in payload:
        return "REGISTRY_FAILURE", "The registry provider returned an unusable response.", None

    entity = payload["entity"]
    if entity is None:
        return "NO_MATCH", "No company matches this registration number.", None

    parsed = _parse_entity(entity)
    if parsed is None:
        return "REGISTRY_FAILURE", "The registry provider returned an unusable entity record.", None

    data = {
        "registration_number_masked": mask_registration_number(reg_no),
        **parsed,
    }
    return None, "Company found.", data


def _record_charge_locked(org_id: str, submission_id: str | None, error_code: str | None) -> None:
    LEDGER.append({
        "org_id": org_id,
        "submission_id": submission_id,
        "error_code": error_code,
        "amount": PRICE_PER_CHECK,
    })
    log.info("charge_booked error_code=%s amount=%.2f",
             error_code, PRICE_PER_CHECK)


async def _lookup_and_bill(org_id: str, submission_id: str | None, reg_no: str, canonical_body: str, deadline: float):
    error_code, message, data = await _call_provider(reg_no, deadline)
    if error_code not in SUCCESS_CODES:
        return envelope(error_code, message, billed=False)

    # JSONResponse encodes immediately. Only commit results we can return and replay.
    try:
        response = envelope(error_code, message, data, billed=True)
    except (ValueError, TypeError, RecursionError):
        log.warning("provider_unserializable_result")
        return envelope("REGISTRY_FAILURE", "The registry provider returned an unusable response.")

    with STATE_LOCK:
        if _now() >= deadline:
            raise TimeoutError
        _record_charge_locked(org_id, submission_id, error_code)
        if submission_id is not None:
            SUBMISSIONS[(org_id, submission_id)] = {
                "body": canonical_body,
                "error_code": error_code,
                "message": message,
                "data": data,
            }
    return response


async def _execute_validation(org_id: str, submission_id: str | None, reg_no: str, canonical_body: str, deadline: float):
    """Coordinate submission-id deduplication/in-flight waiting and run provider validation."""
    if submission_id is None:
        return await _lookup_and_bill(org_id, None, reg_no, canonical_body, deadline)

    key = (org_id, submission_id)
    while True:
        with STATE_LOCK:
            saved = SUBMISSIONS.get(key)
            if saved is not None:
                if saved["body"] == canonical_body:
                    log.info("submission_replay error_code=%s",
                             saved["error_code"])
                    return envelope(
                        saved["error_code"],
                        saved["message"],
                        saved["data"],
                        billed=False,
                        replayed=True,
                    )
                return envelope(
                    "SUBMISSION_CONFLICT",
                    "Submission ID has already been used with a different request body.",
                )

            pending = IN_FLIGHT.get(key)
            if pending is None:
                done_event = Future()
                IN_FLIGHT[key] = (canonical_body, done_event)
                break

            pending_body, in_flight_done = pending
            if pending_body != canonical_body:
                return envelope(
                    "SUBMISSION_CONFLICT",
                    "Submission ID is in use with a different request body.",
                )

        log.info("submission_wait_inflight")
        await asyncio.shield(asyncio.wrap_future(in_flight_done))

    try:
        return await _lookup_and_bill(org_id, submission_id, reg_no, canonical_body, deadline)
    finally:
        with STATE_LOCK:
            del IN_FLIGHT[key]
            done_event.set_result(None)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, _exc: RequestValidationError):
    return envelope("MALFORMED_REQUEST", "Invalid request.")


@app.get("/v1/health")
def health():
    return envelope(None, "OK", billed=False)


@app.post("/v1/validate")
async def validate(request: Request):
    deadline = _now() + REQUEST_SECONDS
    try:
        async with asyncio.timeout(REQUEST_SECONDS):
            return await _validate(request, deadline)
    except TimeoutError:
        return envelope("REGISTRY_TIMEOUT", "The registry provider timed out.", billed=False)


async def _validate(request: Request, deadline: float):
    org_id = _extract_org_id(request)
    submission_id = _extract_submission_id(request)
    if org_id is None:
        log.warning("invalid_request reason=missing_org_id")
        return envelope("MALFORMED_REQUEST", "Missing X-Org-Id header.")

    raw_body = await request.body()
    if not raw_body:
        log.warning("invalid_request reason=empty_body")
        return envelope("MALFORMED_REQUEST", "Request body is required.")

    try:
        payload = json.loads(raw_body.decode("utf-8"), parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError):
        log.warning("invalid_request reason=invalid_json")
        return envelope("MALFORMED_REQUEST", "Request body must be valid JSON.")

    if not isinstance(payload, dict):
        log.warning("invalid_request reason=non_object_json")
        return envelope("MALFORMED_REQUEST", "Request body must be a JSON object.")

    raw_reg = payload.get("registration_number")
    if not isinstance(raw_reg, str):
        log.warning("invalid_request reason=invalid_registration_number_type")
        return envelope("MALFORMED_REQUEST", "registration_number must be a string.")

    if "purpose" in payload and payload["purpose"] is not None and not isinstance(payload["purpose"], str):
        log.warning("invalid_request reason=invalid_purpose_type")
        return envelope("MALFORMED_REQUEST", "purpose must be a string.")

    reg_no = raw_reg.strip().upper()
    if not REG_PATTERN.fullmatch(reg_no):
        log.warning("invalid_request reason=invalid_registration_number_format")
        return envelope("MALFORMED_REQUEST", "registration_number format is invalid.")

    canonical_body = json.dumps({**payload, "registration_number": reg_no}, sort_keys=True)
    log.info("request_received registration_number=%s",
             mask_registration_number(reg_no))

    return await _execute_validation(org_id, submission_id, reg_no, canonical_body, deadline)


@app.get("/v1/billing")
def billing(request: Request):
    org_id = _extract_org_id(request)
    if org_id is None:
        return envelope("MALFORMED_REQUEST", "Missing X-Org-Id header.")

    with STATE_LOCK:
        org_charges = [
            {
                "submission_id": row["submission_id"],
                "error_code": row["error_code"],
                "amount": f"{row['amount']:.2f}",
            }
            for row in LEDGER
            if row["org_id"] == org_id
        ]
        total = sum((row["amount"] for row in LEDGER if row["org_id"] == org_id), Decimal("0.00"))

    return {
        "org_id": org_id,
        "currency": "INR",
        "total": f"{total:.2f}",
        "charges": org_charges,
    }

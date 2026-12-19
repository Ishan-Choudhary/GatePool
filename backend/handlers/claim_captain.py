"""Lambda handler for POST /claim-captain (Textract OCR fare & vehicle plate lock)."""

import base64
import json
import os
import re
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

POOLS_TABLE = os.environ["POOLS_TABLE"]
UPLOADS_BUCKET = os.environ["UPLOADS_BUCKET"]
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MIN_FARE_INR = 25
MAX_FARE_INR = 250
SURGE_THRESHOLD_INR = 130
CAPTAIN_TIMEOUT_MS = 4 * 60 * 1000
POOL_TTL_SECONDS = 3600

PLATE_RE = re.compile(
    r"\b([A-Z]{2})[\s\-]*([0-9]{1,2})[\s\-]*([A-Z]{1,3})[\s\-]*([0-9]{3,4})\b",
    re.IGNORECASE,
)
CURRENCY_FARE_RE = re.compile(
    r"(?:₹|rs\.?|inr)\s*([0-9]{2,3})(?:\.[0-9]{1,2})?\b",
    re.IGNORECASE,
)
FARE_KEYWORD_RE = re.compile(
    r"\b(fare|total|pay|payable|amount|estimate|est|price|cash|upi|ride|trip)\b",
    re.IGNORECASE,
)
STANDALONE_NUM_RE = re.compile(r"(?<![A-Za-z0-9\.\-:])([0-9]{2,3})(?![A-Za-z0-9\.\-:])")

_dynamodb = boto3.resource("dynamodb")
_pools_table = _dynamodb.Table(POOLS_TABLE)
_s3 = boto3.client("s3")
_textract = boto3.client("textract")


def _to_json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, list):
        return [_to_json_safe(v) for v in value]
    if isinstance(value, set):
        return [_to_json_safe(v) for v in sorted(value)]
    if isinstance(value, dict):
        return {k: _to_json_safe(v) for k, v in value.items()}
    return value


def _response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(_to_json_safe(body)),
    }


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body")
    if not raw_body:
        return {}
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8")
    return json.loads(raw_body)


def _extract_vehicle_no(lines: list[str]) -> str | None:
    for line in lines:
        match = PLATE_RE.search(line.upper())
        if match:
            state, rto, series, digits = match.groups()
            return f"{state} {rto.zfill(2)} {series} {digits}"
    return None


def _extract_fare_inr(lines: list[str]) -> int | None:
    # Pass 1: explicit currency symbol/code (₹, Rs, INR)
    for line in lines:
        for m in CURRENCY_FARE_RE.finditer(line):
            val = int(m.group(1))
            if MIN_FARE_INR <= val <= MAX_FARE_INR:
                return val

    # Pass 2: numbers on lines with fare keywords (excluding plate numbers and units)
    for line in lines:
        if FARE_KEYWORD_RE.search(line):
            cleaned = PLATE_RE.sub(" ", line)
            cleaned = re.sub(r"\b\d+(?:\.\d+)?\s*(?:km|mins?|min|sec|hrs?|%)\b", " ", cleaned, flags=re.I)
            for m in STANDALONE_NUM_RE.finditer(cleaned):
                val = int(m.group(1))
                if MIN_FARE_INR <= val <= MAX_FARE_INR:
                    return val

    # Pass 3: standalone numbers in ₹25–₹250 range (ignoring timestamps, distances, plates)
    for line in lines:
        cleaned = PLATE_RE.sub(" ", line)
        cleaned = re.sub(r"\b\d{1,2}:\d{2}\b", " ", cleaned)
        cleaned = re.sub(r"\b\d+(?:\.\d+)?\s*(?:km|mins?|min|sec|hrs?|%)\b", " ", cleaned, flags=re.I)
        for m in STANDALONE_NUM_RE.finditer(cleaned):
            val = int(m.group(1))
            if MIN_FARE_INR <= val <= MAX_FARE_INR:
                return val

    return None


def _handle_confirm_surge(pool_id: str, user_id: str) -> dict[str, Any]:
    for _attempt in range(3):
        pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
        if not pool:
            return _response(404, {"error": "Pool not found"})

        rider_ids = list(pool.get("rider_ids") or [])
        if user_id not in rider_ids:
            return _response(403, {"error": "Forbidden: you are not a member of this pool"})

        if pool.get("status") != "CAPTAIN_CLAIMED":
            return _response(409, {"error": "Surge confirmation only applies to CAPTAIN_CLAIMED pools"})

        if user_id == pool.get("captain_id"):
            return _response(400, {"error": "Co-riders must confirm the high surge fare"})

        votes = list(pool.get("surge_confirm_votes") or [])
        if user_id not in votes:
            votes.append(user_id)

        co_riders = [rid for rid in rider_ids if rid != pool.get("captain_id")]
        all_confirmed = len(co_riders) == 0 or all(rid in votes for rid in co_riders)

        try:
            resp = _pools_table.update_item(
                Key={"pool_id": pool_id},
                UpdateExpression="SET surge_confirm_votes = :votes, surge_confirmed = :confirmed",
                ConditionExpression="attribute_exists(pool_id) AND #status = :claimed",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":votes": votes,
                    ":confirmed": all_confirmed,
                    ":claimed": "CAPTAIN_CLAIMED",
                },
                ReturnValues="ALL_NEW",
            )
            return _response(
                200,
                {
                    "pool": resp["Attributes"],
                    "surge_confirmed": all_confirmed,
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            raise

    return _response(409, {"error": "Concurrent update conflict; please retry"})


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Run Textract OCR on Rapido/Ola/Uber screenshot and lock Captain claim (payment locked)."""
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    user_id = claims.get("sub")
    if not user_id:
        return _response(401, {"error": "Unauthorized: missing Cognito sub claim"})

    try:
        body = _parse_body(event)
    except (ValueError, json.JSONDecodeError):
        return _response(400, {"error": "Invalid JSON body"})

    pool_id = (body.get("pool_id") or "").strip()
    if not pool_id:
        return _response(400, {"error": "pool_id is required"})

    action = (body.get("action") or "").strip().lower()
    if action == "confirm_surge":
        return _handle_confirm_surge(pool_id, user_id)

    s3_key = (body.get("s3_key") or "").strip()
    image_base64 = body.get("image_base64")
    if not s3_key and not image_base64:
        return _response(400, {"error": "s3_key or image_base64 of booking screenshot is required"})

    pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
    if not pool:
        return _response(404, {"error": "Pool not found"})

    rider_ids = list(pool.get("rider_ids") or [])
    if user_id not in rider_ids:
        return _response(403, {"error": "Forbidden: you are not a member of this pool"})

    current_status = pool.get("status")
    is_priority_seed = (
        current_status in ("SEARCHING", "PARTIAL_OPEN")
        and int(pool.get("priority", 0)) == 1
        and pool.get("captain_id") == user_id
    )
    if current_status != "MATCHED" and not is_priority_seed:
        return _response(
            409,
            {"error": f"Cannot claim Captain in pool status '{current_status}'"},
        )

    try:
        if s3_key:
            expected_prefix = f"ride-screenshots/{user_id}/"
            if not s3_key.startswith(expected_prefix):
                return _response(403, {"error": "Forbidden s3_key prefix"})
            head = _s3.head_object(Bucket=UPLOADS_BUCKET, Key=s3_key)
            if head.get("ContentLength", 0) > MAX_UPLOAD_BYTES:
                return _response(400, {"error": "Screenshot exceeds 5 MB limit"})
            document = {"S3Object": {"Bucket": UPLOADS_BUCKET, "Name": s3_key}}
        else:
            raw_b64 = image_base64.split(",", 1)[-1]
            image_bytes = base64.b64decode(raw_b64)
            if len(image_bytes) > MAX_UPLOAD_BYTES:
                return _response(400, {"error": "Screenshot exceeds 5 MB limit"})
            document = {"Bytes": image_bytes}

        ocr_resp = _textract.detect_document_text(Document=document)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "TextractError")
        return _response(422, {"error": f"Could not process screenshot ({code}). Please retry."})
    except Exception:
        return _response(400, {"error": "Invalid screenshot image payload"})

    lines = [
        block.get("Text", "")
        for block in ocr_resp.get("Blocks", [])
        if block.get("BlockType") == "LINE"
    ]
    fare = _extract_fare_inr(lines)
    vehicle_no = _extract_vehicle_no(lines)

    if fare is None or not vehicle_no:
        return _response(
            422,
            {
                "error": (
                    "Could not verify fare (₹25–₹250) or vehicle number — "
                    "upload booking confirmation screenshot."
                ),
                "extracted_fare": fare,
                "extracted_vehicle_no": vehicle_no,
            },
        )

    rider_count = max(1, len(rider_ids))
    per_rider_fare = Decimal(str(round(fare / rider_count, 2)))
    surge_required = fare > SURGE_THRESHOLD_INR
    surge_confirmed = not surge_required

    now_ms = int(time.time() * 1000)
    now_sec = int(time.time())
    new_status = current_status if is_priority_seed else "CAPTAIN_CLAIMED"
    timeout_at = None if is_priority_seed else (now_ms + CAPTAIN_TIMEOUT_MS)
    new_expires_at = pool.get("expires_at") if is_priority_seed else timeout_at

    try:
        resp = _pools_table.update_item(
            Key={"pool_id": pool_id},
            UpdateExpression=(
                "SET #status = :new_status, "
                "captain_id = :captain_id, "
                "locked_fare = :fare, "
                "per_rider_fare = :per_rider_fare, "
                "vehicle_no = :vehicle_no, "
                "screenshot_s3_key = :s3_key, "
                "surge_required = :surge_required, "
                "surge_confirmed = :surge_confirmed, "
                "surge_confirm_votes = :empty_votes, "
                "no_show_votes = :empty_votes, "
                "keep_waiting_votes = :empty_votes, "
                "captain_claimed_at = :claimed_at, "
                "captain_timeout_at = :timeout_at, "
                "expires_at = :expires_at, "
                "#ttl = :new_ttl "
                "REMOVE verified_riders"
            ),
            ConditionExpression="attribute_exists(pool_id) AND #status = :expected_status",
            ExpressionAttributeNames={
                "#status": "status",
                "#ttl": "ttl",
            },
            ExpressionAttributeValues={
                ":new_status": new_status,
                ":captain_id": user_id,
                ":fare": fare,
                ":per_rider_fare": per_rider_fare,
                ":vehicle_no": vehicle_no,
                ":s3_key": s3_key or None,
                ":surge_required": surge_required,
                ":surge_confirmed": surge_confirmed,
                ":empty_votes": [],
                ":claimed_at": now_ms,
                ":timeout_at": timeout_at,
                ":expires_at": new_expires_at,
                ":new_ttl": now_sec + POOL_TTL_SECONDS,
                ":expected_status": current_status,
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _response(409, {"error": "Another rider already claimed Captain for this pool"})
        raise

    return _response(
        200,
        {
            "pool": resp["Attributes"],
            "locked_fare": fare,
            "per_rider_fare": per_rider_fare,
            "vehicle_no": vehicle_no,
            "surge_required": surge_required,
            "surge_confirmed": surge_confirmed,
            "payment_locked": True,
        },
    )

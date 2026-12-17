"""Lambda handler for POST /pool/{id}/chat (ephemeral chat & 1-tap tactical chips)."""

import base64
import json
import os
import time
import uuid
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
MAX_MESSAGE_LEN = 280
POOL_TTL_SECONDS = 3600

TACTICAL_CHIPS = {
    "AT_MAIN_GATE": "At Main Gate",
    "PINGING_APPS": "Pinging Rapido & Ola",
    "HEADING_OUT": "Heading to Gate Now",
    "CONFIRM_SURGE": "Confirm High Surge Fare",
}

ACTIVE_CHAT_STATUSES = {
    "SEARCHING",
    "PARTIAL_OPEN",
    "MATCHED",
    "CAPTAIN_CLAIMED",
    "MEETUP_VERIFIED",
}

_dynamodb = boto3.resource("dynamodb")
_users_table = _dynamodb.Table(USERS_TABLE)
_pools_table = _dynamodb.Table(POOLS_TABLE)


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


def _build_sender_label(user_id: str, claims: dict[str, Any]) -> str:
    email = (claims.get("email") or "").strip()
    if not email:
        user = _users_table.get_item(Key={"user_id": user_id}).get("Item") or {}
        email = (user.get("email") or "").strip()
    if "@" in email:
        local, domain = email.split("@", 1)
        return f"{local[:12]}@{domain}"
    return f"Rider-{user_id[:6]}"


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Append an ephemeral chat message or tactical chip to an active pool room."""
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    user_id = claims.get("sub")
    if not user_id:
        return _response(401, {"error": "Unauthorized: missing Cognito sub claim"})

    pool_id = ((event.get("pathParameters") or {}).get("id") or "").strip()
    if not pool_id:
        return _response(400, {"error": "Missing pool id path parameter"})

    try:
        body = _parse_body(event)
    except (ValueError, json.JSONDecodeError):
        return _response(400, {"error": "Invalid JSON body"})

    chip_key = (body.get("chip") or "").strip().upper()
    raw_text = (body.get("text") or body.get("message") or "").strip()
    is_chip = bool(body.get("is_chip", False))

    if chip_key and chip_key in TACTICAL_CHIPS:
        text = TACTICAL_CHIPS[chip_key]
        is_chip = True
    else:
        text = raw_text

    if not text:
        return _response(400, {"error": "Message text or valid chip is required"})
    if len(text) > MAX_MESSAGE_LEN:
        return _response(400, {"error": f"Message exceeds {MAX_MESSAGE_LEN} character limit"})

    pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
    if not pool:
        return _response(404, {"error": "Pool not found"})

    now_sec = int(time.time())
    ttl = pool.get("ttl")
    if ttl is not None and int(ttl) <= now_sec:
        return _response(410, {"error": "Pool has expired"})

    if pool.get("status") not in ACTIVE_CHAT_STATUSES:
        return _response(409, {"error": "Chat is closed for this pool"})

    if user_id not in (pool.get("rider_ids") or []):
        return _response(403, {"error": "Forbidden: you are not a member of this pool"})

    now_ms = int(time.time() * 1000)
    message_item = {
        "message_id": uuid.uuid4().hex[:10],
        "sender_id": user_id,
        "sender_label": _build_sender_label(user_id, claims),
        "text": text,
        "is_chip": is_chip,
        "created_at": now_ms,
    }

    try:
        resp = _pools_table.update_item(
            Key={"pool_id": pool_id},
            UpdateExpression=(
                "SET messages = list_append(if_not_exists(messages, :empty), :msg), "
                "#ttl = :new_ttl"
            ),
            ConditionExpression=(
                "attribute_exists(pool_id) AND contains(rider_ids, :uid) AND #status <> :closed"
            ),
            ExpressionAttributeNames={
                "#status": "status",
                "#ttl": "ttl",
            },
            ExpressionAttributeValues={
                ":empty": [],
                ":msg": [message_item],
                ":new_ttl": now_sec + POOL_TTL_SECONDS,
                ":uid": user_id,
                ":closed": "CLOSED",
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _response(409, {"error": "Unable to post message to this pool"})
        raise

    return _response(
        200,
        {
            "message": message_item,
            "pool": resp["Attributes"],
        },
    )

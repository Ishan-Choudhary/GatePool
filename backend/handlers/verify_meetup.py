"""Lambda handler for POST /verify-meetup (4-digit gate meetup handshake)."""

import base64
import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

POOLS_TABLE = os.environ["POOLS_TABLE"]
POOL_TTL_SECONDS = 3600

_dynamodb = boto3.resource("dynamodb")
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


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Validate 4-digit meetup_code from a co-rider and unlock MEETUP_VERIFIED."""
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
    submitted_code = str(body.get("meetup_code") or body.get("code") or "").strip()

    if not pool_id:
        return _response(400, {"error": "pool_id is required"})
    if len(submitted_code) != 4 or not submitted_code.isdigit():
        return _response(400, {"error": "A valid 4-digit meetup_code is required"})

    pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
    if not pool:
        return _response(404, {"error": "Pool not found"})

    rider_ids = list(pool.get("rider_ids") or [])
    if user_id not in rider_ids:
        return _response(403, {"error": "Forbidden: you are not a member of this pool"})

    current_status = pool.get("status")
    if current_status == "MEETUP_VERIFIED":
        return _response(200, {"pool": pool, "meetup_verified": True})

    if current_status != "CAPTAIN_CLAIMED":
        return _response(
            409,
            {"error": f"Meetup verification requires CAPTAIN_CLAIMED status (current: {current_status})"},
        )

    if user_id == pool.get("captain_id") and len(rider_ids) > 1:
        return _response(403, {"error": "A co-rider must enter the 4-digit meetup code at the gate"})

    expected_code = str(pool.get("meetup_code") or "").strip()
    if not expected_code or submitted_code != expected_code:
        return _response(400, {"error": "Incorrect 4-digit meetup code"})

    now_ms = int(time.time() * 1000)
    now_sec = int(time.time())

    try:
        resp = _pools_table.update_item(
            Key={"pool_id": pool_id},
            UpdateExpression=(
                "SET #status = :verified_status, "
                "meetup_verified_at = :verified_at, "
                "meetup_verified_by = :verified_by, "
                "captain_timeout_at = :null_val, "
                "#ttl = :new_ttl"
            ),
            ConditionExpression="attribute_exists(pool_id) AND #status = :claimed_status",
            ExpressionAttributeNames={
                "#status": "status",
                "#ttl": "ttl",
            },
            ExpressionAttributeValues={
                ":verified_status": "MEETUP_VERIFIED",
                ":verified_at": now_ms,
                ":verified_by": user_id,
                ":null_val": None,
                ":new_ttl": now_sec + POOL_TTL_SECONDS,
                ":claimed_status": "CAPTAIN_CLAIMED",
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            refreshed = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
            if refreshed and refreshed.get("status") == "MEETUP_VERIFIED":
                return _response(200, {"pool": refreshed, "meetup_verified": True})
            return _response(409, {"error": "Pool state changed; please refresh"})
        raise

    return _response(
        200,
        {
            "pool": resp["Attributes"],
            "meetup_verified": True,
        },
    )

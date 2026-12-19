"""Lambda handler for POST /verify-meetup (4-digit gate meetup handshake)."""

import base64
import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
POOL_TTL_SECONDS = 3600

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


def _reset_no_shows(rider_ids: list[str]) -> None:
    for rider_id in rider_ids:
        try:
            _users_table.update_item(
                Key={"user_id": rider_id},
                UpdateExpression="SET consecutive_no_shows = :zero",
                ExpressionAttributeValues={":zero": 0},
            )
        except ClientError:
            continue


def _meetup_response(
    pool: dict[str, Any],
    rider_ids: list[str],
    meetup_verified: bool,
) -> dict[str, Any]:
    verified_set = set(pool.get("verified_riders") or [])
    total_riders = len(rider_ids)
    verified_count = sum(1 for rider_id in rider_ids if rider_id in verified_set)
    complete = bool(
        pool.get("status") == "MEETUP_VERIFIED"
        or (meetup_verified and total_riders > 0 and verified_count >= total_riders)
    )
    return _response(
        200,
        {
            "pool": pool,
            "meetup_verified": complete,
            "verified_riders": sorted(verified_set),
            "verified_count": verified_count,
            "total_riders": total_riders,
            "status": pool.get("status"),
        },
    )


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
        _reset_no_shows(rider_ids)
        return _meetup_response(pool, rider_ids, True)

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
    captain_id = str(pool.get("captain_id") or "").strip()

    riders_to_verify = {user_id}
    if captain_id and captain_id in rider_ids:
        riders_to_verify.add(captain_id)

    try:
        resp = _pools_table.update_item(
            Key={"pool_id": pool_id},
            UpdateExpression="ADD verified_riders :riders",
            ConditionExpression="attribute_exists(pool_id) AND #status = :claimed_status",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":riders": riders_to_verify,
                ":claimed_status": "CAPTAIN_CLAIMED",
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            refreshed = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
            if refreshed and refreshed.get("status") == "MEETUP_VERIFIED":
                return _meetup_response(refreshed, rider_ids, True)
            return _response(409, {"error": "Pool state changed; please refresh"})
        raise

    updated_pool = resp["Attributes"]
    verified_set = set(updated_pool.get("verified_riders") or [])
    total_riders = len(rider_ids)
    verified_count = sum(1 for rider_id in rider_ids if rider_id in verified_set)
    all_verified = total_riders > 0 and verified_count >= total_riders

    if not all_verified:
        return _meetup_response(updated_pool, rider_ids, False)

    try:
        final_resp = _pools_table.update_item(
            Key={"pool_id": pool_id},
            UpdateExpression=(
                "SET #status = :verified_status, "
                "meetup_verified_at = :verified_at, "
                "meetup_verified_by = :verified_by, "
                "captain_timeout_at = :null_val, "
                "no_show_votes = :empty_votes, "
                "keep_waiting_votes = :empty_votes, "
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
                ":empty_votes": [],
                ":new_ttl": now_sec + POOL_TTL_SECONDS,
                ":claimed_status": "CAPTAIN_CLAIMED",
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            refreshed = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
            if refreshed and refreshed.get("status") == "MEETUP_VERIFIED":
                return _meetup_response(refreshed, rider_ids, True)
            return _response(409, {"error": "Pool state changed; please refresh"})
        raise

    _reset_no_shows(rider_ids)
    return _meetup_response(final_resp["Attributes"], rider_ids, True)

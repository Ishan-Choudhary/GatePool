"""Lambda handler for POST /driver-cancelled & 4-min Captain meetup timeout check."""

import base64
import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
POOL_TTL_SECONDS = 3600
BAN_STRIKE_THRESHOLD = 2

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


def _apply_no_show_strike(user_id: str) -> None:
    if not user_id:
        return
    resp = _users_table.update_item(
        Key={"user_id": user_id},
        UpdateExpression="SET strikes = if_not_exists(strikes, :zero) + :one",
        ExpressionAttributeValues={":zero": 0, ":one": 1},
        ReturnValues="ALL_NEW",
    )
    strikes = int(resp.get("Attributes", {}).get("strikes", 0))
    if strikes >= BAN_STRIKE_THRESHOLD:
        _users_table.update_item(
            Key={"user_id": user_id},
            UpdateExpression="SET banned = :true_val",
            ExpressionAttributeValues={":true_val": True},
        )


def _revert_pool_to_matched(pool: dict[str, Any], now_sec: int) -> dict[str, Any] | None:
    try:
        resp = _pools_table.update_item(
            Key={"pool_id": pool["pool_id"]},
            UpdateExpression=(
                "SET #status = :matched, "
                "captain_id = :null_val, "
                "locked_fare = :null_val, "
                "per_rider_fare = :null_val, "
                "vehicle_no = :null_val, "
                "screenshot_s3_key = :null_val, "
                "surge_required = :false_val, "
                "surge_confirmed = :false_val, "
                "surge_confirm_votes = :empty_list, "
                "no_show_votes = :empty_list, "
                "keep_waiting_votes = :empty_list, "
                "captain_claimed_at = :null_val, "
                "captain_timeout_at = :null_val, "
                "expires_at = :null_val, "
                "#ttl = :new_ttl "
                "REMOVE verified_riders"
            ),
            ConditionExpression="attribute_exists(pool_id) AND #status = :claimed",
            ExpressionAttributeNames={
                "#status": "status",
                "#ttl": "ttl",
            },
            ExpressionAttributeValues={
                ":matched": "MATCHED",
                ":null_val": None,
                ":false_val": False,
                ":empty_list": [],
                ":new_ttl": now_sec + POOL_TTL_SECONDS,
                ":claimed": "CAPTAIN_CLAIMED",
            },
            ReturnValues="ALL_NEW",
        )
        return resp["Attributes"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def _sweep_expired_captains() -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    now_sec = int(time.time())
    demoted_pools: list[str] = []

    query_kwargs: dict[str, Any] = {
        "IndexName": "StatusIndex",
        "KeyConditionExpression": Key("status").eq("CAPTAIN_CLAIMED"),
    }
    while True:
        page = _pools_table.query(**query_kwargs)
        for pool in page.get("Items", []):
            rider_ids = list(pool.get("rider_ids") or [])
            verified_riders = set(pool.get("verified_riders") or [])
            if any(rider_id not in verified_riders for rider_id in rider_ids):
                continue
            timeout_at = pool.get("captain_timeout_at")
            if timeout_at is None or now_ms < int(timeout_at):
                continue
            demoted_captain_id = pool.get("captain_id")
            updated = _revert_pool_to_matched(pool, now_sec)
            if updated:
                _apply_no_show_strike(demoted_captain_id)
                demoted_pools.append(pool["pool_id"])
        last_key = page.get("LastEvaluatedKey")
        if not last_key:
            break
        query_kwargs["ExclusiveStartKey"] = last_key

    return {"demoted_pools": demoted_pools, "checked_at_ms": now_ms}


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle POST /driver-cancelled and EventBridge 4-minute Captain timeout sweeps."""
    if "requestContext" not in event:
        return _sweep_expired_captains()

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

    pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
    if not pool:
        return _response(404, {"error": "Pool not found"})

    rider_ids = list(pool.get("rider_ids") or [])
    if user_id not in rider_ids:
        return _response(403, {"error": "Forbidden: you are not a member of this pool"})

    current_status = pool.get("status")
    if current_status == "MATCHED" and not pool.get("captain_id"):
        return _response(200, {"pool": pool, "reverted": False, "reason": "already_matched"})

    if current_status != "CAPTAIN_CLAIMED":
        return _response(
            409,
            {"error": f"Driver cancellation is only valid in CAPTAIN_CLAIMED (current: {current_status})"},
        )

    now_ms = int(time.time() * 1000)
    now_sec = int(time.time())
    captain_id = pool.get("captain_id")
    timeout_at = pool.get("captain_timeout_at")
    is_timeout = timeout_at is not None and now_ms >= int(timeout_at)

    if user_id != captain_id and not is_timeout:
        remaining_sec = max(1, (int(timeout_at) - now_ms) // 1000) if timeout_at else 240
        return _response(
            409,
            {
                "error": (
                    f"Only the Captain can cancel before the 4-minute meetup timeout "
                    f"({remaining_sec}s remaining)."
                )
            },
        )

    updated_pool = _revert_pool_to_matched(pool, now_sec)
    if not updated_pool:
        refreshed = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
        return _response(200, {"pool": refreshed, "reverted": False})

    # Apply 1 no-show strike only when demoted due to 4-minute timeout by a co-rider.
    strike_applied = False
    if user_id != captain_id and is_timeout and captain_id:
        _apply_no_show_strike(captain_id)
        strike_applied = True

    return _response(
        200,
        {
            "pool": updated_pool,
            "reverted": True,
            "reason": "captain_timeout" if strike_applied else "driver_cancelled",
            "strike_applied": strike_applied,
        },
    )

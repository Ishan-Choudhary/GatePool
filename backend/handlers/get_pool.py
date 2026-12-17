"""Lambda handler for GET /pool/{id} (ephemeral pool state & polling endpoint)."""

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


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Return authoritative pool state for an active pool member."""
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

    pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
    if not pool:
        return _response(404, {"error": "Pool not found"})

    now_sec = int(time.time())
    ttl = pool.get("ttl")
    if ttl is not None and int(ttl) <= now_sec:
        return _response(410, {"error": "Pool has expired"})

    rider_ids = pool.get("rider_ids") or []
    if user_id not in rider_ids:
        return _response(403, {"error": "Forbidden: you are not a member of this pool"})

    now_ms = int(time.time() * 1000)
    timeout_at = pool.get("captain_timeout_at")
    if (
        pool.get("status") == "CAPTAIN_CLAIMED"
        and timeout_at is not None
        and now_ms >= int(timeout_at)
    ):
        demoted_captain_id = pool.get("captain_id")
        try:
            resp = _pools_table.update_item(
                Key={"pool_id": pool_id},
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
                    "captain_claimed_at = :null_val, "
                    "captain_timeout_at = :null_val, "
                    "#ttl = :new_ttl"
                ),
                ConditionExpression="attribute_exists(pool_id) AND #status = :claimed",
                ExpressionAttributeNames={"#status": "status", "#ttl": "ttl"},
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
            pool = resp["Attributes"]
            if demoted_captain_id:
                user_resp = _users_table.update_item(
                    Key={"user_id": demoted_captain_id},
                    UpdateExpression="SET strikes = if_not_exists(strikes, :zero) + :one",
                    ExpressionAttributeValues={":zero": 0, ":one": 1},
                    ReturnValues="ALL_NEW",
                )
                if int(user_resp.get("Attributes", {}).get("strikes", 0)) >= BAN_STRIKE_THRESHOLD:
                    _users_table.update_item(
                        Key={"user_id": demoted_captain_id},
                        UpdateExpression="SET banned = :true_val",
                        ExpressionAttributeValues={":true_val": True},
                    )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item", pool)
            else:
                raise

    return _response(
        200,
        {
            "pool": pool,
            "server_now_ms": now_ms,
        },
    )

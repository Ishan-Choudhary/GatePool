"""Lambda handler for POST /strike (max 1 strike/rider/pool, 2 no-shows = ban, fare fraud = instant ban)."""

import base64
import json
import os
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
BAN_STRIKE_THRESHOLD = 2

STRIKEABLE_STATUSES = {"CAPTAIN_CLAIMED", "MEETUP_VERIFIED", "SETTLED"}
NO_SHOW_REASONS = {"NO_SHOW", "NON_PAYMENT"}
FRAUD_REASONS = {"FARE_FRAUD", "DISPUTE_FARE"}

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


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Enforce max 1 strike per reported_users per pool; 2 strikes = ban; fare fraud = instant ban."""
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
    target_user_id = (body.get("target_user_id") or body.get("reported_user_id") or "").strip()
    reason = (body.get("reason") or "NO_SHOW").strip().upper()

    if not pool_id:
        return _response(400, {"error": "pool_id is required"})
    if not target_user_id:
        return _response(400, {"error": "target_user_id is required"})
    if target_user_id == user_id:
        return _response(400, {"error": "You cannot report yourself"})
    if reason not in NO_SHOW_REASONS and reason not in FRAUD_REASONS:
        return _response(
            400,
            {"error": "reason must be NO_SHOW, NON_PAYMENT, FARE_FRAUD, or DISPUTE_FARE"},
        )

    pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
    if not pool:
        return _response(404, {"error": "Pool not found"})

    rider_ids = list(pool.get("rider_ids") or [])
    if user_id not in rider_ids:
        return _response(403, {"error": "Forbidden: you are not a member of this pool"})
    if target_user_id not in rider_ids:
        return _response(400, {"error": "target_user_id is not a member of this pool"})

    if pool.get("status") not in STRIKEABLE_STATUSES:
        return _response(
            409,
            {"error": "Strikes can only be issued after Captain has claimed a ride"},
        )

    if target_user_id in (pool.get("reported_users") or []):
        return _response(
            409,
            {"error": "This rider has already been reported in this pool (max 1 strike per pool)"},
        )

    try:
        pool_resp = _pools_table.update_item(
            Key={"pool_id": pool_id},
            UpdateExpression=(
                "SET reported_users = list_append(if_not_exists(reported_users, :empty), :target)"
            ),
            ConditionExpression=(
                "attribute_exists(pool_id) "
                "AND (attribute_not_exists(reported_users) OR NOT contains(reported_users, :target_uid))"
            ),
            ExpressionAttributeValues={
                ":empty": [],
                ":target": [target_user_id],
                ":target_uid": target_user_id,
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _response(
                409,
                {"error": "This rider has already been reported in this pool (max 1 strike per pool)"},
            )
        raise

    is_fraud = reason in FRAUD_REASONS
    user_resp = _users_table.update_item(
        Key={"user_id": target_user_id},
        UpdateExpression="SET strikes = if_not_exists(strikes, :zero) + :one",
        ExpressionAttributeValues={":zero": 0, ":one": 1},
        ReturnValues="ALL_NEW",
    )
    updated_user = user_resp.get("Attributes", {})
    new_strikes = int(updated_user.get("strikes", 1))
    should_ban = is_fraud or new_strikes >= BAN_STRIKE_THRESHOLD

    if should_ban and not updated_user.get("banned"):
        ban_resp = _users_table.update_item(
            Key={"user_id": target_user_id},
            UpdateExpression="SET banned = :true_val",
            ExpressionAttributeValues={":true_val": True},
            ReturnValues="ALL_NEW",
        )
        updated_user = ban_resp.get("Attributes", updated_user)

    return _response(
        200,
        {
            "reported_user_id": target_user_id,
            "reason": reason,
            "strikes": new_strikes,
            "banned": bool(updated_user.get("banned", should_ban)),
            "pool": pool_resp["Attributes"],
        },
    )

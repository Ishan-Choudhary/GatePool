"""Lambda handler for GET /me/active-pool (session & active pool recovery)."""

import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
ALLOWED_DOMAINS = tuple(
    p.strip().lower()
    for p in os.environ.get("ALLOWED_DOMAINS", ".edu.in,.ac.in,@nmims.edu.in,@nmims.in,@svkm.ac.in").split(",")
    if p.strip()
)

ACTIVE_STATUSES = (
    "SEARCHING",
    "PARTIAL_OPEN",
    "MATCHED",
    "CAPTAIN_CLAIMED",
    "MEETUP_VERIFIED",
)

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


def _is_institutional_email(email: str) -> bool:
    normalized = (email or "").strip().lower()
    if "@" not in normalized or normalized.count("@") != 1:
        return False
    local_part, domain = normalized.split("@", 1)
    if not local_part or not domain:
        return False
    for rule in ALLOWED_DOMAINS:
        if rule.startswith("@") and f"@{domain}" == rule:
            return True
        if rule.startswith(".") and domain.endswith(rule) and len(domain) > len(rule):
            return True
    return False


def _pool_contains_user(pool: dict[str, Any], user_id: str) -> bool:
    if user_id in (pool.get("rider_ids") or []):
        return True
    for rider in pool.get("riders") or []:
        if isinstance(rider, dict) and rider.get("user_id") == user_id:
            return True
        if rider == user_id:
            return True
    return False


def _is_pool_alive(pool: dict[str, Any], now_sec: int) -> bool:
    if pool.get("status") not in ACTIVE_STATUSES:
        return False
    ttl = pool.get("ttl")
    if ttl is not None and int(ttl) <= now_sec:
        return False
    return True


def _ensure_user_record(user_id: str, email: str) -> dict[str, Any]:
    resp = _users_table.get_item(Key={"user_id": user_id})
    user = resp.get("Item")
    if user:
        return user

    now_ms = int(time.time() * 1000)
    new_user = {
        "user_id": user_id,
        "email": email,
        "gender": None,
        "verified": _is_institutional_email(email),
        "payment_pref": "UPI",
        "upi_id": "",
        "strikes": 0,
        "banned": False,
        "consecutive_no_shows": 0,
        "cooldown_until": 0,
        "active_pool_id": None,
        "created_at": now_ms,
    }
    _users_table.put_item(
        Item=new_user,
        ConditionExpression="attribute_not_exists(user_id)",
    )
    return new_user


def _find_active_pool(user: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    now_sec = int(time.time())
    hint_pool_id = user.get("active_pool_id")

    if hint_pool_id:
        pool_resp = _pools_table.get_item(Key={"pool_id": hint_pool_id})
        pool = pool_resp.get("Item")
        if pool and _is_pool_alive(pool, now_sec) and _pool_contains_user(pool, user_id):
            return pool

    for status in ACTIVE_STATUSES:
        query_kwargs: dict[str, Any] = {
            "IndexName": "StatusIndex",
            "KeyConditionExpression": Key("status").eq(status),
            "ScanIndexForward": False,
        }
        while True:
            page = _pools_table.query(**query_kwargs)
            for pool in page.get("Items", []):
                if _is_pool_alive(pool, now_sec) and _pool_contains_user(pool, user_id):
                    return pool
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key

    return None


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Return authenticated user's profile and active pool (if any) for session recovery."""
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    user_id = claims.get("sub")
    if not user_id:
        return _response(401, {"error": "Unauthorized: missing Cognito sub claim"})

    email = (claims.get("email") or "").strip().lower()
    try:
        user = _ensure_user_record(user_id, email)
    except _dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
        user = _users_table.get_item(Key={"user_id": user_id}).get("Item", {"user_id": user_id})

    active_pool = _find_active_pool(user, user_id)

    # Clear stale active_pool_id pointer if no live pool exists.
    if user.get("active_pool_id") and (not active_pool or active_pool.get("pool_id") != user.get("active_pool_id")):
        new_pool_id = active_pool.get("pool_id") if active_pool else None
        _users_table.update_item(
            Key={"user_id": user_id},
            UpdateExpression="SET active_pool_id = :pid",
            ExpressionAttributeValues={":pid": new_pool_id},
        )
        user["active_pool_id"] = new_pool_id

    return _response(
        200,
        {
            "user": user,
            "active_pool": active_pool,
        },
    )

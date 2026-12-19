"""Lambda handler for POST /match (Captain-First queue, strict partition, idempotency)."""

import base64
import json
import os
import random
import time
import uuid
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
ALLOWED_DOMAINS = tuple(
    p.strip().lower()
    for p in os.environ.get("ALLOWED_DOMAINS", ".edu.in,.ac.in,@nmims.edu.in,@nmims.in,@svkm.ac.in").split(",")
    if p.strip()
)

VALID_HUBS = {"GUNDAVALI_METRO", "DN_NAGAR_METRO", "ANDHERI_STATION"}
ACTIVE_STATUSES = (
    "SEARCHING",
    "PARTIAL_OPEN",
    "MATCHED",
    "CAPTAIN_CLAIMED",
    "MEETUP_VERIFIED",
)
FIVE_MINUTES_MS = 5 * 60 * 1000
POOL_TTL_SECONDS = 3600
MAX_MATCH_ATTEMPTS = 8

_dynamodb = boto3.resource("dynamodb")
_users_table = _dynamodb.Table(USERS_TABLE)
_pools_table = _dynamodb.Table(POOLS_TABLE)
_rng = random.SystemRandom()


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


def _ensure_user(user_id: str, email: str) -> dict[str, Any]:
    resp = _users_table.get_item(Key={"user_id": user_id})
    user = resp.get("Item")
    if user:
        effective_email = email or (user.get("email") or "").strip().lower()
        institutional = _is_institutional_email(effective_email)
        already_verified = bool(user.get("verified") or user.get("is_verified"))
        if (institutional or already_verified) and not (
            user.get("verified") and user.get("is_verified")
        ):
            _users_table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET verified = :verified, is_verified = :verified",
                ExpressionAttributeValues={":verified": True},
            )
            user["verified"] = True
            user["is_verified"] = True
        return user

    now_ms = int(time.time() * 1000)
    institutional = _is_institutional_email(email)
    new_user = {
        "user_id": user_id,
        "email": email,
        "gender": None,
        "verified": institutional,
        "is_verified": institutional,
        "payment_pref": "UPI",
        "upi_id": "",
        "strikes": 0,
        "banned": False,
        "consecutive_no_shows": 0,
        "cooldown_until": 0,
        "active_pool_id": None,
        "created_at": now_ms,
    }
    try:
        _users_table.put_item(
            Item=new_user,
            ConditionExpression="attribute_not_exists(user_id)",
        )
        return new_user
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _users_table.get_item(Key={"user_id": user_id}).get("Item", new_user)
        raise


def _is_pool_alive(pool: dict[str, Any], now_sec: int) -> bool:
    if pool.get("status") not in ACTIVE_STATUSES:
        return False
    ttl = pool.get("ttl")
    if ttl is not None and int(ttl) <= now_sec:
        return False
    return True


def _find_user_active_pool(user: dict[str, Any], user_id: str, now_sec: int) -> dict[str, Any] | None:
    hint_id = user.get("active_pool_id")
    if hint_id:
        pool = _pools_table.get_item(Key={"pool_id": hint_id}).get("Item")
        if pool and _is_pool_alive(pool, now_sec) and user_id in (pool.get("rider_ids") or []):
            return pool

    for status in ACTIVE_STATUSES:
        query_kwargs: dict[str, Any] = {
            "IndexName": "StatusIndex",
            "KeyConditionExpression": Key("status").eq(status),
            "ScanIndexForward": True,
        }
        while True:
            page = _pools_table.query(**query_kwargs)
            for pool in page.get("Items", []):
                if _is_pool_alive(pool, now_sec) and user_id in (pool.get("rider_ids") or []):
                    return pool
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
    return None


def _query_open_candidates(
    gate: str,
    hub: str,
    women_only: bool,
    user_id: str,
    now_sec: int,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for status in ("PARTIAL_OPEN", "SEARCHING"):
        query_kwargs: dict[str, Any] = {
            "IndexName": "StatusIndex",
            "KeyConditionExpression": Key("status").eq(status),
            "ScanIndexForward": True,
        }
        while True:
            page = _pools_table.query(**query_kwargs)
            for pool in page.get("Items", []):
                if not _is_pool_alive(pool, now_sec):
                    continue
                if pool.get("gate") != gate or pool.get("hub") != hub:
                    continue
                if bool(pool.get("women_only", False)) != women_only:
                    continue
                if user_id in (pool.get("excluded_users") or []):
                    continue
                if user_id in (pool.get("rider_ids") or []):
                    continue
                if len(pool.get("riders") or []) >= int(pool.get("target_size", 3)):
                    continue
                candidates.append(pool)
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key

    # Sort order:
    # 1. priority=1 Captain-First pools first
    # 2. PARTIAL_OPEN (2/3) before SEARCHING (1/3) so rooms fill fastest
    # 3. Oldest created_at first (FIFO)
    candidates.sort(
        key=lambda p: (
            -int(p.get("priority", 0)),
            0 if p.get("status") == "PARTIAL_OPEN" else 1,
            int(p.get("created_at", 0)),
        )
    )
    return candidates


def _build_rider_entry(user: dict[str, Any], now_ms: int) -> dict[str, Any]:
    return {
        "user_id": user["user_id"],
        "email": user.get("email") or "",
        "gender": user.get("gender"),
        "payment_pref": user.get("payment_pref") or "UPI",
        "upi_id": user.get("upi_id") or "",
        "paid": False,
        "joined_at": now_ms,
    }


def _try_join_pool(
    pool: dict[str, Any],
    rider_entry: dict[str, Any],
    priority: int,
    now_ms: int,
    now_sec: int,
) -> dict[str, Any] | None:
    user_id = rider_entry["user_id"]
    current_count = len(pool.get("riders") or [])
    target_size = int(pool.get("target_size", 3))
    new_count = current_count + 1
    expected_status = pool["status"]

    if new_count >= target_size:
        new_status = "MATCHED"
        new_expires_at = None
        new_meetup_code = pool.get("meetup_code") or f"{_rng.randint(0, 9999):04d}"
    elif new_count == 2:
        new_status = "PARTIAL_OPEN"
        new_expires_at = pool.get("expires_at") or (now_ms + FIVE_MINUTES_MS)
        new_meetup_code = None
    else:
        new_status = "SEARCHING"
        new_expires_at = None
        new_meetup_code = None

    new_priority = max(int(pool.get("priority", 0)), priority)
    captain_id = pool.get("captain_id")
    if priority == 1 and not captain_id:
        captain_id = user_id

    try:
        resp = _pools_table.update_item(
            Key={"pool_id": pool["pool_id"]},
            UpdateExpression=(
                "SET riders = list_append(riders, :new_rider), "
                "rider_ids = list_append(rider_ids, :new_uid), "
                "#status = :new_status, "
                "expires_at = :expires_at, "
                "meetup_code = :meetup_code, "
                "priority = :new_priority, "
                "captain_id = :captain_id, "
                "#ttl = :new_ttl"
            ),
            ConditionExpression=(
                "attribute_exists(pool_id) AND #status = :expected_status "
                "AND size(riders) < target_size "
                "AND NOT contains(rider_ids, :uid) "
                "AND NOT contains(excluded_users, :uid)"
            ),
            ExpressionAttributeNames={
                "#status": "status",
                "#ttl": "ttl",
            },
            ExpressionAttributeValues={
                ":new_rider": [rider_entry],
                ":new_uid": [user_id],
                ":new_status": new_status,
                ":expires_at": new_expires_at,
                ":meetup_code": new_meetup_code,
                ":new_priority": new_priority,
                ":captain_id": captain_id,
                ":new_ttl": now_sec + POOL_TTL_SECONDS,
                ":expected_status": expected_status,
                ":uid": user_id,
            },
            ReturnValues="ALL_NEW",
        )
        return resp["Attributes"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def _create_new_pool(
    gate: str,
    hub: str,
    women_only: bool,
    priority: int,
    rider_entry: dict[str, Any],
    now_ms: int,
    now_sec: int,
) -> dict[str, Any]:
    user_id = rider_entry["user_id"]
    pool_id = uuid.uuid4().hex[:12]
    pool_item = {
        "pool_id": pool_id,
        "gate": gate,
        "hub": hub,
        "women_only": women_only,
        "priority": priority,
        "target_size": 3,
        "status": "SEARCHING",
        "riders": [rider_entry],
        "rider_ids": [user_id],
        "depart_two_votes": [],
        "keep_waiting_votes": [],
        "excluded_users": [],
        "reported_users": [],
        "meetup_code": None,
        "captain_id": user_id if priority == 1 else None,
        "locked_fare": None,
        "vehicle_no": None,
        "messages": [],
        "expires_at": None,
        "created_at": now_ms,
        "ttl": now_sec + POOL_TTL_SECONDS,
    }
    _pools_table.put_item(
        Item=pool_item,
        ConditionExpression="attribute_not_exists(pool_id)",
    )
    return pool_item


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Match student into Captain-First / FIFO pool or seed a new pool idempotently."""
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
        body = _parse_body(event)
    except (ValueError, json.JSONDecodeError):
        return _response(400, {"error": "Invalid JSON body"})

    gate = (body.get("gate") or "MPSTME Main Gate").strip()
    hub = (body.get("hub") or "").strip().upper()
    women_only = bool(body.get("women_only", False))
    priority = 1 if int(body.get("priority", 0)) == 1 else 0

    if not gate:
        return _response(400, {"error": "gate is required"})
    if hub not in VALID_HUBS:
        return _response(
            400,
            {"error": f"Invalid hub. Must be one of: {', '.join(sorted(VALID_HUBS))}"},
        )

    user = _ensure_user(user_id, email)

    if user.get("banned"):
        return _response(403, {"error": "Account suspended due to repeated strikes."})

    cooldown_until = int(user.get("cooldown_until") or 0)
    if cooldown_until > int(time.time() * 1000):
        return _response(
            403,
            {
                "error": "Account cooling down after 4 consecutive no-shows. Please try again later.",
                "consecutive_no_shows": int(user.get("consecutive_no_shows") or 0),
                "cooldown_until": cooldown_until,
            },
        )

    if not (user.get("verified") or user.get("is_verified")):
        return _response(403, {"error": "Student verification required before joining a pool."})

    # Enforce strict partition against authoritative DynamoDB gender (prevent spoofing).
    if women_only and user.get("gender") != "F":
        return _response(
            403,
            {"error": "Women-Only pool partition is restricted to verified female riders."},
        )

    now_sec = int(time.time())
    now_ms = int(time.time() * 1000)

    # Idempotency: return active pool if user is already queued or matched.
    existing_pool = _find_user_active_pool(user, user_id, now_sec)
    if existing_pool:
        if user.get("active_pool_id") != existing_pool["pool_id"]:
            _users_table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET active_pool_id = :pid",
                ExpressionAttributeValues={":pid": existing_pool["pool_id"]},
            )
        return _response(200, {"pool": existing_pool, "idempotent": True})

    rider_entry = _build_rider_entry(user, now_ms)
    joined_pool: dict[str, Any] | None = None

    for attempt in range(MAX_MATCH_ATTEMPTS):
        candidates = _query_open_candidates(gate, hub, women_only, user_id, now_sec)
        if not candidates:
            break
        # Try top candidate; on optimistic lock contention, refresh candidates.
        for candidate in candidates[:3]:
            joined_pool = _try_join_pool(candidate, rider_entry, priority, now_ms, now_sec)
            if joined_pool:
                break
        if joined_pool:
            break
        # Brief backoff check only via loop iteration if contention occurred.
        if attempt == MAX_MATCH_ATTEMPTS - 1:
            break

    if not joined_pool:
        joined_pool = _create_new_pool(gate, hub, women_only, priority, rider_entry, now_ms, now_sec)

    _users_table.update_item(
        Key={"user_id": user_id},
        UpdateExpression="SET active_pool_id = :pid",
        ExpressionAttributeValues={":pid": joined_pool["pool_id"]},
    )

    return _response(200, {"pool": joined_pool, "idempotent": False})

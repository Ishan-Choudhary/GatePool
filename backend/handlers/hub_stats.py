"""Lambda handler for GET /hubs/stats (live active rider counts per transit hub)."""

import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

POOLS_TABLE = os.environ["POOLS_TABLE"]

HUBS = (
    "GUNDAVALI_METRO",
    "DN_NAGAR_METRO",
    "ANDHERI_STATION",
)
ACTIVE_STATUSES = (
    "SEARCHING",
    "PARTIAL_OPEN",
    "MATCHED",
    "CAPTAIN_CLAIMED",
    "MEETUP_VERIFIED",
)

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


def _parse_women_only(event: dict[str, Any]) -> bool | None:
    params = event.get("queryStringParameters") or {}
    raw = params.get("women_only")
    if raw is None or str(raw).strip() == "":
        return None

    value = str(raw).strip().lower()
    if value in ("true", "1", "yes"):
        return True
    if value in ("false", "0", "no"):
        return False
    raise ValueError("women_only must be true or false")


def _is_active_pool(pool: dict[str, Any], now_sec: int) -> bool:
    if pool.get("status") not in ACTIVE_STATUSES:
        return False
    ttl = pool.get("ttl")
    if ttl is not None and int(ttl) <= now_sec:
        return False
    return True


def _active_pools(now_sec: int):
    for status in ACTIVE_STATUSES:
        query_kwargs: dict[str, Any] = {
            "IndexName": "StatusIndex",
            "KeyConditionExpression": Key("status").eq(status),
        }
        while True:
            page = _pools_table.query(**query_kwargs)
            for pool in page.get("Items", []):
                if _is_active_pool(pool, now_sec):
                    yield pool
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key


def _rider_count(pool: dict[str, Any]) -> int:
    riders = pool.get("riders")
    if isinstance(riders, list):
        return len(riders)
    rider_ids = pool.get("rider_ids")
    if isinstance(rider_ids, list):
        return len(rider_ids)
    return 0


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Return live active rider counts per hub, optionally filtered by women_only."""
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    if not claims.get("sub"):
        return _response(401, {"error": "Unauthorized: missing Cognito sub claim"})

    try:
        women_only = _parse_women_only(event)
    except ValueError as exc:
        return _response(400, {"error": str(exc)})

    now_sec = int(time.time())
    hub_counts = {hub: 0 for hub in HUBS}

    for pool in _active_pools(now_sec):
        hub = pool.get("hub")
        if hub not in hub_counts:
            continue
        if women_only is not None and bool(pool.get("women_only", False)) != women_only:
            continue
        hub_counts[hub] += _rider_count(pool)

    return _response(200, {"hub_counts": hub_counts})

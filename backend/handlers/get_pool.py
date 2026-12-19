"""Lambda handler for GET /pool/{id} (ephemeral pool state & polling endpoint)."""

import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3

import fit_photos

POOLS_TABLE = os.environ["POOLS_TABLE"]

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

    fit_photos.add_view_urls(pool)

    return _response(
        200,
        {
            "pool": pool,
            "server_now_ms": now_ms,
        },
    )

"""Lambda handler for POST /keep-waiting (retains 2/3 room and resets 5-min timer)."""

import base64
import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

POOLS_TABLE = os.environ["POOLS_TABLE"]
FIVE_MINUTES_MS = 5 * 60 * 1000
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
    """Record a rider's Keep Waiting vote; reset 5-min expires_at when all riders agree."""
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

    for _attempt in range(3):
        pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
        if not pool:
            return _response(404, {"error": "Pool not found"})

        rider_ids = list(pool.get("rider_ids") or [])
        if user_id not in rider_ids:
            return _response(403, {"error": "You are not a member of this pool"})

        if pool.get("status") != "PARTIAL_OPEN":
            return _response(
                409,
                {"error": "Keep Waiting is only applicable in PARTIAL_OPEN pools"},
            )

        votes = list(pool.get("keep_waiting_votes") or [])
        if user_id in votes:
            return _response(200, {"pool": pool, "timer_reset": False})

        new_votes = votes + [user_id]
        mutual_reset = len(rider_ids) >= 2 and all(rid in new_votes for rid in rider_ids)
        now_ms = int(time.time() * 1000)
        now_sec = int(time.time())

        if mutual_reset:
            stored_votes: list[str] = []
            new_expires_at = now_ms + FIVE_MINUTES_MS
        else:
            stored_votes = new_votes
            new_expires_at = pool.get("expires_at")

        try:
            resp = _pools_table.update_item(
                Key={"pool_id": pool_id},
                UpdateExpression=(
                    "SET keep_waiting_votes = :votes, "
                    "expires_at = :expires_at, "
                    "#ttl = :new_ttl"
                ),
                ConditionExpression=(
                    "attribute_exists(pool_id) AND #status = :expected_status "
                    "AND size(keep_waiting_votes) = :expected_vote_len "
                    "AND size(riders) = :expected_rider_len"
                ),
                ExpressionAttributeNames={
                    "#status": "status",
                    "#ttl": "ttl",
                },
                ExpressionAttributeValues={
                    ":votes": stored_votes,
                    ":expires_at": new_expires_at,
                    ":new_ttl": now_sec + POOL_TTL_SECONDS,
                    ":expected_status": "PARTIAL_OPEN",
                    ":expected_vote_len": len(votes),
                    ":expected_rider_len": len(rider_ids),
                },
                ReturnValues="ALL_NEW",
            )
            return _response(
                200,
                {
                    "pool": resp["Attributes"],
                    "timer_reset": mutual_reset,
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            raise

    return _response(409, {"error": "Concurrent update conflict; please retry"})

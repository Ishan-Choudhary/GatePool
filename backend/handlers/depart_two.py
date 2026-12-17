"""Lambda handler for POST /depart-two (mutual 2-rider lock for 50/50 split)."""

import base64
import json
import os
import random
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

POOLS_TABLE = os.environ["POOLS_TABLE"]
POOL_TTL_SECONDS = 3600

_dynamodb = boto3.resource("dynamodb")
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


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Record a rider's vote to depart with 2 and lock MATCHED when both riders agree."""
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

        status = pool.get("status")
        if status == "MATCHED" and int(pool.get("target_size", 3)) == 2:
            return _response(200, {"pool": pool, "locked": True})

        if status != "PARTIAL_OPEN" or len(rider_ids) != 2:
            return _response(
                409,
                {"error": "Depart-with-2 vote is only available when 2 riders are in PARTIAL_OPEN"},
            )

        votes = list(pool.get("depart_two_votes") or [])
        if user_id in votes:
            return _response(200, {"pool": pool, "locked": False})

        new_votes = votes + [user_id]
        mutual_lock = all(rid in new_votes for rid in rider_ids)
        now_sec = int(time.time())

        if mutual_lock:
            new_status = "MATCHED"
            new_target_size = 2
            new_expires_at = None
            new_meetup_code = pool.get("meetup_code") or f"{_rng.randint(0, 9999):04d}"
        else:
            new_status = "PARTIAL_OPEN"
            new_target_size = int(pool.get("target_size", 3))
            new_expires_at = pool.get("expires_at")
            new_meetup_code = pool.get("meetup_code")

        try:
            resp = _pools_table.update_item(
                Key={"pool_id": pool_id},
                UpdateExpression=(
                    "SET depart_two_votes = :votes, "
                    "#status = :new_status, "
                    "target_size = :target_size, "
                    "expires_at = :expires_at, "
                    "meetup_code = :meetup_code, "
                    "#ttl = :new_ttl"
                ),
                ConditionExpression=(
                    "attribute_exists(pool_id) AND #status = :expected_status "
                    "AND size(depart_two_votes) = :expected_vote_len "
                    "AND size(riders) = :expected_rider_len"
                ),
                ExpressionAttributeNames={
                    "#status": "status",
                    "#ttl": "ttl",
                },
                ExpressionAttributeValues={
                    ":votes": new_votes,
                    ":new_status": new_status,
                    ":target_size": new_target_size,
                    ":expires_at": new_expires_at,
                    ":meetup_code": new_meetup_code,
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
                    "locked": mutual_lock,
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            raise

    return _response(409, {"error": "Concurrent update conflict; please retry"})

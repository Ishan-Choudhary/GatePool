"""Lambda handler for POST /leave-room (zero penalty + appends to excluded_users)."""

import base64
import json
import os
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

import fit_photos

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
FIVE_MINUTES_MS = 5 * 60 * 1000
POOL_TTL_SECONDS = 3600
CLOSED_TTL_SECONDS = 300

LEAVABLE_STATUSES = {"SEARCHING", "PARTIAL_OPEN", "MATCHED"}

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
    """Leave a pool before Captain claim with zero strike penalty and exclude future re-match."""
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
            _users_table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET active_pool_id = :null_val",
                ExpressionAttributeValues={":null_val": None},
            )
            return _response(404, {"error": "Pool not found"})

        rider_ids = list(pool.get("rider_ids") or [])
        if user_id not in rider_ids:
            # Idempotent cleanup of user's active_pool_id if already absent from pool.
            _users_table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET active_pool_id = :null_val",
                ExpressionAttributeValues={":null_val": None},
            )
            return _response(200, {"left": True, "pool_id": pool_id, "strikes_added": 0})

        current_status = pool.get("status")
        now_sec = int(time.time())
        now_ms = int(time.time() * 1000)

        is_captain_claimed_leave = current_status == "CAPTAIN_CLAIMED"
        if is_captain_claimed_leave:
            meetup_deadline = (
                pool.get("meetup_deadline")
                or pool.get("expires_at")
                or pool.get("captain_timeout_at")
            )
            try:
                meetup_deadline_ms = (
                    int(meetup_deadline) if meetup_deadline is not None else None
                )
            except (TypeError, ValueError):
                meetup_deadline_ms = None
            if meetup_deadline_ms is None or now_ms < meetup_deadline_ms:
                return _response(
                    409,
                    {"error": "Cannot leave room after Captain has claimed a ride."},
                )
        elif current_status not in LEAVABLE_STATUSES:
            return _response(
                409,
                {"error": "Cannot leave room after Captain has claimed a ride."},
            )

        remaining_riders = [
            r for r in (pool.get("riders") or [])
            if (r.get("user_id") if isinstance(r, dict) else r) != user_id
        ]
        remaining_ids = [rid for rid in rider_ids if rid != user_id]
        excluded_users = list(pool.get("excluded_users") or [])
        if user_id not in excluded_users:
            excluded_users.append(user_id)

        depart_two_votes = (
            []
            if is_captain_claimed_leave
            else [v for v in (pool.get("depart_two_votes") or []) if v != user_id]
        )
        keep_waiting_votes: list[str] = []
        no_show_votes: list[dict[str, str]] = []
        surge_confirm_votes: list[str] = []

        captain_id = pool.get("captain_id")
        priority = int(pool.get("priority", 0))
        if is_captain_claimed_leave or captain_id == user_id:
            captain_id = None
            priority = 0

        remaining_count = len(remaining_ids)
        if remaining_count == 0:
            new_status = "CLOSED"
            new_expires_at = None
            new_meetup_code = None
            new_target_size = 3
            new_ttl = now_sec + CLOSED_TTL_SECONDS
        elif remaining_count == 1:
            new_status = "SEARCHING"
            new_expires_at = None
            new_meetup_code = None
            new_target_size = 3
            new_ttl = now_sec + POOL_TTL_SECONDS
        else:
            new_status = "PARTIAL_OPEN"
            new_expires_at = now_ms + FIVE_MINUTES_MS
            new_meetup_code = None
            new_target_size = 3
            new_ttl = now_sec + POOL_TTL_SECONDS

        set_parts = [
            "riders = :riders",
            "rider_ids = :rider_ids",
            "excluded_users = :excluded",
            "depart_two_votes = :depart_votes",
            "keep_waiting_votes = :keep_votes",
            "no_show_votes = :no_show_votes",
            "surge_confirm_votes = :surge_votes",
            "#status = :new_status",
            "target_size = :target_size",
            "expires_at = :expires_at",
            "meetup_code = :meetup_code",
            "captain_id = :captain_id",
            "priority = :priority",
            "#ttl = :new_ttl",
        ]
        expr_values = {
            ":riders": remaining_riders,
            ":rider_ids": remaining_ids,
            ":excluded": excluded_users,
            ":depart_votes": depart_two_votes,
            ":keep_votes": keep_waiting_votes,
            ":no_show_votes": no_show_votes,
            ":surge_votes": surge_confirm_votes,
            ":new_status": new_status,
            ":target_size": new_target_size,
            ":expires_at": new_expires_at,
            ":meetup_code": new_meetup_code,
            ":captain_id": captain_id,
            ":priority": priority,
            ":new_ttl": new_ttl,
            ":expected_status": current_status,
            ":expected_count": len(rider_ids),
        }
        if is_captain_claimed_leave:
            set_parts.extend(
                [
                    "captain_timeout_at = :null_val",
                    "captain_claimed_at = :null_val",
                    "locked_fare = :null_val",
                    "per_rider_fare = :null_val",
                    "vehicle_no = :null_val",
                    "screenshot_s3_key = :null_val",
                    "surge_required = :false_val",
                    "surge_confirmed = :false_val",
                    "meetup_verified_at = :null_val",
                    "meetup_verified_by = :null_val",
                ]
            )
            expr_values.update(
                {
                    ":null_val": None,
                    ":false_val": False,
                }
            )

        update_expression = (
            "SET "
            + ", ".join(set_parts)
            + " REMOVE verified_riders, meetup_deadline"
        )

        try:
            resp = _pools_table.update_item(
                Key={"pool_id": pool_id},
                UpdateExpression=update_expression,
                ConditionExpression=(
                    "attribute_exists(pool_id) AND #status = :expected_status "
                    "AND size(riders) = :expected_count"
                ),
                ExpressionAttributeNames={
                    "#status": "status",
                    "#ttl": "ttl",
                },
                ExpressionAttributeValues=expr_values,
                ReturnValues="ALL_NEW",
            )
            _users_table.update_item(
                Key={"user_id": user_id},
                UpdateExpression="SET active_pool_id = :null_val",
                ExpressionAttributeValues={":null_val": None},
            )
            if remaining_count == 0:
                fit_photos.delete_pool_photos(pool_id, rider_ids)
            else:
                fit_photos.delete_rider_photo(pool_id, user_id)
            return _response(
                200,
                {
                    "left": True,
                    "pool": resp["Attributes"],
                    "strikes_added": 0,
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            raise

    return _response(409, {"error": "Concurrent update conflict; please retry"})

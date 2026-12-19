"""Lambda handler for POST /settle (Pay-Before-You-Sit gated on MEETUP_VERIFIED)."""

import base64
import json
import os
import time
import urllib.parse
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

import fit_photos

USERS_TABLE = os.environ["USERS_TABLE"]
POOLS_TABLE = os.environ["POOLS_TABLE"]
POOL_TTL_SECONDS = 3600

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


def _build_upi_link(captain_upi: str, amount: Any, pool_id: str) -> str | None:
    if not captain_upi:
        return None
    params = urllib.parse.urlencode(
        {
            "pa": captain_upi,
            "pn": "GatePool Captain",
            "am": str(amount),
            "cu": "INR",
            "tn": f"GatePool-{pool_id}",
        }
    )
    return f"upi://pay?{params}"


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Mark rider payment settled strictly after MEETUP_VERIFIED handshake."""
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

    method = (body.get("method") or "UPI").strip().upper()
    if method not in ("UPI", "CASH"):
        return _response(400, {"error": "method must be 'UPI' or 'CASH'"})

    for _attempt in range(3):
        pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
        if not pool:
            return _response(404, {"error": "Pool not found"})

        rider_ids = list(pool.get("rider_ids") or [])
        if user_id not in rider_ids:
            return _response(403, {"error": "Forbidden: you are not a member of this pool"})

        current_status = pool.get("status")
        if current_status not in ("MEETUP_VERIFIED", "SETTLED"):
            return _response(
                403,
                {
                    "error": (
                        "Payment is strictly locked until the 4-digit Meetup Code is verified "
                        "at the gate (status must be MEETUP_VERIFIED)."
                    )
                },
            )

        captain_id = pool.get("captain_id")
        riders = list(pool.get("riders") or [])
        now_ms = int(time.time() * 1000)
        now_sec = int(time.time())

        captain_upi = ""
        updated_riders: list[dict[str, Any]] = []
        for rider in riders:
            entry = dict(rider) if isinstance(rider, dict) else {"user_id": rider}
            if entry.get("user_id") == captain_id:
                captain_upi = entry.get("upi_id") or ""
            if entry.get("user_id") == user_id:
                entry["paid"] = True
                entry["payment_method"] = method
                entry["paid_at"] = entry.get("paid_at") or now_ms
            updated_riders.append(entry)

        if not captain_upi and captain_id:
            captain_user = _users_table.get_item(Key={"user_id": captain_id}).get("Item") or {}
            captain_upi = captain_user.get("upi_id") or ""

        non_captain_riders = [
            r for r in updated_riders if r.get("user_id") != captain_id
        ]
        all_paid = all(bool(r.get("paid")) for r in non_captain_riders)
        new_status = "SETTLED" if all_paid else "MEETUP_VERIFIED"

        try:
            resp = _pools_table.update_item(
                Key={"pool_id": pool_id},
                UpdateExpression="SET riders = :riders, #status = :new_status, #ttl = :new_ttl",
                ConditionExpression="attribute_exists(pool_id) AND #status = :expected_status",
                ExpressionAttributeNames={
                    "#status": "status",
                    "#ttl": "ttl",
                },
                ExpressionAttributeValues={
                    ":riders": updated_riders,
                    ":new_status": new_status,
                    ":new_ttl": now_sec + POOL_TTL_SECONDS,
                    ":expected_status": current_status,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                continue
            raise

        # Clear user's active_pool_id once settled; if all paid, clear Captain's pointer too.
        _users_table.update_item(
            Key={"user_id": user_id},
            UpdateExpression="SET active_pool_id = :null_val",
            ExpressionAttributeValues={":null_val": None},
        )
        if all_paid and captain_id:
            _users_table.update_item(
                Key={"user_id": captain_id},
                UpdateExpression="SET active_pool_id = :null_val",
                ExpressionAttributeValues={":null_val": None},
            )
        if new_status == "SETTLED":
            rider_ids = [
                rider.get("user_id") if isinstance(rider, dict) else rider
                for rider in updated_riders
            ]
            fit_photos.delete_pool_photos(pool_id, rider_ids)

        per_rider_fare = pool.get("per_rider_fare") or pool.get("locked_fare") or 0
        return _response(
            200,
            {
                "pool": resp["Attributes"],
                "settled": True,
                "all_paid": all_paid,
                "captain_upi_id": captain_upi,
                "upi_deep_link": _build_upi_link(captain_upi, per_rider_fare, pool_id),
            },
        )

    return _response(409, {"error": "Concurrent update conflict; please retry"})

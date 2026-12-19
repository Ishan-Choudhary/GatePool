"""Lambda handler for POST /no-show (remove an unverified rider and depart with remaining riders)."""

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
POOL_TTL_SECONDS = 3600
CONSECUTIVE_NO_SHOW_LIMIT = 4
NO_SHOW_COOLDOWN_MS = 30 * 60 * 1000
ALLOWED_STATUSES = {"PARTIAL_OPEN", "MATCHED", "CAPTAIN_CLAIMED"}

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


def _reset_no_shows(rider_ids: list[str]) -> None:
    for rider_id in rider_ids:
        try:
            _users_table.update_item(
                Key={"user_id": rider_id},
                UpdateExpression="SET consecutive_no_shows = :zero",
                ExpressionAttributeValues={":zero": 0},
            )
        except ClientError:
            continue


def _eligible_no_show_voters(pool: dict[str, Any], target_user_id: str) -> list[str]:
    rider_ids = list(pool.get("rider_ids") or [])
    if pool.get("status") == "CAPTAIN_CLAIMED":
        verified_riders = set(pool.get("verified_riders") or [])
        captain_id = pool.get("captain_id")
        return [
            rider_id
            for rider_id in rider_ids
            if rider_id != target_user_id
            and (rider_id in verified_riders or rider_id == captain_id)
        ]
    return [rider_id for rider_id in rider_ids if rider_id != target_user_id]


def _increment_no_show(target_user_id: str, now_ms: int) -> tuple[int, int]:
    resp = _users_table.update_item(
        Key={"user_id": target_user_id},
        UpdateExpression=(
            "SET consecutive_no_shows = if_not_exists(consecutive_no_shows, :zero) + :one"
        ),
        ExpressionAttributeValues={":zero": 0, ":one": 1},
        ReturnValues="ALL_NEW",
    )
    attrs = resp.get("Attributes") or {}
    count = int(attrs.get("consecutive_no_shows") or 0)
    cooldown_until = int(attrs.get("cooldown_until") or 0)
    if count >= CONSECUTIVE_NO_SHOW_LIMIT:
        cooldown_until = now_ms + NO_SHOW_COOLDOWN_MS
        resp = _users_table.update_item(
            Key={"user_id": target_user_id},
            UpdateExpression="SET cooldown_until = :cooldown_until",
            ExpressionAttributeValues={":cooldown_until": cooldown_until},
            ReturnValues="ALL_NEW",
        )
        attrs = resp.get("Attributes") or attrs
        cooldown_until = int(attrs.get("cooldown_until") or cooldown_until)
    return count, cooldown_until


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Mark an unverified rider no-show, exclude them, and verify the remaining room."""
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
    target_user_id = (body.get("target_user_id") or body.get("user_id") or "").strip()
    if not pool_id:
        return _response(400, {"error": "pool_id is required"})
    if not target_user_id:
        return _response(400, {"error": "target_user_id is required"})
    if target_user_id == user_id:
        return _response(400, {"error": "You cannot mark yourself as a no-show"})

    pool = _pools_table.get_item(Key={"pool_id": pool_id}).get("Item")
    if not pool:
        return _response(404, {"error": "Pool not found"})

    rider_ids = list(pool.get("rider_ids") or [])
    if user_id not in rider_ids:
        return _response(403, {"error": "Forbidden: you are not a member of this pool"})
    if target_user_id not in rider_ids:
        return _response(400, {"error": "target_user_id is not a member of this pool"})

    current_status = pool.get("status")
    if current_status not in ALLOWED_STATUSES:
        return _response(
            409,
            {"error": f"No-show removal is not available in status '{current_status}'"},
        )

    verified_users = set(pool.get("verified_riders") or [])
    if (
        current_status == "CAPTAIN_CLAIMED"
        and user_id not in verified_users
        and user_id != pool.get("captain_id")
    ):
        return _response(
            403,
            {"error": "Only verified riders or the Captain can mark a no-show."},
        )
    if target_user_id in verified_users:
        return _response(409, {"error": "Cannot mark an already verified rider as a no-show"})

    eligible_voters = _eligible_no_show_voters(pool, target_user_id)
    if user_id not in eligible_voters:
        return _response(
            403,
            {"error": "Only riders eligible to depart with the remaining riders can vote on this no-show."},
        )

    existing_keep_waiting_votes = list(pool.get("keep_waiting_votes") or [])
    filtered_keep_waiting_votes = [
        voter_id for voter_id in existing_keep_waiting_votes if voter_id != user_id
    ]

    existing_no_show_votes = [
        {
            "voter_id": str(vote.get("voter_id") or "").strip(),
            "target_user_id": str(vote.get("target_user_id") or "").strip(),
        }
        for vote in (pool.get("no_show_votes") or [])
        if isinstance(vote, dict)
        and str(vote.get("voter_id") or "").strip() in rider_ids
        and str(vote.get("target_user_id") or "").strip() in rider_ids
        and str(vote.get("voter_id") or "").strip()
        != str(vote.get("target_user_id") or "").strip()
    ]
    votes_by_voter = {
        vote["voter_id"]: vote["target_user_id"] for vote in existing_no_show_votes
    }
    votes_for_target = sum(
        1
        for voter_id in eligible_voters
        if votes_by_voter.get(voter_id) == target_user_id
    )
    if votes_by_voter.get(user_id) == target_user_id:
        return _response(
            200,
            {
                "pool": pool,
                "no_show": False,
                "pending": True,
                "target_user_id": target_user_id,
                "votes_received": votes_for_target,
                "votes_needed": len(eligible_voters),
            },
        )

    votes_by_voter[user_id] = target_user_id
    new_no_show_votes = [
        {"voter_id": voter_id, "target_user_id": vote_target}
        for voter_id, vote_target in votes_by_voter.items()
    ]
    votes_for_target = sum(
        1
        for voter_id in eligible_voters
        if votes_by_voter.get(voter_id) == target_user_id
    )
    no_show_consensus = bool(eligible_voters) and all(
        votes_by_voter.get(voter_id) == target_user_id for voter_id in eligible_voters
    )

    if not no_show_consensus:
        now_sec = int(time.time())
        try:
            pending_resp = _pools_table.update_item(
                Key={"pool_id": pool_id},
                UpdateExpression=(
                    "SET no_show_votes = :votes, "
                    "keep_waiting_votes = :keep_votes, "
                    "#ttl = :new_ttl"
                ),
                ConditionExpression=(
                    "attribute_exists(pool_id) AND #status = :expected_status "
                    "AND contains(rider_ids, :target_uid) "
                    "AND (attribute_not_exists(no_show_votes) OR "
                    "size(no_show_votes) = :expected_vote_len) "
                    "AND (attribute_not_exists(keep_waiting_votes) OR "
                    "size(keep_waiting_votes) = :expected_keep_len)"
                ),
                ExpressionAttributeNames={
                    "#status": "status",
                    "#ttl": "ttl",
                },
                ExpressionAttributeValues={
                    ":votes": new_no_show_votes,
                    ":keep_votes": filtered_keep_waiting_votes,
                    ":new_ttl": now_sec + POOL_TTL_SECONDS,
                    ":expected_status": current_status,
                    ":target_uid": target_user_id,
                    ":expected_vote_len": len(pool.get("no_show_votes") or []),
                    ":expected_keep_len": len(existing_keep_waiting_votes),
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return _response(409, {"error": "Pool state changed; please refresh and retry"})
            raise

        return _response(
            200,
            {
                "pool": pending_resp["Attributes"],
                "no_show": False,
                "pending": True,
                "target_user_id": target_user_id,
                "votes_received": votes_for_target,
                "votes_needed": len(eligible_voters),
            },
        )

    remaining_riders = [
        rider
        for rider in (pool.get("riders") or [])
        if (rider.get("user_id") if isinstance(rider, dict) else rider) != target_user_id
    ]
    remaining_ids = [rider_id for rider_id in rider_ids if rider_id != target_user_id]
    remaining_count = len(remaining_ids)
    if remaining_count == 0:
        return _response(409, {"error": "No riders would remain in the pool"})

    excluded_users = list(pool.get("excluded_users") or [])
    if target_user_id not in excluded_users:
        excluded_users.append(target_user_id)

    depart_two_votes = [
        vote for vote in (pool.get("depart_two_votes") or []) if vote != target_user_id
    ]
    keep_waiting_votes: list[str] = []
    surge_confirm_votes = [
        vote for vote in (pool.get("surge_confirm_votes") or []) if vote != target_user_id
    ]

    now_ms = int(time.time() * 1000)
    now_sec = int(time.time())
    captain_id = pool.get("captain_id")
    priority = int(pool.get("priority", 0))
    if captain_id == target_user_id:
        captain_id = user_id
        priority = 0

    locked_fare = pool.get("locked_fare")
    if locked_fare is not None:
        per_rider_fare = Decimal(str(round(float(locked_fare) / remaining_count, 2)))
    else:
        per_rider_fare = pool.get("per_rider_fare")

    try:
        resp = _pools_table.update_item(
            Key={"pool_id": pool_id},
            UpdateExpression=(
                "SET riders = :riders, "
                "rider_ids = :rider_ids, "
                "excluded_users = :excluded, "
                "depart_two_votes = :depart_votes, "
                "keep_waiting_votes = :keep_votes, "
                "surge_confirm_votes = :surge_votes, "
                "no_show_votes = :empty_votes, "
                "verified_riders = :verified, "
                "#status = :new_status, "
                "target_size = :target_size, "
                "per_rider_fare = :per_rider_fare, "
                "meetup_verified_at = :verified_at, "
                "meetup_verified_by = :verified_by, "
                "expires_at = :expires_at, "
                "captain_timeout_at = :null_val, "
                "captain_id = :captain_id, "
                "priority = :priority, "
                "#ttl = :new_ttl"
            ),
            ConditionExpression=(
                "attribute_exists(pool_id) AND #status = :expected_status "
                "AND contains(rider_ids, :target_uid) "
                "AND (attribute_not_exists(no_show_votes) OR "
                "size(no_show_votes) = :expected_vote_len) "
                "AND (attribute_not_exists(keep_waiting_votes) OR "
                "size(keep_waiting_votes) = :expected_keep_len)"
            ),
            ExpressionAttributeNames={
                "#status": "status",
                "#ttl": "ttl",
            },
            ExpressionAttributeValues={
                ":riders": remaining_riders,
                ":rider_ids": remaining_ids,
                ":excluded": excluded_users,
                ":depart_votes": depart_two_votes,
                ":keep_votes": keep_waiting_votes,
                ":surge_votes": surge_confirm_votes,
                ":empty_votes": [],
                ":verified": set(remaining_ids),
                ":new_status": "MEETUP_VERIFIED",
                ":target_size": remaining_count,
                ":per_rider_fare": per_rider_fare,
                ":verified_at": now_ms,
                ":verified_by": user_id,
                ":expires_at": None,
                ":null_val": None,
                ":captain_id": captain_id,
                ":priority": priority,
                ":new_ttl": now_sec + POOL_TTL_SECONDS,
                ":expected_status": current_status,
                ":target_uid": target_user_id,
                ":expected_vote_len": len(pool.get("no_show_votes") or []),
                ":expected_keep_len": len(existing_keep_waiting_votes),
            },
            ReturnValues="ALL_NEW",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _response(409, {"error": "Pool state changed; please refresh"})
        raise

    try:
        _users_table.update_item(
            Key={"user_id": target_user_id},
            UpdateExpression="SET active_pool_id = :null_val",
            ExpressionAttributeValues={":null_val": None},
        )
        consecutive_no_shows, cooldown_until = _increment_no_show(target_user_id, now_ms)
    except ClientError:
        consecutive_no_shows, cooldown_until = 0, 0

    _reset_no_shows(remaining_ids)
    fit_photos.delete_rider_photo(pool_id, target_user_id)

    return _response(
        200,
        {
            "pool": resp["Attributes"],
            "no_show": True,
            "pending": False,
            "removed_user_id": target_user_id,
            "votes_received": votes_for_target,
            "votes_needed": len(eligible_voters),
            "consecutive_no_shows": consecutive_no_shows,
            "cooldown_until": cooldown_until,
            "status": resp["Attributes"].get("status"),
        },
    )

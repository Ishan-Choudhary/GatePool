"""Lambda handler for POST /verify-id (S3 presigned upload + Textract College ID OCR fallback)."""

import base64
import binascii
import json
import os
import re
import time
import uuid
from decimal import Decimal
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
USERS_TABLE = os.environ["USERS_TABLE"]
UPLOADS_BUCKET = os.environ["UPLOADS_BUCKET"]
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
ID_VERIFICATIONS_PREFIX = "id-verifications/"
ALLOWED_DOMAINS = tuple(
    p.strip().lower()
    for p in os.environ.get(
        "ALLOWED_DOMAINS", ".edu.in,.ac.in,@nmims.edu.in,@nmims.in,@svkm.ac.in"
    ).split(",")
    if p.strip()
)

ALLOWED_CONTENT_TYPES = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
}

CAMPUS_IDENTIFIERS = ("MUKESH PATEL", "MPSTME", "NMIMS", "SVKM")
STUDENT_MARKERS = ("B. TECH", "B.TECH", "M.TECH", "MBA", "STUDENT")
MIN_VALID_YEAR = 2026
YEAR_PATTERN = re.compile(r"\b(20\d{2})\b")
ROLL_NUMBER_PATTERN = re.compile(r"\b\d{9,11}\b")

_dynamodb = boto3.resource("dynamodb")
_users_table = _dynamodb.Table(USERS_TABLE)
_s3 = boto3.client(
    "s3",
    region_name=AWS_REGION,
    endpoint_url=f"https://s3.{AWS_REGION}.amazonaws.com",
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)
_textract = boto3.client("textract")


def _to_json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, list):
        return [_to_json_safe(v) for v in value]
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


def _handle_presign(user_id: str, body: dict[str, Any]) -> dict[str, Any]:
    content_type = (body.get("content_type") or "image/jpeg").strip().lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        return _response(
            400,
            {"error": "Unsupported file format. Only image/jpeg and image/png are allowed."},
        )

    file_size = body.get("file_size")
    if file_size is not None and int(file_size) > MAX_UPLOAD_BYTES:
        return _response(400, {"error": "Image exceeds 5 MB limit. Please compress and retry."})

    ext = ALLOWED_CONTENT_TYPES[content_type]
    s3_key = f"id-cards/{user_id}/{uuid.uuid4().hex}.{ext}"
    upload_url = _s3.generate_presigned_url(
        ClientMethod="put_object",
        Params={
            "Bucket": UPLOADS_BUCKET,
            "Key": s3_key,
            "ContentType": content_type,
        },
        ExpiresIn=300,
    )
    return _response(
        200,
        {
            "upload_url": upload_url,
            "s3_key": s3_key,
            "expires_in": 300,
        },
    )


def _upsert_user_fields(
    user_id: str,
    email: str,
    body: dict[str, Any],
    mark_verified: bool = False,
    verification_method: str | None = None,
) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    existing = _users_table.get_item(Key={"user_id": user_id}).get("Item")

    gender = body.get("gender")
    if gender is not None:
        gender = str(gender).strip().upper()
        if gender not in ("M", "F"):
            raise ValueError("gender must be 'M' or 'F'")

    payment_pref = body.get("payment_pref")
    if payment_pref is not None:
        payment_pref = str(payment_pref).strip().upper()
        if payment_pref not in ("UPI", "CASH"):
            raise ValueError("payment_pref must be 'UPI' or 'CASH'")

    upi_id = body.get("upi_id")
    if upi_id is not None:
        upi_id = str(upi_id).strip()

    institutional = _is_institutional_email(email)
    verified = bool(mark_verified or institutional)

    if not existing:
        item = {
            "user_id": user_id,
            "email": email,
            "gender": gender,
            "verified": verified,
            "is_verified": verified,
            "payment_pref": payment_pref or "UPI",
            "upi_id": upi_id or "",
            "strikes": 0,
            "banned": False,
            "consecutive_no_shows": 0,
            "cooldown_until": 0,
            "active_pool_id": None,
            "created_at": now_ms,
        }
        if verification_method:
            item["verification_method"] = verification_method
        _users_table.put_item(Item=item)
        return item

    final_verified = bool(
        verified or existing.get("verified") or existing.get("is_verified")
    )
    updates: list[str] = []
    values: dict[str, Any] = {}
    if mark_verified:
        updates.append("verified = :verified, is_verified = :verified")
        values[":verified"] = True
    elif final_verified and not (
        existing.get("verified") and existing.get("is_verified")
    ):
        updates.append("verified = :verified, is_verified = :verified")
        values[":verified"] = True
    if verification_method:
        updates.append("verification_method = :verification_method")
        values[":verification_method"] = verification_method
    if gender is not None and not existing.get("gender"):
        updates.append("gender = :gender")
        values[":gender"] = gender
    if payment_pref is not None:
        updates.append("payment_pref = :payment_pref")
        values[":payment_pref"] = payment_pref
    if upi_id is not None:
        updates.append("upi_id = :upi_id")
        values[":upi_id"] = upi_id
    if email and not existing.get("email"):
        updates.append("email = :email")
        values[":email"] = email

    if not updates:
        return existing

    resp = _users_table.update_item(
        Key={"user_id": user_id},
        UpdateExpression="SET " + ", ".join(updates),
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    return resp["Attributes"]


def _normalize_ocr_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.upper()).strip()


def _has_campus_identifier(text: str) -> bool:
    return any(identifier in text for identifier in CAMPUS_IDENTIFIERS)


def _extract_end_year(text: str) -> int | None:
    years = [int(match) for match in YEAR_PATTERN.findall(text)]
    return max(years) if years else None


def _has_student_marker(text: str) -> bool:
    return any(marker in text for marker in STUDENT_MARKERS) or bool(
        ROLL_NUMBER_PATTERN.search(text)
    )


def _claims_from_authorization_header(event: dict[str, Any]) -> dict[str, Any]:
    headers = event.get("headers") or {}
    authorization = ""
    for key, value in headers.items():
        if str(key).lower() == "authorization":
            authorization = str(value or "")
            break
    if not authorization.lower().startswith("bearer "):
        return {}
    token = authorization.split(None, 1)[1].strip()
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error):
        return {}
    if not isinstance(claims, dict):
        return {}
    exp = claims.get("exp")
    if exp is not None:
        try:
            if int(exp) < int(time.time()):
                return {}
        except (TypeError, ValueError):
            return {}
    return claims


def _extract_claims(event: dict[str, Any]) -> dict[str, Any]:
    request_context = event.get("requestContext") or {}
    authorizer = request_context.get("authorizer") or {}
    jwt = authorizer.get("jwt") or {}
    claims = jwt.get("claims") or {}
    if isinstance(claims, dict) and claims.get("sub"):
        return claims
    return _claims_from_authorization_header(event)


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle presigned URL generation, onboarding profile updates, and Textract ID verification."""
    claims = _extract_claims(event)

    try:
        body = _parse_body(event)
    except (ValueError, json.JSONDecodeError):
        return _response(400, {"error": "Invalid JSON body"})

    action = (body.get("action") or "").strip().lower()
    user_id = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or body.get("email") or "").strip().lower()

    if action == "presign":
        if not user_id:
            return _response(401, {"error": "Unauthorized: missing user identity"})
        return _handle_presign(user_id, body)

    if action == "update_profile":
        if not user_id:
            return _response(401, {"error": "Unauthorized: missing user identity"})
        try:
            user = _upsert_user_fields(user_id, email, body, mark_verified=False)
        except ValueError as exc:
            return _response(400, {"error": str(exc)})
        return _response(200, {"user": user})

    if not user_id:
        return _response(
            401,
            {"verified": False, "error": "Please sign in first to verify your College ID."},
        )

    s3_key = (body.get("s3_key") or "").strip()
    image_base64 = body.get("image_base64")

    if not s3_key and not image_base64:
        return _response(
            400,
            {"error": "Provide s3_key (or image_base64) for ID verification, or action='presign'."},
        )

    try:
        if s3_key:
            allowed_prefixes = [ID_VERIFICATIONS_PREFIX]
            if user_id:
                allowed_prefixes.append(f"id-cards/{user_id}/")
            if not any(s3_key.startswith(prefix) for prefix in allowed_prefixes):
                return _response(403, {"error": "Forbidden s3_key prefix"})
            head = _s3.head_object(Bucket=UPLOADS_BUCKET, Key=s3_key)
            if head.get("ContentLength", 0) > MAX_UPLOAD_BYTES:
                return _response(400, {"error": "Uploaded image exceeds 5 MB limit"})
            document = {"S3Object": {"Bucket": UPLOADS_BUCKET, "Name": s3_key}}
        else:
            raw_b64 = image_base64.split(",", 1)[-1]
            image_bytes = base64.b64decode(raw_b64)
            if len(image_bytes) > MAX_UPLOAD_BYTES:
                return _response(400, {"error": "Uploaded image exceeds 5 MB limit"})
            document = {"Bytes": image_bytes}

        ocr_resp = _textract.detect_document_text(Document=document)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "TextractError")
        return _response(422, {"error": f"Unable to process ID image ({code}). Upload a clear JPG/PNG."})
    except Exception:
        return _response(400, {"error": "Invalid image payload"})

    lines = [
        block.get("Text", "")
        for block in ocr_resp.get("Blocks", [])
        if block.get("BlockType") == "LINE"
    ]
    full_text = _normalize_ocr_text(" ".join(lines))

    if not _has_campus_identifier(full_text):
        return _response(
            400,
            {
                "verified": False,
                "error": (
                    "Only Mukesh Patel School of Technology Management & Engineering "
                    "(MPSTME / NMIMS) student IDs are currently supported."
                ),
            },
        )

    end_year = _extract_end_year(full_text)
    if end_year is None or end_year < MIN_VALID_YEAR:
        return _response(
            400,
            {
                "verified": False,
                "error": (
                    "ID appears expired (valid through year is before 2026). "
                    "Please upload a current student ID."
                ),
            },
        )

    if not _has_student_marker(full_text):
        return _response(
            400,
            {
                "verified": False,
                "error": (
                    "Could not confirm student status. Please upload a clear, flat photo "
                    "of your ID card."
                ),
            },
        )

    try:
        _upsert_user_fields(
            user_id,
            email,
            body,
            mark_verified=True,
            verification_method="ID_OCR",
        )
    except ValueError as exc:
        return _response(400, {"error": str(exc)})

    return _response(
        200,
        {
            "verified": True,
            "college": "MPSTME (NMIMS)",
            "valid_through": end_year,
        },
    )

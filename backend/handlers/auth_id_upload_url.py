"""Unauthenticated Lambda handler for POST /auth/id-upload-url (restricted to id-verifications/)."""

import base64
import json
import os
import uuid
from typing import Any

import boto3
from botocore.config import Config

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
UPLOADS_BUCKET = os.environ["UPLOADS_BUCKET"]
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
PRESIGN_EXPIRES_SECONDS = 300
ID_VERIFICATIONS_PREFIX = "id-verifications/"

ALLOWED_CONTENT_TYPES = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
}

_s3 = boto3.client(
    "s3",
    region_name=AWS_REGION,
    endpoint_url=f"https://s3.{AWS_REGION}.amazonaws.com",
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)


def _response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(body),
    }


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body")
    if not raw_body:
        return {}
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8")
    return json.loads(raw_body)


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Generate an S3 presigned PUT URL strictly scoped to the id-verifications/ prefix."""
    try:
        body = _parse_body(event)
    except (ValueError, json.JSONDecodeError):
        return _response(400, {"error": "Invalid JSON body"})

    content_type = (body.get("content_type") or "image/jpeg").strip().lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        return _response(
            400,
            {"error": "Unsupported content_type. Only image/jpeg and image/png are allowed."},
        )

    file_size = body.get("file_size")
    if file_size is not None:
        try:
            size_int = int(file_size)
        except (TypeError, ValueError):
            return _response(400, {"error": "file_size must be an integer"})
        if size_int <= 0 or size_int > MAX_UPLOAD_BYTES:
            return _response(400, {"error": "Image size must be between 1 byte and 5 MB."})

    ext = ALLOWED_CONTENT_TYPES[content_type]
    s3_key = f"{ID_VERIFICATIONS_PREFIX}{uuid.uuid4().hex}.{ext}"

    upload_url = _s3.generate_presigned_url(
        ClientMethod="put_object",
        Params={
            "Bucket": UPLOADS_BUCKET,
            "Key": s3_key,
            "ContentType": content_type,
        },
        ExpiresIn=PRESIGN_EXPIRES_SECONDS,
    )

    return _response(
        200,
        {
            "upload_url": upload_url,
            "s3_key": s3_key,
            "content_type": content_type,
            "expires_in": PRESIGN_EXPIRES_SECONDS,
        },
    )

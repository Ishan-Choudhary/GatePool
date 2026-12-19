"""Helpers for ephemeral fit-check photos scoped to pool and rider."""

import os
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
UPLOADS_BUCKET = os.environ["UPLOADS_BUCKET"]
FIT_PHOTOS_PREFIX = "fit-photos"
PRESIGN_EXPIRES_SECONDS = 300
VIEW_EXPIRES_SECONDS = 3600

_s3 = boto3.client(
    "s3",
    region_name=AWS_REGION,
    endpoint_url=f"https://s3.{AWS_REGION}.amazonaws.com",
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)


def key_for(pool_id: str, user_id: str) -> str:
    return f"{FIT_PHOTOS_PREFIX}/{pool_id}/{user_id}.jpg"


def presign_put(pool_id: str, user_id: str, content_type: str) -> str:
    return _s3.generate_presigned_url(
        ClientMethod="put_object",
        Params={
            "Bucket": UPLOADS_BUCKET,
            "Key": key_for(pool_id, user_id),
            "ContentType": content_type,
        },
        ExpiresIn=PRESIGN_EXPIRES_SECONDS,
    )


def presign_get(s3_key: str) -> str:
    return _s3.generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": UPLOADS_BUCKET, "Key": s3_key},
        ExpiresIn=VIEW_EXPIRES_SECONDS,
    )


def add_view_urls(pool: dict[str, Any]) -> None:
    for rider in pool.get("riders") or []:
        if not isinstance(rider, dict):
            continue
        s3_key = rider.get("fit_photo_s3_key")
        if s3_key:
            rider["fit_photo_url"] = presign_get(s3_key)


def delete_rider_photo(pool_id: str, user_id: str) -> bool:
    try:
        _s3.delete_object(Bucket=UPLOADS_BUCKET, Key=key_for(pool_id, user_id))
        return True
    except ClientError:
        return False


def delete_pool_photos(pool_id: str, user_ids: list[str]) -> bool:
    objects = [{"Key": key_for(pool_id, user_id)} for user_id in user_ids if user_id]
    if not objects:
        return True
    try:
        _s3.delete_objects(
            Bucket=UPLOADS_BUCKET,
            Delete={"Objects": objects, "Quiet": True},
        )
        return True
    except ClientError:
        return False

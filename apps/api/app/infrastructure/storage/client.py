"""Object-storage abstraction over MinIO / S3-compatible backends.

Operations are deliberately thin wrappers: we want every put/get to be auditable
in one place so that we can later add progress reporting, quota tracking and
soft-delete behaviour without touching upstream code.
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from typing import Final

from botocore.client import Config
from botocore.exceptions import ClientError
from botocore.session import Session

from app.core.settings import get_settings

logger = logging.getLogger(__name__)

MAX_PUT_BYTES: Final[int] = 100 * 1024 * 1024  # 100MB hard cap per object


@dataclass
class StoredObject:
    bucket: str
    key: str
    size: int
    etag: str | None = None


class ObjectStorage:
    """Thin S3 / MinIO facade used by all upload + retrieval code."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._session = Session()
        self._client = self._session.create_client(
            "s3",
            endpoint_url=self._settings.s3_endpoint,
            aws_access_key_id=self._settings.s3_access_key,
            aws_secret_access_key=self._settings.s3_secret_key,
            region_name=self._settings.s3_region,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    # ----- bucket helpers -----

    def ensure_bucket(self) -> None:
        try:
            self._client.head_bucket(Bucket=self._settings.s3_bucket)
        except ClientError:
            logger.info("Creating bucket: %s", self._settings.s3_bucket)
            self._client.create_bucket(Bucket=self._settings.s3_bucket)

    # ----- io -----

    def put_bytes(self, key: str, body: bytes, *, content_type: str = "application/octet-stream") -> StoredObject:
        if len(body) > MAX_PUT_BYTES:
            raise ValueError(f"object exceeds MAX_PUT_BYTES ({MAX_PUT_BYTES}): {len(body)}")
        response = self._client.put_object(
            Bucket=self._settings.s3_bucket,
            Key=key,
            Body=body,
            ContentType=content_type,
        )
        return StoredObject(
            bucket=self._settings.s3_bucket,
            key=key,
            size=len(body),
            etag=response.get("ETag"),
        )

    def put_text(self, key: str, content: str, *, content_type: str = "text/plain; charset=utf-8") -> StoredObject:
        return self.put_bytes(key, content.encode("utf-8"), content_type=content_type)

    def get_bytes(self, key: str) -> bytes:
        response = self._client.get_object(Bucket=self._settings.s3_bucket, Key=key)
        return response["Body"].read()

    def get_text(self, key: str) -> str:
        return self.get_bytes(key).decode("utf-8")

    def open_stream(self, key: str) -> io.IOBase:
        response = self._client.get_object(Bucket=self._settings.s3_bucket, Key=key)
        return response["Body"]

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self._settings.s3_bucket, Key=key)

    def presigned_get_url(self, key: str, ttl_seconds: int = 300) -> str:
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._settings.s3_bucket, "Key": key},
            ExpiresIn=ttl_seconds,
        )


_STORAGE_SINGLETON: ObjectStorage | None = None


def get_storage() -> ObjectStorage:
    global _STORAGE_SINGLETON
    if _STORAGE_SINGLETON is None:
        _STORAGE_SINGLETON = ObjectStorage()
    return _STORAGE_SINGLETON

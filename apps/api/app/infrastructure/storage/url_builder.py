"""Public URL builder.

Returns a stable, content-addressed URL for assets stored in the configured
S3/MinIO bucket. For local MinIO this points to the `s3_public_endpoint`;
for Aliyun OSS this would be the CDN domain.
"""
from __future__ import annotations

from urllib.parse import quote

from app.core.settings import get_settings


class PublicUrlBuilder:
    def __init__(self) -> None:
        s = get_settings()
        self._endpoint = s.s3_public_endpoint.rstrip("/")
        self._bucket = s.s3_bucket

    def for_key(self, key: str) -> str:
        return f"{self._endpoint}/{self._bucket}/{quote(key, safe='/')}"

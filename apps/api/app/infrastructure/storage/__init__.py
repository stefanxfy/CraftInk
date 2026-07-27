"""Object storage (MinIO / S3) abstraction package."""
from .client import ObjectStorage, get_storage
from .url_builder import PublicUrlBuilder

__all__ = ["ObjectStorage", "PublicUrlBuilder", "get_storage"]

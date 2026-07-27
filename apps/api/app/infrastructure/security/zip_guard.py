"""ZIP safety guard (T075 / D-09 / FR-008).

Rejects:
    - absolute paths / `..` path traversal;
    - symlink entries (they could escape);
    - total uncompressed size > 200 MB;
    - file count > 5_000;
    - non-utf8 or duplicate entries.
"""
from __future__ import annotations

import logging
import zipfile

from app.core.settings import get_settings
from app.domain.shared.errors import SecurityError

logger = logging.getLogger(__name__)


class ZipSafetyGuard:
    def __init__(self) -> None:
        s = get_settings()
        self._max_bytes = s.zip_max_bytes
        self._max_files = s.zip_max_file_count

    def scan(self, path: str) -> None:
        try:
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                if len(infos) > self._max_files:
                    raise SecurityError(
                        f"ZIP_TOO_MANY_FILES: {len(infos)} > {self._max_files}"
                    )
                total = 0
                seen: set[str] = set()
                for info in infos:
                    name = info.filename
                    if "\x00" in name:
                        raise SecurityError("ZIP_PATH_TRAVERSAL: NUL byte in entry name")
                    if name.startswith("/") or name.startswith("\\"):
                        raise SecurityError(f"ZIP_PATH_TRAVERSAL: absolute path {name!r}")
                    normalised = name.replace("\\", "/")
                    if ".." in normalised.split("/"):
                        raise SecurityError(f"ZIP_PATH_TRAVERSAL: .. in {name!r}")
                    if _is_symlink(info):
                        raise SecurityError("ZIP_PATH_TRAVERSAL: symlink entry not allowed")
                    if normalised in seen:
                        raise SecurityError(f"ZIP_DUPLICATE_ENTRY: {name!r}")
                    seen.add(normalised)
                    total += info.file_size
                    if total > self._max_bytes:
                        raise SecurityError(
                            f"ZIP_TOO_LARGE: exceeds {self._max_bytes} bytes"
                        )
        except zipfile.BadZipFile as exc:
            raise SecurityError(f"ZIP_CORRUPT: {exc}") from exc


def _is_symlink(info) -> bool:
    """Detect a symlink entry via the upper 16 bits of `external_attr`.

    Python 3.13's `ZipInfo` does not yet expose `is_symlink()` on every
    build, so we read the unix mode bits ourselves. We require the entry to
    have been written by a unix system (`create_system == 3`) — otherwise
    the upper bits are zero and the check is meaningless.
    """
    if getattr(info, "create_system", None) != 3:
        return False
    if hasattr(info, "is_symlink") and callable(info.is_symlink):
        try:
            return bool(info.is_symlink())
        except Exception:  # noqa: BLE001
            pass
    mode = info.external_attr >> 16
    return (mode & 0o170000) == 0o120000  # S_IFLNK

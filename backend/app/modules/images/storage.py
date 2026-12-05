"""File storage for uploads. R1 uses the local disk (``UPLOAD_DIR``); the interface allows
moving to object storage (OCI Object Storage / S3) later without touching callers."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from flask import current_app

logger = logging.getLogger("fishconnect.storage")


class LocalStorage:
    def __init__(self, root: str | os.PathLike) -> None:
        self.root = Path(root).resolve()

    def path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):  # never let a key escape the upload root
            raise ValueError("invalid storage key")
        return path

    def save(self, key: str, data: bytes) -> None:
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)  # atomic: readers never see a half-written file

    def delete(self, key: str) -> None:
        """Best effort: runs after the DB change is committed, so it must never fail the
        request. A file that can't be removed (e.g. open on Windows) is left for cleanup."""
        try:
            self.path(key).unlink(missing_ok=True)
        except OSError:
            logger.warning("could not delete stored file", extra={"event": "storage.orphan"})

    def exists(self, key: str) -> bool:
        return self.path(key).is_file()


def get_storage() -> LocalStorage:
    return LocalStorage(current_app.config["UPLOAD_DIR"])

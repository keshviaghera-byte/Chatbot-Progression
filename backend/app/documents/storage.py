"""File storage on the uploads volume (docs/v2-architecture.md §6.4).

Paths are built only from server-generated IDs: `{root}/{kind}/{document_id}`. Temporary uploads live in
`{root}/tmp` on the same volume, so moving them into place is an atomic rename.
"""

from __future__ import annotations

import os
import shutil
import time
import uuid
from pathlib import Path

from app.core.errors import AppError
from app.core.logging import get_logger

log = get_logger(__name__)

ORPHAN_AGE_S = 3600


class Storage:
    def __init__(self, root: str | Path, min_free_mb: int = 0) -> None:
        self.root = Path(root)
        self.min_free_mb = min_free_mb

    @property
    def tmp_dir(self) -> Path:
        return self.root / "tmp"

    def ensure_dirs(self) -> None:
        for sub in ("tmp", "knowledge_base", "attachment"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(kind: str, document_id: uuid.UUID) -> str:
        return f"{kind}/{document_id}"

    def path(self, storage_key: str) -> Path:
        kind, _, name = storage_key.partition("/")
        if kind not in ("knowledge_base", "attachment"):
            raise ValueError("invalid storage key")
        return self.root / kind / str(uuid.UUID(name))  # rejects anything that isn't a UUID

    def new_temp(self) -> Path:
        self.ensure_dirs()
        return self.tmp_dir / f"{uuid.uuid4()}.part"

    def check_free_space(self) -> None:
        """Refuse uploads when the volume is nearly full (G44)."""
        try:
            self.ensure_dirs()
            free_mb = shutil.disk_usage(self.root).free // (1024 * 1024)
        except OSError:
            raise _unavailable() from None
        if free_mb < self.min_free_mb:
            log.warning("storage.low_space", free_mb=free_mb)
            raise _unavailable()

    def move_into_place(self, temp: Path, storage_key: str) -> None:
        target = self.path(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temp, target)  # atomic on the same filesystem

    def delete(self, storage_key: str) -> None:
        """Best effort: a failure is logged and the orphan sweep retries later."""
        try:
            self.path(storage_key).unlink(missing_ok=True)
        except OSError as exc:
            log.warning("storage.delete_failed", storage_key=storage_key, error_type=type(exc).__name__)

    def exists(self, storage_key: str) -> bool:
        return self.path(storage_key).is_file()

    def iter_stored(self) -> list[tuple[str, Path]]:
        out: list[tuple[str, Path]] = []
        for kind in ("knowledge_base", "attachment"):
            folder = self.root / kind
            if folder.is_dir():
                out.extend((f"{kind}/{p.name}", p) for p in folder.iterdir() if p.is_file())
        return out

    def purge_temp(self, older_than_s: int = ORPHAN_AGE_S) -> int:
        removed = 0
        if self.tmp_dir.is_dir():
            cutoff = time.time() - older_than_s
            for p in self.tmp_dir.iterdir():
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
                    removed += 1
        return removed


def _unavailable() -> AppError:
    return AppError(
        "storage_unavailable",
        "File storage is temporarily unavailable. Please try again later.",
        status_code=503,
        retryable=True,
    )

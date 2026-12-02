"""V6 request metrics (roadmap §37, decision #93): latency per API route, without new infrastructure.

The request middleware calls `record()` for every `/api/...` request (and for failing health checks). Rows
are kept in memory and written in batches every few seconds by a background task, so a request never waits
for the metrics insert. Only the route *template* (`/api/conversations/{conversation_id}/messages`), the
method, the status and the duration are stored: no user, no ids, no query string, no body.

The buffer is bounded: if the database is down, the oldest rows are dropped (counted in `dropped`) rather
than growing memory. Rows older than `retention_days` are deleted once an hour.
"""

from __future__ import annotations

import asyncio
import re
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.db.models import RequestMetric

log = get_logger(__name__)

_ID_SEGMENT = re.compile(r"/(?:[0-9a-fA-F-]{32,36}|\d+)(?=/|$)")


def route_template(scope: dict[str, Any]) -> str:
    """The matched route's path template; for unmatched paths the path with ids replaced by {id}."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str):
        return path[:160]
    return _ID_SEGMENT.sub("/{id}", str(scope.get("path", "")))[:160]


class MetricsRecorder:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession] | None = None,
        *,
        flush_every_s: float = 5.0,
        retention_days: int = 14,
        max_buffer: int = 20_000,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.flush_every_s = flush_every_s
        self.retention_days = retention_days
        self._buffer: deque[dict[str, Any]] = deque(maxlen=max_buffer)
        self.dropped = 0
        self.written = 0
        self._task: asyncio.Task[None] | None = None
        self._last_prune: datetime | None = None

    def record(self, *, method: str, route: str, status: int, duration_ms: float) -> None:
        if len(self._buffer) == self._buffer.maxlen:
            self.dropped += 1
        self._buffer.append(
            {
                "created_at": datetime.now(UTC),
                "method": method[:8],
                "route": route,
                "status": status,
                "duration_ms": round(duration_ms),
            }
        )

    async def flush(self) -> int:
        """Write everything buffered so far. On failure the rows go back to the buffer (bounded)."""
        if not self._buffer or self.sessionmaker is None:
            return 0
        rows = list(self._buffer)
        self._buffer.clear()
        try:
            async with self.sessionmaker() as db:
                await db.execute(insert(RequestMetric), rows)
                await self._maybe_prune(db)
                await db.commit()
        except Exception as exc:
            log.warning("metrics.flush_failed", error_type=type(exc).__name__, rows=len(rows))
            room = self._buffer.maxlen - len(self._buffer) if self._buffer.maxlen else len(rows)
            self.dropped += max(0, len(rows) - room)
            self._buffer.extendleft(reversed(rows[-room:] if room else []))
            return 0
        self.written += len(rows)
        return len(rows)

    async def _maybe_prune(self, db: AsyncSession) -> None:
        now = datetime.now(UTC)
        if self._last_prune and now - self._last_prune < timedelta(hours=1):
            return
        self._last_prune = now
        await db.execute(
            delete(RequestMetric).where(RequestMetric.created_at < now - timedelta(days=self.retention_days))
        )

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.flush_every_s)
            await self.flush()

    def start(self) -> None:
        if self._task is None and self.sessionmaker is not None:
            self._task = asyncio.create_task(self._run(), name="metrics-flush")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self.flush()

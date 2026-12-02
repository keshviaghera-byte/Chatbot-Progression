"""Registry of replies currently being generated, per user (single process, docs/decisions.md #8).

Disabling an account must stop its in-flight replies immediately (docs/v2-architecture.md §4.1). Each
SSE response registers the cancel scope of its task group here; cancelling it ends generation exactly
like a client disconnect, so V1's shielded finalise still saves the reply as `cancelled`.
"""

from __future__ import annotations

import uuid
from collections import defaultdict

import anyio


class GenerationRegistry:
    def __init__(self) -> None:
        self._scopes: dict[uuid.UUID, set[anyio.CancelScope]] = defaultdict(set)

    def add(self, user_id: uuid.UUID, scope: anyio.CancelScope) -> None:
        self._scopes[user_id].add(scope)

    def discard(self, user_id: uuid.UUID, scope: anyio.CancelScope) -> None:
        scopes = self._scopes.get(user_id)
        if scopes is not None:
            scopes.discard(scope)
            if not scopes:
                del self._scopes[user_id]

    def active(self, user_id: uuid.UUID) -> int:
        return len(self._scopes.get(user_id, ()))

    def total_active(self) -> int:
        """V6: replies being generated right now, all users (Admin -> Operations)."""
        return sum(len(s) for s in self._scopes.values())

    def cancel_user(self, user_id: uuid.UUID) -> int:
        """Cancel every reply this user is generating. Returns how many were cancelled."""
        scopes = list(self._scopes.get(user_id, ()))
        for scope in scopes:
            scope.cancel()
        return len(scopes)

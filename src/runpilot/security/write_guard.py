"""PLC write safety guard — role + config + rate limiting."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import TYPE_CHECKING

from runpilot.config.schema import SecurityConfig, TagConfig
from runpilot.security.audit import AuditLog
from runpilot.security.rbac import Permission, check_permission

if TYPE_CHECKING:
    from runpilot.security.auth import User


class WriteGuard:
    def __init__(
        self, config: SecurityConfig, audit: AuditLog
    ) -> None:
        self.config = config
        self.audit = audit
        self._write_counts: dict[str, list[float]] = defaultdict(list)

    def authorize_write(
        self, user: User, tag_config: TagConfig, tag_id: str
    ) -> None:
        """Raise PermissionError if write is not allowed."""
        allowed = self._evaluate(user, tag_config, tag_id)
        self.audit.log_event(
            user_id=user.id,
            action="plc_write_attempt",
            target=tag_id,
            details={
                "allowed": allowed,
                "writable": tag_config.writable,
                "user_role": user.role.value,
            },
        )
        if not allowed:
            raise PermissionError(
                f"Write denied for tag {tag_id!r} "
                f"(user={user.username}, role={user.role.value})"
            )

    def check_write(
        self, user: User, tag_config: TagConfig, tag_id: str
    ) -> bool:
        try:
            self.authorize_write(user, tag_config, tag_id)
            return True
        except PermissionError:
            return False

    def _evaluate(
        self, user: User, tag_config: TagConfig, tag_id: str
    ) -> bool:
        if not self.config.plc_write_enabled:
            return False
        if not check_permission(user, Permission.plc_write):
            return False
        if not tag_config.writable:
            return False
        return self._check_rate(tag_id)

    def _check_rate(self, tag_id: str) -> bool:
        now = time.monotonic()
        window = 60.0
        self._write_counts[tag_id] = [
            t
            for t in self._write_counts[tag_id]
            if now - t < window
        ]
        if len(self._write_counts[tag_id]) >= self.config.plc_write_rate_limit:
            return False
        self._write_counts[tag_id].append(now)
        self._prune_stale(now, window * 2)
        return True

    def _prune_stale(self, now: float, max_age: float) -> None:
        stale = [
            k for k, v in self._write_counts.items()
            if not v or now - v[-1] > max_age
        ]
        for k in stale:
            del self._write_counts[k]

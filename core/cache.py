"""Cooldown tracking, TTL memory cache, and temporary media cleanup."""

from __future__ import annotations

import copy
import os
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Generic, TypeVar

from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

T = TypeVar("T")


class CooldownTracker:
    """Tracks per-session, per-URL cooldown windows."""

    def __init__(self, max_entries: int = 2048) -> None:
        self._entries: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._max_entries = max_entries

    def check_and_mark(self, session_key: str, url: str, cooldown_seconds: int) -> bool:
        """Check whether a URL is allowed to be processed and mark it if so.

        Args:
            session_key: Unique identifier for the conversation session.
            url: Canonicalized URL.
            cooldown_seconds: Cooldown window length in seconds. ``0`` disables tracking.

        Returns:
            ``True`` when processing should proceed; ``False`` when still cooling down.
        """
        if cooldown_seconds <= 0:
            return True
        now = time.monotonic()
        self._purge_expired(now)
        key = (session_key, url)
        expires_at = self._entries.get(key)
        if expires_at is not None and expires_at > now:
            self._entries.move_to_end(key)
            return False
        self._entries[key] = now + cooldown_seconds
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)
        return True

    def clear_key(self, session_key: str, url: str) -> None:
        """Remove a cooldown mark (for instance, after a transient failure)."""
        self._entries.pop((session_key, url), None)

    def _purge_expired(self, now: float) -> None:
        expired = [k for k, exp in self._entries.items() if exp <= now]
        for key in expired:
            self._entries.pop(key, None)


class TTLCache(Generic[T]):
    """Bounded in-memory LRU cache with per-entry TTL."""

    def __init__(self, max_entries: int = 256) -> None:
        self._store: OrderedDict[str, tuple[float, T]] = OrderedDict()
        self._max_entries = max_entries

    def get(self, key: str) -> T | None:
        """Return a deep-copied value if cached and unexpired."""
        now = time.monotonic()
        item = self._store.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at <= now:
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        return copy.deepcopy(value)

    def set(self, key: str, value: T, ttl_seconds: int) -> None:
        """Store a value for ``ttl_seconds`` seconds."""
        if ttl_seconds <= 0:
            return
        now = time.monotonic()
        self._store[key] = (now + ttl_seconds, copy.deepcopy(value))
        self._store.move_to_end(key)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        """Clear all cached entries."""
        self._store.clear()


class TempMediaManager:
    """Manages temporary downloaded images and videos under AstrBot's temp dir."""

    def __init__(self, subdir: str = "astrbot_plugin_info_parser") -> None:
        self._base_dir = Path(get_astrbot_temp_path()) / subdir
        self._base_dir.mkdir(parents=True, exist_ok=True)

    @property
    def base_dir(self) -> Path:
        """Return the plugin's temporary directory path."""
        self._base_dir.mkdir(parents=True, exist_ok=True)
        return self._base_dir

    def allocate_path(self, suffix: str) -> Path:
        """Allocate a unique temporary file path with the given extension."""
        safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        if not safe_suffix.replace(".", "").isalnum():
            safe_suffix = ".bin"
        return self.base_dir / f"{uuid.uuid4().hex}{safe_suffix.lower()}"

    def remove_files(self, paths: list[str]) -> None:
        """Delete the specified temporary files if they reside inside ``base_dir``."""
        root = self.base_dir.resolve()
        for raw_path in paths:
            try:
                path = Path(raw_path).resolve()
                if root in path.parents and path.is_file():
                    path.unlink(missing_ok=True)
            except OSError:
                continue

    def cleanup_expired(self, max_age_seconds: int) -> int:
        """Remove files older than ``max_age_seconds`` from ``base_dir``."""
        if max_age_seconds <= 0 or not self._base_dir.exists():
            return 0
        cutoff = time.time() - max_age_seconds
        removed = 0
        for entry in self._base_dir.iterdir():
            if not entry.is_file():
                continue
            try:
                if os.path.getmtime(entry) < cutoff:
                    entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
        return removed

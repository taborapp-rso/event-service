"""Feature flags read from a YAML file (mounted ConfigMap) and re-read periodically."""

import asyncio
import contextlib
import logging
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


class FeatureFlags:
    def __init__(self, path: str, defaults: dict[str, bool], reload_seconds: int = 30) -> None:
        self._path = Path(path)
        self._defaults = dict(defaults)
        self._values = dict(defaults)
        self._reload_seconds = reload_seconds
        self._task: asyncio.Task[None] | None = None

    def is_enabled(self, name: str) -> bool:
        return bool(self._values.get(name, False))

    def snapshot(self) -> dict[str, bool]:
        return dict(self._values)

    def set(self, name: str, value: bool) -> None:
        """Override in memory (used by tests)."""
        self._values[name] = value

    def reload(self) -> None:
        values = dict(self._defaults)
        try:
            if self._path.is_file():
                loaded = yaml.safe_load(self._path.read_text(encoding="utf-8")) or {}
                if isinstance(loaded, dict):
                    values.update({str(k): bool(v) for k, v in loaded.items()})
        except (OSError, yaml.YAMLError) as exc:
            logger.warning("could not read features file %s: %s", self._path, exc)
            return
        if values != self._values:
            logger.info("feature flags changed: %s", values)
        self._values = values

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._reload_seconds)
            self.reload()

    def start(self) -> None:
        self.reload()
        self._task = asyncio.create_task(self._loop(), name="feature-flags-reload")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

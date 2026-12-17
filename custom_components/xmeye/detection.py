"""Look for people and vehicles when the recorder reports motion."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .dvrip import DvripError
from .mirage import DetectorError, MirageDetector

if TYPE_CHECKING:
    from .coordinator import XmeyeCoordinator

_LOGGER = logging.getLogger(__name__)

# The alarm often fires before whoever caused it is properly in the picture, so
# a few snapshots are checked for as long as the motion lasts.
MAX_SNAPSHOTS = 3
SNAPSHOT_INTERVAL = 3
# Snapshots wait their turn behind recording downloads. One that arrives much
# later no longer shows what set off the alarm.
SNAPSHOT_TIMEOUT = 20
# Analysis can finish after the motion has, so a detection is held for a while
# rather than tied to the alarm.
HOLD_SECONDS = 30


class MotionDetection:
    """What was seen on each channel of one device."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: XmeyeCoordinator,
        detector: MirageDetector,
        threshold: float,
    ) -> None:
        """Initialise with nothing detected."""
        self._hass = hass
        self._coordinator = coordinator
        self._detector = detector
        self._threshold = threshold
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._scores: dict[tuple[int, str], float] = {}
        self._timers: dict[tuple[int, str], Callable[[], None]] = {}

    def confidence(self, channel: int, label: str) -> float | None:
        """Return the score of a current detection, or None without one."""
        return self._scores.get((channel, label))

    async def async_prepare(self) -> None:
        """Get Mirage ready; a failure has already been logged."""
        with contextlib.suppress(DetectorError):
            await self._detector.async_prepare()

    @callback
    def async_motion_started(self, channel: int) -> None:
        """Start checking a channel, unless it is being checked already."""
        task = self._tasks.get(channel)
        if task is not None and not task.done():
            return
        entry = self._coordinator.config_entry
        self._tasks[channel] = entry.async_create_background_task(
            self._hass, self._async_check(channel), f"xmeye detection {channel}"
        )

    @callback
    def async_shutdown(self) -> None:
        """Forget every detection. The entry cancels the running tasks."""
        for cancel in self._timers.values():
            cancel()
        self._timers.clear()
        self._scores.clear()

    async def _async_check(self, channel: int) -> None:
        """Check snapshots of a channel while its motion lasts."""
        for attempt in range(MAX_SNAPSHOTS):
            if attempt:
                await asyncio.sleep(SNAPSHOT_INTERVAL)
                if not self._coordinator.data.motion.get(channel, {}).get("active"):
                    return
            try:
                client = await self._coordinator.async_ensure_connected()
                async with asyncio.timeout(SNAPSHOT_TIMEOUT):
                    image = await client.snapshot(channel)
                scores = await self._detector.async_detect(image)
            except (DetectorError, DvripError, TimeoutError) as err:
                _LOGGER.debug(
                    "%s: could not check channel %s: %s",
                    self._coordinator.host,
                    channel,
                    err or type(err).__name__,
                )
                return
            self._record(channel, scores)

    @callback
    def _record(self, channel: int, scores: dict[str, float]) -> None:
        """Store the detections that are certain enough and hold them."""
        changed = False
        for label, score in scores.items():
            if score < self._threshold:
                continue
            key = (channel, label)
            if cancel := self._timers.pop(key, None):
                cancel()
            self._scores[key] = score

            @callback
            def expire(_now: object, key: tuple[int, str] = key) -> None:
                self._timers.pop(key, None)
                self._scores.pop(key, None)
                self._coordinator.async_update_listeners()

            self._timers[key] = async_call_later(self._hass, HOLD_SECONDS, expire)
            changed = True
        if changed:
            self._coordinator.async_update_listeners()

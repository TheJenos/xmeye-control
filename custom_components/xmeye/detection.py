"""Check what is in the picture when the recorder reports motion."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .analysis import Analysis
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
# Long enough for a snapshot to time out and the live video to be tried instead.
SNAPSHOT_TIMEOUT = 30
# Analysis can finish after the motion has, so a detection is held for a while
# rather than tied to the alarm.
HOLD_SECONDS = 30


@dataclass(frozen=True, slots=True)
class Description:
    """What a channel looked like at one moment."""

    text: str
    captured: datetime


class MotionDetection:
    """What was seen on each channel of one device."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: XmeyeCoordinator,
        detector: MirageDetector,
        threshold: float,
        interval: float = 0,
    ) -> None:
        """Initialise with nothing detected.

        ``interval`` is the number of minutes between descriptions without
        motion, or 0 to describe every channel only at the start.
        """
        self._hass = hass
        self._coordinator = coordinator
        self._detector = detector
        self._threshold = threshold
        self._interval = interval
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._scores: dict[tuple[int, str], float] = {}
        self._timers: dict[tuple[int, str], Callable[[], None]] = {}
        self._descriptions: dict[int, Description] = {}
        self._failing: set[int] = set()

    def confidence(self, channel: int, label: str) -> float | None:
        """Return the score of a current detection, or None without one."""
        return self._scores.get((channel, label))

    def description(self, channel: int) -> Description | None:
        """Return the latest description of a channel, if there is one."""
        return self._descriptions.get(channel)

    async def async_run(self) -> None:
        """Describe every channel now, and again after each interval.

        Motion alone is not enough: many recorders never report any.
        """
        while True:
            with contextlib.suppress(DetectorError):  # already logged
                await self._detector.async_prepare()
                await self._async_describe_all()
            if not self._interval:
                return
            await asyncio.sleep(self._interval * 60)

    async def _async_describe_all(self) -> None:
        """Describe each channel that has video and is not being checked."""
        for camera in list(self._coordinator.data.cameras):
            channel = camera["channel"]
            task = self._tasks.get(channel)
            if not camera.get("online") or (task is not None and not task.done()):
                continue
            try:
                await self.async_describe(channel)
            except (DetectorError, DvripError, TimeoutError) as err:
                # Reported once, not again every interval.
                log = _LOGGER.debug if channel in self._failing else _LOGGER.warning
                log(
                    "%s: could not describe channel %s: %s",
                    self._coordinator.host,
                    channel + 1,
                    err or type(err).__name__,
                )
                self._failing.add(channel)
            else:
                self._failing.discard(channel)

    async def async_describe(self, channel: int) -> Description:
        """Describe what a channel shows right now.

        This does not touch the person and vehicle sensors, which are about
        motion. Raises DetectorError, DvripError or TimeoutError.
        """
        return self._set_description(channel, await self._async_look(channel))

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

    async def _async_look(self, channel: int) -> Analysis:
        """Take a snapshot of a channel and analyse it."""
        async with asyncio.timeout(SNAPSHOT_TIMEOUT):
            image = await self._coordinator.async_snapshot(channel)
        return await self._detector.async_analyse(image)

    async def _async_check(self, channel: int) -> None:
        """Check snapshots of a channel while its motion lasts."""
        recognised = False
        for attempt in range(MAX_SNAPSHOTS):
            if attempt:
                await asyncio.sleep(SNAPSHOT_INTERVAL)
                if not self._coordinator.data.motion.get(channel, {}).get("active"):
                    return
            try:
                analysis = await self._async_look(channel)
            except (DetectorError, DvripError, TimeoutError) as err:
                _LOGGER.debug(
                    "%s: could not check channel %s: %s",
                    self._coordinator.host,
                    channel,
                    err or type(err).__name__,
                )
                return
            scores = {
                label: score
                for label, score in analysis.scores.items()
                if score >= self._threshold
            }
            # Once someone has been seen, an emptier picture later in the same
            # motion must not replace the description of them.
            if scores or not recognised:
                self._set_description(channel, analysis)
            recognised = recognised or bool(scores)
            # Last, so that an automation started by a detection finds the
            # description that goes with it.
            if scores:
                self._record(channel, scores)

    @callback
    def _set_description(self, channel: int, analysis: Analysis) -> Description:
        """Store a description and update its sensor."""
        description = Description(analysis.describe(self._threshold), dt_util.utcnow())
        self._descriptions[channel] = description
        self._coordinator.async_update_listeners()
        return description

    @callback
    def _record(self, channel: int, scores: dict[str, float]) -> None:
        """Turn on the sensors for what was seen and hold them for a while."""
        for label, score in scores.items():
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
        self._coordinator.async_update_listeners()

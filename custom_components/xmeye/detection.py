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
from .const import DETECT_LABELS
from .dvrip import DvripError
from .mirage import DetectorError, MirageDetector

if TYPE_CHECKING:
    from .coordinator import XmeyeCoordinator

_LOGGER = logging.getLogger(__name__)

# The alarm often fires before whoever caused it is properly in the picture, so
# a few snapshots are checked for as long as the motion lasts.
MAX_SNAPSHOTS = 3
SNAPSHOT_INTERVAL = 3
# A snapshot that arrives much later no longer shows what set off the alarm. Long
# enough for one to time out and the live video to be tried instead.
SNAPSHOT_TIMEOUT = 30
# Analysis can finish after the motion has, so a detection is held for a while
# rather than tied to the alarm.
HOLD_SECONDS = 30
# Timed checks: the shortest time between two looks at the same camera, and the
# shortest pause between rounds, so a round that fails at once does not spin.
MIN_WATCH_INTERVAL = 10
MIN_PAUSE = 1
# A timed sighting lasts until a later look no longer sees it. Should no look
# come at all (Mirage stopped, the camera went offline), it runs out after this
# many rounds, which allows for one look that is skipped or fails.
STALE_LOOKS = 2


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
        watch_interval: float = 0,
    ) -> None:
        """Initialise with nothing detected.

        ``interval`` is the number of minutes between descriptions without
        motion, or 0 to describe every channel only at the start.
        ``watch_interval`` is the number of seconds between timed checks of each
        channel for people and vehicles, or 0 to check only on motion.
        """
        self._hass = hass
        self._coordinator = coordinator
        self._detector = detector
        self._threshold = threshold
        self._interval = interval
        self._watch_interval = watch_interval
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._scores: dict[tuple[int, str], float] = {}
        self._timers: dict[tuple[int, str], Callable[[], None]] = {}
        # When each held detection runs out, in event loop time.
        self._until: dict[tuple[int, str], float] = {}
        self._descriptions: dict[int, Description] = {}
        self._failing: set[int] = set()
        self._watch_failing: set[int] = set()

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

    async def async_watch(self) -> None:
        """Check every camera for people and vehicles, whether or not it moved.

        For recorders that never report motion. A sighting holds its sensor on
        until a later look at that camera no longer sees it, and for
        HOLD_SECONDS after that, so the sensors stay on while someone stays.
        Runs until cancelled; does nothing when timed checks are off.
        """
        if not self._watch_interval:
            return
        interval = max(self._watch_interval, MIN_WATCH_INTERVAL)
        loop = self._hass.loop
        # From the start of one round to the start of the next, once known. Not
        # counting a round that could not start, nor Mirage starting.
        period = 0.0
        previous: float | None = None
        while True:
            started = loop.time()
            try:
                await self._detector.async_prepare()
            except DetectorError:
                previous = None  # already logged, and not retried at once
            else:
                begun = loop.time()
                if previous is not None:
                    period = begun - previous
                previous = begun
                await self._async_watch_round(max(interval, period), begun)
            # A round can take longer than the interval on a slow machine.
            await asyncio.sleep(max(interval - (loop.time() - started), MIN_PAUSE))

    async def _async_watch_round(self, wait: float, begun: float) -> None:
        """Check each camera with video once, unless motion is being checked.

        ``wait`` is the usual time between two rounds. The round under way can
        take longer, such as the first one, or one that shares Mirage with the
        descriptions, so it is projected from the looks done so far as well.
        """
        cameras = [c for c in self._coordinator.data.cameras if c.get("online")]
        for done, camera in enumerate(cameras, start=1):
            channel = camera["channel"]
            task = self._tasks.get(channel)
            if task is not None and not task.done():
                continue
            try:
                analysis = await self._async_look(channel)
            except (DetectorError, DvripError, TimeoutError) as err:
                # Reported once, not again every round.
                failing = channel in self._watch_failing
                (_LOGGER.debug if failing else _LOGGER.warning)(
                    "%s: could not check channel %s for people and vehicles: %s",
                    self._coordinator.host,
                    channel + 1,
                    err or type(err).__name__,
                )
                self._watch_failing.add(channel)
                continue
            self._watch_failing.discard(channel)
            scores = self._certain(analysis)
            if scores:
                self._set_description(channel, analysis)
                projected = (self._hass.loop.time() - begun) / done * len(cameras)
                rounds = max(wait, projected)
                self._record(channel, scores, HOLD_SECONDS + STALE_LOOKS * rounds)
            self._release(channel, [x for x in DETECT_LABELS if x not in scores])

    def _certain(self, analysis: Analysis) -> dict[str, float]:
        """Return the labels seen at least as surely as the cutoff."""
        return {
            label: score
            for label, score in analysis.scores.items()
            if score >= self._threshold
        }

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
        self._until.clear()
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
            scores = self._certain(analysis)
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
    def _record(
        self, channel: int, scores: dict[str, float], hold: float | None = None
    ) -> None:
        """Turn on the sensors for what was seen and hold them for a while.

        A hold is only ever extended: a motion check must not cut short the
        longer hold of a timed check.
        """
        hold = HOLD_SECONDS if hold is None else hold
        for label, score in scores.items():
            key = (channel, label)
            self._scores[key] = score
            if self._until.get(key, 0.0) < self._hass.loop.time() + hold:
                self._hold(key, hold)
        self._coordinator.async_update_listeners()

    @callback
    def _release(self, channel: int, labels: list[str]) -> None:
        """Let go of what a timed look no longer saw, after HOLD_SECONDS.

        Never sooner: whatever a motion check saw is held that long anyway.
        """
        for label in labels:
            key = (channel, label)
            if self._until.get(key, 0.0) > self._hass.loop.time() + HOLD_SECONDS:
                self._hold(key, HOLD_SECONDS)

    @callback
    def _hold(self, key: tuple[int, str], seconds: float) -> None:
        """Keep a detection for this many seconds from now, and then forget it."""
        if cancel := self._timers.pop(key, None):
            cancel()
        self._until[key] = self._hass.loop.time() + seconds

        @callback
        def expire(_now: object) -> None:
            self._timers.pop(key, None)
            self._until.pop(key, None)
            self._scores.pop(key, None)
            self._coordinator.async_update_listeners()

        self._timers[key] = async_call_later(self._hass, seconds, expire)

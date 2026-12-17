"""Manage the Mirage worker process and interpret what it sees."""

from __future__ import annotations

import asyncio
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import Iterable
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import struct
import sys
import time
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.singleton import singleton
from homeassistant.requirements import RequirementsNotFound, async_process_requirements

from .const import DETECT_PERSON, DETECT_VEHICLE, DOMAIN

_LOGGER = logging.getLogger(__name__)

# Installed only once detection is switched on. Listing it in manifest.json
# would make every user of this integration download it.
REQUIREMENT = "cactus-compute==4.3.1"

_WORKER = Path(__file__).with_name("mirage_worker.py")

# The first start downloads the engine and model, about 23 MB.
START_TIMEOUT = 600
DETECT_TIMEOUT = 60
# A failed start is not retried for every motion event that follows it.
RETRY_DELAY = 300
# The worker holds about 175 MB, so it is not kept around when nothing moves.
IDLE_TIMEOUT = 600

# Mirage names objects in free text, so names are matched on whole words.
_WORDS = {
    DETECT_PERSON: "person people man men woman women boy girl child children kid "
    "baby toddler pedestrian human worker cyclist rider driver passenger walker "
    "runner hiker skier snowboarder skateboarder surfer swimmer player athlete "
    "spectator audience crowd performer dancer singer musician soldier officer "
    "policeman guard couple family",
    DETECT_VEHICLE: "car truck van bus buses motorcycle motorbike moped scooter "
    "bicycle bike vehicle automobile suv sedan hatchback pickup tractor taxi cab "
    "minivan minibus lorry rickshaw ambulance trailer",
}
_LABELS = {word: label for label, words in _WORDS.items() for word in words.split()}
# "bus stop sign" is not a bus and "car poster" is not a car.
_NOT_REAL = {"sign", "stop", "toy", "stuffed", "statue", "poster", "seat"}


class DetectorError(Exception):
    """Mirage could not be started, or could not read a picture."""


def label_for(name: str) -> str | None:
    """Map a detected object's name to a label, or None if it is neither.

    The last matching word wins, so "bike rider" is a person. Parts such as
    "car door" count as the vehicle they belong to.
    """
    words = re.findall(r"[a-z]+", name.lower())
    if _NOT_REAL.intersection(words):
        return None
    for word in reversed(words):
        if label := _LABELS.get(word) or _LABELS.get(word.removesuffix("s")):
            return label
    return None


def best_scores(objects: Iterable[tuple[str, float]]) -> dict[str, float]:
    """Reduce detected objects to the highest score per label."""
    best: dict[str, float] = {}
    for name, score in objects:
        if label := label_for(name):
            best[label] = max(best.get(label, 0.0), score)
    return best


class MirageDetector:
    """Finds people and vehicles in pictures, one picture at a time."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise without starting anything."""
        self._hass = hass
        self._lock = asyncio.Lock()
        self._process: Process | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._retry_at = 0.0

    async def async_prepare(self) -> None:
        """Install and start Mirage ahead of the first motion event."""
        async with self._lock:
            await self._ensure_started()
            self._schedule_stop()

    async def async_detect(self, image: bytes) -> dict[str, float]:
        """Return the best score for each label seen in an encoded image."""
        async with self._lock:
            process = await self._ensure_started()
            try:
                answer = await self._request(process, image)
            finally:
                self._schedule_stop()
        if "error" in answer:
            raise DetectorError(f"Mirage could not read the picture: {answer['error']}")
        return best_scores(answer["objects"])

    async def _request(self, process: Process, image: bytes) -> dict[str, Any]:
        """Send one picture and wait for its answer."""
        assert process.stdin is not None  # noqa: S101 - opened with PIPE
        try:
            process.stdin.write(struct.pack("!I", len(image)) + image)
            await process.stdin.drain()
            return await self._read(process, DETECT_TIMEOUT)
        except OSError as err:
            self.stop()
            raise DetectorError(f"Mirage stopped unexpectedly: {err}") from err
        except BaseException:
            # Including cancellation: an answer nobody read would be taken for
            # the answer to the next picture.
            self.stop()
            raise

    async def _ensure_started(self) -> Process:
        """Return the running worker, installing and starting it if needed."""
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if self._process is not None and self._process.returncode is None:
            return self._process
        if time.monotonic() < self._retry_at:
            raise DetectorError("Mirage failed to start recently")
        try:
            return await self._start()
        except (DetectorError, OSError, RequirementsNotFound) as err:
            self.stop()
            self._retry_at = time.monotonic() + RETRY_DELAY
            _LOGGER.warning(
                "Person and vehicle detection is unavailable, Mirage did not start: %s",
                err,
            )
            raise DetectorError(str(err)) from err
        except BaseException:
            self.stop()
            raise

    async def _start(self) -> Process:
        """Install the package, start the worker and wait for the model."""
        await async_process_requirements(self._hass, DOMAIN, [REQUIREMENT])
        # -P keeps this directory off the worker's import path, where select.py
        # would replace the standard library's select module.
        self._process = process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-P",
            str(_WORKER),
            stdin=PIPE,
            stdout=PIPE,
            stderr=DEVNULL,
            env=self._environment(),
            limit=1024 * 1024,
        )
        answer = await self._read(process, START_TIMEOUT)
        if "error" in answer:
            raise DetectorError(answer["error"])
        return process

    def _environment(self) -> dict[str, str]:
        """Build the worker's environment."""
        config_dir = self._hass.config.config_dir
        # Inside the config directory, so the download survives updates of the
        # Home Assistant container.
        cache = self._hass.config.path(".cache", DOMAIN)
        env = {
            key: value
            for key, value in os.environ.items()
            # Nothing the worker does needs access to the Supervisor.
            if key not in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN")
        }
        return env | {
            "PYTHONPATH": os.pathsep.join(p for p in sys.path if p and p != config_dir),
            "XDG_CACHE_HOME": cache,
            "HF_HOME": os.path.join(cache, "huggingface"),
            "CACTUS_TELEMETRY": "0",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }

    async def _read(self, process: Process, timeout: float) -> dict[str, Any]:
        """Read one reply from the worker."""
        assert process.stdout is not None  # noqa: S101 - opened with PIPE
        try:
            line = await asyncio.wait_for(process.stdout.readline(), timeout)
        except TimeoutError as err:
            raise DetectorError(f"Mirage did not answer within {timeout} s") from err
        if not line:
            raise DetectorError("Mirage stopped unexpectedly")
        try:
            return json.loads(line)
        except ValueError as err:
            raise DetectorError("Mirage sent an unreadable answer") from err

    def _schedule_stop(self) -> None:
        """Stop the worker once it has been idle for a while."""
        if self._process is not None:
            self._idle = self._hass.loop.call_later(IDLE_TIMEOUT, self.stop)

    @callback
    def stop(self, _event: Event | None = None) -> None:
        """End the worker process; the next picture starts a new one."""
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()


@singleton(f"{DOMAIN}_mirage")
@callback
def async_get_detector(hass: HomeAssistant) -> MirageDetector:
    """Return the detector shared by every recorder."""
    detector = MirageDetector(hass)
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, detector.stop)
    return detector

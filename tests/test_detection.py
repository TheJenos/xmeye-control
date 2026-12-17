"""Tests for person and vehicle detection.

These need Home Assistant importable, so they skip when it is not installed.
Mirage itself is replaced by a stand-in package, but the worker really runs as
a separate process, so the protocol, crashes and hangs are exercised for real.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.xmeye import binary_sensor, detection, mirage
from custom_components.xmeye.coordinator import XmeyeCoordinator, XmeyeData
from custom_components.xmeye.detection import MotionDetection
from custom_components.xmeye.dvrip import DvripError
from custom_components.xmeye.mirage import (
    DetectorError,
    MirageDetector,
    best_scores,
    label_for,
)
from homeassistant.core import HomeAssistant
from homeassistant.requirements import RequirementsNotFound

CAMERA = {"channel": 0, "title": "Driveway", "type": "ip", "online": True}

# Answers with what it is sent: "car=0.8,person=0.5" yields those objects.
FAKE_CACTUS = """
import os, select, sys, time
if "xmeye" in (getattr(select, "__file__", None) or ""):
    raise ImportError("the integration's select.py shadows the standard library")
if os.environ.get("CACTUS_TELEMETRY") != "0" or "SUPERVISOR_TOKEN" in os.environ:
    raise ImportError("unsafe environment")
if os.path.exists(os.path.join(os.path.dirname(__file__), "broken")):
    raise ImportError("no engine for this machine")
print("noise on stdout")

def set_threads(count):
    assert count >= 1

class Mirage:
    def __init__(self, weights=None):
        assert weights is None
    def describe(self, image, **options):
        print("more noise")
        text = image.decode()
        if text == "crash":
            os._exit(3)
        if text == "hang":
            time.sleep(60)
        if text == "corrupt":
            raise ValueError("cannot identify image")
        pairs = [part.split("=") for part in text.split(",") if part]
        return {"objects": [{"name": n, "score": float(s)} for n, s in pairs]}
"""
FAKE_FETCH = """
MIRAGE = "mirage"
def cache_dir(model): return "missing"
def base_weights(model): return "mirage.cact"
"""


@pytest.fixture
async def hass(tmp_path: Path) -> AsyncGenerator[HomeAssistant]:
    """Run a bare Home Assistant core, without any components."""
    instance = HomeAssistant(str(tmp_path / "config"))
    yield instance
    await instance.async_stop(force=True)


@pytest.fixture
def fake_cactus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a stand-in for the cactus package on the worker's path."""
    package = tmp_path / "site" / "cactus"
    (package / "agent").mkdir(parents=True)
    (package / "__init__.py").write_text(FAKE_CACTUS)
    (package / "agent" / "__init__.py").write_text("")
    (package / "agent" / "fetch.py").write_text(FAKE_FETCH)
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "secret")

    async def installed(*args: Any) -> None:
        assert args[2] == [mirage.REQUIREMENT]

    monkeypatch.setattr(mirage, "async_process_requirements", installed)
    return package


@pytest.fixture
async def detector(
    hass: HomeAssistant, fake_cactus: Path
) -> AsyncGenerator[MirageDetector]:
    """Provide a detector whose worker uses the stand-in."""
    instance = MirageDetector(hass)
    yield instance
    process = instance._process
    instance.stop()
    if process is not None:
        await process.wait()


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("person", "person"),
        ("Two Hikers", "person"),
        ("bike rider", "person"),
        ("car door", "vehicle"),
        ("buses", "vehicle"),
        ("bus stop sign", None),
        ("carpet", None),
        ("dog", None),
        ("street lamp", None),
    ],
)
def test_names_are_matched_on_whole_words(name: str, label: str | None) -> None:
    assert label_for(name) == label


def test_the_best_score_per_label_wins() -> None:
    objects = [("man", 0.4), ("person", 0.7), ("tree", 0.9), ("woman", 0.5)]
    assert best_scores(objects) == {"person": 0.7}


async def test_the_worker_answers_several_pictures(detector: MirageDetector) -> None:
    assert await detector.async_detect(b"car=0.8,person=0.5") == {
        "vehicle": 0.8,
        "person": 0.5,
    }
    process = detector._process
    assert await detector.async_detect(b"") == {}
    assert detector._process is process


async def test_a_bad_picture_does_not_stop_the_worker(
    detector: MirageDetector,
) -> None:
    with pytest.raises(DetectorError, match="cannot identify image"):
        await detector.async_detect(b"corrupt")
    process = detector._process
    assert await detector.async_detect(b"car=0.8") == {"vehicle": 0.8}
    assert detector._process is process


async def test_a_crash_is_contained_and_recovered_from(
    detector: MirageDetector,
) -> None:
    with pytest.raises(DetectorError, match="stopped unexpectedly"):
        await detector.async_detect(b"crash")
    assert await detector.async_detect(b"car=0.8") == {"vehicle": 0.8}


async def test_a_hanging_worker_is_killed(
    detector: MirageDetector, monkeypatch: pytest.MonkeyPatch
) -> None:
    await detector.async_prepare()
    process = detector._process
    assert process is not None
    monkeypatch.setattr(mirage, "DETECT_TIMEOUT", 0.2)
    with pytest.raises(DetectorError, match="did not answer"):
        await detector.async_detect(b"hang")
    await asyncio.wait_for(process.wait(), 5)


async def test_a_cancelled_request_cannot_answer_the_next_one(
    detector: MirageDetector,
) -> None:
    await detector.async_prepare()
    task = asyncio.create_task(detector.async_detect(b"person=0.9"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await detector.async_detect(b"car=0.8") == {"vehicle": 0.8}


async def test_an_idle_worker_is_stopped(
    detector: MirageDetector, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mirage, "IDLE_TIMEOUT", 0.05)
    await detector.async_prepare()
    process = detector._process
    assert process is not None
    await asyncio.wait_for(process.wait(), 5)
    assert detector._process is None


async def test_a_failed_start_is_reported_once_and_not_retried_at_once(
    detector: MirageDetector, fake_cactus: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (fake_cactus / "broken").touch()
    with pytest.raises(DetectorError, match="no engine for this machine"):
        await detector.async_detect(b"")
    (fake_cactus / "broken").unlink()
    with pytest.raises(DetectorError, match="failed to start recently"):
        await detector.async_detect(b"")
    assert caplog.text.count("Mirage did not start") == 1

    detector._retry_at = 0
    assert await detector.async_detect(b"car=0.8") == {"vehicle": 0.8}


async def test_a_failed_install_is_a_detector_error(
    detector: MirageDetector, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*args: Any) -> None:
        raise RequirementsNotFound("xmeye", [mirage.REQUIREMENT])

    monkeypatch.setattr(mirage, "async_process_requirements", fail)
    with pytest.raises(DetectorError):
        await detector.async_prepare()


class FakeEntry:
    entry_id = "entry123"
    data: dict[str, Any] = {}

    def __init__(self) -> None:
        self.options: dict[str, Any] = {}
        self.tasks: list[asyncio.Task[None]] = []

    def async_create_background_task(
        self, hass: HomeAssistant, target: Any, name: str
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(target, name=name)
        self.tasks.append(task)
        return task


class FakeClient:
    def __init__(self) -> None:
        self.snapshots = 0
        self.fail = False

    async def snapshot(self, channel: int) -> bytes:
        self.snapshots += 1
        if self.fail:
            raise DvripError("timed out")
        return b"jpeg"


class FakeDetector:
    """Returns the queued answers, then nothing."""

    def __init__(self, *answers: dict[str, float]) -> None:
        self.answers = list(answers)

    async def async_detect(self, image: bytes) -> dict[str, float]:
        return self.answers.pop(0) if self.answers else {}


class FakeCoordinator:
    """The parts of the coordinator that detection and its sensors use."""

    host = "192.168.1.2"
    device_name = "NVR"
    last_update_success = True
    detection: MotionDetection | None = None
    handle_alarm = XmeyeCoordinator._handle_alarm_event

    def __init__(self) -> None:
        self.config_entry = FakeEntry()
        self.data = XmeyeData(cameras=[CAMERA])
        self.client = FakeClient()
        self.updates = 0

    async def async_ensure_connected(self) -> FakeClient:
        return self.client

    def async_update_listeners(self) -> None:
        self.updates += 1

    def async_set_updated_data(self, data: XmeyeData) -> None:
        self.data = data

    def alarm(self, state: str) -> None:
        self.handle_alarm({"Channel": 0, "State": state, "Event": "VideoMotion"})

    async def settle(self) -> None:
        await asyncio.gather(*self.config_entry.tasks)


@pytest.fixture
def watch(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., FakeCoordinator]:
    """Build a coordinator whose motion is checked by a fake detector."""
    monkeypatch.setattr(detection, "SNAPSHOT_INTERVAL", 0.01)

    def build(*answers: dict[str, float]) -> FakeCoordinator:
        coordinator = FakeCoordinator()
        coordinator.detection = MotionDetection(
            hass, coordinator, FakeDetector(*answers), 0.4
        )
        return coordinator

    return build


async def test_motion_turns_on_only_what_was_seen(watch: Any) -> None:
    coordinator = watch({"person": 0.7, "vehicle": 0.35})
    sensors = [
        binary_sensor.XmeyeDetectionSensor(coordinator, coordinator.detection, 0, label)
        for label in ("person", "vehicle")
    ]
    assert [s.is_on for s in sensors] == [False, False]

    coordinator.alarm("Start")
    await coordinator.settle()

    # The vehicle was below the cutoff of 0.4.
    assert [s.is_on for s in sensors] == [True, False]
    assert sensors[0].extra_state_attributes["confidence"] == 0.7
    assert coordinator.updates == 1
    coordinator.detection.async_shutdown()


async def test_someone_arriving_late_is_still_seen(watch: Any) -> None:
    coordinator = watch({}, {}, {"person": 0.6})
    coordinator.alarm("Start")
    await coordinator.settle()
    assert coordinator.client.snapshots == 3
    assert coordinator.detection.confidence(0, "person") == 0.6
    coordinator.detection.async_shutdown()


async def test_checking_stops_with_the_motion_but_keeps_the_result(watch: Any) -> None:
    coordinator = watch({"person": 0.6})
    coordinator.alarm("Start")
    coordinator.alarm("Stop")
    await coordinator.settle()
    assert coordinator.client.snapshots == 1
    assert coordinator.detection.confidence(0, "person") == 0.6
    coordinator.detection.async_shutdown()


async def test_repeated_alarms_do_not_pile_up(watch: Any) -> None:
    coordinator = watch()
    coordinator.alarm("Start")
    coordinator.alarm("Start")
    await coordinator.settle()
    assert len(coordinator.config_entry.tasks) == 1


async def test_a_detection_expires(watch: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detection, "HOLD_SECONDS", 0.05)
    coordinator = watch({"person": 0.6})
    coordinator.alarm("Start")
    coordinator.alarm("Stop")
    await coordinator.settle()
    assert coordinator.detection.confidence(0, "person") == 0.6
    await asyncio.sleep(0.2)
    assert coordinator.detection.confidence(0, "person") is None
    assert coordinator.updates == 2


async def test_a_failed_snapshot_leaves_the_alarm_alone(watch: Any) -> None:
    coordinator = watch({"person": 0.9})
    coordinator.client.fail = True
    coordinator.alarm("Start")
    await coordinator.settle()
    assert coordinator.data.motion[0]["active"] is True
    assert coordinator.detection.confidence(0, "person") is None


@pytest.mark.parametrize("enabled", [False, True])
async def test_sensors_exist_only_when_switched_on(watch: Any, enabled: bool) -> None:
    coordinator = watch()
    if not enabled:
        coordinator.detection = None
    entry = coordinator.config_entry
    entry.runtime_data = coordinator
    added: list[Any] = []
    await binary_sensor.async_setup_entry(None, entry, added.extend)
    found = [e for e in added if isinstance(e, binary_sensor.XmeyeDetectionSensor)]
    assert len(found) == (2 if enabled else 0)
    assert len({e.unique_id for e in added}) == len(added)


async def test_motion_without_detection_takes_no_snapshots(watch: Any) -> None:
    coordinator = watch()
    coordinator.detection = None
    coordinator.alarm("Start")
    assert coordinator.client.snapshots == 0
    assert coordinator.data.motion[0]["active"] is True

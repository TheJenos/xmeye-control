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

from custom_components.xmeye import binary_sensor, detection, mirage, sensor
from custom_components.xmeye.analysis import Analysis, SeenObject, label_for
from custom_components.xmeye.camera import XmeyeCamera
from custom_components.xmeye.coordinator import XmeyeCoordinator, XmeyeData
from custom_components.xmeye.detection import MotionDetection
from custom_components.xmeye.dvrip import DvripError
from custom_components.xmeye.mirage import DetectorError, MirageDetector
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.requirements import RequirementsNotFound


def seen(**scores: float) -> Analysis:
    """Build an analysis from object names and scores."""
    return Analysis([SeenObject(name, score) for name, score in scores.items()])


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
        objects = [{"name": n, "score": float(s)} for n, s in pairs]
        return {"scene": {"setting": "street"}, "objects": objects}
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
    analysis = seen(man=0.4, person=0.7, tree=0.9, woman=0.5)
    assert analysis.scores == {"person": 0.7}


STREET = {"setting": "street", "time_of_day": "night", "atmosphere": "cold"}


@pytest.mark.parametrize(
    ("objects", "scene", "text"),
    [
        (
            [("man", 0.6, {"clothing": "white shirt, cap"}), ("car", 0.5, {})],
            STREET,
            "Person in white shirt, cap, car. Street, night.",
        ),
        # People come first and are counted, whatever they are called.
        (
            [
                ("tree", 0.9, {"color": "green"}),
                ("car", 0.8, {"color": "white"}),
                ("person", 0.5, {}),
                ("woman", 0.5, {}),
            ],
            {},
            "2 people, white car, tree.",
        ),
        ([("bus", 0.5, {}), ("bus", 0.6, {})], {}, "Bus ×2."),  # noqa: RUF001
        # Below the cutoff, and the clock printed on the picture.
        (
            [("person", 0.35, {}), ("text overlay", 0.9, {}), ("logo", 0.9, {})],
            STREET,
            "Nothing recognised. Street, night.",
        ),
        ([("girl", 0.5, {})], {}, "Child."),
        # The model is not obliged to send text.
        ([("person", 0.5, {"clothing": ["hat"]})], {"setting": 3}, "Person."),
        (
            [],
            {"setting": "night", "time_of_day": "night"},
            "Nothing recognised. Night.",
        ),
    ],
)
def test_descriptions(objects: list[Any], scene: dict[str, Any], text: str) -> None:
    analysis = Analysis([SeenObject(*item) for item in objects], scene)
    assert analysis.describe(0.4) == text


def test_a_description_always_fits_in_a_state() -> None:
    many = [SeenObject(f"{'very ' * 20}odd thing {n}", 0.9) for n in range(4)]
    text = Analysis(many, STREET).describe(0.4)
    assert len(text) <= 255
    assert text.endswith("Street, night.")

    long = SeenObject("person", 0.9, {"clothing": "long coat " * 60})
    assert len(Analysis([long], STREET).describe(0.4)) == 255


async def test_the_worker_answers_several_pictures(detector: MirageDetector) -> None:
    analysis = await detector.async_analyse(b"car=0.8,person=0.5")
    assert analysis.scores == {"vehicle": 0.8, "person": 0.5}
    assert analysis.scene == {"setting": "street"}
    process = detector._process
    assert (await detector.async_analyse(b"")).objects == []
    assert detector._process is process


async def test_a_bad_picture_does_not_stop_the_worker(
    detector: MirageDetector,
) -> None:
    with pytest.raises(DetectorError, match="cannot identify image"):
        await detector.async_analyse(b"corrupt")
    process = detector._process
    assert (await detector.async_analyse(b"car=0.8")).scores == {"vehicle": 0.8}
    assert detector._process is process


async def test_a_crash_is_contained_and_recovered_from(
    detector: MirageDetector,
) -> None:
    with pytest.raises(DetectorError, match="stopped unexpectedly"):
        await detector.async_analyse(b"crash")
    assert (await detector.async_analyse(b"car=0.8")).scores == {"vehicle": 0.8}


async def test_a_hanging_worker_is_killed(
    detector: MirageDetector, monkeypatch: pytest.MonkeyPatch
) -> None:
    await detector.async_prepare()
    process = detector._process
    assert process is not None
    monkeypatch.setattr(mirage, "DETECT_TIMEOUT", 0.2)
    with pytest.raises(DetectorError, match="did not answer"):
        await detector.async_analyse(b"hang")
    await asyncio.wait_for(process.wait(), 5)


async def test_a_cancelled_request_cannot_answer_the_next_one(
    detector: MirageDetector,
) -> None:
    await detector.async_prepare()
    task = asyncio.create_task(detector.async_analyse(b"person=0.9"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await detector.async_analyse(b"car=0.8")).scores == {"vehicle": 0.8}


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
        await detector.async_analyse(b"")
    (fake_cactus / "broken").unlink()
    with pytest.raises(DetectorError, match="failed to start recently"):
        await detector.async_analyse(b"")
    assert caplog.text.count("Mirage did not start") == 1

    detector._retry_at = 0
    assert (await detector.async_analyse(b"car=0.8")).scores == {"vehicle": 0.8}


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
        self.fail = False

    async def async_prepare(self) -> None:
        if self.fail:
            raise DetectorError("no engine")

    async def async_analyse(self, image: bytes) -> Analysis:
        if self.fail:
            raise DetectorError("no engine")
        return seen(**(self.answers.pop(0) if self.answers else {}))


class FakeCoordinator:
    """The parts of the coordinator that detection and its sensors use."""

    host = "192.168.1.2"
    device_name = "NVR"
    recorder_device_id = "recorder1"
    last_update_success = True
    detection: MotionDetection | None = None
    handle_alarm = XmeyeCoordinator._handle_alarm_event

    def __init__(self) -> None:
        self.config_entry = FakeEntry()
        self.data = XmeyeData(cameras=[CAMERA])
        self.client = FakeClient()
        self.updates = 0

    async def async_snapshot(self, channel: int) -> bytes:
        return await self.client.snapshot(channel)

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
    # The description outlives the detection.
    assert coordinator.detection.description(0).text == "Person."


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
    await sensor.async_setup_entry(None, entry, added.extend)
    found = [e for e in added if isinstance(e, sensor.XmeyeDescriptionSensor)]
    assert len(found) == (1 if enabled else 0)
    assert len({e.unique_id for e in added}) == len(added)


async def test_an_emptier_picture_does_not_replace_who_was_seen(watch: Any) -> None:
    coordinator = watch({"tree": 0.9}, {"person": 0.6}, {"tree": 0.9})
    coordinator.alarm("Start")
    await coordinator.settle()
    assert coordinator.client.snapshots == 3
    assert coordinator.detection.description(0).text == "Person."

    # The next motion starts afresh.
    coordinator.alarm("Start")
    coordinator.alarm("Stop")
    await coordinator.settle()
    assert coordinator.detection.description(0).text == "Nothing recognised."
    coordinator.detection.async_shutdown()


async def test_a_detection_never_comes_before_its_description(watch: Any) -> None:
    """A notification sent on detection must not quote the previous picture."""
    coordinator = watch({"person": 0.6})
    states: list[tuple[bool, str]] = []
    coordinator.async_update_listeners = lambda: states.append(
        (
            coordinator.detection.confidence(0, "person") is not None,
            coordinator.detection.description(0).text,
        )
    )
    coordinator.alarm("Start")
    coordinator.alarm("Stop")
    await coordinator.settle()
    assert states == [(False, "Person."), (True, "Person.")]
    coordinator.detection.async_shutdown()


async def test_every_online_camera_is_described_at_the_start(watch: Any) -> None:
    coordinator = watch({"person": 0.6})
    coordinator.data.cameras.append({**CAMERA, "channel": 1, "online": False})
    await coordinator.detection.async_run()
    assert coordinator.client.snapshots == 1
    assert coordinator.detection.description(0).text == "Person."
    assert coordinator.detection.description(1) is None
    # A restart is not motion, so it must not trigger anyone's automation.
    assert coordinator.detection.confidence(0, "person") is None


async def test_a_failed_start_describes_nothing(watch: Any) -> None:
    coordinator = watch()
    coordinator.detection._detector.fail = True
    await coordinator.detection.async_run()
    assert coordinator.client.snapshots == 0


async def test_descriptions_refresh_without_any_motion(
    watch: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Many recorders never report motion, and a camera can fail at first."""
    coordinator = watch({"person": 0.6}, {"car": 0.6})
    coordinator.detection._interval = 0.0005  # minutes
    coordinator.client.fail = True
    task = asyncio.create_task(coordinator.detection.async_run())

    async def wait_for(text: str) -> None:
        async with asyncio.timeout(5):
            while (d := coordinator.detection.description(0)) is None or d.text != text:
                await asyncio.sleep(0.005)

    while coordinator.client.snapshots < 3:
        await asyncio.sleep(0.005)
    # Reported once rather than every time.
    assert caplog.text.count("could not describe channel 1: timed out") == 1
    coordinator.client.fail = False
    await wait_for("Person.")
    await wait_for("Car.")
    task.cancel()


async def test_the_description_sensor_says_how_old_it_is(watch: Any) -> None:
    coordinator = watch({"car": 0.6})
    entity = sensor.XmeyeDescriptionSensor(coordinator, coordinator.detection, 0)
    assert entity.native_value is None
    assert entity.extra_state_attributes["captured"] is None
    await coordinator.detection.async_describe(0)
    assert entity.native_value == "Car."
    assert entity.extra_state_attributes["captured"] is not None


async def test_a_camera_can_be_described_on_demand(watch: Any) -> None:
    coordinator = watch({"car": 0.6})
    camera = XmeyeCamera(coordinator, 0)
    assert (await camera.async_describe())["description"] == "Car."

    coordinator.client.fail = True
    with pytest.raises(HomeAssistantError, match="timed out"):
        await camera.async_describe()

    coordinator.detection = None
    with pytest.raises(ServiceValidationError):
        await camera.async_describe()


async def test_motion_without_detection_takes_no_snapshots(watch: Any) -> None:
    coordinator = watch()
    coordinator.detection = None
    coordinator.alarm("Start")
    assert coordinator.client.snapshots == 0
    assert coordinator.data.motion[0]["active"] is True

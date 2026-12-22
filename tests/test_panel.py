"""Tests for the page in the sidebar: what it is told, and what it can start.

These need Home Assistant importable, so they skip when it is not installed.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.xmeye import panel
from custom_components.xmeye.dvrip import DvripError
from custom_components.xmeye.playback import PlaybackError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util

FILE = {
    "FileName": "/idea0/2024-01-01/001/main.h264",
    "BeginTime": "2023-12-31 23:00:00",
    "EndTime": "2024-01-01 01:00:00",
}
# Every name the page uses, as (platform, key of the unique id).
KEYS = list(panel._ENTITIES.values())


class FakeConnection:
    """A browser, whose user may see everything except ``hidden``."""

    def __init__(self, *hidden: str) -> None:
        self.result: Any = None
        self.error: tuple[str, str] | None = None
        self.user = SimpleNamespace(
            permissions=SimpleNamespace(
                check_entity=lambda entity_id, _policy: entity_id not in hidden,
                access_all_entities=lambda _policy: not hidden,
            )
        )

    def send_result(self, _id: int, result: Any) -> None:
        self.result = result

    def send_error(self, _id: int, code: str, message: str) -> None:
        self.error = (code, message)


class FakeRegistry:
    """An entity registry holding every entity of the given channels."""

    def __init__(self, channels: int) -> None:
        self.entities = {
            f"{platform}.{key}_{channel}": SimpleNamespace(
                entity_id=f"{platform}.{key}_{channel}",
                unique_id=f"entry_{key}_{channel}",
                device_id=f"device{channel}",
                disabled_by=None,
            )
            for channel in range(channels)
            for platform, key in KEYS
        }

    def async_get(self, entity_id: str) -> Any:
        return self.entities.get(entity_id)

    def async_get_entity_id(self, platform: str, _domain: str, unique: str) -> Any:
        return next(
            (
                entity_id
                for entity_id, entity in self.entities.items()
                if entity.unique_id == unique and entity_id.startswith(f"{platform}.")
            ),
            None,
        )


class Setup:
    """One recorder with two cameras."""

    def __init__(self) -> None:
        self.files = [FILE]
        self.failure: DvripError | None = None
        self.searches: list[tuple[int, str, str]] = []
        self.played: list[tuple[str, datetime, datetime]] = []
        self.play_failure: PlaybackError | None = None
        self.registry = FakeRegistry(2)
        self.devices = {
            "recorder": SimpleNamespace(name="Recorder", name_by_user=None),
            "device0": SimpleNamespace(name="Channel 1", name_by_user="Driveway"),
            "device1": SimpleNamespace(name="Gate", name_by_user=None),
        }
        self.entry = SimpleNamespace(
            entry_id="entry",
            domain="xmeye",
            title="My recorder",
            disabled_by=None,
            state=ConfigEntryState.LOADED,
            runtime_data=SimpleNamespace(
                recorder_device_id="recorder",
                device_name="NVR",
                data=SimpleNamespace(cameras=[{"channel": 1}, {"channel": 0}]),
                async_ensure_connected=self._connect,
            ),
        )
        self.entries = [self.entry]
        self.waits: list[float | None] = []
        self.hass = SimpleNamespace(
            data={},
            config_entries=SimpleNamespace(
                async_entries=lambda _domain, include_disabled=True: self.entries,
                async_get_entry=lambda entry_id: (
                    self.entry if entry_id == "entry" else None
                ),
            ),
        )

    async def _connect(self) -> Any:
        return SimpleNamespace(search_recordings=self._search)

    async def _search(self, channel: int, start: str, end: str) -> list[dict[str, Any]]:
        self.searches.append((channel, start, end))
        if self.failure is not None:
            raise self.failure
        return self.files

    async def play(
        self, _hass: Any, _coordinator: Any, file: str, start: datetime, end: datetime
    ) -> Any:
        if self.play_failure is not None:
            raise self.play_failure
        self.played.append((file, start, end))

        async def wait_started(timeout: float | None) -> None:
            self.waits.append(timeout)
            played.video_start = start.replace(second=0)

        played = SimpleNamespace(
            token="token", video_start=start, async_wait_started=wait_started
        )
        return played

    def cameras(self, connection: FakeConnection | None = None) -> list[Any]:
        connection = connection or FakeConnection()
        panel.ws_cameras(self.hass, connection, {"id": 1})
        return connection.result["recorders"]

    async def ask(
        self, command: Any, connection: FakeConnection | None = None, **message: Any
    ) -> FakeConnection:
        """Send a command as a browser does, including its validation."""
        connection = connection or FakeConnection()
        message = {
            "id": 1,
            "type": command._ws_command,
            "entry_id": "entry",
            "channel": 0,
            **message,
        }
        checked = command._ws_schema(message)
        await command.__wrapped__(self.hass, connection, checked)
        return connection

    async def ask_to_play(
        self, time: str, connection: FakeConnection | None = None, **message: Any
    ) -> FakeConnection:
        return await self.ask(
            panel.ws_play,
            connection,
            **{
                "file": FILE["FileName"],
                "start": "2024-01-01 00:00:00",
                "end": "2024-01-01 01:00:00",
                "time": time,
                **message,
            },
        )


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch) -> Setup:
    setup = Setup()
    monkeypatch.setattr(panel.er, "async_get", lambda _hass: setup.registry)
    monkeypatch.setattr(
        panel.dr,
        "async_get",
        lambda _hass: SimpleNamespace(async_get=setup.devices.get),
    )
    monkeypatch.setattr(panel, "async_start_playback", setup.play)
    return setup


def test_cameras_come_with_their_names_and_entities(setup: Setup) -> None:
    [recorder] = setup.cameras()
    assert (recorder["name"], recorder["available"]) == ("Recorder", True)
    assert [(cam["channel"], cam["name"]) for cam in recorder["cameras"]] == [
        (0, "Driveway"),
        (1, "Gate"),
    ]
    assert recorder["cameras"][0]["entities"] == {
        "camera": "camera.camera_0",
        "online": "binary_sensor.online_0",
        "recording": "binary_sensor.recording_0",
        "alarm": "binary_sensor.alarm_0",
        "person": "binary_sensor.detected_person_0",
        "vehicle": "binary_sensor.detected_vehicle_0",
        "description": "sensor.description_0",
    }


def test_missing_and_disabled_entities_are_left_out(setup: Setup) -> None:
    del setup.registry.entities["sensor.description_0"]
    setup.registry.entities["binary_sensor.alarm_0"].disabled_by = "user"
    entities = setup.cameras()[0]["cameras"][0]["entities"]
    assert "description" not in entities
    assert "alarm" not in entities


def test_recorder_that_is_off_is_still_listed(setup: Setup) -> None:
    setup.entry.state = ConfigEntryState.SETUP_RETRY
    [recorder] = setup.cameras()
    assert recorder["name"] == "My recorder"
    assert not recorder["available"]
    assert recorder["cameras"] == []


async def test_only_cameras_the_user_may_see_are_there(setup: Setup) -> None:
    limited = FakeConnection("camera.camera_0")
    [recorder] = setup.cameras(limited)
    assert [cam["channel"] for cam in recorder["cameras"]] == [1]

    await setup.ask(panel.ws_recordings, limited, day="2024-01-01")
    assert limited.error is not None
    assert limited.error[0] == "not_found"
    assert setup.searches == []


@pytest.mark.parametrize(
    ("message", "code"),
    [({"entry_id": "other"}, "not_found"), ({"channel": 5}, "not_found")],
)
async def test_unknown_camera(setup: Setup, message: dict[str, Any], code: str) -> None:
    answer = await setup.ask(panel.ws_recordings, day="2024-01-01", **message)
    assert answer.error is not None
    assert answer.error[0] == code


async def test_recordings_of_a_day(setup: Setup) -> None:
    later = {
        "FileName": "later",
        "BeginTime": "2024-01-01 23:00:00",
        "EndTime": "2024-01-02 00:00:01",
    }
    broken = {"FileName": "broken", "BeginTime": "yesterday", "EndTime": ""}
    setup.files = [later, broken, FILE]
    answer = await setup.ask(panel.ws_recordings, day="2024-01-01")
    assert setup.searches == [(0, "2024-01-01 00:00:00", "2024-01-01 23:59:59")]
    # In order, and only the part that is on this day.
    assert answer.result["recordings"] == [
        {
            "file": FILE["FileName"],
            "start": "2024-01-01 00:00:00",
            "end": "2024-01-01 01:00:00",
            "file_start": "2023-12-31 23:00:00",
        },
        {
            "file": "later",
            "start": "2024-01-01 23:00:00",
            "end": "2024-01-02 00:00:00",
            "file_start": "2024-01-01 23:00:00",
        },
    ]


async def test_length_of_a_day_with_a_clock_change(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    zone = dt_util.get_time_zone("Europe/Berlin")
    if zone is None:
        pytest.skip("no time zone data")
    monkeypatch.setattr(panel.dt_util, "get_default_time_zone", lambda: zone)
    answer = await setup.ask(panel.ws_recordings, day="2024-03-31")
    assert answer.result["day_start"] == "2024-03-30T23:00:00+00:00"
    assert answer.result["day_end"] == "2024-03-31T22:00:00+00:00"


async def test_recorder_that_fails_to_search(setup: Setup) -> None:
    setup.failure = DvripError("disk error")
    answer = await setup.ask(panel.ws_recordings, day="2024-01-01")
    assert answer.error == ("recorder_error", "disk error")


@pytest.mark.parametrize("day", ["2024-02-30", "", None, 5, "0002-01-01", "9999-12-31"])
async def test_a_day_has_to_be_one(setup: Setup, day: Any) -> None:
    with pytest.raises(panel.vol.Invalid):
        await setup.ask(panel.ws_recordings, day=day)


async def test_playing_starts_just_before_the_time(setup: Setup) -> None:
    answer = await setup.ask_to_play("2024-01-01 00:20:10")
    assert setup.played == [
        (
            FILE["FileName"],
            datetime(2024, 1, 1, 0, 20, 7),
            datetime(2024, 1, 1, 0, 25, 10),
        )
    ]
    url = answer.result.pop("url")
    assert url.startswith("/api/xmeye/recording/entry/token/")
    # The start is that of the first picture, not the one asked for, and that is
    # only known once it arrived, however long that takes.
    assert setup.waits == [None]
    assert answer.result == {
        "start": "2024-01-01 00:20:00",
        "end": "2024-01-01 00:25:10",
    }


@pytest.mark.parametrize(
    ("time", "start", "end"),
    [
        # Not from before the recording.
        ("2024-01-01 00:00:01", (0, 0, 0), (0, 5, 1)),
        # A last bit that is too short to be a piece of its own is added.
        ("2024-01-01 00:54:40", (0, 54, 37), (1, 0, 0)),
        ("2024-01-01 00:59:59", (0, 59, 56), (1, 0, 0)),
    ],
)
async def test_playing_stays_within_the_recording(
    setup: Setup, time: str, start: tuple[int, ...], end: tuple[int, ...]
) -> None:
    await setup.ask_to_play(time)
    assert setup.played[0][1:] == (
        datetime(2024, 1, 1, *start),
        datetime(2024, 1, 1, *end),
    )


@pytest.mark.parametrize("time", ["2023-12-31 23:59:59", "2024-01-01 01:00:00"])
async def test_time_outside_the_recording(setup: Setup, time: str) -> None:
    answer = await setup.ask_to_play(time)
    assert answer.error is not None
    assert answer.error[0] == "invalid_format"
    assert setup.played == []


async def test_picture_before_midnight_is_used_to_start(setup: Setup) -> None:
    await setup.ask_to_play("2024-01-01 00:00:00", start="2023-12-31 23:00:00")
    assert setup.played[0][1] == datetime(2023, 12, 31, 23, 59, 57)


async def test_recording_of_a_hidden_camera_is_not_played(setup: Setup) -> None:
    limited = FakeConnection("camera.camera_1")
    await setup.ask_to_play("2024-01-01 00:20:00", limited, file="of another camera")
    assert limited.error == ("not_found", "No such recording")
    assert setup.played == []

    await setup.ask_to_play("2024-01-01 00:20:00", limited)
    assert setup.searches[-1] == (0, "2024-01-01 00:00:00", "2024-01-01 23:59:59")
    assert len(setup.played) == 1


async def test_reason_for_not_playing_is_told(setup: Setup) -> None:
    setup.play_failure = PlaybackError("The recorder refused")
    answer = await setup.ask_to_play("2024-01-01 00:20:00")
    assert answer.error == ("playback_failed", "The recorder refused")


async def test_page_is_in_the_sidebar_once(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered: list[dict[str, Any]] = []
    removed: list[str] = []

    async def integration(_hass: Any, _domain: str) -> Any:
        return SimpleNamespace(version="1.2.3")

    async def register(_hass: Any, **options: Any) -> None:
        registered.append(options)

    monkeypatch.setattr(panel, "async_get_integration", integration)
    monkeypatch.setattr(panel.panel_custom, "async_register_panel", register)
    monkeypatch.setattr(
        panel.frontend, "async_remove_panel", lambda _hass, path: removed.append(path)
    )
    await panel.async_show_panel(setup.hass)
    await panel.async_show_panel(setup.hass)
    assert len(registered) == 1
    # The version is in the address, so that an update is not hidden by a cache.
    assert registered[0]["module_url"] == "/xmeye_static/panel.js?v=1.2.3"
    # Only newer versions know this option.
    assert "handle_safe_area" not in registered[0]

    # It goes away with the last recorder that is in use, however that happens.
    listeners: list[Any] = []

    async def static_paths(_paths: list[Any]) -> None:
        pass

    setup.hass.http = SimpleNamespace(async_register_static_paths=static_paths)
    monkeypatch.setattr(panel.websocket_api, "async_register_command", lambda *_: None)
    monkeypatch.setattr(
        panel,
        "async_dispatcher_connect",
        lambda _hass, signal, target: listeners.append((signal, target)),
    )
    await panel.async_setup_panel(setup.hass)
    [(signal, changed)] = listeners
    assert signal is panel.SIGNAL_CONFIG_ENTRY_CHANGED
    changed("updated", SimpleNamespace(domain="xmeye"))
    assert removed == []
    setup.entries.clear()
    changed("updated", SimpleNamespace(domain="another"))
    assert removed == []
    changed("updated", SimpleNamespace(domain="xmeye"))
    changed("removed", SimpleNamespace(domain="xmeye"))
    assert removed == ["xmeye"]


async def test_page_keeps_clear_of_notches_by_itself(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered: list[bool] = []

    async def integration(_hass: Any, _domain: str) -> Any:
        return SimpleNamespace(version="1.2.3")

    async def register(_hass: Any, handle_safe_area: bool = False, **_: Any) -> None:
        registered.append(handle_safe_area)

    monkeypatch.setattr(panel, "async_get_integration", integration)
    monkeypatch.setattr(panel.panel_custom, "async_register_panel", register)
    await panel.async_show_panel(setup.hass)
    assert registered == [True]


async def test_files_are_served(setup: Setup) -> None:
    served: list[Any] = []

    async def static_paths(paths: list[Any]) -> None:
        served.extend(paths)

    setup.hass.http = SimpleNamespace(async_register_static_paths=static_paths)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(panel.websocket_api, "async_register_command", lambda *_: None)
        patch.setattr(panel, "async_dispatcher_connect", lambda *_: None)
        await panel.async_setup_panel(setup.hass)
    assert all(Path(path.path).is_file() for path in served)
    # The page changes with updates, a certain version of the player does not.
    assert [(path.url_path, path.cache_headers) for path in served] == [
        ("/xmeye_static/panel.js", False),
        (f"/xmeye_static/{panel._PLAYER}", True),
    ]


def test_files_of_the_page_are_there() -> None:
    folder = Path(panel.__file__).parent / "frontend"
    page = (folder / "panel.js").read_text(encoding="utf-8")
    assert 'customElements.define("xmeye-panel"' in page
    assert f'const PLAYER = "{panel._PLAYER}"' in page
    assert "Apache License" in (folder / "hls.LICENSE").read_text(encoding="utf-8")

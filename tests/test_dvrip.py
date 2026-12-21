"""Tests for the DVRIP protocol client, driven by a fake device."""

from __future__ import annotations

import asyncio
import contextlib
import json
import struct
from typing import Any

import pytest
import xmeye_dvrip
from xmeye_dvrip import (
    CMD_ALARM_INFO,
    CMD_ALARM_SET,
    CMD_FILE_QUERY,
    CMD_KEEPALIVE,
    CMD_LOGIN,
    CMD_PLAYBACK_CLAIM,
    CMD_PLAYBACK_CONTROL,
    CMD_SNAP,
    CMD_TALK_DATA,
    HEADER_LEN,
    DvripAuthError,
    DvripClient,
    DvripConnectionError,
    DvripError,
    sofia_hash,
)


def frame(cmd: int, payload: bytes, session: int = 0, end: int = 0) -> bytes:
    """Build a DVRIP frame the way a device would."""
    head = bytearray(HEADER_LEN)
    head[0] = 0xFF
    struct.pack_into("<I", head, 4, session)
    head[13] = end
    struct.pack_into("<H", head, 14, cmd)
    struct.pack_into("<I", head, 16, len(payload))
    return bytes(head) + payload


def json_frame(cmd: int, body: dict[str, Any]) -> bytes:
    """Build a JSON reply frame."""
    return frame(cmd, json.dumps(body).encode() + b"\x0a\x00")


class FakeDevice:
    """A minimal DVRIP server that records what it was sent."""

    def __init__(self, *, login_ret: int = 100, talk_claim_ret: int = 100) -> None:
        """Initialise the fake device."""
        self.login_ret = login_ret
        self.talk_claim_ret = talk_claim_ret
        self.received: list[tuple[int, bytes]] = []
        self.server: asyncio.Server | None = None
        self.port = 0
        self.writer: asyncio.StreamWriter | None = None
        # Raw chunks a "DownloadStart" answers with, before the terminating
        # zero-length frame that signals end-of-file.
        self.download_chunks: list[bytes] = [b"chunk-one", b"chunk-two"]
        self.download_end = frame(1426, b"", end=1)
        # Only some firmwares answer DownloadStart with JSON first.
        self.download_reply: dict[str, Any] | None = None
        # What a search finds, in answers of at most 64; None to find nothing.
        self.files: list[dict[str, str]] | None = None
        self.files_ret = 100
        # Simulates a device that drops the connection mid-transfer instead
        # of ever sending the zero-length end-of-file frame.
        self.drop_connection_instead_of_eof = False
        # Simulates a device that drops the connection partway through a
        # snapshot, instead of ever completing the JPEG.
        self.drop_connection_on_snapshot = False
        # Simulates a recorder that answers a snapshot only after the client
        # gave up on it: the reply is sent ahead of the next one.
        self.late_snapshot = False
        self.owed = b""
        # What WorkState reports per channel.
        self.alarm_state: dict[str, Any] = {"VideoLoss": "0x00000000"}
        self.channel_state = [
            {"Bitrate": 1024, "Record": True},
            {"Bitrate": 0, "Record": False},
        ]

    async def start(self) -> None:
        """Listen on an ephemeral loopback port."""
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Shut the listener down.

        ``wait_closed()`` has been observed to hang indefinitely on some
        asyncio builds even after the connection handler has already
        returned (a bug in the interpreter's Server implementation, not
        something a test double can control), so it is bounded rather than
        awaited outright.
        """
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.server.wait_closed(), timeout=0.5)

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Serve one client until it disconnects."""
        self.writer = writer
        claimed = False
        try:
            while True:
                head = await reader.readexactly(HEADER_LEN)
                (length,) = struct.unpack_from("<I", head, 16)
                (cmd,) = struct.unpack_from("<H", head, 14)
                payload = await reader.readexactly(length) if length else b""
                self.received.append((cmd, payload))
                if cmd == CMD_PLAYBACK_CONTROL and self._is_download_start(payload):
                    if self.download_reply is not None:
                        writer.write(json_frame(cmd + 1, self.download_reply))
                    for chunk in self.download_chunks:
                        writer.write(frame(1426, chunk))
                        await writer.drain()
                    if self.drop_connection_instead_of_eof:
                        writer.close()
                        return
                    writer.write(self.download_end)
                    await writer.drain()
                    continue
                if cmd == CMD_PLAYBACK_CLAIM:
                    # Accepted once per connection, whatever happens afterwards.
                    ret = 103 if claimed else 100
                    claimed = True
                    writer.write(
                        json_frame(cmd + 1, {"Name": "OPPlayBack", "Ret": ret})
                    )
                    await writer.drain()
                    continue
                if cmd == CMD_SNAP and self.drop_connection_on_snapshot:
                    writer.write(frame(cmd + 1, b"\xff\xd8junk"))  # no EOI marker
                    await writer.drain()
                    writer.close()
                    return
                reply = self._reply(cmd, payload)
                if cmd == CMD_SNAP and self.late_snapshot:
                    self.owed = reply
                    continue
                reply, self.owed = self.owed + reply, b""
                if reply:
                    writer.write(reply)
                    await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass

    @staticmethod
    def _is_download_start(payload: bytes) -> bool:
        """Whether a PlayBack control frame is a DownloadStart request."""
        body = json.loads(payload.rstrip(b"\x00\n"))
        return (
            body.get("Name") == "OPPlayBack"
            and body.get("OPPlayBack", {}).get("Action") == "DownloadStart"
        )

    def _reply(self, cmd: int, payload: bytes) -> bytes:
        """Produce the device's answer to one command."""
        if cmd == CMD_LOGIN:
            return json_frame(
                cmd + 1,
                {
                    "Ret": self.login_ret,
                    "SessionID": "0x0000ABCD",
                    "ChannelNum": 2,
                },
            )
        if cmd == CMD_SNAP:
            # Real devices dribble the JPEG across several frames.
            return frame(cmd + 1, b"\xff\xd8junk") + frame(cmd + 1, b"more\xff\xd9")
        if cmd == CMD_TALK_DATA:
            return b""  # audio frames are never acknowledged
        body = json.loads(payload.rstrip(b"\x00\n"))
        name = body.get("Name", "")
        if cmd == CMD_FILE_QUERY:
            if self.files is None:
                return json_frame(cmd + 1, {"Name": name, "Ret": self.files_ret})
            begin = body[name]["BeginTime"]
            files = [file for file in self.files if file["BeginTime"] >= begin][:64]
            return json_frame(cmd + 1, {"Name": name, "Ret": 100, name: files})
        if name == "OPTalk":
            if body["OPTalk"]["Action"] == "Claim":
                return json_frame(
                    cmd + 1, {"Ret": self.talk_claim_ret, "Name": "OPTalk"}
                )
            return b""
        if name == "ChannelTitle":
            return json_frame(cmd + 1, {"Ret": 100, "ChannelTitle": ["Front", "Back"]})
        if name == "NetWork.RemoteDevice":
            return json_frame(
                cmd + 1,
                {
                    "Ret": 100,
                    "NetWork.RemoteDevice": [
                        {
                            "Channel": 0,
                            "Enable": True,
                            "IPAddress": "192.168.1.50",
                            "Port": 34567,
                            "UserName": "camuser",
                            "PassWord": "",
                        },
                        {
                            "Channel": 1,
                            "Enable": False,
                            "IPAddress": "192.168.0.10",
                        },
                    ],
                },
            )
        if name == "WorkState":
            return json_frame(
                cmd + 1,
                {
                    "Ret": 100,
                    "WorkState": {
                        "AlarmState": self.alarm_state,
                        "ChannelState": self.channel_state,
                    },
                },
            )
        if name == "Missing":
            return json_frame(cmd + 1, {"Ret": 607, "Name": "Missing"})
        return json_frame(cmd + 1, {"Ret": 100, "Name": name})

    async def push_alarm(self, info: dict[str, Any]) -> None:
        """Send an unsolicited AlarmInfo frame, the way a real device would."""
        assert self.writer is not None
        self.writer.write(
            json_frame(CMD_ALARM_INFO, {"Name": "AlarmInfo", "AlarmInfo": info})
        )
        await self.writer.drain()


@pytest.fixture
async def device():
    """Run a fake device for the duration of a test."""
    dev = FakeDevice()
    await dev.start()
    yield dev
    await dev.stop()


async def connect(dev: FakeDevice) -> DvripClient:
    """Return a logged-in client talking to ``dev``."""
    client = DvripClient(host="127.0.0.1", port=dev.port, password="secret")
    await client.connect()
    await client.login()
    return client


def test_sofia_hash_reference_vector() -> None:
    """The empty password must hash to the documented value."""
    assert sofia_hash("") == "tlJwpbo6"
    assert len(sofia_hash("anything")) == 8


async def test_login_sets_session_and_channels(device: FakeDevice) -> None:
    """A successful login records the session id and channel count."""
    client = await connect(device)
    try:
        assert client.session == 0xABCD
        assert client.channel_count == 2
        cmd, payload = device.received[0]
        assert cmd == CMD_LOGIN
        body = json.loads(payload.rstrip(b"\x00\n"))
        assert body["PassWord"] == sofia_hash("secret")
        assert body["UserName"] == "admin"
    finally:
        await client.close()


async def test_login_failure_raises_auth_error() -> None:
    """Ret 106 is surfaced as an authentication error."""
    dev = FakeDevice(login_ret=106)
    await dev.start()
    client = DvripClient(host="127.0.0.1", port=dev.port)
    try:
        await client.connect()
        with pytest.raises(DvripAuthError) as excinfo:
            await client.login()
        assert excinfo.value.ret == 106
    finally:
        await client.close()
        await dev.stop()


async def test_get_config_error_ret_raises(device: FakeDevice) -> None:
    """A non-OK Ret on a config read becomes a DvripError."""
    client = await connect(device)
    try:
        with pytest.raises(DvripError) as excinfo:
            await client.get_config("Missing")
        assert excinfo.value.ret == 607
    finally:
        await client.close()


async def test_list_cameras_merges_sources(device: FakeDevice) -> None:
    """Channel list merges remote config, titles and live state."""
    client = await connect(device)
    try:
        cameras = await client.list_cameras()
    finally:
        await client.close()

    assert len(cameras) == 2
    first, second = cameras
    assert first["title"] == "Front"
    assert first["type"] == "ip"
    assert first["online"] is True
    assert first["recording"] is True
    assert first["bitrate"] == 1024
    # Credentials come through so a caller can open a direct camera session.
    assert first["ip"] == "192.168.1.50"
    assert first["port"] == 34567
    assert first["username"] == "camuser"
    # The placeholder address must not be reported as a configured camera.
    assert second["configured"] is False
    assert second["ip"] is None
    assert second["type"] == "empty"
    assert second["username"] == ""


async def test_a_camera_stays_until_its_video_is_lost(device: FakeDevice) -> None:
    """Only video proves there is a camera, and it may pause after that."""
    empty = {"Bitrate": 0, "Record": True}
    device.channel_state = [{"Bitrate": 900, "Record": True}, empty]
    client = await connect(device)
    try:
        assert (await client.list_cameras())[1]["type"] == "empty"
        assert client.seen_channels == {0}

        device.channel_state = [empty, {"Bitrate": 500, "Record": True}]
        assert (await client.list_cameras())[1]["online"] is True

        # A still picture drops the bitrate to 0 on a camera that works.
        device.channel_state = [empty, empty]
        camera = (await client.list_cameras())[1]
        assert (camera["type"], camera["online"]) == ("analog", True)

        # Not recording either, as with recording on motion only.
        device.channel_state = [empty, {"Bitrate": 0, "Record": False}]
        camera = (await client.list_cameras())[1]
        assert (camera["type"], camera["online"]) == ("analog", True)

        # Only lost video takes it offline.
        device.alarm_state = {"VideoLoss": "0x00000002"}
        camera = (await client.list_cameras())[1]
        assert (camera["type"], camera["online"]) == ("analog", False)
    finally:
        await client.close()


@pytest.mark.parametrize(
    ("value", "channels"),
    [
        (0, set()),
        (5, {0, 2}),
        ("0x00000012", {1, 4}),
        ("junk", set()),
        ([False, True, True], {1, 2}),
        (None, set()),
        (True, set()),
    ],
)
def test_channel_bits(value: Any, channels: set[int]) -> None:
    assert xmeye_dvrip._channel_bits(value) == channels


async def test_a_late_snapshot_does_not_shift_the_replies(device: FakeDevice) -> None:
    """Each reply must still go to the request it belongs to."""
    client = await connect(device)
    client.timeout = 0.2
    device.late_snapshot = True
    try:
        with pytest.raises(DvripError, match="timed out"):
            await client.snapshot(0)
        assert await client.channel_titles() == ["Front", "Back"]
        assert "ChannelState" in await client.work_state()
    finally:
        await client.close()


async def test_snapshot_reassembles_across_frames(device: FakeDevice) -> None:
    """A JPEG split over several frames is returned whole."""
    client = await connect(device)
    try:
        image = await client.snapshot(0)
    finally:
        await client.close()
    assert image.startswith(b"\xff\xd8")
    assert image.endswith(b"\xff\xd9")
    assert image == b"\xff\xd8junkmore\xff\xd9"


async def test_snapshot_leaves_client_usable(device: FakeDevice) -> None:
    """Collector mode is torn down so JSON commands still work afterwards."""
    client = await connect(device)
    try:
        await client.snapshot(0)
        titles = await client.channel_titles()
        assert titles == ["Front", "Back"]
    finally:
        await client.close()


async def test_send_alaw_pads_and_frames_audio(device: FakeDevice) -> None:
    """Audio is padded to whole frames and prefixed with the media header."""
    client = await connect(device)
    try:
        await client.start_talk()
        device.received.clear()
        # 500 bytes pads up to two 320-byte frames.
        sent = await client.send_alaw(b"\x55" * 500, packet_size=320)
    finally:
        await client.close()

    assert sent == 2
    audio = [p for cmd, p in device.received if cmd == CMD_TALK_DATA]
    assert len(audio) == 2
    for packet in audio:
        assert len(packet) == 328  # 8-byte media header + 320 samples
        assert packet[:4] == b"\x00\x00\x01\xfa"
        assert packet[4] == 14  # G.711 A-law
        assert packet[5] == 2  # 8 kHz
        assert struct.unpack_from("<H", packet, 6)[0] == 320
    # The tail of the last frame is A-law silence, not zeroes.
    assert audio[1].endswith(b"\xd5")


async def test_send_alaw_honours_cancellation(device: FakeDevice) -> None:
    """Setting the cancel event stops the stream early."""
    client = await connect(device)
    cancel = asyncio.Event()
    cancel.set()
    try:
        await client.start_talk()
        sent = await client.send_alaw(b"\x55" * 3200, cancel=cancel)
    finally:
        await client.close()
    assert sent == 0


async def test_start_talk_defaults_to_device_audio_out(device: FakeDevice) -> None:
    """Without a channel, the claim carries no Channel field."""
    client = await connect(device)
    try:
        device.received.clear()
        await client.start_talk()
    finally:
        await client.close()
    claim = json.loads(device.received[0][1].rstrip(b"\x00\n"))
    assert claim["OPTalk"]["Action"] == "Claim"
    assert "Channel" not in claim["OPTalk"]


async def test_start_talk_with_channel_targets_one_camera(
    device: FakeDevice,
) -> None:
    """Per-channel talk puts the channel in both the claim and the start."""
    client = await connect(device)
    try:
        device.received.clear()
        await client.start_talk(channel=1)
    finally:
        await client.close()

    claim, start = (json.loads(p.rstrip(b"\x00\n")) for _, p in device.received[:2])
    assert claim["OPTalk"]["Channel"] == 1
    assert claim["OPTalk"]["AudioFormat"]["EncodeType"] == "G711_ALAW"
    assert start["OPTalk"]["Action"] == "Start"
    assert start["OPTalk"]["Channel"] == 1


async def test_per_channel_talk_rejection_explains_itself() -> None:
    """Ret 103 on a channel claim points the user at the direct route."""
    dev = FakeDevice(talk_claim_ret=103)
    await dev.start()
    client = DvripClient(host="127.0.0.1", port=dev.port)
    try:
        await client.connect()
        await client.login()
        with pytest.raises(DvripError) as excinfo:
            await client.start_talk(channel=1)
        assert excinfo.value.ret == 103
        assert "does not support per-channel talk" in str(excinfo.value)
    finally:
        await client.close()
        await dev.stop()


async def test_ptz_sends_expected_body(device: FakeDevice) -> None:
    """PTZ moves carry the channel, step and stop flag the device expects."""
    client = await connect(device)
    try:
        device.received.clear()
        await client.ptz("DirectionLeft", channel=1, step=3)
        await client.ptz("DirectionLeft", channel=1, step=3, stop=True)
    finally:
        await client.close()

    bodies = [json.loads(p.rstrip(b"\x00\n")) for _, p in device.received]
    move, stop = bodies
    assert move["OPPTZControl"]["Command"] == "DirectionLeft"
    assert move["OPPTZControl"]["Parameter"]["Channel"] == 1
    assert move["OPPTZControl"]["Parameter"]["Step"] == 3
    assert move["OPPTZControl"]["Parameter"]["Pattern"] == "SetBegin"
    # A directional move must not carry Preset: -1 (some firmware drops the
    # whole command); 65535 is the "no preset" sentinel other clients use.
    assert move["OPPTZControl"]["Parameter"]["Preset"] == 65535
    assert stop["OPPTZControl"]["Parameter"]["Pattern"] == "Stop"
    # Unlike the move that started it, the stop message must keep Preset: -1.
    assert stop["OPPTZControl"]["Parameter"]["Preset"] == -1


async def test_goto_preset_sends_the_real_preset_number(device: FakeDevice) -> None:
    """Unlike movement commands, preset commands carry the caller's preset."""
    client = await connect(device)
    try:
        device.received.clear()
        await client.ptz("GotoPreset", channel=0, preset=7)
    finally:
        await client.close()

    body = json.loads(device.received[0][1].rstrip(b"\x00\n"))
    assert body["OPPTZControl"]["Parameter"]["Preset"] == 7


async def test_session_id_is_formatted_for_the_device(device: FakeDevice) -> None:
    """Commands carry the session id in the device's 0xXXXXXXXX form."""
    client = await connect(device)
    try:
        device.received.clear()
        await client.keep_alive()
    finally:
        await client.close()
    body = json.loads(device.received[0][1].rstrip(b"\x00\n"))
    assert body["SessionID"] == "0x0000ABCD"


async def test_start_alarm_monitor_sends_subscribe_request(device: FakeDevice) -> None:
    """Subscribing sends an empty-name AlarmSet request."""
    client = await connect(device)
    try:
        device.received.clear()
        await client.start_alarm_monitor()
    finally:
        await client.close()

    cmd, payload = device.received[0]
    assert cmd == CMD_ALARM_SET
    body = json.loads(payload.rstrip(b"\x00\n"))
    assert body["Name"] == ""
    assert body["SessionID"] == "0x0000ABCD"


MOTION_START = {"Channel": 0, "Event": "MotionDetect", "State": "Start"}


async def test_alarm_push_reaches_callback_without_consuming_replies(
    device: FakeDevice,
) -> None:
    """An unsolicited AlarmInfo frame goes to the callback, not the next waiter."""
    client = await connect(device)
    events: list[dict[str, Any]] = []
    client.set_alarm_callback(events.append)
    try:
        await client.start_alarm_monitor()
        await device.push_alarm(MOTION_START)
        for _ in range(50):
            if events:
                break
            await asyncio.sleep(0.01)
        # A normal request sent afterward must get its own reply, proving the
        # alarm frame was not consumed by the waiter queue instead.
        titles = await client.channel_titles()
    finally:
        await client.close()

    assert events == [MOTION_START]
    assert titles == ["Front", "Back"]


async def test_alarm_callback_error_does_not_kill_read_loop(device: FakeDevice) -> None:
    """A misbehaving alarm callback must not take the connection down with it."""
    client = await connect(device)

    def _broken(_info: dict[str, Any]) -> None:
        raise ValueError("boom")

    client.set_alarm_callback(_broken)
    try:
        await client.start_alarm_monitor()
        await device.push_alarm(MOTION_START)
        await asyncio.sleep(0.05)
        titles = await client.channel_titles()
    finally:
        await client.close()
    assert titles == ["Front", "Back"]


async def download(client: DvripClient) -> bytes:
    """Receive a whole recording."""
    return b"".join(
        [data async for data in client.stream_recording("f.h264", "start", "end")]
    )


def playback_actions(device: FakeDevice) -> list[str]:
    """List what the device was asked to do with recordings."""
    return [
        json.loads(p.rstrip(b"\x00\n"))["OPPlayBack"]["Action"]
        for cmd, p in device.received
        if cmd in (CMD_PLAYBACK_CLAIM, CMD_PLAYBACK_CONTROL)
    ]


async def test_recording_arrives_up_to_the_empty_frame(device: FakeDevice) -> None:
    # Media may well start with the byte that JSON starts with.
    device.download_chunks = [b"{chunk-one", b"chunk-two"]
    client = await connect(device)
    assert await download(client) == b"{chunk-onechunk-two"
    # The recorder never answers a DownloadStop, so it is not sent.
    assert playback_actions(device) == ["Claim", "DownloadStart"]
    # A connection is good for one recording, so it must not be used again.
    assert not client.connected
    await client.close()


async def test_recording_ends_at_the_end_flag_or_message(device: FakeDevice) -> None:
    for ending in (
        frame(1426, b"last", end=1),
        frame(1426, b"last") + frame(1423, b""),
    ):
        device.download_end = ending
        client = await connect(device)
        assert await download(client) == b"chunk-onechunk-twolast"
        await client.close()


async def test_second_claim_on_a_connection_is_refused_but_a_new_one_works(
    device: FakeDevice,
) -> None:
    """The fake behaves like a real recorder, where this broke all later playback."""
    client = await connect(device)
    claim = {"Name": "OPPlayBack", "OPPlayBack": {"Action": "Claim"}}
    assert (await client.send_json(CMD_PLAYBACK_CLAIM, claim))["Ret"] == 100
    with pytest.raises(DvripError, match="not permitted"):
        await download(client)
    await client.close()

    for _ in range(2):
        client = await connect(device)
        assert await download(client) == b"chunk-onechunk-two"
        await client.close()


async def test_recording_start_can_be_confirmed_or_refused(device: FakeDevice) -> None:
    device.download_reply = {"Name": "OPPlayBack", "Ret": 100}
    client = await connect(device)
    assert await download(client) == b"chunk-onechunk-two"
    await client.close()

    device.download_reply = {"Name": "OPPlayBack", "Ret": 107}
    client = await connect(device)
    with pytest.raises(DvripError, match="permissions"):
        await download(client)
    await client.close()


async def test_leaving_a_recording_early_closes_the_connection(
    device: FakeDevice,
) -> None:
    client = await connect(device)
    recording = client.stream_recording("f.h264", "start", "end")
    assert await anext(recording) == b"chunk-one"
    await recording.aclose()
    assert not client.connected
    await client.close()


async def test_recording_fails_when_the_connection_drops(device: FakeDevice) -> None:
    device.drop_connection_instead_of_eof = True
    client = await connect(device)
    with pytest.raises(DvripConnectionError, match="closed the connection"):
        await asyncio.wait_for(download(client), timeout=2)
    await client.close()


async def test_recording_fails_when_nothing_arrives(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(xmeye_dvrip, "DOWNLOAD_STALL_TIMEOUT", 0.05)
    device.download_end = b""
    client = await connect(device)
    with pytest.raises(DvripConnectionError, match="stopped sending"):
        await download(client)
    await client.close()


async def test_long_download_keeps_the_session_alive(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(xmeye_dvrip, "DOWNLOAD_KEEPALIVE_INTERVAL", -1)
    client = await connect(device)
    assert await download(client) == b"chunk-onechunk-two"
    await client.close()
    assert CMD_KEEPALIVE in [cmd for cmd, _ in device.received]


async def test_lost_connection_is_noticed(device: FakeDevice) -> None:
    """Otherwise the next request waits for an answer that cannot come."""
    client = await connect(device)
    assert client.connected
    assert device.writer is not None
    device.writer.close()
    for _ in range(100):
        if not client.connected:
            break
        await asyncio.sleep(0.01)
    assert not client.connected
    await client.close()


async def test_media_frames_do_not_answer_requests(device: FakeDevice) -> None:
    client = await connect(device)
    assert device.writer is not None
    device.owed = frame(1426, b"video") + frame(1433, b"sound")
    assert await client.channel_titles() == ["Front", "Back"]
    await client.close()


def recorded_file(index: int) -> dict[str, str]:
    """Describe one of a day's many short recordings."""
    minute = f"2024-01-01 {index // 60:02}:{index % 60:02}"
    return {
        "FileName": f"{index}.h264",
        "BeginTime": f"{minute}:00",
        "EndTime": f"{minute}:59",
    }


async def test_search_continues_after_a_full_answer(device: FakeDevice) -> None:
    device.files = [recorded_file(index) for index in range(150)]
    client = await connect(device)
    found = await client.search_recordings(0, "2024-01-01 00:00:00", "x")
    await client.close()
    assert found == device.files


async def test_search_ends_when_the_answer_repeats(device: FakeDevice) -> None:
    device.files = [recorded_file(0)] * 64
    client = await connect(device)
    assert await client.search_recordings(0, "2024-01-01 00:00:00", "x") == [
        recorded_file(0)
    ]
    await client.close()


async def test_search_tells_nothing_found_from_refused(device: FakeDevice) -> None:
    client = await connect(device)
    device.files_ret = 119
    assert await client.search_recordings(0, "a", "b") == []
    device.files_ret = 107
    with pytest.raises(DvripError, match="permissions"):
        await client.search_recordings(0, "a", "b")
    await client.close()


async def test_snapshot_fails_fast_when_connection_drops(device: FakeDevice) -> None:
    """Same fix, exercised through the other collector-based operation."""
    device.drop_connection_on_snapshot = True
    client = await connect(device)
    try:
        with pytest.raises(DvripError):
            await asyncio.wait_for(client.snapshot(0), timeout=2)
    finally:
        await client.close()


def stub_client(
    remote: Any, state: Any, seen: set[int] | None = None
) -> xmeye_dvrip.DvripClient:
    """A client whose channel reads answer, or fail, as given."""
    client = xmeye_dvrip.DvripClient(host="127.0.0.1", username="u", password="p")
    client.seen_channels = set(seen or ())

    async def answer(value: Any) -> Any:
        if isinstance(value, Exception):
            raise value
        return value

    async def get_config(name: str, *_: Any) -> Any:
        return await answer(remote)

    async def titles() -> list[str]:
        return []

    async def work_state() -> Any:
        return await answer(state)

    client.get_config = get_config  # type: ignore[method-assign]
    client.channel_titles = titles  # type: ignore[method-assign]
    client.work_state = work_state  # type: ignore[method-assign]
    return client


STATE = {"ChannelState": [{"Bitrate": 0, "Record": False}], "AlarmState": {}}


@pytest.mark.parametrize(
    ("remote", "state", "complete"),
    [
        ([], STATE, True),
        # A recorder without IP cameras has no such setting: that is an answer.
        (xmeye_dvrip.DvripError("Ret 607"), STATE, True),
        (xmeye_dvrip.DvripConnectionError("timed out"), STATE, False),
        ([], xmeye_dvrip.DvripConnectionError("timed out"), False),
        ([], {"AlarmState": {}}, False),
    ],
)
async def test_an_unanswered_read_leaves_the_slots_unknown(
    remote: Any, state: Any, complete: bool
) -> None:
    client = stub_client(remote, state)
    await client.list_cameras()
    assert client.channels_complete is complete


@pytest.mark.parametrize(
    ("record", "kind", "online"),
    [(True, "analog", True), (False, "empty", False)],
)
async def test_without_video_loss_reports_a_camera_must_keep_recording(
    record: bool, kind: str, online: bool
) -> None:
    """Without a VideoLoss mask the recording flag stays the only sign of life."""
    state = {"ChannelState": [{"Bitrate": 0, "Record": record}]}
    camera = (await stub_client([], state, seen={0}).list_cameras())[0]
    assert (camera["type"], camera["online"]) == (kind, online)

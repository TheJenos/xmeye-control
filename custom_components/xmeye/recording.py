"""Turn a recording as the recorder sends it into something ffmpeg can read.

Recorders do not store plain H.264 or H.265. Every video frame and every bit of
sound has a short header of its own, and nothing but the key frames carries a
time, rounded down to the second. The frame rate in those headers is rounded
down as well: a camera at 12.5 frames per second says 12.

This takes the headers off, works out when each frame belongs and writes the
result as Matroska, which, unlike a bare video stream, can carry those times.

This module is deliberately free of Home Assistant imports so it can be tested
and reused standalone.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import re
import struct

CODEC_H264 = "h264"
CODEC_HEVC = "hevc"

# The byte after 00 00 01. None of these can occur inside H.264 or H.265 video,
# so finding one always means a new frame starts there.
_KEY_FRAME = 0xFC
_FRAME = 0xFD
_PICTURE = 0xFE
_SOUND = 0xFA
_MARKER = re.compile(rb"\x00\x00\x01[\xf9-\xfe]")
_LONGEST_HEADER = 16
# More than any real frame; a larger length is taken for damage.
_MAX_FRAME = 8 * 1024 * 1024

_VIDEO_CODECS = {2: CODEC_H264, 3: CODEC_HEVC}
_MATROSKA_CODECS = {
    CODEC_H264: b"V_MPEG4/ISO/AVC",
    CODEC_HEVC: b"V_MPEGH/ISO/HEVC",
}
# WAVE format tags of A-law and u-law.
_SOUND_CODECS = {0x0E: 6, 0x0A: 7}
_SAMPLE_RATES = {
    1: 4000,
    2: 8000,
    3: 11025,
    4: 16000,
    5: 20000,
    6: 22050,
    7: 32000,
    8: 44100,
    9: 48000,
}

# How far the sound or the frame count may be from the recorder's clock, which
# itself only counts whole seconds, before the clock is followed.
_CLOCK_SLACK = 1.5


class RecordingError(Exception):
    """The recording is in a format that cannot be played."""


@dataclass(slots=True)
class _Frame:
    """One piece of a recording, without its header."""

    kind: int
    header: bytes
    data: bytes


@dataclass(slots=True)
class _Group:
    """A key frame and everything up to the next one."""

    clock: datetime | None
    video: list[bytes] = field(default_factory=list)
    sound: list[bytes] = field(default_factory=list)


class _Splitter:
    """Cut the received bytes into frames.

    Frames and network packets do not line up, and a recording usually starts
    in the middle of a frame.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> Iterator[_Frame]:
        """Yield each frame that is complete."""
        buffer = self._buffer
        buffer += data
        position = 0
        while True:
            marker = _MARKER.search(buffer, position)
            if marker is None:
                # Keep what may be the first half of a marker.
                position = max(position, len(buffer) - 3)
                break
            position = marker.start()
            if len(buffer) - position < _LONGEST_HEADER:
                break
            kind = buffer[position + 3]
            if kind in (_KEY_FRAME, _PICTURE):
                header = 16
                (length,) = struct.unpack_from("<I", buffer, position + 12)
            elif kind == _FRAME:
                header = 8
                (length,) = struct.unpack_from("<I", buffer, position + 4)
            else:
                header = 8
                (length,) = struct.unpack_from("<H", buffer, position + 6)
            if length > _MAX_FRAME:
                position += 4
                continue
            start = position + header
            end = start + length
            if kind in (_KEY_FRAME, _FRAME) and (
                inner := _MARKER.search(buffer, start, min(end, len(buffer)))
            ):
                # Part of this frame got lost, and the next one is inside it.
                position = inner.start()
                continue
            if len(buffer) < end:
                break
            yield _Frame(kind, bytes(buffer[position:start]), bytes(buffer[start:end]))
            position = end
        del buffer[:position]


class RecordingMuxer:
    """Convert a recording to Matroska while it is being received.

    Works on one key frame and what follows it at a time, since only the next
    key frame tells how long that lasted.
    """

    def __init__(self, end: datetime | None = None) -> None:
        """Initialise the converter.

        ``end`` is when the recording should end by the recorder's clock.
        """
        self._end = end
        self._splitter = _Splitter()
        self._group: _Group | None = None
        self._origin: datetime | None = None
        self._frame_time = 0.0
        self._fps = 0
        self._size = (0, 0)
        self._sound_tag = 0
        self._sound_rate = 0
        self._started = False
        # Known once the first output has been returned.
        self.codec: str | None = None
        self.has_sound = False
        self.first_clock: datetime | None = None
        # Seconds of video written, and the longest time between key frames.
        self.duration = 0.0
        self.longest_group = 0.0

    def feed(self, data: bytes) -> bytes:
        """Take received bytes and return the Matroska they complete, if any."""
        output = bytearray()
        for frame in self._splitter.feed(data):
            if frame.kind == _KEY_FRAME or (
                frame.kind == _PICTURE and not frame.data.startswith(b"\xff\xd8")
            ):
                clock = _clock(frame.header)
                if self._group is not None:
                    output += self._write(self._group, clock)
                else:
                    self._read_video_header(frame)
                    self.first_clock = self._origin = clock
                self._group = _Group(clock, video=[frame.data])
            elif self._group is None:
                continue  # nothing can be shown before the first key frame
            elif frame.kind == _FRAME:
                self._group.video.append(frame.data)
            elif frame.kind == _SOUND and self._is_playable_sound(frame):
                self._group.sound.append(frame.data)
        return bytes(output)

    def finish(self) -> bytes:
        """Return what was still waiting for another key frame."""
        if self._group is None:
            return b""
        group, self._group = self._group, None
        return self._write(group, None)

    def _read_video_header(self, frame: _Frame) -> None:
        header = frame.header
        self.codec = _codec(header, frame.data)
        self._fps = header[5] & 0x1F or 25
        # The sizes are in steps of 8, with their highest bits in the codec byte.
        self._size = (
            8 * (header[6] | (header[4] >> 4 & 3) << 8),
            8 * (header[7] | (header[4] >> 6 & 3) << 8),
        )

    def _is_playable_sound(self, frame: _Frame) -> bool:
        tag = _SOUND_CODECS.get(frame.header[4], 0)
        rate = _SAMPLE_RATES.get(frame.header[5], 0)
        if not tag or not rate:
            return False
        if not self._started and not self._sound_tag:
            self._sound_tag, self._sound_rate = tag, rate
        return (tag, rate) == (self._sound_tag, self._sound_rate)

    def _group_duration(self, group: _Group, next_clock: datetime | None) -> float:
        """Work out how long a group lasts.

        The sound is the best measure: it has a fixed number of samples per
        second. The frame rate is only a rough one. Neither notices footage
        that is missing, so the recorder's clock has the last word.
        """
        frames = len(group.video) * (self._frame_time or 1 / self._fps)
        sound = (
            sum(map(len, group.sound)) / self._sound_rate if self._sound_rate else 0.0
        )
        if next_clock is None or group.clock is None or self._origin is None:
            return sound if abs(sound - frames) <= _CLOCK_SLACK and sound else frames

        elapsed = (next_clock - group.clock).total_seconds()
        duration = sound if sound and abs(sound - elapsed) <= _CLOCK_SLACK else frames
        behind = (next_clock - self._origin).total_seconds() - (
            self.duration + duration
        )
        if next_clock < group.clock or (
            behind > _CLOCK_SLACK and self._end is not None and next_clock > self._end
        ):
            # Not a pause in the recording: the clock was set.
            self._origin = next_clock - timedelta(seconds=self.duration + duration)
        elif behind > _CLOCK_SLACK:
            duration += behind - _CLOCK_SLACK
        elif behind < -_CLOCK_SLACK:
            duration = max(duration / 2, duration + behind + _CLOCK_SLACK)
        return duration

    def _write(self, group: _Group, next_clock: datetime | None) -> bytes:
        output = bytearray()
        duration = self._group_duration(group, next_clock)
        if not self._started:
            self._started = True
            self.has_sound = bool(self._sound_tag)
            output += self._matroska_header()

        start = self.duration
        frame_time = duration / len(group.video)
        blocks = [
            (start + index * frame_time, 1, frame_time, index == 0, data)
            for index, data in enumerate(group.video)
        ]
        if self.has_sound:
            at = start
            for data in group.sound:
                length = len(data) / self._sound_rate
                blocks.append((at, 2, length, True, data))
                at += length
        blocks.sort(key=lambda block: block[:2])
        output += _clusters(blocks)

        self.duration += duration
        self.longest_group = max(self.longest_group, duration)
        if not self._frame_time or 0.6 < frame_time / self._frame_time < 1.6:
            # Otherwise there was a gap, which says nothing about what follows.
            self._frame_time = frame_time
        return bytes(output)

    def _matroska_header(self) -> bytes:
        width, height = self._size
        tracks = _element(
            0xAE,
            _number(0xD7, 1)
            + _number(0x73C5, 1)
            + _number(0x83, 1)
            + _number(0x9C, 0)
            + _element(0x86, _MATROSKA_CODECS[self.codec or CODEC_HEVC])
            + _element(0xE0, _number(0xB0, width) + _number(0xBA, height)),
        )
        if self.has_sound:
            rate = self._sound_rate
            wave_format = struct.pack(
                "<HHIIHHH", self._sound_tag, 1, rate, rate, 1, 8, 0
            )
            tracks += _element(
                0xAE,
                _number(0xD7, 2)
                + _number(0x73C5, 2)
                + _number(0x83, 2)
                + _number(0x9C, 0)
                + _element(0x86, b"A_MS/ACM")
                + _element(0x63A2, wave_format)
                + _element(
                    0xE1,
                    _element(0xB5, struct.pack(">d", rate))
                    + _number(0x9F, 1)
                    + _number(0x6264, 8),
                ),
            )
        return (
            _element(
                0x1A45DFA3,
                _element(0x4282, b"matroska") + _number(0x4287, 4) + _number(0x4285, 2),
            )
            # A segment of unknown size, as its end is not known yet.
            + bytes.fromhex("18538067 01ffffffffffffff")
            + _element(
                0x1549A966,
                _number(0x2AD7B1, 1_000_000)  # times are in milliseconds
                + _element(0x4D80, b"xmeye")
                + _element(0x5741, b"xmeye"),
            )
            + _element(0x1654AE6B, tracks)
        )


def _codec(header: bytes, data: bytes) -> str:
    """Tell which codec a key frame uses.

    What is in the video itself decides, as not every firmware fills in the
    header the same way.
    """
    start = data.find(b"\x00\x00\x01")
    if 0 <= start < len(data) - 3:
        unit = data[start + 3]
        if unit in (0x40, 0x42, 0x44):
            return CODEC_HEVC
        if unit & 0x1F == 7:
            return CODEC_H264
    codec = _VIDEO_CODECS.get(header[4] & 0x0F)
    if codec is None:
        raise RecordingError(
            f"the recording uses video format {header[4] & 0x0F}, "
            "which is not supported"
        )
    return codec


def _clock(header: bytes) -> datetime | None:
    """Read the recorder's local time from a key frame."""
    (packed,) = struct.unpack_from("<I", header, 8)
    try:
        return datetime(  # noqa: DTZ001 - the recorder's own local time
            2000 + (packed >> 26),
            packed >> 22 & 15,
            packed >> 17 & 31,
            packed >> 12 & 31,
            packed >> 6 & 63,
            packed & 63,
        )
    except ValueError:
        return None


def _clusters(blocks: list[tuple[float, int, float, bool, bytes]]) -> bytes:
    """Write timed frames as Matroska clusters."""
    output = bytearray()
    content = bytearray()
    base = 0
    for at, track, length, key, data in blocks:
        time = round(at * 1000)
        duration = max(1, round((at + length) * 1000) - time)
        # Times within a cluster have 16 bits.
        if not content or time - base > 30_000:
            if content:
                output += _element(0x1F43B675, content)
            base = time
            content = bytearray(_number(0xE7, base))
        content += _element(
            0xA0,
            _element(
                0xA1, bytes((0x80 | track,)) + struct.pack(">hB", time - base, 0) + data
            )
            + _number(0x9B, duration)
            # Anything that refers to another frame is not a key frame.
            + (b"" if key else _element(0xFB, b"\xff")),
        )
    return bytes(output + _element(0x1F43B675, content))


def _element(identifier: int, content: bytes | bytearray) -> bytes:
    """Write one Matroska element."""
    return (
        identifier.to_bytes((identifier.bit_length() + 7) // 8, "big")
        + (len(content) | 1 << 56).to_bytes(8, "big")
        + content
    )


def _number(identifier: int, value: int) -> bytes:
    """Write one Matroska element holding a number."""
    return _element(
        identifier, value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    )

"""Constants for the XMEye (Xiongmai / Sofia DVRIP) integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "xmeye"

DEFAULT_PORT: Final = 34567
DEFAULT_RTSP_PORT: Final = 554
DEFAULT_USERNAME: Final = "admin"
DEFAULT_SCAN_INTERVAL: Final = 30
DEFAULT_TIMEOUT: Final = 8

CONF_RTSP_PORT: Final = "rtsp_port"
CONF_RTSP_TEMPLATE: Final = "rtsp_template"
CONF_STREAM: Final = "stream"
CONF_TALK_CHANNEL: Final = "talk_channel"
CONF_SKIP_EMPTY_CHANNELS: Final = "skip_empty_channels"
CONF_CAMERA_SPEAKERS: Final = "camera_speakers"
CONF_PTZ_PRESET_COUNT: Final = "ptz_preset_count"
CONF_DETECTION: Final = "detection"
CONF_DETECTION_THRESHOLD: Final = "detection_threshold"
CONF_DESCRIPTION_INTERVAL: Final = "description_interval"
CONF_DETECTION_INTERVAL: Final = "detection_interval"
# Not an option: the channels that have ever shown video, kept in the entry data.
CONF_SEEN_CHANNELS: Final = "seen_channels"

# Which channels get their own speaker entity, so TTS can target one camera.
CAMERA_SPEAKERS_IP: Final = "ip_cameras"
CAMERA_SPEAKERS_ALL: Final = "all"
CAMERA_SPEAKERS_NONE: Final = "none"
DEFAULT_CAMERA_SPEAKERS: Final = CAMERA_SPEAKERS_IP

# The device has no way to report how many presets are actually configured,
# so a preset selector's option list is just this many numbered slots. 0
# disables the selector, for recorders with no PTZ camera attached.
DEFAULT_PTZ_PRESET_COUNT: Final = 8

# What Mirage is asked to tell apart.
DETECT_PERSON: Final = "person"
DETECT_VEHICLE: Final = "vehicle"
DETECT_LABELS: Final = (DETECT_PERSON, DETECT_VEHICLE)

# Below 0.3 Mirage reports nothing at all; see MODEL_CONFIDENCE in the worker.
MIN_DETECTION_THRESHOLD: Final = 0.3
DEFAULT_DETECTION_THRESHOLD: Final = 0.4

# Minutes between descriptions of a camera without motion; 0 switches them off.
DEFAULT_DESCRIPTION_INTERVAL: Final = 5

# Seconds between checks of each camera for people and vehicles, motion or not;
# 0 checks only when the recorder reports motion. Many recorders never do.
DEFAULT_DETECTION_INTERVAL: Final = 60

# How audio reaches one specific camera.
#   direct  — open a session to the camera's own IP and use its speaker
#   channel — ask the recorder to route talk to that channel (OPTalk Channel)
ROUTE_DIRECT: Final = "direct"
ROUTE_CHANNEL: Final = "channel"

# Xiongmai's stock RTSP path. Credentials live in the query string rather than
# the userinfo portion, which is what this firmware family expects.
DEFAULT_RTSP_TEMPLATE: Final = (
    "rtsp://{host}:{rtsp_port}/user={username}&password={password}"
    "&channel={channel}&stream={stream}.sdp?"
)

# Sub-stream (1) is easier on the device than the main stream (0).
DEFAULT_STREAM: Final = 1

# Upper bound on an ffmpeg transcode; a stuck remote URL must not hang playback.
ALAW_TRANSCODE_TIMEOUT: Final = 60

SERVICE_PTZ: Final = "ptz"
SERVICE_PTZ_STOP: Final = "ptz_stop"
SERVICE_DESCRIBE: Final = "describe"
SERVICE_SET_TIME: Final = "set_time"
SERVICE_SET_CHANNEL_TITLE: Final = "set_channel_title"
SERVICE_SEARCH_RECORDINGS: Final = "search_recordings"

ATTR_COMMAND: Final = "command"
ATTR_CHANNEL: Final = "channel"
ATTR_STEP: Final = "step"
ATTR_PRESET: Final = "preset"
ATTR_DURATION: Final = "duration"
ATTR_START: Final = "start"
ATTR_END: Final = "end"

PTZ_COMMANDS: Final = [
    "DirectionUp",
    "DirectionDown",
    "DirectionLeft",
    "DirectionRight",
    "DirectionLeftUp",
    "DirectionLeftDown",
    "DirectionRightUp",
    "DirectionRightDown",
    "ZoomTile",
    "ZoomWide",
    "FocusNear",
    "FocusFar",
    "IrisSmall",
    "IrisLarge",
    "SetPreset",
    "GotoPreset",
    "ClearPreset",
    "StartTour",
    "StopTour",
]

MANUFACTURER: Final = "Xiongmai"

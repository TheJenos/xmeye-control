"""Test fixtures.

``dvrip.py`` and ``recording.py`` are deliberately free of Home Assistant imports,
so they are loaded straight from the file rather than through
``custom_components.xmeye``. That keeps the protocol tests runnable without a Home
Assistant install.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
from typing import Any

_PATH = pathlib.Path(__file__).parents[1] / "custom_components" / "xmeye"
for _name in ("dvrip", "recording"):
    _spec = importlib.util.spec_from_file_location(
        f"xmeye_{_name}", _PATH / f"{_name}.py"
    )
    assert _spec is not None and _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[f"xmeye_{_name}"] = _module
    _spec.loader.exec_module(_module)


class FakeDevice:
    """A device registry entry, as much as the integration uses."""

    def __init__(self, identifiers: set, via_device_id: str | None = None) -> None:
        self.id = f"device{FakeDevices.made}"
        FakeDevices.made += 1
        self.identifiers = identifiers
        self.via_device_id = via_device_id
        self.area_id: str | None = None
        self.name: str | None = None


class FakeDevices:
    """A device registry with only what the integration uses."""

    made = 0

    def __init__(self) -> None:
        self.devices: list[FakeDevice] = []

    def add(self, identifiers: set, via_device_id: str | None = None) -> FakeDevice:
        self.devices.append(FakeDevice(identifiers, via_device_id))
        return self.devices[-1]

    def async_get_or_create(self, *, identifiers: set, **_: object) -> FakeDevice:
        return self.async_get_device(identifiers=identifiers) or self.add(identifiers)

    def async_get_device_by_identifier(
        self, identifier: tuple[str, str], config_entry_id: str
    ) -> FakeDevice | None:
        return self.async_get_device(identifiers={identifier})

    def async_get_device(self, *, identifiers: set) -> FakeDevice | None:
        return next((d for d in self.devices if d.identifiers & identifiers), None)

    def async_get(self, device_id: str) -> FakeDevice | None:
        return next((d for d in self.devices if d.id == device_id), None)

    def async_update_device(self, device_id: str, **changes: object) -> None:
        device = self.async_get(device_id)
        for key, value in changes.items():
            setattr(device, key, value)


def fields(info: Any) -> dict[str, Any]:
    """Return the fields set in a DeviceInfo, a dict or a dataclass by version."""
    return info.as_dict() if hasattr(info, "as_dict") else dict(info)


def recorder_link() -> dict[str, Any]:
    """Return how a camera's device should point at the recorder's here."""
    from custom_components.xmeye.entity import VIA_DEVICE_ID

    if VIA_DEVICE_ID:
        return {"via_device_id": "recorder1"}
    return {"via_device": ("xmeye", "entry123")}

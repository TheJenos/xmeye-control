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

_PATH = pathlib.Path(__file__).parents[1] / "custom_components" / "xmeye"
for _name in ("dvrip", "recording"):
    _spec = importlib.util.spec_from_file_location(
        f"xmeye_{_name}", _PATH / f"{_name}.py"
    )
    assert _spec is not None and _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[f"xmeye_{_name}"] = _module
    _spec.loader.exec_module(_module)

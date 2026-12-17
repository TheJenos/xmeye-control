"""Run the Mirage vision model in its own process.

Mirage is native code decoding pictures that come from a camera. Keeping it out
of Home Assistant's process means a crash or a hang costs one detection rather
than the whole instance, and its memory is returned when the process exits.

This file is run as a script by ``mirage.py`` and must not import Home Assistant
or the rest of this package. Requests are a 4-byte big-endian length followed by
an encoded image; every reply, including the first "ready", is one JSON line.
"""

from __future__ import annotations

import json
import os
import struct
import sys
from typing import Any, BinaryIO

# Names that are only reported at this score are often wrong, but the model's
# answers change with the cutoff it is given, so it always runs at the value it
# was evaluated with and the user's stricter cutoff is applied afterwards.
MODEL_CONFIDENCE = 0.3
MAX_THREADS = 4


def _load() -> Any:
    """Load the model, downloading the engine and weights the first time."""
    import cactus
    from cactus.agent import fetch

    # Leave a core for Home Assistant; more than four gains nothing.
    cactus.set_threads(max(1, min(MAX_THREADS, (os.cpu_count() or 2) - 1)))
    # Handing over the cached file skips the request Mirage otherwise makes to
    # Hugging Face on every start.
    cached = os.path.join(
        fetch.cache_dir(fetch.MIRAGE), fetch.base_weights(fetch.MIRAGE)
    )
    return cactus.Mirage(weights=cached if os.path.isfile(cached) else None)


def _serve(source: BinaryIO, replies: BinaryIO) -> None:
    """Answer requests until the parent closes its end."""

    def reply(message: dict[str, Any]) -> None:
        replies.write(json.dumps(message).encode() + b"\n")
        replies.flush()

    try:
        model = _load()
    except Exception as err:  # noqa: BLE001 - reported to the parent
        reply({"error": f"{type(err).__name__}: {err}"})
        return
    reply({"ready": True})

    while len(header := source.read(4)) == 4:
        image = source.read(struct.unpack("!I", header)[0])
        try:
            result = model.describe(
                image,
                sections=["scene", "objects"],
                fields=["bbox", "score", "description"],
                conf=MODEL_CONFIDENCE,
            )
            answer = {
                "scene": result.get("scene") or {},
                "objects": [
                    [seen["name"], seen["score"], seen.get("description") or {}]
                    for seen in result.get("objects", [])
                ],
            }
        except Exception as err:  # noqa: BLE001 - reported to the parent
            reply({"error": f"{type(err).__name__}: {err}"})
        else:
            reply(answer)


def main() -> None:
    """Keep stdout for replies only, then serve."""
    if hasattr(os, "nice"):
        os.nice(10)
    replies = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    # Anything a library prints must not end up between two replies.
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    _serve(sys.stdin.buffer, replies)


if __name__ == "__main__":
    main()

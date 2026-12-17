"""Turn what Mirage reports about a picture into labels and a sentence."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from .const import DETECT_PERSON, DETECT_VEHICLE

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
# The clock and channel name that recorders print on the picture.
_OVERLAY = {"text", "overlay", "logo", "watermark", "timestamp"}

# Mirage guesses at gender, and not well.
_NEUTRAL = {"man": "person", "woman": "person", "boy": "child", "girl": "child"}

MAX_OTHER_OBJECTS = 4
# Home Assistant rejects longer states.
MAX_LENGTH = 255


@dataclass(frozen=True, slots=True)
class SeenObject:
    """One object in a picture."""

    name: str
    score: float
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str | None:
        """Whether this is a person, a vehicle or neither."""
        return label_for(self.name)


@dataclass(frozen=True, slots=True)
class Analysis:
    """Everything used from Mirage's answer about one picture."""

    objects: list[SeenObject] = field(default_factory=list)
    scene: dict[str, Any] = field(default_factory=dict)

    @property
    def scores(self) -> dict[str, float]:
        """The highest score per label."""
        best: dict[str, float] = {}
        for seen in self.objects:
            if label := seen.label:
                best[label] = max(best.get(label, 0.0), seen.score)
        return best

    def describe(self, threshold: float) -> str:
        """Describe the picture in a sentence or two.

        This is put together from the objects and the kind of place. Mirage also
        writes its own explanation and relations between objects, but those are
        often made up. The threshold is the one the sensors use, so the
        description never mentions a person that the person sensor ignored.
        """
        certain = sorted(
            (seen for seen in self.objects if seen.score >= threshold),
            key=lambda seen: seen.score,
            reverse=True,
        )
        parts = _people([s for s in certain if s.label == DETECT_PERSON])
        parts += _vehicles([s for s in certain if s.label == DETECT_VEHICLE])
        others = (s.name for s in certain if not s.label and not _is_overlay(s.name))
        parts += list(dict.fromkeys(others))[:MAX_OTHER_OBJECTS]

        place = ", ".join(
            dict.fromkeys(
                value
                for key in ("setting", "time_of_day")
                if (value := _text(self.scene, key))
            )
        )
        ending = f" {_sentence(place)}" if place else ""
        while len(objects := _sentence(", ".join(parts))) + len(ending) > MAX_LENGTH:
            if len(parts) <= 1:
                return (objects + ending)[:MAX_LENGTH]
            parts.pop()
        return (objects or "Nothing recognised.") + ending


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


def _people(seen: list[SeenObject]) -> list[str]:
    """Describe one person by their clothes, and several by their number."""
    if len(seen) > 1:
        return [f"{len(seen)} people"]
    return [
        f"{_NEUTRAL.get(person.name, person.name)} in {clothing}"
        if (clothing := _text(person.details, "clothing"))
        else _NEUTRAL.get(person.name, person.name)
        for person in seen
    ]


def _vehicles(seen: list[SeenObject]) -> list[str]:
    """Describe a single vehicle of a kind by its colour, and count the rest."""
    kinds: dict[str, list[SeenObject]] = {}
    for vehicle in seen:
        kinds.setdefault(vehicle.name, []).append(vehicle)
    return [
        f"{name} ×{len(group)}"  # noqa: RUF001 - meant as a multiplication sign
        if len(group) > 1
        else f"{_text(group[0].details, 'color')} {name}".strip()
        for name, group in kinds.items()
    ]


def _is_overlay(name: str) -> bool:
    """Whether a name refers to something printed on the picture."""
    return not _OVERLAY.isdisjoint(name.lower().split())


def _text(source: dict[str, Any], key: str) -> str:
    """Return a text value, or nothing when it is missing or not text."""
    value = source.get(key)
    return value.strip() if isinstance(value, str) else ""


def _sentence(text: str) -> str:
    """Capitalise the first letter and close with a full stop."""
    return f"{text[0].upper()}{text[1:]}." if text else ""

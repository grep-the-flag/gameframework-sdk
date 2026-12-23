"""Every `pattern` in the shipped schemas matches the whole value, in ASCII.

jsonschema evaluates `pattern` with Python's `re`, where `$` also matches
before a final newline and `\\d` takes any Unicode digit. The contract's
patterns mean neither, and a JSON Schema pattern is ECMA-262, so the strict
end anchor has to be one both dialects read alike - `\\Z` is not.
"""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

import gameframework_sdk.validation as validation
from gameframework_sdk.validation import validate_event, validate_minigame

FIXTURES = Path(__file__).parent / "fixtures"
SCHEMAS = Path(validation.__file__).parent / "schemas"

Validator = Callable[[dict[str, Any]], list[str]]


def load(name: str) -> dict[str, Any]:
    return yaml.safe_load((FIXTURES / name).read_text())


def _fields_refused(validate: Validator, fixture: str, path: str, value: object) -> list[str]:
    """Put `value` at `path` of a valid fixture and name the fields refused."""
    manifest = load(fixture)
    *parents, last = path.split("/")
    node: Any = manifest
    for part in parents:
        node = node[int(part)] if isinstance(node, list) else node[part]
    node[last] = value
    return [error.split(":")[0] for error in validate(manifest)]


def _minigame_fields_refused(path: str, value: object) -> list[str]:
    return _fields_refused(validate_minigame, "minigame_companion_valid.yaml", path, value)


def _event_fields_refused(path: str, value: object) -> list[str]:
    return _fields_refused(validate_event, "event_valid.yaml", path, value)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("contract", ">=0.1,<1.0\n"),
        ("id", "two-box-example\n"),
        ("version", "1.0.0\n"),
        ("name", {"en\n": "Two Box Example"}),
        ("image", "ghcr.io/org/img\n"),
        ("alias", "victim\n"),
        ("companion/alias", "attacker\n"),
        ("companion/image", "ghcr.io/org/img\n"),
        ("resources/cpu", "0.5\n"),
        ("resources/memory", "256M\n"),
        ("rewards/produces/0/name", "two_box_flag_token\n"),
    ],
)
def test_minigame_value_with_a_trailing_newline_fails(path: str, value: object) -> None:
    assert _minigame_fields_refused(path, value) == [path]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("contract", ">=0.1,<1.0\n"),
        ("id", "demo-heist\n"),
        ("version", "0.1.0\n"),
        ("theme", "default\n"),
        ("story", {"en\n": "One story."}),
        ("challenges/0/id", "entry\n"),
        ("challenges/0/minigame/id", "slide-puzzle\n"),
        ("challenges/0/minigame/version", ">=1.0,<2.0\n"),
        # The one that mattered most: it walked past the reserved-label floor.
        ("challenges/0/minigame/host_label", "callback\n"),
        ("challenges/0/rewards/produces/0/name", "player_ssh_keypair\n"),
        ("challenges/1/rewards/consumes/0/name", "player_ssh_keypair\n"),
    ],
)
def test_event_value_with_a_trailing_newline_fails(path: str, value: object) -> None:
    assert _event_fields_refused(path, value) == [path]


# U+0660, U+0661, U+0662 and U+0665 are ARABIC-INDIC digits: digits to `\d`,
# and not to the contract.


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("contract", ">=0.1,<١.0"),
        ("version", "١.0.0"),
        ("version", "1.0.٠"),
        ("resources/cpu", "٥"),
        ("resources/cpu", "0.٥"),
        ("resources/memory", "٥١٢M"),
    ],
)
def test_minigame_value_with_non_ascii_digits_fails(path: str, value: str) -> None:
    assert _minigame_fields_refused(path, value) == [path]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("contract", ">=0.1,<١.0"),
        ("version", "0.١.0"),
        ("theme", "٠٠"),
        ("challenges/0/minigame/version", ">=١.0,<2.0"),
    ],
)
def test_event_value_with_non_ascii_digits_fails(path: str, value: str) -> None:
    assert _event_fields_refused(path, value) == [path]


# The two guards below hold the rule for patterns that do not exist yet.


def _patterns(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern":
                yield value
            else:
                yield from _patterns(value)
    elif isinstance(node, list):
        for item in node:
            yield from _patterns(item)


@pytest.mark.parametrize("schema", ["event.schema.json", "minigame.schema.json"])
def test_every_pattern_is_anchored_strictly_at_both_ends(schema: str) -> None:
    patterns = list(_patterns(json.loads((SCHEMAS / schema).read_text())))
    assert patterns
    assert [p for p in patterns if not (p.startswith("^") and p.endswith(r"(?![\s\S])"))] == []


@pytest.mark.parametrize("schema", ["event.schema.json", "minigame.schema.json"])
def test_no_pattern_uses_the_unicode_digit_class(schema: str) -> None:
    patterns = list(_patterns(json.loads((SCHEMAS / schema).read_text())))
    assert [p for p in patterns if r"\d" in p] == []

"""A document is refused, not crashed on, and no refusal repeats its value in full."""

import tracemalloc
from typing import Any

import pytest
import yaml

from gameframework_sdk.validation import validate_event, validate_minigame
from test_event_schema import SLIDE_PUZZLE, load, resolver

# More digits than Python writes out (4300); YAML builds it from a hex literal.
HUGE_LITERAL = "0x" + "f" * 5000
HUGE = int(HUGE_LITERAL, 16)
# The longest a schema error message gets, after its `<path>: `.
BOUND = 300


def message_lengths(errors: list[str]) -> list[int]:
    return [len(error.split(": ", 1)[1]) for error in errors]


def aliased(levels: int) -> Any:
    """A list of ten lists of ten and so on, `levels` deep, from a few lines of YAML."""
    lines = ["- &l0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"- &l{n} [{', '.join([f'*l{n - 1}'] * 10)}]" for n in range(1, levels)]
    return yaml.safe_load("\n".join(lines))[-1]


def chain(levels: int) -> Any:
    """A list in a list in a list, `levels` deep, as a chain of aliases builds one
    from YAML that is not itself deep."""
    value: list[Any] = ["x"]
    for _ in range(levels - 1):
        value = [value]
    return value


@pytest.mark.parametrize(
    ("field", "minimum"), [("order", 1), ("points", 0), ("hint_cost", 0), ("hint_cap", 0)]
)
def test_a_huge_integer_the_schema_refuses_is_named_in_part(field: str, minimum: int) -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0][field] = -HUGE
    [error] = validate_event(manifest)
    assert error == f"challenges/0/{field}: -0x{'f' * 60}… is less than the minimum of {minimum}"


def test_a_huge_order_points_and_hint_cap_are_refused_without_raising() -> None:
    manifest = load("event_valid.yaml")
    first, second = manifest["challenges"][:2]
    first["order"] = second["order"] = first["points"] = HUGE
    first["hint_cap"] = HUGE + 1
    errors = validate_event(manifest)
    points = f"0x{'f' * 61}…"
    assert f"challenges: duplicate order {points}" in errors
    assert (
        f"challenges/{first['id']}/hint_cap: 0x1{'0' * 60}… "
        f"exceeds the challenge's points ({points})"
    ) in errors


@pytest.mark.parametrize(
    ("block", "field", "value"),
    [("resources", "pids", -HUGE), ("http", "port", HUGE)],
    ids=["pids", "port"],  # pytest would write the integer out to name the case
)
def test_a_huge_integer_in_a_minigame_manifest_is_refused(
    block: str, field: str, value: int
) -> None:
    manifest = load("minigame_valid.yaml")
    manifest[block][field] = value
    [error] = validate_minigame(manifest)
    assert error.startswith(f"{block}/{field}: ")
    assert "0x" + "f" * 40 in error
    assert max(message_lengths([error])) <= BOUND


@pytest.mark.parametrize(
    "name",
    [
        "[{huge}]",
        "{{? {huge} : x}}",  # `? :`, as a plain key ends at 1024 characters
        "{{? {huge} : 1}}",
        "!!pairs [a: {huge}]",
        "!!omap [a: {huge}]",
        "!!set {{? {huge}}}",
    ],
)
def test_a_huge_integer_anywhere_in_a_value_is_refused(name: str) -> None:
    manifest = load("event_valid.yaml")
    manifest["name"] = yaml.safe_load(name.format(huge=HUGE_LITERAL))
    errors = validate_event(manifest)
    assert errors
    assert max(len(error) for error in errors) <= BOUND + 100


def test_a_huge_integer_as_an_unknown_key_is_refused() -> None:
    manifest: dict[Any, Any] = load("event_valid.yaml")
    manifest[HUGE] = "x"
    [error] = validate_event(manifest)
    assert error.startswith("<root>: ")
    assert max(message_lengths([error])) <= BOUND


@pytest.mark.parametrize("where", ["story", "text"])
def test_a_port_placeholder_of_any_length_is_refused(where: str) -> None:
    manifest = load("event_valid.yaml")
    holder = manifest if where == "story" else manifest["challenges"][0]
    holder[where]["en"] += " {{minigame.slide-puzzle.port." + "9" * 5000 + "}}"
    [error] = validate_event(manifest)
    assert "/en: unknown placeholder '{{minigame.slide-puzzle.port.999" in error
    assert error.endswith("…'")
    assert len(error) < 200


def test_a_value_grown_by_aliases_is_not_repeated_in_full() -> None:
    manifest = load("event_valid.yaml")
    manifest["name"] = aliased(4)
    [error] = validate_event(manifest)
    assert error.startswith("name: [[[['x', 'x', ")
    assert error.endswith(" is not of type 'object'")
    assert max(message_lengths([error])) <= BOUND


def test_a_value_grown_by_aliases_is_never_written_out() -> None:
    manifest = load("event_valid.yaml")
    assert validate_event(manifest) == []  # what a first call loads is not measured
    manifest["name"] = aliased(6)  # some five million characters, written out
    tracemalloc.start()
    try:
        validate_event(manifest)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000


def test_a_long_string_is_cut_in_the_middle_so_the_reason_stays() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["id"] = "A" * 10_000
    [error] = validate_event(manifest)
    assert error.startswith("challenges/0/id: 'AAAA")
    assert "A…A" in error
    assert "' does not match '" in error
    assert message_lengths([error]) == [BOUND]


def test_a_short_value_is_named_as_before() -> None:
    manifest = load("event_valid.yaml")
    manifest["name"] = [1, "two", {"three": [3.5, None, True], "four": {}}]
    assert validate_event(manifest) == [
        "name: [1, 'two', {'three': [3.5, None, True], 'four': {}}] is not of type 'object'"
    ]


@pytest.mark.parametrize("name", ["&a [*a]", "&a {en: *a}"])
def test_a_value_that_holds_itself_is_refused(name: str) -> None:
    manifest = load("event_valid.yaml")
    manifest["name"] = yaml.safe_load(name)
    errors = validate_event(manifest)
    assert errors
    assert max(message_lengths(errors)) <= BOUND


@pytest.mark.parametrize("key", ["name", "unknown"])
def test_a_value_nested_deeper_than_python_recurses_is_refused(key: str) -> None:
    manifest = load("event_valid.yaml")
    manifest[key] = chain(100_000)
    [error] = validate_event(manifest)
    assert max(message_lengths([error])) <= BOUND


def test_a_value_nested_through_pairs_is_refused() -> None:
    value: Any = "x"
    for _ in range(100_000):
        value = [("a", value)]  # what `!!pairs` builds, a tuple inside a list
    manifest = load("event_valid.yaml")
    manifest["name"] = value
    [error] = validate_event(manifest)
    assert error.startswith("name: [('a', [('a', ")
    assert max(message_lengths([error])) <= BOUND


def peak_while_refusing(manifest: dict[str, Any]) -> int:
    assert validate_event(load("event_valid.yaml")) == []  # what a first call loads is not measured
    tracemalloc.start()
    try:
        assert validate_event(manifest)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize(
    "shared",
    ["0x" + "f" * 100_000, "!!set {" + ", ".join(map(str, range(1000))) + "}"],
    ids=["integer", "set"],
)
def test_what_aliases_share_is_copied_once(shared: str) -> None:
    manifest = load("event_valid.yaml")
    manifest["name"] = yaml.safe_load(f"[&a {shared}{', *a' * 1000}]")
    assert peak_while_refusing(manifest) < 2_000_000


def test_a_long_string_named_by_many_errors_is_held_once() -> None:
    manifest = load("event_valid.yaml")
    entry = {**manifest["challenges"][0], "id": "A" * 100_000}
    manifest["challenges"] = [entry] * 200  # one mapping, as 200 aliases name it
    assert peak_while_refusing(manifest) < 5_000_000


class ByRange:
    """A resolver that holds one manifest per version range."""

    def __init__(self, manifests: dict[str, dict[str, Any]]) -> None:
        self._manifests = manifests

    def resolve(self, minigame_id: str, version_range: str) -> dict[str, Any] | None:
        return self._manifests[version_range]


def test_a_second_version_of_a_game_is_validated_before_it_is_read() -> None:
    manifest = load("event_valid.yaml")
    second = manifest["challenges"][1]
    second["minigame"] = {"id": "slide-puzzle", "version": ">=2.0,<3.0"}
    second["rewards"] = {"produces": [{"name": "player_ssh_keypair", "type": "ssh_keypair"}]}
    broken = {
        **SLIDE_PUZZLE,
        "rewards": {"produces": [{"name": "player_ssh_keypair", "type": HUGE}]},
    }
    manifests = {">=1.0,<2.0": SLIDE_PUZZLE, ">=2.0,<3.0": broken}
    errors = validate_event(manifest, ByRange(manifests))
    assert "challenges: duplicate minigame id 'slide-puzzle'" in errors
    refused = "minigame 'slide-puzzle': rewards/produces/0/type: 0xf"
    assert any(error.startswith(refused) for error in errors)


def test_a_port_written_with_leading_zeros_is_still_that_port() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["text"]["en"] += " {{minigame.port." + "0" * 5000 + "22}}"
    assert validate_event(manifest, resolver()) == []


def test_a_long_port_number_is_named_in_part() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["text"]["en"] += " {{minigame.port." + "9" * 600 + "}}"
    [error] = validate_event(manifest, resolver())
    assert f"names container port {'9' * 63}…, which" in error
    assert len(error) < 300

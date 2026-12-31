"""Obstacles, the character and checks 13, 16 and 17 (sdk-contract-v1.md §2.1,
§3.1, §3.2 and §3.4).

Every refusal stands beside a document that is valid and differs in that one
thing. The refusal is asserted first and the valid document after it, so a run
against code without the rule fails on what that code does with the refused
document.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

import gameframework_sdk.validation as validation
from gameframework_sdk.validation import MinigameResolver, validate_event, validate_minigame
from test_event_schema import NOT_ALLOWED, SLIDE_PUZZLE, WRITABLE_CRON_JOB, load, resolver

SCHEMAS = Path(validation.__file__).parent / "schemas"
KINDS = ["minigame", "event"]
FIXTURE_OF = {"minigame": "minigame_valid.yaml", "event": "event_valid.yaml"}
AT = {"minigame": "$.obstacles", "event": "$.challenges[0].obstacles"}
# A check that reads the event document alone runs with and without a resolver.
RESOLVERS = [pytest.param(None, id="alone"), pytest.param(resolver(), id="resolved")]
NO_LANGUAGE_MAPS = [("plain text", "type"), ({}, "minProperties"), ({"EN": "x"}, "pattern")]


def obstacle(obstacle_id: str = "we-see-the-tiles", hints: int = 1) -> dict[str, Any]:
    return {
        "id": obstacle_id,
        "label": {"en": "We see the tiles", "de": "Wir sehen die Kacheln"},
        "nudge": {"en": "Start with one row.", "de": "Beginnt mit einer Reihe."},
        "hints": [{"en": f"Step {n}.", "de": f"Schritt {n}."} for n in range(1, hints + 1)],
    }


def twin(obstacle_id: str) -> dict[str, Any]:
    """An obstacle that shares nothing with `obstacle()` but the id it is given."""
    return {
        "id": obstacle_id,
        "label": {"en": "The door stays shut"},
        "nudge": {"en": "Read the sign."},
        "hints": [{"en": "The sign names a key."}, {"en": "The key hangs beside the door."}],
    }


def schema_refusals(kind: str, manifest: dict[str, Any]) -> list[tuple[str, str]]:
    """Where the schema document alone refuses `manifest`, and by which keyword."""
    schema = json.loads((SCHEMAS / f"{kind}.schema.json").read_text())
    validator = Draft202012Validator(schema)
    raw = validator.iter_errors(manifest)  # pyright: ignore[reportUnknownMemberType]
    return sorted((error.json_path, str(error.validator)) for error in raw)


def validate(kind: str, manifest: dict[str, Any]) -> list[str]:
    return validate_minigame(manifest) if kind == "minigame" else validate_event(manifest)


def with_obstacles(kind: str, obstacles: object) -> dict[str, Any]:
    """The valid fixture carrying `obstacles`: the manifest's own, or the story
    obstacles of the first challenge."""
    manifest = load(FIXTURE_OF[kind])
    holder = manifest if kind == "minigame" else manifest["challenges"][0]
    holder["obstacles"] = obstacles
    return manifest


def assert_valid(kind: str, manifest: dict[str, Any]) -> None:
    assert schema_refusals(kind, manifest) == []
    assert validate(kind, manifest) == []


def assert_refused_by_schema(kind: str, manifest: dict[str, Any], path: str, keyword: str) -> None:
    assert schema_refusals(kind, manifest) == [(path, keyword)]
    assert validate(kind, manifest) != []


def event_with_a_character_and_story_obstacles() -> dict[str, Any]:
    manifest = load("event_valid.yaml")
    manifest["gamemaster"] = {
        "name": {"en": "Inspector Holt", "de": "Inspektorin Holt"},
        "persona": {"en": "Dry and patient.", "de": "Trocken und geduldig."},
        "greeting": {"en": "Show me what you have.", "de": "Zeigt mir, was ihr habt."},
    }
    entry, escalate = manifest["challenges"]
    entry["obstacles"] = [obstacle(f"obstacle-{n}", hints=5) for n in range(8)]
    escalate["obstacles"] = [obstacle(), obstacle("no-way-in", hints=2)]
    return manifest


# --- What the two manifests accept. ---


def test_a_manifest_with_the_most_obstacles_and_hints_validates() -> None:
    eight = [obstacle(f"obstacle-{n}", hints=5) for n in range(8)]
    assert_valid("minigame", with_obstacles("minigame", eight))


def test_an_event_with_a_character_and_story_obstacles_validates() -> None:
    manifest = event_with_a_character_and_story_obstacles()
    assert schema_refusals("event", manifest) == []
    assert validate_event(manifest) == []
    assert validate_event(manifest, resolver=resolver()) == []


def test_a_challenge_may_carry_an_empty_obstacle_list() -> None:
    assert_valid("event", with_obstacles("event", []))


# --- The obstacle shape, the same in both manifests (§2.1, §3.2). ---


def test_a_manifest_without_obstacles_is_refused() -> None:
    manifest = load("minigame_valid.yaml")
    del manifest["obstacles"]
    assert_refused_by_schema("minigame", manifest, "$", "required")
    assert validate_minigame(manifest) == ["<root>: 'obstacles' is a required property"]
    assert_valid("minigame", load("minigame_valid.yaml"))


def test_a_manifest_with_an_empty_obstacle_list_is_refused() -> None:
    empty = with_obstacles("minigame", [])
    assert_refused_by_schema("minigame", empty, "$.obstacles", "minItems")
    assert_valid("minigame", with_obstacles("minigame", [obstacle()]))


@pytest.mark.parametrize("kind", KINDS)
def test_a_ninth_obstacle_is_refused(kind: str) -> None:
    eight = [obstacle(f"obstacle-{n}") for n in range(8)]
    nine = with_obstacles(kind, [*eight, obstacle("ninth")])
    assert_refused_by_schema(kind, nine, AT[kind], "maxItems")
    assert_valid(kind, with_obstacles(kind, eight))


@pytest.mark.parametrize(("hints", "keyword", "beside"), [(0, "minItems", 1), (6, "maxItems", 5)])
@pytest.mark.parametrize("kind", KINDS)
def test_an_obstacle_takes_one_to_five_hints(
    kind: str, hints: int, keyword: str, beside: int
) -> None:
    refused = with_obstacles(kind, [obstacle(hints=hints)])
    assert_refused_by_schema(kind, refused, f"{AT[kind]}[0].hints", keyword)
    assert_valid(kind, with_obstacles(kind, [obstacle(hints=beside)]))


@pytest.mark.parametrize("field", ["id", "label", "nudge", "hints"])
@pytest.mark.parametrize("kind", KINDS)
def test_an_obstacle_missing_a_field_is_refused(kind: str, field: str) -> None:
    broken = obstacle()
    del broken[field]
    assert_refused_by_schema(kind, with_obstacles(kind, [broken]), f"{AT[kind]}[0]", "required")
    assert_valid(kind, with_obstacles(kind, [obstacle()]))


@pytest.mark.parametrize("kind", KINDS)
def test_an_unknown_obstacle_field_is_refused(kind: str) -> None:
    priced = with_obstacles(kind, [{**obstacle(), "price": 5}])
    assert_refused_by_schema(kind, priced, f"{AT[kind]}[0]", "additionalProperties")
    assert_valid(kind, with_obstacles(kind, [obstacle()]))


@pytest.mark.parametrize(
    ("obstacles", "below"),
    [
        ("none", ""),
        (["we-see-the-tiles"], "[0]"),
        ([{**obstacle(), "hints": {"en": "One step."}}], "[0].hints"),
    ],
    ids=["obstacles", "obstacle", "hints"],
)
@pytest.mark.parametrize("kind", KINDS)
def test_an_obstacle_list_item_or_hint_list_of_the_wrong_type_is_refused(
    kind: str, obstacles: object, below: str
) -> None:
    refused = with_obstacles(kind, obstacles)
    assert_refused_by_schema(kind, refused, AT[kind] + below, "type")
    assert_valid(kind, with_obstacles(kind, [obstacle()]))


@pytest.mark.parametrize("obstacle_id", ["ab", "a" * 63, "0-tiles"])
@pytest.mark.parametrize("kind", KINDS)
def test_an_obstacle_id_at_the_edges_of_the_slug_grammar_passes(
    kind: str, obstacle_id: str
) -> None:
    assert_valid(kind, with_obstacles(kind, [obstacle(obstacle_id)]))


@pytest.mark.parametrize(
    "obstacle_id", ["a", "a" * 64, "Tiles", "we_see", "we see", "-tiles", "tiles\n"]
)
@pytest.mark.parametrize("kind", KINDS)
def test_an_obstacle_id_outside_the_slug_grammar_is_refused(kind: str, obstacle_id: str) -> None:
    refused = with_obstacles(kind, [obstacle(obstacle_id)])
    assert_refused_by_schema(kind, refused, f"{AT[kind]}[0].id", "pattern")
    assert_valid(kind, with_obstacles(kind, [obstacle()]))


@pytest.mark.parametrize(("value", "keyword"), NO_LANGUAGE_MAPS)
@pytest.mark.parametrize("field", ["label", "nudge", "hints"])
@pytest.mark.parametrize("kind", KINDS)
def test_an_obstacle_text_that_is_no_language_map_is_refused(
    kind: str, field: str, value: object, keyword: str
) -> None:
    hint = field == "hints"
    broken = {**obstacle(), field: [value] if hint else value}
    path = f"{AT[kind]}[0].{field}" + ("[0]" if hint else "")
    assert_refused_by_schema(kind, with_obstacles(kind, [broken]), path, keyword)
    assert_valid(kind, with_obstacles(kind, [obstacle()]))


# --- The character (§3.1). ---


@pytest.mark.parametrize(
    "character",
    [{}, {"name": {"en": "Holt"}}, {"persona": {"en": "Dry."}}, {"greeting": {"en": "Hello."}}],
    ids=["no-field", "name", "persona", "greeting"],
)
def test_every_field_of_the_character_is_optional(character: dict[str, Any]) -> None:
    assert_valid("event", {**load("event_valid.yaml"), "gamemaster": character})


@pytest.mark.parametrize(
    ("character", "keyword"),
    [(None, "type"), ("Holt", "type"), ({"voice": {"en": "Dry."}}, "additionalProperties")],
    ids=["null", "string", "unknown-field"],
)
def test_a_character_outside_its_shape_is_refused(character: object, keyword: str) -> None:
    refused = {**load("event_valid.yaml"), "gamemaster": character}
    assert_refused_by_schema("event", refused, "$.gamemaster", keyword)
    assert_valid("event", {**load("event_valid.yaml"), "gamemaster": {}})


@pytest.mark.parametrize(("value", "keyword"), NO_LANGUAGE_MAPS)
@pytest.mark.parametrize("field", ["name", "persona", "greeting"])
def test_a_character_field_that_is_no_language_map_is_refused(
    field: str, value: object, keyword: str
) -> None:
    refused = {**load("event_valid.yaml"), "gamemaster": {field: value}}
    assert_refused_by_schema("event", refused, f"$.gamemaster.{field}", keyword)
    assert_valid("event", {**load("event_valid.yaml"), "gamemaster": {field: {"en": "Holt"}}})


# --- One id, one obstacle: a manifest's own (§2.1) and check 16. ---


def test_two_obstacles_of_one_manifest_may_not_share_an_id() -> None:
    obstacles = [obstacle("tiles"), obstacle("door"), twin("tiles")]
    manifest = with_obstacles("minigame", obstacles)
    # Past the schema: the refusal is the validator's.
    assert schema_refusals("minigame", manifest) == []
    assert validate_minigame(manifest) == ["obstacles: duplicate obstacle id 'tiles'"]
    obstacles[2] = twin("key")
    assert validate_minigame(manifest) == []


@pytest.mark.parametrize("given", RESOLVERS)
@pytest.mark.parametrize(("index", "challenge"), [(0, "entry"), (1, "escalate")])
def test_check_16_refuses_an_id_used_twice_in_one_challenge(
    index: int, challenge: str, given: MinigameResolver | None
) -> None:
    manifest = load("event_valid.yaml")
    obstacles = [obstacle("tiles"), obstacle("door"), twin("tiles")]
    manifest["challenges"][index]["obstacles"] = obstacles
    assert schema_refusals("event", manifest) == []
    assert validate_event(manifest, resolver=given) == [
        f"challenges/{challenge}/obstacles: duplicate obstacle id 'tiles'"
    ]
    obstacles[2] = twin("key")
    assert validate_event(manifest, resolver=given) == []


def test_check_16_reads_one_challenge_at_a_time() -> None:
    manifest = load("event_valid.yaml")
    for challenge in manifest["challenges"]:
        challenge["obstacles"] = [obstacle("tiles")]
    assert validate_event(manifest) == []
    assert validate_event(manifest, resolver=resolver()) == []


def test_a_story_obstacle_may_take_an_id_the_minigame_uses() -> None:
    game: dict[str, Any] = {**SLIDE_PUZZLE}
    manifest = with_obstacles("event", [obstacle(game["obstacles"][0]["id"])])
    assert validate_event(manifest) == []
    assert validate_event(manifest, resolver=resolver()) == []


# --- Check 17: the cap never exceeds the points. ---


def capped(points: int, cap: int | None, index: int = 0) -> dict[str, Any]:
    """The valid event with one challenge's points and cap set; `None` leaves
    the cap out."""
    manifest = load("event_valid.yaml")
    challenge = manifest["challenges"][index]
    challenge["points"] = points
    challenge.pop("hint_cap", None)
    if cap is not None:
        challenge["hint_cap"] = cap
    return manifest


@pytest.mark.parametrize("given", RESOLVERS)
@pytest.mark.parametrize(
    ("points", "index", "challenge"), [(100, 0, "entry"), (0, 0, "entry"), (200, 1, "escalate")]
)
def test_check_17_refuses_a_cap_above_the_points(
    points: int, index: int, challenge: str, given: MinigameResolver | None
) -> None:
    cap = points + 1
    assert validate_event(capped(points, cap, index), resolver=given) == [
        f"challenges/{challenge}/hint_cap: {cap} exceeds the challenge's points ({points})"
    ]
    assert validate_event(capped(points, points, index), resolver=given) == []


@pytest.mark.parametrize("given", RESOLVERS)
@pytest.mark.parametrize(("points", "cap"), [(100, 99), (100, 0), (0, 0), (100, None), (0, None)])
def test_check_17_accepts_a_cap_within_the_points(
    points: int, cap: int | None, given: MinigameResolver | None
) -> None:
    assert validate_event(capped(points, cap), resolver=given) == []


# --- Check 13: no placeholder in the character's maps or in an obstacle. ---

# Every language, and every kind of opener: well-formed, malformed, unterminated.
OPENERS = [
    ("en", "{{team.handle}}"),
    ("de", "{{team.handle}}"),
    ("en-US", "{{team.handle}}"),
    ("de", "{{ team handle }}"),
    ("de", "{{x"),
]
# The last challenge, obstacle and hint, so a check that reads only the first
# one of anything is caught.
LAST = ("challenges", 1, "obstacles", 1)
EVENT_PLACES = [
    (("gamemaster", "name"), "gamemaster/name", "the gamemaster's name"),
    (("gamemaster", "persona"), "gamemaster/persona", "the gamemaster's persona"),
    (("gamemaster", "greeting"), "gamemaster/greeting", "the gamemaster's greeting"),
    ((*LAST, "label"), "challenges/escalate/obstacles/1/label", "an obstacle label"),
    ((*LAST, "nudge"), "challenges/escalate/obstacles/1/nudge", "an obstacle nudge"),
    ((*LAST, "hints", 1), "challenges/escalate/obstacles/1/hints/1", "an obstacle hint"),
]
MINIGAME_PLACES = [
    (("obstacles", 1, "label"), "obstacles/1/label", "an obstacle label"),
    (("obstacles", 1, "nudge"), "obstacles/1/nudge", "an obstacle nudge"),
    (("obstacles", 1, "hints", 1), "obstacles/1/hints/1", "an obstacle hint"),
]


def write(document: Any, keys: tuple[str | int, ...], language: str, text: str) -> None:
    for key in keys:
        document = document[key]
    document[language] = text


@pytest.mark.parametrize(("language", "opener"), OPENERS)
@pytest.mark.parametrize(("keys", "where", "what"), EVENT_PLACES)
def test_check_13_refuses_an_opener_in_the_character_and_in_story_obstacles(
    keys: tuple[str | int, ...], where: str, what: str, language: str, opener: str
) -> None:
    manifest = event_with_a_character_and_story_obstacles()
    write(manifest, keys, language, f"Ask {opener}")
    expected = [
        f"{where}/{language}: placeholder '{opener}' is not allowed in {what} — {NOT_ALLOWED}"
    ]
    assert validate_event(manifest) == expected
    assert validate_event(manifest, resolver=resolver()) == expected
    # A closing pair alone opens nothing.
    write(manifest, keys, language, "Ask }}")
    assert validate_event(manifest) == []
    assert validate_event(manifest, resolver=resolver()) == []


@pytest.mark.parametrize(("language", "opener"), OPENERS)
@pytest.mark.parametrize(("keys", "where", "what"), MINIGAME_PLACES)
def test_check_13_refuses_an_opener_in_a_games_own_obstacle_texts(
    keys: tuple[str | int, ...], where: str, what: str, language: str, opener: str
) -> None:
    game = {**SLIDE_PUZZLE, "obstacles": [obstacle(), obstacle("no-way-in", hints=2)]}
    write(game, keys, language, f"Ask {opener}")
    error = (
        f"{where}/{language}: placeholder '{opener}' is not allowed in {what} — "
        "obstacle texts are plain text"
    )
    assert validate_minigame(game) == [error]
    games = resolver(game, WRITABLE_CRON_JOB)
    event = load("event_valid.yaml")
    assert validate_event(event, resolver=games) == [f"minigame 'slide-puzzle': {error}"]
    write(game, keys, language, "Ask }}")
    assert validate_minigame(game) == []
    assert validate_event(event, resolver=games) == []


def test_check_13_stays_bounded_on_a_games_obstacle_texts() -> None:
    crowded = {**obstacle(), "label": {"en": "{{a}}" * 1000}}
    errors = validate_minigame({**SLIDE_PUZZLE, "obstacles": [crowded]})
    assert len(errors) == 101
    assert errors[-1] == "and 900 more"

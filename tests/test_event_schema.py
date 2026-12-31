import copy
import string
import tracemalloc
from pathlib import Path
from typing import Any

import pytest
import yaml

from gameframework_sdk.validation import validate_event, validate_minigame

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict[str, Any]:
    return yaml.safe_load((FIXTURES / name).read_text())


def test_valid_event_passes() -> None:
    assert validate_event(load("event_valid.yaml")) == []


def test_duplicate_challenge_id_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["id"] = "entry"
    assert any("duplicate challenge id" in e for e in validate_event(manifest))


def test_missing_story_fails() -> None:
    manifest = load("event_valid.yaml")
    del manifest["story"]
    errors = validate_event(manifest)
    assert any("story" in e for e in errors)


def test_bad_scoring_mode_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["scoring"] = "hardcore"
    assert validate_event(manifest) != []


def test_duplicate_order_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["order"] = 1
    assert any("duplicate order" in e for e in validate_event(manifest))


def test_unknown_dependency_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["depends_on"] = ["ghost"]
    assert any("unknown challenge" in e for e in validate_event(manifest))


def test_self_dependency_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["depends_on"] = ["entry"]
    assert any("depends on itself" in e for e in validate_event(manifest))


def test_consuming_unproduced_reward_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["rewards"]["consumes"] = [{"name": "ghost_key"}]
    assert any("not produced by any challenge" in e for e in validate_event(manifest))


def test_duplicate_produced_reward_name_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["rewards"]["produces"] = [
        {"name": "player_ssh_keypair", "type": "ssh_keypair"}
    ]
    assert any("produced more than once" in e for e in validate_event(manifest))


# --- §3.4 check 9: a minigame.id may appear in at most one challenge. ---
# Missing from the brief's test list; added per the project owner's explicit
# reading of §3.4 check 9 (see task-10-report.md).
def test_reused_minigame_id_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["minigame"]["id"] = manifest["challenges"][0]["minigame"]["id"]
    assert any("duplicate minigame id" in e for e in validate_event(manifest))


# --- §3.4 check 5 (full reading): no challenge may consume what it itself
# produces. The brief's snippet only checked "not produced by any challenge"
# (zero producers); this covers the self-consumption case (see
# task-10-report.md).
def test_self_consumption_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["rewards"]["consumes"] = [{"name": "player_ssh_keypair"}]
    assert any("produced by itself" in e for e in validate_event(manifest))


# --- §3.4 check 10: cycle detection over the combined explicit and
# reward-derived dependency edges. The derived edges are fully determined by
# this document alone — a consumed name maps to its producing challenge via
# check 5 — so the SDK builds both edge sets and rejects cycles here.


def test_explicit_dependency_cycle_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["depends_on"] = ["escalate"]
    manifest["challenges"][1]["depends_on"] = ["entry"]
    assert any("dependency cycle" in e for e in validate_event(manifest))


def test_reward_derived_cycle_fails() -> None:
    # No challenge declares depends_on, so the cycle exists only in the
    # reward wiring: entry consumes what escalate produces and vice versa.
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["rewards"]["consumes"] = [{"name": "cron_flag_token"}]
    assert validate_event(manifest) == ["challenges: dependency cycle entry -> escalate -> entry"]


def test_mixed_explicit_and_derived_cycle_fails() -> None:
    # entry --(reward)--> escalate --(depends_on)--> entry
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["depends_on"] = ["escalate"]
    assert validate_event(manifest) == ["challenges: dependency cycle entry -> escalate -> entry"]


def test_acyclic_diamond_passes() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["depends_on"] = ["entry"]
    assert validate_event(manifest) == []


def test_self_dependency_is_not_also_reported_as_a_cycle() -> None:
    # Check 6 already names it; the graph is built from valid edges only, so
    # the author gets one error rather than two for the same mistake.
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["depends_on"] = ["entry"]
    assert validate_event(manifest) == ["challenges/entry: depends on itself"]


# --- §3.4 checks 1-4: resolved against the *referenced* minigame manifest
# through the resolver interface. Without a resolver the four checks are
# skipped — each caller supplies its own source (registry catalog, local
# artifact store, working directory).

# What `validate_event` runs through `validate_minigame` for every manifest the
# resolver returns, so a stand-in is a whole manifest: these are the fields
# no check below is about.
MINIGAME_BASICS = {
    "schema_version": 1,
    "contract": ">=0.1,<1.0",
    "http": {"port": 8000},
    "resources": {"cpu": "0.5", "memory": "256M"},
    "obstacles": [
        {
            "id": "first-step",
            "label": {"en": "We do not know where to start"},
            "nudge": {"en": "Look at what the game shows."},
            "hints": [{"en": "Try the first control."}],
        }
    ],
}

SLIDE_PUZZLE = {
    **MINIGAME_BASICS,
    "id": "slide-puzzle",
    "name": {"en": "Slide Puzzle"},
    "description": {"en": "Slide the tiles into order."},
    "image": "ghcr.io/grep-the-flag/minigame-slide-puzzle",
    "version": "1.2.0",
    # §8.1: solved by *finishing* it — nothing to paste. Also what makes
    # leaving its token slot unwired legal: the "wire the flag token" half of
    # §3.4 check 12 applies to `flag` games only.
    "solve_mode": "callback",
    "rewards": {
        "consumes": [],
        "produces": [
            {"name": "player_ssh_keypair", "type": "ssh_keypair"},
            {"name": "slide_puzzle_solution_flag", "type": "token"},
        ],
    },
}

WRITABLE_CRON_JOB = {
    **MINIGAME_BASICS,
    "id": "writable-cron-job",
    "name": {"en": "Writable Cron Job"},
    "description": {"en": "Escalate through a cron job you may write to."},
    "image": "ghcr.io/grep-the-flag/minigame-writable-cron-job",
    "version": "1.0.0",
    # §8.2: reached over SSH and nowhere else. The tcp_ports declaration is
    # not decoration — it is what makes the default resolver exercise the TCP
    # tier, check 15 included, instead of a shape no real game has.
    "tcp_ports": [{"port": 22, "protocol": "tcp"}],
    "rewards": {
        "consumes": [{"name": "player_ssh_keypair", "type": "ssh_keypair"}],
        "produces": [{"name": "cron_flag_token", "type": "token"}],
    },
}

# The same game without its TCP tier, for the checks that need a manifest
# declaring no `tcp_ports` at all.
HTTP_ONLY_GAME = {**WRITABLE_CRON_JOB, "tcp_ports": []}


class DictResolver:
    """A resolver over an in-memory catalog, ignoring the version range."""

    def __init__(self, *manifests: dict[str, Any]) -> None:
        self._by_id = {m["id"]: m for m in manifests}

    def resolve(self, minigame_id: str, version_range: str) -> dict[str, Any] | None:
        return self._by_id.get(minigame_id)


def resolver(*manifests: dict[str, Any]) -> DictResolver:
    return DictResolver(*(manifests or (SLIDE_PUZZLE, WRITABLE_CRON_JOB)))


def test_resolved_event_passes() -> None:
    assert validate_event(load("event_valid.yaml"), resolver=resolver()) == []


def test_checks_1_to_4_are_skipped_without_a_resolver() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["id"] = "no-such-game"
    assert validate_event(manifest) == []


def test_unresolvable_minigame_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["id"] = "no-such-game"
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/entry: minigame 'no-such-game' '>=1.0,<2.0' does not resolve to a manifest"
    ]


def test_unsatisfied_version_range_fails() -> None:
    # The resolver owns version-range matching (the schema enforces only the
    # §2.1 range grammar); "no manifest satisfies this range" reaches the SDK
    # as an unresolved reference.
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["version"] = ">=9.0,<10.0"
    assert validate_event(manifest, resolver=resolver(WRITABLE_CRON_JOB)) == [
        "challenges/entry: minigame 'slide-puzzle' '>=9.0,<10.0' does not resolve to a manifest"
    ]


def test_consumed_name_not_a_slot_of_the_referenced_manifest_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["rewards"]["produces"] = [
        {"name": "slide_puzzle_solution_flag", "type": "token"}
    ]
    manifest["challenges"][1]["rewards"]["consumes"] = [{"name": "slide_puzzle_solution_flag"}]
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate: consumed reward 'slide_puzzle_solution_flag' "
        "is not a consumes slot of minigame 'writable-cron-job'",
        "challenges/escalate: minigame 'writable-cron-job' consumes slot "
        "'player_ssh_keypair' is not wired",
    ]


def test_unwired_consumes_slot_fails() -> None:
    # Every consumes slot the referenced manifest declares must be wired (§3.2).
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["rewards"]["consumes"] = []
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate: minigame 'writable-cron-job' consumes slot "
        "'player_ssh_keypair' is not wired"
    ]


def test_produced_name_not_a_slot_of_the_referenced_manifest_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["rewards"]["produces"] = [{"name": "ghost_flag", "type": "token"}]
    assert any(
        "produced reward 'ghost_flag' is not a produces slot of minigame 'writable-cron-job'" in e
        for e in validate_event(manifest, resolver=resolver())
    )


def test_unwired_produces_slot_is_legal() -> None:
    # The converse of check 3 is deliberately not checked: slide-puzzle's
    # slide_puzzle_solution_flag slot is left unwired by the fixture (§3.2).
    assert validate_event(load("event_valid.yaml"), resolver=resolver()) == []


def test_produced_reward_type_mismatch_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["rewards"]["produces"] = [
        {"name": "cron_flag_token", "type": "password"}
    ]
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate: produced reward 'cron_flag_token' has type 'password', "
        "minigame 'writable-cron-job' declares 'token'"
    ]


def test_yaml_norwegian_language_key_is_rejected() -> None:
    # YAML 1.1 resolves a bare `no` key to the boolean False, so Norwegian's
    # language code silently became a non-string key that `propertyNames`
    # patterns do not constrain. This must go through yaml.safe_load - a dict
    # literal cannot reproduce it.
    manifest = load("event_valid.yaml")
    manifest["name"] = yaml.safe_load("name: {no: Nei}")["name"]
    assert list(manifest["name"]) == [False]  # the bug this guards against
    assert validate_event(manifest) != []


def test_contract_range_grammar_is_enforced() -> None:
    # §2.1 fixed grammar (decided 2026-08-07): exactly one comparator pair
    # `>=A.B,<C.D` — lower bound, comma, upper bound, no whitespace, bounds
    # MAJOR.MINOR. The schema is what makes the contract's "enforced in CI"
    # claim true.
    manifest = load("event_valid.yaml")
    for bad in (">=0.1", ">= 0.1,<1.0", "^1.0", ">=0.1.0,<1.0.0", "*"):
        manifest["contract"] = bad
        assert validate_event(manifest) != [], bad


def test_minigame_version_range_uses_the_same_grammar() -> None:
    # §3.2: challenges[].minigame.version shares the §2.1 range grammar —
    # an exact version is not a range.
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["version"] = "1.0.0"
    assert validate_event(manifest) != []


def test_participation_mode_is_an_optional_enum() -> None:
    # §3.1: optional, default `teams`; `solo` models teams of one.
    manifest = load("event_valid.yaml")
    manifest["participation_mode"] = "solo"
    assert validate_event(manifest) == []
    manifest["participation_mode"] = "duo"
    assert validate_event(manifest) != []


# --- §3.2 / §3.4 check 14: `challenges[].minigame.host_label` ----------------
#
# The DNS label a game's HTTP tier is published under — an event-authoring
# field, deliberately not a manifest field. Optional, defaulting to the
# minigame id; check 14 runs over the *effective* labels (after defaulting):
# unique within the event, and none of the installation's reserved labels.
# The reserved list is caller-supplied installation configuration; `callback`
# (the callback ingress of §4.3) is the contract's floor and always refused.


def test_host_label_is_accepted() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["host_label"] = "ahab"
    assert validate_event(manifest) == []


def test_host_label_grammar_is_enforced() -> None:
    # Same slug grammar as an id (§3.2).
    manifest = load("event_valid.yaml")
    for bad in ("Ahab", "-ahab", "a", "ahab.cabin"):
        manifest["challenges"][0]["minigame"]["host_label"] = bad
        assert validate_event(manifest) != [], bad


def test_duplicate_effective_host_labels_fail() -> None:
    # An explicit label may not collide with another challenge's defaulted
    # minigame id either — uniqueness is checked after defaulting.
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["host_label"] = "writable-cron-job"
    assert validate_event(manifest) == ["challenges: duplicate host label 'writable-cron-job'"]


def test_duplicate_minigame_id_is_not_also_a_duplicate_label() -> None:
    # Two challenges sharing a minigame id share its defaulted label too;
    # check 9 already names that mistake, so check 14 stays quiet about it.
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["minigame"]["id"] = "slide-puzzle"
    assert validate_event(manifest) == ["challenges: duplicate minigame id 'slide-puzzle'"]


def test_callback_host_label_is_always_reserved() -> None:
    # The callback ingress lives at callback.<event_domain> (§4.3); a game
    # shadowing it would swallow every solve report. Refused with no
    # installation list supplied at all.
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["host_label"] = "callback"
    assert validate_event(manifest) == [
        "challenges/entry: host label 'callback' is reserved by the installation"
    ]


def test_installation_reserved_host_labels_are_refused() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["host_label"] = "play"
    assert validate_event(manifest, reserved_host_labels={"play"}) == [
        "challenges/entry: host label 'play' is reserved by the installation"
    ]


def test_reserved_list_catches_defaulted_labels_too() -> None:
    # The defaulted label (the minigame id) goes through the same check.
    manifest = load("event_valid.yaml")
    assert validate_event(manifest, reserved_host_labels={"writable-cron-job"}) == [
        "challenges/escalate: host label 'writable-cron-job' is reserved by the installation"
    ]


# --- §3.4 check 12, the event half: a `flag` game's token slot must be wired.


def test_flag_token_slot_must_be_wired() -> None:
    # writable-cron-job declares no solve_mode, so the default `flag` applies:
    # its one token produces slot is the flag the game shows, and an event
    # that leaves it unwired ships a game whose solve nobody can submit.
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["rewards"]["produces"] = []
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate: minigame 'writable-cron-job' declares solve_mode "
        "'flag' but its token slot 'cron_flag_token' is not wired"
    ]


def test_callback_game_token_slot_may_stay_unwired() -> None:
    # slide-puzzle is a callback game (§8.1): its token slot exists for other
    # events to use, and leaving it unwired is the fixture's documented state.
    assert validate_event(load("event_valid.yaml"), resolver=resolver()) == []


# --- §3.4 check 14, the `player_facing` clause ------------------------------
#
# A minigame declaring `http.player_facing: false` publishes no HTTP router
# (§2.1), so an explicitly authored `host_label` describes a route that will
# not exist. Import says so, rather than letting a team discover it when the
# address the story sends them to answers nothing. Only an *explicit* label is
# refused — the default is applied as always and simply resolves to no
# hostname, so a game needs no manifest change to be usable. The clause needs
# the referenced manifest, so it reaches it through the same resolver as
# check 1.

PLAYER_FACING_GAME = {**SLIDE_PUZZLE, "http": {"port": 8080}}
HEADLESS_GAME = {**WRITABLE_CRON_JOB, "http": {"port": 8000, "player_facing": False}}


def test_explicit_host_label_against_a_headless_minigame_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["minigame"]["host_label"] = "ahab"
    assert validate_event(manifest, resolver=resolver(PLAYER_FACING_GAME, HEADLESS_GAME)) == [
        "challenges/escalate: minigame 'writable-cron-job' declares "
        "http.player_facing false and publishes no HTTP router, so host_label "
        "'ahab' names no route"
    ]


def test_defaulted_host_label_against_a_headless_minigame_passes() -> None:
    # The default still applies silently and resolves to no hostname.
    assert (
        validate_event(
            load("event_valid.yaml"), resolver=resolver(PLAYER_FACING_GAME, HEADLESS_GAME)
        )
        == []
    )


def test_explicit_host_label_against_a_player_facing_minigame_passes() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["host_label"] = "ahab"
    assert validate_event(manifest, resolver=resolver(PLAYER_FACING_GAME, HEADLESS_GAME)) == []


def test_player_facing_clause_is_skipped_without_a_resolver() -> None:
    # Like checks 1-4: an author editing an event.yaml with no catalog at hand
    # still gets the uniqueness and reserved-label halves of check 14.
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["minigame"]["host_label"] = "ahab"
    assert validate_event(manifest) == []


# --- §3.4 check 13: access placeholders in `story` and `challenges[].text`.
# The grammar and event-scope half runs on this document alone; the half that
# reads the referenced manifest's `tcp_ports` is skipped with checks 1-4.

TWO_PORT_GAME = {
    **WRITABLE_CRON_JOB,
    "tcp_ports": [{"port": 22, "protocol": "tcp"}, {"port": 8022, "protocol": "tcp"}],
}


def with_text(challenge_text: str | None = None, story: str | None = None) -> dict[str, Any]:
    """`event_valid.yaml` with the escalate challenge's text and/or story set."""
    manifest = load("event_valid.yaml")
    if challenge_text is not None:
        manifest["challenges"][1]["text"] = {"en": challenge_text}
    if story is not None:
        manifest["story"] = {"en": story}
    return manifest


def test_short_placeholder_in_challenge_text_passes() -> None:
    manifest = with_text("ssh {{player.handle}}@{{minigame.host}} -p {{minigame.port}}")
    assert validate_event(manifest, resolver=resolver()) == []


def test_qualified_placeholder_in_story_passes() -> None:
    manifest = with_text(story="The box waits at {{minigame.writable-cron-job.port}}.")
    assert validate_event(manifest, resolver=resolver()) == []


def test_team_handle_placeholder_passes() -> None:
    # The port placeholder rides along because the referenced game declares
    # tcp_ports and check 15 requires the text to address it.
    manifest = with_text("Your team is {{team.handle}}, port {{minigame.port}}.")
    assert validate_event(manifest, resolver=resolver()) == []


def test_unknown_variable_name_fails() -> None:
    manifest = with_text("Connect as {{player.name}}.")
    assert validate_event(manifest) == [
        "challenges/escalate/text/en: unknown placeholder '{{player.name}}'"
    ]


def test_unterminated_placeholder_fails() -> None:
    manifest = with_text("Connect to {{minigame.port and hope.")
    assert validate_event(manifest) == [
        "challenges/escalate/text/en: unterminated placeholder '{{minigame.port and hope.'"
    ]


def test_whitespace_inside_delimiters_fails() -> None:
    manifest = with_text("Port {{ minigame.port }}.")
    assert validate_event(manifest) == [
        "challenges/escalate/text/en: unknown placeholder '{{ minigame.port }}'"
    ]


def test_short_form_in_story_fails() -> None:
    # The story belongs to no challenge, so there is no minigame to imply.
    manifest = with_text(story="Head for port {{minigame.port}}.")
    assert validate_event(manifest) == [
        "story/en: placeholder '{{minigame.port}}' must name its minigame — "
        "the story has no challenge scope"
    ]


def test_placeholder_naming_a_minigame_the_event_does_not_use_fails() -> None:
    manifest = with_text("Port {{minigame.no-such-game.port}}.")
    assert validate_event(manifest) == [
        "challenges/escalate/text/en: placeholder '{{minigame.no-such-game.port}}' names "
        "minigame 'no-such-game', which no challenge in this event references"
    ]


def test_every_language_of_a_map_is_checked() -> None:
    # A placeholder correct in `en` and misspelled in `de` breaks the text for
    # German-speaking players only — exactly what a validator is for.
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["text"] = {
        "en": "Port {{minigame.port}}.",
        "de": "Port {{minigame.prot}}.",
    }
    assert validate_event(manifest) == [
        "challenges/escalate/text/de: unknown placeholder '{{minigame.prot}}'"
    ]


def test_port_placeholder_against_a_game_without_tcp_ports_fails() -> None:
    manifest = with_text("Port {{minigame.port}}.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, HTTP_ONLY_GAME)) == [
        "challenges/escalate/text/en: placeholder '{{minigame.port}}' reads the TCP tier, but "
        "minigame 'writable-cron-job' declares no tcp_ports"
    ]


def test_host_placeholder_against_a_game_without_tcp_ports_fails() -> None:
    # §3.2: `host` is the TCP tier too. Against an HTTP-only game it would
    # render the installation's player-facing TCP host — a plausible-looking
    # address that leads nowhere.
    manifest = with_text("The box is at {{minigame.host}}.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, HTTP_ONLY_GAME)) == [
        "challenges/escalate/text/en: placeholder '{{minigame.host}}' reads the TCP tier, but "
        "minigame 'writable-cron-job' declares no tcp_ports"
    ]


def test_short_port_form_against_a_multi_port_game_fails() -> None:
    manifest = with_text("Port {{minigame.port}}.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, TWO_PORT_GAME)) == [
        "challenges/escalate/text/en: placeholder '{{minigame.port}}' is ambiguous — "
        "minigame 'writable-cron-job' declares container ports 22, 8022"
    ]


def test_indexed_port_form_against_a_multi_port_game_passes() -> None:
    manifest = with_text("Player {{minigame.port.22}}, admin {{minigame.port.8022}}.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, TWO_PORT_GAME)) == []


def test_undeclared_container_port_fails() -> None:
    manifest = with_text("Port {{minigame.port.2222}}.")
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate/text/en: placeholder '{{minigame.port.2222}}' names container "
        "port 2222, which minigame 'writable-cron-job' does not declare"
    ]


def test_host_placeholder_against_a_tcp_game_passes() -> None:
    manifest = with_text("The box is at {{minigame.host}}, port {{minigame.port}}.")
    assert validate_event(manifest, resolver=resolver()) == []


def test_minigame_named_port_cannot_be_addressed_in_the_qualified_form() -> None:
    # `host`/`port` in that position are always the attribute, so a game whose
    # id is literally `port` is unaddressable — said out loud rather than
    # resolved silently.
    manifest = with_text("Port {{minigame.port.host}}.")
    assert validate_event(manifest) == [
        "challenges/escalate/text/en: unknown placeholder '{{minigame.port.host}}'"
    ]


def test_tcp_tier_checks_are_skipped_without_a_resolver() -> None:
    # Same rule as checks 1-4: no catalog at hand, the rest still runs.
    manifest = with_text("{{minigame.host}} port {{minigame.port.2222}}.")
    assert validate_event(manifest) == []


# --- §3.4 check 15: a game with a TCP tier must be addressed by some text.
# Check 13 bounds the placeholders an author wrote; this one requires that one
# exists. The published port is allocated per run and reaches the player
# through the text and nothing else — no link, no button (Concept §1) — so a
# challenge that never names it strands the team with no way in. That is the
# difference from a hidden HTTP host label, which the story is *meant* to give
# away: a label can be guessed from the narrative, an allocated port cannot.


def test_tcp_game_without_a_port_placeholder_fails() -> None:
    manifest = with_text("Use what you found.")
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate/text/en: minigame 'writable-cron-job' declares tcp_ports, "
        "but neither this text nor the story carries a port placeholder for it"
    ]


def test_a_port_placeholder_in_the_story_satisfies_the_check() -> None:
    # The story is always fully visible, so an address given there reaches the
    # player as surely as one in the challenge text.
    manifest = with_text(
        "Use what you found.", story="The box answers on {{minigame.writable-cron-job.port}}."
    )
    assert validate_event(manifest, resolver=resolver()) == []


def test_an_indexed_port_placeholder_satisfies_the_check() -> None:
    manifest = with_text("Dial {{minigame.port.22}}.")
    assert validate_event(manifest, resolver=resolver()) == []


def test_a_host_placeholder_alone_does_not_satisfy_the_check() -> None:
    # The host is one configured value an organizer can hand out once; the
    # port is what no player can know before the run exists.
    manifest = with_text("The box is at {{minigame.host}}.")
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate/text/en: minigame 'writable-cron-job' declares tcp_ports, "
        "but neither this text nor the story carries a port placeholder for it"
    ]


def test_check_15_runs_per_language() -> None:
    # A connection line written in `en` and forgotten in `de` strands
    # German-speaking teams exactly as a misspelled placeholder does.
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["text"] = {
        "en": "Port {{minigame.port}}.",
        "de": "Nutze, was du gefunden hast.",
    }
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate/text/de: minigame 'writable-cron-job' declares tcp_ports, "
        "but neither this text nor the story carries a port placeholder for it"
    ]


def test_a_story_placeholder_covers_only_the_languages_it_is_written_in() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["text"] = {"en": "Use what you found.", "de": "Nutze es."}
    manifest["story"] = {"en": "The box answers on {{minigame.writable-cron-job.port}}."}
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate/text/de: minigame 'writable-cron-job' declares tcp_ports, "
        "but neither this text nor the story carries a port placeholder for it"
    ]


def test_an_http_only_game_needs_no_port_placeholder() -> None:
    manifest = with_text("Find the door.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, HTTP_ONLY_GAME)) == []


def test_a_misspelled_port_placeholder_fails_both_checks() -> None:
    # The author who typed `prot` gets told what is wrong with what they
    # wrote *and* that the challenge still has no address — the second is
    # the one that would otherwise be discovered by a stuck team.
    manifest = with_text("Port {{minigame.prot}}.")
    assert validate_event(manifest, resolver=resolver()) == [
        "challenges/escalate/text/en: unknown placeholder '{{minigame.prot}}'",
        "challenges/escalate/text/en: minigame 'writable-cron-job' declares tcp_ports, "
        "but neither this text nor the story carries a port placeholder for it",
    ]


def test_check_15_is_skipped_without_a_resolver() -> None:
    # It reads the referenced manifest's tcp_ports, so it travels with
    # checks 1-4: an author with no catalog at hand still gets the rest.
    manifest = with_text("Use what you found.")
    assert validate_event(manifest) == []


# --- §3.4 two-container minigames: checks 13, 14 and 15 ----------------------
#
# The checks that read `tcp_ports` read the main container's list and the
# companion's together (ADR-0022).

# SSH sits on the companion: the only TCP port of the minigame is not the main
# container's.
COMPANION = {
    "image": "ghcr.io/grep-the-flag/minigame-writable-cron-job-companion",
    "resources": {"cpu": "0.5", "memory": "256M"},
}
COMPANION_TCP_GAME = {
    **HTTP_ONLY_GAME,
    "companion": {**COMPANION, "tcp_ports": [{"port": 22, "protocol": "tcp"}]},
}
# One TCP port on each container: 22 on the main one, 8022 on the companion.
SPLIT_PORT_GAME = {
    **WRITABLE_CRON_JOB,
    "companion": {**COMPANION, "tcp_ports": [{"port": 8022, "protocol": "tcp"}]},
}


@pytest.mark.parametrize(
    "text",
    [
        "ssh {{minigame.host}} -p {{minigame.port}}",
        "Port {{minigame.writable-cron-job.port.22}}.",
    ],
)
def test_placeholders_read_a_tcp_port_that_only_the_companion_declares(text: str) -> None:
    manifest = with_text(text)
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, COMPANION_TCP_GAME)) == []


@pytest.mark.parametrize("port", [22, 8022])
def test_port_suffix_may_name_a_port_of_either_container(port: int) -> None:
    manifest = with_text(f"Port {{{{minigame.port.{port}}}}}.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, SPLIT_PORT_GAME)) == []


def test_unsuffixed_port_is_ambiguous_across_both_containers() -> None:
    manifest = with_text("Port {{minigame.port}}.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, SPLIT_PORT_GAME)) == [
        "challenges/escalate/text/en: placeholder '{{minigame.port}}' is ambiguous — "
        "minigame 'writable-cron-job' declares container ports 22, 8022"
    ]


def test_port_suffix_naming_a_port_of_neither_container_fails() -> None:
    manifest = with_text("Port {{minigame.port.80}}.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, SPLIT_PORT_GAME)) == [
        "challenges/escalate/text/en: placeholder '{{minigame.port.80}}' names container "
        "port 80, which minigame 'writable-cron-job' does not declare"
    ]


def test_a_game_with_only_a_companion_tcp_port_must_be_addressed() -> None:
    manifest = with_text("Find a way in.")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, COMPANION_TCP_GAME)) == [
        "challenges/escalate/text/en: minigame 'writable-cron-job' declares tcp_ports, "
        "but neither this text nor the story carries a port placeholder for it"
    ]


def test_explicit_host_label_names_a_web_surface_on_the_companion() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["minigame"]["host_label"] = "ahab"
    game = {**HEADLESS_GAME, "companion": {**COMPANION, "http_port": 8080}}
    assert validate_event(manifest, resolver=resolver(PLAYER_FACING_GAME, game)) == []


def test_explicit_host_label_against_two_containers_without_a_web_surface_fails() -> None:
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["minigame"]["host_label"] = "ahab"
    game: dict[str, Any] = {**HEADLESS_GAME, "companion": COMPANION}
    assert validate_event(manifest, resolver=resolver(PLAYER_FACING_GAME, game)) == [
        "challenges/escalate: minigame 'writable-cron-job' declares "
        "http.player_facing false and publishes no HTTP router, so host_label "
        "'ahab' names no route"
    ]


# --- Inputs that used to crash validate_event or be read wrongly -------------


@pytest.mark.parametrize("digits", ["²", "٢٢"])
@pytest.mark.parametrize("form", ["minigame.port.{}", "minigame.writable-cron-job.port.{}"])
def test_placeholder_port_in_non_ascii_digits_is_unknown(form: str, digits: str) -> None:
    # U+00B2 is a digit to `str.isdigit` that `int` refuses (it raised
    # ValueError), U+0662 one that `int` reads as 2 (it parsed as port 22).
    raw = "{{" + form.format(digits) + "}}"
    assert validate_event(with_text(f"Port {raw}.")) == [
        f"challenges/escalate/text/en: unknown placeholder '{raw}'"
    ]


@pytest.mark.parametrize(
    ("key", "refused"), [("no", "name/False"), ("1", "name/1"), ("1.5", "name/1.5")]
)
def test_errors_under_keys_of_mixed_types_are_reported_not_a_crash(key: str, refused: str) -> None:
    # Same sort as in test_minigame_schema.py, reached through the event schema.
    manifest = load("event_valid.yaml")
    manifest["name"] = yaml.safe_load(f"name: {{en: '', {key}: ''}}")["name"]
    errors = validate_event(manifest)
    assert [e.split(":")[0] for e in errors] == ["name", refused, "name/en"]


def test_reward_consumed_twice_in_one_challenge_fails() -> None:
    # `consumes` is a list, so nothing in the schema stops a repeated name, and
    # the sets in check 3 collapse it. The core stores one row per consumed
    # reward and challenge.
    manifest = load("event_valid.yaml")
    manifest["challenges"][1]["rewards"]["consumes"] = [{"name": "player_ssh_keypair"}] * 2
    assert validate_event(manifest) == [
        "challenges/escalate: reward 'player_ssh_keypair' consumed more than once"
    ]


def test_reward_consumed_once_by_each_of_two_challenges_passes() -> None:
    manifest = load("event_valid.yaml")
    third = copy.deepcopy(manifest["challenges"][1])
    third.update(id="third", order=3, minigame={"id": "third-game", "version": ">=1.0,<2.0"})
    third["rewards"] = {"consumes": [{"name": "player_ssh_keypair"}]}
    manifest["challenges"].append(third)
    assert validate_event(manifest) == []


# --- A resolved manifest is validated, not trusted ---------------------------
#
# `validate_event` is what the registry's CI calls, and a resolver hands it
# whatever it has stored. Each manifest it returns goes through
# `validate_minigame`; its errors come back under the artifact's name, and no
# check that reads the manifest runs on one that failed.


def without(manifest: dict[str, Any], field: str) -> dict[str, Any]:
    return {k: v for k, v in manifest.items() if k != field}


def test_an_invalid_resolved_manifest_is_reported_under_its_name() -> None:
    broken = without(WRITABLE_CRON_JOB, "http")
    assert validate_event(load("event_valid.yaml"), resolver=resolver(SLIDE_PUZZLE, broken)) == [
        "minigame 'writable-cron-job': <root>: 'http' is a required property"
    ]


def test_every_resolved_manifest_is_validated() -> None:
    first, second = without(SLIDE_PUZZLE, "resources"), without(WRITABLE_CRON_JOB, "http")
    assert validate_event(load("event_valid.yaml"), resolver=resolver(first, second)) == [
        "minigame 'slide-puzzle': <root>: 'resources' is a required property",
        "minigame 'writable-cron-job': <root>: 'http' is a required property",
    ]


def test_a_resolved_manifest_gets_the_checks_the_schema_cannot_express() -> None:
    # A companion TCP port equal to the main container's: refused by
    # `validate_minigame`'s code, not by its JSON schema.
    game = {
        **WRITABLE_CRON_JOB,
        "companion": {**COMPANION, "tcp_ports": [{"port": 22, "protocol": "tcp"}]},
    }
    own_errors = validate_minigame(game)
    assert own_errors != []
    assert validate_event(load("event_valid.yaml"), resolver=resolver(SLIDE_PUZZLE, game)) == [
        f"minigame 'writable-cron-job': {error}" for error in own_errors
    ]


def test_a_partial_resolved_manifest_is_reported_under_its_name() -> None:
    partial = {"id": "slide-puzzle", "version": "1.2.0"}
    errors = validate_event(load("event_valid.yaml"), resolver=resolver(partial, WRITABLE_CRON_JOB))
    assert errors != []
    assert all(error.startswith("minigame 'slide-puzzle': ") for error in errors)


def test_checks_reading_an_invalid_resolved_manifest_are_skipped() -> None:
    # Check 15 would also name this text, which carries no address for the
    # game's tcp_ports; it is not run on a manifest that failed.
    manifest = with_text("Find a way in.")
    broken = without(WRITABLE_CRON_JOB, "http")
    assert validate_event(manifest, resolver=resolver(SLIDE_PUZZLE, broken)) == [
        "minigame 'writable-cron-job': <root>: 'http' is a required property"
    ]


def test_an_invalid_manifest_referenced_by_two_challenges_is_reported_once() -> None:
    # Check 9 already names the repeated reference; the manifest's own errors
    # are not repeated beside it, and no check reads it for either challenge.
    manifest = load("event_valid.yaml")
    manifest["challenges"][0]["minigame"]["id"] = "writable-cron-job"
    broken = without(WRITABLE_CRON_JOB, "http")
    assert validate_event(manifest, resolver=resolver(broken)) == [
        "challenges: duplicate minigame id 'writable-cron-job'",
        "minigame 'writable-cron-job': <root>: 'http' is a required property",
    ]


# --- §3.4 check 13, second half: no placeholder in `name` or `challenges[].title`.
# `{{` always opens a placeholder and there is no escape (§3.2), so the rule is on
# the opener. It reads the document alone, with or without a resolver.

NOT_ALLOWED = "placeholders are allowed in story and challenges[].text only"


def name_error(language: str, raw: str) -> str:
    return f"name/{language}: placeholder '{raw}' is not allowed in the event name — {NOT_ALLOWED}"


def title_error(language: str, raw: str, challenge: str = "entry") -> str:
    return (
        f"challenges/{challenge}/title/{language}: placeholder '{raw}' is not allowed in "
        f"a challenge title — {NOT_ALLOWED}"
    )


def with_name(name: dict[str, str]) -> dict[str, Any]:
    manifest = load("event_valid.yaml")
    manifest["name"] = name
    return manifest


def with_title(title: dict[str, str], challenge: int = 0) -> dict[str, Any]:
    manifest = load("event_valid.yaml")
    manifest["challenges"][challenge]["title"] = title
    return manifest


@pytest.mark.parametrize("language", ["en", "de", "en-US"])
def test_placeholder_in_the_event_name_fails_in_every_language(language: str) -> None:
    name = {"en": "The Demo Heist", "de": "Der Demo-Coup", "en-US": "The Demo Heist"}
    name[language] = "The {{team.handle}} Heist"
    assert validate_event(with_name(name)) == [name_error(language, "{{team.handle}}")]


@pytest.mark.parametrize("language", ["en", "de", "en-US"])
def test_placeholder_in_a_challenge_title_fails_in_every_language(language: str) -> None:
    title = {"en": "Break In", "de": "Einbruch", "en-US": "Break In"}
    title[language] = "{{minigame.port}} In"
    assert validate_event(with_title(title)) == [title_error(language, "{{minigame.port}}")]


def test_placeholder_in_the_title_of_a_later_challenge_names_that_challenge() -> None:
    manifest = with_title({"en": "Own {{team.handle}}"}, challenge=1)
    assert validate_event(manifest) == [title_error("en", "{{team.handle}}", "escalate")]


@pytest.mark.parametrize("opener", ["{{player.handle}}", "{{unknown}}", "{{ team.handle }}"])
def test_every_opener_is_refused_in_a_name_and_a_title_whatever_it_names(opener: str) -> None:
    assert validate_event(with_name({"en": f"The {opener} Heist"})) == [name_error("en", opener)]
    assert validate_event(with_title({"en": f"A {opener} In"})) == [title_error("en", opener)]


def test_an_unterminated_opener_is_refused_in_a_name_and_a_title() -> None:
    assert validate_event(with_name({"en": "The {{x Heist"})) == [name_error("en", "{{x Heist")]
    assert validate_event(with_title({"en": "A {{x In"})) == [title_error("en", "{{x In")]


def test_each_opener_in_one_value_is_reported() -> None:
    assert validate_event(with_name({"en": "{{a}} and {{b}}"})) == [
        name_error("en", "{{a}}"),
        name_error("en", "{{b}}"),
    ]
    # An unterminated opener ends the scan, as it does for a text (check 13's
    # first half): what follows it is one unparsable run.
    assert validate_event(with_title({"en": "{{a}} {{b"})) == [
        title_error("en", "{{a}}"),
        title_error("en", "{{b"),
    ]


def test_a_closing_brace_pair_alone_passes_in_a_name_and_a_title() -> None:
    manifest = with_name({"en": "Closing }} only"})
    manifest["challenges"][0]["title"] = {"en": "Also }} only"}
    assert validate_event(manifest) == []
    assert validate_event(manifest, resolver=resolver()) == []


def test_the_rule_runs_with_and_without_a_resolver_alike() -> None:
    manifest = with_title({"en": "Hi {{team.handle}}"})
    expected = [title_error("en", "{{team.handle}}")]
    assert validate_event(manifest) == expected
    assert validate_event(manifest, resolver=resolver()) == expected


def test_the_same_placeholder_is_refused_in_a_title_and_valid_in_the_text() -> None:
    manifest = with_title({"en": "Hi {{team.handle}}"})
    manifest["challenges"][0]["text"] = {"en": "Hi {{team.handle}}"}
    assert validate_event(manifest, resolver=resolver()) == [title_error("en", "{{team.handle}}")]
    manifest["challenges"][0]["title"] = {"en": "Break In"}
    assert validate_event(manifest, resolver=resolver()) == []


def test_placeholders_in_the_story_and_in_a_text_pass_beside_a_clean_name_and_title() -> None:
    manifest = with_text(
        "Use it: ssh {{player.handle}}@{{minigame.host}} -p {{minigame.port}}",
        story="The box waits at {{minigame.writable-cron-job.port}}.",
    )
    assert validate_event(manifest, resolver=resolver()) == []


# --- §3.1 `theme`: the slug grammar of the contract's other ids.


@pytest.mark.parametrize("theme", ["default", "midnight-heist", "ab", "ab-", "a" * 63, "0-9"])
def test_a_well_formed_theme_validates(theme: str) -> None:
    manifest = load("event_valid.yaml")
    manifest["theme"] = theme
    assert validate_event(manifest) == []


def test_an_omitted_theme_validates() -> None:
    manifest = load("event_valid.yaml")
    del manifest["theme"]
    assert validate_event(manifest) == []


@pytest.mark.parametrize(
    "theme",
    [
        "Bad Theme",
        "",
        "x",
        "-ab",
        "UPPER",
        "a" * 64,
        "default\n",
        " default",
        "thème",
        "under_score",
        0,
        False,
        None,
        [],
        {},
        {"en": "default"},
    ],
    ids=repr,
)
def test_a_theme_outside_the_grammar_fails_with_the_sdk_error(theme: object) -> None:
    manifest = load("event_valid.yaml")
    manifest["theme"] = theme
    errors = validate_event(manifest)
    assert errors != []
    assert all(error.startswith("theme: ") for error in errors)


# --- §3.4 check 13 reports a bounded list: at most 100 errors, both halves together,
# then one line naming how many more. A document over the cap is still refused. Each
# reported placeholder is cut to 64 characters, and an unpaired surrogate in it is
# escaped, so the core's JSON answer cannot fail on it.


def many_openers(count: int) -> str:
    return "{{a}} " * count


def test_check_13_reports_at_most_a_hundred_errors_and_then_how_many_more() -> None:
    errors = validate_event(with_name({"en": many_openers(250)}))
    assert errors[:100] == [name_error("en", "{{a}}")] * 100
    assert errors[100:] == ["and 150 more"]


def test_check_13_reports_exactly_a_hundred_errors_without_a_last_line() -> None:
    assert validate_event(with_name({"en": many_openers(100)})) == [name_error("en", "{{a}}")] * 100


def test_check_13_names_one_more_when_it_is_one_over_the_cap() -> None:
    errors = validate_event(with_name({"en": many_openers(101)}))
    assert errors == [name_error("en", "{{a}}")] * 100 + ["and 1 more"]


def test_check_13_counts_both_halves_against_one_cap() -> None:
    manifest = with_text(story="{{x}} " * 70)
    manifest["name"] = {"en": many_openers(60)}
    errors = validate_event(manifest)
    assert errors[:60] == [name_error("en", "{{a}}")] * 60
    assert errors[60:100] == ["story/en: unknown placeholder '{{x}}'"] * 40
    assert errors[100:] == ["and 30 more"]


def test_check_13_stays_bounded_when_many_languages_share_one_value() -> None:
    # A YAML alias gives every language the one string object: the document is a
    # few kilobytes, and the errors it could name are 300 000.
    shared = many_openers(2000)
    languages = [a + b for a in string.ascii_lowercase for b in string.ascii_lowercase][:150]
    manifest = with_name({language: shared for language in languages})
    tracemalloc.start()
    try:
        errors = validate_event(manifest)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(errors) == 101
    assert errors[-1] == "and 299900 more"
    assert peak < 10_000_000


def excerpt(raw: str) -> str:
    return raw if len(raw) <= 64 else raw[:63] + "…"


def test_a_reported_placeholder_is_cut_to_sixty_four_characters() -> None:
    long = "{{" + "x" * 200
    assert validate_event(with_name({"en": long})) == [name_error("en", excerpt(long))]
    assert len(excerpt(long)) == 64
    assert validate_event(with_title({"en": long})) == [title_error("en", excerpt(long))]


def test_a_placeholder_of_exactly_sixty_four_characters_is_not_cut() -> None:
    exact = "{{" + "x" * 60 + "}}"
    assert len(exact) == 64
    assert validate_event(with_name({"en": exact})) == [name_error("en", exact)]
    over = "{{" + "x" * 61 + "}}"
    assert validate_event(with_name({"en": over})) == [name_error("en", excerpt(over))]


def test_the_story_and_text_half_cuts_a_reported_placeholder_too() -> None:
    long = "{{" + "y" * 100 + "}}"
    assert validate_event(with_text(story=long)) == [
        f"story/en: unknown placeholder '{excerpt(long)}'"
    ]
    named = "{{minigame." + "z" * 100 + ".port}}"
    assert validate_event(with_text(story=named)) == [
        f"story/en: placeholder '{excerpt(named)}' names minigame '{excerpt('z' * 100)}', "
        "which no challenge in this event references"
    ]


def test_an_unpaired_surrogate_in_a_placeholder_is_escaped_and_the_error_encodes() -> None:
    # YAML's `"\uD800"` builds exactly this string; UTF-8 cannot encode it.
    errors = validate_event(with_title({"en": "{{\ud800}}"}))
    assert errors == [title_error("en", r"{{\ud800}}")]
    errors += validate_event(with_text(story="{{\ud800}}"))
    assert errors[1] == r"story/en: unknown placeholder '{{\ud800}}'"
    assert "".join(errors).encode("utf-8")


def test_ordinary_unicode_in_a_placeholder_is_kept() -> None:
    assert validate_event(with_title({"en": "{{é‮}}"})) == [title_error("en", "{{é‮}}")]


def test_the_same_reference_is_valid_in_the_story_and_in_a_text() -> None:
    manifest = with_text(
        "Hi {{player.handle}} on {{team.handle}}: {{minigame.port}}",
        story="Hi {{player.handle}} on {{team.handle}}",
    )
    assert validate_event(manifest, resolver=resolver()) == []

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

import gameframework_sdk.validation as validation
from gameframework_sdk.validation import validate_minigame

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict[str, Any]:
    return yaml.safe_load((FIXTURES / name).read_text())


def _minigame_schema() -> dict[str, Any]:
    schemas = Path(validation.__file__).parent / "schemas"
    return json.loads((schemas / "minigame.schema.json").read_text())


def test_valid_manifest_passes() -> None:
    assert validate_minigame(load("minigame_valid.yaml")) == []


def test_missing_required_field_fails() -> None:
    # NOTE: the brief's Step 3 deletes "rewards" here, but the contract
    # document (sdk-contract-v1.md §2.1) marks `rewards` optional (default
    # {consumes: [], produces: []}), unlike the brief's schema draft which
    # required it. `resources` is required by both the brief and the
    # contract, so it is used here to keep testing "missing required field
    # fails" against a field that is actually required per the contract.
    manifest = load("minigame_valid.yaml")
    del manifest["resources"]
    errors = validate_minigame(manifest)
    assert any("resources" in e for e in errors)


def test_invalid_id_pattern_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["id"] = "Not_A_Valid_ID!"
    assert validate_minigame(manifest) != []


def test_name_must_be_language_map() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["name"] = "plain string"
    assert validate_minigame(manifest) != []


def test_empty_language_map_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["description"] = {}
    assert validate_minigame(manifest) != []


def test_unknown_top_level_field_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["solution"] = "never ship solutions in manifests"
    assert validate_minigame(manifest) != []


def test_invalid_reward_type_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["rewards"]["produces"][0]["type"] = "flag"
    assert validate_minigame(manifest) != []


# --- `image`: OCI image reference (§2.1) ------------------------------------
#
# §1.2 makes the field tables normative and the examples illustrative. §2.1
# constrains `image` to an "OCI image reference" and explicitly declines to
# require a digest, noting digest pinning is planned for M6. The registry
# host, namespace depth, tag and digest are therefore all author's choice.

ACCEPTED_IMAGES = [
    "nginx",  # bare name, no registry
    "docker.io/library/nginx",  # registry + namespace + name
    "ghcr.io/grep-the-flag/minigame-writable-cron-job",  # the fixture value
    "quay.io/org/img",  # non-ghcr registry
    "harbor.example.com:5000/team/sub/img",  # registry with port + nested namespaces
    "ghcr.io/a/b/c/d/e",  # deeply nested namespaces
    "ghcr.io/org/my_img",  # underscore separator
    "registry.io/org/img__x.y-z",  # every OCI separator form
    "ghcr.io/org/img:1.0.0",  # tag
    "ghcr.io/org/img@sha256:" + "a" * 64,  # digest
    "ghcr.io/org/img:1.0.0@sha256:" + "a" * 64,  # tag + digest
    "localhost:5000/img",  # localhost registry
]

REJECTED_IMAGES = [
    "",  # empty string
    "   ",  # whitespace only
    "ghcr.io/org/img ",  # trailing whitespace
    "ghcr.io/Org/img",  # uppercase in a path component - forbidden by OCI
    "GHCR.IO/org/IMG",  # uppercase in the name
    "ghcr.io//img",  # empty path component
    "/org/img",  # leading slash
    "ghcr.io/org/-img",  # path component may not start with a separator
    "ghcr.io/org/img:",  # empty tag
    "ghcr.io/org/img:tag with space",  # whitespace in tag
    "ghcr.io/org/img@sha256:zz",  # malformed digest
    "ghcr.io/org/img@sha256:" + "a" * 63,  # digest of the wrong length
]


@pytest.mark.parametrize("image", ACCEPTED_IMAGES)
def test_valid_oci_image_reference_accepted(image: str) -> None:
    manifest = load("minigame_valid.yaml")
    manifest["image"] = image
    assert validate_minigame(manifest) == []


@pytest.mark.parametrize("image", REJECTED_IMAGES)
def test_invalid_oci_image_reference_rejected(image: str) -> None:
    manifest = load("minigame_valid.yaml")
    manifest["image"] = image
    assert any("image" in e for e in validate_minigame(manifest))


# --- §2.1 intra-document rules ----------------------------------------------


def test_http_port_colliding_with_tcp_port_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["http"]["port"] = manifest["tcp_ports"][0]["port"]
    assert validate_minigame(manifest) == ["http/port: port 22 is also declared in tcp_ports"]


def test_duplicate_tcp_port_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["tcp_ports"] = [
        {"port": 2222, "protocol": "tcp"},
        {"port": 2222, "protocol": "tcp"},
    ]
    assert validate_minigame(manifest) == ["tcp_ports: duplicate port 2222"]


def test_duplicate_produced_reward_name_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["rewards"]["produces"] = [
        {"name": "cron_flag_token", "type": "token"},
        {"name": "cron_flag_token", "type": "password"},
    ]
    assert validate_minigame(manifest) == [
        "rewards/produces: duplicate reward name 'cron_flag_token'"
    ]


def test_duplicate_consumed_reward_name_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["rewards"]["consumes"] = [
        {"name": "player_ssh_keypair", "type": "ssh_keypair"},
        {"name": "player_ssh_keypair", "type": "password"},
    ]
    assert validate_minigame(manifest) == [
        "rewards/consumes: duplicate reward name 'player_ssh_keypair'"
    ]


def test_manifest_without_optional_blocks_still_validates() -> None:
    # The intra-document checks must tolerate absent `tcp_ports`/`rewards`,
    # both optional per §2.1. `solve_mode: callback` is what makes dropping
    # `rewards` legal: under the default `flag` the manifest must declare the
    # token slot it shows (§3.4 check 12).
    manifest = load("minigame_valid.yaml")
    del manifest["tcp_ports"]
    del manifest["rewards"]
    manifest["solve_mode"] = "callback"
    assert validate_minigame(manifest) == []


# --- §2.1 `isolation_mode` / `provision_identity` / `solve_mode` -------------
#
# All three are optional with a default, and the manifest is closed
# (`additionalProperties: false`), so a manifest that states any of them is
# rejected outright until the schema knows the field.


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("isolation_mode", ["shared"]),
        ("provision_identity", ["handles", "names"]),
        ("solve_mode", ["flag", "callback"]),
    ],
)
def test_declared_enum_values_are_accepted(field: str, values: list[str]) -> None:
    for value in values:
        manifest = load("minigame_valid.yaml")
        if field == "solve_mode":
            # `callback` is illegal beside tcp_ports (§3.4 check 11), which is
            # a separate rule from "the schema knows this field". Nothing
            # constrains `isolation_mode` that way any more: `shared` is the
            # default and is valid with or without a TCP tier.
            del manifest["tcp_ports"]
        manifest[field] = value
        assert validate_minigame(manifest) == []


@pytest.mark.parametrize("field", ["isolation_mode", "provision_identity", "solve_mode"])
def test_unknown_enum_value_is_rejected(field: str) -> None:
    manifest = load("minigame_valid.yaml")
    manifest[field] = "whatever"
    assert any(field in e for e in validate_minigame(manifest))


def test_per_team_isolation_mode_is_rejected() -> None:
    # §2.1: `shared` is the only value in v1 — the field is kept so a per-team
    # mode can be added post-v1 as a new enum value without a schema_version
    # bump, but a manifest declaring anything but `shared` is rejected today.
    manifest = load("minigame_valid.yaml")
    manifest["isolation_mode"] = "per_team"
    assert any("isolation_mode" in e for e in validate_minigame(manifest))


@pytest.mark.parametrize(
    ("field", "default"),
    [
        ("isolation_mode", "shared"),
        ("provision_identity", "handles"),
        ("solve_mode", "flag"),
    ],
)
def test_schema_declares_the_contract_default(field: str, default: str) -> None:
    # The default is normative in §2.1; the schema is where a consumer of the
    # SDK reads it, so it must be stated rather than only implied by omission.
    assert _minigame_schema()["properties"][field]["default"] == default


# --- §3.4 checks 11-12 ------------------------------------------------------


def test_shared_isolation_with_tcp_ports_passes() -> None:
    # ADR-0018: `shared` is the default and carries every game class, TCP tier
    # included. What keeps teams apart after a solve is the contract rule that
    # a minigame never grants players root — the escalation target is a
    # per-team service account — and no manifest field can attest to that, so
    # nothing here may reject the combination.
    manifest = load("minigame_valid.yaml")
    manifest["isolation_mode"] = "shared"
    assert validate_minigame(manifest) == []


def test_shared_isolation_without_tcp_ports_passes() -> None:
    manifest = load("minigame_valid.yaml")
    del manifest["tcp_ports"]
    manifest["isolation_mode"] = "shared"
    assert validate_minigame(manifest) == []


def test_callback_solve_mode_with_tcp_ports_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["solve_mode"] = "callback"
    assert validate_minigame(manifest) == [
        "solve_mode: 'callback' is not allowed for a minigame declaring tcp_ports"
    ]


def test_flag_solve_mode_without_a_token_produces_slot_fails() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["solve_mode"] = "flag"
    manifest["rewards"]["produces"] = [{"name": "cron_flag_token", "type": "password"}]
    assert [e for e in validate_minigame(manifest) if e.startswith("rewards/produces:")]


def test_default_solve_mode_without_a_token_produces_slot_fails() -> None:
    # `flag` is the default, so the rule bites on manifests that never mention
    # solve_mode at all.
    manifest = load("minigame_valid.yaml")
    del manifest["rewards"]["produces"]
    assert [e for e in validate_minigame(manifest) if "produces" in e]


def test_flag_solve_mode_without_a_rewards_block_fails() -> None:
    # `rewards` is optional per §2.1 — but not for a `flag` game, which has to
    # declare the token slot it shows. Dropping the whole block is the same
    # mistake as dropping `produces`, and must fail the same way.
    manifest = load("minigame_valid.yaml")
    del manifest["rewards"]
    assert [e for e in validate_minigame(manifest) if "rewards" in e]


# The three tests above go through `validate_minigame`. The two below pin the
# rule to the **schema document itself**, which is what §2.1 and §3.4 check 12
# require: "the manifest-level half ... is a schema check", so a `flag` game
# declaring no flag fails in its author's own CI rather than at some event
# author's import. The schema ships as package data under a public `$id`, so a
# consumer validating against it directly — an editor, a registry pipeline, an
# author's pre-commit hook — must get the same answer this library gives.


def _schema_errors_only(manifest: dict[str, Any]) -> list[str]:
    validator = Draft202012Validator(_minigame_schema())
    raw = validator.iter_errors(manifest)  # pyright: ignore[reportUnknownMemberType]
    return [error.message for error in raw]


def test_schema_alone_rejects_a_flag_manifest_without_a_token_slot() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["rewards"]["produces"] = [{"name": "cron_flag_password", "type": "password"}]
    assert _schema_errors_only(manifest) != []


def test_schema_alone_accepts_a_callback_manifest_without_a_token_slot() -> None:
    # The other half of the rule: at most one token slot, never at least one,
    # for a game that reports its own win. Without this the conditional would
    # be a blunt "every manifest needs a token".
    manifest = load("minigame_valid.yaml")
    del manifest["tcp_ports"]
    manifest["solve_mode"] = "callback"
    manifest["rewards"]["produces"] = [{"name": "cron_flag_password", "type": "password"}]
    assert _schema_errors_only(manifest) == []


def test_callback_solve_mode_needs_no_token_produces_slot() -> None:
    manifest = load("minigame_valid.yaml")
    del manifest["tcp_ports"]
    manifest["solve_mode"] = "callback"
    manifest["rewards"]["produces"] = [{"name": "cron_flag_token", "type": "password"}]
    assert validate_minigame(manifest) == []


def test_second_token_produces_slot_is_rejected() -> None:
    # §2.1 / §3.4 check 12, the schema half: at most one produces slot of type
    # `token` — a minigame has one flag or none. Two wired token slots would
    # leave POST /challenges/{id}/flag without a defined value to compare.
    manifest = load("minigame_valid.yaml")
    manifest["rewards"]["produces"] = [
        {"name": "cron_flag_token", "type": "token"},
        {"name": "second_flag", "type": "token"},
    ]
    assert any("produces" in e for e in validate_minigame(manifest))


def test_token_cap_holds_for_callback_games_too() -> None:
    # §3.4 check 12: "at most one token slot" is manifest-level and holds for
    # callback games as well, although they show no flag themselves.
    manifest = load("minigame_valid.yaml")
    del manifest["tcp_ports"]
    manifest["solve_mode"] = "callback"
    manifest["rewards"]["produces"] = [
        {"name": "cron_flag_token", "type": "token"},
        {"name": "second_flag", "type": "token"},
    ]
    assert any("produces" in e for e in validate_minigame(manifest))


def test_yaml_norwegian_language_key_is_rejected() -> None:
    # YAML 1.1 resolves a bare `no` key to the boolean False, so Norwegian's
    # language code silently became a non-string key that `propertyNames`
    # patterns do not constrain. This must go through yaml.safe_load - a dict
    # literal cannot reproduce it.
    manifest = yaml.safe_load((FIXTURES / "minigame_valid.yaml").read_text())
    manifest["name"] = yaml.safe_load("name: {no: Nei}")["name"]
    assert list(manifest["name"]) == [False]  # the bug this guards against
    assert validate_minigame(manifest) != []


def test_contract_range_grammar_is_enforced() -> None:
    # §2.1 fixed grammar (decided 2026-08-07): exactly one comparator pair
    # `>=A.B,<C.D` — no whitespace, no other comparators, bounds MAJOR.MINOR.
    manifest = load("minigame_valid.yaml")
    for bad in (">=0.1", ">= 0.1,<1.0", "^1.0", ">=0.1.0,<1.0.0", "*"):
        manifest["contract"] = bad
        assert validate_minigame(manifest) != [], bad


# --- §2.1 `http.player_facing` ----------------------------------------------
#
# Whether the game serves anything to a *player* on `http.port`. Optional,
# default `true`. `false` means the framework publishes no HTTP router for it
# at all and gives the instance no HTTP-tier attachment — the normal shape of
# a `solve_mode: flag` game with a TCP tier, which prints its flag over SSH
# and owes players no page (§4.1, §5.1, §8.2).


def test_player_facing_false_is_accepted() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["http"]["player_facing"] = False
    assert validate_minigame(manifest) == []


def test_player_facing_true_is_accepted() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["http"]["player_facing"] = True
    assert validate_minigame(manifest) == []


def test_player_facing_must_be_boolean() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["http"]["player_facing"] = "false"
    assert validate_minigame(manifest) != []


def test_schema_declares_the_player_facing_default() -> None:
    # The default is normative in §2.1 and is where a consumer of the SDK
    # reads it, so the schema states it rather than only implying it.
    http = _minigame_schema()["properties"]["http"]
    assert http["properties"]["player_facing"]["default"] is True


def test_valid_fixture_declares_player_facing_false() -> None:
    # §8.2: the real writable-cron-job has no player-facing surface — the four
    # lifecycle endpoints are the only thing it serves on http.port.
    assert load("minigame_valid.yaml")["http"]["player_facing"] is False


# --- §2.1 `resources.pids` --------------------------------------------------
#
# The container-level PID limit (`--pids-limit`), the manifest half of
# ADR-0009's "CPU, memory and PID limits derived from the manifest". Optional;
# the framework applies the default when it is omitted, so a manifest can size
# the limit but never opt out of one.


def test_resources_pids_is_accepted() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["resources"]["pids"] = 512
    assert validate_minigame(manifest) == []


def test_resources_pids_must_be_a_positive_integer() -> None:
    manifest = load("minigame_valid.yaml")
    for bad in ("512", 0, -1, 1.5):
        manifest["resources"]["pids"] = bad
        assert validate_minigame(manifest) != [], bad


def test_schema_declares_the_pids_default() -> None:
    resources = _minigame_schema()["properties"]["resources"]
    assert resources["properties"]["pids"]["default"] == 256

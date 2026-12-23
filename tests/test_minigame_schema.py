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


@pytest.mark.parametrize(
    ("key", "refused"), [("no", "name/False"), ("1", "name/1"), ("1.5", "name/1.5")]
)
def test_errors_under_keys_of_mixed_types_are_reported_not_a_crash(key: str, refused: str) -> None:
    # Two errors whose paths differ in type at one position - `en` beside a
    # bool or int key, both of which YAML produces - used to make the sort
    # that orders the messages raise TypeError.
    manifest = yaml.safe_load((FIXTURES / "minigame_valid.yaml").read_text())
    manifest["name"] = yaml.safe_load(f"name: {{en: '', {key}: ''}}")["name"]
    errors = validate_minigame(manifest)
    assert [e.split(":")[0] for e in errors] == ["name", refused, "name/en"]


def test_errors_under_list_indices_keep_numeric_order() -> None:
    # The sort key that orders messages must not turn indices into strings:
    # as text, 10 would come before 2.
    manifest = load("minigame_valid.yaml")
    manifest["tcp_ports"] = [{"port": 22 + i, "protocol": "tcp"} for i in range(11)]
    manifest["tcp_ports"][2]["port"] = 0
    manifest["tcp_ports"][10]["port"] = 0
    errors = validate_minigame(manifest)
    assert [e.split(":")[0] for e in errors if e.startswith("tcp_ports/")] == [
        "tcp_ports/2/port",
        "tcp_ports/10/port",
    ]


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


# --- §2.1 `companion` / `alias` (ADR-0022): two-container minigames ----------
#
# A main container and at most one companion. Every refusal below starts from a
# valid manifest and breaks it in exactly one way, so the asserted error names
# the rule under test and nothing else.


def companion_game() -> dict[str, Any]:
    return load("minigame_companion_valid.yaml")


def _fields_in_error(manifest: dict[str, Any]) -> list[str]:
    return [error.split(":")[0] for error in validate_minigame(manifest)]


def _set_alias(manifest: dict[str, Any], field: str, name: object) -> None:
    target = manifest if field == "alias" else manifest["companion"]
    target["alias"] = name


def test_valid_companion_manifest_passes() -> None:
    assert validate_minigame(companion_game()) == []


def test_companion_needs_only_image_and_resources() -> None:
    # Without a `companion.http_port` there is one web surface at most, so the
    # main container stays player-facing by default.
    manifest = companion_game()
    del manifest["alias"]
    del manifest["http"]["player_facing"]
    manifest["companion"] = {
        "image": manifest["companion"]["image"],
        "resources": manifest["companion"]["resources"],
    }
    assert validate_minigame(manifest) == []


@pytest.mark.parametrize("field", ["image", "resources"])
def test_companion_without_a_required_field_fails(field: str) -> None:
    manifest = companion_game()
    del manifest["companion"][field]
    assert validate_minigame(manifest) == [f"companion: '{field}' is a required property"]


def test_companion_is_one_object_and_not_a_list() -> None:
    # `player_facing` is left to its default: a companion that is not an object
    # is one mistake, and must not also trip the web-surface rule.
    manifest = companion_game()
    del manifest["http"]["player_facing"]
    manifest["companion"] = [manifest["companion"]]
    errors = validate_minigame(manifest)
    assert len(errors) == 1
    assert errors[0].startswith("companion: ")
    assert errors[0].endswith("is not of type 'object'")


def test_unknown_companion_field_fails() -> None:
    manifest = companion_game()
    manifest["companion"]["player_facing"] = False
    assert validate_minigame(manifest) == [
        "companion: Additional properties are not allowed ('player_facing' was unexpected)"
    ]


@pytest.mark.parametrize("image", REJECTED_IMAGES)
def test_invalid_companion_image_rejected(image: str) -> None:
    manifest = companion_game()
    manifest["companion"]["image"] = image
    assert _fields_in_error(manifest) == ["companion/image"]


@pytest.mark.parametrize(
    ("field", "bad"), [("cpu", "half"), ("memory", "512MB"), ("pids", 0), ("pids", "512")]
)
def test_companion_resources_follow_the_resources_rules(field: str, bad: object) -> None:
    manifest = companion_game()
    manifest["companion"]["resources"][field] = bad
    assert _fields_in_error(manifest) == [f"companion/resources/{field}"]


@pytest.mark.parametrize("field", ["cpu", "memory"])
def test_companion_resources_require_what_resources_requires(field: str) -> None:
    manifest = companion_game()
    del manifest["companion"]["resources"][field]
    assert validate_minigame(manifest) == [f"companion/resources: '{field}' is a required property"]


def test_unknown_companion_resources_field_fails() -> None:
    manifest = companion_game()
    manifest["companion"]["resources"]["swap"] = "1G"
    assert validate_minigame(manifest) == [
        "companion/resources: Additional properties are not allowed ('swap' was unexpected)"
    ]


@pytest.mark.parametrize(
    ("entry", "where"),
    [
        ({"port": 22}, "companion/tcp_ports/0"),
        ({"port": 22, "protocol": "udp"}, "companion/tcp_ports/0/protocol"),
        ({"port": 65536, "protocol": "tcp"}, "companion/tcp_ports/0/port"),
        ({"port": 22, "protocol": "tcp", "host_port": 2222}, "companion/tcp_ports/0"),
        (
            {"port": 22, "protocol": "tcp", "description": "SSH"},
            "companion/tcp_ports/0/description",
        ),
    ],
)
def test_companion_tcp_port_items_follow_the_tcp_ports_rules(
    entry: dict[str, Any], where: str
) -> None:
    manifest = companion_game()
    manifest["companion"]["tcp_ports"] = [entry]
    assert _fields_in_error(manifest) == [where]


@pytest.mark.parametrize("port", [0, 65536, "8080"])
def test_companion_http_port_must_be_a_port(port: object) -> None:
    manifest = companion_game()
    manifest["companion"]["http_port"] = port
    assert _fields_in_error(manifest) == ["companion/http_port"]


@pytest.mark.parametrize("field", ["alias", "companion/alias"])
@pytest.mark.parametrize("name", ["", "Box", "1box", "-box", "box_1", "b" * 64, 5])
def test_invalid_alias_fails(field: str, name: object) -> None:
    manifest = companion_game()
    _set_alias(manifest, field, name)
    assert _fields_in_error(manifest) == [field]


@pytest.mark.parametrize("field", ["alias", "companion/alias"])
@pytest.mark.parametrize("name", ["b", "web-2", "b" * 63])
def test_valid_alias_is_accepted(field: str, name: str) -> None:
    manifest = companion_game()
    _set_alias(manifest, field, name)
    assert validate_minigame(manifest) == []


def test_schema_declares_the_alias_defaults() -> None:
    # The two defaults are what the "aliases differ" rule compares when a
    # manifest states neither or only one of them.
    properties = _minigame_schema()["properties"]
    assert properties["alias"]["default"] == "main"
    assert properties["companion"]["properties"]["alias"]["default"] == "companion"


# --- §3.4 two-container manifest rules ---------------------------------------


@pytest.mark.parametrize("name", ["victim", "main"])
def test_alias_without_a_companion_fails(name: str) -> None:
    # Spelling out the default is refused too: the field itself is what is
    # allowed only beside a companion.
    manifest = load("minigame_valid.yaml")
    manifest["alias"] = name
    assert validate_minigame(manifest) == ["<root>: 'companion' is a dependency of 'alias'"]


def test_second_web_surface_fails() -> None:
    manifest = companion_game()
    manifest["http"]["player_facing"] = True
    assert validate_minigame(manifest) == ["http/player_facing: False was expected"]


def test_second_web_surface_by_default_fails() -> None:
    # `player_facing` defaults to true, so leaving it out declares the same
    # second surface as writing it.
    manifest = companion_game()
    del manifest["http"]["player_facing"]
    assert validate_minigame(manifest) == ["http: 'player_facing' is a required property"]


@pytest.mark.parametrize(
    ("player_facing", "message"),
    [(True, "False was expected"), (None, "'player_facing' is a required property")],
)
def test_schema_alone_rejects_a_second_web_surface(
    player_facing: bool | None, message: str
) -> None:
    manifest = companion_game()
    del manifest["http"]["player_facing"]
    if player_facing is not None:
        manifest["http"]["player_facing"] = player_facing
    assert _schema_errors_only(manifest) == [message]


def test_schema_alone_rejects_an_alias_without_a_companion() -> None:
    manifest = load("minigame_valid.yaml")
    manifest["alias"] = "victim"
    assert _schema_errors_only(manifest) == ["'companion' is a dependency of 'alias'"]


def test_tcp_port_declared_on_both_containers_fails() -> None:
    manifest = companion_game()
    manifest["tcp_ports"] = [{"port": 22, "protocol": "tcp"}]
    assert validate_minigame(manifest) == [
        "companion/tcp_ports: port 22 is also declared in tcp_ports"
    ]


def test_duplicate_companion_tcp_port_fails() -> None:
    manifest = companion_game()
    manifest["companion"]["tcp_ports"] = [
        {"port": 22, "protocol": "tcp"},
        {"port": 22, "protocol": "tcp"},
    ]
    assert validate_minigame(manifest) == ["companion/tcp_ports: duplicate port 22"]


def test_companion_http_port_colliding_with_a_companion_tcp_port_fails() -> None:
    manifest = companion_game()
    manifest["companion"]["http_port"] = 22
    assert validate_minigame(manifest) == [
        "companion/http_port: port 22 is also declared in companion/tcp_ports"
    ]


@pytest.mark.parametrize(
    ("alias", "companion_alias", "name"),
    [
        ("attacker", "attacker", "attacker"),  # both written
        (None, "main", "main"),  # `alias` left to its default
        ("companion", None, "companion"),  # `companion.alias` left to its default
    ],
)
def test_equal_aliases_fail(alias: str | None, companion_alias: str | None, name: str) -> None:
    manifest = companion_game()
    del manifest["alias"]
    del manifest["companion"]["alias"]
    if alias is not None:
        manifest["alias"] = alias
    if companion_alias is not None:
        manifest["companion"]["alias"] = companion_alias
    assert validate_minigame(manifest) == [f"companion/alias: '{name}' is also the alias"]


# The three below are accepted pairs: the two containers have separate port
# spaces, and only TCP container ports are unique across them.


def test_companion_tcp_port_may_equal_the_main_http_port() -> None:
    manifest = companion_game()
    manifest["companion"]["tcp_ports"] = [{"port": manifest["http"]["port"], "protocol": "tcp"}]
    assert validate_minigame(manifest) == []


def test_companion_http_port_may_equal_the_main_http_port() -> None:
    manifest = companion_game()
    manifest["companion"]["http_port"] = manifest["http"]["port"]
    assert validate_minigame(manifest) == []


def test_companion_http_port_may_equal_a_main_tcp_port() -> None:
    manifest = companion_game()
    manifest["tcp_ports"] = [{"port": manifest["companion"]["http_port"], "protocol": "tcp"}]
    assert validate_minigame(manifest) == []


# --- §3.4 check 11 over both containers --------------------------------------


def test_callback_with_a_tcp_port_on_the_companion_only_fails() -> None:
    manifest = companion_game()
    manifest["solve_mode"] = "callback"
    assert validate_minigame(manifest) == [
        "solve_mode: 'callback' is not allowed for a minigame declaring tcp_ports"
    ]


def test_callback_two_container_game_without_tcp_ports_passes() -> None:
    manifest = companion_game()
    del manifest["companion"]["tcp_ports"]
    manifest["solve_mode"] = "callback"
    assert validate_minigame(manifest) == []

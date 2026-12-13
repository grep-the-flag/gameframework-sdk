"""The contract-check harness against small fixture minigames (sdk-contract-v1.md §4, §5, §6)."""

import base64
import json
import re
import time
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization

from fixture_minigame import FixtureMinigame
from gameframework_sdk.contract_tests.checks import (
    Outcome,
    Result,
    Settings,
    SolveFailed,
    run_checks,
)
from gameframework_sdk.contract_tests.client import Client
from gameframework_sdk.contract_tests.framework import Player, Team
from gameframework_sdk.validation import validate_minigame

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "f3a1c9e07b5d4826" * 4

FLAG_CHECKS = [
    "health",
    "credential.provision",
    "credential.status",
    "credential.teardown",
    "provision.accepted",
    "provision.ready",
    "provision.idempotent",
    "status.team",
    "status.unknown_team",
    "status.summary",
    "status.no_secrets",
    "teardown.removes",
    "teardown.isolates",
    "teardown.idempotent",
    "reprovision.after_teardown",
    "errors.provision_payload",
    "errors.teardown_payload",
    "errors.status_team_id",
    "headers.identity_ignored",
]
CALLBACK_CHECKS = [
    "callback.not_before_solve",
    "callback.delivery",
    "callback.once",
    "callback.second_team",
]
# Checks that cannot be judged on an instance where no team ever becomes ready.
NEED_READY = {
    "credential.provision",
    "credential.status",
    "credential.teardown",
    "provision.idempotent",
    "status.team",
    "status.summary",
    "status.no_secrets",
    "teardown.removes",
    "teardown.isolates",
    "teardown.idempotent",
    "reprovision.after_teardown",
    "headers.identity_ignored",
}


def load(name: str) -> dict[str, Any]:
    return yaml.safe_load((FIXTURES / name).read_text())


CRON = load("minigame_valid.yaml")  # flag game, consumes a keypair, produces a token
PUZZLE = load("minigame_slide_puzzle.yaml")  # callback game, produces a keypair and a token


def solve_over_http(game: FixtureMinigame) -> Callable[[Team, Player], None]:
    def solve(team: Team, player: Player) -> None:
        request = urllib.request.Request(
            f"{game.url}/solve",
            data=b"",
            method="POST",
            headers={"X-Team-Id": team.team_id, "X-User-Id": player.user_id},
        )
        urllib.request.urlopen(request, timeout=5).close()

    return solve


def settings(url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "base_url": url,
        "token": TOKEN,
        "startup_timeout": 2.0,
        "ready_timeout": 0.6,
        "poll_interval": 0.01,
        "request_timeout": 0.5,
        "retry_delay": 0.01,
        "callback_timeout": 0.8,
        "quiet_window": 0.2,
    }
    return Settings(**(values | overrides))


def run(
    manifest: dict[str, Any],
    *violations: str,
    produces: Sequence[str] | None = None,
) -> tuple[list[Result], FixtureMinigame]:
    with FixtureMinigame(manifest, TOKEN, *violations) as game:
        results = run_checks(
            manifest, settings(game.url), produces=produces, solve=solve_over_http(game)
        )
    return results, game


def outcomes(results: list[Result]) -> dict[str, Outcome]:
    names = [r.name for r in results]
    assert len(names) == len(set(names)), f"a check is reported twice: {names}"
    return {r.name: r.outcome for r in results}


def expected(
    manifest: dict[str, Any],
    failed: set[str] | None = None,
    blocked: set[str] | None = None,
) -> dict[str, Outcome]:
    names = FLAG_CHECKS + (CALLBACK_CHECKS if manifest.get("solve_mode") == "callback" else [])
    wanted = {name: Outcome.PASS for name in names}
    wanted |= {name: Outcome.BLOCKED for name in blocked or set()}
    wanted |= {name: Outcome.FAIL for name in failed or set()}
    return wanted


def explain(results: list[Result]) -> str:
    return "\n".join(f"{r.outcome} {r.name} {r.detail}" for r in results)


def test_the_slide_puzzle_fixture_is_a_valid_manifest() -> None:
    assert validate_minigame(PUZZLE) == []


@pytest.mark.parametrize(
    ("manifest", "switches", "produces"),
    [
        (CRON, (), None),
        (PUZZLE, (), None),
        (PUZZLE, (), ["player_ssh_keypair"]),
        (PUZZLE, (), []),
        (CRON | {"provision_identity": "names"}, (), None),
        (CRON, ("request_id_401",), None),
        (CRON, ("bearer_challenge_401",), None),
        (CRON, ("worker_header_401",), None),
        (CRON, ("distinct_404_bodies",), None),
        (PUZZLE, ("callback_escaped_token",), None),
        (PUZZLE, ("callback_expects_continue",), None),
        (CRON, ("flaky_cut",), None),
        (PUZZLE, ("flaky_cut",), None),
        (CRON, ("flaky_cut_health",), None),
        (CRON, ("flaky_nested_503",), None),
        (CRON, ("flaky_endless_503",), None),
        (CRON, ("summary_uppercase_ids",), None),
        (PUZZLE, ("callback_chunked",), None),
        (PUZZLE, ("validates_callback_route",), None),
        (CRON, ("flaky_503",), None),
        (CRON, ("flaky_drop",), None),
        (CRON, ("flaky_timeout",), None),
        (PUZZLE, ("flaky_503",), None),
    ],
    ids=[
        "writable-cron-job",
        "slide-puzzle",
        "slide-puzzle-keypair-only",
        "slide-puzzle-nothing-produced",
        "provision-identity-names",
        "401-with-a-request-id-header",
        "401-with-a-constant-challenge",
        "401-with-a-worker-header",
        "404-bodies-that-differ",
        "callback-token-escaped-in-json",
        "callback-expecting-100-continue",
        "answers-cut-off-once",
        "callback-game-answers-cut-off-once",
        "health-answer-cut-off-once",
        "503-nested-deep-once",
        "503-nested-beyond-parsing-once",
        "summary-ids-in-upper-case",
        "chunked-callback",
        "callback-route-validated",
        "transient-503",
        "transient-drop",
        "transient-timeout",
        "callback-game-transient-503",
    ],
)
def test_a_conforming_minigame_passes_every_check(
    manifest: dict[str, Any], switches: tuple[str, ...], produces: list[str] | None
) -> None:
    results, _ = run(manifest, *switches, produces=produces)
    assert outcomes(results) == expected(manifest), explain(results)


VIOLATIONS: list[tuple[str, set[str], set[str]]] = [
    ("health_needs_token", {"health"}, set()),
    ("health_401_wrong_token", {"health"}, set()),
    ("health_extra_field", {"health"}, set()),
    ("provision_no_auth", {"credential.provision"}, set()),
    ("provision_acts_before_auth", {"credential.provision"}, set()),
    ("provision_prefix_token", {"credential.provision"}, set()),
    ("status_no_auth", {"credential.status"}, set()),
    ("status_401_diagnostics", {"credential.status"}, set()),
    ("status_401_echoes_token", {"credential.status"}, set()),
    ("teardown_no_auth", {"credential.teardown"}, set()),
    ("teardown_prefix_token", {"credential.teardown"}, set()),
    ("teardown_acts_before_auth", {"credential.teardown"}, set()),
    ("provision_known_team_no_auth", {"credential.provision"}, set()),
    ("status_known_team_no_auth", {"credential.status"}, set()),
    ("teardown_unknown_team_no_auth", {"credential.teardown"}, set()),
    ("first_status_409", {"provision.ready"}, NEED_READY),
    ("one_status_409", {"provision.ready"}, NEED_READY),
    ("status_503_for_one_call", {"provision.ready"}, NEED_READY),
    ("provision_401_body", {"credential.provision"}, set()),
    ("status_401_body", {"credential.status"}, set()),
    ("teardown_401_body", {"credential.teardown"}, set()),
    ("status_401_hint_header", {"credential.status"}, set()),
    ("provision_any_scheme", {"credential.provision"}, set()),
    ("status_bad_id_404", {"errors.status_team_id"}, set()),
    ("unknown_teardown_creates_target", {"teardown.idempotent"}, set()),
    ("summary_only_recent", {"status.summary"}, set()),
    ("summary_doubles_oldest", {"status.summary"}, set()),
    ("summary_non_uuid_entry", {"status.summary"}, set()),
    ("repeat_drops_summary_entry", {"provision.idempotent"}, set()),
    (
        "summary_503_after_teardown",
        {"status.summary"},
        {"teardown.removes", "teardown.isolates", "teardown.idempotent"},
    ),
    ("status_leaks_other_team", {"status.no_secrets"}, set()),
    ("tombstone_after_404", {"reprovision.after_teardown"}, set()),
    ("restore_200_ready", {"reprovision.after_teardown"}, set()),
    ("restore_204", {"reprovision.after_teardown"}, set()),
    ("restore_bad_state", {"reprovision.after_teardown"}, set()),
    ("provision_identity_auth", {"credential.provision"}, set()),
    ("status_identity_auth", {"credential.status"}, set()),
    ("teardown_identity_auth", {"credential.teardown"}, set()),
    ("status_401_hint_with_request_id", {"credential.status"}, set()),
    ("status_401_hint_reason", {"credential.status"}, set()),
    (
        "absent_409_after_teardown",
        {"status.unknown_team"},
        {
            "teardown.removes",
            "teardown.idempotent",
            "reprovision.after_teardown",
            "headers.identity_ignored",
        },
    ),
    (
        "absent_503_after_teardown",
        {"status.unknown_team"},
        {
            "teardown.removes",
            "teardown.idempotent",
            "reprovision.after_teardown",
            "headers.identity_ignored",
        },
    ),
    ("evicts_older_teams", {"status.summary"}, set()),
    ("drops_repeated_teams", {"status.summary"}, set()),
    ("summary_empties_after_teardown", {"status.summary"}, set()),
    ("forgets_all_teams_on_restore", {"status.summary"}, set()),
    ("summary_state_error_after_teardown", {"status.summary"}, set()),
    ("status_leaks_reward_on_repeat", {"status.no_secrets"}, set()),
    ("status_detail_string_after_restore", {"status.team"}, set()),
    ("absent_204_after_teardown", {"teardown.removes"}, set()),
    ("absent_200_error_after_teardown", {"teardown.removes"}, set()),
    ("removed_teams_come_back", {"teardown.removes"}, set()),
    ("teardown_only_latest_team", {"teardown.removes"}, set()),
    ("older_teams_turn_to_error", {"status.summary"}, set()),
    ("summary_forgets_repeated_teams", {"status.summary"}, set()),
    ("refused_teardown_removes_later", {"status.summary"}, set()),
    ("status_401_diagnostic_header", {"credential.status"}, set()),
    ("status_503_leaks_reward", {"status.no_secrets"}, set()),
    ("cut_status_leaks_reward", {"status.no_secrets"}, set()),
    ("accepts_null_public_key", {"errors.provision_payload"}, set()),
    ("accepts_wrong_type", {"errors.provision_payload"}, set()),
    ("accepts_wrong_direction", {"errors.provision_payload"}, set()),
    ("accepts_missing_consumer_slot", {"errors.provision_payload"}, set()),
    ("accepts_empty_consumer_value", {"errors.provision_payload"}, set()),
    ("accepts_bad_token_value", {"errors.provision_payload"}, set()),
    ("accepts_bad_second_slot", {"errors.provision_payload"}, set()),
    ("accepts_any_direction", {"errors.provision_payload"}, set()),
    ("accepts_bad_user_id", {"errors.provision_payload"}, set()),
    ("provision_200", {"provision.accepted"}, set()),
    ("provision_state_ready", {"provision.accepted"}, set()),
    ("provision_never_ready", {"provision.ready"}, NEED_READY),
    ("provision_error_state", {"provision.ready"}, NEED_READY),
    ("status_404_until_ready", {"provision.ready"}, set()),
    ("repeat_conflict", {"provision.idempotent"}, set()),
    ("repeat_duplicates", {"provision.idempotent"}, set()),
    ("repeat_state_changes", {"provision.idempotent"}, set()),
    ("repeat_breaks_team", {"provision.idempotent"}, set()),
    ("status_wrong_team_id", {"status.team"}, set()),
    ("status_detail_string", {"status.team"}, set()),
    ("unknown_team_200", {"status.unknown_team"}, set()),
    ("summary_state_wrong", {"status.summary"}, set()),
    ("summary_omits_team", {"status.summary"}, set()),
    ("summary_ghost_team", {"status.summary"}, set()),
    ("summary_stale_state", {"status.summary"}, set()),
    ("status_leaks_reward", {"status.no_secrets"}, set()),
    ("teardown_keeps_team", {"teardown.removes"}, set()),
    ("teardown_keeps_summary_entry", {"teardown.removes"}, set()),
    ("teardown_204", {"teardown.removes"}, set()),
    ("teardown_removes_all", {"teardown.isolates"}, set()),
    ("second_teardown_404", {"teardown.idempotent"}, set()),
    ("unknown_teardown_404", {"teardown.idempotent"}, set()),
    ("second_teardown_removes_others", {"teardown.idempotent"}, set()),
    ("unknown_teardown_removes_others", {"teardown.idempotent"}, set()),
    ("second_teardown_recreates", {"teardown.idempotent"}, set()),
    ("tombstone_after_teardown", {"reprovision.after_teardown"}, set()),
    ("bad_provision_422", {"errors.provision_payload"}, set()),
    ("bad_provision_500", {"errors.provision_payload"}, set()),
    ("accepts_missing_field", {"errors.provision_payload"}, set()),
    ("bad_teardown_422", {"errors.teardown_payload"}, set()),
    ("provision_trusts_header", {"headers.identity_ignored"}, set()),
    ("status_trusts_header", {"headers.identity_ignored"}, set()),
    ("status_header_fallback", {"headers.identity_ignored"}, set()),
    ("teardown_trusts_header", {"headers.identity_ignored"}, set()),
]
_SILENT = {"callback.once", "callback.second_team"}  # nothing to count without a delivery
CALLBACK_VIOLATIONS: list[tuple[str, set[str], set[str]]] = [
    ("callback_early", {"callback.not_before_solve"}, set()),
    ("callback_wrong_token", {"callback.delivery"}, _SILENT),
    ("callback_wrong_url", {"callback.delivery"}, _SILENT),
    ("callback_extra_field", {"callback.delivery"}, _SILENT),
    ("callback_never", {"callback.delivery"}, _SILENT),
    ("callback_not_json", {"callback.delivery"}, _SILENT),
    ("callback_broadcast", {"callback.delivery"}, set()),
    ("callback_every_player", {"callback.once"}, set()),
    ("callback_retries_after_ack", {"callback.once"}, set()),
    ("callback_global_latch", {"callback.second_team"}, set()),
    ("callback_reuses_first_team", {"callback.second_team"}, set()),
    ("callback_lost_first_win", {"callback.delivery"}, _SILENT),
    ("callback_resends_on_next_solve", {"callback.once"}, set()),
    ("callback_on_teardown", {"callback.not_before_solve"}, set()),
    ("callback_wrong_authority", {"callback.delivery"}, _SILENT),
    ("callback_repeats_second_team", {"callback.once"}, set()),
    ("callback_replays_first_later", {"callback.once"}, set()),
    ("callback_replays_second_later", {"callback.once"}, set()),
    ("accepts_half_keypair", {"errors.provision_payload"}, set()),
]


@pytest.mark.parametrize(
    ("violation", "failed", "blocked"), VIOLATIONS, ids=[v[0] for v in VIOLATIONS]
)
def test_a_violation_is_caught_by_the_check_that_names_it(
    violation: str, failed: set[str], blocked: set[str]
) -> None:
    results, _ = run(CRON, violation)
    assert outcomes(results) == expected(CRON, failed, blocked), explain(results)


@pytest.mark.parametrize(
    ("violation", "failed", "blocked"),
    CALLBACK_VIOLATIONS,
    ids=[v[0] for v in CALLBACK_VIOLATIONS],
)
def test_a_callback_violation_is_caught_by_the_check_that_names_it(
    violation: str, failed: set[str], blocked: set[str]
) -> None:
    results, _ = run(PUZZLE, violation)
    assert outcomes(results) == expected(PUZZLE, failed, blocked), explain(results)


# Violations that only show while a team is still provisioning: it has to stay so long enough.
SLOW_VIOLATIONS = [
    ("status_ready_team_no_auth", "credential.status"),
    ("provision_ready_team_no_auth", "credential.provision"),
    ("teardown_unready_team_no_auth", "credential.teardown"),
    ("repeat_status_409", "provision.idempotent"),
    ("overlapping_repeat_404", "provision.idempotent"),
    ("status_wrong_team_id_while_provisioning", "status.team"),
    ("status_detail_string_while_provisioning", "status.team"),
    ("status_leaks_reward_while_provisioning", "status.no_secrets"),
]


@pytest.mark.parametrize(
    ("violation", "failed"), SLOW_VIOLATIONS, ids=[v[0] for v in SLOW_VIOLATIONS]
)
def test_a_violation_tied_to_a_provisioning_state_is_caught(violation: str, failed: str) -> None:
    with FixtureMinigame(CRON, TOKEN, violation, ready_after=0.3) as game:
        results = run_checks(CRON, settings(game.url))
    assert outcomes(results) == expected(CRON, {failed}), explain(results)


def test_a_conforming_minigame_that_takes_a_while_to_provision_passes() -> None:
    with FixtureMinigame(CRON, TOKEN, ready_after=0.3) as game:
        results = run_checks(CRON, settings(game.url))
    assert outcomes(results) == expected(CRON), explain(results)


def test_a_permanent_refusal_ends_the_wait_for_that_team() -> None:
    _, game = run(CRON, "one_status_409")
    polls = [
        target
        for method, target, _, authorization in game.requests
        if method == "GET" and "team_id=" in target and authorization == f"Bearer {TOKEN}"
    ]
    assert polls.count(polls[0]) == 1


@pytest.mark.parametrize(
    ("manifest", "violation"),
    [
        (CRON, "state_echoes_token"),
        (CRON, "state_echoes_reward"),
        (PUZZLE, "state_echoes_callback_token"),
    ],
    ids=["management-token", "reward", "callback-token"],
)
def test_no_message_carries_a_secret_the_game_sent_back(
    manifest: dict[str, Any], violation: str
) -> None:
    results, game = run(manifest, violation)
    secrets_sent = {TOKEN}
    for attempts in valid_bodies(game).values():
        data = attempts[0][1]
        secrets_sent |= {e["value"] for e in data["rewards"].values() if e["type"] == "token"}
        if "callback" in data:
            secrets_sent.add(data["callback"]["token"])
    printed = explain(results)
    assert any(r.outcome is Outcome.FAIL for r in results)
    assert not [secret for secret in secrets_sent if secret in printed]


def test_every_check_has_a_violation_that_fails_it() -> None:
    covered = set[str]().union(*(failed for _, failed, _ in VIOLATIONS + CALLBACK_VIOLATIONS))
    assert covered == set(FLAG_CHECKS + CALLBACK_CHECKS)


# --- what the framework mock sends (§4.3, §5.3, §6) ---------------------------


def valid_bodies(game: FixtureMinigame) -> dict[str, list[tuple[bytes, dict[str, Any]]]]:
    """Every well-formed provision body the game received, by team."""
    by_team: dict[str, list[tuple[bytes, dict[str, Any]]]] = {}
    for method, target, body, authorization in game.requests:
        if method != "POST" or target != "/internal/provision":
            continue
        if authorization != f"Bearer {TOKEN}":
            continue  # a credential probe repeats a body too, and is no retry
        try:
            data = json.loads(body)
        except ValueError:
            continue
        if game.valid_provision(data if isinstance(data, dict) else None):
            by_team.setdefault(data["team_id"], []).append((body, data))
    return by_team


def public_of(private_key: str) -> str:
    key = serialization.load_ssh_private_key(private_key.encode(), password=None)
    return (
        key.public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )


def test_a_consumer_is_sent_public_material_and_no_names_by_default() -> None:
    _, game = run(CRON)
    bodies = valid_bodies(game)
    assert len(bodies) > 1
    public_keys: set[str] = set()
    tokens: set[str] = set()
    handles: list[str] = []
    for attempts in bodies.values():
        assert len({body for body, _ in attempts}) == 1, "a team's body changed between calls"
        data = attempts[0][1]
        assert set(data) == {"team_id", "team_handle", "players", "rewards"}
        assert len(data["players"]) == 2
        for player in data["players"]:
            assert set(player) == {"user_id", "handle"}
        handles += [data["team_handle"]] + [p["handle"] for p in data["players"]]
        keypair = data["rewards"]["player_ssh_keypair"]
        assert keypair["direction"] == "consumes"
        assert set(keypair["value"]) == {"public_key"}
        assert re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+", keypair["value"]["public_key"])
        flag = data["rewards"]["cron_flag_token"]
        assert flag["direction"] == "produces"
        assert re.fullmatch(r"[A-Z2-7]{32}", flag["value"])
        public_keys.add(keypair["value"]["public_key"])
        tokens.add(flag["value"])
    assert len(public_keys) == len(tokens) == len(bodies)
    assert len(handles) == len(set(handles))
    assert all(re.fullmatch(r"[a-z][a-z0-9-]{1,27}", handle) for handle in handles)


def test_a_producer_is_sent_the_loot_and_a_callback_game_its_callback() -> None:
    _, game = run(PUZZLE)
    bodies = valid_bodies(game)
    assert len(bodies) > 1
    callback_tokens: set[str] = set()
    callback_urls: set[str] = set()
    for team_id, attempts in bodies.items():
        data = attempts[0][1]
        loot = data["rewards"]["player_ssh_keypair"]["value"]
        assert set(loot) == {"private_key", "public_key"}
        assert loot["private_key"].startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n")
        assert loot["private_key"].endswith("-----END OPENSSH PRIVATE KEY-----\n")
        assert loot["public_key"] == public_of(loot["private_key"])
        callback = data["callback"]
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+/api/v1/callback/solved", callback["url"])
        claims = json.loads(base64.urlsafe_b64decode(callback["token"].split(".")[1] + "=="))
        assert set(claims) == {"event_id", "team_id", "challenge_id", "minigame_id", "jti", "exp"}
        assert claims["team_id"] == team_id
        assert claims["minigame_id"] == "slide-puzzle"
        callback_tokens.add(callback["token"])
        callback_urls.add(callback["url"])
    assert len(callback_tokens) == len(bodies)
    assert len(callback_urls) == 1  # the contract's one route, whoever the team is


def test_only_the_selected_produces_slots_are_wired() -> None:
    _, game = run(PUZZLE, produces=["player_ssh_keypair"])
    bodies = valid_bodies(game)
    assert bodies
    for attempts in bodies.values():
        assert set(attempts[0][1]["rewards"]) == {"player_ssh_keypair"}


def test_names_are_sent_to_a_game_that_declares_them() -> None:
    _, game = run(CRON | {"provision_identity": "names"})
    data = next(iter(valid_bodies(game).values()))[0][1]
    assert data["team_name"]
    for player in data["players"]:
        assert player["username"]
        assert player["display_name"]


# --- retry semantics (§4.6) ----------------------------------------------------


def test_a_transient_failure_is_retried_with_the_identical_body() -> None:
    _, game = run(CRON, "flaky_503")
    repeated = [attempts for attempts in valid_bodies(game).values() if len(attempts) > 1]
    assert repeated
    assert all(len({body for body, _ in attempts}) == 1 for attempts in repeated)


def test_a_permanent_refusal_is_not_retried() -> None:
    results, game = run(CRON, "provision_conflict")
    assert outcomes(results)["provision.accepted"] is Outcome.FAIL, explain(results)
    refused = [
        body
        for _, target, body, authorization in game.requests
        if target == "/internal/provision"
        and authorization == f"Bearer {TOKEN}"
        and game.valid_provision(json.loads(body) if body.startswith(b'{"') else None)
    ]
    assert refused
    assert len(refused) == len(set(refused))


def test_exhausted_retries_fail_naming_the_last_answer() -> None:
    results, _ = run(CRON, "teardown_always_503")
    removes = next(r for r in results if r.name == "teardown.removes")
    assert removes.outcome is Outcome.FAIL, explain(results)
    assert "503 after 4 attempts" in removes.detail


def test_retries_back_off_exponentially() -> None:
    with FixtureMinigame(CRON, TOKEN, "teardown_always_503") as game:
        client = Client(game.url, timeout=1.0, retry_delay=0.05)
        client.call(
            "POST",
            "/internal/teardown",
            b'{"team_id": "9e0d3f1a-0000-4000-8000-000000000000"}',
            {"Authorization": f"Bearer {TOKEN}"},
        )
        gaps = [b - a for a, b in zip(game.arrivals, game.arrivals[1:], strict=False)]
    assert len(game.arrivals) == 4
    for gap, delay in zip(gaps, (0.05, 0.1, 0.2), strict=True):
        assert delay <= gap < delay * 1.9 + 0.03


def test_an_unreachable_instance_fails_health_and_blocks_the_rest() -> None:
    with FixtureMinigame(CRON, TOKEN) as game:
        url = game.url
    results = run_checks(CRON, settings(url, startup_timeout=0.3))
    rest = set(FLAG_CHECKS) - {"health"}
    assert outcomes(results) == expected(CRON, {"health"}, rest), explain(results)


def test_a_minigame_that_is_still_booting_is_waited_for() -> None:
    class Booting(FixtureMinigame):
        probes = 0

        def health(self, headers: dict[str, str]) -> tuple[int, Any]:
            self.probes += 1
            return (503, None) if self.probes < 4 else super().health(headers)

    with Booting(CRON, TOKEN) as game:
        results = run_checks(CRON, settings(game.url))
    assert game.probes >= 4
    assert outcomes(results) == expected(CRON), explain(results)


def test_a_solve_that_cannot_be_driven_fails_delivery() -> None:
    def solve(team: Team, player: Player) -> None:
        raise SolveFailed("solve command exited 3")

    with FixtureMinigame(PUZZLE, TOKEN) as game:
        results = run_checks(PUZZLE, settings(game.url), solve=solve)
    assert outcomes(results) == expected(PUZZLE, {"callback.delivery"}, _SILENT), explain(results)


@pytest.mark.parametrize(
    ("failing_call", "failed"),
    [(2, "callback.once"), (3, "callback.second_team")],
    ids=["second-player", "second-team"],
)
def test_a_later_solve_that_cannot_be_driven_fails_its_own_check(
    failing_call: int, failed: str
) -> None:
    with FixtureMinigame(PUZZLE, TOKEN) as game:
        drive = solve_over_http(game)
        calls: list[Player] = []

        def solve(team: Team, player: Player) -> None:
            calls.append(player)
            if len(calls) == failing_call:
                raise SolveFailed("solve command exited 3")
            drive(team, player)

        results = run_checks(PUZZLE, settings(game.url), solve=solve)
    assert outcomes(results) == expected(PUZZLE, {failed}), explain(results)


def test_a_callback_game_that_never_gets_ready_blocks_the_callback_checks() -> None:
    results, _ = run(PUZZLE, "provision_never_ready")
    blocked = NEED_READY | set(CALLBACK_CHECKS)
    assert outcomes(results) == expected(PUZZLE, {"provision.ready"}, blocked), explain(results)


def test_an_instance_that_never_gets_ready_is_waited_for_once_not_by_every_check() -> None:
    with FixtureMinigame(CRON, TOKEN, "provision_never_ready") as game:
        started = time.monotonic()
        run_checks(CRON, settings(game.url))
        elapsed = time.monotonic() - started
    # One probe and `provision.ready` itself each wait out the 0.6 s ready timeout.
    assert elapsed < 4 * 0.6


def test_a_callback_game_without_a_solver_is_refused() -> None:
    with pytest.raises(ValueError, match="solve"):
        run_checks(PUZZLE, settings("http://127.0.0.1:9"))

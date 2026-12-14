"""The `gameframework-contract-check` command: what a minigame repo's CI runs."""

import copy
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from fixture_minigame import FixtureMinigame
from gameframework_sdk.contract_tests.cli import main

TESTS = Path(__file__).parent
FIXTURES = TESTS / "fixtures"
TOKEN = "0b7e4a19c2d8f563" * 4
CRON_PATH = FIXTURES / "minigame_valid.yaml"
PUZZLE_PATH = FIXTURES / "minigame_slide_puzzle.yaml"
CRON: dict[str, Any] = yaml.safe_load(CRON_PATH.read_text())
PUZZLE: dict[str, Any] = yaml.safe_load(PUZZLE_PATH.read_text())
SOLVE = shlex.join([sys.executable, str(TESTS / "solve_fixture.py")])
FAST = [
    "--startup-timeout=2",
    "--ready-timeout=0.6",
    "--request-timeout=0.5",
    "--retry-delay=0.01",
    "--callback-timeout=2",
    "--quiet-window=0.3",
]


def token_file(tmp_path: Path, content: str = TOKEN + "\n") -> Path:
    path = tmp_path / "token"
    path.write_text(content)
    return path


def arguments(
    tmp_path: Path, url: str, manifest: Path = CRON_PATH, *extra: str, token: str = TOKEN + "\n"
) -> list[str]:
    return [
        "--manifest",
        str(manifest),
        "--base-url",
        url,
        "--token-file",
        str(token_file(tmp_path, token)),
        *FAST,
        *extra,
    ]


def test_a_conforming_minigame_exits_zero_and_lists_every_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with FixtureMinigame(CRON, TOKEN) as game:
        code = main(arguments(tmp_path, game.url))
    out = capsys.readouterr().out
    assert code == 0, out
    assert "PASS    health" in out
    assert "19 passed, 0 failed, 0 blocked" in out


def test_a_violation_exits_one_and_names_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with FixtureMinigame(CRON, TOKEN, "health_extra_field") as game:
        code = main(arguments(tmp_path, game.url))
    out = capsys.readouterr().out
    assert code == 1, out
    assert "FAIL    health:" in out
    assert TOKEN not in out


def test_the_solve_command_drives_a_callback_game(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with FixtureMinigame(PUZZLE, TOKEN) as game:
        code = main(arguments(tmp_path, game.url, PUZZLE_PATH, "--solve-command", SOLVE))
    out = capsys.readouterr().out
    assert code == 0, out
    assert "23 passed, 0 failed, 0 blocked" in out


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        (shlex.join([sys.executable, "-c", "raise SystemExit(7)"]), "exited 7"),
        ("/nonexistent/solve", "could not be run"),
        (shlex.join([sys.executable, "-c", "import time; time.sleep(5)"]), "timed out"),
    ],
    ids=["non-zero", "missing", "hanging"],
)
def test_a_failing_solve_command_fails_delivery(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str, reason: str
) -> None:
    with FixtureMinigame(PUZZLE, TOKEN) as game:
        argv = arguments(tmp_path, game.url, PUZZLE_PATH, "--solve-command", command)
        code = main([*argv, "--solve-timeout=1"])
    out = capsys.readouterr().out
    assert code == 1, out
    assert "FAIL    callback.delivery: " in out
    assert reason in out


@pytest.mark.parametrize("status", [0, 3], ids=["solved", "failed"])
def test_nothing_the_solve_command_prints_reaches_the_log(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], status: int
) -> None:
    chatty = (
        "import runpy, sys\n"
        "print('LOOT-ON-STDOUT', flush=True)\n"
        "print('LOOT-ON-STDERR', file=sys.stderr, flush=True)\n"
        f"runpy.run_path({str(TESTS / 'solve_fixture.py')!r})\n"
        f"sys.exit({status})"
    )
    command = shlex.join([sys.executable, "-c", chatty])
    with FixtureMinigame(PUZZLE, TOKEN) as game:
        code = main(arguments(tmp_path, game.url, PUZZLE_PATH, "--solve-command", command))
    out, err = capfd.readouterr()
    assert code == (1 if status else 0), out
    assert "LOOT-ON" not in out + err


def test_a_blank_solve_command_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = arguments(tmp_path, URL, PUZZLE_PATH, "--solve-command", "  ")
    assert "--solve-command" in usage_error(argv, capsys)


def test_produces_selects_the_wired_slots(tmp_path: Path) -> None:
    with FixtureMinigame(PUZZLE, TOKEN) as game:
        argv = arguments(tmp_path, game.url, PUZZLE_PATH, "--solve-command", SOLVE)
        assert main([*argv, "--produces", "player_ssh_keypair"]) == 0
    provisions = [body for _, target, body, _ in game.requests if target == "/internal/provision"]
    assert any(b"player_ssh_keypair" in body for body in provisions)
    assert not any(b"slide_puzzle_solution_flag" in body for body in provisions)


def variant(tmp_path: Path, manifest: dict[str, Any]) -> Path:
    path = tmp_path / "minigame.yaml"
    path.write_text(yaml.safe_dump(manifest))
    return path


def usage_error(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as exit_:
        main(argv)
    assert exit_.value.code == 2
    return capsys.readouterr().err


URL = "http://127.0.0.1:9"


def test_a_callback_game_needs_a_solve_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "--solve-command" in usage_error(arguments(tmp_path, URL, PUZZLE_PATH), capsys)


@pytest.mark.parametrize("reward_type", ["password", "ssl_cert"])
def test_an_unsupported_reward_type_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reward_type: str
) -> None:
    manifest = copy.deepcopy(CRON)
    manifest["rewards"]["consumes"][0]["type"] = reward_type
    argv = arguments(tmp_path, URL, variant(tmp_path, manifest))
    assert reward_type in usage_error(argv, capsys)


def test_an_invalid_manifest_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest = {k: v for k, v in CRON.items() if k != "resources"}
    argv = arguments(tmp_path, URL, variant(tmp_path, manifest))
    assert "resources" in usage_error(argv, capsys)


@pytest.mark.parametrize(
    ("content", "message"),
    [("[1, 2]", "mapping"), ("key: [unclosed", "YAML")],
    ids=["not-a-mapping", "not-yaml"],
)
def test_an_unreadable_manifest_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str, message: str
) -> None:
    path = tmp_path / "broken.yaml"
    path.write_text(content)
    assert message in usage_error(arguments(tmp_path, URL, path), capsys)


@pytest.mark.parametrize(
    ("produces", "message"),
    [(["nope"], "nope"), ([], "cron_flag_token")],
    ids=["undeclared-slot", "flag-slot-left-out"],
)
def test_a_wiring_no_event_could_have_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    produces: list[str],
    message: str,
) -> None:
    argv = arguments(tmp_path, URL, CRON_PATH, "--produces", *produces)
    assert message in usage_error(argv, capsys)


@pytest.mark.parametrize("url", ["https://127.0.0.1:9", "127.0.0.1:9", "http://h:9/prefix"])
def test_only_a_plain_http_origin_is_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], url: str
) -> None:
    assert "--base-url" in usage_error(arguments(tmp_path, url), capsys)


@pytest.mark.parametrize(
    "url",
    [
        "https://ci:SUPERSECRET@game",
        "http://ci:SUPERSECRET@game:8000",
        "http://game:SUPERSECRET",
        "http://game:8000?key=SUPERSECRET",
        "http://game:8000#SUPERSECRET",
    ],
    ids=["https-with-password", "http-with-password", "not-a-port", "query", "fragment"],
)
def test_a_rejected_base_url_is_not_repeated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], url: str
) -> None:
    error = usage_error(arguments(tmp_path, url), capsys)
    assert "plain http://host[:port] origin" in error
    assert "SUPERSECRET" not in error


@pytest.mark.parametrize(
    "extra",
    [
        ["--token", "SUPERSECRET"],
        ["--base-uri=http://ci:SUPERSECRET@game"],
        ["--token", "-SUPERSECRET"],
        ["-pSUPERSECRET"],
    ],
    ids=["separate", "attached", "value-starting-with-a-dash", "short-option"],
)
def test_an_unrecognized_argument_is_refused_without_repeating_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    error = usage_error([*arguments(tmp_path, URL), *extra], capsys)
    assert "unrecognized arguments" in error
    assert "SUPERSECRET" not in error


@pytest.mark.parametrize("token", ["", "\n", "two words\n", "bad\tchar", "ümlaut"])
def test_a_token_that_cannot_go_in_a_header_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], token: str
) -> None:
    assert "token" in usage_error(arguments(tmp_path, URL, token=token), capsys)


def test_a_missing_manifest_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = arguments(tmp_path, URL, tmp_path / "nowhere.yaml")
    assert "nowhere.yaml" in usage_error(argv, capsys)


def test_a_missing_token_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = arguments(tmp_path, URL)
    argv[argv.index("--token-file") + 1] = str(tmp_path / "absent")
    assert "absent" in usage_error(argv, capsys)


def test_a_wildcard_bind_needs_an_address_to_advertise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = arguments(tmp_path, URL, PUZZLE_PATH, "--solve-command", SOLVE)
    err = usage_error([*argv, "--callback-bind", "0.0.0.0"], capsys)
    assert "--callback-host" in err


def test_a_taken_callback_port_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with FixtureMinigame(PUZZLE, TOKEN) as game:
        port = str(game.server.server_address[1])
        argv = arguments(tmp_path, game.url, PUZZLE_PATH, "--solve-command", SOLVE)
        assert "callback" in usage_error([*argv, "--callback-port", port], capsys)

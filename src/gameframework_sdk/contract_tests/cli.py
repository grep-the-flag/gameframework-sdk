"""`gameframework-contract-check`: what a minigame repo's CI runs against its own container.

Exit code 0 means every check passed, 1 that one failed or could not be judged, 2 that the run
could not start.
"""

import argparse
import os
import shlex
import subprocess
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import yaml

from gameframework_sdk.contract_tests.checks import (
    Outcome,
    Settings,
    Solve,
    SolveFailed,
    run_checks,
)
from gameframework_sdk.contract_tests.framework import Player, Team
from gameframework_sdk.validation import validate_minigame

_WILDCARDS = ("0.0.0.0", "::", "")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gameframework-contract-check",
        description="Check a running minigame against the HTTP contract of sdk-contract-v1.md.",
        allow_abbrev=False,
    )
    add = parser.add_argument
    add("--manifest", required=True, type=Path, help="the minigame.yaml of the game under test")
    add("--base-url", required=True, help="http://host:port of the game's http.port")
    add(
        "--token-file",
        required=True,
        type=Path,
        help="a readable copy of the management token mounted into the container",
    )
    add(
        "--produces",
        nargs="*",
        metavar="NAME",
        help="the produces slots the pretended event wires (default: all of them)",
    )
    add(
        "--solve-command",
        help="run once per solve with GF_BASE_URL, GF_TEAM_ID, GF_TEAM_HANDLE, GF_USER_ID and "
        "GF_PLAYER_HANDLE set, its output discarded; required for solve_mode callback",
    )
    add("--callback-bind", default="127.0.0.1", help="address the callback listener binds")
    add("--callback-port", default=0, type=int, help="its port (default: any free one)")
    add("--callback-host", default="", help="host name the game is told to call back to")
    add("--startup-timeout", default=Settings.startup_timeout, type=float)
    add("--ready-timeout", default=Settings.ready_timeout, type=float)
    add("--request-timeout", default=Settings.request_timeout, type=float)
    add("--retry-delay", default=Settings.retry_delay, type=float, help="first backoff step")
    add("--callback-timeout", default=Settings.callback_timeout, type=float)
    add("--quiet-window", default=Settings.quiet_window, type=float)
    add("--solve-timeout", default=60.0, type=float)
    return parser


def _manifest(path: Path) -> dict[str, Any]:
    try:
        parsed: object = yaml.safe_load(path.read_text())
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"--manifest {path}: {error}") from error
    except yaml.YAMLError as error:
        raise ValueError(f"--manifest {path} is not YAML: {error}") from error
    if not isinstance(parsed, dict):
        raise ValueError(f"--manifest {path} is not a YAML mapping")
    manifest = cast("dict[str, Any]", parsed)
    if errors := validate_minigame(manifest):
        raise ValueError(f"--manifest {path} is not a valid minigame.yaml: {'; '.join(errors)}")
    return manifest


def _token(path: Path) -> str:
    try:
        # Trailing whitespace is stripped, as the SDK template does with its own copy (§4.1).
        token = path.read_text().rstrip()
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"--token-file {path}: {error}") from error
    if not (token and token.isascii() and token.isprintable() and " " not in token):
        raise ValueError(f"--token-file {path} holds no token that can go in a header")
    return token


def _solver(command: str, base_url: str, timeout: float) -> Solve:
    argv = shlex.split(command)
    if not argv:
        raise ValueError("--solve-command is blank")

    def solve(team: Team, player: Player) -> None:
        environment = os.environ | {
            "GF_BASE_URL": base_url,
            "GF_TEAM_ID": team.team_id,
            "GF_TEAM_HANDLE": team.team_handle,
            "GF_USER_ID": player.user_id,
            "GF_PLAYER_HANDLE": player.handle,
        }
        try:
            # A winning answer can carry the loot, so nothing the command says reaches the log.
            finished = subprocess.run(
                argv,
                env=environment,
                timeout=timeout,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as error:
            raise SolveFailed(f"the solve command timed out after {timeout:g} s") from error
        except OSError as error:
            raise SolveFailed(f"the solve command could not be run: {error}") from error
        if finished.returncode:
            raise SolveFailed(f"the solve command exited {finished.returncode}")

    return solve


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        # Names only: a value may be a password that was meant for somewhere else.
        named = " ".join(a.split("=", 1)[0] for a in unknown if a.startswith("-"))
        parser.error(f"unrecognized arguments: {named or '(values not shown)'}")
    if args.callback_bind in _WILDCARDS and not args.callback_host:
        parser.error("--callback-host is needed: a wildcard --callback-bind cannot be called")
    try:
        settings = Settings(
            base_url=args.base_url.rstrip("/"),
            token=_token(args.token_file),
            startup_timeout=args.startup_timeout,
            ready_timeout=args.ready_timeout,
            request_timeout=args.request_timeout,
            retry_delay=args.retry_delay,
            callback_timeout=args.callback_timeout,
            quiet_window=args.quiet_window,
            callback_bind=args.callback_bind,
            callback_port=args.callback_port,
            callback_host=args.callback_host,
        )
        solve = (
            _solver(args.solve_command, settings.base_url, args.solve_timeout)
            if args.solve_command is not None
            else None
        )
        results = run_checks(
            _manifest(args.manifest), settings, produces=args.produces, solve=solve
        )
    except ValueError as error:
        parser.error(str(error))

    for result in results:
        detail = f": {result.detail}" if result.detail else ""
        print(f"{result.outcome:<7} {result.name}{detail}")
    counts = Counter(result.outcome for result in results)
    print(
        f"{counts[Outcome.PASS]} passed, {counts[Outcome.FAIL]} failed, "
        f"{counts[Outcome.BLOCKED]} blocked"
    )
    return 0 if counts[Outcome.PASS] == len(results) else 1

"""A small in-process minigame for the contract harness's own tests.

With no violation named it follows sdk-contract-v1.md §4 and §5. Each violation is one named switch
that breaks one rule. Some switches are behaviour the contract allows instead: `flaky_*` (one of
them cuts an answer off half way, others bury a `503` in nested JSON), `summary_uppercase_ids`,
`request_id_401`, `bearer_challenge_401`, `worker_header_401`, `distinct_404_bodies`,
`callback_chunked`, `callback_escaped_token`, `callback_expects_continue` and
`validates_callback_route`.
"""

import hmac
import json
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

GHOST_TEAM = "00000000-0000-4000-8000-000000000000"
REWARD_TYPES = {"ssh_keypair", "password", "token", "ssl_cert"}


class Drop(Exception):
    """Close the connection without answering."""


def _is_uuid(value: object) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return isinstance(value, str)


def _object(body: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class FixtureMinigame:
    def __init__(
        self,
        manifest: dict[str, Any],
        token: str,
        *violations: str,
        ready_after: float = 0.03,
        slow: float = 0.8,
    ) -> None:
        self.manifest = manifest
        self.token = token
        self.broken = set(violations)
        self.ready_after = ready_after
        self.slow = slow
        self.teams: dict[str, dict[str, Any]] = {}
        self.removed: dict[str, dict[str, Any]] = {}
        self.stale: list[str] = []
        self.reported: list[str] = []
        self.lost = False
        self.once: set[str] = set()
        self.gone: set[str] = set()
        self.failures_left = 4
        self.refusals = 0
        self.doomed: set[str] = set()
        self.healths = 0
        self.faulted: set[tuple[str, str, bytes]] = set()
        self.requests: list[tuple[str, str, bytes, str | None]] = []
        self.arrivals: list[float] = []
        self.lock = threading.RLock()

        game = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self._serve("GET")

            def do_POST(self) -> None:
                self._serve("POST")

            def _serve(self, method: str) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                headers = dict(self.headers.items())
                try:
                    status, payload, *extra = game.handle(method, self.path, headers, body)
                except Drop:
                    self.close_connection = True
                    return
                if isinstance(payload, bytes):
                    data = payload
                else:
                    data = b"" if payload is None else json.dumps(payload).encode()
                try:
                    more = dict(extra[0]) if extra else {}
                    self.send_response(status, more.pop(":reason", None))
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    cut = more.pop(":cut", None)
                    for name, value in more.items():
                        self.send_header(name, value)
                    self.end_headers()
                    if cut:
                        kept = len(data) - 1 if cut == "last-byte" else len(data) // 2
                        data, self.close_connection = data[:kept], True
                    self.wfile.write(data)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> Self:
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def callback_game(self) -> bool:
        return self.manifest.get("solve_mode") == "callback"

    def first_time(self, key: str) -> bool:
        with self.lock:
            if key in self.once:
                return False
            self.once.add(key)
        return True

    def handle(
        self, method: str, target: str, headers: dict[str, str], body: bytes
    ) -> tuple[Any, ...]:
        url = urlsplit(target)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        with self.lock:
            self.arrivals.append(time.monotonic())
            self.requests.append((method, target, body, headers.get("Authorization")))
        if (method, url.path) == ("POST", "/solve"):
            return self.solve(headers)
        if (method, url.path) == ("GET", "/internal/health"):
            with self.lock:
                self.healths += 1
                second = self.healths == 2  # the first one only asks whether the game is up
            if "flaky_cut_health" in self.broken and second:
                return 200, b'{"status": "ok"}\n', {":cut": "last-byte"}
            return self.health(headers)
        endpoint = url.path.removeprefix("/internal/")
        if (method, endpoint) not in {
            ("POST", "provision"),
            ("GET", "status"),
            ("POST", "teardown"),
        }:
            return 404, None
        authorization = headers.get("Authorization")
        call = (method, target, body)
        if not (
            self.authorized(endpoint, authorization)
            or self.identified(endpoint, headers)
            or self.open_path(endpoint, query, body)
        ):
            if f"{endpoint}_acts_before_auth" in self.broken:
                self.dispatch(endpoint, call, query, headers)
            if endpoint == "teardown" and "refused_teardown_removes_later" in self.broken:
                named = (_object(body) or {}).get("team_id")
                if isinstance(named, str):
                    self.doomed.add(named)
            return (401, *self.refusal(endpoint, authorization))
        answer = self.dispatch(endpoint, call, query, headers)
        if "flaky_cut" in self.broken and self.first_time(f"cut {call}"):
            return (*answer[:2], {":cut": "yes"})
        return answer

    def dispatch(
        self,
        endpoint: str,
        call: tuple[str, str, bytes],
        query: dict[str, str],
        headers: dict[str, str],
    ) -> tuple[Any, ...]:
        hint = headers.get("X-Team-Id")
        if endpoint == "provision":
            return self.provision(call, hint)
        if endpoint == "teardown":
            return self.teardown(call, hint)
        return self.status(call, query.get("team_id"), hint)

    def authorized(self, endpoint: str, value: str | None) -> bool:
        if f"{endpoint}_no_auth" in self.broken:
            return True
        if f"{endpoint}_prefix_token" in self.broken and value and value.startswith("Bearer "):
            if len(value) > 7 and self.token.startswith(value[7:]):
                return True
        if f"{endpoint}_any_scheme" in self.broken and value and " " in value:
            if value.split(" ", 1)[1] == self.token:
                return True
        return value is not None and hmac.compare_digest(
            value.encode(), f"Bearer {self.token}".encode()
        )

    def identified(self, endpoint: str, headers: dict[str, str]) -> bool:
        """Middleware that takes a player identity for a management credential."""
        named = "X-Team-Id" in headers or "X-User-Id" in headers
        return named and f"{endpoint}_identity_auth" in self.broken

    def open_path(self, endpoint: str, query: dict[str, str], body: bytes) -> bool:
        """A handler that only authenticates on some of its paths."""
        asked = query.get("team_id") or (_object(body) or {}).get("team_id")
        record = self.teams.get(asked) if isinstance(asked, str) else None
        if record is not None:
            ready = self.state_of(record) == "ready"
            if f"{endpoint}_ready_team_no_auth" in self.broken and ready:
                return True
            if f"{endpoint}_unready_team_no_auth" in self.broken and not ready:
                return True
        if "status_known_team_no_auth" in self.broken and endpoint == "status":
            return query.get("team_id") in self.teams
        named = (_object(body) or {}).get("team_id")
        if "provision_known_team_no_auth" in self.broken and endpoint == "provision":
            return named in self.teams
        if "teardown_unknown_team_no_auth" in self.broken and endpoint == "teardown":
            return _is_uuid(named) and named not in self.teams
        return False

    def refusal(self, endpoint: str, value: str | None) -> tuple[Any, dict[str, str]]:
        """Body and extra headers of a `401`."""
        headers: dict[str, str] = {}
        payload: dict[str, Any] | None = None
        if "request_id_401" in self.broken:
            headers["X-Request-ID"] = str(uuid.uuid4())
        if "bearer_challenge_401" in self.broken:
            headers["WWW-Authenticate"] = "Bearer"
        if "worker_header_401" in self.broken:
            with self.lock:
                self.refusals += 1
                headers["X-Worker"] = str((self.refusals - 1) // 2 % 2)  # two in a row each
        if f"{endpoint}_401_hint_with_request_id" in self.broken:
            hint = "" if value is None else ' error="invalid_token",'
            headers["WWW-Authenticate"] = f'Bearer{hint} request="{uuid.uuid4()}"'
        if f"{endpoint}_401_diagnostic_header" in self.broken:
            if value and value.startswith("Bearer ") and len(value[7:]) < len(self.token):
                headers["X-Auth-Error"] = f"token too short, reference {uuid.uuid4()}"
        if f"{endpoint}_401_hint_reason" in self.broken:
            headers[":reason"] = "Missing Credential" if value is None else "Invalid Credential"
        if f"{endpoint}_401_hint_header" in self.broken:
            hint = "Bearer" if value is None else 'Bearer error="invalid_token"'
            headers["WWW-Authenticate"] = hint
        if f"{endpoint}_401_body" in self.broken:
            payload = {"error": "unauthorized"}
        if f"{endpoint}_401_diagnostics" in self.broken and value and value.startswith("Bearer "):
            if len(value[7:]) < len(self.token):
                payload = {"error": "token too short"}
        if f"{endpoint}_401_echoes_token" in self.broken:
            payload = {"error": f"bad credential {value}"}
        return payload, headers

    def health(self, headers: dict[str, str]) -> tuple[int, Any]:
        value = headers.get("Authorization")
        if "health_needs_token" in self.broken and value != f"Bearer {self.token}":
            return 401, None
        if "health_401_wrong_token" in self.broken and value not in (None, f"Bearer {self.token}"):
            return 401, None
        if "health_extra_field" in self.broken:
            return 200, {"status": "ok", "version": "1.0.0"}
        return 200, {"status": "ok"}

    def fault(self, call: tuple[str, str, bytes]) -> int | None:
        """The first attempt of a call fails the way the `flaky_*` switch says."""
        with self.lock:
            if call in self.faulted:
                return None
            self.faulted.add(call)
        if "flaky_503" in self.broken:
            return 503
        if "flaky_drop" in self.broken:
            raise Drop
        if "flaky_timeout" in self.broken and call[1] == "/internal/provision":
            time.sleep(self.slow)
            raise Drop
        return None

    def valid_provision(self, data: dict[str, Any] | None) -> bool:
        if data is None or not _is_uuid(data.get("team_id")):
            return False
        if "team_handle" not in data and "accepts_missing_field" not in self.broken:
            return False
        players = data.get("players")
        rewards = data.get("rewards")
        if not isinstance(players, list) or not isinstance(rewards, dict):
            return False
        if not all(isinstance(p, dict) and {"user_id", "handle"} <= p.keys() for p in players):
            return False
        if "accepts_bad_user_id" not in self.broken:
            if not all(_is_uuid(p["user_id"]) for p in players):
                return False
        consumed = [slot["name"] for slot in self.manifest.get("rewards", {}).get("consumes", [])]
        if "accepts_missing_consumer_slot" not in self.broken:
            if any(name not in rewards for name in consumed):
                return False
        entries = list(rewards.items())
        if "accepts_bad_second_slot" in self.broken:
            entries = entries[:1]
        if not all(self.valid_reward(name, entry) for name, entry in entries):
            return False
        if not self.callback_game:
            return True
        callback = data.get("callback")
        if not (isinstance(callback, dict) and {"url", "token"} <= callback.keys()):
            return False
        if "validates_callback_route" in self.broken:
            return urlsplit(callback["url"]).path == "/api/v1/callback/solved"
        return True

    def slot(self, name: str) -> tuple[str, str] | None:
        """Type and direction the manifest declares for a slot."""
        for direction, slots in self.manifest.get("rewards", {}).items():
            for declared in slots:
                if declared["name"] == name:
                    return declared["type"], direction
        return None

    def valid_reward(self, name: str, entry: Any) -> bool:
        if not isinstance(entry, dict) or not {"type", "direction", "value"} <= entry.keys():
            return False
        kind, direction, value = entry["type"], entry["direction"], entry["value"]
        if kind not in REWARD_TYPES:
            return False
        if direction not in ("produces", "consumes"):
            if "accepts_any_direction" not in self.broken:
                return False
        elif (declared := self.slot(name)) is not None:
            if kind != declared[0] and "accepts_wrong_type" not in self.broken:
                return False
            if direction != declared[1] and "accepts_wrong_direction" not in self.broken:
                return False
        if kind == "token":
            return isinstance(value, str) or "accepts_bad_token_value" in self.broken
        if kind != "ssh_keypair":
            return True
        if not isinstance(value, dict):
            return False
        wanted = {"public_key"}
        if direction == "produces" and "accepts_half_keypair" not in self.broken:
            wanted.add("private_key")
        if direction == "consumes" and "accepts_empty_consumer_value" in self.broken:
            wanted = set()
        if "accepts_null_public_key" in self.broken:
            return wanted <= value.keys()
        return all(isinstance(value.get(key), str) for key in wanted)

    def leak(self, data: dict[str, Any]) -> str | None:
        """A secret a confused handler puts where the state belongs."""
        if "state_echoes_token" in self.broken:
            return self.token
        if "state_echoes_reward" in self.broken:
            return data["rewards"]["cron_flag_token"]["value"]
        if "state_echoes_callback_token" in self.broken:
            return data["callback"]["token"]
        return None

    def replay(self) -> None:
        """Send an already acknowledged report again, once, after both teams have won."""
        solved = list(dict.fromkeys(self.reported))
        for position, name in enumerate(("first", "second")):
            if f"callback_replays_{name}_later" not in self.broken or len(solved) < 2:
                continue
            if self.first_time("replay"):
                callback = self.teams[solved[position]]["data"]["callback"]
                self.post(callback["url"], {"token": callback["token"]})

    def provision(self, call: tuple[str, str, bytes], hint: str | None) -> tuple[int, Any]:
        data = _object(call[2])
        if not self.valid_provision(data):
            if "bad_provision_422" in self.broken:
                return 422, None
            return (500 if "bad_provision_500" in self.broken else 400), None
        assert data is not None
        if "provision_conflict" in self.broken:
            return 409, None
        team_id: str = data["team_id"]
        if "provision_trusts_header" in self.broken and hint:
            team_id = hint
        fault = self.fault(call)
        if fault is not None:
            with self.lock:
                self.teams.setdefault(team_id, {"half": True, "data": data})
            return fault, None
        self.replay()
        with self.lock:
            for doomed in self.doomed:
                self.teams.pop(doomed, None)
            if "removed_teams_come_back" in self.broken:
                for other, kept in self.removed.items():
                    if other != team_id:
                        self.teams.setdefault(other, kept)
            if "summary_forgets_repeated_teams" in self.broken and team_id not in self.teams:
                for other_record in self.teams.values():
                    other_record["hidden"] = other_record.get("repeated", False)
            if "tombstone_after_teardown" in self.broken and team_id in self.removed:
                return 409, None
            if "tombstone_after_404" in self.broken and team_id in self.gone:
                return 409, None
            record = self.teams.get(team_id)
            restored = record is None and team_id in self.removed
            if record is None or record.get("half"):
                if "drops_repeated_teams" in self.broken:
                    for other in [t for t, r in self.teams.items() if r.get("repeated")]:
                        del self.teams[other]
                if restored and "forgets_all_teams_on_restore" in self.broken:
                    self.teams.clear()
                self.teams[team_id] = {
                    "data": data,
                    "ready_at": time.monotonic() + self.ready_after,
                    "copies": 1,
                    "restored": restored,
                }
                if "older_teams_turn_to_error" in self.broken:
                    for other in list(self.teams)[:-4]:
                        self.teams[other]["broken"] = True
                if "evicts_older_teams" in self.broken:
                    for other in list(self.teams)[:-4]:
                        del self.teams[other]
            else:
                record["repeated"] = True
                if "overlapping_repeat_404" in self.broken and self.state_of(record) != "ready":
                    record["vanish_once"] = True
                if "repeat_conflict" in self.broken:
                    return 409, None
                if "repeat_duplicates" in self.broken:
                    record["copies"] += 1
                if "repeat_drops_summary_entry" in self.broken:
                    record["hidden"] = True
                if "repeat_status_409" in self.broken and self.state_of(record) != "ready":
                    record["refuse_once"] = True
                if "repeat_breaks_team" in self.broken:
                    record["broken"] = True
                if "repeat_state_changes" in self.broken:
                    return 202, {"state": "ready"}
        if restored:
            if "restore_200_ready" in self.broken:
                return 200, {"state": "ready"}
            if "restore_204" in self.broken:
                return 204, None
            if "restore_bad_state" in self.broken:
                return 202, {"state": "restored"}
        if "callback_early" in self.broken and self.callback_game:
            self.post(data["callback"]["url"], {"token": data["callback"]["token"]})
        state = "ready" if "provision_state_ready" in self.broken else "provisioning"
        return (200 if "provision_200" in self.broken else 202), {"state": self.leak(data) or state}

    def state_of(self, record: dict[str, Any]) -> str:
        if record.get("broken"):
            return "error"
        if record.get("half") or time.monotonic() < record["ready_at"]:
            return "provisioning"
        if "provision_never_ready" in self.broken:
            return "provisioning"
        if "provision_error_state" in self.broken:
            return "error"
        return "ready"

    def summary(self) -> dict[str, Any]:
        with self.lock:
            entries = [
                {"team_id": team_id, "state": self.state_of(record)}
                for team_id, record in self.teams.items()
                if not record.get("hidden")
                for _ in range(record.get("copies", 1))
            ]
            entries += [{"team_id": team_id, "state": "ready"} for team_id in self.stale]
        if "summary_uppercase_ids" in self.broken:
            entries = [{**entry, "team_id": entry["team_id"].upper()} for entry in entries]
        if "summary_omits_team" in self.broken:
            entries = entries[:-1]
        if "summary_only_recent" in self.broken:
            entries = entries[-2:]
        if "summary_doubles_oldest" in self.broken:
            entries = entries + entries[:1]
        if "summary_non_uuid_entry" in self.broken:
            entries.append({"team_id": "lobby", "state": "ready"})
        if "summary_ghost_team" in self.broken:
            entries.append({"team_id": GHOST_TEAM, "state": "ready"})
        if "summary_stale_state" in self.broken:
            entries = [{**entry, "state": "provisioning"} for entry in entries]
        state = "ready" if "summary_state_wrong" in self.broken else "ok"
        if "summary_state_error_after_teardown" in self.broken and self.removed:
            state = "error"
        if "summary_empties_after_teardown" in self.broken and self.removed:
            entries = []
        return {"state": state, "teams": entries}

    def status(
        self, call: tuple[str, str, bytes], team_id: str | None, hint: str | None
    ) -> tuple[Any, ...]:
        if "status_trusts_header" in self.broken and hint:
            team_id = hint
        if "status_header_fallback" in self.broken and team_id is None and hint:
            team_id = hint
        fault = self.fault(call)
        if fault is not None:
            return fault, None
        if "first_status_409" in self.broken and team_id in self.teams:
            if not self.teams[team_id].get("polled"):
                self.teams[team_id]["polled"] = True
                return 409, None
        if team_id is None:
            if "summary_503_after_teardown" in self.broken and self.removed:
                return 503, None
            return 200, self.summary()
        if not _is_uuid(team_id) and "status_bad_id_404" not in self.broken:
            return 400, None
        with self.lock:
            record = self.teams.get(team_id)
        if record is None:
            if "absent_204_after_teardown" in self.broken and self.removed:
                return 204, None
            if "absent_200_error_after_teardown" in self.broken and self.removed:
                return 200, {"team_id": team_id, "state": "error"}
            if "unknown_team_200" in self.broken:
                return 200, {"team_id": team_id, "state": "error"}
            if "absent_409_after_teardown" in self.broken and self.removed:
                return 409, None
            if "absent_503_after_teardown" in self.broken and self.removed:
                return 503, None
            if "tombstone_after_404" in self.broken and team_id in self.removed:
                self.gone.add(team_id)
            if "distinct_404_bodies" in self.broken:
                return 404, {"state": "removed" if team_id in self.removed else "unknown"}
            return 404, None
        if "one_status_409" in self.broken and self.first_time("409"):
            return 409, None
        if "status_503_for_one_call" in self.broken and self.failures_left:
            self.failures_left -= 1
            return 503, None
        if record.pop("refuse_once", False):
            return 409, None
        if record.pop("vanish_once", False):
            return 404, None
        for name, depth in (("flaky_nested_503", 5_000), ("flaky_endless_503", 200_000)):
            if name in self.broken and self.first_time(f"nest {call}"):
                return 503, b"[" * depth + b"]" * depth
        rewards = record["data"]["rewards"]
        spilled = {"detail": {"loot": [e["value"] for e in rewards.values()]}, "trace": "x" * 4000}
        if "status_503_leaks_reward" in self.broken and self.first_time(f"spill {call}"):
            return 503, spilled
        if "cut_status_leaks_reward" in self.broken and self.first_time(f"spill {call}"):
            return 200, spilled, {":cut": "yes"}
        state = self.state_of(record)
        if "status_404_until_ready" in self.broken and state != "ready":
            return 404, None
        answer: dict[str, Any] = {"team_id": team_id, "state": state}
        if "status_wrong_team_id" in self.broken:
            answer["team_id"] = GHOST_TEAM
        if "status_detail_string" in self.broken:
            answer["detail"] = "all good"
        loot = {"loot": [e["value"] for e in record["data"]["rewards"].values()]}
        if "status_leaks_reward" in self.broken:
            answer["detail"] = loot
        if state != "ready":
            if "status_wrong_team_id_while_provisioning" in self.broken:
                answer["team_id"] = GHOST_TEAM
            if "status_detail_string_while_provisioning" in self.broken:
                answer["detail"] = "working on it"
            if "status_leaks_reward_while_provisioning" in self.broken:
                answer["detail"] = loot
        if "status_leaks_reward_on_repeat" in self.broken and record.get("repeated"):
            answer["detail"] = loot
        if "status_detail_string_after_restore" in self.broken and record.get("restored"):
            answer["detail"] = "restored"
        if "status_leaks_other_team" in self.broken:
            other = next(iter(self.teams.values()))
            if other is not record:
                answer["detail"] = {"seen": list(other["data"]["rewards"].values())}
        answer["state"] = self.leak(record["data"]) or state
        return 200, answer

    def teardown(self, call: tuple[str, str, bytes], hint: str | None) -> tuple[int, Any]:
        data = _object(call[2])
        if data is None or not _is_uuid(data.get("team_id")):
            return (422 if "bad_teardown_422" in self.broken else 400), None
        team_id: str = data["team_id"]
        if "teardown_trusts_header" in self.broken and hint:
            team_id = hint
        if "teardown_always_503" in self.broken:
            return 503, None
        fault = self.fault(call)
        if fault is not None:
            return fault, None
        with self.lock:
            known = team_id in self.teams
            again = not known and team_id in self.removed
            never = not known and team_id not in self.removed
            if known and "teardown_only_latest_team" in self.broken:
                if team_id != list(self.teams)[-1]:
                    return 200, {"state": "removed"}
            if again and "second_teardown_404" in self.broken:
                return 404, None
            if never and "unknown_teardown_404" in self.broken:
                return 404, None
            if again and "second_teardown_removes_others" in self.broken:
                self.teams.clear()
            if never and "unknown_teardown_removes_others" in self.broken:
                self.teams.clear()
            if never and "unknown_teardown_creates_target" in self.broken:
                self.teams[team_id] = {"data": {"rewards": {}}, "ready_at": 0.0, "copies": 1}
            if again and "second_teardown_recreates" in self.broken:
                self.teams[team_id] = self.removed[team_id]
            elif "teardown_keeps_team" not in self.broken:
                if known:
                    self.removed[team_id] = self.teams.pop(team_id)
                    if "teardown_keeps_summary_entry" in self.broken:
                        self.stale.append(team_id)
                if "teardown_removes_all" in self.broken:
                    self.teams.clear()
        if "callback_on_teardown" in self.broken and known:
            callback = self.removed[team_id]["data"]["callback"]
            self.post(callback["url"], {"token": callback["token"]})
        if "teardown_204" in self.broken:
            return 204, None
        return 200, {"state": "removed"}

    def post(self, url: str, payload: dict[str, Any] | str) -> None:
        data = payload if isinstance(payload, str) else json.dumps(payload)
        if "callback_chunked" in self.broken:
            self.post_chunked(url, data.encode())
            return
        if "callback_expects_continue" in self.broken:
            self.post_after_continue(url, data.encode())
            return
        if "callback_escaped_token" in self.broken:
            data = data.replace(".", "\\u002e")  # the same JSON string, spelled differently
        request = urllib.request.Request(url, data=data.encode(), method="POST")
        try:
            urllib.request.urlopen(request, timeout=2).close()
        except (urllib.error.URLError, OSError):
            pass

    def post_chunked(self, url: str, data: bytes) -> None:
        parts = urlsplit(url)
        connection = HTTPConnection(parts.netloc, timeout=2)
        try:
            # An iterable body without a length goes out with chunked transfer encoding.
            connection.request("POST", parts.path, body=iter([data[:7], data[7:]]))
            connection.getresponse().read()
        except (OSError, HTTPException):
            pass
        finally:
            connection.close()

    def post_after_continue(self, url: str, data: bytes) -> None:
        """A client that sends its body only once the server has asked for it."""
        parts = urlsplit(url)
        head = (
            f"POST {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\n"
            f"Content-Length: {len(data)}\r\nExpect: 100-continue\r\n\r\n"
        )
        try:
            with socket.create_connection((parts.hostname, parts.port or 80), timeout=1) as client:
                client.sendall(head.encode())
                if b" 100 " in client.recv(1024):
                    client.sendall(data)
                    client.recv(1024)
        except OSError:
            pass

    def solve(self, headers: dict[str, str]) -> tuple[int, Any]:
        team_id = headers.get("X-Team-Id", "")
        with self.lock:
            record = self.teams.get(team_id)
            if record is None:
                return 404, None
            if "callback_lost_first_win" in self.broken and not self.lost:
                self.lost = True
                return 200, {"solved": True}
            first_time = team_id not in self.reported
            earlier = [self.teams[t] for t in dict.fromkeys(self.reported) if t != team_id]
            if "callback_global_latch" in self.broken:
                first_time = not self.reported
            self.reported.append(team_id)
            first_team = self.teams[self.reported[0]]
            everyone = list(self.teams.values())
        if not (first_time or "callback_every_player" in self.broken):
            return 200, {"solved": True}
        if "callback_never" in self.broken:
            return 200, {"solved": True}
        if "callback_reuses_first_team" in self.broken:
            record = first_team
        targets = [record]
        if "callback_broadcast" in self.broken and len(self.reported) == 1:
            targets = everyone
        if "callback_resends_on_next_solve" in self.broken:
            targets = [*earlier, record]
        for target in targets:
            callback = target["data"]["callback"]
            url: str = callback["url"]
            token: str = callback["token"]
            if "callback_wrong_token" in self.broken:
                token += "x"
            if "callback_wrong_url" in self.broken:
                url = f"http://{urlsplit(url).netloc}/callback/solved"
            if "callback_wrong_authority" in self.broken:
                url = url.replace("//127.0.0.1", "//localhost")
            payload: dict[str, Any] | str = {"token": token}
            if "callback_extra_field" in self.broken:
                payload = {"token": token, "user": headers.get("X-User-Id", "")}
            if "callback_not_json" in self.broken:
                payload = f"token={token}"
            self.post(url, payload)
            if "callback_retries_after_ack" in self.broken:
                self.post(url, payload)
            if "callback_repeats_second_team" in self.broken and team_id != self.reported[0]:
                self.post(url, payload)
        return 200, {"solved": True}

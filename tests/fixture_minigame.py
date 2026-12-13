"""A small in-process minigame for the contract harness's own tests.

With no violation named it follows sdk-contract-v1.md §4 and §5. Each violation is one named switch
that breaks one rule; the `flaky_*` switches and `volatile_401` are behaviour the contract allows.
"""

import hmac
import json
import random
import string
import threading
import time
import urllib.error
import urllib.request
import uuid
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
                    status, payload = game.handle(method, self.path, headers, body)
                except Drop:
                    self.close_connection = True
                    return
                data = b"" if payload is None else json.dumps(payload).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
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

    def handle(
        self, method: str, target: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, Any]:
        url = urlsplit(target)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        with self.lock:
            self.arrivals.append(time.monotonic())
            self.requests.append((method, target, body, headers.get("Authorization")))
        if (method, url.path) == ("POST", "/solve"):
            return self.solve(headers)
        if (method, url.path) == ("GET", "/internal/health"):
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
        if not (self.authorized(endpoint, authorization) or self.open_path(endpoint, query, body)):
            if f"{endpoint}_acts_before_auth" in self.broken:
                self.dispatch(endpoint, call, query, headers)
            return 401, self.refusal(endpoint, authorization)
        return self.dispatch(endpoint, call, query, headers)

    def dispatch(
        self,
        endpoint: str,
        call: tuple[str, str, bytes],
        query: dict[str, str],
        headers: dict[str, str],
    ) -> tuple[int, Any]:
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
        return value is not None and hmac.compare_digest(
            value.encode(), f"Bearer {self.token}".encode()
        )

    def open_path(self, endpoint: str, query: dict[str, str], body: bytes) -> bool:
        """A handler that only authenticates on some of its paths."""
        if "status_known_team_no_auth" in self.broken and endpoint == "status":
            return query.get("team_id") in self.teams
        named = (_object(body) or {}).get("team_id")
        if "provision_known_team_no_auth" in self.broken and endpoint == "provision":
            return named in self.teams
        if "teardown_unknown_team_no_auth" in self.broken and endpoint == "teardown":
            return _is_uuid(named) and named not in self.teams
        return False

    def refusal(self, endpoint: str, value: str | None) -> dict[str, Any] | str:
        if f"{endpoint}_401_diagnostics" in self.broken and value and value.startswith("Bearer "):
            if len(value[7:]) < len(self.token):
                return {"error": "token too short"}
        if f"{endpoint}_401_echoes_token" in self.broken:
            return {"error": f"bad credential {value}"}
        if "volatile_401" in self.broken:
            return {"error": "unauthorized", "request_id": str(uuid.uuid4()), "at": time.time()}
        if "opaque_401" in self.broken:
            return f"unauthorized, reference {''.join(random.choices(string.ascii_uppercase, k=9))}"
        return {"error": "unauthorized"}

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
        for entry in rewards.values():
            if not {"type", "direction", "value"} <= entry.keys():
                return False
            if entry["type"] not in REWARD_TYPES:
                return False
        if self.callback_game:
            callback = data.get("callback")
            return isinstance(callback, dict) and {"url", "token"} <= callback.keys()
        return True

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
        with self.lock:
            if "tombstone_after_teardown" in self.broken and team_id in self.removed:
                return 409, None
            record = self.teams.get(team_id)
            if record is None or record.get("half"):
                self.teams[team_id] = {
                    "data": data,
                    "ready_at": time.monotonic() + self.ready_after,
                    "copies": 1,
                }
            else:
                if "repeat_conflict" in self.broken:
                    return 409, None
                if "repeat_duplicates" in self.broken:
                    record["copies"] += 1
                if "repeat_breaks_team" in self.broken:
                    record["broken"] = True
                if "repeat_state_changes" in self.broken:
                    return 202, {"state": "ready"}
        if "callback_early" in self.broken and self.callback_game:
            self.post(data["callback"]["url"], {"token": data["callback"]["token"]})
        state = "ready" if "provision_state_ready" in self.broken else "provisioning"
        return (200 if "provision_200" in self.broken else 202), {"state": state}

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
                for _ in range(record.get("copies", 1))
            ]
            entries += [{"team_id": team_id, "state": "ready"} for team_id in self.stale]
        if "summary_omits_team" in self.broken:
            entries = entries[:-1]
        if "summary_ghost_team" in self.broken:
            entries.append({"team_id": GHOST_TEAM, "state": "ready"})
        if "summary_stale_state" in self.broken:
            entries = [{**entry, "state": "provisioning"} for entry in entries]
        state = "ready" if "summary_state_wrong" in self.broken else "ok"
        return {"state": state, "teams": entries}

    def status(
        self, call: tuple[str, str, bytes], team_id: str | None, hint: str | None
    ) -> tuple[int, Any]:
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
            return 200, self.summary()
        with self.lock:
            record = self.teams.get(team_id)
        if record is None:
            if "unknown_team_200" in self.broken:
                return 200, {"team_id": team_id, "state": "error"}
            return 404, None
        state = self.state_of(record)
        if "status_404_until_ready" in self.broken and state != "ready":
            return 404, None
        answer: dict[str, Any] = {"team_id": team_id, "state": state}
        if "status_wrong_team_id" in self.broken:
            answer["team_id"] = GHOST_TEAM
        if "status_detail_string" in self.broken:
            answer["detail"] = "all good"
        if "status_leaks_reward" in self.broken:
            answer["detail"] = {"loot": [e["value"] for e in record["data"]["rewards"].values()]}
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
            if again and "second_teardown_404" in self.broken:
                return 404, None
            if never and "unknown_teardown_404" in self.broken:
                return 404, None
            if again and "second_teardown_removes_others" in self.broken:
                self.teams.clear()
            if never and "unknown_teardown_removes_others" in self.broken:
                self.teams.clear()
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
        request = urllib.request.Request(url, data=data.encode(), method="POST")
        try:
            urllib.request.urlopen(request, timeout=2).close()
        except (urllib.error.URLError, OSError):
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
                url = f"http://{urlsplit(url).netloc}/api/v1/callback/solved"
            payload: dict[str, Any] | str = {"token": token}
            if "callback_extra_field" in self.broken:
                payload = {"token": token, "user": headers.get("X-User-Id", "")}
            if "callback_not_json" in self.broken:
                payload = f"token={token}"
            self.post(url, payload)
            if "callback_retries_after_ack" in self.broken:
                self.post(url, payload)
        return 200, {"solved": True}

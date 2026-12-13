"""The framework's side of the contract: teams, rewards, callback token and callback listener."""

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SUPPORTED_TYPES = frozenset({"ssh_keypair", "token"})
_CALLBACK_PATH = "/api/v1/callback/solved"
_BACKSTOP_SECONDS = 30 * 24 * 3600  # §5.3: `exp` is set 30 days ahead


@dataclass(frozen=True)
class Player:
    user_id: str
    handle: str


@dataclass(frozen=True)
class Team:
    team_id: str
    team_handle: str
    players: tuple[Player, ...]
    payload: dict[str, Any]
    secrets: tuple[str, ...]  # reward values that no status answer may carry
    callback_path: str = ""
    callback_token: str = ""
    body: bytes = field(init=False)

    def __post_init__(self) -> None:
        # Serialised once, so that a retry and a repeat carry byte-identical calls.
        object.__setattr__(self, "body", json.dumps(self.payload).encode())


def wired_produces(manifest: dict[str, Any], selected: Sequence[str] | None) -> set[str]:
    """The `produces` slots the pretended event wires (§3.2: any subset).

    Raises `ValueError` for a wiring no event could have, and for a reward type this harness
    cannot generate.
    """
    rewards: dict[str, Any] = manifest.get("rewards", {})
    declared: dict[str, str] = {r["name"]: r["type"] for r in rewards.get("produces", [])}
    wired = set(declared) if selected is None else set(selected)
    if unknown := sorted(wired - declared.keys()):
        raise ValueError(f"not a produces slot of this minigame: {', '.join(unknown)}")
    if manifest.get("solve_mode", "flag") == "flag":
        # §3.4 check 12: an event must wire a flag game's token slot.
        missing = [n for n, t in declared.items() if t == "token" and n not in wired]
        if missing:
            raise ValueError(f"a flag game's token slot must be wired: {missing[0]}")
    consumed: list[str] = [r["type"] for r in rewards.get("consumes", [])]
    unsupported = sorted({*consumed, *(declared[n] for n in wired)} - SUPPORTED_TYPES)
    if unsupported:
        raise ValueError(f"reward type not supported by this harness: {', '.join(unsupported)}")
    return wired


def _token() -> str:
    """§6: 160 bits, base32, no padding."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _keypair() -> tuple[str, str]:
    """§6: Ed25519 in OpenSSH's formats, without passphrase or comment."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()
    public = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    return private, public.decode()


def _reward(kind: str, direction: str) -> tuple[dict[str, Any], list[str]]:
    """One `rewards` entry in its §4.3 projection, and the secret strings inside it."""
    value: object
    hidden: list[str]
    if kind == "token":
        value = _token()
        hidden = [value]
    else:
        private, public = _keypair()
        hidden = [public.split()[1]]
        value = {"public_key": public}
        if direction == "produces":
            value = {"private_key": private, "public_key": public}
            hidden += private.strip().splitlines()[1:-1]
    return {"type": kind, "direction": direction, "value": value}, hidden


def _segment(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class FrameworkMock:
    def __init__(
        self, manifest: dict[str, Any], produces: set[str], callback_base: str = ""
    ) -> None:
        self.manifest = manifest
        self.produces = produces
        self.callback_base = callback_base
        self._signing_key = secrets.token_bytes(32)
        self._run = str(uuid.uuid4())
        self._challenge = str(uuid.uuid4())

    @property
    def calls_back(self) -> bool:
        return self.manifest.get("solve_mode", "flag") == "callback"

    def _callback_token(self, team_id: str) -> str:
        """A JWT with §5.3's claims. The minigame must treat it as opaque."""
        claims = {
            "event_id": self._run,
            "team_id": team_id,
            "challenge_id": self._challenge,
            "minigame_id": self.manifest["id"],
            "jti": str(uuid.uuid4()),
            "exp": int(time.time()) + _BACKSTOP_SECONDS,
        }
        head = _segment(b'{"alg":"HS256","typ":"JWT"}')
        signed = f"{head}.{_segment(json.dumps(claims).encode())}"
        mac = hmac.new(self._signing_key, signed.encode(), hashlib.sha256).digest()
        return f"{signed}.{_segment(mac)}"

    def new_team(self) -> Team:
        team_id = str(uuid.uuid4())
        team_handle = f"team-{secrets.token_hex(6)}"
        players = tuple(Player(str(uuid.uuid4()), f"p-{secrets.token_hex(6)}") for _ in range(2))
        names = self.manifest.get("provision_identity") == "names"

        rewards: dict[str, Any] = {}
        hidden: list[str] = []
        slots: dict[str, Any] = self.manifest.get("rewards", {})
        for direction in ("consumes", "produces"):
            for slot in slots.get(direction, []):
                if direction == "produces" and slot["name"] not in self.produces:
                    continue
                rewards[slot["name"]], secret_parts = _reward(slot["type"], direction)
                hidden += secret_parts

        payload: dict[str, Any] = {"team_id": team_id, "team_handle": team_handle}
        if names:
            payload["team_name"] = f"Contract Check {team_handle}"
        payload["players"] = [
            {"user_id": p.user_id, "handle": p.handle}
            | ({"username": p.handle, "display_name": f"Player {p.handle}"} if names else {})
            for p in players
        ]
        payload["rewards"] = rewards

        path = token = ""
        if self.calls_back:
            # A path per team, so that "the URL it was handed" can be observed.
            path = f"/{secrets.token_hex(8)}{_CALLBACK_PATH}"
            token = self._callback_token(team_id)
            payload["callback"] = {"url": self.callback_base + path, "token": token}
        return Team(team_id, team_handle, players, payload, tuple(hidden), path, token)


@dataclass(frozen=True)
class Delivery:
    method: str
    path: str
    body: bytes

    def reports(self, team: Team) -> bool:
        """§5.3: `POST {callback.url}` with the token and nothing else."""
        try:
            sent = json.loads(self.body)
        except ValueError:
            return False
        return (
            self.method == "POST"
            and self.path == team.callback_path
            and sent == {"token": team.callback_token}
        )

    def concerns(self, team: Team) -> bool:
        """Whether this request used the team's URL or its token."""
        return self.path == team.callback_path or team.callback_token.encode() in self.body


class CallbackListener:
    """Stands in for the callback ingress: records every request and acknowledges it."""

    def __init__(self, bind: str, port: int, advertised_host: str) -> None:
        self._received: list[Delivery] = []
        self._changed = threading.Condition()
        listener = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _record(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                listener.record(Delivery(self.command, self.path, body))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = do_PUT = do_PATCH = _record

        self._server = ThreadingHTTPServer((bind, port), Handler)
        self.url = f"http://{advertised_host}:{self._server.server_address[1]}"

    def __enter__(self) -> "CallbackListener":
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def record(self, delivery: Delivery) -> None:
        with self._changed:
            self._received.append(delivery)
            self._changed.notify_all()

    def received(self) -> list[Delivery]:
        with self._changed:
            return list(self._received)

    def wait_for(self, arrived: Callable[[list[Delivery]], bool], timeout: float) -> None:
        """Return once `arrived` holds for the requests so far, or after `timeout` seconds."""
        with self._changed:
            self._changed.wait_for(lambda: arrived(self._received), timeout)

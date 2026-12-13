"""The checks: the framework's side of sdk-contract-v1.md §4 and §5 against one running minigame.

Each check makes its own teams. Setting one up is tolerant (any 2xx, then poll until `ready`), so
that a rule a minigame breaks reddens the check that names it; where a check compares two answers,
it compares them with each other rather than with what another rule would require. A check that
cannot be set up or judged is BLOCKED, never PASS. A breach seen outside the calls of the check
that names it is added to that check at the end of the run: every status answer is judged where it
arrives. What only a lost or a returned team shows is judged when all teams have come and gone,
and counts only if nothing else failed, so that one fault is not reported twice.
"""

import json
import secrets
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, cast

from gameframework_sdk.contract_tests.client import ATTEMPTS, Client, Response
from gameframework_sdk.contract_tests.framework import (
    CallbackListener,
    Delivery,
    FrameworkMock,
    Player,
    Team,
    reward,
    wired_produces,
)

_STATES = ("provisioning", "ready", "error")
_NO_TEAM = "no team could be provisioned; see the provision checks"

Solve = Callable[[Team, Player], None]


class Outcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"


class CheckFailed(Exception):
    """The minigame broke the rule the check names."""


class CheckBlocked(Exception):
    """The check could not be set up or judged."""


class SolveFailed(Exception):
    """The caller's solve hook could not drive the game."""


@dataclass(frozen=True)
class Result:
    name: str
    outcome: Outcome
    detail: str = ""


@dataclass(frozen=True)
class Settings:
    base_url: str
    token: str
    startup_timeout: float = 60
    ready_timeout: float = 30
    poll_interval: float = 0.2
    request_timeout: float = 10
    retry_delay: float = 1
    callback_timeout: float = 30
    quiet_window: float = 5
    callback_bind: str = "127.0.0.1"
    callback_port: int = 0
    callback_host: str = ""  # the address put into `callback.url`; defaults to the bind address


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def _answer(response: Response) -> tuple[int | None, str | None]:
    return response.status, response.text("state")


def _accepted(response: Response) -> bool:
    return response.status is not None and 200 <= response.status < 300


def _refuses(response: Response) -> bool:
    """An answer to a status poll the framework would not simply ask again (§4.6)."""
    return response.status != 404 and not _accepted(response)


def _named(state: str | None) -> str:
    """A state as a message may show it: never a value the game made up, which may be a secret."""
    if state is None:
        return "no state"
    return f"state {state!r}" if state in (*_STATES, "ok", "removed") else "an unknown state"


def _is_uuid(value: str | None) -> bool:
    try:
        uuid.UUID(value or "")
    except ValueError:
        return False
    return True


def _entries(response: Response) -> list[tuple[str | None, str | None]]:
    """`(team_id, state)` of each entry of an instance summary (§4.4)."""
    teams = response.object().get("teams")
    entries: list[tuple[str | None, str | None]] = []
    for item in cast("list[object]", teams) if isinstance(teams, list) else []:
        entry = cast("dict[str, object]", item) if isinstance(item, dict) else {}
        team_id, state = entry.get("team_id"), entry.get("state")
        if isinstance(team_id, str) and _is_uuid(team_id):
            team_id = str(uuid.UUID(team_id))  # one id, however it is spelled
        entries.append(
            (
                team_id if isinstance(team_id, str) else None,
                state if isinstance(state, str) else None,
            )
        )
    return entries


def _strings(value: object) -> Iterator[str]:
    """Every string in a parsed JSON value, so that escaping cannot hide one."""
    pending = [value]  # not recursion: the game decides how deep its JSON goes
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            for key, inner in cast("dict[str, object]", item).items():
                yield key
                pending.append(inner)
        elif isinstance(item, list):
            pending.extend(cast("list[object]", item))


class Instance:
    """The running minigame, called the way the framework calls it."""

    def __init__(self, client: Client, mock: FrameworkMock, settings: Settings) -> None:
        self.client = client
        self.mock = mock
        self.settings = settings
        self.stuck = ""  # why no team gets ready on this instance, once that is known
        self.breaches: dict[str, str] = {}  # check name: what was seen outside its own calls
        self.held: Counter[str] = Counter()  # accepted provision calls of each team not torn down
        self.ready: set[str] = set()  # teams seen ready, whose removal nothing has asked for
        self.gone: dict[str, str] = {}  # absent team: the check that says status answers 404
        self.late: dict[str, str] = {}  # check name: what counts if nothing else failed

    def stranger(self) -> str:
        """The id of a team nobody has provisioned."""
        team_id = str(uuid.uuid4())
        self.gone[team_id] = "status.unknown_team"
        return team_id

    def breach(self, check: str, message: str) -> None:
        self.breaches.setdefault(check, message)

    def _call(
        self,
        method: str,
        path: str,
        body: bytes | None,
        extra: dict[str, str] | None = None,
        seen: Callable[[Response], None] | None = None,
    ) -> Response:
        headers = {"Authorization": f"Bearer {self.settings.token}", **(extra or {})}
        return self.client.call(method, path, body, headers, seen)

    def provision_body(self, body: bytes, extra: dict[str, str] | None = None) -> Response:
        return self._call("POST", "/internal/provision", body, extra)

    def provision(self, team: Team, extra: dict[str, str] | None = None) -> Response:
        self.gone.pop(team.team_id, None)
        response = self.provision_body(team.body, extra)
        if _accepted(response):
            self.held[team.team_id] += 1
        return response

    def status(self, team_id: str | None, extra: dict[str, str] | None = None) -> Response:
        query = "" if team_id is None else f"?team_id={team_id}"
        # Every attempt is searched: an answer that is retried has been sent all the same.
        response = self._call("GET", f"/internal/status{query}", None, extra, self._no_secrets)
        if not extra:  # what a header does to an answer is `headers.identity_ignored`'s rule
            self._shape(team_id, response)
            if team_id in self.gone and response.status != 404:
                self.late.setdefault(
                    self.gone[team_id],
                    f"status of an absent team answered {response}; expected 404",
                )
        return response

    def _no_secrets(self, response: Response) -> None:
        """§6: no token and no reward value in any status answer, whichever team's."""
        hidden = [self.settings.token, *self.mock.issued]
        text = " ".join([response.body.decode(errors="replace"), *_strings(response.json())])
        if any(secret in text for secret in hidden):
            self.breach("status.no_secrets", "a status answer carries a token or a reward value")

    def _shape(self, team_id: str | None, response: Response) -> None:
        """§4.4, for every answer the run gets."""
        if team_id is None:
            listed = response.object().get("teams")
            ok = response.status == 200 and response.text("state") == "ok"
            if not (ok and isinstance(listed, list)):
                self.breach(
                    "status.summary",
                    f'the instance summary answered {response}; expected 200 {{"state": "ok"}} '
                    "with a list of teams",
                )
        elif response.status == 200 and _is_uuid(team_id):
            state = response.text("state")
            if response.text("team_id") != team_id:
                self.breach("status.team", "status does not echo the team_id")
            if state not in _STATES:
                self.breach("status.team", f"status reported {_named(state)}")
            if not isinstance(response.object().get("detail", {}), dict):
                self.breach("status.team", "detail is not an object")

    def teardown_body(self, body: bytes, extra: dict[str, str] | None = None) -> Response:
        return self._call("POST", "/internal/teardown", body, extra)

    def teardown(self, team_id: str, extra: dict[str, str] | None = None) -> Response:
        response = self.teardown_body(_teardown_of(team_id), extra)
        if _accepted(response):
            del self.held[team_id]
            self.ready.discard(team_id)
            self.gone[team_id] = "teardown.removes"
        return response

    def observed(self, team_id: str) -> tuple[int | None, str | None]:
        """What status says of a team. The body of a 404 is the game's own affair (§4.6).

        BLOCKED when the query itself is refused or fails: that says nothing about the team.
        """
        response = self.status(team_id)
        if _refuses(response):
            problem = f"a status query answered {response}"
            self.breach("status.team" if self.held[team_id] else "status.unknown_team", problem)
            raise CheckBlocked(problem)
        status, state = _answer(response)
        return status, None if status == 404 else state

    def listed(self, team_id: str) -> int:
        response = self.status(None)
        if response.status != 200 or not isinstance(response.object().get("teams"), list):
            problem = f"the instance summary answered {response} without a list of teams"
            self.breach("status.summary", problem)
            raise CheckBlocked(problem)
        return sum(entry == team_id for entry, _ in _entries(response))

    def await_ready(self, team_id: str) -> None:
        """From the 202 on, every poll answers 200 with `provisioning` or `ready` (§4.4, §4.6)."""
        deadline = time.monotonic() + self.settings.ready_timeout
        while True:
            response = self.status(team_id)
            state = response.text("state")
            _expect(response.status == 200, f"status answered {response} during provisioning")
            _expect(state in ("provisioning", "ready"), f"status reported {_named(state)}")
            if state == "ready":
                self.ready.add(team_id)
                return
            _expect(
                time.monotonic() < deadline,
                f"not ready within {self.settings.ready_timeout:g} s",
            )
            time.sleep(self.settings.poll_interval)

    def becomes_ready(self, team_id: str, answers: list[Response]) -> bool:
        """The tolerant form, for setting a check up: a 404 or another state is waited out.

        An answer the framework would not ask again ends the wait. `answers` collects them all.
        """
        deadline = time.monotonic() + self.settings.ready_timeout
        while True:
            answers.append(self.status(team_id))
            if _answer(answers[-1]) == (200, "ready"):
                self.ready.add(team_id)
                return True
            if _refuses(answers[-1]) or time.monotonic() >= deadline:
                return False
            time.sleep(self.settings.poll_interval)

    def give_up(self, answers: list[Response]) -> None:
        """A team a check needs did not get ready: BLOCKED, and a refusal is `provision.ready`'s."""
        if _refuses(answers[-1]):
            self.breach(
                "provision.ready",
                f"status answered {answers[-1]} while a team was being set up",
            )
        raise CheckBlocked(_NO_TEAM)

    def set_up(self, team_id: str, answers: list[Response]) -> None:
        if not self.becomes_ready(team_id, answers):
            self.give_up(answers)

    def ready_team(self) -> tuple[Team, Response]:
        """A provisioned, ready team and the answer its provision call got."""
        if self.stuck:
            raise CheckBlocked(self.stuck)
        team = self.mock.new_team()
        response = self.provision(team)
        if not _accepted(response):
            raise CheckBlocked(_NO_TEAM)
        self.set_up(team.team_id, [])
        return team, response


# --- health and the management credential ------------------------------------------------


def _health(instance: Instance) -> None:
    for headers, label in (
        ({}, "without a token"),
        ({"Authorization": "Bearer wrong"}, "with a wrong token"),
    ):
        response = instance.client.send("GET", "/internal/health", None, headers)
        for _ in range(ATTEMPTS - 1):
            if response.failure != "IncompleteRead":  # only a cut answer is asked for again
                break
            response = instance.client.send("GET", "/internal/health", None, headers)
        _expect(
            response.status == 200 and response.json() == {"status": "ok"},
            f'health {label} answered {response}; expected 200 with exactly {{"status": "ok"}}',
        )


def _headers(response: Response) -> dict[str, list[str]]:
    headers: dict[str, list[str]] = {}
    for name, value in response.headers:
        headers.setdefault(name, []).append(value)
    return headers


def _refused(
    instance: Instance, method: str, path: str, body: bytes | None, team: Team | None = None
) -> None:
    """§4.6: 401, an empty body, and the same response whatever was wrong with the credential:
    status line, header names and, where sent, the WWW-Authenticate value.

    `team` is the one the call names: its identity headers must not stand in for the token.
    """
    token = instance.settings.token
    wrong = f"Bearer {secrets.token_hex(len(token))[: len(token)]}"
    identity = {
        "X-Team-Id": team.team_id if team else str(uuid.uuid4()),
        "X-User-Id": team.players[0].user_id if team else str(uuid.uuid4()),
    }
    variants: list[tuple[str, str | None, dict[str, str]]] = [
        ("a wrong token", wrong, {}),
        ("no Authorization header", None, {}),
        ("a truncated token", f"Bearer {token[:-1]}", {}),
        ("an extended token", f"Bearer {token}0", {}),
        ("another scheme", f"Basic {token}", {}),
        ("the token without the Bearer scheme", token, {}),
        ("identity headers and no Authorization header", None, identity),
        ("identity headers and a wrong token", wrong, identity),
    ]
    answers: list[tuple[str, tuple[object, ...]]] = []
    for label, value, extra in variants:
        headers = extra if value is None else {**extra, "Authorization": value}
        where = f"{method} {path.partition('?')[0]} with {label}"
        response = instance.client.call(method, path, body, headers)
        _expect(response.status == 401, f"{where} answered {response}; expected 401")
        _expect(not response.body, f"{where}: the 401 has a body; it must be empty")
        sent = _headers(response)
        answers.append((where, (response.reason, sorted(sent), sent.get("www-authenticate"))))
    reference = answers[0][1]
    for where, seen in answers:
        _expect(
            seen == reference,
            f"{where}: the 401 differs from the one for a wrong token in its status line, header "
            "names or WWW-Authenticate, a hint why",
        )


def _accepted_team(instance: Instance) -> Team:
    """A team the instance holds state for, whether or not it is ready yet."""
    team = instance.mock.new_team()
    if not _accepted(instance.provision(team)):
        raise CheckBlocked("provision was not accepted; see provision.accepted")
    return team


def _teardown_of(team_id: str) -> bytes:
    return json.dumps({"team_id": team_id}).encode()


def _credential_provision(instance: Instance) -> None:
    team = instance.mock.new_team()
    control = instance.observed(instance.stranger())
    _refused(instance, "POST", "/internal/provision", team.body, team)
    _expect(
        instance.observed(team.team_id) == control,
        "a refused provision call still created state for its team",
    )
    # A repeat for a team the instance already holds may take another path through the game, and
    # another one again once that team is ready.
    starting = _accepted_team(instance)
    _refused(instance, "POST", "/internal/provision", starting.body, starting)
    ready = instance.ready_team()[0]
    _refused(instance, "POST", "/internal/provision", ready.body, ready)


def _credential_status(instance: Instance) -> None:
    def probe(team: Team | None) -> None:
        team_id = team.team_id if team else str(uuid.uuid4())
        _refused(instance, "GET", f"/internal/status?team_id={team_id}", None, team)

    probe(_accepted_team(instance))
    probe(None)
    _refused(instance, "GET", "/internal/status", None)
    probe(instance.ready_team()[0])


def _credential_teardown(instance: Instance) -> None:
    starting = _accepted_team(instance)
    held = instance.observed(starting.team_id)[0]
    _refused(instance, "POST", "/internal/teardown", _teardown_of(starting.team_id), starting)
    _expect(
        not (held == 200 and instance.observed(starting.team_id)[0] == 404),
        "a refused teardown call still removed the team",
    )
    team, _ = instance.ready_team()
    before = instance.observed(team.team_id)
    _refused(instance, "POST", "/internal/teardown", _teardown_of(team.team_id), team)
    _expect(
        instance.observed(team.team_id) == before,
        "a refused teardown call still removed or changed the team",
    )
    _refused(instance, "POST", "/internal/teardown", _teardown_of(str(uuid.uuid4())))


# --- provision ---------------------------------------------------------------------------


def _provision_accepted(instance: Instance) -> None:
    response = instance.provision(instance.mock.new_team())
    _expect(
        _answer(response) == (202, "provisioning"),
        f"provision answered {response} with {_named(response.text('state'))}; "
        'expected 202 {"state": "provisioning"}',
    )


def _provision_ready(instance: Instance) -> None:
    instance.await_ready(_accepted_team(instance).team_id)


def _repeats_like(instance: Instance, team: Team, first: Response) -> None:
    again = instance.provision(team)
    _expect(
        _answer(again) == _answer(first),
        f"a repeated provision answered {again} with {_named(again.text('state'))}, "
        f"the first {first} with {_named(first.text('state'))}",
    )


def _provision_idempotent(instance: Instance) -> None:
    team, first = instance.ready_team()
    entries = instance.listed(team.team_id)
    _repeats_like(instance, team, first)
    instance.await_ready(team.team_id)
    _expect(
        instance.listed(team.team_id) == entries,
        "a repeated provision changed the number of the team's summary entries",
    )
    other = instance.mock.new_team()
    first = instance.provision(other)
    if not _accepted(first):
        raise CheckBlocked("provision was not accepted; see provision.accepted")
    before = instance.status(other.team_id).status
    _repeats_like(instance, other, first)  # while the first may still be running
    # What status says on the way is `provision.ready`'s rule, except that a team the instance
    # already answered for must not vanish because it was provisioned again.
    answers: list[Response] = []
    _expect(
        instance.becomes_ready(other.team_id, answers),
        "two provision calls in a row left the team not ready",
    )
    _expect(
        not (before == 200 and any(answer.status == 404 for answer in answers)),
        "a repeated provision made the instance forget the team for a while",
    )
    count = instance.listed(other.team_id)
    _expect(
        count == 1 or count == entries == 0,  # no entry at all is `status.summary`'s rule
        "two provision calls in a row did not leave exactly one summary entry for the team",
    )


# --- status ------------------------------------------------------------------------------


def _status_team(instance: Instance) -> None:
    """Ask about a team from acceptance to `ready`; `Instance` judges each answer."""
    instance.set_up(_accepted_team(instance).team_id, [])


def _status_unknown_team(instance: Instance) -> None:
    response = instance.status(instance.stranger())
    _expect(response.status == 404, f"status of a never-provisioned team answered {response}")


def _status_summary(instance: Instance) -> None:
    instance.ready_team()
    instance.ready_team()
    # Every team provisioned once and still held; what a repeat does is `provision.idempotent`'s.
    held = {
        team_id: instance.observed(team_id)
        for team_id, calls in instance.held.items()
        if calls == 1
    }
    response = instance.status(None)
    listed = response.object().get("teams")
    _expect(
        response.status == 200 and response.text("state") == "ok" and isinstance(listed, list),
        f'the instance summary answered {response}; expected 200 {{"state": "ok", "teams": []}}',
    )
    entries = _entries(response)
    _expect(
        all(_is_uuid(team_id) and state in _STATES for team_id, state in entries),
        "a summary entry is not a team_id with a known state",
    )
    for team_id, (status, state) in held.items():
        if status != 200:
            continue
        states = [listed_state for entry, listed_state in entries if entry == team_id]
        _expect(
            len(states) == 1 and state in ("provisioning", states[0]),
            "a provisioned team is not listed exactly once with its own state",
        )
    for team_id, _ in entries:
        _expect(
            instance.observed(cast("str", team_id))[0] != 404,
            "the summary lists a team whose own status is 404",
        )


def _status_no_secrets(instance: Instance) -> None:
    """Ask for both kinds of answer while teams come up; `Instance` searches each one."""
    for _ in range(2):
        team = _accepted_team(instance)
        instance.status(None)
        instance.set_up(team.team_id, [])
        instance.status(None)


def _reconcile(instance: Instance) -> None:
    """What still holds once every team of the run has come and gone (§4.3-§4.5).

    A team torn down is still absent; a team that got ready and was never torn down is still ready,
    by itself and in the summary.
    """
    for team_id in [t for t, check in instance.gone.items() if check == "teardown.removes"]:
        instance.status(team_id)  # `Instance.status` notes an answer other than 404
        if "teardown.removes" in instance.late:
            break
    for team_id in sorted(instance.ready):
        answer = _answer(instance.status(team_id))
        repeating = answer == (200, "provisioning") and instance.becomes_ready(team_id, [])
        if answer != (200, "ready") and not repeating:
            instance.late.setdefault(
                "status.summary",
                "a team that was ready and never torn down was not ready at the end of the run",
            )
            return
    entries = _entries(instance.status(None))
    for team_id in instance.ready:
        if [state for entry, state in entries if entry == team_id] != ["ready"]:
            instance.late.setdefault(
                "status.summary",
                "a ready team that was never torn down is not listed once, as ready, at the end",
            )
            return


# --- teardown ----------------------------------------------------------------------------


def _teardown_removes(instance: Instance) -> None:
    control = instance.stranger()
    absent = instance.observed(control)  # asked before the run has torn anything down
    team, _ = instance.ready_team()
    instance.ready_team()  # so that the target is not the newest team the instance holds
    response = instance.teardown(team.team_id)
    _expect(
        _answer(response) == (200, "removed"),
        f'teardown answered {response}; expected 200 {{"state": "removed"}}',
    )
    _expect(
        instance.observed(team.team_id) == absent,
        "status still knows the team after its teardown",
    )
    _expect(
        instance.listed(team.team_id) == instance.listed(control),
        "the summary still lists the team after its teardown",
    )


def _teardown_isolates(instance: Instance) -> None:
    team, _ = instance.ready_team()
    other, _ = instance.ready_team()
    entries = instance.listed(other.team_id)
    instance.teardown(team.team_id)
    _expect(
        instance.observed(other.team_id) == (200, "ready")
        and instance.listed(other.team_id) == entries,
        "tearing down one team changed another",
    )


def _teardown_idempotent(instance: Instance) -> None:
    team, _ = instance.ready_team()
    other, _ = instance.ready_team()
    first = instance.teardown(team.team_id)
    if not _accepted(first):
        raise CheckBlocked("teardown did not succeed; see teardown.removes")

    def state() -> tuple[object, ...]:
        return (
            instance.observed(team.team_id),
            instance.listed(team.team_id),
            instance.observed(other.team_id),
            instance.listed(other.team_id),
        )

    settled = state()
    stranger = instance.stranger()
    for label, team_id in (
        ("a second teardown of a team", team.team_id),
        ("a teardown of a never-provisioned team", stranger),
    ):
        again = instance.teardown(team_id)
        _expect(_answer(again) == _answer(first), f"{label} answered {again}, the first {first}")
        _expect(state() == settled, f"{label} changed the state of a team")
    control = instance.stranger()
    _expect(
        (instance.observed(stranger), instance.listed(stranger))
        == (instance.observed(control), instance.listed(control)),
        "a teardown of a never-provisioned team created state for it",
    )


def _reprovision_after_teardown(instance: Instance) -> None:
    team, first = instance.ready_team()
    if not _accepted(instance.teardown(team.team_id)):
        raise CheckBlocked("teardown did not succeed; see teardown.removes")
    instance.observed(team.team_id)  # its 404 is what makes the framework provision again (§4.3)
    response = instance.provision(team)
    _expect(
        _answer(response) == _answer(first),
        f"provisioning a torn-down team again answered {response} with "
        f"{_named(response.text('state'))}, the first time {first}",
    )
    _expect(instance.becomes_ready(team.team_id, []), "a torn-down team did not get ready again")


# --- errors (§4.6) -----------------------------------------------------------------------


def _bad_provisions(mock: FrameworkMock) -> Iterator[tuple[str, bytes]]:
    def fresh() -> dict[str, Any]:
        return json.loads(mock.new_team().body)

    yield "an unparseable body", b"{not json"
    yield "a JSON array", b"[]"
    paths: list[tuple[str | int, ...]] = [
        ("team_id",),
        ("team_handle",),
        ("players",),
        ("rewards",),
        ("players", 0, "user_id"),
        ("players", 0, "handle"),
    ]
    slots: dict[str, dict[str, Any]] = fresh()["rewards"]
    for name in slots:
        paths += [("rewards", name, key) for key in ("type", "direction", "value")]
    if mock.calls_back:
        paths += [("callback",), ("callback", "url"), ("callback", "token")]
    for path in paths:
        body = fresh()
        node: Any = body
        for part in path[:-1]:
            node = node[part]
        del node[path[-1]]
        yield f"a body without {'.'.join(str(p) for p in path)}", json.dumps(body).encode()

    def changed(label: str, path: tuple[str | int, ...], value: object) -> tuple[str, bytes]:
        body = fresh()
        node: Any = body
        for part in path[:-1]:
            node = node[part]
        node[path[-1]] = value
        return label, json.dumps(body).encode()

    yield changed("a team_id that is not a UUID", ("team_id",), "not-a-uuid")
    yield changed("a user_id that is not a UUID", ("players", 0, "user_id"), "not-a-uuid")
    unknown = {"type": "api_key", "direction": "produces", "value": "x"}
    yield changed("an unknown reward type", ("rewards", next(iter(slots), "extra_slot")), unknown)
    for name, entry in slots.items():
        value: Any = entry["value"]
        direction: str = entry["direction"]
        opposite = "produces" if direction == "consumes" else "consumes"
        other = "ssh_keypair" if entry["type"] == "token" else "token"
        yield changed(f"{name} with an unknown direction", ("rewards", name, "direction"), "both")
        yield changed(f"{name} with the other direction", ("rewards", name, "direction"), opposite)
        yield changed(f"{name} as a {other}", ("rewards", name), reward(other, direction)[0])
        if entry["type"] == "token":
            yield changed(f"{name} with a value that is no string", ("rewards", name, "value"), {})
        else:
            for key in value:
                rest = {k: v for k, v in value.items() if k != key}
                yield changed(f"{name} without value.{key}", ("rewards", name, "value"), rest)
                yield changed(
                    f"{name} with value.{key} null", ("rewards", name, "value", key), None
                )
        if entry["direction"] == "consumes":  # every `consumes` slot is always present (§6)
            body = fresh()
            del body["rewards"][name]
            yield f"a body without the consumed reward {name}", json.dumps(body).encode()


def _errors_provision_payload(instance: Instance) -> None:
    for label, body in _bad_provisions(instance.mock):
        response = instance.provision_body(body)
        _expect(response.status == 400, f"{label} answered {response}; expected 400")


def _errors_teardown_payload(instance: Instance) -> None:
    for label, body in (
        ("an unparseable body", b"{not json"),
        ("a JSON array", b"[]"),
        ("a body without team_id", b"{}"),
        ("a team_id that is not a UUID", b'{"team_id": "not-a-uuid"}'),
    ):
        response = instance.teardown_body(body)
        _expect(response.status == 400, f"{label} answered {response}; expected 400")


def _errors_status_team_id(instance: Instance) -> None:
    response = instance.status("not-a-uuid")
    _expect(response.status == 400, f"a team_id that is not a UUID answered {response}")


# --- identity headers on lifecycle paths (§4.1) --------------------------------------------


def _headers_identity_ignored(instance: Instance) -> None:
    named, _ = instance.ready_team()  # also shows that a plain provision works

    team = instance.mock.new_team()
    stranger = instance.stranger()
    response = instance.provision(team, {"X-Team-Id": stranger})
    _expect(
        _accepted(response)
        and instance.becomes_ready(team.team_id, [])
        and instance.observed(stranger) == instance.observed(instance.stranger()),
        "provision took the team from X-Team-Id instead of the body",
    )

    header = {"X-Team-Id": named.team_id}

    def shown(answer: Response) -> tuple[object, ...]:
        return (answer.status, answer.text("team_id"), answer.text("state"))

    def listing(answer: Response) -> tuple[object, ...]:
        ids = sorted(team_id or "" for team_id, _ in _entries(answer))
        return (answer.status, answer.text("state"), ids)

    _expect(
        shown(instance.status(team.team_id, header)) == shown(instance.status(team.team_id)),
        "status?team_id= took the team from X-Team-Id",
    )
    _expect(
        listing(instance.status(None, header)) == listing(instance.status(None)),
        "status without team_id took a team from X-Team-Id",
    )

    plain, bystander = instance.ready_team()[0], instance.ready_team()[0]
    target, header_team = instance.ready_team()[0], instance.ready_team()[0]
    instance.teardown(plain.team_id)
    wanted = (instance.observed(plain.team_id), instance.observed(bystander.team_id))
    instance.teardown(target.team_id, {"X-Team-Id": header_team.team_id})
    _expect(
        (instance.observed(target.team_id), instance.observed(header_team.team_id)) == wanted,
        "teardown took the team from X-Team-Id instead of the body",
    )


# --- the solved callback (§5) ------------------------------------------------------------

_CALLBACK_CHECKS = (
    "callback.not_before_solve",
    "callback.delivery",
    "callback.once",
    "callback.second_team",
)


def _callback(
    instance: Instance, listener: CallbackListener, solve: Solve
) -> Callable[[], list[Result]]:
    """One scenario, four judgements: team A wins twice over, then team B wins.

    Drives the solves now and returns the judgement to make when the run is over: a report sent
    again during a later check is still a repeat.
    """
    settings = instance.settings
    results = {
        name: Result(name, Outcome.BLOCKED, "no correct delivery for the first team")
        for name in _CALLBACK_CHECKS
    }

    def judge(name: str, failure: str) -> None:
        results[name] = Result(name, Outcome.FAIL if failure else Outcome.PASS, failure)

    def stray(count: int) -> str:
        return (
            f"{count} request(s) were not a POST to the solving team's callback.url "
            "with exactly its token"
        )

    first, _ = instance.ready_team()
    second, _ = instance.ready_team()
    time.sleep(settings.quiet_window)
    early = len(listener.received())

    def not_before_solve(later: Sequence[Delivery]) -> None:
        unsolved = any(not (d.concerns(first) or d.concerns(second)) for d in later)
        judge(
            "callback.not_before_solve",
            "a callback arrived before any solve"
            if early
            else "a callback arrived for a team nobody had solved"
            if unsolved
            else "",
        )

    def undelivered(failure: str) -> Callable[[], list[Result]]:
        judge("callback.delivery", failure)
        not_before_solve([])
        return lambda: list(results.values())

    try:
        solve(first, first.players[0])
    except SolveFailed as error:
        return undelivered(str(error))
    listener.wait_for(
        lambda received: any(d.reports(first) for d in received[early:]),
        settings.callback_timeout,
    )
    # The first win has to be reported before anyone else wins: a team may have only one winner.
    received = listener.received()[early:]
    if not any(d.reports(first) for d in received):
        silent = f"no callback within {settings.callback_timeout:g} s of the first win"
        return undelivered(stray(len(received)) if received else silent)

    second_player_failure = ""
    try:
        solve(first, first.players[1])
    except SolveFailed as error:
        second_player_failure = str(error)
    time.sleep(settings.quiet_window)

    mark = len(listener.received())
    second_team_failure = ""
    try:
        solve(second, second.players[0])
    except SolveFailed as error:
        second_team_failure = str(error)
    else:
        listener.wait_for(
            lambda later: any(d.concerns(second) for d in later[mark:]), settings.callback_timeout
        )
        time.sleep(settings.quiet_window)
    end = len(listener.received())

    def verdict() -> list[Result]:
        ledger = listener.received()
        while_first, while_second, late = ledger[early:mark], ledger[mark:end], ledger[end:]
        of_second = sum(d.reports(second) for d in ledger[mark:])
        of_first = sum(d.reports(first) for d in (*while_first, *late))
        # A's report sent again while B wins repeats A's solve when B's own report came too; when
        # it did not, A's credentials were used in place of B's, which is `callback.second_team`'s.
        if of_second:
            of_first += sum(d.reports(first) for d in while_second)

        strays = sum(not d.reports(first) for d in while_first)
        strays += sum(not (d.reports(first) or d.concerns(second)) for d in while_second)
        strays += sum(d.concerns(first) and not d.reports(first) for d in late)
        judge("callback.delivery", stray(strays) if strays else "")
        repeats = max(of_first, of_second)
        judge(
            "callback.once",
            second_player_failure
            or (f"one team's solve was reported {repeats} times" if repeats > 1 else ""),
        )
        good = of_second and all(d.reports(second) for d in ledger[mark:] if d.concerns(second))
        judge(
            "callback.second_team",
            second_team_failure or ("" if good else "the second team's solve was not reported"),
        )
        not_before_solve(late)
        return list(results.values())

    return verdict


# --- the run -----------------------------------------------------------------------------

_CHECKS: tuple[tuple[str, Callable[[Instance], None]], ...] = (
    ("credential.provision", _credential_provision),
    ("credential.status", _credential_status),
    ("credential.teardown", _credential_teardown),
    ("provision.accepted", _provision_accepted),
    ("provision.ready", _provision_ready),
    ("provision.idempotent", _provision_idempotent),
    ("status.team", _status_team),
    ("status.unknown_team", _status_unknown_team),
    ("status.summary", _status_summary),
    ("status.no_secrets", _status_no_secrets),
    ("teardown.removes", _teardown_removes),
    ("teardown.isolates", _teardown_isolates),
    ("teardown.idempotent", _teardown_idempotent),
    ("reprovision.after_teardown", _reprovision_after_teardown),
    ("errors.provision_payload", _errors_provision_payload),
    ("errors.teardown_payload", _errors_teardown_payload),
    ("errors.status_team_id", _errors_status_team_id),
    ("headers.identity_ignored", _headers_identity_ignored),
)
# What cannot be judged on an instance where no team ever becomes ready. The run decides that
# once, so that such a check is BLOCKED whatever it would have concluded by itself.
_NEED_A_READY_TEAM = frozenset(
    {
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
)


def _blocked(names: Sequence[str], reason: str) -> list[Result]:
    return [Result(name, Outcome.BLOCKED, reason) for name in names]


def _no_ready_team(instance: Instance) -> str:
    """Why no team can be made ready, or nothing when one can."""
    try:
        instance.ready_team()
    except CheckBlocked as blocked:
        return str(blocked)
    return ""


def _judge(name: str, check: Callable[[Instance], None], instance: Instance) -> Result:
    try:
        check(instance)
    except CheckFailed as failure:
        return Result(name, Outcome.FAIL, str(failure))
    except CheckBlocked as blocked:
        return Result(name, Outcome.BLOCKED, str(blocked))
    return Result(name, Outcome.PASS)


def _comes_up(client: Client, settings: Settings) -> bool:
    """Wait for any answer that is not a 5xx; what it says is the health check's business."""
    deadline = time.monotonic() + settings.startup_timeout
    while client.send("GET", "/internal/health", None, {}).transient:
        if time.monotonic() >= deadline:
            return False
        time.sleep(settings.poll_interval)
    return True


def run_checks(
    manifest: dict[str, Any],
    settings: Settings,
    produces: Sequence[str] | None = None,
    solve: Solve | None = None,
) -> list[Result]:
    """Run every check against the minigame at `settings.base_url`.

    `manifest` has passed `validate_minigame`. `produces` selects the wired slots, all of them by
    default. `solve` drives one player of one team to the win and is required for a callback game.
    Raises `ValueError` for anything that keeps the run from starting.
    """
    wired = wired_produces(manifest, produces)
    calls_back = manifest.get("solve_mode", "flag") == "callback"
    if calls_back and solve is None:
        raise ValueError("a callback game needs --solve-command: nothing else can win it")
    client = Client(settings.base_url, settings.request_timeout, settings.retry_delay)
    try:
        listening = (
            CallbackListener(
                settings.callback_bind,
                settings.callback_port,
                settings.callback_host or settings.callback_bind,
            )
            if calls_back
            else nullcontext()
        )
    except OSError as error:
        raise ValueError(f"the callback listener cannot start: {error}") from error

    with listening as listener:
        mock = FrameworkMock(manifest, wired, listener.url if listener else "")
        instance = Instance(client, mock, settings)
        if not _comes_up(client, settings):
            unreachable = f"no answer from health within {settings.startup_timeout:g} s"
            others = [name for name, _ in _CHECKS] + list(_CALLBACK_CHECKS if calls_back else ())
            return [Result("health", Outcome.FAIL, unreachable), *_blocked(others, unreachable)]
        results = [_judge("health", _health, instance)]
        instance.stuck = stuck = _no_ready_team(instance)
        verdict: Callable[[], list[Result]] | None = None
        if listener and solve:
            try:
                verdict = _callback(instance, listener, solve)
            except CheckBlocked as blocked:
                results += _blocked(_CALLBACK_CHECKS, str(blocked))
        for name, check in _CHECKS:
            if stuck and name in _NEED_A_READY_TEAM:
                results += _blocked((name,), stuck)
            else:
                results.append(_judge(name, check, instance))
        _reconcile(instance)
        if verdict:
            results[1:1] = verdict()  # listed after health, judged once nothing else can arrive
        results = [
            Result(r.name, Outcome.FAIL, instance.breaches[r.name])
            if r.name in instance.breaches and r.outcome is not Outcome.FAIL
            else r
            for r in results
        ]
        if all(r.outcome is not Outcome.FAIL for r in results):
            results = [
                Result(r.name, Outcome.FAIL, instance.late[r.name])
                if r.name in instance.late
                else r
                for r in results
            ]
    return results

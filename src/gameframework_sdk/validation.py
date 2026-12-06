import json
from collections.abc import Collection, Iterable, Iterator
from importlib.resources import files
from typing import Any, Protocol

from jsonschema import Draft202012Validator

# §3.4 check 14: the floor of the installation's reserved host labels, fixed
# by the contract itself — the callback ingress lives at
# `callback.<event_domain>` (§4.3), so a minigame publishing under that label
# would shadow the solve channel on any installation. The rest of the list is
# installation configuration and reaches `validate_event` through its caller,
# the same way referenced manifests reach it through the resolver.
RESERVED_HOST_LABELS = frozenset({"callback"})


class MinigameResolver(Protocol):
    """Supplies the minigame manifests referenced by an `event.yaml`.

    §3.4 makes the SDK the single canonical validation pipeline, including
    the checks that compare an event against a *referenced* manifest. Those
    checks need a second input, and where it comes from differs per call
    site — the registry catalog in registry CI, the local artifact store in
    the core's import/dry-run, the working directory in an author's editor.
    Each caller implements this interface against its own source; the
    algorithm above it is the same one everywhere.
    """

    def resolve(self, minigame_id: str, version_range: str) -> dict[str, Any] | None:
        """Return the manifest for `minigame_id` satisfying `version_range`.

        Returns `None` when the source holds no such manifest — either the
        id is unknown or no version of it satisfies the range. **The
        resolver owns version-range matching**: the schemas enforce the
        fixed range grammar `>=A.B,<C.D` (§2.1, decided 2026-08-07), but
        whether any existing version satisfies the range is a question only
        the source that knows which versions exist can answer.
        """


def _schema(name: str) -> dict[str, Any]:
    return json.loads((files("gameframework_sdk") / "schemas" / name).read_text())


def _path_part_key(part: object) -> tuple[int, int, str]:
    """Order the parts of an error path: numbers, then other keys, then strings.

    YAML builds mapping keys of any scalar type (`no` is `False`, `1` is an
    int, `1.5` a float), so one position of two error paths can hold a str and
    something else, which Python refuses to compare. Numbers keep their
    numeric order, so list indices still sort as they always did.
    """
    if isinstance(part, str):
        return (1, 0, part)
    return (0, part if isinstance(part, int) else 0, str(part))


def _schema_errors(schema_file: str, manifest: dict[str, Any]) -> list[str]:
    validator = Draft202012Validator(_schema(schema_file))
    # jsonschema ships no type information for `iter_errors`: its overloads
    # resolve to Unknown under strict, which says something about that package
    # and nothing about this code. Suppressed at the one call site rather than
    # by relaxing the rule for `src`.
    raw = validator.iter_errors(manifest)  # pyright: ignore[reportUnknownMemberType]
    return [
        f"{'/'.join(str(p) for p in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(raw, key=lambda e: [_path_part_key(p) for p in e.absolute_path])
    ]


def _duplicates(items: Iterable[Any]) -> list[Any]:
    seen: set[Any] = set()
    dupes: set[Any] = set()
    for item in items:
        (dupes if item in seen else seen).add(item)
    return sorted(dupes, key=str)


def _tcp_ports(minigame: dict[str, Any]) -> list[int]:
    """The TCP container ports of a minigame, main container first.

    §3.4: every check that reads `tcp_ports` — 11, 13 and 15 — reads the main
    container's list and the companion's together (§2.1, ADR-0022).
    """
    companion: dict[str, Any] = minigame.get("companion", {})
    return [p["port"] for c in (minigame, companion) for p in c.get("tcp_ports", [])]


def _companion_errors(manifest: dict[str, Any]) -> list[str]:
    """§2.1 / §3.4: the two-container rules that compare sibling values.

    The two the schema can express — `alias` only beside a `companion`, and no
    second web surface — are in the schema. Only TCP container ports are unique
    across the containers: a companion port may equal the main container's
    `http.port`, and `companion.http_port` may equal any main-container port,
    because the two containers have separate port spaces.
    """
    companion: dict[str, Any] | None = manifest.get("companion")
    if companion is None:
        return []

    main_tcp = {p["port"] for p in manifest.get("tcp_ports", [])}
    tcp = [p["port"] for p in companion.get("tcp_ports", [])]
    errors = [f"companion/tcp_ports: duplicate port {p}" for p in _duplicates(tcp)]
    errors += [
        f"companion/tcp_ports: port {p} is also declared in tcp_ports"
        for p in sorted(main_tcp.intersection(tcp))
    ]
    if companion.get("http_port") in tcp:
        errors.append(
            f"companion/http_port: port {companion['http_port']} "
            "is also declared in companion/tcp_ports"
        )
    alias = companion.get("alias", "companion")
    if alias == manifest.get("alias", "main"):
        errors.append(f"companion/alias: '{alias}' is also the alias")
    return errors


def _slot_errors(challenge: dict[str, Any], minigame: dict[str, Any]) -> list[str]:
    """§3.4 checks 2-4, plus the event half of check 12.

    The manifest owns the reward names in both directions (§2.1), so this
    reads as "does the event speak the minigame's vocabulary": every wired
    name must be a slot the manifest declares, every `consumes` slot must be
    wired (§3.2), and a wired `produces` type must equal the declared one.
    The converse of check 3 is deliberately absent — a `produces` slot the
    event leaves unwired is legal and simply unused — with one exception:
    a `flag` game's token slot (check 12). Under `solve_mode: flag` (the
    default) that slot is the flag the game shows, and the framework, not
    another challenge, is what consumes it — so check 5 never notices it
    missing, and an event that leaves it unwired ships a game whose solve
    nobody can submit.
    """
    cid, mid = challenge["id"], minigame["id"]
    wiring: dict[str, Any] = challenge.get("rewards", {})
    slots: dict[str, Any] = minigame.get("rewards", {})
    errors: list[str] = []

    declared = {r["name"] for r in slots.get("consumes", [])}
    wired = {r["name"] for r in wiring.get("consumes", [])}
    errors += [
        f"challenges/{cid}: consumed reward '{n}' is not a consumes slot of minigame '{mid}'"
        for n in sorted(wired - declared)
    ]
    errors += [
        f"challenges/{cid}: minigame '{mid}' consumes slot '{n}' is not wired"
        for n in sorted(declared - wired)
    ]

    produces = {r["name"]: r["type"] for r in slots.get("produces", [])}
    for r in wiring.get("produces", []):
        if r["name"] not in produces:
            errors.append(
                f"challenges/{cid}: produced reward '{r['name']}' "
                f"is not a produces slot of minigame '{mid}'"
            )
        elif r["type"] != produces[r["name"]]:
            errors.append(
                f"challenges/{cid}: produced reward '{r['name']}' has type '{r['type']}', "
                f"minigame '{mid}' declares '{produces[r['name']]}'"
            )

    if minigame.get("solve_mode", "flag") == "flag":
        token_slot = next((n for n, t in produces.items() if t == "token"), None)
        wired_produces = {r["name"] for r in wiring.get("produces", [])}
        if token_slot is not None and token_slot not in wired_produces:
            errors.append(
                f"challenges/{cid}: minigame '{mid}' declares solve_mode 'flag' "
                f"but its token slot '{token_slot}' is not wired"
            )
    return errors


def _player_facing_label_errors(challenge: dict[str, Any], minigame: dict[str, Any]) -> list[str]:
    """§3.4 check 14, the `player_facing` clause.

    A minigame with no web surface at all — `http.player_facing: false` and no
    `companion.http_port` — publishes no HTTP router (§2.1), so an authored
    `host_label` describes a route that will not exist. The author is told at
    import rather than discovering it when a team cannot reach the address the
    story sends them to.

    Only an **explicit** label is refused. The default — the minigame id — is
    applied as always and simply resolves to no hostname, so a headless game
    needs no manifest change to be usable in an event.
    """
    if "host_label" not in challenge["minigame"]:
        return []
    if minigame.get("http", {}).get("player_facing", True):
        return []
    if "http_port" in minigame.get("companion", {}):
        return []
    return [
        f"challenges/{challenge['id']}: minigame '{minigame['id']}' declares "
        f"http.player_facing false and publishes no HTTP router, so host_label "
        f"'{challenge['minigame']['host_label']}' names no route"
    ]


def _dependency_cycle(challenges: list[dict[str, Any]], produced: dict[str, str]) -> str | None:
    """§3.4 check 10: the first cycle in the combined dependency graph.

    Edges point predecessor → dependent, from both sources: an explicit
    `depends_on` entry, and a consumed reward name resolved through
    `produced` to the challenge that produces it. Only edges that are
    themselves valid are added — an unknown or self-referential dependency
    is already reported by checks 5-6, and feeding it in here would report
    the same mistake twice under a second name.
    """
    ids = {c["id"] for c in challenges}
    adjacency: dict[str, list[str]] = {c["id"]: [] for c in challenges}
    for c in challenges:
        cid = c["id"]
        sources = [d for d in c.get("depends_on", []) if d in ids and d != cid]
        sources += [
            produced[r["name"]]
            for r in c.get("rewards", {}).get("consumes", [])
            if produced.get(r["name"], cid) != cid
        ]
        for source in sources:
            if cid not in adjacency[source]:
                adjacency[source].append(cid)

    visited: dict[str, bool] = {}  # id -> still on the current path
    path: list[str] = []

    def walk(node: str) -> list[str] | None:
        visited[node] = True
        path.append(node)
        for nxt in adjacency[node]:
            if visited.get(nxt):
                return path[path.index(nxt) :] + [nxt]
            if nxt not in visited:
                found = walk(nxt)
                if found:
                    return found
        path.pop()
        visited[node] = False
        return None

    for c in challenges:
        if c["id"] not in visited:
            found = walk(c["id"])
            if found:
                return " -> ".join(found)
    return None


def _placeholders(text: str) -> Iterator[tuple[str, str | None]]:
    """Yield every `{{...}}` in `text` as `(raw, body)`.

    An unterminated `{{` yields `(rest_of_text, None)` and ends the scan:
    once a delimiter is unbalanced, everything after it is one unparsable
    run, and reporting each following brace pair separately would bury the
    real mistake under its consequences.
    """
    index = 0
    while True:
        start = text.find("{{", index)
        if start < 0:
            return
        end = text.find("}}", start + 2)
        if end < 0:
            yield text[start:], None
            return
        yield text[start : end + 2], text[start + 2 : end]
        index = end + 2


def _parse_reference(body: str) -> tuple[str | None, str, int | None] | None:
    """Parse a placeholder body into `(minigame_id, attribute, container_port)`.

    `minigame_id` is `None` for the short form, which the caller resolves
    against the challenge the text belongs to; `attribute` is empty for the
    player/team variables, which need no resolution at all. Returns `None`
    for anything the grammar does not define — including whitespace inside
    the delimiters, so that one spelling is the only spelling.

    The segment after `minigame` is the attribute when it is exactly `host`
    or `port`, and a minigame id otherwise. A game whose id is literally
    `host` or `port` is therefore unaddressable in the qualified form; that
    falls out as an unknown placeholder rather than a silent guess (§3.2).
    """
    if body in ("player.handle", "team.handle"):
        return None, "", None

    parts = body.split(".")
    if parts[0] != "minigame":
        return None
    rest = parts[1:]

    minigame_id = None
    if rest and rest[0] not in ("host", "port"):
        minigame_id, rest = rest[0], rest[1:]
    if not rest or rest[0] not in ("host", "port"):
        return None
    attribute, rest = rest[0], rest[1:]

    if not rest:
        return minigame_id, attribute, None
    # `str.isdigit` also takes superscripts (which `int` refuses) and every
    # script's digits (which `int` reads as their ASCII value); the grammar
    # knows only 0-9.
    if attribute != "port" or len(rest) != 1 or not (rest[0].isascii() and rest[0].isdigit()):
        return None
    return minigame_id, attribute, int(rest[0])


def _placeholder_errors(
    manifest: dict[str, Any],
    challenges: list[dict[str, Any]],
    resolved: dict[str, dict[str, Any]],
) -> list[str]:
    """§3.4 check 13: access placeholders in `story` and `challenges[].text`.

    A host port is allocated when the run is created, long after these texts
    were written (§4.1), so the text carries a placeholder and the framework
    substitutes it per team as it serves it. **Every language of every map**
    is checked: a placeholder correct in `en` and misspelled in `de` is a
    broken text for German-speaking players only.

    The short form `{{minigame.port}}` is accepted only in a challenge text,
    where that challenge's own `minigame.id` is the scope — check 9 keeps
    the reference unique within the event, so it has exactly one meaning.
    The story belongs to no challenge and must name its minigame.

    `host` and `port` both address the TCP tier and only the TCP tier, so
    both are rejected against a manifest declaring no `tcp_ports` (§3.2):
    there is no published port, and the host placeholder would render the
    installation's player-facing TCP host, which is not where an HTTP-only
    game lives. That half — and whether a container-port suffix is required
    or valid — needs the referenced manifest and is skipped when none was
    resolved, exactly as checks 1-4 are.
    """
    event_minigames = {c["minigame"]["id"] for c in challenges}
    texts: list[tuple[str, dict[str, str], str | None]] = [("story", manifest["story"], None)]
    texts += [(f"challenges/{c['id']}/text", c["text"], c["minigame"]["id"]) for c in challenges]

    errors: list[str] = []
    for where, language_map, scope in texts:
        for language, text in language_map.items():
            at = f"{where}/{language}"
            for raw, body in _placeholders(text):
                if body is None:
                    errors.append(f"{at}: unterminated placeholder '{raw}'")
                    continue
                reference = _parse_reference(body)
                if reference is None:
                    errors.append(f"{at}: unknown placeholder '{raw}'")
                    continue

                minigame_id, attribute, container_port = reference
                if not attribute:  # player.handle / team.handle
                    continue
                if minigame_id is None:
                    if scope is None:
                        errors.append(
                            f"{at}: placeholder '{raw}' must name its minigame — "
                            "the story has no challenge scope"
                        )
                        continue
                    minigame_id = scope
                elif minigame_id not in event_minigames:
                    errors.append(
                        f"{at}: placeholder '{raw}' names minigame '{minigame_id}', "
                        "which no challenge in this event references"
                    )
                    continue

                referenced = resolved.get(minigame_id)
                if referenced is None:
                    continue
                declared = _tcp_ports(referenced)
                if not declared:
                    errors.append(
                        f"{at}: placeholder '{raw}' reads the TCP tier, but minigame "
                        f"'{minigame_id}' declares no tcp_ports"
                    )
                elif attribute != "port":
                    continue
                elif container_port is None and len(declared) > 1:
                    errors.append(
                        f"{at}: placeholder '{raw}' is ambiguous — minigame "
                        f"'{minigame_id}' declares container ports "
                        f"{', '.join(str(p) for p in declared)}"
                    )
                elif container_port is not None and container_port not in declared:
                    errors.append(
                        f"{at}: placeholder '{raw}' names container port {container_port}, "
                        f"which minigame '{minigame_id}' does not declare"
                    )
    return errors


def _addresses_port(text: str, minigame_id: str, scope: str | None) -> bool:
    """Whether `text` carries a `port` placeholder resolving to `minigame_id`.

    `scope` is the minigame a bare `{{minigame.port}}` resolves against: the
    challenge's own game inside a challenge text, and `None` in the story,
    which belongs to no challenge and has to name its minigame (§3.2). A
    malformed or unknown placeholder addresses nothing and is reported by
    check 13 rather than here.
    """
    for _, body in _placeholders(text):
        reference = _parse_reference(body) if body is not None else None
        if reference is None:
            continue
        named, attribute, _ = reference
        if attribute == "port" and (named or scope) == minigame_id:
            return True
    return False


def _tcp_address_errors(
    manifest: dict[str, Any],
    challenges: list[dict[str, Any]],
    resolved: dict[str, dict[str, Any]],
) -> list[str]:
    """§3.4 check 15: a game with a TCP tier must be addressed by some text.

    Check 13 bounds the placeholders an author *wrote*; this one requires
    that one exists. A minigame's published port is allocated at the run
    preflight and reaches the player through the authored text and nothing
    else — the UI shows no link, no button and no connection panel
    (Concept §1) — so a challenge that never names it leaves the team with no
    way to reach the game at all.

    That is a different failure from a hidden HTTP host label, which the
    story is *meant* to give away as part of the puzzle: a label can be
    reasoned out of the narrative, a port allocated per run cannot be
    reasoned out of anything.

    Checked **per language of the challenge text**, against that text and the
    story's entry for the same language: a connection line present in `en` and
    forgotten in `de` strands German-speaking teams exactly as a misspelled
    placeholder does. `{{minigame.host}}` does not satisfy it — one
    player-facing TCP host serves the whole installation and an organizer can
    give it out once, whereas the port cannot be known before the run exists.

    Needs the referenced manifest, so it is skipped with checks 1-4 when no
    resolver was supplied.
    """
    story: dict[str, str] = manifest["story"]
    errors: list[str] = []
    for challenge in challenges:
        minigame_id = challenge["minigame"]["id"]
        referenced = resolved.get(minigame_id)
        if referenced is None or not _tcp_ports(referenced):
            continue
        for language, text in challenge["text"].items():
            if _addresses_port(text, minigame_id, minigame_id):
                continue
            if _addresses_port(story.get(language, ""), minigame_id, None):
                continue
            errors.append(
                f"challenges/{challenge['id']}/text/{language}: minigame "
                f"'{minigame_id}' declares tcp_ports, but neither this text nor "
                f"the story carries a port placeholder for it"
            )
    return errors


def validate_minigame(manifest: dict[str, Any]) -> list[str]:
    """Validate a parsed minigame.yaml: JSON Schema + intra-document checks.

    The §2.1 rules layered on top of the schema pass are the ones JSON
    Schema cannot express: they compare sibling values against each other
    rather than constraining a single instance location.

    - `http.port` must differ from every `tcp_ports[].port`, and
      `tcp_ports[].port` is unique within `tcp_ports` — "one port serves
      exactly one tier".
    - `rewards.produces[].name` and `rewards.consumes[].name` are each
      unique within their own array. §6 makes the reward name the join key
      between an event and this manifest, so one name bound to two types
      would make §3.4's reward-type check nondeterministic.
    - the two-container rules that compare sibling values
      (`_companion_errors`).

    §3.4's check 11 is here for the same reason — it reads two fields of
    this one document against each other: `solve_mode: callback` is
    rejected beside a TCP port on either container, because a team shares one
    injected credential by design, so a callback from an SSH box cannot say
    which person earned it.

    §3.4's **check 12 is not here**, deliberately. Its manifest half —
    exactly one `rewards.produces[]` slot of type `token` when `solve_mode`
    resolves to `flag` (the default), at most one otherwise — is a *schema*
    check per §2.1, and the schema expresses it: `maxContains` caps it and a
    root-level conditional supplies the floor. Stating it a second time here
    would be unreachable code behind the schema pass above, and a second
    wording of one rule is the thing that later disagrees with itself. The
    event half of check 12 — that an event actually wires that slot — lives
    in `_slot_errors`, because only there is there an event.
    """
    errors = _schema_errors("minigame.schema.json", manifest)
    if errors:
        return errors

    tcp_ports = [p["port"] for p in manifest.get("tcp_ports", [])]
    errors += [f"tcp_ports: duplicate port {p}" for p in _duplicates(tcp_ports)]
    http_port = manifest["http"]["port"]
    if http_port in tcp_ports:
        errors.append(f"http/port: port {http_port} is also declared in tcp_ports")

    rewards = manifest.get("rewards", {})
    for slot in ("consumes", "produces"):
        names = [r["name"] for r in rewards.get(slot, [])]
        errors += [f"rewards/{slot}: duplicate reward name '{n}'" for n in _duplicates(names)]

    errors += _companion_errors(manifest)
    if _tcp_ports(manifest) and manifest.get("solve_mode", "flag") == "callback":
        errors.append("solve_mode: 'callback' is not allowed for a minigame declaring tcp_ports")
    return errors


def validate_event(
    manifest: dict[str, Any],
    resolver: MinigameResolver | None = None,
    reserved_host_labels: Collection[str] = (),
) -> list[str]:
    """Validate a parsed event.yaml: JSON Schema + referential checks.

    Cycle detection over the combined explicit and reward-derived
    dependency edges (sdk-contract-v1.md §3.4 check 10) happens here. Both
    edge sets are fully determined by this one document: `depends_on` gives
    the explicit edges, and a consumed reward name maps to its producing
    challenge (check 5) to give the derived ones. Only the first cycle
    found is reported — a cycle makes the rest of the graph's ordering
    meaningless, so listing more of them helps nobody.

    Referential checks 1-4 (resolving `challenges[].minigame.id`/`.version`
    and reward slot names/types against the *referenced minigame manifest*)
    need a second document, which arrives through `resolver` — see
    `MinigameResolver`. Without one they are skipped and every other check
    still runs, because an author editing an `event.yaml` with no catalog
    at hand should still get the rest of the pipeline.

    Every manifest the resolver returns is itself run through
    `validate_minigame`, and its errors are reported here as
    `minigame '<id>': <error>`: a resolver hands over whatever it has stored,
    and the checks below read fields only a valid manifest is sure to carry.
    One that fails is treated like one that does not resolve for every check
    that would read it.

    Check 14 (host labels) runs over the *effective* labels — an explicit
    `host_label` or the `minigame.id` default (§3.2): unique within the
    event, and none of the installation's reserved labels. The reserved
    list is installation configuration handed in by the caller like the
    resolver is; `RESERVED_HOST_LABELS` is the contract's floor and is
    refused with or without a caller-supplied list. Two challenges sharing
    a minigame id share its defaulted label too — check 9 already names
    that mistake, so it is not reported again as a duplicate label. Its
    third clause — an **explicit** label against a minigame with no web
    surface at all, which publishes no HTTP router for the label to name —
    does need the referenced manifest, so it travels through `resolver` with
    checks 1-4 and is skipped without one.

    Check 13 validates the access placeholders in `story` and
    `challenges[].text` (`_placeholder_errors`). It straddles the same line:
    its grammar and event-scope half needs only this document, while the
    part reading a referenced manifest's `tcp_ports` is skipped along with
    checks 1-4 when no resolver is given.

    Check 15 (`_tcp_address_errors`) is the mirror of that: where check 13
    asks whether the placeholders present are correct, it asks whether a
    challenge running a `tcp_ports` game carries one at all. It reads the
    referenced manifest and therefore travels with checks 1-4 as well.
    """
    errors = _schema_errors("event.schema.json", manifest)
    if errors:
        return errors

    challenges = manifest["challenges"]
    ids = [c["id"] for c in challenges]
    errors += [f"challenges: duplicate challenge id '{i}'" for i in _duplicates(ids)]
    errors += [
        f"challenges: duplicate order {o}" for o in _duplicates(c["order"] for c in challenges)
    ]
    duplicate_minigame_ids = _duplicates(c["minigame"]["id"] for c in challenges)
    errors += [f"challenges: duplicate minigame id '{m}'" for m in duplicate_minigame_ids]

    labels = {c["id"]: c["minigame"].get("host_label", c["minigame"]["id"]) for c in challenges}
    errors += [
        f"challenges: duplicate host label '{label}'"
        for label in _duplicates(labels.values())
        if label not in duplicate_minigame_ids
    ]
    reserved = RESERVED_HOST_LABELS.union(reserved_host_labels)
    errors += [
        f"challenges/{cid}: host label '{label}' is reserved by the installation"
        for cid, label in labels.items()
        if label in reserved
    ]

    produced: dict[str, str] = {}
    for c in challenges:
        for dep in c.get("depends_on", []):
            if dep == c["id"]:
                errors.append(f"challenges/{c['id']}: depends on itself")
            elif dep not in ids:
                errors.append(f"challenges/{c['id']}: depends_on unknown challenge '{dep}'")
        for r in c.get("rewards", {}).get("produces", []):
            if r["name"] in produced:
                errors.append(f"challenges/{c['id']}: reward '{r['name']}' produced more than once")
            produced[r["name"]] = c["id"]

    for c in challenges:
        consumed = [r["name"] for r in c.get("rewards", {}).get("consumes", [])]
        errors += [
            f"challenges/{c['id']}: reward '{n}' consumed more than once"
            for n in _duplicates(consumed)
        ]
        for r in c.get("rewards", {}).get("consumes", []):
            name = r["name"]
            if name not in produced:
                errors.append(
                    f"challenges/{c['id']}: consumed reward '{name}' not produced by any challenge"
                )
            elif produced[name] == c["id"]:
                errors.append(f"challenges/{c['id']}: consumed reward '{name}' produced by itself")

    resolved: dict[str, dict[str, Any]] = {}
    own_errors: dict[str, list[str]] = {}  # per distinct minigame id, validated once
    if resolver is not None:
        for c in challenges:
            ref = c["minigame"]
            referenced = resolver.resolve(ref["id"], ref["version"])
            if referenced is None:
                errors.append(
                    f"challenges/{c['id']}: minigame '{ref['id']}' '{ref['version']}' "
                    "does not resolve to a manifest"
                )
            else:
                if ref["id"] not in own_errors:
                    own_errors[ref["id"]] = validate_minigame(referenced)
                    errors += [f"minigame '{ref['id']}': {e}" for e in own_errors[ref["id"]]]
                if own_errors[ref["id"]]:
                    continue
                resolved[ref["id"]] = referenced
                errors += _slot_errors(c, referenced)
                errors += _player_facing_label_errors(c, referenced)

    errors += _placeholder_errors(manifest, challenges, resolved)
    errors += _tcp_address_errors(manifest, challenges, resolved)

    cycle = _dependency_cycle(challenges, produced)
    if cycle:
        errors.append(f"challenges: dependency cycle {cycle}")
    return errors

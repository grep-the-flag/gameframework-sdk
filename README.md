# gameframework-sdk
Contract schemas, contract test suites, framework mock, and reusable CI workflows for the Gameframework ecosystem

## Contract check

`gameframework-contract-check` plays the framework's side of the HTTP contract (sdk-contract-v1.md
§4 and §5) against a running minigame: the four lifecycle endpoints, idempotent provision and
teardown, the management credential, the error and retry semantics of §4.6, and for a
`solve_mode: callback` game that the solve is reported to the URL and with the token the team was
handed, once per team. It also checks that

- a `401` has an empty body and, whatever was wrong with the credential, the same status line, the
  same header names and, where one is sent, the same `WWW-Authenticate` value (other header values
  may differ), and that player identity headers do not replace the token;
- after a teardown the team answers `404`, also when it was not the newest team;
- every other team that got ready is still ready, by itself and in the summary, when the run ends.

It prints one line per check (`PASS`, `FAIL` or `BLOCKED`, meaning it could not be judged) and exits
`0` only when every check passed, `1` otherwise, `2` when the run could not start.

### In a minigame repository's CI

A step for a Linux runner with Docker and `uv`, for a game whose `http.port` is 8000:

```bash
set -euo pipefail
dir=$(mktemp -d)                                   # outside the checkout
# A name no other job on this runner can hold, so that the clean-up removes only what this run made.
name="contract-check-$(uv run --no-project python -c 'import secrets; print(secrets.token_hex(8))')"
# Only the container this run created is removed: docker writes its id when the create succeeds.
trap 'if [ -s "$dir/cid" ]; then docker rm -f "$(cat "$dir/cid")" >/dev/null || true; fi; rm -rf "$dir"' EXIT

(umask 077; uv run --no-project python -c 'import secrets; print(secrets.token_hex(32))' > "$dir/token")
sudo install -o root -g root -m 0400 "$dir/token" "$dir/management-token"    # as §4.1 delivers it
echo 0.0.0.0/0 > "$dir/proxy-subnets"; chmod 0444 "$dir/proxy-subnets"       # test only

# The limits the agent applies, from the manifest's `resources` (256 pids when it names none)
limits=$(uv run --no-project --with pyyaml python -c 'import yaml; r = yaml.safe_load(open("minigame.yaml"))["resources"]; print(r["cpu"], r["memory"], r.get("pids", 256))')
read -r cpus memory pids <<<"$limits"

docker build -t "$name" .
docker run -d --name "$name" --cidfile "$dir/cid" \
  --cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add SYS_CHROOT \
  --security-opt no-new-privileges \
  --cpus "$cpus" --memory "$memory" --pids-limit "$pids" \
  -v "$dir/management-token:/run/gameframework/management-token:ro" \
  -v "$dir/proxy-subnets:/run/gameframework/proxy-subnets:ro" \
  --add-host callback.test:host-gateway \
  -p 127.0.0.1:8000:8000 "$name"

uvx --from git+https://github.com/grep-the-flag/gameframework-sdk@v0.0.4 gameframework-contract-check \
  --manifest minigame.yaml --base-url http://127.0.0.1:8000 --token-file "$dir/token" \
  --callback-bind 0.0.0.0 --callback-host callback.test --callback-port 8099 \
  --solve-command ./ci/solve.sh                    # the last two lines: callback games only
```

The capabilities, `no-new-privileges` and the three limits are what the agent sets on a minigame's
container. What differs from production:

- the container is on Docker's default network: it reaches the internet and resolves names, where a
  production instance has `internal` networks only and resolves no name outside them;
- its HTTP port is published on the runner's loopback, where production publishes none;
- `proxy-subnets` names `0.0.0.0/0`, which lets the runner act as the proxy, where production names
  the proxy's attachment alone;
- the two files under `/run/gameframework/` are read-only bind mounts, where production copies them
  into the container;
- the runner's Docker daemon decides the rest of the confinement: production expects user-namespace
  remap (the run preflight warns without it), a CI runner normally has none;
- only the main container runs: a companion, its game network and its `peer-token` are missing.

### Driving a callback game to a win

Only the game knows how it is won, so a `callback` game supplies `--solve-command`. It is run once
per solve with `GF_BASE_URL`, `GF_TEAM_ID`, `GF_TEAM_HANDLE`, `GF_USER_ID` and `GF_PLAYER_HANDLE`
in its environment, and plays that one player to the win. It exits `0` once it has tried: a game
refusing the second player of a team that already won is correct. Any other exit status fails the
check. Its output is discarded, because a winning answer can carry the loot and a CI log is no place
for it: run the script by hand to debug it.

### Wiring

Every `produces` slot of the manifest is wired by default. `--produces NAME ...` wires only the
named ones, as an event may (§3.2). The reward types supported are `ssh_keypair` and `token`; a
manifest using `password` or `ssl_cert` is refused.

### Not checked

A passing run means the checks above found nothing. It is not a registry admission, and a game can
pass while being wrong in any of these ways.

Isolation and hardening:

- whether one team can reach another team's data or account;
- the permissions of the token files, what the game writes to its logs, the runtime profile and the
  network rules;
- tokens or reward values that appear anywhere but in status answers.

Rewards and the callback:

- whether the game installs or embeds a reward at all: a key or flag it ignores passes;
- the reward types `password` and `ssl_cert`: a manifest using one is refused, not checked;
- whether the callback is retried after a `5xx` and given up after a `4xx`;
- a report sent again after the run has ended;
- a callback sent to the right path with a doubled leading slash (`//api/v1/callback/solved`)
  counts as correct.

Provision payloads:

- a reward that claims the other direction or another type than the manifest declares, and whose
  value fits what it claims, may be accepted without the check noticing;
- a reward value of the wrong kind, other than a missing or `null` one (a number as a public key);
- a callback `url` or `token`, or a player `handle`, that is present but not a usable string;
- a team with no players, which the contract allows: every test team has two;
- extra, unknown fields in a request or an answer: the contract does not yet say whether they are
  allowed.

Lifecycle and timing:

- recovery after a restart that lost state: the check has the game's address, not its container;
- a teardown that arrives while the same team is still being provisioned;
- a game that drops teams only once it holds more than one run leaves behind (about two dozen);
- the answer code of provision or teardown when the request carries an `X-Team-Id` header: only
  what the call did is checked;
- a status query refused at the moment just before a repeated provision;
- the first answer from health while the game is still starting: a single `401` there is not
  noticed;
- a team that disappears late in the run, if the run created it but never waited for it to get
  ready;
- a secret in a `503` answer to a status call made without a valid token, when the next attempt
  answers `401`;
- a secret in a status answer that is sent in chunks and cut off half way;
- an answer longer than 1 MiB is read only up to that size.

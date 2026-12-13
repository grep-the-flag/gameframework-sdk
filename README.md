# gameframework-sdk
Contract schemas, contract test suites, framework mock, and reusable CI workflows for the Gameframework ecosystem

## Contract check

`gameframework-contract-check` plays the framework's side of the HTTP contract (sdk-contract-v1.md
§4 and §5) against a running minigame: the four lifecycle endpoints, idempotent provision and
teardown, the management credential (a `401` has an empty body and is the same response whatever
was wrong, and player identity headers do not replace the token), the error and retry semantics of §4.6, and for a `solve_mode: callback` game that the
solve is reported to the URL and with the token the team was handed, once per team.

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
echo 0.0.0.0/0 > "$dir/proxy-subnets"; chmod 0644 "$dir/proxy-subnets"       # test only

docker build -t "$name" .
docker run -d --name "$name" --cidfile "$dir/cid" \
  --cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add SYS_CHROOT \
  --security-opt no-new-privileges \
  -v "$dir/management-token:/run/gameframework/management-token:ro" \
  -v "$dir/proxy-subnets:/run/gameframework/proxy-subnets:ro" \
  --add-host callback.test:host-gateway \
  -p 127.0.0.1:8000:8000 "$name"

uvx --from git+https://github.com/grep-the-flag/gameframework-sdk@v0.0.4 gameframework-contract-check \
  --manifest minigame.yaml --base-url http://127.0.0.1:8000 --token-file "$dir/token" \
  --callback-bind 0.0.0.0 --callback-host callback.test --callback-port 8099 \
  --solve-command ./ci/solve.sh                    # the last two lines: callback games only
```

Two things here differ from production and exist only for the test: the published loopback port on
a network that is not `internal`, and a `proxy-subnets` file that lets the runner act as the proxy.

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

The isolation suite and hardening rules of §4.1, file modes of tokens, logs, the runtime profile and
network rules, how the game installs or embeds rewards, the callback's retry after a `5xx` and stop
after a `4xx` (§5.3), a teardown racing a provision, and recovery after a restart that lost state.
A report sent again after the run has ended cannot be seen. A passing run is not a registry
admission.

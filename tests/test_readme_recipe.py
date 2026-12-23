"""The README's CI recipe, run with stand-ins for docker, uv, uvx and sudo."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

README = Path(__file__).parents[1] / "README.md"

DOCKER = """#!/bin/sh
echo "$@" >> "$LOG"
[ "$1" = "$FAILS" ] && exit 1
if [ "$1" = run ]; then
  while [ $# -gt 0 ]; do
    [ "$1" = --cidfile ] && printf 'cid-of-this-run' > "$2"
    shift
  done
fi
exit 0
"""
UV = f"""#!/bin/sh
while [ "$1" != python ]; do shift; done
shift
exec {sys.executable} "$@"
"""
SUDO = """#!/bin/sh
for last; do :; done
eval "source=\\${$(($# - 1))}"
cp "$source" "$last"
"""
MKTEMP = """#!/bin/sh
mkdir "$WORK" && echo "$WORK"
"""


def recipe() -> str:
    section = README.read_text().split("### In a minigame repository's CI", 1)[1]
    return re.findall(r"```bash\n(.*?)```", section, re.DOTALL)[0]


MANIFEST = 'resources: {cpu: "0.25", memory: 512M, pids: 1024}\n'


def docker_calls(tmp_path: Path, fails: str, manifest: str = MANIFEST) -> list[list[str]]:
    """Run the recipe once; `fails` names the docker subcommand that exits non-zero."""
    (tmp_path / "minigame.yaml").write_text(manifest)
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    stubs = (
        ("docker", DOCKER),
        ("uv", UV),
        ("uvx", "#!/bin/sh\n"),
        ("sudo", SUDO),
        ("mktemp", MKTEMP),
    )
    for name, body in stubs:
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    log, work = tmp_path / "docker.log", tmp_path / "work"
    log.write_text("")
    environment = {
        "PATH": f"{tools}:/usr/bin:/bin",
        "LOG": str(log),
        "FAILS": fails,
        "WORK": str(work),
    }
    subprocess.run(["bash", "-c", recipe()], env=environment, cwd=tmp_path, check=False)
    assert not work.exists(), "the credential directory was left behind"
    return [line.split() for line in log.read_text().splitlines()]


def removed(calls: list[list[str]]) -> list[str]:
    assert calls, "the recipe never reached docker"
    return [call[-1] for call in calls if call[0] == "rm"]


def test_the_recipe_removes_the_container_it_created_and_no_other(tmp_path: Path) -> None:
    calls = docker_calls(tmp_path, fails="")
    assert removed(calls) == ["cid-of-this-run"]


@pytest.mark.parametrize("fails", ["build", "run"], ids=["build-fails", "name-taken"])
def test_a_recipe_that_created_no_container_removes_none(tmp_path: Path, fails: str) -> None:
    assert removed(docker_calls(tmp_path, fails)) == []


def test_each_run_names_its_container_afresh(tmp_path: Path) -> None:
    runs = [docker_calls(tmp_path, fails="") for _ in range(2)]
    names = [c[c.index("--name") + 1] for calls in runs for c in calls if c[0] == "run"]
    assert len(set(names)) == 2
    assert all(re.fullmatch(r"contract-check-[0-9a-f]{16}", name) for name in names)


def limits(calls: list[list[str]]) -> dict[str, str]:
    (run,) = [call for call in calls if call[0] == "run"]
    return {flag: run[run.index(flag) + 1] for flag in ("--cpus", "--memory", "--pids-limit")}


def test_the_recipe_applies_the_manifests_limits(tmp_path: Path) -> None:
    assert limits(docker_calls(tmp_path, fails="")) == {
        "--cpus": "0.25",
        "--memory": "512M",
        "--pids-limit": "1024",
    }


def test_a_manifest_without_pids_gets_the_agents_default(tmp_path: Path) -> None:
    manifest = 'resources: {cpu: "1", memory: 64M}\n'
    assert limits(docker_calls(tmp_path, fails="", manifest=manifest))["--pids-limit"] == "256"


def test_a_manifest_without_resources_builds_and_starts_nothing(tmp_path: Path) -> None:
    assert docker_calls(tmp_path, fails="", manifest="id: no-resources\n") == []

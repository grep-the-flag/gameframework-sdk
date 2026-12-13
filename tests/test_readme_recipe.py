"""The README's CI recipe, run with stand-ins for docker, uv, uvx and sudo."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

README = Path(__file__).parents[1] / "README.md"

DOCKER = """#!/bin/sh
echo "$@" >> "$LOG"
[ "$1" != "$FAILS" ]
"""
UV = f"""#!/bin/sh
shift 3
exec {sys.executable} "$@"
"""
SUDO = """#!/bin/sh
for last; do :; done
eval "source=\\${$(($# - 1))}"
cp "$source" "$last"
"""


def recipe() -> str:
    section = README.read_text().split("### In a minigame repository's CI", 1)[1]
    return re.findall(r"```bash\n(.*?)```", section, re.DOTALL)[0]


def docker_calls(tmp_path: Path, fails: str) -> list[list[str]]:
    """Run the recipe once; `fails` names the docker subcommand that exits non-zero."""
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    stubs = (("docker", DOCKER), ("uv", UV), ("uvx", "#!/bin/sh\n"), ("sudo", SUDO))
    for name, body in stubs:
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("")
    environment = {"PATH": f"{tools}:/usr/bin:/bin", "LOG": str(log), "FAILS": fails}
    subprocess.run(["bash", "-c", recipe()], env=environment, cwd=tmp_path, check=False)
    return [line.split() for line in log.read_text().splitlines()]


def removed(calls: list[list[str]]) -> list[str]:
    return [call[-1] for call in calls if call[0] == "rm"]


def test_the_recipe_removes_the_container_it_started_and_no_other(tmp_path: Path) -> None:
    calls = docker_calls(tmp_path, fails="")
    started = [call[call.index("--name") + 1] for call in calls if call[0] == "run"]
    assert removed(calls) == started
    assert len(started) == 1


@pytest.mark.parametrize("fails", ["build", "run"])
def test_a_recipe_that_fails_early_names_nothing_another_job_could_own(
    tmp_path: Path, fails: str
) -> None:
    first = removed(docker_calls(tmp_path, fails))
    second = removed(docker_calls(tmp_path, fails))
    assert first and second
    assert first != second
    assert all(re.fullmatch(r"contract-check-[0-9a-f]{16}", name) for name in first + second)

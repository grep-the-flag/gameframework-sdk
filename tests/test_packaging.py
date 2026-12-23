"""Discovered during gameframework core's Task 9 (M2-Task-Plan.md): pyright
in the consuming repo reports `reportMissingTypeStubs` for
`gameframework_sdk.validation`, even though `validation.py` is fully
annotated and this repo's own CI runs pyright `strict` on it. PEP 561 makes
that pyright's correct behaviour — a package with no `py.typed` marker is
treated as untyped by every consumer, regardless of how well-annotated its
source is. The build backend (hatchling, this repo's own
`[tool.hatch.build.targets.wheel]`) does not ship one by default; it has
to be declared.

Tested against the actual built wheel rather than only the presence of the
source file: `packages = ["src/gameframework_sdk"]` controls what hatchling
includes, so a marker sitting in `src/` proves nothing about what a
consumer's `pip`/`uv` actually installs.
"""

import subprocess
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _build_wheel(tmp_path: Path) -> Path:
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    )
    wheels = list(tmp_path.glob("*.whl"))
    assert len(wheels) == 1, f"expected exactly one wheel, got {wheels}"
    return wheels[0]


def test_built_wheel_ships_a_py_typed_marker(tmp_path: Path) -> None:
    wheel_path = _build_wheel(tmp_path)
    with zipfile.ZipFile(wheel_path) as wheel:
        names = wheel.namelist()
    assert "gameframework_sdk/py.typed" in names


def test_built_wheel_ships_the_contract_check_command(tmp_path: Path) -> None:
    wheel_path = _build_wheel(tmp_path)
    with zipfile.ZipFile(wheel_path) as wheel:
        names = wheel.namelist()
        entry_points = next(n for n in names if n.endswith(".dist-info/entry_points.txt"))
        declared = wheel.read(entry_points).decode()
    assert "gameframework_sdk/contract_tests/checks.py" in names
    assert "gameframework-contract-check = gameframework_sdk.contract_tests.cli:main" in declared

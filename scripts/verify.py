"""Run the project's offline development checks from a prepared Python environment."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    # Only pass OS/runtime settings. In particular, leave provider credentials,
    # PYTHONOPTIMIZE (the demo uses assertions) and PYTEST_ADDOPTS behind.
    keep = {
        "AGENT_LOOP_TEST_TMP_ROOT",
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "TMP",
        "TEMP",
        "VIRTUAL_ENV",
        "SYSTEMROOT",
        "WINDIR",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "COMSPEC",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env["PYTHONNOUSERSITE"] = "1"

    def run(*args: str) -> None:
        print("+ python", *args, flush=True)
        started = monotonic()
        subprocess.run([sys.executable, *args], cwd=ROOT, env=env, check=True)
        print(f"Passed in {monotonic() - started:.1f}s", flush=True)

    try:
        run("-m", "ruff", "check", ".")
        run("-m", "compileall", "-q", "-x", r"[/\\](\.git|\.worktrees|\.artifacts|\.venv)[/\\]", ".")
        # The GEPA tests otherwise skip silently when the optional extra is absent.
        run("-c", "import gepa")
        run("-m", "pytest", "-q", "--durations=10", "--no-cov", "-m", "not integration")
        with tempfile.TemporaryDirectory(prefix="m1-verify-") as tmp:
            if Path(tmp).resolve().is_relative_to(ROOT):
                raise SystemExit("Set TMPDIR to a writable directory outside the checkout.")
            run("-m", "scripts.m1_offline_demo", "--output", str(Path(tmp) / "demo"))
        print("Offline verification passed. Synthetic demo files removed.")
        return 0
    except subprocess.CalledProcessError as error:
        return error.returncode


if __name__ == "__main__":
    sys.exit(main())

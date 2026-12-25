"""Check the verifier without recursively running pytest."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import verify


def test_verify_isolates_child_environment(monkeypatch):
    monkeypatch.setenv("AGENT_LOOP_TEST_TMP_ROOT", "/isolated-tests")
    for name in ("ALPACA_API_KEY", "OPENROUTER", "PYTHONOPTIMIZE", "PYTEST_ADDOPTS"):
        monkeypatch.setenv(name, "sentinel")

    with patch.object(verify.subprocess, "run") as runner:
        assert verify.main() == 0

    commands = [call.args[0] for call in runner.call_args_list]
    assert any("pytest" in cmd and "not integration" in cmd for cmd in commands)
    assert "scripts.m1_offline_demo" in commands[-1]
    assert not Path(commands[-1][-1]).parent.exists()
    for call in runner.call_args_list:
        env = call.kwargs["env"]
        assert env["AGENT_LOOP_TEST_TMP_ROOT"] == "/isolated-tests"
        assert not {"ALPACA_API_KEY", "OPENROUTER", "PYTHONOPTIMIZE", "PYTEST_ADDOPTS"} & env.keys()
        assert call.kwargs["check"]


@pytest.mark.parametrize("module", ["ruff", "pytest", "scripts.m1_offline_demo"])
def test_verify_stops_on_failure(module):
    def fail_one(command, **kwargs):
        if module in command:
            raise subprocess.CalledProcessError(17, command)

    with patch.object(verify.subprocess, "run", side_effect=fail_one) as runner:
        assert verify.main() == 17
        assert module in runner.call_args.args[0]

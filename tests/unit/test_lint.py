"""Run the project's linters as part of the test suite.

Catches lint errors locally before CI does. The CI ``Lint`` job runs
the same commands, so a green test_lint here means a green CI lint.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LINT_TARGETS = ["sidwizard_driver", "tests"]


@pytest.mark.parametrize("command", [["ruff", "check"], ["black", "--check"]])
def test_lint(command):
    subprocess.run([*command, *LINT_TARGETS], cwd=REPO_ROOT, check=True)

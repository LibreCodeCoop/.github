# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / "workflow-templates/cancel-closed-pr-runs.yml"

FAKE_GH = r"""#!/bin/bash
case "$*" in
  *force-cancel*)
    echo "$*" | grep -oE 'runs/[0-9]+' >> "$CANCELLED"
    [[ "$*" != *"runs/4/"* ]]
    ;;
  *status=queued*)
    printf '1\tacme/app#open-branch\tPHPUnit\n'
    printf '2\tacme/app#merged-branch\tPHPUnit\n'
    printf '3\tfork/app#open-branch\tPHPUnit\n'
    printf '4\tacme/app#open\tPHPUnit\n'
    ;;
  *status=in_progress*) printf '5\tfork/app#merged-branch\tBehat tests\n' ;;
  *actions/runs*) ;;
  *pulls*)
    [ -z "${PULLS_FAIL:-}" ] || exit 1
    printf 'acme/app#open-branch\n'
    ;;
  *) exit 1 ;;
esac
"""


class CancelClosedPrRunsWorkflowTest(unittest.TestCase):
    def run_step(self, **extra_env: str) -> tuple[int, list[str]]:
        content = WORKFLOW.read_text(encoding="utf-8")
        script = textwrap.dedent(content.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gh = root / "gh"
            gh.write_text(FAKE_GH, encoding="utf-8")
            gh.chmod(0o755)
            cancelled = root / "cancelled"
            cancelled.touch()
            result = subprocess.run(
                ["bash", "-c", script],
                cwd=root,
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "GH_REPO": "acme/app",
                    "CANCELLED": str(cancelled),
                    **extra_env,
                },
                capture_output=True,
                check=False,
            )
            return result.returncode, sorted(cancelled.read_text(encoding="utf-8").split())

    def test_cancels_only_runs_without_an_open_pull_request(self) -> None:
        code, cancelled = self.run_step()

        self.assertEqual(0, code)
        self.assertEqual(["runs/2", "runs/3", "runs/4", "runs/5"], cancelled)

    def test_cancels_nothing_when_open_pull_requests_are_unknown(self) -> None:
        code, cancelled = self.run_step(PULLS_FAIL="1")

        self.assertNotEqual(0, code)
        self.assertEqual([], cancelled)


if __name__ == "__main__":
    unittest.main()

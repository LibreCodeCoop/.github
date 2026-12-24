# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

WORKFLOW = Path(__file__).resolve().parents[1] / "workflow-templates/cancel-closed-pr-runs.yml"

# Answers like the API: raw JSON pages, filtered by the --jq of the call.
FAKE_GH = r"""#!/bin/bash
args="$*"
while [ $# -gt 0 ]; do
  [ "$1" = --jq ] && filter=$2
  [ "$1" = --paginate ] && paginate=1
  [[ "$1" == head=* ]] && head=${1#head=}
  shift
done

pages() {
  for page in "$FIXTURES/$1".*.json; do
    [ -e "$page" ] || return 0
    jq -r "$filter" "$page"
    [ -n "${paginate:-}" ] || return 0
  done
}

case "$args" in
  *force-cancel*)
    grep -oE 'runs/[0-9]+' <<< "$args" >> "$CANCELLED"
    [[ "$args" != *"runs/4/"* ]]
    ;;
  *actions/runs*) status=${args#*status=}; pages "runs-${status%%&*}" ;;
  *head=*)
    [ "$head" != "${LOOKUP_FAILS:-}" ] || exit 1
    jq --arg head "$head" '[.[] | select(.head.label == $head)]' "$FIXTURES/lookup.json" | jq -r "$filter"
    ;;
  *pulls*)
    [ -z "${PULLS_FAIL:-}" ] || exit 1
    pages open
    ;;
  *) exit 1 ;;
esac
"""


def run(run_id: int, repository: str | None, branch: str) -> dict[str, Any]:
    return {
        "id": run_id,
        "name": "Behat tests",
        "head_branch": branch,
        "head_repository": {"full_name": repository} if repository else None,
    }


def pull(repository: str, branch: str) -> dict[str, Any]:
    owner = repository.split("/")[0]
    return {"head": {"ref": branch, "label": f"{owner}:{branch}", "repo": {"full_name": repository}}}


OPEN = [pull("acme/app", "open"), pull("fork/app", "fix/second-page")]
MISSED = pull("acme/app", "missed-by-the-list")

FIXTURES = {
    "runs-queued.1": {
        "workflow_runs": [
            run(1, "acme/app", "open"),
            run(2, "acme/app", "merged"),
            run(3, "fork/app", "open"),
            run(4, "acme/app", "ope"),
            run(6, "acme/app", "missed-by-the-list"),
            run(7, None, "deleted-fork"),
        ]
    },
    "runs-queued.2": {"workflow_runs": [run(8, "acme/app", "merged"), run(9, "fork/app", "fix/second-page")]},
    "runs-in_progress.1": {"workflow_runs": [run(5, "fork/app", "merged")]},
    "open.1": OPEN[:1],
    "open.2": OPEN[1:],
    "lookup": [*OPEN, MISSED],
}


@unittest.skipUnless(shutil.which("jq"), "jq is not installed")
class CancelClosedPrRunsWorkflowTest(unittest.TestCase):
    def run_step(self, **extra_env: str) -> tuple[int, list[str]]:
        content = WORKFLOW.read_text(encoding="utf-8")
        script = textwrap.dedent(content.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gh = root / "gh"
            gh.write_text(FAKE_GH, encoding="utf-8")
            gh.chmod(0o755)
            for name, content in FIXTURES.items():
                (root / f"{name}.json").write_text(json.dumps(content), encoding="utf-8")
            cancelled = root / "cancelled"
            cancelled.touch()
            result = subprocess.run(
                ["bash", "-c", script],
                cwd=root,
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "GH_REPO": "acme/app",
                    "FIXTURES": str(root),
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
        self.assertEqual(["runs/2", "runs/3", "runs/4", "runs/5", "runs/8"], cancelled)

    def test_keeps_runs_whose_pull_request_cannot_be_checked(self) -> None:
        code, cancelled = self.run_step(LOOKUP_FAILS="acme:merged")

        self.assertEqual(0, code)
        self.assertEqual(["runs/3", "runs/4", "runs/5"], cancelled)

    def test_cancels_nothing_when_open_pull_requests_are_unknown(self) -> None:
        code, cancelled = self.run_step(PULLS_FAIL="1")

        self.assertNotEqual(0, code)
        self.assertEqual([], cancelled)


if __name__ == "__main__":
    unittest.main()

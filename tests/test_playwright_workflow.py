# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import subprocess
import unittest
from pathlib import Path


class PlaywrightWorkflowTest(unittest.TestCase):
    def test_select_reports_for_partial_reruns(self):
        workflow = (
            Path(__file__).resolve().parents[1] / "workflow-templates/playwright.yml"
        ).read_text(encoding="utf-8")
        body = workflow.split("    - name: Select latest report per shard\n", 1)[1]
        script = body.split("        script: |\n", 1)[1].split("\n\n", 1)[0]
        script = "\n".join(line[10:] for line in script.splitlines())
        harness = """
const input = JSON.parse(process.argv[1])
const warnings = []
const context = { repo: { owner: 'org', repo: 'app' }, runId: 123 }
const core = { warning: message => warnings.push(message) }
const github = {
  rest: { actions: { listJobsForWorkflowRun: 'jobs', listWorkflowRunArtifacts: 'artifacts' } },
  paginate: async (method, params) => {
    if (params.run_id !== 123) throw Error('wrong run')
    if (method === 'jobs' && params.filter !== 'all') throw Error('missing earlier attempts')
    return input[method]
  },
}
;(async () => {
""" + script + """
})().then(result => console.log(JSON.stringify({ result, warnings }))).catch(error => {
  console.error(error)
  process.exitCode = 1
})
"""
        def job(shard, attempt):
            return {"name": f"Playwright tests {shard} / 2", "run_attempt": attempt}
        def artifact(shard, attempt, identifier, expired=False):
            return {"name": f"blob-report-{shard}-attempt-{attempt}", "id": identifier, "expired": expired}
        jobs = [job(1, 1), job(2, 1), job(2, 2)]
        artifacts = [artifact(1, 1, 101), artifact(2, 1, 102), artifact(2, 2, 202)]
        cases = [
            ("partial rerun", jobs, artifacts, "101,202", 0),
            ("merge-only rerun", jobs[:2], artifacts[:2], "101,102", 0),
            ("rerun without report", jobs, artifacts[:2], "101", 1),
            ("expired report", jobs, [artifacts[0], artifact(2, 2, 202, True)], "101", 1),
            ("no artifacts", jobs, [], "", 2),
        ]
        for name, case_jobs, case_artifacts, expected, warnings in cases:
            with self.subTest(name=name):
                result = subprocess.run(
                    ["node", "-e", harness, json.dumps({"jobs": case_jobs, "artifacts": case_artifacts})],
                    capture_output=True, text=True,

                )
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual(output["result"], expected)
                self.assertEqual(len(output["warnings"]), warnings)

    def test_merge_reports_requires_downloaded_blobs_not_successful_tests(self):
        workflow = (
            Path(__file__).resolve().parents[1] / "workflow-templates/playwright.yml"
        ).read_text(encoding="utf-8")
        merge_job = workflow.split("  merge-reports:\n", 1)[1].split("  summary:\n", 1)[0]
        self.assertIn("!cancelled() && needs.playwright-tests.result != 'skipped'", merge_job)
        self.assertNotIn("needs.playwright-tests.result == 'success'", merge_job)
        self.assertIn("artifact-ids: " + "$" + "{{ steps.report-ids.outputs.result }}", merge_job)
        self.assertIn("github-token: " + "$" + "{{ github.token }}", merge_job)
        self.assertIn("name: blob-report-" + "$" + "{{ matrix.shardIndex }}-attempt-" + "$" + "{{ github.run_attempt }}", workflow)
        merge_step = merge_job.split("    - name: Merge into HTML Report\n", 1)[1]
        self.assertIn("if: steps.report-ids.outputs.result != '' && hashFiles('all-blob-reports/*.zip') != ''", merge_step)
        self.assertIn("id: merge", merge_step)
        for name in ("Upload HTML report", "How to show the logs"):
            step = merge_job.split(f"    - name: {name}\n", 1)[1]
            self.assertTrue(step.startswith("      if: steps.merge.outcome == 'success'\n"))

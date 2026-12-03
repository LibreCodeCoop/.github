# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import unittest
from pathlib import Path


class PlaywrightWorkflowTest(unittest.TestCase):
    def test_merge_reports_requires_downloaded_blobs_not_successful_tests(self):
        workflow = (
            Path(__file__).resolve().parents[1] / "workflow-templates/playwright.yml"
        ).read_text(encoding="utf-8")
        merge_job = workflow.split("  merge-reports:\n", 1)[1].split("  summary:\n", 1)[0]
        self.assertIn("!cancelled() && needs.playwright-tests.result != 'skipped'", merge_job)
        self.assertNotIn("needs.playwright-tests.result == 'success'", merge_job)
        self.assertRegex(merge_job, r"uses: LibreCodeCoop/\.github/actions/select-playwright-reports@[0-9a-f]{40}")
        self.assertNotIn("script: |", merge_job)
        upload = workflow.split("    - name: Upload blob report to GitHub Actions Artifacts\n", 1)[1].split("\n  merge-reports:", 1)[0]
        self.assertNotIn("retention-days:", upload)
        self.assertIn("artifact-ids: " + "$" + "{{ steps.report-ids.outputs.artifact-ids }}", merge_job)
        self.assertIn("github-token: " + "$" + "{{ github.token }}", merge_job)
        self.assertIn("name: blob-report-" + "$" + "{{ matrix.shardIndex }}-attempt-" + "$" + "{{ github.run_attempt }}", workflow)
        merge_step = merge_job.split("    - name: Merge into HTML Report\n", 1)[1]
        self.assertIn("if: steps.report-ids.outputs.artifact-ids != '' && hashFiles('all-blob-reports/*.zip') != ''", merge_step)
        self.assertIn("id: merge", merge_step)
        for name in ("Upload HTML report", "How to show the logs"):
            step = merge_job.split(f"    - name: {name}\n", 1)[1]
            self.assertTrue(step.startswith("      if: steps.merge.outcome == 'success'\n"))

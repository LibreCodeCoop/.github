# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import unittest
from pathlib import Path


class RectorApplyWorkflowContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parents[1]
        cls.content = (root / "workflow-templates/rector-apply.yml").read_text(encoding="utf-8")

    def test_publishes_with_scoped_short_lived_app_token(self) -> None:
        self.assertIn("permissions:\n  contents: read\n", self.content)
        self.assertIn("token: ${{ steps.app-token.outputs.token }}", self.content)
        self.assertIn("permission-contents: write", self.content)
        self.assertIn("permission-pull-requests: write", self.content)
        self.assertNotIn("permission-workflows: write", self.content)
        self.assertNotIn("COMMAND_BOT_PAT", self.content)

    def test_token_is_created_after_running_repository_code(self) -> None:
        self.assertLess(
            self.content.index("run: composer run rector"),
            self.content.index("uses: actions/create-github-app-token@"),
        )

    def test_opens_conventional_signed_off_pull_request(self) -> None:
        self.assertIn("title: 'refactor: apply rector changes'", self.content)
        self.assertIn("commit-message: 'refactor: apply rector changes'", self.content)
        self.assertIn("signoff: true", self.content)


if __name__ == "__main__":
    unittest.main()

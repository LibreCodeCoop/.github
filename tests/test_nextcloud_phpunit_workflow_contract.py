# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Guard the shared installed-Nextcloud matrix against maximum-only drift."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class NextcloudPHPUnitContractTest(unittest.TestCase):
    def test_each_database_uses_the_official_sparse_matrix(self):
        for engine in ("sqlite", "mariadb", "mysql", "pgsql"):
            with self.subTest(engine=engine):
                text = (ROOT / f"workflow-templates/phpunit-{engine}.yml").read_text()
                self.assertIn("matrix: ${{ steps.versions.outputs.sparse-matrix }}", text)
                self.assertIn("matrix: ${{ fromJson(needs.changes-and-matrix.outputs.matrix) }}", text)
                self.assertNotIn("steps.versions.outputs.branches-max-list", text)
                self.assertNotIn("steps.versions.outputs.php-available-list", text)
                self.assertIn("nextcloud-libraries/nextcloud-version-matrix@", text)
                self.assertIn("ref: ${{ matrix.server-versions }}", text)
                self.assertIn("php-version: ${{ matrix.php-versions }}", text)
                self.assertIn("run: composer run test:unit", text)
                self.assertIn("run: composer run test:integration", text)
                self.assertIn("Neither PHPUnit nor PHPUnit integration tests are specified", text)

    def test_database_versions_are_carried_by_the_official_matrix(self):
        for engine, versions in (("mariadb", ["10.11", "11.4"]), ("mysql", ["8.4"])):
            with self.subTest(engine=engine):
                text = (ROOT / f"workflow-templates/phpunit-{engine}.yml").read_text()
                value = re.search(r"(?m)^          matrix: '(\{[^\n]+\})'$", text)
                self.assertIsNotNone(value)
                self.assertEqual(json.loads(value.group(1)), {f"{engine}-versions": versions})
                self.assertIn("matrix." + engine + "-versions", text)


if __name__ == "__main__":
    unittest.main()

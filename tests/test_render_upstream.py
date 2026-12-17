# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import tempfile
import unittest
from pathlib import Path

from scripts.render_upstream import (
    check,
    load_templates,
    render_pull_request_body,
    sync,
    write_pull_request_body,
    write_report,
)


class RenderUpstreamTest(unittest.TestCase):
    def fixture(self, directory: str) -> tuple[Path, Path]:
        root = Path(directory)
        source = root / "upstream/vendor/example.yml"
        source.parent.mkdir(parents=True)
        source.write_text(
            "name: Example\n\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
            encoding="utf-8",
        )

        patch = root / "patches/example.yml.patch"
        patch.parent.mkdir(parents=True)
        patch.write_text(
            "--- example.yml\n"
            "+++ example.yml\n"
            "@@ -1,5 +1,5 @@\n"
            "-name: Example\n"
            "+name: Patched example\n"
            " \n"
            " jobs:\n"
            "   test:\n"
            "     runs-on: ubuntu-latest\n",
            encoding="utf-8",
        )

        manifest = root / "upstream/templates.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            json.dumps(
                {
                    "templates": [
                        {
                            "name": "example",
                            "source": "upstream/vendor/example.yml",
                            "patches": ["patches/example.yml.patch"],
                            "destination": "workflow-templates/example.yml",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        return root, manifest

    def test_nextcloud_runner_alias_is_generic_and_does_not_touch_other_text(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)
            source = root / "upstream/vendor/example.yml"
            source.write_text(
                "name: Test\n# ubuntu-latest-low in a comment\n"
                "jobs:\n  test:\n    runs-on: ubuntu-latest-low\n"
                "  fallback:\n    runs-on: ubuntu-latest\n", encoding="utf-8",
            )
            payload = json.loads(manifest.read_text())
            payload["templates"][0]["patches"] = []
            payload["runner_aliases"] = {"ubuntu-latest-low": "ubuntu-latest"}
            manifest.write_text(json.dumps(payload))
            templates = load_templates(manifest)
            self.assertTrue(sync(templates, root)["ok"])
            generated = (root / "workflow-templates/example.yml").read_text()
            self.assertEqual(generated.count("runs-on: ubuntu-latest"), 2)
            self.assertIn("# ubuntu-latest-low in a comment", generated)
            check(templates, root)
            self.assertEqual(sync(templates, root)["unchanged"], 1)

    def test_runner_alias_rejects_invalid_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, manifest = self.fixture(directory)
            payload = json.loads(manifest.read_text())
            for aliases in ([], {"bad run": "ubuntu-latest"}, {"ubuntu-latest-low": "x\ny"}):
                with self.subTest(aliases=aliases):
                    payload["runner_aliases"] = aliases
                    manifest.write_text(json.dumps(payload))
                    with self.assertRaisesRegex(ValueError, "runner_aliases"):
                        load_templates(manifest)

    def test_sync_applies_patch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)
            report = sync(load_templates(manifest), root)
            rendered = (root / "workflow-templates/example.yml").read_text(encoding="utf-8")
            self.assertIn("name: Patched example", rendered)
            self.assertTrue(report["ok"])
            self.assertEqual(report["updated"], 1)
            self.assertEqual(report["failed"], 0)

    def test_sync_preserves_dependabot_action_pin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)
            source = root / "upstream/vendor/example.yml"
            source.write_text(
                "name: Example\n\njobs:\n  test:\n    uses: actions/checkout@"
                + "1" * 40
                + " # v1\n",
                encoding="utf-8",
            )
            manifest.write_text(
                json.dumps(
                    {
                        "templates": [
                            {
                                "name": "example",
                                "source": "upstream/vendor/example.yml",
                                "patches": [],
                                "destination": "workflow-templates/example.yml",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            destination = root / "workflow-templates/example.yml"
            destination.parent.mkdir(parents=True)
            destination.write_text(
                "name: Example\n\njobs:\n  test:\n    uses: actions/checkout@"
                + "2" * 40
                + " # v2\n",
                encoding="utf-8",
            )

            report = sync(load_templates(manifest), root)

            self.assertTrue(report["ok"])
            self.assertEqual(report["unchanged"], 1)
            self.assertIn("actions/checkout@" + "2" * 40, destination.read_text())

    def test_check_accepts_only_action_pin_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)
            source = root / "upstream/vendor/example.yml"
            source.write_text(
                "name: Example\n\njobs:\n  test:\n    uses: actions/checkout@"
                + "1" * 40
                + " # v1\n",
                encoding="utf-8",
            )
            manifest.write_text(
                json.dumps(
                    {
                        "templates": [
                            {
                                "name": "example",
                                "source": "upstream/vendor/example.yml",
                                "patches": [],
                                "destination": "workflow-templates/example.yml",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            destination = root / "workflow-templates/example.yml"
            destination.parent.mkdir(parents=True)
            destination.write_text(
                "name: Example\n\njobs:\n  test:\n    uses: actions/checkout@"
                + "2" * 40
                + " # v2\n",
                encoding="utf-8",
            )

            check(load_templates(manifest), root)

    def test_check_accepts_action_pin_drift_in_list_item_steps(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)
            step = "    steps:\n      - uses: actions/setup-node@{} # {}\n"
            source = root / "upstream/vendor/example.yml"
            source.write_text(
                "name: Example\n\njobs:\n  test:\n" + step.format("1" * 40, "v1"),
                encoding="utf-8",
            )
            manifest.write_text(
                json.dumps(
                    {
                        "templates": [
                            {
                                "name": "example",
                                "source": "upstream/vendor/example.yml",
                                "patches": [],
                                "destination": "workflow-templates/example.yml",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            destination = root / "workflow-templates/example.yml"
            destination.parent.mkdir(parents=True)
            destination.write_text(
                "name: Example\n\njobs:\n  test:\n" + step.format("2" * 40, "v2"),
                encoding="utf-8",
            )

            check(load_templates(manifest), root)

    def test_sync_reports_failure_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)

            good_source = root / "upstream/vendor/good.yml"
            good_source.write_text("name: Good\n", encoding="utf-8")

            broken_source = root / "upstream/vendor/broken.yml"
            broken_source.write_text("name: Changed upstream\n", encoding="utf-8")
            broken_patch = root / "patches/broken.yml.patch"
            broken_patch.write_text(
                "--- broken.yml\n"
                "+++ broken.yml\n"
                "@@ -1 +1 @@\n"
                "-name: Old upstream\n"
                "+name: Patched\n",
                encoding="utf-8",
            )

            manifest.write_text(
                json.dumps(
                    {
                        "templates": [
                            {
                                "name": "good",
                                "source": "upstream/vendor/good.yml",
                                "patches": [],
                                "destination": "workflow-templates/good.yml",
                            },
                            {
                                "name": "broken",
                                "source": "upstream/vendor/broken.yml",
                                "patches": ["patches/broken.yml.patch"],
                                "destination": "workflow-templates/broken.yml",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )

            report = sync(load_templates(manifest), root)

            self.assertFalse(report["ok"])
            self.assertEqual(report["updated"], 1)
            self.assertEqual(report["failed"], 1)
            self.assertEqual(
                (root / "workflow-templates/good.yml").read_text(encoding="utf-8"),
                "name: Good\n",
            )
            self.assertFalse((root / "workflow-templates/broken.yml").exists())
            failed = next(
                item for item in report["templates"] if item["status"] == "failed"
            )
            self.assertEqual(failed["name"], "broken")
            self.assertIn("failed to apply", failed["error"])

    def test_failed_patch_preserves_previous_generated_template(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)
            source = root / "upstream/vendor/example.yml"
            source.write_text("name: Changed upstream\n", encoding="utf-8")
            destination = root / "workflow-templates/example.yml"
            destination.parent.mkdir(parents=True)
            destination.write_text("name: Last known good\n", encoding="utf-8")

            report = sync(load_templates(manifest), root)

            self.assertFalse(report["ok"])
            self.assertEqual(report["failed"], 1)
            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                "name: Last known good\n",
            )

    def test_write_report(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            report = {
                "ok": False,
                "updated": 1,
                "unchanged": 0,
                "failed": 1,
                "templates": [],
            }
            write_report(report, report_path)
            self.assertEqual(
                json.loads(report_path.read_text(encoding="utf-8")),
                report,
            )

    def test_check_detects_rendered_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, manifest = self.fixture(directory)
            destination = root / "workflow-templates/example.yml"
            destination.parent.mkdir(parents=True)
            destination.write_text("name: stale\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "rendered template is out of date"):
                check(load_templates(manifest), root)

    def test_rejects_unsafe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "templates.json"
            manifest.write_text(
                json.dumps(
                    {
                        "templates": [
                            {
                                "name": "example",
                                "source": "../example.yml",
                                "patches": [],
                                "destination": "workflow-templates/example.yml",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "unsafe path"):
                load_templates(manifest)

    def test_node_npm_workflows_preserve_fallbacks(self) -> None:
        root = Path(__file__).resolve().parents[1]
        managed = [
            ("lint-eslint", "versions"),
            ("lint-stylelint", "versions"),
            ("lint-typescript", "versions"),
            ("node-test", "versions"),
            ("npm-build", "versions"),
            ("openapi", "node_versions"),
        ]
        for name, step in managed:
            with self.subTest(workflow=name):
                content = (root / f"workflow-templates/{name}.yml").read_text()
                self.assertIn(
                    f"node-version: ${{{{ steps.{step}.outputs.node-version || '^24' }}}}",
                    content,
                )
                self.assertIn(
                    f"NPM_VERSION: ${{{{ steps.{step}.outputs.package-manager-name == 'npm' && steps.{step}.outputs.package-manager-version || '^11.3' }}}}",
                    content,
                )
                self.assertIn('run: npm i -g "npm@${NPM_VERSION}"', content)
                self.assertNotIn(
                    f"npm@${{{{ steps.{step}.outputs.package-manager-version }}}}'",
                    content,
                )

    def test_render_pull_request_body_for_successful_report(self) -> None:
        body = render_pull_request_body(
            {
                "ok": True,
                "updated": 1,
                "unchanged": 1,
                "failed": 0,
                "templates": [
                    {
                        "name": "updated",
                        "status": "updated",
                        "destination": "workflow-templates/updated.yml",
                        "patches": ["patches/updated.patch"],
                    },
                    {
                        "name": "unchanged",
                        "status": "unchanged",
                        "destination": "workflow-templates/unchanged.yml",
                        "patches": [],
                    },
                ],
            }
        )

        self.assertIn("Updated templates: 1", body)
        self.assertIn("✅ updated — updated", body)
        self.assertIn("➖ unchanged — unchanged", body)
        self.assertIn("- patches/updated.patch", body)

    def test_render_pull_request_body_for_failed_patch(self) -> None:
        body = render_pull_request_body(
            {
                "ok": False,
                "updated": 0,
                "unchanged": 0,
                "failed": 1,
                "templates": [
                    {
                        "name": "broken",
                        "status": "failed",
                        "destination": "workflow-templates/broken.yml",
                        "patches": ["patches/broken.patch"],
                        "error": "failed to apply patches/broken.patch",
                    }
                ],
            }
        )

        self.assertIn("Failed templates: 1", body)
        self.assertIn("❌ broken — failed", body)
        self.assertIn("failed to apply patches/broken.patch", body)
        self.assertIn("left unchanged", body)

    def test_write_pull_request_body_without_report(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "missing.json"
            output = Path(directory) / "body.md"

            write_pull_request_body(report, output)

            self.assertIn(
                "No patch report was produced",
                output.read_text(encoding="utf-8"),
            )


if __name__ == "__main__":
    unittest.main()

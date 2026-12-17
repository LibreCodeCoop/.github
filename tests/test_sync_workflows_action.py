# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import hashlib
import json
import subprocess
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "actions"
    / "sync-workflows"
    / "sync.py"
)
SPEC = importlib.util.spec_from_file_location("sync_workflows_action", MODULE_PATH)
sync_module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(sync_module)


class SyncWorkflowsActionTest(unittest.TestCase):
    def fixture(self) -> tuple[tempfile.TemporaryDirectory, Path, Path]:
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        source = root / "source"
        target = root / "target"
        (target / ".github/workflows").mkdir(parents=True)
        source.mkdir()
        return temporary, source, target


    def test_selected_enrollment_preserves_unmanaged_divergence(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            (source / "npm-audit-fix.yml").write_text("name: Audit\\n")
            (source / "lint.yml").write_text("name: Catalog lint\\n")
            target_audit = target / ".github/workflows/npm-audit-fix.yml"
            target_audit.write_text("name: Audit\\n")
            target_lint = target / ".github/workflows/lint.yml"
            target_lint.write_text("name: Local lint\\n")
            lock = target / ".github/actions-lock.txt"

            report = sync_module.sync(
                source, target, lock,
                include=frozenset({"npm-audit-fix.yml"}),
            )

            self.assertFalse(report["blocked"])
            self.assertEqual(report["adopted"], ["npm-audit-fix.yml"])
            self.assertEqual(target_lint.read_text(), "name: Local lint\\n")
            self.assertEqual(set(sync_module.parse_lock(lock)), {"npm-audit-fix.yml"})

            repeat = sync_module.sync(
                source, target, lock,
                include=frozenset({"npm-audit-fix.yml"}),
            )
            self.assertFalse(repeat["changed"])
            self.assertEqual(repeat["unchanged"], ["npm-audit-fix.yml"])

    def test_selected_enrollment_keeps_unrelated_lock_entries(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            audit = source / "npm-audit-fix.yml"
            audit.write_text("name: Audit\\n")
            lint = source / "lint.yml"
            lint.write_text("name: Old lint\\n")
            (target / ".github/workflows/npm-audit-fix.yml").write_text("name: Audit\\n")
            (target / ".github/workflows/lint.yml").write_text("name: Diverged lint\\n")
            lock = target / ".github/actions-lock.txt"
            sync_module.write_lock(lock, {
                "lint.yml": sync_module.md5(lint),
                "removed.yml": "1" * 32,
            })

            report = sync_module.sync(
                source, target, lock,
                include=frozenset({"npm-audit-fix.yml"}),
            )

            self.assertFalse(report["blocked"])
            self.assertEqual(report["adopted"], ["npm-audit-fix.yml"])
            self.assertEqual(report["missing_from_catalog"], [])
            self.assertEqual(
                set(sync_module.parse_lock(lock)),
                {"npm-audit-fix.yml", "lint.yml", "removed.yml"},
            )

    def test_selected_enrollment_rejects_missing_or_unsafe_names(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            (source / "npm-audit-fix.yml").write_text("name: Audit\\n")
            lock = target / ".github/actions-lock.txt"
            for included in (
                frozenset(),
                frozenset({"../../secrets.yml"}),
                frozenset({"missing.yml"}),
                frozenset({"plain-text"}),
            ):
                with self.subTest(included=included):
                    with self.assertRaises(ValueError):
                        sync_module.sync(source, target, lock, include=included)
            self.assertFalse(lock.exists())

    def test_periodic_sync_only_updates_adopted_workflows(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            workflows = target / ".github/workflows"
            (source / "lint.yml").write_text("name: New lint\n")
            (source / "playwright.yml").write_text("name: New Playwright\n")
            (source / "matching.yml").write_text("name: Matching\n")
            lint = workflows / "lint.yml"
            lint.write_text("name: Old lint\n")
            legacy = workflows / "playwright.yml"
            legacy.write_text("name: Legacy Playwright\n")
            (workflows / "matching.yml").write_text("name: Matching\n")
            lock = target / ".github/actions-lock.txt"
            sync_module.write_lock(lock, {"lint.yml": sync_module.md5(lint)})

            report = sync_module.sync(source, target, lock)

            self.assertFalse(report["blocked"])
            self.assertEqual(report["updated"], ["lint.yml"])
            self.assertEqual(report["adopted"], [])
            self.assertEqual(set(report["skipped"]), {"playwright.yml", "matching.yml"})
            self.assertEqual(legacy.read_text(), "name: Legacy Playwright\n")
            self.assertEqual(set(sync_module.parse_lock(lock)), {"lint.yml"})
            self.assertFalse(sync_module.sync(source, target, lock)["changed"])

    def test_periodic_sync_without_lock_does_not_enroll(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            (source / "lint.yml").write_text("name: Matching\n")
            workflow = target / ".github/workflows/lint.yml"
            workflow.write_text("name: Matching\n")
            lock = target / ".github/actions-lock.txt"
            report = sync_module.sync(source, target, lock)
            self.assertFalse(report["blocked"])
            self.assertFalse(report["changed"])
            self.assertEqual(report["skipped"], ["lint.yml"])
            self.assertIn("lint.yml: installed but not enrolled", sync_module.render_summary(report))
            self.assertFalse(lock.exists())

    def test_adopts_matching_existing_workflow(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            content = "name: Current\n"
            source_file = source / "lint.yml"
            source_file.write_text(content, encoding="utf-8")
            (target / ".github/workflows/lint.yml").write_text(content, encoding="utf-8")

            report = sync_module.sync(
                source,
                target,
                target / ".github/actions-lock.txt",
                catalog_commit="b" * 40,
                include=frozenset({"lint.yml"}),
            )

            self.assertTrue(report["changed"])
            self.assertEqual(report["adopted"], ["lint.yml"])
            self.assertEqual(
                sync_module.parse_lock(target / ".github/actions-lock.txt")["lint.yml"],
                sync_module.sha256(source_file),
            )

    def test_refuses_initial_local_divergence(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            (source / "lint.yml").write_text("name: Catalog\n", encoding="utf-8")
            target_file = target / ".github/workflows/lint.yml"
            target_file.write_text("name: Local\n", encoding="utf-8")

            report = sync_module.sync(
                source, target, target / ".github/actions-lock.txt",
                include=frozenset({"lint.yml"}),
            )

            self.assertFalse(report["changed"])
            self.assertTrue(report["blocked"])
            self.assertEqual(report["diverged"], ["lint.yml"])
            self.assertEqual(target_file.read_text(encoding="utf-8"), "name: Local\n")
            self.assertFalse((target / ".github/actions-lock.txt").exists())

    def test_updates_managed_workflow_and_records_catalog_hash(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            source_file = source / "lint.yml"
            source_file.write_text("name: New\n", encoding="utf-8")
            target_file = target / ".github/workflows/lint.yml"
            target_file.write_text("name: Old\n", encoding="utf-8")
            old_hash = hashlib.md5(b"name: Old\n", usedforsecurity=False).hexdigest()
            sync_module.write_lock(
                target / ".github/actions-lock.txt", {"lint.yml": old_hash}
            )

            report = sync_module.sync(
                source, target, target / ".github/actions-lock.txt"
            )

            self.assertTrue(report["changed"])
            self.assertEqual(report["updated"], ["lint.yml"])
            self.assertEqual(target_file.read_text(encoding="utf-8"), "name: New\n")
            self.assertEqual(
                sync_module.parse_lock(target / ".github/actions-lock.txt")["lint.yml"],
                sync_module.sha256(source_file),
            )

    def test_skips_workflow_not_installed_in_consumer(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            (source / "unused.yml").write_text("name: Unused\n", encoding="utf-8")

            report = sync_module.sync(
                source, target, target / ".github/actions-lock.txt"
            )

            self.assertFalse(report["changed"])
            self.assertEqual(report["skipped"], ["unused.yml"])
            self.assertNotIn("unused.yml: installed but not enrolled", sync_module.render_summary(report))

    def test_reports_unchanged_when_lock_matches_catalog(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            content = "name: Same\n"
            source_file = source / "lint.yml"
            source_file.write_text(content, encoding="utf-8")
            (target / ".github/workflows/lint.yml").write_text(
                content, encoding="utf-8"
            )
            digest = sync_module.md5(source_file)
            sync_module.write_lock(
                target / ".github/actions-lock.txt", {"lint.yml": digest}
            )

            report = sync_module.sync(
                source, target, target / ".github/actions-lock.txt"
            )

            self.assertTrue(report["changed"])
            self.assertEqual(report["provenance_updated"], ["lint.yml"])
            records = sync_module.parse_lock_records(
                target / ".github/actions-lock.txt"
            )
            self.assertEqual(records["lint.yml"].algorithm, "sha256")

    def test_applies_consumer_local_patch(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            source_file = source / "sync.yml"
            source_file.write_text(
                "branches:\n  - default\n", encoding="utf-8"
            )
            target_file = target / ".github/workflows/sync.yml"
            target_file.write_text(
                "branches:\n  - default\n  - stable32\n", encoding="utf-8"
            )
            patch_file = target / ".github/workflows/sync.yml.patch"
            patch_file.write_text(
                "--- a/.github/workflows/sync.yml\n"
                "+++ b/.github/workflows/sync.yml\n"
                "@@ -1,2 +1,3 @@\n"
                " branches:\n"
                "   - default\n"
                "+  - stable32\n",
                encoding="utf-8",
            )

            report = sync_module.sync(
                source, target, target / ".github/actions-lock.txt",
                include=frozenset({"sync.yml"}),
            )

            self.assertFalse(report["patch_failed"])
            self.assertEqual(report["adopted"], ["sync.yml"])
            self.assertEqual(
                target_file.read_text(encoding="utf-8"),
                "branches:\n  - default\n  - stable32\n",
            )
            self.assertEqual(
                sync_module.parse_lock(target / ".github/actions-lock.txt")["sync.yml"],
                sync_module.sha256(source_file),
            )

    def test_broken_patch_sets_draft_signal_and_keeps_catalog_lock(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            source_file = source / "sync.yml"
            source_file.write_text("name: New\n", encoding="utf-8")
            target_file = target / ".github/workflows/sync.yml"
            target_file.write_text("name: Old\n", encoding="utf-8")
            patch_file = target / ".github/workflows/sync.yml.patch"
            patch_file.write_text(
                "--- a/.github/workflows/sync.yml\n"
                "+++ b/.github/workflows/sync.yml\n"
                "@@ -1 +1 @@\n"
                "-name: Missing\n"
                "+name: Patched\n",
                encoding="utf-8",
            )
            old_hash = hashlib.md5(
                b"name: Old\n", usedforsecurity=False
            ).hexdigest()
            sync_module.write_lock(
                target / ".github/actions-lock.txt", {"sync.yml": old_hash}
            )

            report = sync_module.sync(
                source, target, target / ".github/actions-lock.txt"
            )

            self.assertFalse(report["changed"])
            self.assertTrue(report["blocked"])
            self.assertTrue(report["patch_failed"])
            self.assertEqual(report["failed"], ["sync.yml"])
            self.assertEqual(target_file.read_text(encoding="utf-8"), "name: Old\n")
            lock = sync_module.parse_lock_records(target / ".github/actions-lock.txt")
            self.assertEqual(lock["sync.yml"].digest, old_hash)

    def test_refuses_local_changes_when_managed_template_changes(self) -> None:
        for patched in (False, True):
            for catalog_gap in (False, True):
                with self.subTest(patched=patched, catalog_gap=catalog_gap):
                    temporary, source, target = self.fixture()
                    with temporary:
                        template = source / "lint.yml"
                        template.write_text("name: Old\njobs:\n  lint: old\n")
                        local = target / ".github/workflows/lint.yml"
                        local.write_bytes(template.read_bytes())
                        if patched:
                            Path(f"{local}.patch").write_text(
                                "--- a/.github/workflows/lint.yml\n"
                                "+++ b/.github/workflows/lint.yml\n"
                                "@@ -2,2 +2,3 @@\n"
                                " jobs:\n"
                                "   lint: old\n"
                                "+  local: yes\n"
                            )
                            local.write_text(local.read_text() + "  local: yes\n")
                        lock = target / ".github/actions-lock.txt"
                        adoption = sync_module.sync(
                            source, target, lock, include=frozenset({template.name}),
                        )
                        self.assertFalse(adoption["blocked"])
                        if catalog_gap:
                            template.unlink()
                            sync_module.sync(source, target, lock)
                        local.write_text(local.read_text().replace("name: Old", "name: Local edit"))
                        before, locked = local.read_bytes(), lock.read_bytes()
                        template.write_text("name: New\njobs:\n  lint: old\n")

                        report = sync_module.sync(source, target, lock)

                        self.assertTrue(report["blocked"])
                        self.assertFalse(report["changed"])
                        self.assertEqual(report["diverged"], ["lint.yml"])
                        self.assertEqual(local.read_bytes(), before)
                        self.assertEqual(lock.read_bytes(), locked)

    def test_cli_partial_update_preserves_divergent_workflow_and_lock(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            workflows = target / ".github/workflows"
            lock = target / ".github/actions-lock.txt"
            names = ("a-safe.yml", "z-diverged.yml")
            for name in names:
                (source / name).write_text("name: Original\n")
                (workflows / name).write_text("name: Original\n")
            sync_module.sync(source, target, lock, include=frozenset(names))
            original = sync_module.parse_lock_records(lock)
            (workflows / names[1]).write_text("name: Local edit\n")
            for name in names:
                (source / name).write_text("name: Updated\n")
            output = Path(temporary.name) / "output"
            env = dict(
                os.environ,
                GITHUB_OUTPUT=str(output),
                GITHUB_STEP_SUMMARY=str(Path(temporary.name) / "summary"),
                RUNNER_TEMP=temporary.name,
            )
            result = subprocess.run(
                ["python3", str(MODULE_PATH), "--source", str(source),
                 "--target", str(target)],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads(result.stdout)
            self.assertTrue(report["blocked"])
            self.assertTrue(report["changed"])
            self.assertEqual(report["updated"], [names[0]])
            self.assertEqual(report["diverged"], [names[1]])
            self.assertEqual((workflows / names[0]).read_text(), "name: Updated\n")
            self.assertEqual((workflows / names[1]).read_text(), "name: Local edit\n")
            records = sync_module.parse_lock_records(lock)
            self.assertEqual(records[names[1]], original[names[1]])
            self.assertEqual(records[names[0]].digest, sync_module.sha256(source / names[0]))
            lines = output.read_text().splitlines()
            self.assertIn("blocked=true", lines)
            self.assertEqual(lines[-1], "changed=true")

    def test_updates_verified_patched_workflow(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            template = source / "lint.yml"
            template.write_text("name: Old\njobs:\n  lint: old\n")
            local = target / ".github/workflows/lint.yml"
            local.write_text(template.read_text() + "  local: yes\n")
            Path(f"{local}.patch").write_text(
                "--- a/.github/workflows/lint.yml\n"
                "+++ b/.github/workflows/lint.yml\n"
                "@@ -2,2 +2,3 @@\n"
                " jobs:\n"
                "   lint: old\n"
                "+  local: yes\n"
            )
            lock = target / ".github/actions-lock.txt"
            sync_module.sync(source, target, lock, include=frozenset({template.name}))
            template.unlink()
            sync_module.sync(source, target, lock)
            template.write_text("name: New\njobs:\n  lint: old\n")

            report = sync_module.sync(source, target, lock)

            self.assertFalse(report["blocked"])
            self.assertEqual(report["updated"], ["lint.yml"])
            self.assertEqual(local.read_text(), "name: New\njobs:\n  lint: old\n  local: yes\n")
            self.assertEqual(sync_module.parse_lock(lock)[template.name], sync_module.sha256(template))
            self.assertFalse(sync_module.sync(source, target, lock)["changed"])

    def test_records_provenance_when_workflow_already_matches_new_template(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            template = source / "lint.yml"
            template.write_text("name: Old\n")
            local = target / ".github/workflows/lint.yml"
            local.write_bytes(template.read_bytes())
            lock = target / ".github/actions-lock.txt"
            sync_module.sync(source, target, lock, include=frozenset({template.name}))
            template.write_text("name: New\n")
            local.write_bytes(template.read_bytes())
            before = local.stat().st_mtime_ns

            report = sync_module.sync(source, target, lock)

            self.assertFalse(report["blocked"])
            self.assertEqual(report["updated"], [])
            self.assertEqual(report["provenance_updated"], ["lint.yml"])
            self.assertEqual(local.stat().st_mtime_ns, before)
            self.assertEqual(sync_module.parse_lock(lock)[template.name], sync_module.sha256(template))

    def test_retains_enrollment_while_catalog_template_is_missing(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            workflows = target / ".github/workflows"
            lock = target / ".github/actions-lock.txt"
            missing = source / "old.yml"
            missing.write_text("name: Old\n")
            local = workflows / missing.name
            local.write_bytes(missing.read_bytes())
            current = source / "lint.yml"
            current.write_text("name: Current\n")
            (workflows / current.name).write_bytes(current.read_bytes())
            sync_module.sync(
                source, target, lock,
                include=frozenset({missing.name, current.name}),
                catalog_commit="b" * 40,
            )
            enrolled = sync_module.parse_lock_records(lock)[missing.name]
            original_lock = lock.read_bytes()

            missing.unlink()
            report = sync_module.sync(source, target, lock, catalog_commit="b" * 40)

            self.assertFalse(report["blocked"])
            self.assertFalse(report["changed"])
            self.assertEqual(lock.read_bytes(), original_lock)
            self.assertEqual(report["missing_from_catalog"], ["old.yml"])
            self.assertEqual(local.read_text(), "name: Old\n")
            self.assertIn("old.yml", sync_module.render_summary(report))

            # A missing template must not stop updates of other enrolled workflows.
            current.write_text("name: New lint\n")
            report = sync_module.sync(source, target, lock, catalog_commit="c" * 40)
            self.assertEqual(report["updated"], ["lint.yml"])
            self.assertEqual(sync_module.parse_lock_records(lock)[missing.name], enrolled)
            self.assertEqual(local.read_text(), "name: Old\n")

            # Returning to the catalog resumes management, without re-adoption.
            missing.write_text("name: Restored\n")
            report = sync_module.sync(source, target, lock, catalog_commit="d" * 40)
            self.assertFalse(report["blocked"])
            self.assertEqual(report["updated"], ["old.yml"])
            self.assertEqual(report["adopted"], [])
            self.assertEqual(report["missing_from_catalog"], [])
            self.assertEqual(local.read_bytes(), missing.read_bytes())
            self.assertEqual(
                sync_module.parse_lock(lock)[missing.name], sync_module.sha256(missing),
            )
            self.assertFalse(
                sync_module.sync(source, target, lock, catalog_commit="d" * 40)["changed"]
            )

    def test_explicit_unenrollment_prevents_later_updates(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            template = source / "lint.yml"
            template.write_text("name: Original\n")
            local = target / ".github/workflows/lint.yml"
            local.write_bytes(template.read_bytes())
            lock = target / ".github/actions-lock.txt"
            sync_module.sync(source, target, lock, include=frozenset({template.name}))

            # The consumer deliberately removes the enrollment record.
            sync_module.write_lock(lock, {})
            template.write_text("name: Updated\n")
            report = sync_module.sync(source, target, lock)
            self.assertFalse(report["blocked"])
            self.assertFalse(report["changed"])
            self.assertEqual(local.read_text(), "name: Original\n")
            self.assertEqual(sync_module.parse_lock(lock), {})

    def test_v3_lock_records_catalog_provenance_and_sha256(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            content = "name: Same\n"
            source_file = source / "lint.yml"
            source_file.write_text(content, encoding="utf-8")
            (target / ".github/workflows/lint.yml").write_text(
                content, encoding="utf-8"
            )

            report = sync_module.sync(
                source,
                target,
                target / ".github/actions-lock.txt",
                catalog_commit="b" * 40,
                include=frozenset({"lint.yml"}),
            )

            self.assertTrue(report["changed"])
            records = sync_module.parse_lock_records(
                target / ".github/actions-lock.txt"
            )
            record = records["lint.yml"]
            self.assertEqual(record.algorithm, "sha256")
            self.assertEqual(record.digest, sync_module.sha256(source_file))
            self.assertEqual(record.catalog_commit, "b" * 40)

    def test_catalog_provenance_change_does_not_rewrite_workflow(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            content = "name: Same\n"
            source_file = source / "lint.yml"
            source_file.write_text(content, encoding="utf-8")
            target_file = target / ".github/workflows/lint.yml"
            target_file.write_text(content, encoding="utf-8")
            sync_module.write_lock(
                target / ".github/actions-lock.txt",
                {
                    "lint.yml": sync_module.LockEntry(
                        workflow="lint.yml",
                        algorithm="sha256",
                        digest=sync_module.sha256(source_file),
                        catalog_commit="b" * 40,
                    )
                },
            )
            before = target_file.stat().st_mtime_ns

            report = sync_module.sync(
                source,
                target,
                target / ".github/actions-lock.txt",
                catalog_commit="d" * 40,
            )

            self.assertTrue(report["changed"])
            self.assertEqual(report["provenance_updated"], ["lint.yml"])
            self.assertEqual(target_file.stat().st_mtime_ns, before)
            record = sync_module.parse_lock_records(
                target / ".github/actions-lock.txt"
            )["lint.yml"]
            self.assertEqual(record.catalog_commit, "d" * 40)



    def test_v2_lock_is_migrated_without_legacy_provenance(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            content = "name: Same\n"
            source_file = source / "lint.yml"
            source_file.write_text(content, encoding="utf-8")
            (target / ".github/workflows/lint.yml").write_text(content, encoding="utf-8")
            lock = target / ".github/actions-lock.txt"
            lock.write_text(
                "# workflow-lock-schema: 2\n"
                '{"workflow":"lint.yml","sha256":"'
                + sync_module.sha256(source_file)
                + '","platform_version":"v0.4.0","source_commit":"'
                + "a" * 40
                + '","catalog_commit":"'
                + "b" * 40
                + '"}\n',
                encoding="utf-8",
            )

            report = sync_module.sync(
                source,
                target,
                lock,
                catalog_commit="b" * 40,
            )

            self.assertTrue(report["changed"])
            migrated = lock.read_text(encoding="utf-8")
            self.assertIn("# workflow-lock-schema: 3", migrated)
            self.assertNotIn("platform_version", migrated)
            self.assertNotIn("source_commit", migrated)
            self.assertIn('"catalog_commit":"' + "b" * 40 + '"', migrated)

    def test_writes_single_line_github_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
                sync_module.write_output("changed", "true")

            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "changed=true\n",
            )

    def test_writes_multiline_github_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
                sync_module.write_output("summary", "line one\nline two\n")

            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "summary<<WORKFLOW_SYNC_SUMMARY\n"
                "line one\n"
                "line two\n"
                "WORKFLOW_SYNC_SUMMARY\n",
            )

    def test_mixed_result_summary_is_deterministic(self) -> None:
        summary = sync_module.render_summary(
            {
                "updated": ["a.yml"],
                "adopted": [],
                "unchanged": ["b.yml"],
                "skipped": ["c.yml"],
                "missing_from_catalog": [],
                "failed": ["a.yml"],
                "provenance_updated": [],
                "details": ["- a.yml: Patch failed"],
            }
        )

        self.assertIn("- Updated: 1", summary)
        self.assertIn("- Unchanged: 1", summary)
        self.assertIn("- Skipped: 1", summary)
        self.assertIn("- Failed: 1", summary)
        self.assertIn("- a.yml: Patch failed", summary)

    def test_dependabot_excludes_managed_workflows(self) -> None:
        temporary, source, target = self.fixture()
        with temporary:
            (source / "reuse.yml").write_text("name: REUSE\n")
            (target / ".github/workflows/reuse.yml").write_text("name: REUSE\n")
            (target / ".github/workflows/local.yml").write_text("name: Local\n")
            config = target / ".github/dependabot.yml"
            config.write_text(
                "version: 2\n"
                "updates:\n"
                "  - package-ecosystem: composer\n"
                "    directory: /\n"
                "\n"
                "  - package-ecosystem: \"github-actions\"\n"
                "    directory: \"/\"\n"
                "    schedule:\n"
                "      interval: daily\n"
                "\n"
                "  # Devcontainer images\n"
                "  - package-ecosystem: docker-compose\n"
                "    directory: /.devcontainer\n"
            )
            lock = target / ".github/actions-lock.txt"

            report = sync_module.sync(
                source, target, lock, include=frozenset({"reuse.yml"})
            )

            self.assertTrue(report["changed"])
            self.assertTrue(report["dependabot_updated"])
            self.assertEqual(
                config.read_text(),
                "version: 2\n"
                "updates:\n"
                "  - package-ecosystem: composer\n"
                "    directory: /\n"
                "\n"
                "  - package-ecosystem: \"github-actions\"\n"
                "    directory: \"/\"\n"
                "    schedule:\n"
                "      interval: daily\n"
                "    # BEGIN workflow catalog managed exclude-paths\n"
                "    exclude-paths:\n"
                "      - \".github/workflows/reuse.yml\"\n"
                "    # END workflow catalog managed exclude-paths\n"
                "\n"
                "  # Devcontainer images\n"
                "  - package-ecosystem: docker-compose\n"
                "    directory: /.devcontainer\n",
            )

            repeat = sync_module.sync(source, target, lock)

            self.assertFalse(repeat["changed"])
            self.assertFalse(repeat["dependabot_updated"])

    def test_dependabot_excludes_follow_enrollment_at_column_zero(self) -> None:
        temporary, _, target = self.fixture()
        with temporary:
            for name in ("a.yml", "b.yml"):
                (target / ".github/workflows" / name).write_text("name: x\n")
            config = target / ".github/dependabot.yml"
            config.write_text(
                "version: 2\n"
                "updates:\n"
                "- package-ecosystem: 'github-actions'  # actions\n"
                "  directory: '/'\n"
                "  # BEGIN workflow catalog managed exclude-paths\n"
                "  exclude-paths:\n"
                "    - \".github/workflows/old.yml\"\n"
                "  # END workflow catalog managed exclude-paths\n"
                "- package-ecosystem: composer\n"
                "  directory: '/'"
            )

            path, _ = sync_module.sync_dependabot_excludes(target, ["a.yml", "b.yml"])

            self.assertEqual(path, config)
            self.assertEqual(
                config.read_text(),
                "version: 2\n"
                "updates:\n"
                "- package-ecosystem: 'github-actions'  # actions\n"
                "  directory: '/'\n"
                "  # BEGIN workflow catalog managed exclude-paths\n"
                "  exclude-paths:\n"
                "    - \".github/workflows/a.yml\"\n"
                "    - \".github/workflows/b.yml\"\n"
                "  # END workflow catalog managed exclude-paths\n"
                "- package-ecosystem: composer\n"
                "  directory: '/'\n",
            )

            path, _ = sync_module.sync_dependabot_excludes(target, [])

            self.assertEqual(path, config)
            self.assertNotIn("exclude-paths", config.read_text())

    def test_dependabot_unmanaged_exclude_paths_are_preserved(self) -> None:
        temporary, _, target = self.fixture()
        with temporary:
            config = target / ".github/dependabot.yml"
            content = (
                "version: 2\n"
                "updates:\n"
                "  - package-ecosystem: github-actions\n"
                "    directory: /\n"
                "    exclude-paths:\n"
                "      - vendor/**\n"
            )
            config.write_text(content)

            path, details = sync_module.sync_dependabot_excludes(target, ["a.yml"])

            self.assertIsNone(path)
            self.assertEqual(config.read_text(), content)
            self.assertIn("own exclude-paths", details[0])

    def test_dependabot_ecosystem_key_order_and_comments(self) -> None:
        temporary, _, target = self.fixture()
        with temporary:
            config = target / ".github/dependabot.yml"
            config.write_text(
                "version: 2\n"
                "updates:\n"
                "  - directory: /\n"
                "    package-ecosystem: github-actions\n"
                "    schedule:\n"
                "# keep weekly\n"
                "      interval: weekly\n"
                "  # next entry\n"
                "  - directory: /\n"
                "    package-ecosystem: composer\n"
            )

            path, _ = sync_module.sync_dependabot_excludes(target, ["a.yml"])

            self.assertEqual(path, config)
            self.assertEqual(
                config.read_text(),
                "version: 2\n"
                "updates:\n"
                "  - directory: /\n"
                "    package-ecosystem: github-actions\n"
                "    schedule:\n"
                "# keep weekly\n"
                "      interval: weekly\n"
                "    # BEGIN workflow catalog managed exclude-paths\n"
                "    exclude-paths:\n"
                "      - \".github/workflows/a.yml\"\n"
                "    # END workflow catalog managed exclude-paths\n"
                "  # next entry\n"
                "  - directory: /\n"
                "    package-ecosystem: composer\n",
            )

    def test_dependabot_quoted_unmanaged_exclude_paths_are_preserved(self) -> None:
        temporary, _, target = self.fixture()
        with temporary:
            config = target / ".github/dependabot.yml"
            for key in ('"exclude-paths"', "'exclude-paths'"):
                content = (
                    "version: 2\n"
                    "updates:\n"
                    "  - package-ecosystem: github-actions\n"
                    "    directory: /\n"
                    f"    {key}:\n"
                    "      - vendor/**\n"
                )
                config.write_text(content)

                path, details = sync_module.sync_dependabot_excludes(target, ["a.yml"])

                self.assertIsNone(path)
                self.assertEqual(config.read_text(), content)
                self.assertIn("own exclude-paths", details[0])

    def test_dependabot_config_is_optional(self) -> None:
        temporary, _, target = self.fixture()
        with temporary:
            self.assertEqual(
                sync_module.sync_dependabot_excludes(target, ["a.yml"]), (None, [])
            )


if __name__ == "__main__":
    unittest.main()

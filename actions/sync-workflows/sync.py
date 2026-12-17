#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 LibreCode coop and contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import NamedTuple
from pathlib import Path

LOCK_HEADER = (
    "# SPDX-FileCopyrightText: 2025 Nextcloud GmbH and Nextcloud contributors\n"
    "# SPDX-" + "License-Identifier: MIT\n"
)
LOCK_SCHEMA_HEADER = "# workflow-lock-schema: 3\n"


class LockEntry(NamedTuple):
    workflow: str
    algorithm: str
    digest: str
    catalog_commit: str = ""
    legacy_provenance: bool = False

    def to_json(self) -> str:
        payload = {
            "workflow": self.workflow,
            "sha256": self.digest,
            "catalog_commit": self.catalog_commit,
        }
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _valid_hex(value: str, length: int) -> bool:
    return len(value) == length and all(
        character in "0123456789abcdef" for character in value
    )


def parse_lock_records(path: Path) -> dict[str, LockEntry]:
    if not path.is_file():
        return {}

    entries: dict[str, LockEntry] = {}
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        if line.startswith("{"):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"invalid lock JSON at line {line_number}"
                ) from error

            if not isinstance(payload, dict):
                raise ValueError(f"invalid lock entry at line {line_number}")

            workflow = payload.get("workflow")
            digest = payload.get("sha256")
            if not isinstance(workflow, str) or not workflow:
                raise ValueError(f"invalid workflow at line {line_number}")
            if not isinstance(digest, str) or not _valid_hex(digest, 64):
                raise ValueError(f"invalid SHA-256 at line {line_number}")

            entry = LockEntry(
                workflow=workflow,
                algorithm="sha256",
                digest=digest,
                catalog_commit=str(payload.get("catalog_commit", "")),
                legacy_provenance=(
                    "platform_version" in payload or "source_commit" in payload
                ),
            )
        else:
            parts = line.split()
            if len(parts) != 2:
                raise ValueError(f"invalid lock entry at line {line_number}")

            digest, workflow = parts
            if not _valid_hex(digest, 32):
                raise ValueError(f"invalid MD5 at line {line_number}")
            entry = LockEntry(
                workflow=workflow,
                algorithm="md5",
                digest=digest,
            )

        if entry.workflow in entries:
            raise ValueError(f"duplicate lock entry: {entry.workflow}")
        entries[entry.workflow] = entry

    return entries


def parse_lock(path: Path) -> dict[str, str]:
    return {
        name: entry.digest
        for name, entry in parse_lock_records(path).items()
    }


def write_lock(
    path: Path,
    entries: dict[str, LockEntry | str],
) -> None:
    lines = [LOCK_HEADER.rstrip("\n"), ""]

    if entries and all(isinstance(value, str) for value in entries.values()):
        lines.extend(
            f"{entries[name]} {name}"
            for name in sorted(entries)
        )
    else:
        lines.extend([LOCK_SCHEMA_HEADER.rstrip("\n"), ""])
        for name in sorted(entries):
            value = entries[name]
            if isinstance(value, str):
                raise ValueError("cannot mix legacy and v2 lock entries")
            if value.algorithm == "md5":
                lines.append(f"{value.digest} {name}")
            else:
                lines.append(value.to_json())

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def matches_content(entry: LockEntry, content: bytes) -> bool:
    if entry.algorithm not in {"md5", "sha256"}:
        raise ValueError(f"unsupported lock digest algorithm: {entry.algorithm}")
    return hashlib.new(entry.algorithm, content, usedforsecurity=False).hexdigest() == entry.digest


def desired_entry(
    workflow: str,
    source_file: Path,
    *,
    catalog_commit: str,
) -> LockEntry:
    return LockEntry(
        workflow=workflow,
        algorithm="sha256",
        digest=sha256(source_file),
        catalog_commit=catalog_commit,
    )


def apply_patch(target_root: Path, target_file: Path, *, reverse: bool = False) -> tuple[bool, str]:
    patch_file = Path(f"{target_file}.patch")
    if not patch_file.is_file():
        return True, ""

    relative_patch = patch_file.relative_to(target_root)
    result = subprocess.run(
        ["patch", "--batch", "--reverse" if reverse else "--forward", "-p1"],
        cwd=target_root,
        input=patch_file.read_bytes(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    output = result.stdout.decode("utf-8", errors="replace").strip()
    if result.returncode == 0:
        return True, f"Patch applied: {relative_patch}"

    return False, f"Patch failed: {relative_patch}\n{output}"


def render_expected(
    content: bytes,
    target_file: Path,
    *,
    reverse: bool = False,
) -> tuple[bytes | None, bool, str]:
    patch_file = Path(f"{target_file}.patch")
    if not patch_file.is_file():
        return content, True, ""

    with tempfile.TemporaryDirectory() as directory:
        candidate_root = Path(directory)
        candidate_file = candidate_root / ".github/workflows" / target_file.name
        candidate_file.parent.mkdir(parents=True)
        candidate_file.write_bytes(content)
        shutil.copyfile(patch_file, Path(f"{candidate_file}.patch"))
        patch_ok, patch_message = apply_patch(candidate_root, candidate_file, reverse=reverse)
        if not patch_ok:
            return None, False, patch_message
        return candidate_file.read_bytes(), True, patch_message


def matches_locked_workflow(entry: LockEntry, target_file: Path, local: bytes) -> bool:
    if matches_content(entry, local):
        return True
    # Recover the previous catalog bytes without fetching history. The checksum
    # and forward round trip must both match before replacing the installed file.
    original, ok, _ = render_expected(local, target_file, reverse=True)
    if not ok or original is None or not matches_content(entry, original):
        return False
    expected, ok, _ = render_expected(original, target_file)
    return ok and expected == local


def workflow_files(source: Path) -> list[Path]:
    return sorted(
        path
        for path in source.iterdir()
        if path.is_file() and path.suffix in {".yml", ".yaml"}
    )


DEPENDABOT_CONFIGS = (".github/dependabot.yml", ".github/dependabot.yaml")
DEPENDABOT_EXCLUDE_BEGIN = "# BEGIN workflow catalog managed exclude-paths"
DEPENDABOT_EXCLUDE_END = "# END workflow catalog managed exclude-paths"
_UPDATES_KEY = re.compile(r"^[\"']?updates[\"']?[ ]*:[ ]*(?:#.*)?$")
_LIST_ITEM = re.compile(r"^(?P<indent>[ ]*)-(?P<gap>[ ]+)\S")


def _mapping_key(name: str) -> re.Pattern[str]:
    return re.compile(rf"^(?P<quote>[\"']?){re.escape(name)}(?P=quote)[ ]*:(?:[ ]+|$)")


_ECOSYSTEM_KEY = re.compile(
    r"^(?P<quote>[\"']?)package-ecosystem(?P=quote)[ ]*:[ ]*"
    r"(?P<value_quote>[\"']?)(?P<ecosystem>[A-Za-z0-9_-]+)(?P=value_quote)[ ]*(?:#.*)?$"
)
_EXCLUDE_PATHS_KEY = _mapping_key("exclude-paths")


def _indentation(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_comment_or_blank(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def _item_keys(item: list[str], key_indent: int) -> list[str]:
    """Return the item's own top-level mapping entries, without indentation."""
    first = item[0][key_indent:]
    keys = [first]
    keys.extend(
        line[key_indent:]
        for line in item[1:]
        if not _is_comment_or_blank(line) and _indentation(line) == key_indent
    )
    return keys


def sync_dependabot_excludes(
    target: Path, managed: list[str]
) -> tuple[Path | None, list[str]]:
    """Keep Dependabot away from workflows that the catalog owns.

    Every github-actions update entry of the consumer's Dependabot
    configuration receives a marked ``exclude-paths`` block listing the
    managed workflows, so action pins in them only change through the
    catalog. Returns the rewritten configuration path, if any, and details.
    """
    config = next(
        (target / name for name in DEPENDABOT_CONFIGS if (target / name).is_file()),
        None,
    )
    if config is None:
        return None, []

    original = config.read_text(encoding="utf-8")
    lines = original.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    details: list[str] = []
    result: list[str] = []

    updates = next(
        (number for number, line in enumerate(lines) if _UPDATES_KEY.match(line.rstrip("\n"))),
        None,
    )
    if updates is None:
        return None, details
    first_item = next(
        (
            number
            for number in range(updates + 1, len(lines))
            if not _is_comment_or_blank(lines[number])
        ),
        None,
    )
    first_match = (
        _LIST_ITEM.match(lines[first_item]) if first_item is not None else None
    )
    if first_match is None:
        return None, details
    item_indent = len(first_match["indent"])

    result.extend(lines[:first_item])
    index = first_item
    while index < len(lines):
        match = _LIST_ITEM.match(lines[index])
        if match is None or len(match["indent"]) != item_indent:
            result.append(lines[index])
            index += 1
            continue

        key_indent = item_indent + 1 + len(match["gap"])
        # Comments do not end a YAML collection: only content does.
        end = index + 1
        while end < len(lines):
            if not _is_comment_or_blank(lines[end]) and _indentation(lines[end]) <= item_indent:
                break
            end += 1
        # Blank lines and comments shallower than the item's keys right before
        # the next entry belong to that entry, not to this one.
        while end > index + 1 and (
            not lines[end - 1].strip()
            or (
                lines[end - 1].lstrip().startswith("#")
                and _indentation(lines[end - 1]) < key_indent
            )
        ):
            end -= 1

        item: list[str] = []
        inside_block = False
        for line in lines[index:end]:
            stripped = line.strip()
            if stripped == DEPENDABOT_EXCLUDE_BEGIN:
                inside_block = True
                continue
            if stripped == DEPENDABOT_EXCLUDE_END:
                inside_block = False
                continue
            if not inside_block:
                item.append(line)

        keys = _item_keys(item, key_indent)
        ecosystem = next(
            (found for key in keys if (found := _ECOSYSTEM_KEY.match(key.rstrip("\n")))),
            None,
        )
        if ecosystem is None or ecosystem["ecosystem"] != "github-actions":
            result.extend(lines[index:end])
            index = end
            continue

        indent = " " * key_indent
        if any(_EXCLUDE_PATHS_KEY.match(key) for key in keys):
            details.append(
                f"- {config.relative_to(target)}: github-actions entry already has "
                "its own exclude-paths; add the managed workflows to it by hand"
            )
        elif managed:
            item.extend(
                [
                    f"{indent}{DEPENDABOT_EXCLUDE_BEGIN}\n",
                    f"{indent}exclude-paths:\n",
                    *(
                        f'{indent}  - ".github/workflows/{name}"\n'
                        for name in managed
                    ),
                    f"{indent}{DEPENDABOT_EXCLUDE_END}\n",
                ]
            )
        result.extend(item)
        index = end

    rendered = "".join(result)
    if rendered == original:
        return None, details

    config.write_text(rendered, encoding="utf-8")
    details.append(
        f"- {config.relative_to(target)}: Dependabot excludes the "
        f"{len(managed)} managed workflow(s)"
    )
    return config, details


def sync(
    source: Path,
    target: Path,
    lock_path: Path,
    *,
    catalog_commit: str = "",
    include: frozenset[str] | None = None,
) -> dict[str, object]:
    if not source.is_dir():
        raise ValueError(f"source directory does not exist: {source}")
    if not target.is_dir():
        raise ValueError(f"target directory does not exist: {target}")

    entries = parse_lock_records(lock_path)
    updated: list[str] = []
    adopted: list[str] = []
    unchanged: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    diverged: list[str] = []
    provenance_updated: list[str] = []
    details: list[str] = []

    source_by_name = {path.name: path for path in workflow_files(source)}
    scoped_entries = set(entries)
    if include is not None:
        if not include or any(
            name != Path(name).name or not name.endswith((".yml", ".yaml"))
            for name in include
        ):
            raise ValueError("include must contain plain workflow filenames")
        missing = include - source_by_name.keys()
        if missing:
            raise ValueError(f"workflow not found in catalog: {', '.join(sorted(missing))}")
        source_by_name = {
            name: path for name, path in source_by_name.items() if name in include
        }
        scoped_entries &= include

    missing_from_catalog = sorted(scoped_entries - set(source_by_name))
    for name in missing_from_catalog:
        details.append(
            f"- {name}: missing from catalog; retaining enrollment and local workflow"
        )

    for name in sorted(scoped_entries):
        if name in source_by_name:
            target_file = target / ".github/workflows" / name
            if not target_file.is_file():
                failed.append(name)
                diverged.append(name)
                details.append(
                    f"- {name}: managed workflow is missing from the consumer repository"
                )

    for name, source_file in source_by_name.items():
        target_file = target / ".github/workflows" / name
        if include is None and name not in entries:
            skipped.append(name)
            if target_file.is_file():
                details.append(f"- {name}: installed but not enrolled; skipped")
            continue

        if not target_file.is_file():
            if name not in entries:
                skipped.append(name)
            continue

        locked = entries.get(name)
        desired = desired_entry(
            name,
            source_file,
            catalog_commit=catalog_commit,
        )

        source_content = source_file.read_bytes()
        local = target_file.read_bytes()
        expected, patch_ok, patch_message = render_expected(source_content, target_file)
        if not patch_ok or expected is None:
            failed.append(name)
            details.append(f"- {name}: {patch_message}")
            continue

        if locked is None:
            if local != expected:
                failed.append(name)
                diverged.append(name)
                details.append(
                    f"- {name}: local workflow differs from catalog + local patch; "
                    "add or update a .patch file before adopting it"
                )
                continue

            entries[name] = desired
            adopted.append(name)
            if patch_message:
                details.append(f"- {name}: adopted; {patch_message}")
            continue

        if local == expected:
            if locked != desired:
                entries[name] = desired
                provenance_updated.append(name)
                details.append(
                    f"- {name}: lock provenance migrated/updated without rewriting workflow"
                )
            else:
                unchanged.append(name)
            continue

        if matches_content(locked, source_content) or not matches_locked_workflow(
            locked, target_file, local
        ):
            failed.append(name)
            diverged.append(name)
            details.append(
                f"- {name}: local workflow diverged from the locked catalog "
                "version and local patch"
            )
            continue

        target_file.write_bytes(expected)
        entries[name] = desired
        updated.append(name)
        if patch_message:
            details.append(f"- {name}: {patch_message}")

    lock_changed = bool(updated or adopted or provenance_updated)
    if lock_changed:
        write_lock(lock_path, entries)

    managed = sorted(
        name for name in entries if (target / ".github/workflows" / name).is_file()
    )
    dependabot_config, dependabot_details = sync_dependabot_excludes(target, managed)
    details.extend(dependabot_details)

    return {
        "changed": lock_changed or dependabot_config is not None,
        "dependabot_updated": dependabot_config is not None,
        "patch_failed": bool(set(failed) - set(diverged)),
        "blocked": bool(diverged or failed),
        "updated": updated,
        "adopted": adopted,
        "unchanged": unchanged,
        "skipped": skipped,
        "failed": failed,
        "diverged": diverged,
        "provenance_updated": provenance_updated,
        "details": details,
        "missing_from_catalog": missing_from_catalog,
    }


def render_summary(report: dict[str, object]) -> str:
    lines = [
        "## Workflow synchronization",
        "",
        f"- Updated: {len(report['updated'])}",
        f"- Adopted: {len(report['adopted'])}",
        f"- Provenance updated: {len(report['provenance_updated'])}",
        f"- Unchanged: {len(report['unchanged'])}",
        f"- Skipped: {len(report['skipped'])}",
        f"- Missing from catalog (enrollment retained): {len(report['missing_from_catalog'])}",
        f"- Failed: {len(report['failed'])}",
    ]

    details = report["details"]
    if details:
        lines.extend(["", "### Details", "", *details])

    lines.append("")
    return "\n".join(lines)


def write_output(name: str, value: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        return

    with Path(output).open("a", encoding="utf-8") as handle:
        if "\n" in value:
            delimiter = f"WORKFLOW_SYNC_{name.upper()}"
            handle.write(f"{name}<<{delimiter}\n{value}{delimiter}\n")
        else:
            handle.write(f"{name}={value}\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--lock-file", default=".github/actions-lock.txt")
    parser.add_argument("--catalog-commit", default="")
    parser.add_argument("--include", default="", help="Explicit catalog filenames to adopt or update; defaults to the lock file")
    args = parser.parse_args()

    try:
        source = args.source.resolve()
        target = args.target.resolve()
        lock_path = target / args.lock_file

        requested = [item.strip() for item in args.include.split(",")] if args.include else []
        if any(not item for item in requested):
            raise ValueError("--include must list nonempty workflow filenames")

        report = sync(
            source,
            target,
            lock_path,
            catalog_commit=args.catalog_commit,
            include=frozenset(requested) if requested else None,
        )

        summary = render_summary(report)
        summary_root = Path(os.environ.get("RUNNER_TEMP", target / ".github"))
        summary_path = summary_root / "workflow-sync-summary.md"
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(summary, encoding="utf-8")
        step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if step_summary:
            with Path(step_summary).open("a", encoding="utf-8") as handle:
                handle.write(summary)

        write_output("patch_failed", str(report["patch_failed"]).lower())
        write_output("blocked", str(report["blocked"]).lower())
        write_output("updated", json.dumps(report["updated"], separators=(",", ":")))
        write_output("failed", json.dumps(report["failed"], separators=(",", ":")))
        write_output("summary", summary)
        write_output("summary_file", str(summary_path))

        print(json.dumps(report, indent=2, sort_keys=True))
        # Publish the completion marker only after the full result is available.
        write_output("changed", str(report["changed"]).lower())
        return 1 if report["blocked"] else 0
    except (OSError, ValueError) as error:
        parser.error(str(error))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

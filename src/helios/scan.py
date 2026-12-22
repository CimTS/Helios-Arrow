"""Read static facts, compute cuts and render portable artifacts."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict
from functools import cache
from pathlib import Path

from . import cards, files, godot, javascript, python, seams, wiring

READERS = {".py": python, ".gd": godot, ".js": javascript, ".mjs": javascript}


def _symbol(symbol):
    fields = asdict(symbol)
    del fields["bindings"]
    return {k: sorted(v) if isinstance(v, set) else v for k, v in fields.items()}


def _facts(facts):
    return {
        "language": facts.language,
        "globals": sorted(facts.globals),
        "imports": facts.imports,
        "exports": sorted(facts.exports),
        "signals": sorted(facts.signals),
        "variables": sorted(facts.variables),
        "constants": sorted(facts.constants),
        "onready": sorted(facts.onready),
        "class_name": facts.class_name,
        "nodes": facts.nodes,
        "preloads": sorted(facts.preloads),
        "symbols": [_symbol(s) for s in facts.symbols],
        "module": _symbol(facts.module),
        "unused_imports": facts.unused_imports,
    }


def _project(root, project):
    if project is None:
        slug = re.sub("[^a-z0-9-]+", "-", root.name.lower()).strip("-")[:64]
        return slug if slug and cards.safe(slug) else "project"
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", project) or not cards.safe(project):
        raise ValueError("expected a public lowercase project id with digits or hyphens")
    return project


def scan(repo: Path, *, project=None, max_lines=300, preload_warn_kb=40, only="**", top=10):
    root = files.target(repo)
    if min(max_lines, preload_warn_kb, top) < 1:
        raise ValueError("line, warning and result limits must be positive")
    audit = {
        "schema_version": 1,
        "project": _project(root, project),
        "only": only,
        "max_lines": max_lines,
        "preload_warn_kb": preload_warn_kb,
        "preload_limit_bytes": wiring.CAP,
        "top": top,
        "files": [],
        "errors": [],
    }
    selected, available, walk_errors = files.inventory(root, only)
    audit["errors"].extend(walk_errors)
    # Sibling scripts share a page and worker. Re-read both on the next scan.
    references = cache(wiring.browser_references)
    mentions = defaultdict(Counter)
    parsed = []
    for path in selected:
        reader = READERS[Path(path).suffix]
        try:
            raw = files.read(root / path)
            text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            if reader == python:
                facts = reader.analyze(text, package=Path(path).name == "__init__.py")
            else:
                facts = reader.analyze(text)
            lines = len(raw.splitlines())
            alert = len(raw) > 1000 * preload_warn_kb
            large = lines > max_lines or alert
            graph, cuts = seams.ranked(facts, raw) if large else ([], [])
            row = {
                "path": path,
                "lines": lines,
                "bytes": len(raw),
                "oversized": large,
                "over_line_limit": lines > max_lines,
                "preload_warning": alert,
                **_facts(facts),
                "graph": graph,
                "seams": cuts[:top],
                "wiring": wiring.plan(path, facts.language, available, references=references),
            }
            row["preload"] = cards.budget(row)
            audit["files"].append(row)
            mentions[facts.language].update(facts.mentions)
            parsed.append((row, facts))
        except (SyntaxError, UnicodeError, ValueError, RecursionError, OSError) as exc:
            audit["errors"].append(
                {"path": path, "error": type(exc).__name__, "line": getattr(exc, "lineno", None)}
            )
    for row, facts in parsed:
        row["dead_helpers"] = facts.dead(mentions[facts.language])
    audit["errors"].sort(key=lambda item: item["path"])
    backlog = cards.propose(audit)
    return audit, backlog


def _cell(value):
    return str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def report(audit):
    rows = audit["files"]
    lines = [
        f"# Helios audit for {audit['project']}",
        "",
        f"Scanned {len(rows)} files. {len(audit['errors'])} unreadable or invalid. "
        f"{sum(r['oversized'] for r in rows)} oversized. Proposed {len(audit['cards'])} splits.",
        f"Thresholds are {audit['max_lines']} lines and {audit['preload_warn_kb']} KB. "
        "The muse-glimmer card ceiling is 75,000 bytes including wiring, below the approximate 83 KB preload cap.",
        "Line spans are inclusive. The moved total excludes gaps. Review dynamic uses before removing any helper.",
        "",
        "## Inventory",
        "",
        "| Source | Lines | Bytes | Flags | Helpers to check | Unused imports |",
        "| --- | ---: | ---: | --- | ---: | ---: |",
    ]
    for row in rows:
        flags = [
            label
            for key, label in [("over_line_limit", "lines"), ("preload_warning", "preload")]
            if row[key]
        ]
        lines.append(
            f"| {_cell(row['path'])} | {row['lines']} | {row['bytes']} | {', '.join(flags)} | "
            f"{len(row['dead_helpers'])} | {len(row['unused_imports'])} |"
        )
    for error in audit["errors"]:
        lines.append(
            f"- Skipped {_cell(error['path'])} ({error['error']}, line {error['line'] or 'unknown'})"
        )
    lines.extend(["", "## Reference checks", ""])
    for row in rows:
        for key, what in [
            ("dead_helpers", "Possibly unused helper"),
            ("unused_imports", "Unused import"),
        ]:
            for hit in row[key]:
                lines.append(f"- {what} {hit['name']} in {row['path']} at L{hit['line']}")
    lines.extend(["", "## Ranked extraction options", ""])
    for row in rows:
        if not row["oversized"]:
            continue
        lines.extend(
            [
                f"### {row['path']}",
                "",
                cards.preload_text(row),
                " ".join(row["wiring"]["notes"]),
                row.get("withheld") or f"Proposed card {row['card_id']}",
                "",
            ]
        )
        for i, seam in enumerate(row["seams"], 1):
            lines.append(
                f"{i}. **{cards.members_text(seam)}** — {seam['lines']} lines, {seam['bytes']} bytes. "
                f"Score {seam['score']}, cohesion {seam['cohesion']}, boundary {seam['boundary_count']}. "
                + cards.dependencies(seam)
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def artifacts(audit, backlog):
    return {
        "report.md": report(audit),
        "audit.json": json.dumps(audit, indent=2, sort_keys=True) + "\n",
        "proposed_split_cards.md": backlog,
    }

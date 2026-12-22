"""Identify existing edit and compatibility surfaces without running repo tooling."""

import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlsplit

from .files import read
from .tokens import lex

CAP = 75_000
QUOTED = re.compile(r"""(['"\x60])(.*?)(?<!\\)\1""")


def _local_path(page, src):
    """Resolve a static URL relative to a repository path, without fetching it."""
    try:
        url = urlsplit(urljoin("/" + quote(page), src.strip()))
    except ValueError:
        return None
    if url.scheme or url.netloc:
        return None
    return unquote(url.path).removeprefix("/")


class Scripts(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.scripts = {}

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (src := dict(attrs).get("src")):
            if path := _local_path(self.page, src):
                self.scripts[path] = self.getpos()[0]


def _worker_paths(sw, text):
    try:
        tokens = lex(text)
    except ValueError:
        # An unfinished worker should not prevent analysis of its neighbors.
        literals = (match.group(2) for match in QUOTED.finditer(text))
    else:
        literals = filter(None, (t.literal for t in tokens))
    return {path for src in literals if (path := _local_path(sw, src))}


def browser_references(name, path):
    text = read(path).decode("utf-8", "replace")
    if path.name == "sw.js":
        return _worker_paths(name, text)
    scripts = Scripts(name)
    scripts.feed(text)
    return scripts.scripts


def _referenced(paths, source):
    glob = "*" + source.suffix
    return any(
        str(path) in paths for path in (source, source.parent / glob, source.parent / "**" / glob)
    )


def _unique(items):
    seen = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


def _dashboard_inputs(source, available):
    candidates = {
        str(source.with_name("dashboard_ui.py")),
        str(source.with_name("surface_baseline.json")),
    }
    # Aurora keeps the assembler and the compatibility baseline in a parallel
    # nodes tree. Anchor both to this app, even in a multi-project checkout.
    if source.parent.name == "dashboard":
        ui = source.parent.parent / "nodes/aurora_nodes/dashboard_ui.py"
        if str(ui) in available:
            candidates.add(str(ui))
            candidates.add(str(ui.parent.parent / "tests/surface_baseline.json"))
    elif source.match("nodes/aurora_nodes/dashboard_ui.py"):
        candidates.add(str(source.parent.parent / "tests/surface_baseline.json"))
    return sorted(candidates)


def plan(path, language, available, *, references=browser_references):
    source = PurePosixPath(path)
    files = []
    notes = []
    verify = []

    def include(name):
        if name in available and name != path:
            files.append({"path": name, "bytes": available[name].stat().st_size})
            return True
        return False

    if language == "javascript":
        html, sw, version = (
            str(source.with_name(n)) for n in ("index.html", "sw.js", "version.js")
        )
        if html in available:
            scripts = references(html, available[html])
            if (line := scripts.get(path)) and include(html):
                notes.append(
                    f"Preserve index.html script order at line {line}. Load the new dependency before its consumer."
                )
                verify.append("Check startup in script order.")
        if sw in available:
            paths = references(sw, available[sw])
            if path == sw or _referenced(paths, source):
                include(sw)
                version_hit = _referenced(paths, PurePosixPath(version))
                build = " and version.js" if version_hit and include(version) else ""
                notes.append(f"Refresh the sw.js precache{build} with the project cache workflow.")
                verify.append("Check a fresh install and offline reload.")
        notes.append("Retain exports, receiver binding and initialization order.")
    elif language == "python":
        if "dashboard" in source.parts or source.name == "dashboard_ui.py":
            for name in _dashboard_inputs(source, available):
                if not include(name):
                    continue
                if name.endswith("dashboard_ui.py"):
                    notes.append("Keep dashboard_ui.py assembly order unchanged.")
                    verify.append("Exercise desktop and phone routes.")
                else:
                    notes.append("Keep surface_baseline.json unchanged.")
                    verify.append("Compare the assembled surfaces with the baseline.")
        notes.append("Keep imports acyclic and existing entry points intact.")
    else:
        notes.append(
            "Bind the sibling with preload() or a unique class_name. Preserve existing scene paths, callbacks and signal connections."
        )
        verify.append("Load the script in Godot and exercise the affected scene or harness.")
    return {"files": files, "notes": _unique(notes), "verify": _unique(verify)}

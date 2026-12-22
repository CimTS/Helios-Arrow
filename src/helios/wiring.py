"""Identify existing edit and compatibility surfaces without running repo tooling."""

import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urljoin

from .files import read

CAP = 75_000
QUOTED = re.compile(r"""(['"])(.*?)(?<!\\)\1""")
URL = re.compile(r"""https?://[^\s'"\\]+""")
ALL_SCRIPTS = {"*.js", "**/*.js", "*.mjs", "**/*.mjs"}


class Scripts(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.page = "/" + page
        self.scripts = {}

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            src = (dict(attrs).get("src") or "").strip().split("?")[0].split("#")[0]
            try:
                # Resolve local references against the page. Remote URLs retain their host.
                path = urljoin(self.page, src)
            except ValueError:
                return  # Malformed URL in an unrelated script tag.
            self.scripts[path] = self.getpos()[0]


def _tokens(text):
    found = [match.group(2) for match in QUOTED.finditer(text)]
    found.extend(match.group(0) for match in URL.finditer(text))
    for token in found:
        cleaned = token.split("?", 1)[0].split("#", 1)[0].removeprefix("./")
        if cleaned:
            yield cleaned


def _referenced(text, relative, basename):
    tokens = list(_tokens(text))
    if any(token in ALL_SCRIPTS for token in tokens):
        return True
    for token in tokens:
        if token == relative or token == basename or PurePosixPath(token).name == basename:
            return True
    return False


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


def plan(path, language, available):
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
            scripts = Scripts(html)
            scripts.feed(read(available[html]).decode("utf-8", "replace"))
            if (line := scripts.scripts.get("/" + path)) and include(html):
                notes.append(
                    f"Preserve index.html script order at line {line}. Load the new dependency before its consumer."
                )
                verify.append("Check startup in script order.")
        if sw in available:
            worker = read(available[sw]).decode("utf-8", "replace")
            if path == sw or _referenced(worker, path, source.name):
                include(sw)
                version_hit = _referenced(worker, version, "version.js")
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

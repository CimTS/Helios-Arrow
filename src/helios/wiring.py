"""Identify existing edit and compatibility surfaces without running repo tooling."""

from html.parser import HTMLParser
from pathlib import PurePosixPath

from .files import read

CAP = 75_000


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = {}

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            src = (dict(attrs).get("src") or "").split("?")[0].split("#")[0]
            self.scripts[src.removeprefix("./")] = self.getpos()[0]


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
            scripts = Scripts()
            scripts.feed(read(available[html]).decode("utf-8", "replace"))
            if source.name in scripts.scripts and include(html):
                line = scripts.scripts[source.name]
                notes.append(
                    f"Preserve index.html script order at line {line}. Load the new dependency before its consumer."
                )
                verify.append("Check startup in script order.")
        if sw in available and path != sw:
            worker = read(available[sw]).decode("utf-8", "replace")
            if source.name in worker or "precache" in worker.lower():
                include(sw)
                build = " and version.js" if "version.js" in worker and include(version) else ""
                notes.append(f"Refresh the sw.js precache{build} with the project cache workflow.")
                verify.append("Check a fresh install and offline reload.")
        notes.append("Retain exports, receiver binding and initialization order.")
    elif language == "python":
        if "dashboard" in source.parts:
            for name in sorted(available):
                if PurePosixPath(name).name in {
                    "dashboard_ui.py",
                    "surface_baseline.json",
                } and include(name):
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
    return {"files": files, "notes": notes, "verify": verify}

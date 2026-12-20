"""Run the checkout as a user would, outside both the checkout and the scanned tree."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

COMMAND = Path(__file__).resolve().parents[1] / "helios"


class Checkout:
    def __init__(self, tmp_path):
        self.root = tmp_path / "project"
        self.root.mkdir()
        # Pin the worktree boundary even if the temp directory is inside another repo.
        (self.root / ".git").write_text("gitdir: ../metadata\n")
        self.out = tmp_path / "out"

    def run(self, *args, root=None, out=None, seed=None):
        env = os.environ.copy()
        if seed is not None:
            env["PYTHONHASHSEED"] = seed
        return subprocess.run(
            [
                sys.executable,
                "-B",
                COMMAND,
                "scan",
                root or self.root,
                "--out",
                out or self.out,
                *args,
            ],
            cwd=self.root.parent,
            env=env,
            capture_output=True,
            text=True,
        )

    def source(self, filename, text):
        """Audit a single reader fixture, including its original line endings."""
        self.path = self.root / filename
        self.raw = text.encode()
        self.path.write_bytes(self.raw)
        return self.run("--max-lines", "1")

    def analysis(self):
        """Check the serialized facts against the reader's direct result."""
        from helios import godot, javascript, python

        reader = {".py": python, ".js": javascript, ".gd": godot}[self.path.suffix]
        assert self.path.read_bytes() == self.raw
        facts = reader.analyze(self.raw.decode())
        [row] = self.audit["files"]
        assert row["path"] == self.path.name
        assert row["bytes"] == len(self.raw)
        assert row["language"] == facts.language
        assert row["dead_helpers"] == facts.dead(facts.mentions)
        assert row["unused_imports"] == facts.unused_imports
        assert [s["name"] for s in row["symbols"]] == [s.name for s in facts.symbols]
        return facts

    def ranked(self):
        from helios.seams import ranked

        graph, seams = ranked(self.analysis(), self.raw)
        [row] = self.audit["files"]
        assert row["graph"] == graph
        assert row["seams"] == seams[:10]
        return graph, seams

    def compare_scan(self, **options):
        """Compare published files with the in-process API on the same inputs."""
        from helios.scan import scan

        audit, backlog = scan(self.root, **options)
        assert self.audit == audit
        assert (self.out / "proposed_split_cards.md").read_bytes() == backlog.encode()
        return audit, backlog

    @property
    def audit(self):
        return json.loads((self.out / "audit.json").read_text())


@pytest.fixture
def checkout(tmp_path):
    return Checkout(tmp_path)

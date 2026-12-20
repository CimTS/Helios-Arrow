import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helios import files
from helios.cli import main
from helios.scan import scan

ROOT = Path(__file__).resolve().parents[1]


def run(root, out, *args):
    return main(["scan", str(root), "--out", str(out), *args])


def contents(path):
    return {p.name: p.read_bytes() for p in path.iterdir()}


@pytest.mark.parametrize(
    ("pattern", "name", "result"),
    [
        ("dashboard/*.py", "dashboard/model.py", True),
        ("dashboard/*.py", "dashboard/hidden/model.py", False),
        ("dashboard/*.py", "other/dashboard/model.py", False),
        ("scripts/**/*.gd", "scripts/root.gd", True),
        ("scripts/**/*.gd", "scripts/a/b/ui.gd", True),
        ("./scripts/**/*.gd", "scripts/lib/scene.gd", True),
        ("**/*.js", "file.mjs", False),
        ("**/*.js", "file.js", True),
    ],
)
def test_repository_globs(pattern, name, result):
    assert files.matches(name, pattern) == result


def test_repeatable_across_hash_seeds_and_external_output_only(tmp_path):
    root = tmp_path / "example"
    root.mkdir()
    (root / "mixed.py").write_text("import math\nX=1\ndef a():\n" + "    math.sqrt(X)\n" * 44)
    (root / "ui.js").write_text("function show() {\n" + '  $("bar");\n  $("foo");\n' * 25 + "}\n")
    initial = contents(root)
    outputs = []
    for seed in ("1", "44"):
        out = tmp_path / seed
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "helios"),
                "scan",
                str(root),
                "--out",
                str(out),
                "--max-lines",
                "40",
            ],
            check=True,
            cwd=tmp_path,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        outputs.append(contents(out))
    assert outputs[0] == outputs[1]
    assert set(outputs[0]) == {"report.md", "audit.json", "proposed_split_cards.md"}
    assert len(json.loads(outputs[0]["audit.json"])["cards"]) == 2
    assert run(root, tmp_path / "1", "--max-lines", "40") == 0
    assert contents(tmp_path / "1") == outputs[0]
    assert contents(root) == initial


def test_never_imports_or_executes_target_or_reads_links_and_control_dirs(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    marker = tmp_path / "executed"
    (root / "code.py").write_text(f"open({str(marker)!r},'w')\n")
    (root / "link.py").symlink_to(root / "code.py")
    (root / "loop").symlink_to(root, target_is_directory=True)
    (root / "other.txt").write_text("ignored")
    for d in (".factory", ".git", "vendor", "dist", "node_modules", ".venv"):
        (root / d).mkdir()
        (root / d / "error.py").write_text("invalid =")
    (root / ".factory/cards.md").write_text("Do not change")
    audit, _ = scan(root)
    assert [r["path"] for r in audit["files"]] == ["code.py"]
    assert not audit["errors"]
    assert not marker.exists()
    assert (root / ".factory/cards.md").read_text() == "Do not change"


@pytest.mark.parametrize("excluded", ["kidsminecraft-serv", "pi-kids", ".factory", ".git"])
def test_reject_exclusions_before_filesystem_access(tmp_path, excluded):
    candidate = tmp_path / excluded / "src"
    with pytest.raises(ValueError, match="excluded"):
        files.target(candidate)
    with pytest.raises(ValueError, match="excluded"):
        files.output_dir(tmp_path / "other", candidate)


def test_no_writes_to_target_even_through_symlinks_or_dotdot(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(root, target_is_directory=True)
    for out in [
        root,
        root / "out",
        tmp_path / "a/../project/out",
        link,
        link / "out",
        tmp_path / ".factory",
    ]:
        with pytest.raises(SystemExit) as exc:
            run(root, out)
        assert exc.value.code == 2
    with pytest.raises(SystemExit):
        run(link, tmp_path / "results")
    assert list(root.iterdir()) == []


def test_scan_subtree_cannot_write_anywhere_in_worktree(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / ".git").write_text("gitdir: other")
    with pytest.raises(SystemExit):
        run(root / "src", root / "docs")
    assert not (root / "docs").exists()


@pytest.mark.parametrize("hardlink", [True, False])
def test_existing_output_link_cannot_mutate_target(tmp_path, hardlink):
    root = tmp_path / "target"
    root.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    data = root / "src.py"
    data.write_text("x = 4\n")
    dest = out / "audit.json"
    if hardlink:
        dest.hardlink_to(data)
    else:
        dest.symlink_to(data)
    with pytest.raises(SystemExit):
        run(root, out)
    assert data.read_text() == "x = 4\n"
    assert list(out.iterdir()) == [dest]


def test_symlinked_wiring_is_never_counted(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "main.js").write_text("function go() {}\n")
    outside = tmp_path / "outside"
    outside.write_text('<script src="main.js"></script>')
    (root / "index.html").symlink_to(outside)
    assert scan(root)[0]["files"][0]["wiring"]["files"] == []


@pytest.mark.parametrize("option", ["--max-lines", "--preload-warn-kb", "--top", "--project"])
def test_invalid_options_fail_before_output(tmp_path, option):
    root = tmp_path / "root"
    root.mkdir()
    out = tmp_path / "out"
    with pytest.raises(SystemExit):
        run(root, out, option, "invalid/path" if option == "--project" else "0")
    assert not out.exists()


def test_bad_inputs_reported_without_abandoning_other_files(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "good.py").write_text("def _dead(): pass\n")
    (root / "bad.py").write_text("raise +\n")
    (root / "binary.js").write_bytes(b"\xff\xff")
    (root / "truncated.js").write_text("function start(){")
    (root / "bad.gd").write_text("var broken = '")
    out = tmp_path / "out"
    assert run(root, out) == 1
    data = json.loads((out / "audit.json").read_text())
    assert len(data["files"]) == 1
    assert [item["path"] for item in data["errors"]] == [
        "bad.gd",
        "bad.py",
        "binary.js",
        "truncated.js",
    ]
    assert "_dead" in (out / "report.md").read_text()
    assert (out / "proposed_split_cards.md").read_bytes() == b""


def test_double_root_slash_cannot_alias_the_project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    with pytest.raises(SystemExit):
        run(root, Path("/" + str(root / "out")))
    assert not (root / "out").exists()

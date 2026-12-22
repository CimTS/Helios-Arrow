import json
import os
import stat
from pathlib import Path

import pytest


def run(root, out, *args):
    from helios.cli import main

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
def test_repository_globs(checkout, pattern, name, result):
    path = checkout.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    proc = checkout.run("--only", pattern)
    assert proc.returncode == 0, proc.stderr
    assert [row["path"] for row in checkout.audit["files"]] == ([name] if result else [])

    from helios import files

    assert files.matches(name, pattern) == result


def test_repeatable_across_hash_seeds_and_external_output_only(checkout, tmp_path):
    root = checkout.root
    (root / "mixed.py").write_text("import math\nX=1\ndef a():\n" + "    math.sqrt(X)\n" * 44)
    (root / "ui.js").write_text("function show() {\n" + '  $("bar");\n  $("foo");\n' * 25 + "}\n")
    initial = contents(root)
    outputs = []
    for seed in ("1", "44"):
        out = tmp_path / seed
        proc = checkout.run("--max-lines", "40", out=out, seed=seed)
        assert proc.returncode == 0, proc.stderr
        assert "2 files, 2 cards, 0 errors" in proc.stdout
        outputs.append(contents(out))
    assert outputs[0] == outputs[1]
    assert set(outputs[0]) == {"report.md", "audit.json", "proposed_split_cards.md"}
    assert len(json.loads(outputs[0]["audit.json"])["cards"]) == 2
    assert run(root, tmp_path / "1", "--max-lines", "40") == 0
    assert contents(tmp_path / "1") == outputs[0]
    assert contents(root) == initial


@pytest.mark.parametrize("reuse", [False, True])
def test_scan_keeps_new_reports_private_and_preserves_existing_modes(checkout, reuse):
    out = checkout.out
    expected = {"report.md": 0o600, "audit.json": 0o600, "proposed_split_cards.md": 0o600}
    (checkout.root / "local.py").write_text("def _internal(): pass\n")
    if reuse:
        out.mkdir()
        out.chmod(0o750)
        expected["report.md"] = 0o640
        (out / "report.md").touch()
        (out / "report.md").chmod(0o640)
    previous = os.umask(0o022)
    try:
        result = checkout.run()
    finally:
        os.umask(previous)
    assert result.returncode == 0, result.stderr
    assert {p.name: stat.S_IMODE(p.stat().st_mode) for p in out.iterdir()} == expected
    assert stat.S_IMODE(out.stat().st_mode) == (0o750 if reuse else 0o700)
    assert "_internal" in (out / "report.md").read_text()


def test_never_imports_or_executes_target_or_reads_links_and_control_dirs(checkout, tmp_path):
    root = tmp_path / "code"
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
    result = checkout.run(root=root)
    assert result.returncode == 0, result.stderr
    assert not marker.exists()

    from helios.scan import scan

    audit, _ = scan(root)
    assert checkout.audit == audit
    assert [r["path"] for r in audit["files"]] == ["code.py"]
    assert not audit["errors"]
    assert not marker.exists()
    assert (root / ".factory/cards.md").read_text() == "Do not change"


@pytest.mark.parametrize("excluded", ["kidsminecraft-serv", "pi-kids", ".factory", ".git"])
def test_reject_exclusions_before_filesystem_access(checkout, tmp_path, excluded):
    candidate = tmp_path / excluded / "src"
    result = checkout.run(root=candidate)
    assert "excluded repository or control directory" in result.stderr
    assert result.returncode == 2
    result = checkout.run(out=candidate)
    assert "excluded repository or control directory" in result.stderr
    assert result.returncode == 2
    assert not candidate.exists()

    from helios import files

    with pytest.raises(ValueError, match="excluded"):
        files.target(candidate)
    with pytest.raises(ValueError, match="excluded"):
        files.output_dir(tmp_path / "other", candidate)


def test_no_writes_to_target_even_through_symlinks_or_dotdot(checkout, tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(root, target_is_directory=True)
    for out, reason in [
        (root, "output would modify"),
        (root / "out", "output would modify"),
        (tmp_path / "a/../empty/out", "output would modify"),
        (link, "linked paths"),
        (link / "out", "linked paths"),
        (tmp_path / ".factory", "excluded repository"),
    ]:
        result = checkout.run(root=root, out=out)
        assert reason in result.stderr
        assert result.returncode == 2
        with pytest.raises(SystemExit) as exc:
            run(root, out)
        assert exc.value.code == 2
    result = checkout.run(root=link)
    assert "linked paths" in result.stderr
    assert result.returncode == 2
    with pytest.raises(SystemExit):
        run(link, tmp_path / "results")
    assert list(root.iterdir()) == []


def test_scan_subtree_cannot_write_anywhere_in_worktree(checkout, tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / ".git").write_text("gitdir: other")
    result = checkout.run(root=root / "src", out=root / "docs")
    assert "output would modify the target repository" in result.stderr
    assert result.returncode == 2
    with pytest.raises(SystemExit):
        run(root / "src", root / "docs")
    assert not (root / "docs").exists()


@pytest.mark.parametrize("hardlink", [True, False])
def test_existing_output_link_cannot_mutate_target(checkout, hardlink):
    root = checkout.root
    out = checkout.out
    out.mkdir()
    data = root / "src.py"
    data.write_text("x = 4\n")
    dest = out / "audit.json"
    if hardlink:
        dest.hardlink_to(data)
    else:
        dest.symlink_to(data)
    result = checkout.run()
    assert "output files must be regular unlinked files" in result.stderr
    assert result.returncode == 2
    assert data.read_text() == "x = 4\n"
    assert list(out.iterdir()) == [dest]
    with pytest.raises(SystemExit):
        run(root, out)
    assert data.read_text() == "x = 4\n"
    assert list(out.iterdir()) == [dest]


def test_symlinked_wiring_is_never_counted(checkout, tmp_path):
    root = checkout.root
    (root / "main.js").write_text("function go() {}\n")
    outside = tmp_path / "outside"
    outside.write_text('<script src="main.js"></script>')
    (root / "index.html").symlink_to(outside)
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    assert checkout.compare_scan()[0]["files"][0]["wiring"]["files"] == []


@pytest.mark.parametrize("option", ["--max-lines", "--preload-warn-kb", "--top", "--project"])
def test_invalid_options_fail_before_output(checkout, option):
    root, out = checkout.root, checkout.out
    value = "invalid/path" if option == "--project" else "0"
    result = checkout.run(option, value)
    reason = "public lowercase project id" if option == "--project" else "limits must be positive"
    assert reason in result.stderr
    assert result.returncode == 2
    assert not out.exists()
    with pytest.raises(SystemExit):
        run(root, out, option, value)
    assert not out.exists()


def test_bad_inputs_reported_without_abandoning_other_files(checkout):
    root = checkout.root
    (root / "good.py").write_text("def _dead(): pass\n")
    (root / "bad.py").write_text("raise +\n")
    (root / "binary.js").write_bytes(b"\xff\xff")
    (root / "truncated.js").write_text("function start(){")
    (root / "bad.gd").write_text("var broken = '")
    out = checkout.out
    result = checkout.run()
    assert "1 files, 0 cards, 4 errors" in result.stdout, result.stderr
    assert result.returncode == 1
    published = contents(out)
    assert run(root, out) == 1
    assert contents(out) == published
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


def test_double_root_slash_cannot_alias_the_project(checkout):
    root = checkout.root
    out = Path("/" + str(root / "out"))
    result = checkout.run(out=out)
    assert "output would modify the target repository" in result.stderr
    assert result.returncode == 2
    with pytest.raises(SystemExit):
        run(root, out)
    assert not (root / "out").exists()


def test_output_dir_refuses_path_inside_nonexistent_repo_root(tmp_path):
    import importlib.util

    assert importlib.util.find_spec("helios.files") is not None
    from helios import files

    ghost_root = tmp_path / "ghost_repo"
    with pytest.raises(ValueError, match="output would modify the target repository"):
        files.output_dir(ghost_root, ghost_root / "nested-out")

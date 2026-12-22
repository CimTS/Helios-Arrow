"""Validate the proposals with the real consumers when their sources are available."""

import os
import sys
from pathlib import Path

import pytest


@pytest.fixture
def consumers(monkeypatch):
    home = Path.home()
    laf = Path(os.getenv("HELIOS_LAF_SRC", home / "factory-work/laf-lite/src"))
    nodes = Path(os.getenv("HELIOS_AURORA_NODES", home / "projects/Aurora/nodes"))
    if (
        not (laf / "laf_lite/relay_projects.py").is_file()
        or not (nodes / "aurora_nodes/presentation_privacy.py").is_file()
    ):
        pytest.skip("local LAF and Aurora source trees required for integration checks")
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.syspath_prepend(str(laf))
    monkeypatch.syspath_prepend(str(nodes))
    from aurora_nodes import presentation_privacy as privacy
    from laf_lite import relay_projects as relay

    assert Path(relay.__file__).resolve() == (laf / "laf_lite/relay_projects.py").resolve()
    assert (
        Path(privacy.__file__).resolve()
        == (nodes / "aurora_nodes/presentation_privacy.py").resolve()
    )

    def validate(audit, backlog):
        parsed = relay.parse_project_cards(backlog.encode())
        assert [c.id for c in parsed] == [c["id"] for c in audit["cards"]]
        for text in [backlog, *(c.text for c in parsed)]:
            assert not privacy.private_content(text)
            assert not privacy._SENSITIVE.search(text)
            assert not relay._CARD_SECRET_RE.search(text)
        for c in parsed:
            assert c.status == "ready" and not c.depends
            assert relay.goal_fits({"project": audit["project"], "text": c.text})
        return parsed

    return validate


def make_js(root, name="game.js"):
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    path.write_text(
        "function applyBonus() {\n" + '  $("score").hidden = false;\n' * 41 + "}\napplyBonus();\n"
    )
    return path


def add_wiring(root):
    (root / "index.html").write_text('<!doctype html>\n<script src="./game.js?v=2"></script>\n')
    (root / "sw.js").write_text('const precache=["game.js","version.js"];\n')
    (root / "version.js").write_text('const version="0";\n')


@pytest.mark.parametrize(("over", "expected"), [(0, True), (1, False)])
def test_inclusive_cap_counts_every_raw_byte_and_never_just_the_seam(checkout, over, expected):
    path = make_js(checkout.root)
    add_wiring(checkout.root)
    total = sum(
        (checkout.root / name).stat().st_size
        for name in ("game.js", "index.html", "sw.js", "version.js")
    )
    with path.open("ab") as f:
        f.write(b"//" + b"z" * (75_000 + over - total - 2))
    result = checkout.run("--only", "game.js")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(only="game.js")
    row = audit["files"][0]
    assert row["seams"][0]["bytes"] < 2000
    assert row["preload"] == {
        "target_file_bytes": path.stat().st_size,
        "wiring_bytes": total - (row["seams"][0]["bytes"] + len("applyBonus();\n")),
        "total_bytes": 75000 + over,
        "limit_bytes": 75000,
        "fits": expected,
    }
    assert bool(backlog) == expected
    assert bool(audit["cards"]) == expected
    if expected:
        assert "= 75000 bytes" in backlog
        assert "index.html script order at line 2" in backlog
        assert "sw.js precache" in backlog and "version.js" in backlog
    else:
        assert "preload" in row["withheld"]


def test_oversize_target_by_itself_never_becomes_a_card(checkout):
    path = make_js(checkout.root)
    with path.open("ab") as f:
        f.write(b"//" + b"x" * 75000)
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan()
    assert audit["files"][0]["seams"] and not backlog


def test_real_laf_and_aurora_all_languages(checkout, consumers):
    game = checkout.root / "site/slotchinko"
    make_js(game)
    add_wiring(game)
    (checkout.root / "dashboard").mkdir()
    (checkout.root / "dashboard/server.py").write_text(
        "def render(n):\n" + "    n += 1\n" * 40 + "    return n\n"
    )
    (checkout.root / "dashboard/dashboard_ui.py").write_text("x = 1\n")
    (checkout.root / "dashboard/surface_baseline.json").write_text("{}\n")
    (checkout.root / "camera.gd").write_text(
        "class_name Controller\nfunc pan():\n" + "    $Camera.move()\n" * 41
    )
    result = checkout.run("--project", "my-app", "--max-lines", "40")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(project="my-app", max_lines=40)
    parsed = consumers(audit, backlog)
    assert len(parsed) == 3
    assert "dashboard_ui.py" in backlog and "surface_baseline.json" in backlog
    assert "preload()" in backlog and "class_name" in backlog
    assert "script order" in backlog and "precache" in backlog
    targets = {c["path"] for c in audit["cards"]}
    for c, item in zip(parsed, audit["cards"], strict=True):
        assert [p for p in targets if p in c.goal] == [item["path"]]
        assert f"= {item['total_bytes']} bytes" in c.goal
        assert item["total_bytes"] <= 75000


def test_real_laf_limits_unique_ids_and_top(checkout, consumers):
    for i in range(156):
        make_js(checkout.root / f"level{i}")
    result = checkout.run("--max-lines", "40", "--top", "160")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=40, top=160)
    assert len(consumers(audit, backlog)) == 150
    assert len(backlog.encode()) <= 256 * 1024
    result = checkout.run("--max-lines", "40", "--top", "3")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=40, top=3)
    assert len(consumers(audit, backlog)) == 3


def test_unsafe_names_never_in_backlog_and_no_literal_leaks(checkout, consumers):
    for name in ("tmp", "home", "a-", "unsafe path", "data@bad", "one\n- Status"):
        make_js(checkout.root / name)
    make_js(checkout.root, "10.0.0.1.js")
    good = checkout.root / "valid.mjs"
    good.write_text("export function draw() {\n" + '  $("/tmp/name").hidden = true;\n' * 40 + "}\n")
    result = checkout.run("--max-lines", "40")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=40)
    parsed = consumers(audit, backlog)
    assert len(parsed) == 1 and "valid.mjs" in backlog
    assert "/tmp" not in backlog and "game.js" not in backlog


@pytest.mark.parametrize(
    "value",
    [
        "/etc/local",
        "src / file",
        "secret=example",
        "Bearer abc",
        "tmp/key",
        "token: x",
        "foo.ts.net",
        "http://example.org",
        "cap@domain",
        "..\\x",
        "~/.env",
        "token is x",
        "AKIA" + "Z" * 16,
        "sk-" + "x" * 8,
        "xxx\n### bad",
    ],
)
def test_private_or_noncanonical_atoms_rejected(checkout, value):
    result = checkout.run("--project", value)
    assert "expected a public lowercase project id" in result.stderr
    assert result.returncode == 2
    assert not checkout.out.exists()

    from helios import cards

    assert not cards.safe(value)


def test_multiple_candidates_one_source_yields_only_one_card(checkout):
    make_js(checkout.root)
    path = checkout.root / "game.js"
    with path.open("a") as f:
        f.write("function another() {\n" + "  letOne();\n" * 51 + "}\nanother();\n")
    result = checkout.run("--max-lines", "40")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=40)
    assert len(audit["files"][0]["seams"]) >= 2
    assert len(audit["cards"]) == 1
    assert ("another" in backlog) != ("applyBonus" in backlog)


def test_excessive_fields_are_withheld_instead_of_truncated(checkout):
    (checkout.root / "huge.py").write_text("def " + ("a" * 2500) + "():\n" + "    pass\n" * 41)
    result = checkout.run("--max-lines", "40")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=40)
    assert "oversized card fields" in audit["files"][0]["withheld"]
    assert not backlog

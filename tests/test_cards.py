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


@pytest.mark.parametrize(
    ("target", "wiring", "body"),
    [
        ("sw.js", "version.js", b"const VERSION = 1;"),
        ("dashboard_ui.py", "surface_baseline.json", b"{}"),
        ("game.js", "index.html", b'<script src="/game.js?v=1#boot"></script>'),
    ],
)
@pytest.mark.parametrize("total", [75_000, 75_001])
def test_wiring_budget_for_direct_targets(checkout, target, wiring, body, total):
    source = checkout.root / target
    if target == "dashboard_ui.py":
        source.write_text("def draw():\n" + "    pass\n" * 40)
    else:
        make_js(checkout.root, target)
        if target == "sw.js":
            with source.open("a") as worker:
                worker.write('importScripts("version.js");\n')
    extra = total - source.stat().st_size
    (checkout.root / wiring).write_bytes(body.ljust(extra))

    result = checkout.run("--only", target, "--max-lines", "40")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(only=target, max_lines=40)
    [row] = audit["files"]
    assert row["wiring"]["files"] == [{"path": wiring, "bytes": extra}]
    assert row["preload"]["total_bytes"] == total
    assert bool(audit["cards"]) == bool(backlog) == (total == 75_000)


@pytest.mark.parametrize(
    ("src", "local"),
    [
        (" ./game.js?v=2 ", True),
        ("game.js ", True),
        ("/site/game.js#boot", True),
        ("../site/game.js", True),
        ("/other/game.js", False),
        ("//cdn.example/site/game.js", False),
        ("https://cdn.example/site/game.js", False),
        ("//[bad-host", False),
    ],
)
def test_script_wiring_matches_the_local_path(checkout, src, local):
    site = checkout.root / "site"
    make_js(site)
    html = site / "index.html"
    html.write_text(f'<!doctype html>\n<script src="{src}"></script>')
    result = checkout.run("--max-lines", "40")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=40)
    [row] = audit["files"]
    assert row["preload"]["wiring_bytes"] == (html.stat().st_size if local else 0)
    assert ("script order at line 2" in backlog) == local


@pytest.mark.parametrize(
    ("folder", "src"),
    [("site", "%67ame.js?v=1#app"), ("site#demo", "./game.js"), ("site", "/site/game%2Ejs")],
)
def test_encoded_script_and_page_paths_count_against_the_limit(checkout, folder, src):
    site = checkout.root / folder
    source = make_js(site)
    page = site / "index.html"
    markup = f'<!doctype html>\n<script src="{src}"></script>\n'.encode()
    page.write_bytes(markup.ljust(75_001 - source.stat().st_size))
    run = checkout.run("--only", "**/game.js", "--max-lines", "40")
    assert run.returncode == 0, run.stderr
    audit, backlog = checkout.compare_scan(only="**/game.js", max_lines=40)
    [row] = audit["files"]
    assert row["wiring"]["files"] == [
        {"path": f"{folder}/index.html", "bytes": page.stat().st_size}
    ]
    assert "index.html script order at line 2" in row["wiring"]["notes"][0]
    assert row["preload"]["total_bytes"] == 75_001
    assert not audit["cards"] and not backlog


@pytest.mark.parametrize(
    ("worker", "expected"),
    [
        ('const files = [`./game.js`, "%76ersion.js?rev=2"];', ["sw.js", "version.js"]),
        ('const files = ["/site/%67ame.js", "other/version.js"];', ["sw.js"]),
        ('const files = ["./game.js"]; // "version.js"', ["sw.js"]),
        ('const files = ["./game.js"]; const broken = "', ["sw.js"]),
        ('const files = ["**/*.js"];', ["sw.js", "version.js"]),
        ('const files = ["*.mjs"];', []),
        ('const files = ["other/game.js"];', []),
        ('const files = ["https://cdn.example/site/game.js"];', []),
        ('const files = ["//cdn.example/site/game.js"];', []),
        ('// "game.js"\nconst files = [];', []),
    ],
)
def test_worker_matches_local_script_paths_and_extensions(checkout, worker, expected):
    root = checkout.root / "site"
    source = make_js(root)
    (root / "sw.js").write_text(worker)
    (root / "version.js").write_text("const version = 1;")
    run = checkout.run("--only", "site/game.js", "--max-lines", "40")
    assert run.returncode == 0, run.stderr
    audit, backlog = checkout.compare_scan(only="site/game.js", max_lines=40)
    [row] = audit["files"]
    assert [item["path"] for item in row["wiring"]["files"]] == [f"site/{p}" for p in expected]
    total = source.stat().st_size + sum((root / p).stat().st_size for p in expected)
    assert row["preload"]["total_bytes"] == total
    assert ("offline reload" in backlog) == bool(expected)


def test_browser_inputs_are_read_once_per_scan_and_refreshed_on_rerun(checkout, monkeypatch):
    from helios import wiring
    from helios.scan import scan

    root = checkout.root
    make_js(root)
    make_js(root, "other.js")
    seen = []
    read = wiring.read

    def record(path):
        seen.append(path.name)
        return read(path)

    monkeypatch.setattr(wiring, "read", record)
    for target in ("game.js", "other.js"):
        (root / "index.html").write_text(f'<script src="{target}"></script>')
        (root / "sw.js").write_text(f'const files = ["{target}"];')
        seen.clear()
        audit, _ = scan(root, max_lines=40)
        assert sorted(seen) == ["index.html", "sw.js"]
        for row in audit["files"]:
            if row["path"] != "sw.js":
                paths = [r["path"] for r in row["wiring"]["files"]]
                assert paths == (["index.html", "sw.js"] if row["path"] == target else [])


def test_wiring_budget_skips_unreferenced_neighbors(checkout):
    make_js(checkout.root, "sw.js")
    (checkout.root / "version.js").write_text("const VERSION = 1;")
    (checkout.root / "surface_baseline.json").write_text("{}")
    (checkout.root / "other.py").write_text("pass")
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    audit, _ = checkout.compare_scan()
    assert {r["path"]: r["wiring"]["files"] for r in audit["files"]} == {
        "other.py": [],
        "sw.js": [],
        "version.js": [],
    }


@pytest.mark.parametrize("target", ["dashboard/server.py", "nodes/aurora_nodes/dashboard_ui.py"])
@pytest.mark.parametrize("total", [75_000, 75_001])
def test_split_dashboard_layout_budgets_only_its_own_inputs(checkout, target, total):
    root = checkout.root / "apps" / "one"
    server = root / "dashboard/server.py"
    ui = root / "nodes/aurora_nodes/dashboard_ui.py"
    baseline = root / "nodes/tests/surface_baseline.json"
    for path in (server, ui, baseline):
        path.parent.mkdir(parents=True, exist_ok=True)
    server.write_text("def serve():\n" + "    pass\n" * 40)
    ui.write_text("def render():\n" + "    pass\n" * 40)
    source = root / target
    extra = total - ui.stat().st_size - (server.stat().st_size if source == server else 0)
    baseline.write_bytes(b"{}".ljust(extra))
    for path in (ui, baseline):
        other = root.parent / "two" / path.relative_to(root)
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(b"unrelated")

    only = source.relative_to(checkout.root).as_posix()
    run = checkout.run("--only", only, "--max-lines", "40")
    assert run.returncode == 0, run.stderr
    audit, backlog = checkout.compare_scan(only=only, max_lines=40)
    [row] = audit["files"]
    assert row["wiring"]["files"] == [
        {"path": p.relative_to(checkout.root).as_posix(), "bytes": p.stat().st_size}
        for p in (ui, baseline)
        if p != source
    ]
    assert row["preload"]["total_bytes"] == total
    assert bool(audit["cards"]) == bool(backlog) == (total == 75_000)
    if backlog:
        assert "Keep surface_baseline.json unchanged." in backlog
        assert ("Exercise desktop and phone routes." in backlog) == (source == server)


def test_unrelated_nodes_tests_do_not_add_a_dashboard_baseline(checkout):
    root = checkout.root
    (root / "dashboard").mkdir()
    (root / "dashboard/server.py").write_text("pass\n")
    (root / "nodes/tests").mkdir(parents=True)
    (root / "nodes/tests/surface_baseline.json").write_text("{}")
    (root / "nodes/aurora_nodes").mkdir()
    (root / "nodes/aurora_nodes/dashboard_ui.py").symlink_to(root / "dashboard/server.py")
    run = checkout.run()
    assert run.returncode == 0, run.stderr
    [row] = checkout.audit["files"]
    assert not row["wiring"]["files"]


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

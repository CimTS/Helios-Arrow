"""Regression coverage for scan, wiring, report and lexer audit findings."""

import json
import os
import stat

import pytest


def wiring_paths(audit, source):
    row = next(item for item in audit["files"] if item["path"] == source)
    return [item["path"] for item in row["wiring"]["files"]]


def test_unlisted_sibling_is_not_wired_to_precache_worker(checkout):
    root = checkout.root
    (root / "listed.js").write_text("function listed() {}\n")
    (root / "sibling.js").write_text("function sibling() {}\n")
    (root / "sw.js").write_text('const precache = ["listed.js"];\n')
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    audit = checkout.audit
    assert "sw.js" in wiring_paths(audit, "listed.js")
    assert "sw.js" not in wiring_paths(audit, "sibling.js")


def test_script_basename_is_not_matched_as_substring(checkout):
    root = checkout.root
    (root / "a.js").write_text("function a() {}\n")
    (root / "data.js").write_text("function data() {}\n")
    (root / "sw.js").write_text('const precache = ["data.js"];\n')
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    audit = checkout.audit
    assert "sw.js" in wiring_paths(audit, "data.js")
    assert "sw.js" not in wiring_paths(audit, "a.js")


def test_myversion_js_does_not_pull_in_version_js(checkout):
    root = checkout.root
    (root / "game.js").write_text("function game() {}\n")
    (root / "sw.js").write_text('const precache = ["game.js", "myversion.js"];\n')
    (root / "version.js").write_text('const version = "0";\n')
    (root / "myversion.js").write_text('const version = "1";\n')
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    paths = wiring_paths(checkout.audit, "game.js")
    assert "sw.js" in paths
    assert "version.js" not in paths


def test_non_utf8_filename_still_writes_all_reports(checkout):
    root = checkout.root
    (root / "ok.py").write_text("x = 1\n")
    raw_name = b"bad\xff.py"
    try:
        fd = os.open(
            os.fsencode(root) + b"/" + raw_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644
        )
    except OSError as exc:
        pytest.skip(f"filesystem rejected non-UTF-8 filename: {exc}")
    with os.fdopen(fd, "w") as handle:
        handle.write("y = 1\n")
    result = checkout.run()
    assert result.returncode == 1, result.stderr
    published = {path.name for path in checkout.out.iterdir()}
    assert published == {"report.md", "audit.json", "proposed_split_cards.md"}
    audit = json.loads((checkout.out / "audit.json").read_text())
    assert any(row["path"] == "ok.py" for row in audit["files"])
    assert any(item["error"] == "UnicodeEncodeError" for item in audit["errors"])
    (checkout.out / "report.md").read_text()


def test_unreadable_subdirectory_is_reported_without_aborting(checkout):
    root = checkout.root
    (root / "ok.py").write_text("x = 1\n")
    locked = root / "locked"
    locked.mkdir()
    (locked / "hidden.py").write_text("z = 1\n")
    locked.chmod(0)
    try:
        result = checkout.run()
        assert result.returncode == 1, result.stderr
        published = {path.name for path in checkout.out.iterdir()}
        assert published == {"report.md", "audit.json", "proposed_split_cards.md"}
        audit = json.loads((checkout.out / "audit.json").read_text())
        assert [row["path"] for row in audit["files"]] == ["ok.py"]
        assert any(item["path"] == "locked" for item in audit["errors"])
    finally:
        locked.chmod(0o755)


def test_rerun_preserves_existing_report_mode(checkout):
    root = checkout.root
    (root / "ok.py").write_text("x = 1\n")
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    for name in ("report.md", "audit.json", "proposed_split_cards.md"):
        (checkout.out / name).chmod(0o600)
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    for name in ("report.md", "audit.json", "proposed_split_cards.md"):
        mode = stat.S_IMODE((checkout.out / name).stat().st_mode)
        assert mode == 0o600, f"{name} mode {oct(mode)}"


def test_vendor_directory_exclusion_is_case_insensitive(checkout):
    root = checkout.root
    (root / "ok.py").write_text("x = 1\n")
    vendor = root / "Vendor"
    vendor.mkdir()
    (vendor / "lib.py").write_text("invalid =\n")
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    audit = checkout.audit
    assert [row["path"] for row in audit["files"]] == ["ok.py"]
    assert audit["errors"] == []


def test_dashboard_wiring_stays_in_the_relevant_directory(checkout):
    root = checkout.root
    dashboard = root / "dashboard"
    dashboard.mkdir()
    (dashboard / "server.py").write_text("VALUE = 1\n")
    (dashboard / "dashboard_ui.py").write_text("UI = 1\n")
    (dashboard / "surface_baseline.json").write_text("{}\n")
    nested = dashboard / "nested"
    nested.mkdir()
    (nested / "dashboard_ui.py").write_text("NESTED = 1\n")
    other = root / "other"
    other.mkdir()
    (other / "dashboard_ui.py").write_text("OTHER = 1\n")
    (other / "surface_baseline.json").write_text("{}\n")
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    row = next(item for item in checkout.audit["files"] if item["path"] == "dashboard/server.py")
    paths = [item["path"] for item in row["wiring"]["files"]]
    assert "dashboard/dashboard_ui.py" in paths
    assert "dashboard/surface_baseline.json" in paths
    assert "other/dashboard_ui.py" not in paths
    assert "other/surface_baseline.json" not in paths
    assert "dashboard/nested/dashboard_ui.py" not in paths
    assert row["wiring"]["notes"].count("Keep dashboard_ui.py assembly order unchanged.") == 1
    assert row["wiring"]["verify"].count("Exercise desktop and phone routes.") == 1
    assert row["wiring"]["notes"].count("Keep surface_baseline.json unchanged.") == 1
    assert row["wiring"]["verify"].count("Compare the assembled surfaces with the baseline.") == 1


def test_markdown_table_escapes_pipes_and_newlines_in_filenames(checkout):
    root = checkout.root
    (root / "a|b.py").write_text("x = 1\n")
    newline_name = "a\nb.py"
    try:
        (root / newline_name).write_text("y = 1\n")
    except OSError:
        newline_name = None
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    report = (checkout.out / "report.md").read_text()
    inventory = report.split("## Inventory", 1)[1].split("## Reference checks", 1)[0]
    rows = [line for line in inventory.splitlines() if line.startswith("| ") and "---" not in line]
    data_rows = [line for line in rows if not line.startswith("| Source ")]
    assert any(r"| a\|b.py |" in line or "| a\\|b.py |" in line for line in data_rows)
    assert all(line.count("|") >= 7 for line in data_rows)
    if newline_name:
        assert all("\n" not in line for line in data_rows)
        assert any("a b.py" in line or "a\\nb.py" in line for line in data_rows)
        assert not any(line.startswith("| a") and "b.py" not in line for line in data_rows)


@pytest.mark.parametrize(
    "source",
    [
        "if (a) {} /x(/.test(b);\n",
        "typeof /x(/.test(b);\n",
        "value instanceof /y(/;\n",
    ],
)
def test_js_regex_literals_after_block_typeof_and_instanceof(checkout, source):
    run = checkout.source("sample.js", source)
    assert run.returncode == 0, run.stderr
    checkout.analysis()

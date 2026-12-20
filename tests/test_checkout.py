"""Public scan behavior without importing the package under test."""


def test_only_filters_reports_and_prevents_an_invalid_neighbor_from_failing_scan(checkout):
    root = checkout.root
    (root / "broken.py").write_text("broken =\n")
    (root / "src").mkdir()
    path = root / "src" / "counter.py"
    raw = b"import math\r\ndef _unused():\r\n    pass\r\n"
    path.write_bytes(raw)

    result = checkout.run("--only", "src/**/*.py", "--project", "counter-demo")
    assert (checkout.out / "audit.json").is_file(), result.stderr
    assert result.returncode == 0
    assert result.stdout.strip().endswith(f"Output in {checkout.out}")
    audit = checkout.audit
    assert audit["project"] == "counter-demo"
    assert audit["errors"] == []
    assert audit["cards"] == []
    [row] = audit["files"]
    assert (row["path"], row["lines"], row["bytes"]) == ("src/counter.py", 3, len(raw))
    assert row["dead_helpers"] == [{"name": "_unused", "line": 2}]
    assert row["unused_imports"] == [{"name": "math", "line": 1}]
    assert path.read_bytes() == raw
    assert (checkout.out / "proposed_split_cards.md").read_bytes() == b""
    report = (checkout.out / "report.md").read_text()
    assert "_unused in src/counter.py at L2" in report
    assert "math in src/counter.py at L1" in report
    assert "broken.py" not in report

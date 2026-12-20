from pathlib import Path

import pytest

from helios import godot, javascript, python
from helios.scan import scan
from helios.seams import ranked


def padded(name, final, lines=22):
    return f"def {name}():\n" + "    # café\n" * (lines - 2) + f"    {final}\n"


def cuts(text, reader=python):
    return ranked(reader.analyze(text), text.encode())[1]


def names(seam):
    return [m["name"] for m in seam["members"]]


def test_pure_pair_outranks_shared_state_and_accounts_for_incoming_edges():
    text = (
        "X = Y = Z = 0\n"
        + padded("_one", "return _two()")
        + padded("_two", "return 42")
        + padded("_busy", "return _use() + X + Y + Z")
        + padded("_use", "return X + Y + Z")
        + "def run(): return _one() + _busy()\n"
    )
    choices = cuts(text)
    clean = choices[0]
    busy = next(s for s in choices if names(s) == ["_busy", "_use"])
    assert names(clean) == ["_one", "_two"]
    assert clean["score"] > busy["score"]
    assert clean["boundary_count"] == 1
    assert clean["dependencies"]["incoming"] == [{"from": "run", "to": "_one"}]
    assert clean["dependencies"]["calls"] == []
    assert busy["dependencies"]["reads"] == ["X", "Y", "Z"]
    assert busy["boundary_count"] == 4


def test_noncontiguous_ranges_are_exact_even_with_crlf_and_utf8():
    a = padded("_update", "global counter\n    counter += _compute()")
    b = padded("_compute", "return _outside()")
    text = (
        "counter = 0\n" + a + "\ndef _outside(): return 1\n\n" + b + "register(_update)\n"
    ).replace("\n", "\r\n")
    best = next(s for s in cuts(text) if names(s) == ["_update", "_compute"])
    assert best["lines"] == 45
    assert best["bytes"] == len((a + b).replace("\n", "\r\n").encode())
    assert best["members"] == [
        {"name": "_update", "start": 2, "end": 24},
        {"name": "_compute", "start": 28, "end": 49},
    ]
    assert best["dependencies"] == {
        "reads": ["counter"],
        "writes": ["counter"],
        "calls": ["_outside"],
        "references": [],
        "selectors": [],
        "resources": [],
        "incoming": [{"from": "<module>", "to": "_update"}],
    }


def test_intact_class_and_method_alternative_have_different_interfaces():
    src = (
        "GLOBAL = 1\nclass Bag:\n    def fill(self):\n"
        + "        self.x = GLOBAL\n" * 21
        + "        self.apply()\n    def apply(self):\n"
        + "        self.x += 1\n" * 20
        + "b=Bag()\n"
    )
    seams = cuts(src)
    by_name = {tuple(names(s)): s for s in seams}
    whole = by_name["Bag",]
    assert whole["dependencies"]["reads"] == ["GLOBAL"]
    assert whole["dependencies"]["writes"] == []
    assert whole["dependencies"]["incoming"] == [{"from": "<module>", "to": "Bag"}]
    methods = by_name["Bag.fill", "Bag.apply"]
    assert methods["dependencies"]["writes"] == ["self.x"]
    assert methods["dependencies"]["calls"] == []


def test_shared_private_field_is_a_graph_edge():
    src = (
        "class C:\n    def load(self):\n"
        + "        self._x=0\n" * 20
        + "    def store(self):\n"
        + "        print(self._x)\n" * 20
    )
    graph, seams = ranked(python.analyze(src), src.encode())
    assert graph[0]["state"] == ["self._x"]
    assert any(names(s) == ["C.load", "C.store"] for s in seams)


@pytest.mark.parametrize(
    ("reader", "header", "body", "expected"),
    [
        (javascript, "function NAME() {\n", '  $("score");\n', "#score"),
        (godot, "func NAME():\n", '    get_node("Board/Score")\n', "Board/Score"),
    ],
)
def test_only_shared_selector_connects_helpers(reader, header, body, expected):
    text = "".join(
        header.replace("NAME", name) + body * 20 + ("}\n" if reader == javascript else "")
        for name in ["left", "right"]
    )
    graph, seams = ranked(reader.analyze(text), text.encode())
    assert graph[0]["selectors"] == [expected]
    assert names(seams[0]) == ["left", "right"]
    assert seams[0]["dependencies"]["selectors"] == [expected]


def test_js_closure_moves_with_parent_without_phantom_dependencies():
    text = (
        "const RATE = 3;\nfunction mix(ctx) {\n  function step() {\n"
        + "    ctx.play(RATE);\n" * 36
        + "  }\n  step();\n}\nmix(audio);\n"
    )
    seam = cuts(text, javascript)[0]
    assert names(seam) == ["mix"]
    assert seam["dependencies"]["reads"] == ["RATE"]
    assert seam["dependencies"]["calls"] == []
    assert seam["dependencies"]["incoming"] == [{"from": "<module>", "to": "mix"}]


def test_unconnected_neighbors_and_unrelated_shared_imports_are_not_a_seam():
    assert (
        cuts("import math\n" + padded("a", "return math.sqrt(1)") + padded("b", "return math.pi"))
        == []
    )


@pytest.mark.parametrize(("length", "found"), [(39, False), (40, True), (300, True), (301, False)])
def test_exact_seam_limits(length, found):
    assert bool(cuts(padded("work", "return 1", length))) == found


def test_cross_file_references_suppress_dead_findings(tmp_path: Path):
    (tmp_path / "one.py").write_text("def _used(): pass\ndef _lost(): pass\n")
    (tmp_path / "two.py").write_text("from one import _used\n_used()\n")
    audit, _ = scan(tmp_path)
    assert audit["files"][0]["dead_helpers"] == [{"name": "_lost", "line": 2}]


def test_no_seam_just_for_passing_file_size_threshold(tmp_path):
    (tmp_path / "data.py").write_text("x = 1\n" * 300)
    audit, _ = scan(tmp_path)
    assert not audit["files"][0]["oversized"]
    audit, backlog = scan(tmp_path, max_lines=299)
    assert audit["files"][0]["oversized"]
    assert audit["files"][0]["seams"] == []
    assert not backlog


def test_alert_bytes_and_line_thresholds_are_independent(tmp_path):
    path = tmp_path / "wide.py"
    for size in (40000, 40001):
        path.write_bytes(b"#" * size)
        row = scan(tmp_path)[0]["files"][0]
        assert row["preload_warning"] == (size > 40000)
        assert not row["over_line_limit"]
    assert not scan(tmp_path, preload_warn_kb=42)[0]["files"][0]["oversized"]

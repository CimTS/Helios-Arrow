import pytest


def padded(name, final, lines=22):
    return f"def {name}():\n" + "    # café\n" * (lines - 2) + f"    {final}\n"


def names(seam):
    return [m["name"] for m in seam["members"]]


def test_pure_pair_outranks_shared_state_and_accounts_for_incoming_edges(checkout):
    text = (
        "X = Y = Z = 0\n"
        + padded("_one", "return _two()")
        + padded("_two", "return 42")
        + padded("_busy", "return _use() + X + Y + Z")
        + padded("_use", "return X + Y + Z")
        + "def run(): return _one() + _busy()\n"
    )
    run = checkout.source("sample.py", text)
    assert run.returncode == 0, run.stderr
    choices = checkout.ranked()[1]
    clean = choices[0]
    busy = next(s for s in choices if names(s) == ["_busy", "_use"])
    assert names(clean) == ["_one", "_two"]
    assert clean["score"] > busy["score"]
    assert clean["boundary_count"] == 1
    assert clean["dependencies"]["incoming"] == [{"from": "run", "to": "_one"}]
    assert clean["dependencies"]["calls"] == []
    assert busy["dependencies"]["reads"] == ["X", "Y", "Z"]
    assert busy["boundary_count"] == 4


def test_noncontiguous_ranges_are_exact_even_with_crlf_and_utf8(checkout):
    a = padded("_update", "global counter\n    counter += _compute()")
    b = padded("_compute", "return _outside()")
    text = (
        "counter = 0\n" + a + "\ndef _outside(): return 1\n\n" + b + "register(_update)\n"
    ).replace("\n", "\r\n")
    run = checkout.source("sample.py", text)
    assert run.returncode == 0, run.stderr
    best = next(s for s in checkout.ranked()[1] if names(s) == ["_update", "_compute"])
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


def test_intact_class_and_method_alternative_have_different_interfaces(checkout):
    src = (
        "GLOBAL = 1\nclass Bag:\n    def fill(self):\n"
        + "        self.x = GLOBAL\n" * 21
        + "        self.apply()\n    def apply(self):\n"
        + "        self.x += 1\n" * 20
        + "b=Bag()\n"
    )
    run = checkout.source("sample.py", src)
    assert run.returncode == 0, run.stderr
    seams = checkout.ranked()[1]
    by_name = {tuple(names(s)): s for s in seams}
    whole = by_name["Bag",]
    assert whole["dependencies"]["reads"] == ["GLOBAL"]
    assert whole["dependencies"]["writes"] == []
    assert whole["dependencies"]["incoming"] == [{"from": "<module>", "to": "Bag"}]
    methods = by_name["Bag.fill", "Bag.apply"]
    assert methods["dependencies"]["writes"] == ["self.x"]
    assert methods["dependencies"]["calls"] == []


def test_shared_private_field_is_a_graph_edge(checkout):
    src = (
        "class C:\n    def load(self):\n"
        + "        self._x=0\n" * 20
        + "    def store(self):\n"
        + "        print(self._x)\n" * 20
    )
    run = checkout.source("sample.py", src)
    assert run.returncode == 0, run.stderr
    graph, seams = checkout.ranked()
    assert graph[0]["state"] == ["self._x"]
    assert any(names(s) == ["C.load", "C.store"] for s in seams)


@pytest.mark.parametrize(
    ("filename", "header", "body", "expected"),
    [
        ("sample.js", "function NAME() {\n", '  $("score");\n', "#score"),
        ("sample.gd", "func NAME():\n", '    get_node("Board/Score")\n', "Board/Score"),
    ],
)
def test_only_shared_selector_connects_helpers(checkout, filename, header, body, expected):
    text = "".join(
        header.replace("NAME", name) + body * 20 + ("}\n" if filename.endswith(".js") else "")
        for name in ["left", "right"]
    )
    run = checkout.source(filename, text)
    assert run.returncode == 0, run.stderr
    graph, seams = checkout.ranked()
    assert graph[0]["selectors"] == [expected]
    assert names(seams[0]) == ["left", "right"]
    assert seams[0]["dependencies"]["selectors"] == [expected]


def test_js_closure_moves_with_parent_without_phantom_dependencies(checkout):
    text = (
        "const RATE = 3;\nfunction mix(ctx) {\n  function step() {\n"
        + "    ctx.play(RATE);\n" * 36
        + "  }\n  step();\n}\nmix(audio);\n"
    )
    run = checkout.source("sample.js", text)
    assert run.returncode == 0, run.stderr
    seam = checkout.ranked()[1][0]
    assert names(seam) == ["mix"]
    assert seam["dependencies"]["reads"] == ["RATE"]
    assert seam["dependencies"]["calls"] == []
    assert seam["dependencies"]["incoming"] == [{"from": "<module>", "to": "mix"}]


def test_unconnected_neighbors_and_unrelated_shared_imports_are_not_a_seam(checkout):
    text = "import math\n" + padded("a", "return math.sqrt(1)") + padded("b", "return math.pi")
    run = checkout.source("sample.py", text)
    assert run.returncode == 0, run.stderr
    assert checkout.ranked()[1] == []


@pytest.mark.parametrize(("length", "found"), [(39, False), (40, True), (300, True), (301, False)])
def test_exact_seam_limits(checkout, length, found):
    run = checkout.source("sample.py", padded("work", "return 1", length))
    assert run.returncode == 0, run.stderr
    assert bool(checkout.ranked()[1]) == found


@pytest.mark.parametrize(
    ("filename", "start", "padding", "ending"),
    [
        ("app.gd", "func poem():", "    pass", '    return """café\nmiddle\nend"""'),
        ("app.js", "const poem = () =>", "  // pad", "  `café\nmiddle\nend`;"),
        ("app.js", "const poem = () =>", "  // pad", "  `café ${1}\n${2}\nend`;"),
    ],
)
@pytest.mark.parametrize("length", [300, 301])
def test_multiline_literal_finishes_the_seam(checkout, filename, start, padding, ending, length):
    lines = [start] + [padding] * (length - 4) + ending.splitlines()
    source = "\r\n".join(lines) + "\r\n"
    result = checkout.source(filename, source + "\r\n")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=1)
    [row] = audit["files"]
    [symbol] = row["symbols"]
    assert symbol["end"] == length
    if length == 300:
        [seam] = row["seams"]
        assert seam["lines"] == 300
        assert seam["bytes"] == len(source.encode())
        assert "poem (L1-300)" in backlog
    else:
        assert row["seams"] == []
        assert not backlog


@pytest.mark.parametrize("position", ["start", "end"])
def test_seam_cannot_share_a_line_with_an_unmoved_sibling(checkout, position):
    body = "function big() {\n" + "  work();\n" * 38 + "}"
    sibling = "function onLoad() {}"
    source = f"{sibling} {body}" if position == "start" else f"{body} {sibling}"
    result = checkout.source("split.js", source + "\n")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=1)
    [row] = audit["files"]
    assert {s["name"] for s in row["symbols"]} == {"big", "onLoad"}
    assert row["seams"] == []
    assert not backlog


def test_shared_parent_lines_can_only_move_with_the_whole_closure(checkout):
    source = "function outer() { function nested() {\n" + "  work();\n" * 38 + "} nested(); }\n"
    result = checkout.source("closure.js", source)
    assert result.returncode == 0, result.stderr
    [row] = checkout.audit["files"]
    assert [names(seam) for seam in row["seams"]] == [["outer"]]


def test_cross_file_references_suppress_dead_findings(checkout):
    (checkout.root / "one.py").write_text("def _used(): pass\ndef _lost(): pass\n")
    (checkout.root / "two.py").write_text("from one import _used\n_used()\n")
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    audit, _ = checkout.compare_scan()
    assert audit["files"][0]["dead_helpers"] == [{"name": "_lost", "line": 2}]


def test_no_seam_just_for_passing_file_size_threshold(checkout):
    (checkout.root / "data.py").write_text("x = 1\n" * 300)
    result = checkout.run()
    assert result.returncode == 0, result.stderr
    audit, _ = checkout.compare_scan()
    assert not audit["files"][0]["oversized"]
    result = checkout.run("--max-lines", "299")
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=299)
    assert audit["files"][0]["oversized"]
    assert audit["files"][0]["seams"] == []
    assert not backlog


def test_alert_bytes_and_line_thresholds_are_independent(checkout):
    path = checkout.root / "wide.py"
    for size in (40000, 40001):
        path.write_bytes(b"#" * size)
        result = checkout.run()
        assert result.returncode == 0, result.stderr
        row = checkout.compare_scan()[0]["files"][0]
        assert row["preload_warning"] == (size > 40000)
        assert not row["over_line_limit"]
    result = checkout.run("--preload-warn-kb", "42")
    assert result.returncode == 0, result.stderr
    assert not checkout.compare_scan(preload_warn_kb=42)[0]["files"][0]["oversized"]


def test_shared_selector_weight_decreases_as_fanout_grows(checkout):
    # Two functions sharing #tight get edge weight 18 // 2 = 9 (cohesion 27),
    # while five functions sharing #noisy get edge weight 18 // 5 = 3 per pair.
    # If // were mutated to *, noisy pair weight would jump to 18 * 5 = 90 and outscore tight.
    def js_fn(name, sel, lines=22):
        body = "".join("  // pad\n" for _ in range(lines - 3))
        return f"function {name}() {{\n{body}  return $('#{sel}');\n}}\n"

    text = (
        js_fn("tightA", "tight")
        + js_fn("tightB", "tight")
        + "".join(js_fn(f"noisy{i}", "noisy", 16) for i in range(5))
    )
    run = checkout.source("ui.js", text)
    assert run.returncode == 0, run.stderr
    choices = checkout.ranked()[1]
    tight_seam = next(s for s in choices if names(s) == ["tightA", "tightB"])
    noisy_seam = next(s for s in choices if set(names(s)) == {f"noisy{i}" for i in range(5)})
    # tight: weight=18//2=9 -> cohesion=27 (under * mutation: cohesion=42, +15 score)
    # noisy: 10 pairs * (18//5=3) = 30 -> cohesion=22 (under * mutation: cohesion=42, +20 score)
    assert tight_seam["score"] == 124
    assert noisy_seam["score"] < 140


def test_cohesion_normalizes_by_group_size(checkout):
    # Four 12-line functions sharing one read-only module global (weight = 10 // 4 = 2 per pair -> 6 pairs -> weight = 12).
    # With // (len(group) - 1): cohesion = min(42, 3 * 12 // 3) = 12 -> score = 106.
    # With * (len(group) - 1):  cohesion = min(42, 3 * 12 * 3) = 42  -> score = 136.
    text = "SHARED_CFG = 1\n" + "".join(
        padded(f"fn_{i}", "return SHARED_CFG", 12) for i in range(4)
    )
    run = checkout.source("cfg.py", text)
    assert run.returncode == 0, run.stderr
    choices = checkout.ranked()[1]
    seam = next(s for s in choices if len(s["members"]) == 4)
    assert seam["score"] == 106

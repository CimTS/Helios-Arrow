"""Structural regression fixtures. No target code gets evaluated."""

import pytest


def symbols(result):
    return {s.name: s for s in result.symbols}


def dead(result):
    return [d["name"] for d in result.dead(result.mentions)]


def test_python_bindings_and_calls(checkout):
    source = """\
from __future__ import annotations
from .lib import tool as use
import socket as orphan
import os.path
MAX = 12
count: int = 0
def _scale(n):
    return use(n) * MAX

class C:
    async def run(s, value):
        global count
        count += 1
        s._flag = True
        return s._format(_scale(value))
    def _format(self, n):
        return os.path.join(str(self._flag), str(n))
    def _dead(self): pass

X = C()
"""
    run = checkout.source("sample.py", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    by = symbols(result)
    assert result.globals >= {"MAX", "count", "C", "X", "_scale", "use", "orphan", "os"}
    assert result.imports == {"os": "os.path", "use": ".lib.tool", "orphan": "socket"}
    assert result.unused_imports == [{"name": "orphan", "line": 3}]
    assert by["C"].kind == "class"
    assert (by["C.run"].start, by["C.run"].end) == (11, 15)
    assert by["C.run"].calls == {"C._format", "_scale"}
    assert by["C.run"].writes == {"count", "self._flag"}
    assert by["C.run"].reads == {"count"}
    assert by["C._format"].reads == {"os", "self._flag"}
    assert by["_scale"].reads == {"MAX", "use"}
    assert result.module.calls == {"C"}
    assert dead(result) == ["C._dead"]


def test_python_callbacks_public_exports_and_reflection(checkout):
    source = """\
from dep import Thing as Thing
import plugin  # noqa: F401
from dep import Hint
from more import X
__all__ = ['_published','X']
def _published(): pass
def public(): pass
def test_it(): pass
def do_GET(): pass
def __init__(): pass
@register
def _decorated(): pass
def _signal(): pass
def _reflection(): pass
def _unused(): pass
def _dead(): pass
def _recursive(): _recursive()
def api(obj: "Hint"):
    dispatch(_signal)
    getattr(obj, '_reflection')()
    # Calling _dead() here is only a comment.
"""
    run = checkout.source("sample.py", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    assert result.unused_imports == []
    assert dead(result) == ["_unused", "_dead"]
    assert symbols(result)["_published"].exported
    assert symbols(result)["_decorated"].start == 11
    assert symbols(result)["api"].references == {"_signal"}
    from helios import python

    assert python.analyze("from pkg import A\n", package=True).unused_imports == []


def test_python_shadowing_and_closure(checkout):
    source = """\
G = 9
import time
def local(G):
    time = 3
    return G*time
def outer(n):
    def inner():
        return G*n
    return inner()
"""
    run = checkout.source("sample.py", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    by = symbols(result)
    assert set(by) == {"local", "outer"}
    assert by["local"].reads == set()
    assert by["outer"].reads == {"G"}


def test_python_globals_bound_inside_functions_reach_the_card(checkout):
    source = (
        "def initialize(enabled):\n    if enabled:\n        global QUEUE\n        QUEUE = []\n"
        "def shadow(QUEUE):\n    return QUEUE\n"
        "def collect():\n" + "    QUEUE.append(1)\n" * 39
    )
    result = checkout.source("jobs.py", source)
    assert result.returncode == 0, result.stderr
    audit, backlog = checkout.compare_scan(max_lines=1)
    [row] = audit["files"]
    init, shadow, collect = row["symbols"]
    assert init["writes"] == ["QUEUE"]
    assert shadow["reads"] == []
    assert collect["reads"] == collect["writes"] == ["QUEUE"]
    assert row["seams"][0]["boundary_count"] == 1
    assert "Preserve writes to QUEUE." in backlog


def test_python_declarations_apply_only_to_their_own_function(checkout):
    source = """\
counter = 0
def outer():
    counter = 1
    def inner():
        nonlocal counter
        counter += 1
    return inner
def reset(counter):
    def inner():
        global counter
        counter = 0
    return counter, inner
"""
    result = checkout.source("scope.py", source)
    assert result.returncode == 0, result.stderr
    by = symbols(checkout.analysis())
    assert by["outer"].reads == by["outer"].writes == set()
    assert by["reset"].reads == set()
    assert by["reset"].writes == {"counter"}


def test_javascript_iife_prototype_and_callbacks(checkout):
    source = """\
(function () {
    const P = View.prototype;
    let _state = 0;
    function _dead() { /* } */ }
    function _used() { return /[{}]/.test('('); }
    const start = () => P.draw();
    P.draw = function () {
        _state++;
        this._show();
        $("meter").hidden = !_used();
    };
    P._show = function () { this.open = true; return _state; };
    P.onOpen = function () {};
    document.addEventListener('ready', start);
    window.View = View;
})();
"""
    run = checkout.source("sample.js", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    by = symbols(result)
    assert dead(result) == ["_dead"]
    assert result.globals >= {"P", "_state"}
    assert by["start"].calls == {"P.draw"}
    draw = by["P.draw"]
    assert (draw.start, draw.end) == (7, 11)
    assert draw.calls == {"P._show", "_used"}
    assert draw.selectors == {"#meter"}
    assert "_state" in draw.reads & draw.writes
    assert by["P._show"].writes == {"this.open"}
    assert by["P._show"].reads == {"_state"}


def test_js_esm_aliases_classes_and_template_calls(checkout):
    text = """\
import { color as ink, font } from './palette.mjs';
export const _public = () => font;
const _other = x => ink(x);
export { _other as paint };
export default class Painter {
  constructor() { this.data = {}; }
  async draw() {
     const call = () => this.#shade();
     this.data.count += 1;
     return TICKValue DOLLAR{call()}DOLLAR{this.#shade()}TICK;
  }
  #shade() { return document.querySelector('#chip'); }
  _unused() {}
}
function _unwired() {}
const label = "function fake() {}";
""".replace("TICK", chr(96)).replace("DOLLAR", "$")
    run = checkout.source("sample.js", text)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    by = symbols(result)
    assert result.imports == {"ink": "./palette.mjs", "font": "./palette.mjs"}
    assert result.exports == {"_public", "_other", "Painter"}
    assert by["_other"].reads == {"ink"}
    assert by["Painter.draw"].calls == {"Painter.draw.call", "Painter.#shade"}
    assert by["Painter.draw.call"].calls == {"Painter.#shade"}
    assert by["Painter.#shade"].selectors == {"#chip"}
    assert "this.data.count" in by["Painter.draw"].writes
    assert "fake" not in by
    assert dead(result) == ["Painter._unused", "_unwired"]


def test_js_exported_generators_are_public(checkout):
    source = """\
export function* events() { yield 1; }
export default async function* _stream() { yield 2; }
export * from './more.js';
function* _unused() {}
"""
    result = checkout.source("app.js", source)
    assert result.returncode == 0, result.stderr
    facts = checkout.analysis()
    assert facts.exports == {"events", "_stream"}
    assert dead(facts) == ["_unused"]


@pytest.mark.parametrize(
    "statement",
    [
        "import('./page.js');",
        "const flag = window.export && true;",
        "const name = window?.import.name;",
        "const config = {import: true};",
        "class Config { import = 1; }",
        "class Config { export; }",
        "class Config { export }",
    ],
)
def test_js_non_module_use_of_keywords_keeps_script_globals_public(checkout, statement):
    result = checkout.source(
        "app.js", f"function expose() {{}}\n{statement}\nfunction _lost() {{}}"
    )
    assert result.returncode == 0, result.stderr
    facts = checkout.analysis()
    assert not facts.exports and not facts.imports
    assert dead(facts) == ["_lost"]


@pytest.mark.parametrize("statement", ["import './page.js';", "const url = import.meta.url;"])
def test_js_static_modules_keep_unreferenced_functions_local(checkout, statement):
    result = checkout.source("app.js", f"function unused() {{}}\n{statement}")
    assert result.returncode == 0, result.stderr
    facts = checkout.analysis()
    assert dead(facts) == ["unused"]


def test_js_expressions_scopes_and_property_publication(checkout):
    source = """\
(() => {
  const { A, B } = window.Data;
  const f = x => x + A, limit = 3;
  function build(ctx) {
    let seq = 0;
    function step() { seq++; return ctx.play(f(B)); }
    return {step};
  }
  window._run = function () { return build(); };
  Foo.prototype.go = function() { return this.done(); };
  Foo.prototype.done = function() { return limit; };
})();
"""
    run = checkout.source("sample.js", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    by = symbols(result)
    assert by["build.step"].reads == {"seq", "ctx", "B"}
    assert by["build.step"].writes == {"seq"}
    assert by["build.step"].calls == {"f"}
    assert by["Foo.prototype.go"].calls == {"Foo.prototype.done"}
    assert by["window._run"].exported
    assert dead(result) == []


def test_js_robust_delimiters_regex_literals_and_nested_templates(checkout):
    source = r"""\
function outer() {
  const fake = "}"; // function no() {}
  const pattern = /a\/[(){}]b/;
  return TICK}} DOLLAR{ TICKDOLLAR{ real('}') }TICK }TICK;
}
function real(s) { return s; }
""".replace("TICK", chr(96)).replace("DOLLAR", "$")
    run = checkout.source("sample.js", source)
    assert run.returncode == 0, run.stderr
    by = symbols(checkout.analysis())
    assert set(by) == {"outer", "real"}
    assert by["outer"].calls == {"real"}


@pytest.mark.parametrize("tail", ["//", "/*", "plain"])
def test_template_arrow_owns_all_interpolations(checkout, tail):
    source = (
        "function first() {}\nfunction last() {}\n"
        "const label = () => `${first()}" + tail + "\n${last()}\nend`;\n"
        "label();\n"
    )
    result = checkout.source("app.js", source)
    assert result.returncode == 0, result.stderr
    facts = checkout.analysis()
    label = symbols(facts)["label"]
    assert label.calls == {"first", "last"}
    assert (label.start, label.end) == (3, 5)
    assert facts.module.calls == {"label"}


def test_js_arrow_does_not_stop_at_a_nested_declaration(checkout):
    source = """\
const label = () => `${rows.map(row => {
  const mark = shade(row);
  return mark;
})}`
function shade(row) { return row; }
"""
    result = checkout.source("app.js", source)
    assert result.returncode == 0, result.stderr
    facts = checkout.analysis()
    by = symbols(facts)
    assert by["label"].end == 4
    assert by["label"].calls == {"shade"}
    assert by["shade"].scope == ""
    assert "mark" not in facts.globals
    assert not facts.module.calls


def test_class_expressions_belong_to_their_arrow(checkout):
    source = """\
const create = () =>
    class Widget {}
const choose = flag => flag ? class Left {} : class Right {};
"""
    result = checkout.source("app.js", source)
    assert result.returncode == 0, result.stderr
    by = symbols(checkout.analysis())
    assert by["create"].end == 2
    assert set(by) == {"create", "create.Widget", "choose", "choose.Left", "choose.Right"}


def test_missing_template_terminator_after_interpolation(checkout):
    result = checkout.source("app.js", "const label = () => `${first()}")
    assert result.returncode == 1, result.stderr
    assert checkout.audit["errors"] == [{"path": "app.js", "error": "ValueError", "line": None}]
    assert checkout.audit["files"] == []


def test_template_text_suppresses_dead_hints_without_becoming_code(checkout):
    source = """\
function _before() {}
function _middle() {}
function _after() {}
function _lost() {}
const render = id => document.querySelector(`_before${id}_middle()${id}_after`);
"""
    run = checkout.source("render.js", source)
    assert run.returncode == 0, run.stderr
    facts = checkout.analysis()
    assert dead(facts) == ["_lost"]
    render = symbols(facts)["render"]
    assert not render.calls and not render.references and not render.selectors


def test_regex_brace_does_not_hide_a_template_call(checkout):
    source = """\
function _format() {}
const label = text => `${/[}]/.test(text) && _format()}`;
"""
    run = checkout.source("label.js", source)
    assert run.returncode == 0, run.stderr
    facts = checkout.analysis()
    assert symbols(facts)["label"].calls == {"_format"}
    assert not dead(facts)


@pytest.mark.parametrize("filename", ["mask.js", "mask.gd"])
def test_compound_assignments_reach_the_split_card(checkout, filename):
    operators = ["&=", "|=", "^=", "<<=", ">>=", "**="]
    js = filename.endswith(".js")
    if js:
        operators.append(">>>=")
    names = [f"bits{i}" for i in range(len(operators))]
    decl = "let" if js else "var"
    source = "".join(f"{decl} {name} = 0;\n" for name in [*names, "mask"])
    source += "function update() {\n" if js else "func update():\n"
    for name, op in zip(names, operators, strict=True):
        source += f"    {name} {op} mask;\n"
    source += "\n" * 33 + "    return mask >= 1;\n"
    if js:
        source += "}\n"
    run = checkout.source(filename, source)
    assert run.returncode == 0, run.stderr
    update = symbols(checkout.analysis())["update"]
    assert update.reads == {*names, "mask"}
    assert update.writes == set(names)
    [cut] = checkout.audit["files"][0]["seams"]
    assert cut["dependencies"]["writes"] == names
    assert cut["score"] == 100 + cut["lines"] // 8 - 6 * (len(names) + 1) - 3 * len(names)
    card = (checkout.out / "proposed_split_cards.md").read_text()
    assert f"Preserve writes to {', '.join(names)}." in card


def test_godot_declarations_nodes_and_edges(checkout):
    source = """\
extends Node2D
class_name Orchard
signal ripe(count: int)
const Tool := preload("res://tool.gd")
@export var limit: int = 5
@onready var tag: Label = $Hud/Title
@onready var buttons = {
    "go": $"Controls/Go",
    "up": %Up
}
var _n := 0
func _ready():
    ripe.connect(_changed)
    _grow()

func _changed(count: int):
    tag.text = str(count) # ignore _missing()
    buttons.go.show()
static func _calc(x):
    return x + 1
func _grow():
    _n = _calc(_n) % limit
    ripe.emit(_n)
    get_node_or_null("Hud/Title")
    self._changed(_n)
func _missing(): pass
"""
    run = checkout.source("sample.gd", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    by = symbols(result)
    assert result.class_name == "Orchard"
    assert result.signals == {"ripe"}
    assert result.globals == {"Tool", "tag", "buttons", "_n", "limit", "ripe"}
    assert result.preloads == {"res://tool.gd"}
    assert result.nodes == {"tag": ["Hud/Title"], "buttons": ["%Up", "Controls/Go"]}
    assert by["_changed"].selectors == {"Hud/Title", "Controls/Go", "%Up"}
    assert by["_changed"].writes == {"tag.text"}
    assert by["_grow"].selectors == {"Hud/Title"}
    assert by["_grow"].calls == {"_calc", "_changed"}
    assert by["_grow"].writes == {"_n"}
    assert by["_grow"].reads == {"limit", "ripe", "_n"}
    assert by["_ready"].references == {"_changed"}
    assert by["_ready"].end == 14
    assert dead(result) == ["_missing"]


@pytest.mark.parametrize(
    "name",
    [
        "_ready",
        "_process",
        "_physics_process",
        "_unhandled_input",
        "_input",
        "_enter_tree",
        "_exit_tree",
        "_draw",
        "_notification",
        "_gui_input",
        "_initialize",
        "_on_button_pressed",
        "_get_configuration_warnings",
        "_init",
        "test_score",
        "public",
    ],
)
def test_godot_never_propose_lifecycle_or_public_as_dead(checkout, name):
    source = f"func {name}(): pass\nfunc _lost(): pass\n"
    run = checkout.source("sample.gd", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    assert dead(result) == ["_lost"]


def test_godot_strings_and_dynamic_signal_registration(checkout):
    source = '''\
func _ready():
    call_deferred("_later")
    var msg = """text
func _bogus():
    pass"""
func _later(): pass
func _lost(): pass
'''
    run = checkout.source("sample.gd", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    assert set(symbols(result)) == {"_ready", "_later", "_lost"}
    assert dead(result) == ["_lost"]


def test_python_mutation_of_container_is_a_write(checkout):
    source = """\
data={}
class Meter:
    def update(self):
        data["total"]=1
        self.events.append(42)
        self.counts["key"]+=1
"""
    run = checkout.source("sample.py", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    symbol = symbols(result)["Meter.update"]
    assert symbol.reads == symbol.writes == {"data", "self.events", "self.counts"}


def test_js_explicit_prototype_calls_and_exported_object_methods(checkout):
    source = """\
Foo.prototype.handle = function() {};
export const api = { _forward() { Foo.prototype.handle(); } };
window.Tools = { _reset() { window._total = 0; } };
"""
    run = checkout.source("sample.js", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    by = symbols(result)
    assert by["api._forward"].calls == {"Foo.prototype.handle"}
    assert by["Tools._reset"].writes == {"window._total"}
    assert dead(result) == []


def test_godot_rpc_annotations_and_inline_resources(checkout):
    source = """\
@onready
var panel = $Root/Panel
const LIMIT = 4
@rpc("any_peer")
func _receive():
    preload("res://props.gd").new()
    panel.show()
"""
    run = checkout.source("sample.gd", source)
    assert run.returncode == 0, run.stderr
    result = checkout.analysis()
    assert result.onready == result.variables == {"panel"}
    assert result.constants == {"LIMIT"}
    assert symbols(result)["_receive"].resources == {"res://props.gd"}
    assert symbols(result)["_receive"].callback
    assert dead(result) == []

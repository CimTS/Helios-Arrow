"""GDScript top-level declarations and indented functions."""

import re

from .model import Analysis, Symbol
from .tokens import ASSIGN, WORD, lex, mentions, pairs

# Include engine hooks that can have no reference in the script itself.
HOOK = re.compile(
    r"^_(?:ready|init|initialize|finalize|enter_tree|exit_tree|process|physics_process|"
    r"input|unhandled_input|unhandled_key_input|shortcut_input|input_event|notification|"
    r"draw|to_string|get|set|has_point|can_drop_data|drop_data|make_custom_tooltip|"
    r"integrate_forces|forward|gui_input|validate_property|property|handles|edit|"
    r"make_visible|apply_changes|enable_plugin|disable_plugin|on)(?:_|$)"
)
NODE_CALLS = {"get_node", "get_node_or_null", "has_node"}
BUILTINS = set(
    "Vector2 Vector2i Vector3 Vector3i String StringName Array Color Rect2 Rect2i "
    "Node Node2D Control NodePath Dictionary bool int float Callable INF PI TAU".split()
)


def _selectors(tokens, path_parts=None):
    for i, t in enumerate(tokens):
        if t.value in NODE_CALLS and i + 2 < len(tokens) and tokens[i + 1].value == "(":
            if literal := tokens[i + 2].literal:
                yield literal
        if t.value.startswith("$") or t.value == "%":
            path = t.value[1:]
            if not path and i + 1 < len(tokens):
                if tokens[i + 1].literal:
                    yield tokens[i + 1].literal
                    continue
                if (
                    not WORD.fullmatch(tokens[i + 1].value)
                    or t.value != "%"
                    or t.column + 1 != tokens[i + 1].column
                ):
                    continue
                i += 1
                path = "%" + tokens[i].value
            while (
                i + 2 < len(tokens)
                and tokens[i + 1].value == "/"
                and WORD.fullmatch(tokens[i + 2].value)
            ):
                i += 2
                if path_parts is not None:
                    path_parts.add(i)
                path += "/" + tokens[i].value
            if path:
                yield path


def _usage(result, symbol, tokens, names, params):
    values = [t.value for t in tokens] + ["", "", ""]
    locals_ = set(params)
    for i in range(len(tokens) - 1):
        if values[i] in {"var", "const", "for"}:
            locals_.add(values[i + 1])
    path_parts = set()
    symbol.selectors.update(_selectors(tokens, path_parts))
    for i, t in enumerate(tokens):
        name = t.value
        if (
            name in {"load", "preload"}
            and i + 2 < len(tokens)
            and values[i + 1] == "("
            and tokens[i + 2].literal
        ):
            symbol.resources.add(tokens[i + 2].literal)
        if (
            i in path_parts
            or not WORD.fullmatch(name)
            or name.startswith("$")
            or (values[i - 1] == "%" and i and tokens[i - 1].column + 1 == t.column)
        ):
            continue
        member = values[i - 1] == "."
        if member and values[i - 2] != "self":
            continue
        if not member and name in locals_:
            continue
        if name in names:
            (symbol.calls if values[i + 1] == "(" else symbol.references).add(name)
            continue
        if name in result.globals or member or (name[0].isupper() and name not in BUILTINS):
            external = name not in result.globals and not member
            symbol.selectors.update(result.nodes.get(name, ()))
            if values[i + 1] == "." and values[i + 3] in ASSIGN:
                symbol.use(name)
                symbol.use(name + "." + values[i + 2], write=True, read=values[i + 3] != "=")
            else:
                symbol.use(
                    name,
                    write=not external and values[i + 1] in ASSIGN,
                    read=external or values[i + 1] not in {"=", ":="},
                )


def analyze(text: str) -> Analysis:
    result = Analysis("gdscript")
    tokens = lex(text, godot=True)
    matching = pairs(tokens)
    result.mentions.update(mentions(tokens))
    starts = []
    depth = 0
    for i, t in enumerate(tokens):
        if t.column == 0 and not depth:
            starts.append(i)
        if t.value in ("(", "[", "{"):
            depth += 1
        elif t.value in (")", "]", "}"):
            depth -= 1
        if t.value == "preload" and i + 2 < len(tokens) and tokens[i + 2].literal:
            result.preloads.add(tokens[i + 2].literal)
    pending = []
    annotations = set()
    for start, stop in zip(starts, [*starts[1:], len(tokens)], strict=False):
        first = tokens[start]
        i = start
        while i < stop and tokens[i].line == first.line and tokens[i].value in ("@", "static"):
            if tokens[i].value == "@":
                if i + 1 < stop:
                    annotations.add(tokens[i + 1].value)
                i += 2
                if i < stop and tokens[i].value == "(":
                    i = matching[i] + 1
            else:
                i += 1
        if i + 1 >= stop:
            continue
        keyword, name = tokens[i].value, tokens[i + 1].value
        tags, annotations = annotations, set()
        if keyword == "class_name":
            result.class_name = name
        elif keyword in {"var", "const", "signal"}:
            result.globals.add(name)
            if keyword == "signal":
                result.signals.add(name)
            elif keyword == "const":
                result.constants.add(name)
            else:
                result.variables.add(name)
                if "onready" in tags:
                    result.onready.add(name)
            if nodes := sorted(set(_selectors(tokens[i + 2 : stop]))):
                result.nodes[name] = nodes
            pending.append((result.module, tokens[i + 2 : stop], set()))
        elif keyword == "func" and i + 2 < stop and tokens[i + 2].value == "(":
            end_args = matching[i + 2]
            s = Symbol(
                name,
                "function",
                first.line,
                tokens[stop - 1].end_line,
                private=name.startswith("_"),
                callback=bool(HOOK.match(name)) or "rpc" in tags,
            )
            result.symbols.append(s)
            params = {
                tokens[j].value
                for j in range(i + 3, end_args)
                if tokens[j - 1].value in {"(", ",", "var"}
            }
            pending.append((s, tokens[i + 3 : stop], params))
    names = {s.name for s in result.symbols}
    for symbol, body, params in pending:
        _usage(result, symbol, body, names, params)
    result.protect()
    return result

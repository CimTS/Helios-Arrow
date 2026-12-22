"""AST-based Python definitions, bindings, and direct dependencies."""

import ast
import re
from collections import Counter

from .model import Analysis, Symbol, qualify

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
DEFINITIONS = (*FUNCTIONS, ast.ClassDef)
CALLBACKS = {"setUp", "tearDown", "setup", "handle", "finish", "log_message", "main"}


def _bound(node, declared_globals=None):
    """Bindings in this scope, without descending into nested definitions."""
    if isinstance(node, DEFINITIONS):
        yield node.name
    elif isinstance(node, ast.Global) and declared_globals is not None:
        declared_globals.update(node.names)
    elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        yield node.id
    elif isinstance(node, ast.Import | ast.ImportFrom):
        for alias in node.names:
            yield alias.asname or alias.name.split(".")[0]
    elif not isinstance(node, ast.Lambda | ast.comprehension):
        if isinstance(node, ast.ExceptHandler) and node.name:
            yield node.name
        for child in ast.iter_child_nodes(node):
            yield from _bound(child, declared_globals)


def _locals(node, enclosing):
    # Nonlocal bindings stay inside the enclosing definition. Only a global
    # statement in this function can override a name inherited from its parent.
    names = enclosing.union(arg.arg for arg in ast.walk(node.args) if isinstance(arg, ast.arg))
    declared_globals = set()
    for part in node.body:
        names.update(_bound(part, declared_globals))
    return names - declared_globals


class _Usage(ast.NodeVisitor):
    def __init__(self, symbol, names, globals_):
        self.symbol = symbol
        self.names = names
        self.globals = globals_
        self.locals = set()
        self.receiver = None
        self.called = set()
        self.augmented = set()
        self.mutated = set()

    def visit_Call(self, node):
        self.called.add(node.func)
        if isinstance(node.func, ast.Attribute) and node.func.attr in {
            "append",
            "extend",
            "insert",
            "pop",
            "remove",
            "clear",
            "sort",
            "discard",
            "update",
            "setdefault",
        }:
            self._mutation(node.func.value)
        self.generic_visit(node)

    def _mutation(self, target):
        while isinstance(target, ast.Subscript | ast.Attribute):
            self.mutated.add(target)
            target = target.value
        self.mutated.add(target)

    def visit_Subscript(self, node):
        if isinstance(node.ctx, ast.Store | ast.Del):
            self._mutation(node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node):
        self.augmented.add(node.target)
        self.generic_visit(node)

    def _record(self, node, name):
        write = isinstance(node.ctx, ast.Store | ast.Del)
        if name in self.names and not write:
            refs = self.symbol.calls if node in self.called else self.symbol.references
            refs.add(name)
        else:
            self.symbol.use(
                name, write=write or node in self.mutated, read=not write or node in self.augmented
            )

    def visit_Attribute(self, node):
        if isinstance(node.ctx, ast.Store | ast.Del):
            self._mutation(node.value)
        if isinstance(node.value, ast.Name):
            owner = node.value.id
            if owner in {"self", "cls", self.receiver}:
                name = qualify(self.symbol.scope, node.attr)
                self._record(
                    node,
                    name
                    if name in self.names
                    else f"{owner if owner in ('self', 'cls') else 'self'}.{node.attr}",
                )
                return
            if owner in self.names and owner not in self.locals:
                name = qualify(owner, node.attr)
                if name in self.names:
                    self._record(node, name)
                    return
        self.generic_visit(node)

    def visit_Name(self, node):
        if node.id not in self.locals and node.id in self.globals:
            self._record(node, node.id)

    def visit_FunctionDef(self, node):
        # Default values and decorators run in the enclosing scope.
        for part in [*node.decorator_list, node.args, node.returns, *node.type_params]:
            if part:
                self.visit(part)
        previous = self.locals
        self.locals = _locals(node, previous)
        for child in node.body:
            self.visit(child)
        self.locals = previous

    visit_AsyncFunctionDef = visit_FunctionDef


def _symbol(node, scope):
    kind = "class" if isinstance(node, ast.ClassDef) else ("method" if scope else "function")
    return Symbol(
        qualify(scope, node.name),
        kind,
        min([node.lineno, *(x.lineno for x in node.decorator_list)]),
        node.end_lineno,
        scope,
        callback=bool(node.decorator_list) or node.name in CALLBACKS,
        private=node.name.startswith("_"),
    )


def analyze(text: str, *, package=False) -> Analysis:
    tree = ast.parse(text, type_comments=True)
    result = Analysis("python")
    lines = text.split("\n")
    definitions = []
    imports = {}
    loads = set()
    literals = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            result.mentions[node.id] += 1
            if isinstance(node.ctx, ast.Load):
                loads.add(node.id)
        elif isinstance(node, ast.Attribute):
            result.mentions[node.attr] += 1
        elif isinstance(node, ast.Global):
            result.globals.update(node.names)
        elif isinstance(node, DEFINITIONS):
            result.mentions[node.name] += 1
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            literals.update(re.findall(r"\b\w+\b", node.value))
        elif isinstance(node, ast.alias):
            result.mentions.update(node.name.split("."))
        if comment := getattr(node, "type_comment", None):
            literals.update(re.findall(r"\b\w+\b", comment))
    result.mentions.update(literals)
    for node in tree.body:
        result.globals.update(_bound(node))
        if isinstance(node, ast.Import | ast.ImportFrom):
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                continue
            prefix = ""
            if isinstance(node, ast.ImportFrom):
                prefix = "." * node.level + ((node.module + ".") if node.module else "")
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                result.imports[name] = prefix + alias.name
                if alias.asname == alias.name:
                    result.exports.add(name)
                elif name != "*" and not any(
                    "noqa" in line.lower() for line in lines[node.lineno - 1 : node.end_lineno]
                ):
                    imports[name] = alias.lineno
        if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
            if "__all__" in set(_bound(node)):
                result.exports.update(
                    x.value
                    for x in ast.walk(node)
                    if isinstance(x, ast.Constant) and isinstance(x.value, str)
                )
        if isinstance(node, DEFINITIONS):
            definitions.append((_symbol(node, ""), node))
            if isinstance(node, ast.ClassDef):
                for method in node.body:
                    if isinstance(method, FUNCTIONS):
                        definitions.append((_symbol(method, node.name), method))
    if not package:
        counts = Counter(
            alias.asname or alias.name.split(".")[0]
            for node in tree.body
            if isinstance(node, ast.Import | ast.ImportFrom)
            for alias in node.names
        )
        result.unused_imports = [
            {"name": name, "line": line}
            for name, line in imports.items()
            if name not in loads | literals | result.exports and counts[name] == 1
        ]
    names = {s.name for s, _ in definitions}
    module = _Usage(result.module, names, result.globals)
    for node in tree.body:
        if not isinstance(node, DEFINITIONS):
            module.visit(node)
    for symbol, node in definitions:
        result.symbols.append(symbol)
        usage = _Usage(symbol, names, result.globals)
        if isinstance(node, ast.ClassDef):
            for part in ast.iter_child_nodes(node):
                if not isinstance(part, FUNCTIONS):
                    usage.visit(part)
        else:
            args = node.args.posonlyargs + node.args.args
            if (
                symbol.scope
                and args
                and not any(
                    isinstance(d, ast.Name) and d.id == "staticmethod" for d in node.decorator_list
                )
            ):
                usage.receiver = args[0].arg
            usage.visit(node)
    result.protect()
    return result

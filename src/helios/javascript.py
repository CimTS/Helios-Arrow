"""Structural JS reader. Pair delimiters before recognizing declarations."""

import re
from dataclasses import dataclass, field

from .model import Analysis, Symbol, qualify
from .tokens import ASSIGN, WORD, lex, mentions, pairs

DECL = {"var", "let", "const"}
MODIFIERS = DECL | {"export", "default", "async", "static", "get", "set"}
CONTROL = {"if", "while", "for", "catch", "switch", "with", "function", "return"}
DOM = {"$", "getElementById", "querySelector", "querySelectorAll"}
HOSTS = {"window", "globalThis", "exports", "module"}


@dataclass
class Block:
    symbol: Symbol
    pieces: list[tuple[int, int]] = field(default_factory=list)
    locals: set[str] = field(default_factory=set)


class Reader:
    def __init__(self, text):
        self.tokens = lex(text)
        self.match = pairs(self.tokens)
        # Sentinel values make lookahead at the end of a statement unambiguous.
        self.v = [t.value for t in self.tokens] + [""] * 6
        self.result = Analysis("javascript")
        self.result.mentions.update(mentions(self.tokens))
        self.blocks = {"": Block(self.result.module)}
        self.public_objects = set()
        # Dynamic import() and properties named import/export also occur in classic scripts.
        self.module_keywords = {
            i
            for i, word in enumerate(self.v)
            if word in {"import", "export"}
            and self.v[i - 1] not in {".", "?."}
            and self.v[i + 1] not in {"(", ":", "=", ";", "}"}
        }
        self.closed = bool(self.module_keywords) or bool(
            re.search(r"(?m)^\s*;?\(\s*(?:function\b|\([^)]*\)\s*=>)", text)
        )

    def _stop(self, i, hi, stops, *, arrow_body=False):
        start = i
        while i < hi and self.v[i] not in stops:
            # A declaration on a new line can end a semicolonless arrow, but
            # declarations inside balanced expressions still belong to its body.
            if (
                arrow_body
                and i > start
                and self.v[i] in DECL | {"class", "function", "export"}
                and self.tokens[i - 1].end_line < self.tokens[i].line
            ):
                break
            if self.v[i] in {"(", "[", "{"}:
                i = self.match[i]
            i += 1
        return i

    def _bindings(self, i, hi, *, params=False):
        """Simple names, rest parameters and array or object destructuring."""
        v = self.v
        while i < hi:
            if v[i] == "...":
                i += 1
            if v[i] in {"{", "["}:
                j = self.match[i]
                for k in range(i + 1, j):
                    if WORD.fullmatch(v[k]) and v[k + 1] != ":" and v[k - 1] != "=":
                        yield v[k]
                i = j + 1
            elif WORD.fullmatch(v[i]):
                yield v[i]
                i += 1
            else:
                return
            if v[i] == "=":
                i = self._stop(i + 1, hi, {",", ";", "}", ")"})
            if v[i] != "," or (not params and v[i + 1] in DECL):
                break
            i += 1

    def _head(self, i, hi, methods):
        """Return (name, kind, parameter start, body open, last token)."""
        v = self.v
        if v[i] == "class" and WORD.fullmatch(v[i + 1]):
            brace = self._stop(i + 2, hi, {"{"})
            if brace < hi:
                return v[i + 1], "class", i + 2, brace, self.match[brace]
        if v[i] == "function" and v[i - 1] not in {"=", ":", "("}:
            start = i + 1 + (v[i + 1] == "*")
            if WORD.fullmatch(v[start]) and v[start + 1] == "(":
                brace = self.match[start + 1] + 1
                if v[brace] == "{":
                    return v[start], "function", start + 1, brace, self.match[brace]
        if not WORD.fullmatch(v[i]) or v[i] in CONTROL:
            return None
        if methods and v[i + 1] == "(" and v[i - 1] not in {".", "?."}:
            brace = self.match[i + 1] + 1
            if v[brace] == "{":
                return v[i], "method", i + 1, brace, self.match[brace]
        if v[i - 1] in {".", "?."} or v[i] == "this":
            return None
        k = i
        while v[k + 1] == "." and WORD.fullmatch(v[k + 2]):
            k += 2
        if v[k + 1] != "=" and not (methods and v[k + 1] == ":"):
            return None
        if k == i and v[i - 1] not in DECL and not methods and v[i - 1] not in {";", "{", "}", ""}:
            return None
        name = "".join(v[i : k + 1])
        j = k + 2
        if v[j] == "async":
            j += 1
        kind = "method" if k > i or methods else "function"
        if v[j] == "function":
            j += 1
            if WORD.fullmatch(v[j]):
                j += 1
            if v[j] == "(" and v[self.match[j] + 1] == "{":
                brace = self.match[j] + 1
                return name, kind, j, brace, self.match[brace]
        elif v[j] == "(" or WORD.fullmatch(v[j]):
            arrow = (self.match[j] if v[j] == "(" else j) + 1
            if v[arrow] == "=>":
                if v[arrow + 1] == "{":
                    return name, kind, j, arrow + 1, self.match[arrow + 1]
                end = self._stop(arrow + 1, hi, {",", ";", "}", ")"}, arrow_body=True)
                return name, kind, j, arrow, end - 1
        return None

    def _module_syntax(self, i, hi):
        v = self.v
        if i in self.module_keywords and v[i] == "import" and v[i + 1] != ".":
            end = self._stop(i + 1, hi, {"from", ";"})
            if v[end] == "from":
                for k in range(i + 1, end):
                    if WORD.fullmatch(v[k]) and v[k] != "as" and v[k + 1] != "as":
                        self.result.imports[v[k]] = (
                            self.tokens[end + 1].literal or "" if end + 1 < hi else ""
                        )
        if i in self.module_keywords and v[i] == "export":
            j = i + 1 + (v[i + 1] == "default")
            if v[j] == "{":
                for k in range(j + 1, self.match[j]):
                    if WORD.fullmatch(v[k]) and v[k] != "as" and v[k - 1] != "as":
                        self.result.exports.add(v[k])
            else:
                while v[j] in DECL | {"async", "function", "class"}:
                    j += 1
                if v[j] == "*" and v[j - 1] == "function":
                    j += 1
                if WORD.fullmatch(v[j]):
                    self.result.exports.add(v[j])
        if v[i] in HOSTS and v[i + 1] == "." and v[i + 3] == "=" and WORD.fullmatch(v[i + 4]):
            self.result.exports.add(v[i + 4])
        if v[i] in HOSTS and v[i + 1] == "." and v[i + 3] == "=" and v[i + 4] == "{":
            self.public_objects.add(v[i + 2])

    def _walk(self, lo, hi, scope="", methods=False, parent=None):
        """Keep children out of their parent's use list. Closures get their own scope."""
        block = parent or self.blocks[scope]
        i = mark = lo
        v = self.v
        while i < hi:
            if v[i] in DECL:
                block.locals.update(self._bindings(i + 1, hi))
            if not scope:
                self._module_syntax(i, hi)
            if v[i] == "{" and v[i - 1] == "=" and WORD.fullmatch(v[i - 2]):
                # An assigned object literal may host shorthand methods.
                block.pieces.append((mark, i))
                self._walk(i + 1, self.match[i], qualify(scope, v[i - 2]), True, block)
                i = mark = self.match[i] + 1
                continue
            head = self._head(i, hi, methods)
            if head and scope and "." in head[0] and ".prototype." not in head[0]:
                # A local event assignment belongs to the enclosing function.
                head = None
            if not head:
                i += 1
                continue
            name, kind, args, brace, end = head
            start = i
            while start > mark and v[start - 1] in MODIFIERS:
                start -= 1
            owner = scope
            if "." in name:
                owner, name = name.rsplit(".", 1)
            full = qualify(owner, name)
            if full in self.blocks:
                # Repeated definitions (e.g. getter and setter) are ambiguous targets.
                self.blocks[full].symbol.callback = True
                full += f".line{self.tokens[i].line}"
            s = Symbol(
                full,
                kind,
                self.tokens[start].line,
                self.tokens[end].end_line,
                owner,
                private=name.startswith(("_", "#")) or (kind == "function" and self.closed),
                callback=name == "constructor"
                or v[start] in {"get", "set"}
                or full != qualify(owner, name),
                exported=owner.split(".")[0] in HOSTS,
            )
            self.result.symbols.append(s)
            child = self.blocks[full] = Block(s)
            block.pieces.append((mark, start))
            child.pieces.append((args, brace))
            if kind != "class":
                if v[args] == "(":
                    child.locals.update(self._bindings(args + 1, self.match[args], params=True))
                else:
                    child.locals.add(v[args])
            self._walk(brace + 1, end + (v[brace] == "=>"), full, kind == "class")
            i = mark = end + 1
        block.pieces.append((mark, hi))

    def _resolve(self, s, word):
        scope = s.name if s.kind != "module" else ""
        while scope:
            if qualify(scope, word) in self.blocks:
                return qualify(scope, word)
            scope = scope.rpartition(".")[0]
        return word

    def _mutated(self, j):
        """Detect a mutation below the receiver. Direct assignments are handled separately."""
        start = j
        v = self.v
        while v[j + 1] in {".", "?.", "["}:
            if v[j + 1] == "[":
                j = self.match[j + 1]
            else:
                j += 2
                if (
                    v[j]
                    in {
                        "push",
                        "pop",
                        "shift",
                        "unshift",
                        "splice",
                        "sort",
                        "add",
                        "delete",
                        "clear",
                        "set",
                    }
                    and v[j + 1] == "("
                ):
                    return True
        return j > start and v[j + 1] in ASSIGN

    def _usage(self, block):
        v = self.v
        s = block.symbol
        visible = set(self.result.globals)
        scope = s.scope
        while scope:
            if scope in self.blocks:
                visible.update(self.blocks[scope].locals)
            scope = scope.rpartition(".")[0]
        # Arrow functions inherit the surrounding method receiver.
        receiver = s.scope
        while receiver in self.blocks and receiver:
            outer = self.blocks[receiver].symbol
            if outer.kind == "class":
                break
            receiver = outer.scope
        aliases = {}
        for lo, hi in block.pieces:
            for k in range(lo, hi):
                if (
                    v[k - 1] in DECL | {","}
                    and v[k + 1 : k + 4] == ["=", "this", "."]
                    and v[k + 5] in {";", ","}
                ):
                    aliases[v[k]] = "this." + v[k + 4]
        # Callback parameters shadow outer names only within that expression.
        shadow = {}
        for lo, hi in block.pieces:
            for k in range(lo, hi):
                if v[k] == "=>":
                    first = self.match[k - 1] if v[k - 1] == ")" else k - 1
                    stop = (
                        self.match[k + 1]
                        if v[k + 1] == "{"
                        else self._stop(k + 1, hi, {",", ";", ")", "]", "}"})
                    )
                    parameters = (
                        self._bindings(first + 1, k - 1, params=True)
                        if v[first] == "("
                        else [v[first]]
                    )
                    for param in parameters:
                        shadow.setdefault(param, []).append((first, stop))

            for i in range(lo, hi):
                word = v[i]
                if not WORD.fullmatch(word):
                    continue
                if (
                    word in DOM
                    and v[i + 1] == "("
                    and i + 2 < hi
                    and (arg := self.tokens[i + 2].literal)
                ):
                    s.selectors.add(arg if word.startswith("query") else "#" + arg)
                if v[i - 1] in {".", "?."} or v[i - 1] in DECL:
                    continue
                if any(a <= i < b for a, b in shadow.get(word, ())):
                    continue
                if word in aliases and v[i + 1] == ".":
                    if self._mutated(i):
                        s.use(aliases[word], write=True)
                if (
                    word in block.locals
                    and s.kind != "module"
                    and qualify(s.name, word) not in self.blocks
                ):
                    continue
                name = self._resolve(s, word)
                j = i
                if v[i + 1] in {".", "?."} and WORD.fullmatch(v[i + 2]):
                    base = receiver if word == "this" else name
                    member = qualify(base, v[i + 2])
                    proto = qualify(member, v[i + 4])
                    if v[i + 2] == "prototype" and v[i + 3] == "." and proto in self.blocks:
                        name, j = proto, i + 4
                    elif member in self.blocks:
                        name, j = member, i + 2
                    elif word in HOSTS | {"this", "document", "localStorage"}:
                        name, j = word + "." + v[i + 2], i + 2
                    elif word not in visible and name not in self.blocks:
                        continue
                elif v[i + 1] == ":" and v[i - 1] in {"{", ","}:
                    continue
                if name in self.blocks:
                    target = (
                        s.calls
                        if v[j + 1] == "(" or v[j + 1 : j + 3] == ["?.", "("]
                        else s.references
                    )
                    target.add(name)
                elif word in visible or j != i:
                    if self._mutated(j):
                        s.use(name, write=True)
                    if v[j + 1] in {".", "?."} and v[j + 3] in ASSIGN:
                        s.use(name)
                        name += "." + v[j + 2]
                        j += 2
                    s.use(
                        name,
                        write=v[j + 1] in ASSIGN or v[i - 1] in {"++", "--"},
                        read=v[j + 1] != "=",
                    )

    def parse(self):
        self._walk(0, len(self.tokens))
        result = self.result
        result.globals.update(self.blocks[""].locals)
        result.globals.update(result.imports)
        public_objects = self.public_objects | (result.exports - self.blocks.keys())
        for block in self.blocks.values():
            if block.symbol.scope in public_objects:
                block.symbol.exported = True
            block.symbol.bindings = block.locals
            self._usage(block)
        result.protect()
        return result


def analyze(text: str) -> Analysis:
    return Reader(text).parse()

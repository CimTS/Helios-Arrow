"""Language-neutral facts. Line numbers are inclusive and one-based."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field


@dataclass
class Symbol:
    name: str
    kind: str
    start: int
    end: int
    scope: str = ""
    exported: bool = False
    callback: bool = False
    private: bool = False
    calls: set[str] = field(default_factory=set)
    references: set[str] = field(default_factory=set)
    reads: set[str] = field(default_factory=set)
    writes: set[str] = field(default_factory=set)
    bindings: set[str] = field(default_factory=set)
    resources: set[str] = field(default_factory=set)
    selectors: set[str] = field(default_factory=set)

    @property
    def leaf(self):
        return self.name.rsplit(".", 1)[-1]

    def use(self, name: str, *, write=False, read=True):
        if read:
            self.reads.add(name)
        if write:
            self.writes.add(name)


@dataclass
class Analysis:
    language: str
    symbols: list[Symbol] = field(default_factory=list)
    globals: set[str] = field(default_factory=set)
    imports: dict[str, str] = field(default_factory=dict)
    exports: set[str] = field(default_factory=set)
    constants: set[str] = field(default_factory=set)
    variables: set[str] = field(default_factory=set)
    onready: set[str] = field(default_factory=set)
    signals: set[str] = field(default_factory=set)
    class_name: str = ""
    nodes: dict[str, list[str]] = field(default_factory=dict)
    preloads: set[str] = field(default_factory=set)
    module: Symbol = field(default_factory=lambda: Symbol("<module>", "module", 0, 0))
    mentions: Counter[str] = field(default_factory=Counter)
    unused_imports: list[dict] = field(default_factory=list)

    def protect(self):
        for s in self.symbols:
            s.exported |= s.name in self.exports
            s.callback |= bool(
                re.match(
                    r"^(?:test_|do_[A-Z]|__.*__|_?on_|on[A-Z]|_(?:ready|process|physics_process)$)",
                    s.leaf,
                )
            )

    def dead(self, mentions: Counter[str]) -> list[dict]:
        """One declaration, no uses, including indirect and selected cross-file uses."""
        referenced = set()
        for s in [self.module, *self.symbols]:
            referenced.update(s.calls | s.references)
        return [
            {"name": s.name, "line": s.start}
            for s in self.symbols
            if s.private
            and not (s.callback or s.exported or s.name in referenced)
            and mentions[s.leaf] == 1
        ]


def qualify(scope: str, name: str) -> str:
    return f"{scope}.{name}" if scope else name

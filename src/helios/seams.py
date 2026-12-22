"""Deterministic weighted graph and extraction cuts. No inference from source order."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations, pairwise

from .model import Analysis, Symbol

MIN_LINES = 40
MAX_LINES = 300


@dataclass
class Unit:
    """A definition moves with its nested definitions, including captured reads."""

    root: Symbol
    names: set[str]
    calls: set[str]
    references: set[str]
    reads: set[str]
    writes: set[str]
    selectors: set[str]
    resources: set[str]

    @property
    def lines(self):
        return self.root.end - self.root.start + 1


def _units(symbols):
    children = defaultdict(list)
    names = {s.name for s in symbols}
    for s in symbols:
        scope = s.scope
        while scope and scope not in names:
            scope = scope.rpartition(".")[0]
        children[scope].append(s)

    def fold(s):
        unit = Unit(
            s,
            {s.name},
            set(s.calls),
            set(s.references),
            set(s.reads),
            set(s.writes),
            set(s.selectors),
            set(s.resources),
        )
        for child in children[s.name]:
            if not (s.start <= child.start <= child.end <= s.end):
                continue
            part = fold(child)
            unit.names.update(part.names)
            unit.calls.update(part.calls)
            unit.references.update(part.references)
            for attr in ("reads", "writes"):
                for state in getattr(part, attr):
                    if state.split(".")[0] in s.bindings:
                        continue
                    if s.kind == "class" and state.startswith(("this.", "self.", "cls.")):
                        continue
                    getattr(unit, attr).add(state)
            unit.selectors.update(part.selectors)
            unit.resources.update(part.resources)
        return unit

    counts = Counter(s.name for s in symbols)
    return {s.name: fold(s) for s in symbols if counts[s.name] == 1}


def _edges(units, analysis):
    """Only siblings can be extracted together. Discount ubiquitous state."""
    features = defaultdict(list)
    pairs = defaultdict(int)
    for name, u in units.items():
        for kind, values in [("state", u.reads | u.writes), ("selector", u.selectors)]:
            for value in values:
                if kind == "state" and (
                    value in analysis.imports
                    or (
                        value.startswith(("window.", "document.", "globalThis.", "localStorage."))
                        and not value.startswith(("window._", "globalThis._"))
                    )
                    or (analysis.language == "gdscript" and value not in analysis.globals)
                ):
                    continue
                features[u.root.scope, kind, value].append(name)
        for target in u.calls | u.references:
            if target in units and target != name and units[target].root.scope == u.root.scope:
                pairs[tuple(sorted((name, target)))] += 12 if target in u.calls else 6
    for (_, kind, _), names in features.items():
        if len(names) > 32:
            continue
        weight = (18 if kind == "selector" else 10) // len(names)
        if weight:
            for a, b in combinations(sorted(names), 2):
                pairs[a, b] += weight
    for (a, b), weight in sorted(pairs.items(), key=lambda item: (-item[1], item[0])):
        left, right = units[a], units[b]
        yield {
            "source": a,
            "target": b,
            "weight": weight,
            "state": sorted((left.reads | left.writes) & (right.reads | right.writes)),
            "selectors": sorted(left.selectors & right.selectors),
        }


def _whole_lines(units, symbols):
    """A JS cut must own every declaration and closing brace on its boundary lines."""
    endpoints = defaultdict(set)
    for s in symbols:
        endpoints[s.start].add(s.name)
        endpoints[s.end].add(s.name)
    return {
        name: u
        for name, u in units.items()
        if endpoints[u.root.start] <= u.names and endpoints[u.root.end] <= u.names
    }


def _clusters(units, edges):
    """Maximum-weight forest with a line cap. Keep intermediate cuts as candidates."""
    groups = {}
    for name, u in units.items():
        if u.lines <= MAX_LINES and not u.root.callback:
            groups[name] = frozenset([name])
            if u.lines >= MIN_LINES:
                yield groups[name]
    # Also test a caller with its own callees before unrelated high-degree
    # shared resources can attach either end to a larger component.
    for name in groups:
        u = units[name]
        direct = {
            n for n in u.calls if n in groups and n != name and units[n].root.scope == u.root.scope
        }
        for subset in [*({n} for n in sorted(direct)), direct]:
            group = frozenset({name} | subset)
            if len(group) > 1 and MIN_LINES <= sum(units[n].lines for n in group) <= MAX_LINES:
                spans = sorted((units[n].root.start, units[n].root.end) for n in group)
                if all(x[1] < y[0] for x, y in pairwise(spans)):
                    yield group
    for edge in edges:
        a, b = edge["source"], edge["target"]
        if a not in groups or b not in groups or groups[a] == groups[b]:
            continue
        group = groups[a] | groups[b]
        size = sum(units[n].lines for n in group)
        if size > MAX_LINES:
            continue
        spans = sorted((units[n].root.start, units[n].root.end) for n in group)
        if any(x[1] >= y[0] for x, y in pairwise(spans)):
            continue
        for name in group:
            groups[name] = group
        if size >= MIN_LINES:
            yield group


def _cut(group, units, weights, incoming, offsets):
    chosen = sorted((units[n] for n in group), key=lambda u: (u.root.start, u.root.name))
    moved = set().union(*(u.names for u in chosen))
    calls = set().union(*(u.calls for u in chosen)) - moved
    references = set().union(*(u.references for u in chosen)) - moved
    reads = set().union(*(u.reads for u in chosen))
    writes = set().union(*(u.writes for u in chosen))
    selectors = set().union(*(u.selectors for u in chosen))
    resources = set().union(*(u.resources for u in chosen))
    callers = sorted((source, name) for name in moved for source in incoming[name] - moved)
    exports = sorted(u.root.name for u in chosen if u.root.exported)
    boundary = (
        len(reads | writes | calls | references)
        + len({src for src, _ in callers})
        + len(selectors)
        + len(resources)
        + len(exports)
    )
    members = [{"name": u.root.name, "start": u.root.start, "end": u.root.end} for u in chosen]
    lines = sum(u.lines for u in chosen)
    size = sum(offsets[u.root.end] - offsets[u.root.start - 1] for u in chosen)
    # A singleton is one intact unit. Multi-unit cuts earn credit for edge density.
    weight = sum(weights.get(tuple(sorted(pair)), 0) for pair in combinations(group, 2))
    cohesion = min(42, 3 * weight // max(1, len(group) - 1))
    score = (
        100
        + cohesion
        + min(lines, 160) // 8
        - 6 * boundary
        - 3 * len(writes)
        - 2 * (len(group) - 1)
    )
    return {
        "members": members,
        "lines": lines,
        "bytes": size,
        "score": score,
        "cohesion": cohesion,
        "boundary_count": boundary,
        "exports": exports,
        "dependencies": {
            "calls": sorted(calls),
            "references": sorted(references),
            "reads": sorted(reads),
            "writes": sorted(writes),
            "selectors": sorted(selectors),
            "resources": sorted(resources),
            "incoming": [{"from": src, "to": dest} for src, dest in callers],
        },
    }


def ranked(analysis: Analysis, raw: bytes):
    offsets = [0]
    for line in raw.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    units = _units(analysis.symbols)
    edges = list(_edges(units, analysis))
    weights = {(e["source"], e["target"]): e["weight"] for e in edges}
    incoming = defaultdict(set)
    for s in [analysis.module, *analysis.symbols]:
        for name in s.calls | s.references:
            incoming[name].add(s.name)
    # Indentation-based classes can safely end on the last line of their last method.
    if analysis.language == "javascript":
        units = _whole_lines(units, analysis.symbols)
    seams = [
        _cut(group, units, weights, incoming, offsets)
        for group in dict.fromkeys(_clusters(units, edges))
    ]
    seams.sort(
        key=lambda c: (
            -c["score"],
            c["boundary_count"],
            -c["lines"],
            c["members"][0]["start"],
            c["members"][0]["name"],
        )
    )
    return edges, seams

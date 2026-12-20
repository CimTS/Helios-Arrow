"""Build bounded, declarative proposals, with no factory dependencies at runtime."""

import hashlib
import json
import re
from pathlib import PurePosixPath

from .wiring import CAP

# Restrict the dynamic alphabet, then screen complete public fields and backlog text.
# These checks are exercised against both upstream consumers by the integration tests.
UNSAFE = re.compile(
    r"(?i)@|\\|(?<!\w)/|/\s|\.ts\.net\b|\b(?:\d{1,3}\.){3}\d{1,3}\b"
    r"|(?<![\w/])(?:home|users|root|etc|srv|var|tmp|opt|usr)\s*/"
    r"|\bbearer\s+\S+|\b(?:AKIA|ASIA)[a-z0-9]{16}"
    r"|\beyJ[\w-]+\.[\w-]+\.[\w-]+|\b(?:sk-|gsk_|gh[pousr]_|github_pat_|xai-)[\w-]+"
    r"|(?<!\w)(?:\w*(?:password|passwd|passphrase|secret|token|api[_ -]?key)|\w+[_-]key)"
    r"""["']?\s*(?:[:=]|\bis\b)\s*\S"""
    r"|(?<!\S)[\w.+-]+\s+at\s+[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b"
)
ATOM = re.compile(r"[a-zA-Z0-9_.$#/+-]+")
MAX_BACKLOG = 256 * 1024
MAX_COUNT = 150


def safe(value):
    return bool(ATOM.fullmatch(value)) and not UNSAFE.search(value)


def budget(row):
    size = row["bytes"]
    extra = sum(f["bytes"] for f in row["wiring"]["files"])
    return {
        "target_file_bytes": size,
        "wiring_bytes": extra,
        "total_bytes": size + extra,
        "limit_bytes": CAP,
        "fits": size + extra <= CAP,
    }


def preload_text(row):
    cost = row["preload"]
    paths = ", ".join(f"{w['path']} ({w['bytes']})" for w in row["wiring"]["files"])
    return (
        f"Preload {cost['target_file_bytes']} target bytes + {cost['wiring_bytes']} wiring bytes"
        f" = {cost['total_bytes']} bytes of {CAP}."
        + (f" Wiring files include {paths}." if paths else "")
    )


def members_text(seam):
    return ", ".join(f"{m['name']} (L{m['start']}-{m['end']})" for m in seam["members"])


def dependencies(seam, *, public=False):
    deps = seam["dependencies"]
    parts = []
    for key, verb in [
        ("calls", "Keep calls to"),
        ("references", "Retain references to"),
        ("reads", "Pass or share"),
        ("writes", "Preserve writes to"),
    ]:
        if deps[key]:
            parts.append(f"{verb} {', '.join(deps[key])}.")
    if seam["exports"]:
        parts.append(f"Retain exports {', '.join(seam['exports'])}.")
    if deps["incoming"]:
        if public:
            names = sorted({d["from"] for d in deps["incoming"]})
            callers = ", ".join("module scope" if n == "<module>" else n for n in names)
        else:
            callers = ", ".join(f"{d['from']} → {d['to']}" for d in deps["incoming"])
        parts.append(f"Keep callers working ({callers}).")
    if deps["resources"]:
        names = str(len(deps["resources"])) if public else ", ".join(deps["resources"])
        parts.append(f"Preserve resource paths ({names}).")
    if deps["selectors"]:
        # Literal DOM and node strings belong in the local audit only.
        names = str(len(deps["selectors"])) if public else ", ".join(deps["selectors"])
        parts.append(f"Preserve selectors ({names}).")
    return " ".join(parts)


def _render(project, row, seam):
    path = row["path"]
    names = [m["name"] for m in seam["members"]]
    atoms = [path, project, *names, *(f["path"] for f in row["wiring"]["files"])]
    for key, values in seam["dependencies"].items():
        if key == "incoming":
            atoms.extend(d["from"] for d in values if d["from"] != "<module>")
        elif key not in {"selectors", "resources"}:
            atoms.extend(values)
    if not all(safe(a) for a in atoms):
        return None
    identity = json.dumps([project, path, names], separators=(",", ":")).encode()
    key = "split-" + hashlib.sha256(identity).hexdigest()[:16]
    source = PurePosixPath(path)
    lead = names[0]
    more = ""
    if len(names) == 2:
        more = f" and {names[1]}"
    elif len(names) > 2:
        more = f" and {len(names) - 1} related definitions"
    title = f"Extract {lead}{more} from {source.name}"
    if len(title) > 120:
        title = f"Extract one {row['language']} group at line {seam['members'][0]['start']}"
    goal = " ".join(
        filter(
            None,
            [
                f"Extract only {members_text(seam)} from {path} into one new sibling module"
                f" ({seam['lines']} lines, {seam['bytes']} source bytes).",
                "Keep public names and behavior stable. Leave unrelated code in place.",
                dependencies(seam, public=True),
                *row["wiring"]["notes"],
                preload_text(row),
            ],
        )
    )
    verify = " ".join(
        [
            f"Add or run focused regression checks for {lead} through existing callers.",
            *row["wiring"]["verify"],
            "Run the project test suite. Confirm the original file shrinks and the new module stays within 300 lines.",
        ]
    )
    content = (
        f"### {key} | {title}\n- Status: ready\n- Depends on: none\n"
        f"- Goal: {goal}\n- Verify: {verify}\n"
    )
    body = {"project": project, "text": f"{title}\n{goal}\nAcceptance criteria: {verify}"}
    if (
        len(goal) > 2400
        or len(verify) > 2400
        or len(json.dumps(body, separators=(",", ":")).encode()) > 4096
        or UNSAFE.search(content)
        or not content.isascii()
    ):
        return None
    return key, content


def propose(audit):
    """One actionable cut per source snapshot. Alternatives stay in the audit."""
    candidates = []
    for row in audit["files"]:
        if not row["oversized"]:
            continue
        if not row["preload"]["fits"]:
            row["withheld"] = "Over the full-file preload limit"
            continue
        row["withheld"] = "No qualifying connected group or intact definition"
        for i, seam in enumerate(row["seams"]):
            if seam["score"] <= 0:
                if i == 0:
                    row["withheld"] = "High boundary coupling"
                break
            if result := _render(audit["project"], row, seam):
                key, content = result
                candidates.append((-seam["score"], row["path"], key, content, i, row))
                row["withheld"] = "Outside the card count or backlog size limit"
                break
            row["withheld"] = "Unsafe public text or oversized card fields"
    backlog = f"# Proposed splits for {audit['project']}\n"
    cards = audit["cards"] = []
    ids = set()
    for _, path, key, content, i, row in sorted(candidates):
        if len(cards) >= min(audit["top"], MAX_COUNT):
            break
        if key in ids or len(backlog) + 1 + len(content) > MAX_BACKLOG:
            continue
        ids.add(key)
        backlog += "\n" + content
        row.pop("withheld")
        row["card_id"] = key
        cards.append({"id": key, "path": path, "seam_rank": i + 1, **row["preload"]})
    return backlog if cards else ""

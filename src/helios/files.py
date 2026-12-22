"""Source selection and the sole output boundary. No Git or target imports."""

import os
import secrets
import stat
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path


def visible(path: str) -> str:
    """Return a UTF-8 path for reports, escaping surrogate-escaped bytes."""
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return path.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
    return path


FORBIDDEN = {"kidsminecraft-serv", "pi-kids", ".factory", ".git"}
EXCLUDE = {
    "addons",
    "vendor",
    "third_party",
    "node_modules",
    "build",
    "dist",
    "target",
    "__pycache__",
    "generated",
    "coverage",
    "venv",
}
SOURCES = {".js", ".mjs", ".py", ".gd"}
WIRING = {"index.html", "sw.js", "version.js", "dashboard_ui.py", "surface_baseline.json"}


def checked(path: Path) -> Path:
    """Reject links before following any component, including a linked project root."""
    path = path.absolute()
    # POSIX allows a double leading slash. Treat it as the same root on Linux.
    current = Path("/")
    for part in path.parts[1:]:
        if part.casefold() in FORBIDDEN:
            raise ValueError("excluded repository or control directory")
        if part == "..":
            current = current.parent
            continue
        current /= part
        if current.is_symlink():
            raise ValueError("linked paths are not supported")
    return current


def target(path: Path):
    root = checked(path)
    if not root.is_dir():
        raise ValueError("target must be an existing directory")
    return root


def matches(path: str, pattern: str) -> bool:
    """Match whole components, including zero directories for a recursive glob."""
    parts = path.split("/")
    glob = pattern.removeprefix("./").split("/")

    @cache
    def match(i, j):
        if j == len(glob):
            return i == len(parts)
        if glob[j] == "**":
            return match(i, j + 1) or (i < len(parts) and match(i + 1, j))
        return i < len(parts) and fnmatchcase(parts[i], glob[j]) and match(i + 1, j + 1)

    return match(0, 0)


def inventory(root: Path, only: str):
    sources = []
    wiring = {}
    errors = []
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            entries = list(directory.iterdir())
        except OSError as exc:
            rel = "." if directory == root else directory.relative_to(root).as_posix()
            errors.append({"path": visible(rel), "error": type(exc).__name__, "line": None})
            continue
        for path in entries:
            if (
                path.name.casefold() in FORBIDDEN
                or path.name.startswith(".")
                or path.name.casefold() in EXCLUDE
            ):
                continue
            if path.is_symlink():
                continue
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                rel = path.relative_to(root).as_posix()
                shown = visible(rel)
                if shown != rel:
                    if path.suffix in SOURCES and matches(shown, only):
                        errors.append({"path": shown, "error": "UnicodeEncodeError", "line": None})
                    continue
                if path.suffix in SOURCES and matches(rel, only):
                    sources.append(rel)
                if path.name in WIRING:
                    wiring[rel] = path
    return sorted(sources), wiring, errors


def read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular file")
        return f.read()


def output_dir(root: Path, requested: Path | None):
    out = checked(requested or Path("/tmp", "helios-" + secrets.token_hex(6)))
    # A user may point scan at a subtree of a larger worktree.
    boundary = next((p for p in [root, *root.parents] if (p / ".git").exists()), root)
    if out.is_relative_to(boundary) or any(
        p.exists() and p.samefile(boundary) for p in (out, *out.parents)
    ):
        raise ValueError("output would modify the target repository")
    return out


def publish(out: Path, artifacts: dict[str, str]):
    """Open each directory without following links. Never truncate an existing inode."""
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(out.anchor, flags)
    try:
        for part in out.parts[1:]:
            try:
                os.mkdir(part, mode=0o755, dir_fd=fd)
            except FileExistsError:
                pass
            new = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = new
        modes = {}
        mask = os.umask(0)
        os.umask(mask)
        created = 0o666 & ~mask
        for name in artifacts:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                modes[name] = created
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("output files must be regular unlinked files")
            modes[name] = stat.S_IMODE(info.st_mode)
        for name, body in artifacts.items():
            tmp = ".helios-" + secrets.token_hex(12)
            raw = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, modes[name], dir_fd=fd)
            try:
                os.fchmod(raw, modes[name])
                with os.fdopen(raw, "wb") as f:
                    f.write(body.encode("utf-8"))
                os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(tmp, dir_fd=fd)
                except FileNotFoundError:
                    pass
    finally:
        os.close(fd)

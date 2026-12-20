"""The helios command line."""

import argparse
from pathlib import Path

from . import files
from .scan import artifacts, scan


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="helios", description="Read-only static extraction audits"
    )
    commands = parser.add_subparsers(required=True)
    cmd = commands.add_parser("scan", help="analyze a local source tree without running it")
    cmd.add_argument("repo", type=Path)
    cmd.add_argument("--out", type=Path, help="external directory, default a new directory in /tmp")
    cmd.add_argument("--max-lines", type=int, default=300)
    cmd.add_argument("--preload-warn-kb", type=int, default=40)
    cmd.add_argument("--project", help="public factory project id")
    cmd.add_argument("--only", default="**", help="quoted repository-relative glob")
    cmd.add_argument("--top", type=int, default=10, help="maximum cards and alternatives per file")
    args = vars(parser.parse_args(argv))
    try:
        root = files.target(args.pop("repo"))
        out = files.output_dir(root, args.pop("out"))
        audit, backlog = scan(root, **args)
        files.publish(out, artifacts(audit, backlog))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(
        f"{len(audit['files'])} files, {len(audit['cards'])} cards, {len(audit['errors'])} errors. Output in {out}"
    )
    return 1 if audit["errors"] else 0

"""slopguard command-line interface.

Exit codes:
  0 — scan clean (no suspects)
  1 — suspects found (UNKNOWN_ONLINE or TYPOSQUAT_SUSPECT)
  2 — usage error (bad arguments, nonexistent path)
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .core import render_text, scan


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slopguard",
        description=(
            "Detect AI-hallucinated Python package imports before they are "
            "installed. Verdicts are heuristics — always labelled 'suspect', "
            "never 'malicious'."
        ),
    )
    parser.add_argument("path", help="file or directory to scan")
    parser.add_argument("--offline", action="store_true",
                        help="skip PyPI queries; only local/stdlib checks run")
    parser.add_argument("--json", action="store_true", dest="json_output",
                        help="emit JSON report instead of text")
    parser.add_argument("--report", metavar="FILE",
                        help="also write the JSON report to FILE")
    parser.add_argument("--exclude", action="append", default=[],
                        metavar="DIR", help="exclude a directory name (repeatable)")
    parser.add_argument("--no-manifests", action="store_true",
                        dest="no_manifests",
                        help="do not read requirements*.txt / pyproject.toml / "
                             "poetry.lock; check every import against PyPI")
    parser.add_argument("--version", action="version",
                        version=f"slopguard {__version__}")
    return parser


def main(argv=None) -> int:
    import json
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.path:
        parser.print_usage(sys.stderr)
        return 2
    try:
        report = scan(args.path, offline=args.offline, exclude=args.exclude,
                      check_manifests=not args.no_manifests)
    except (NotADirectoryError, FileNotFoundError):
        print(f"slopguard: error: path not found: {args.path}", file=sys.stderr)
        return 2
    if args.json_output:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render_text(report))
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, sort_keys=True)
    return 1 if report["suspects"] else 0


if __name__ == "__main__":
    sys.exit(main())

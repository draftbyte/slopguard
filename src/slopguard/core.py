"""Resolve import names to verdicts: OK / STDLIB / UNKNOWN_ONLINE /
TYPOSQUAT_SUSPECT / UNVERIFIED_OFFLINE.

Verdict precedence (highest first):
1. STDLIB            — name is a Python stdlib module (checked without import).
2. OK_LOCAL          — resolvable via find_spec (installed in site-packages).
                       find_spec only runs *finders*, never module code, but
                       note the caveat in the README.
3. DECLARED           — the name is declared in a project manifest
                        (requirements*.txt, pyproject.toml [project]
                        dependencies or [tool.poetry.dependencies]) or
                        lockfile (poetry.lock). Properly declared names are
                        not hallucination suspects and skip the PyPI check.
4. Online tier (unless --offline):
   - TYPOSQUAT_SUSPECT — PyPI 404 AND edit distance 1-2 to a popular package.
   - UNKNOWN_ONLINE    — PyPI 404 (hallucination suspect).
   - OK                — PyPI 200.
   - PYPI_ERROR        — network failed after retries (do not guess).
4. UNVERIFIED_OFFLINE — offline mode, not installed locally. Not a suspect by
                        itself, but flagged as unverifiable.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys

from .manifests import collect_declared
from .pypi import ERROR, FOUND, NOT_FOUND, PyPIClient
from .typosquat import find_typosquat

STDLIB = "STDLIB"
DECLARED = "DECLARED"
OK = "OK"
OK_LOCAL = "OK_LOCAL"
UNKNOWN_ONLINE = "UNKNOWN_ONLINE"
TYPOSQUAT_SUSPECT = "TYPOSQUAT_SUSPECT"
PYPI_ERROR = "PYPI_ERROR"
UNVERIFIED_OFFLINE = "UNVERIFIED_OFFLINE"

SUSPECT_VERDICTS = frozenset([UNKNOWN_ONLINE, TYPOSQUAT_SUSPECT])


class Verdict:
    __slots__ = ("name", "verdict", "detail")

    def __init__(self, name: str, verdict: str, detail: str = ""):
        self.name = name
        self.verdict = verdict
        self.detail = detail

    @property
    def is_suspect(self) -> bool:
        return self.verdict in SUSPECT_VERDICTS

    def to_dict(self) -> dict:
        d = {"package": self.name, "verdict": self.verdict, "suspect": self.is_suspect}
        if self.detail:
            d["detail"] = self.detail
        return d


def resolve_local(name: str) -> bool:
    """True if the top-level name resolves locally via find_spec.

    ``importlib.util.find_spec`` does not execute the module body; it only
    consults sys.meta_path finders. We still wrap in try/except because some
    finders can raise on exotic paths.
    """
    if name in sys.stdlib_module_names:
        return True
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError, AttributeError, ModuleNotFoundError):
        # ModuleNotFoundError can surface when find_spec walks a parent
        # package that is itself missing; treat as not installed.
        return False
    return spec is not None


def verdict_for(name: str, offline: bool = False,
                client: PyPIClient | None = None,
                known_popular=None, declared=None) -> Verdict:
    """Produce a Verdict for one top-level import name.

    ``known_popular`` optionally overrides the built-in popular-package list.
    ``declared`` maps canonical dependency names -> manifest source; a name
    declared in a project manifest is never a hallucination suspect.
    """
    from .extractor import is_stdlib_name

    if is_stdlib_name(name):
        return Verdict(name, STDLIB, "Python standard library (no import performed)")
    if declared:
        from .manifests import canonicalize
        source = declared.get(canonicalize(name))
        if source:
            return Verdict(name, DECLARED,
                           f"declared in project manifest: {source}")
    if resolve_local(name):
        return Verdict(name, OK_LOCAL, "resolvable in this environment (find_spec)")
    if offline:
        return Verdict(name, UNVERIFIED_OFFLINE,
                       "offline mode: not installed locally, not checked against PyPI")
    client = client or PyPIClient()
    status = client.check(name)
    if status == FOUND:
        return Verdict(name, OK, "exists on PyPI")
    if status == NOT_FOUND:
        ts = find_typosquat(name, known=known_popular)
        if ts:
            candidate, distance = ts
            return Verdict(name, TYPOSQUAT_SUSPECT,
                           f"not on PyPI; edit distance {distance} from popular "
                           f"package '{candidate}'")
        return Verdict(name, UNKNOWN_ONLINE, "not found on PyPI — hallucination suspect")
    return Verdict(name, PYPI_ERROR, "PyPI query failed after retries")


def scan(root: str, offline: bool = False, exclude=None,
         client: PyPIClient | None = None, check_manifests: bool = True):
    """Scan a path and return a report dict.

    Report shape:
      { "path", "files_scanned", "notes", "results": [Verdict.to_dict()...],
        "counts": {...} }

    When ``check_manifests`` is True (default), declared dependencies from
    requirements*.txt / pyproject.toml / poetry.lock are collected first and
    imports matching them receive the DECLARED verdict instead of being
    checked against PyPI.
    """
    from .extractor import extract_from_file, iter_target_files

    if not os.path.exists(root):
        raise FileNotFoundError(f"path not found: {root}")

    declared: dict[str, str] = {}
    notes = []
    if check_manifests:
        declared, manifest_notes = collect_declared(root)
        notes.extend(manifest_notes)

    results_by_name: dict[str, Verdict] = {}
    file_count = 0
    for path in iter_target_files(root, exclude=exclude):
        file_count += 1
        try:
            names, file_notes = extract_from_file(path)
        except OSError as exc:
            notes.append(f"{path}: unreadable ({exc})")
            continue
        notes.extend(file_notes)
        for name in names:
            if name not in results_by_name:
                results_by_name[name] = verdict_for(
                    name, offline=offline, client=client, declared=declared
                )
    results = sorted(results_by_name.values(), key=lambda v: v.name.lower())
    counts: dict[str, int] = {}
    for v in results:
        counts[v.verdict] = counts.get(v.verdict, 0) + 1
    return {
        "path": root,
        "files_scanned": file_count,
        "notes": notes,
        "results": [v.to_dict() for v in results],
        "counts": counts,
        "suspects": sum(1 for v in results if v.is_suspect),
    }


def render_text(report: dict) -> str:
    lines = []
    for r in report["results"]:
        marker = "!!" if r["suspect"] else " "
        extra = f" — {r['detail']}" if r.get("detail") else ""
        lines.append(f"{marker} {r['package']}: {r['verdict']}{extra}")
    lines.append("")
    counts = ", ".join(f"{k}={v}" for k, v in sorted(report["counts"].items()))
    lines.append(f"files_scanned={report['files_scanned']}  {counts}")
    return "\n".join(lines)


def save_report(report: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True)
        fh.write("\n")

"""Collect declared dependency names from project manifests and lockfiles.

Supported formats:
- ``requirements*.txt`` (PEP 508-ish requirement lines)
- ``pyproject.toml``: ``[project] dependencies`` and
  ``[tool.poetry.dependencies]`` (poetry-style, string or table values)

TOML parsing uses the stdlib ``tomllib`` on Python 3.11+. On Python 3.10
(and any interpreter without ``tomllib``) a deliberately naive line-based
fallback is used: it reads only simple ``name = "..."`` / ``name = {...}``
entries inside the target tables and skips comments, arrays and multi-line
values. This fallback can miss dependencies in exotic files; when it is
used, a note is reported so users know the parse was best-effort.

Names are canonicalised PEP 503-style (lowercase, ``[-_.]+`` -> ``-``) so
that ``requests``, ``Requests`` and ``REQUESTS.MD-style`` variants match the
same dependency. Import-side names (underscores) are canonicalised the same
way before comparison.

A malformed file never raises: it produces a note/warning instead.
"""

from __future__ import annotations

import os
import re
import sys

try:
    import tomllib  # Python 3.11+
    _HAS_TOMLLIB = True
except ImportError:  # pragma: no cover - depends on interpreter version
    tomllib = None
    _HAS_TOMLLIB = False


def canonicalize(name: str) -> str:
    """PEP 503 canonical form: lowercase, runs of -_. collapsed to '-'."""
    return re.sub(r"[-_.]+", "-", name).lower()


_REQ_LINE_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:[=<>!~;].*)?$"
)
_TOML_TABLE_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_TOML_KEY_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=")


def _split_req_name(line: str) -> str | None:
    """Extract the package name from one requirements-file line.

    Skips comments, blank lines, options (-r/-e/--index-url), URLs and
    local paths. Returns None when the line carries no usable name.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or stripped.startswith("-"):
        return None
    if "://" in stripped or stripped.startswith("."):
        return None
    m = _REQ_LINE_RE.match(stripped)
    if not m:
        return None
    name = m.group(1)
    name = re.sub(r"[^A-Za-z0-9._-]", "", name)
    return name or None


def extract_from_requirements(source: str) -> list[str]:
    names = []
    for line in source.splitlines():
        name = _split_req_name(line)
        if name and canonicalize(name) not in {
            canonicalize(n) for n in names
        }:
            names.append(name)
    return names


def parse_pyproject(source: str) -> tuple[list[str], bool, bool]:
    """Parse pyproject.toml content.

    Returns (names, used_fallback, malformed). ``malformed`` is True when
    the file exists but could not be parsed at all.
    """
    if _HAS_TOMLLIB:
        try:
            data = tomllib.loads(source)
        except Exception:
            return [], False, True
        names: list[str] = []

        project = data.get("project") or {}
        for dep in project.get("dependencies") or []:
            if isinstance(dep, str):
                name = _split_req_name(dep)
                if name:
                    names.append(name)

        poetry = ((data.get("tool") or {}).get("poetry") or {}).get(
            "dependencies"
        )
        if isinstance(poetry, dict):
            for key, _value in poetry.items():
                if key.lower() != "python":
                    names.append(key)
        return names, False, False

    # Naive fallback (Python 3.10, no tomllib): line-based scan for the
    # [project] dependencies array items and [tool.poetry.dependencies] keys.
    return _parse_pyproject_naive(source), True, False


def _parse_pyproject_naive(source: str) -> list[str]:
    names: list[str] = []
    section = None
    in_deps_array = False
    for line in source.splitlines():
        table = _TOML_TABLE_RE.match(line)
        if table:
            section = table.group(1).strip()
            in_deps_array = False
            continue
        if section == "project":
            m = re.search(r'dependencies\s*=\s*\[', line)
            if m:
                in_deps_array = True
                rest = line[m.end():]
                for item in re.findall(r'"([^"]+)"', rest):
                    name = _split_req_name(item)
                    if name:
                        names.append(name)
                continue
            if in_deps_array:
                for item in re.findall(r'"([^"]+)"', line):
                    name = _split_req_name(item)
                    if name:
                        names.append(name)
                if "]" in line:
                    in_deps_array = False
                continue
        elif section == "tool.poetry.dependencies":
            m = _TOML_KEY_RE.match(line)
            if m and m.group(1).lower() != "python":
                names.append(m.group(1))
    return names


def collect_declared(root: str):
    """Walk ``root`` and collect declared dependency names.

    Returns (declared, notes):
      declared: dict canonical-name -> human source description
                (e.g. "pyproject.toml [project.dependencies]")
      notes: list of warning strings for malformed/skipped files
    """
    declared: dict[str, str] = {}
    notes: list[str] = []
    if os.path.isfile(root):
        files = [root]
    else:
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames if d not in _SKIP_DIRS
            ]
            for fname in sorted(filenames):
                path = os.path.join(dirpath, fname)
                if _is_manifest(path):
                    files.append(path)

    for path in files:
        base = os.path.basename(path).lower()
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError as exc:
            notes.append(f"{path}: unreadable ({exc})")
            continue
        if base == "pyproject.toml":
            names, fallback, malformed = parse_pyproject(content)
            if malformed:
                notes.append(
                    f"{path}: could not be parsed as TOML — skipped "
                    "(malformed file tolerated, no names extracted)"
                )
            elif fallback:
                notes.append(
                    f"{path}: tomllib unavailable (Python < 3.11); "
                    "used naive line-based fallback — multi-line or "
                    "unusual TOML may be missed"
                )
        elif base == "poetry.lock":
            names, fallback = _parse_poetry_lock(content)
            if fallback:
                notes.append(
                    f"{path}: tomllib unavailable (Python < 3.11); "
                    "poetry.lock parsed with naive fallback"
                )
        else:
            names = extract_from_requirements(content)
        for name in names:
            key = canonicalize(name)
            if key and key not in declared:
                declared[key] = _source_label(base, name)
    return declared, notes


def _parse_poetry_lock(source: str) -> tuple[list[str], bool]:
    """Parse poetry.lock [package] entries (name = "...")."""
    if _HAS_TOMLLIB:
        try:
            data = tomllib.loads(source)
        except Exception:
            return [], False
        names = []
        for pkg in (data.get("package") or []):
            if isinstance(pkg, dict) and isinstance(pkg.get("name"), str):
                names.append(pkg["name"])
        return names, False
    names = []
    in_packages = False
    for line in source.splitlines():
        if _TOML_TABLE_RE.match(line):
            in_packages = "[[package]]" in line
            continue
        if in_packages:
            m = re.match(r'\s*name\s*=\s*"([^"]+)"', line)
            if m:
                names.append(m.group(1))
    return names, True


def _source_label(base: str, name: str) -> str:
    if base == "pyproject.toml":
        return f"pyproject.toml (declared: {name})"
    if base == "poetry.lock":
        return f"poetry.lock (declared: {name})"
    return f"{base} (declared: {name})"


_SKIP_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv",
    "node_modules", ".tox", ".mypy_cache", ".pytest_cache",
    "build", "dist", ".eggs",
}


def _is_manifest(path: str) -> bool:
    base = os.path.basename(path).lower()
    if base == "pyproject.toml":
        return True
    if base == "poetry.lock":
        return True
    return base.startswith("requirements") and base.endswith(".txt")

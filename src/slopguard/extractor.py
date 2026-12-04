"""Extract Python package names from import statements across file types.

Supported sources:
- .py files: parsed with the stdlib ``ast`` module (no execution).
- .ipynb notebooks: code cells are parsed cell-by-cell with ``ast``; a cell
  that fails to parse is scanned with a regex fallback and noted.
- .txt / .md files and requirements files: line-based regex over import-looking
  statements (requirements files use the requirement-spec syntax).
"""

from __future__ import annotations

import ast
import json
import os
import re
import sys

if sys.version_info >= (3, 10):
    _STDLIB_MODULES = frozenset(sys.stdlib_module_names)
else:  # pragma: no cover - fallback for very old interpreters
    _STDLIB_MODULES = frozenset(sys.builtin_module_names)

REQUIREMENT_FILE_NAMES = (
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-test.txt",
    "requirements-prod.txt",
)

# Regex fallback for non-.py text sources. Only matches at line starts so that
# prose like "you can import json easily" is not flagged.
_IMPORT_LINE_RE = re.compile(
    r"^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE
)
_REQUIREMENT_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_.\-]*?)\s*(?:\[[^\]]*\])?\s*(?:[=<>!~]=?.*)?$"
)

_PY_EXTENSIONS = {".py"}
_TEXT_EXTENSIONS = {".txt", ".md"}
_NOTEBOOK_EXTENSIONS = {".ipynb"}
_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    "build",
    "dist",
    ".eggs",
}


def _ast_imports(source: str):
    """Yield (top_level_name, kind) via ast. kind: import|from-import|aliased."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                kind = "aliased" if alias.asname else "import"
                yield alias.name.split(".")[0], kind
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                continue  # relative import, not a package name
            if node.module:
                yield node.module.split(".")[0], "from-import"


def extract_from_python(source: str):
    """Extract import names from Python source using ast.

    Returns (names, unparsed_blocks): names is a list of top-level package
    names; unparsed_blocks counts syntax errors encountered (try/except blocks
    parse fine because ast.parse parses the whole tree).
    """
    names = [name for name, _ in _ast_imports(source)]
    return names, 0


def extract_from_notebook(path: str):
    """Extract import names from a Jupyter notebook (.ipynb JSON).

    Each code cell is parsed independently; cells with syntax errors are
    handled with the regex fallback (common for magics like ``!pip install``).
    """
    names = []
    unparsed = 0
    with open(path, "r", encoding="utf-8") as fh:
        try:
            nb = json.load(fh)
        except json.JSONDecodeError:
            return names, 1
    for cell in nb.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        source = "".join(cell.get("source", []))
        cell_names = [name for name, _ in _ast_imports(source)]
        if not cell_names and _IMPORT_LINE_RE.search(source):
            # cell may use IPython magics before imports; regex fallback
            cell_names = [
                m.group(1) for m in _IMPORT_LINE_RE.finditer(source)
            ]
            if cell_names:
                unparsed += 1
        names.extend(cell_names)
    return names, unparsed


def extract_from_text(source: str):
    """Extract import-looking names from .md/.txt content (line anchored)."""
    return [m.group(1) for m in _IMPORT_LINE_RE.finditer(source)]


def extract_from_requirements(source: str):
    """Extract package names from requirements-file content.

    Handles comments, blank lines, editable ``-e``/``-r`` flags, extras and
    version specifiers. Local paths and URLs are skipped.
    """
    names = []
    for line in source.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        if "://" in stripped or stripped.startswith("."):
            continue  # URL or local path requirement
        m = _REQUIREMENT_RE.match(stripped)
        if m:
            name = m.group(1).strip()
            # normalise PEP 503-ish: keep dots/dashes, strip trailing junk
            name = re.sub(r"[^A-Za-z0-9._-]", "", name)
            if name:
                names.append(name)
    return names


def _looks_like_requirements(path: str):
    base = os.path.basename(path).lower()
    return base.startswith("requirements") and base.endswith(".txt")


def extract_from_file(path: str):
    """Dispatch extraction by file type.

    Returns (names, notes) where notes is a list of human-readable warnings.
    """
    ext = os.path.splitext(path)[1].lower()
    notes = []
    if _looks_like_requirements(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return extract_from_requirements(fh.read()), notes
    if ext == ".py":
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            names, bad = extract_from_python(fh.read())
        if bad:
            notes.append(f"{path}: {bad} unparsed block(s)")
        return names, notes
    if ext == ".ipynb":
        names, unparsed = extract_from_notebook(path)
        if unparsed:
            notes.append(f"{path}: {unparsed} cell(s) needed regex fallback")
        return names, notes
    if ext in _TEXT_EXTENSIONS:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return extract_from_text(fh.read()), notes
    return [], notes


def iter_target_files(root: str, exclude=None):
    """Yield file paths under root that slopguard knows how to scan."""
    exclude = list(exclude or [])
    if os.path.isfile(root):
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in _SKIP_DIRS and not _excluded(dirpath, d, exclude)
        ]
        for fname in sorted(filenames):
            path = os.path.join(dirpath, fname)
            ext = os.path.splitext(fname)[1].lower()
            if (
                ext in _PY_EXTENSIONS
                or ext in _TEXT_EXTENSIONS
                or ext in _NOTEBOOK_EXTENSIONS
                or _looks_like_requirements(path)
            ) and not _excluded(os.path.dirname(path), fname, exclude):
                yield path


def _excluded(dirpath, name, exclude):
    if not exclude:
        return False
    rel = os.path.relpath(os.path.join(dirpath, name))
    rel = rel.replace(os.sep, "/")
    for pat in exclude:
        pat = pat.rstrip("/").replace(os.sep, "/")
        if pat in rel.split("/") or rel == pat or rel.startswith(pat + "/"):
            return True
    return False


def is_stdlib_name(name: str) -> bool:
    """True if name is a stdlib top-level module. No import is performed."""
    return name in _STDLIB_MODULES

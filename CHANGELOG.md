# Changelog

## 0.2.0 — 2026-12-04

### Manifest & lockfile awareness (fewer false positives)

- New `slopguard/manifests.py`: collects declared dependency names from
  `requirements*.txt`, `pyproject.toml` (`[project] dependencies` and
  poetry-style `[tool.poetry.dependencies]`) and `poetry.lock`
  (`[[package]]` entries)
- TOML parsing via stdlib `tomllib` (Python 3.11+); on Python 3.10 a naive
  line-based fallback is used and a note is emitted (documented limitation)
- New `DECLARED` verdict: an import that matches a declared dependency is
  never a hallucination suspect and is never sent to PyPI (skips network)
- Names matched PEP 503-style (case-insensitive, `[-_.]` collapsed), so
  `import weird_pkg_name` matches a declared `weird-pkg-name`
- Empty and malformed manifests are tolerated with a warning note, never a
  crash
- New CLI flag `--no-manifests` restores strict per-import PyPI checking
- Positioning vs pip-audit documented in README: slopguard checks whether
  names exist *before install* (typosquatting / hallucinated imports);
  pip-audit audits *known installed* packages for CVEs. Combined CI snippet
  added at `docs/github-actions-slopguard-pip-audit.yml`
- Test suite extended 59 → 87 (manifest parsing for all formats, false-positive
  regression: declared import must pass, edge cases: empty/malformed tolerated
  with warning)

## 0.1.0 — 2026-12-04

Initial release.

- Import extraction from `.py` (ast), `.ipynb` (code cells), `.md`/`.txt`
  (line-anchored regex) and `requirements*.txt`
- Stdlib detection via `sys.stdlib_module_names` — no module import performed
- Local resolution via `importlib.util.find_spec` (finders only)
- Online tier: PyPI JSON API with timeout, bounded retry, in-memory + disk
  cache; `--offline` mode skips all network access
- Verdicts: STDLIB / OK_LOCAL / OK / UNKNOWN_ONLINE / TYPOSQUAT_SUSPECT /
  UNVERIFIED_OFFLINE / PYPI_ERROR — suspects are labelled 'suspect', never
  'malicious'
- Typosquat heuristic: Levenshtein distance 1–2 against a built-in top-~100
  popular-package list (coverage documented as a limitation)
- CLI: exit codes 0/1/2, `--json`, `--report`, `--exclude`, `--offline`
- 58 unit tests (extraction, no-side-effect guarantees, mocked PyPI 200/404/
  timeout/retry, typosquat distance, verdict precedence, exit codes, JSON)

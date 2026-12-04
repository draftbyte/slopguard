# Changelog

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

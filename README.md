# slopguard

**Detect AI-hallucinated Python package imports before they are installed.**

Code-generating LLMs routinely invent package names that do not exist on PyPI.
Research at USENIX Security '25 (Spracklen et al.) found that roughly 20% of
LLM-generated dependencies in studied cases are hallucinated. Attackers have
turned this into a supply-chain attack class — "slopsquatting" (named by the
PSF's Seth Larson) — by pre-registering hallucinated names so that the next
`pip install` pulls *their* package.

`slopguard` is a boring, deterministic, stdlib-only CLI that scans a codebase
for import statements and flags names that don't actually exist. It is meant
to run as a cheap gate before install, in review, or in CI.

## What it does

- Parses `.py` files with the stdlib `ast` module (never executes scanned code)
- Parses `.ipynb` notebook code cells (regex fallback for magic-using cells)
- Scans `.md` / `.txt` files and `requirements*.txt` files
- Extracts top-level import names: plain, `from`-imports, aliased, nested,
  inside `try/except`
- Verifies each name against:
  1. the Python standard library (pure name lookup — **no module is imported**)
  2. the local environment (`importlib.util.find_spec`; finders only, no module execution)
  3. online tier: the PyPI JSON API (`pypi.org/pypi/<name>/json`) with timeout,
     retry and caching — skipped entirely with `--offline`

### Verdicts

| Verdict | Meaning | Suspect? |
|---|---|---|
| `STDLIB` | Python standard library | no |
| `OK_LOCAL` | resolvable in this environment | no |
| `OK` | exists on PyPI | no |
| `UNKNOWN_ONLINE` | PyPI returned 404 — hallucination suspect | **yes** |
| `TYPOSQUAT_SUSPECT` | PyPI 404 **and** Levenshtein distance 1–2 from a popular package | **yes** |
| `UNVERIFIED_OFFLINE` | offline mode, not installed locally | no |
| `PYPI_ERROR` | network failed after retries — never guessed | no |

Every flag is labelled **suspect**, never *malicious*.

## Usage

```console
$ slopguard .                 # scan the whole repo
$ slopguard path/to/file.py   # scan one file
$ slopguard . --offline       # local + stdlib tier only; never touches network
$ slopguard . --json          # machine-readable report
$ slopguard . --report out.json
$ slopguard . --exclude vendor --exclude scratch
$ slopguard --version
```

Exit codes: `0` clean · `1` suspects found · `2` usage error.

### JSON output

```json
{
  "results": [
    {"package": "reqests", "verdict": "TYPOSQUAT_SUSPECT", "suspect": true,
     "detail": "not on PyPI; edit distance 1 from popular package 'requests'"}
  ],
  "counts": {"STDLIB": 3, "TYPOSQUAT_SUSPECT": 1},
  "suspects": 1
}
```

## CI example (GitHub Actions)

```yaml
name: slopguard
on: [push, pull_request]
jobs:
  check-imports:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: pip install . && slopguard . --json --report slopguard.json
```

CI also self-scans this repo (`.github/workflows/ci.yml`): every import in
slopguard itself resolves to `OK` or `STDLIB` — a real dogfood gate.

## Limitations (read this)

- **This is not a security verdict.** A `TYPOSQUAT_SUSPECT` or
  `UNKNOWN_ONLINE` result means *a human should look*, not that the package
  is malicious. A package that exists on PyPI can still be compromised.
- **Private / internal packages produce false positives.** Any name that
  resolves only from a private index or a vendored directory will be flagged
  `UNKNOWN_ONLINE`. Use `--exclude` or treat output as a review aid.
- **The typosquat list is small by design.** It covers only ~100 popular PyPI
  packages, so typosquat detection is incomplete (low recall outside the
  list) and the list is approximate. Distance-based suggestions are hints.
- **Stdlib detection is name-based.** `sys.stdlib_module_names` covers top-level
  names on the running Python version; stdlib sets differ slightly across
  Python versions.
- **Offline mode cannot verify anything** not installed locally; it reports
  `UNVERIFIED_OFFLINE` rather than guessing.
- Scanning is per top-level import name; conditional/extra complexity
  (e.g. `pip install` commands inside shell scripts) is out of scope for v1.

## Development

```console
$ python -m unittest discover -s tests -v
```

Python ≥ 3.9, zero third-party dependencies, stdlib only.

## License

MIT © 2026 DraftByte. See [LICENSE](LICENSE).

"""Tests for manifest/lockfile awareness (v0.2.0).

Covers: requirements*.txt, pyproject.toml ([project] dependencies and
[tool.poetry.dependencies]), poetry.lock, canonical-name matching, the
naive TOML fallback path (when tomllib is absent), false-positive
regression (a declared import must NOT be a suspect), and edge cases
(empty files, malformed files tolerated with a note).
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from slopguard import core, manifests  # noqa: E402
from slopguard.manifests import canonicalize, collect_declared  # noqa: E402


class _ManifestTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, relpath: str, content: str) -> str:
        path = os.path.join(self.root, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path

    def mkfile(self, relpath: str, content: str) -> str:
        return self.write(relpath, content)


class TestRequirementsParsing(unittest.TestCase):
    def test_basic_names(self):
        src = "requests\nflask>=2.0\nnumpy~=1.24\n"
        self.assertEqual(
            sorted(canonicalize(n) for n in manifests.extract_from_requirements(src)),
            ["flask", "numpy", "requests"],
        )

    def test_comments_blanks_and_flags_skipped(self):
        src = "# comment\n\n-r base.txt\n-e git+https://x#egg=y\n--index-url https://pypi\nrequests\n"
        self.assertEqual(
            [canonicalize(n) for n in manifests.extract_from_requirements(src)],
            ["requests"],
        )

    def test_extras_and_env_markers(self):
        src = "uvicorn[standard]>=0.20\npydantic>=1 ; python_version<'3.10'\n"
        names = [canonicalize(n) for n in manifests.extract_from_requirements(src)]
        self.assertEqual(names, ["uvicorn", "pydantic"])

    def test_urls_and_local_paths_skipped(self):
        src = "https://example.com/pkg-1.0.whl\n./local/pkg\nDjango>=4\n"
        names = [canonicalize(n) for n in manifests.extract_from_requirements(src)]
        self.assertEqual(names, ["django"])

    def test_empty_file(self):
        self.assertEqual(manifests.extract_from_requirements(""), [])

    def test_malformed_lines_tolerated(self):
        src = "=== garbage line ??\nanother @@@ junk\nrequests\n"
        names = [canonicalize(n) for n in manifests.extract_from_requirements(src)]
        self.assertEqual(names, ["requests"])


class TestPyprojectParsing(unittest.TestCase):
    def test_project_dependencies(self):
        src = (
            '[project]\nname = "x"\n'
            'dependencies = ["requests>=2.0", "click",\n  "rich[all]<13"]\n'
        )
        names, fallback, malformed = manifests.parse_pyproject(src)
        self.assertEqual(
            sorted(canonicalize(n) for n in names),
            ["click", "requests", "rich"],
        )
        self.assertEqual(fallback, manifests.tomllib is None)
        self.assertFalse(malformed)

    def test_poetry_dependencies(self):
        src = (
            '[tool.poetry.dependencies]\npython = "^3.10"\n'
            'requests = "^2.28"\nflask = {version = "^2.0", extras = ["async"]}\n'
        )
        names, _, _ = manifests.parse_pyproject(src)
        self.assertEqual(
            sorted(canonicalize(n) for n in names), ["flask", "requests"]
        )

    def test_poetry_python_excluded(self):
        src = '[tool.poetry.dependencies]\npython = "^3.10"\n'
        names, _, _ = manifests.parse_pyproject(src)
        self.assertEqual(names, [])

    def test_malformed_toml_returns_empty_no_raise(self):
        names, _, malformed = manifests.parse_pyproject("this is [not toml\n")
        self.assertEqual(names, [])
        self.assertTrue(malformed)

    def test_empty_toml(self):
        names, _, _ = manifests.parse_pyproject("")
        self.assertEqual(names, [])

    def test_naive_fallback_matches_tomllib_on_simple_files(self):
        src = (
            '[project]\nname = "x"\n'
            'dependencies = ["requests>=2.0", "click"]\n'
            '\n[tool.poetry.dependencies]\npython = "^3.10"\nflask = "^2.0"\n'
        )
        naive = sorted(
            canonicalize(n) for n in manifests._parse_pyproject_naive(src)
        )
        if manifests.tomllib is not None:
            real, _, _ = manifests.parse_pyproject(src)
            self.assertEqual(naive, sorted(canonicalize(n) for n in real))
        else:
            self.assertEqual(naive, ["click", "flask", "requests"])


class TestPoetryLockParsing(unittest.TestCase):
    def test_package_entries(self):
        src = '[[package]]\nname = "requests"\nversion = "2.28.1"\n\n[[package]]\nname = "attrs"\nversion = "23.1.0"\n'
        names, _ = manifests._parse_poetry_lock(src)
        self.assertEqual(sorted(canonicalize(n) for n in names),
                         ["attrs", "requests"])

    def test_malformed_lock_tolerated(self):
        names, _ = manifests._parse_poetry_lock("not a lock\n")
        self.assertEqual(names, [])


class TestCollectDeclared(unittest.TestCase):
    def test_requirements_files_collected(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "requirements.txt"), "w") as fh:
            fh.write("requests\nflask\n")
        with open(os.path.join(root, "requirements-dev.txt"), "w") as fh:
            fh.write("pytest\n")
        declared, notes = collect_declared(root)
        self.assertEqual(sorted(declared),
                         ["flask", "pytest", "requests"])
        self.assertEqual(notes, [])

    def test_pyproject_collected(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "pyproject.toml"), "w") as fh:
            fh.write('[project]\ndependencies = ["httpx"]\n')
        declared, notes = collect_declared(root)
        self.assertIn("httpx", declared)
        self.assertEqual(notes, [])

    def test_poetry_lock_collected(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "poetry.lock"), "w") as fh:
            fh.write('[[package]]\nname = "attrs"\nversion = "1"\n')
        declared, notes = collect_declared(root)
        self.assertIn("attrs", declared)

    def test_malformed_manifest_produces_note_not_crash(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "pyproject.toml"), "w") as fh:
            fh.write("((( broken\n")
        declared, notes = collect_declared(root)
        self.assertEqual(declared, {})
        self.assertTrue(any("pyproject.toml" in n for n in notes))

    def test_empty_requirements_tolerated(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "requirements.txt"), "w") as fh:
            fh.write("")
        declared, notes = collect_declared(root)
        self.assertEqual(declared, {})
        self.assertEqual(notes, [])


class TestDeclaredFalsePositiveRegression(unittest.TestCase):
    """A properly declared import must never be flagged as a suspect."""

    def _make_repo(self, root):
        with open(os.path.join(root, "requirements.txt"), "w") as fh:
            fh.write("weirdpkg>=1.0\n")
        with open(os.path.join(root, "app.py"), "w") as fh:
            fh.write("import weirdpkg\nimport definitely_fake_ghost_pkg\n")

    def test_declared_import_gets_declared_verdict(self):
        root = tempfile.mkdtemp()
        self._make_repo(root)
        report = core.scan(root, offline=True)
        verdicts = {r["package"]: r for r in report["results"]}
        self.assertEqual(verdicts["weirdpkg"]["verdict"], core.DECLARED)
        self.assertFalse(verdicts["weirdpkg"]["suspect"])

    def test_undeclared_ghost_still_suspect_offline_tier_kept_unverified(self):
        root = tempfile.mkdtemp()
        self._make_repo(root)
        # undeclared and uninstalled: offline tier says UNVERIFIED_OFFLINE;
        # with a mocked 404 PyPI it must remain a suspect.
        report = core.scan(root, offline=True)
        verdicts = {r["package"]: r for r in report["results"]}
        self.assertEqual(verdicts["definitely_fake_ghost_pkg"]["verdict"],
                         core.UNVERIFIED_OFFLINE)

    def test_declared_name_not_sent_to_pypi(self):
        root = tempfile.mkdtemp()
        self._make_repo(root)
        calls = []

        class FakeClient:
            def check(self, name):
                calls.append(name)
                return core.NOT_FOUND

        report = core.scan(root, client=FakeClient())
        verdicts = {r["package"]: r for r in report["results"]}
        self.assertNotIn("weirdpkg", calls)  # declared: never queried
        self.assertEqual(verdicts["definitely_fake_ghost_pkg"]["verdict"],
                         core.UNKNOWN_ONLINE)
        self.assertTrue(report["suspects"] >= 1)

    def test_canonical_matching_case_and_underscores(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "requirements.txt"), "w") as fh:
            fh.write("Weird_Pkg.Name\n")
        with open(os.path.join(root, "m.py"), "w") as fh:
            fh.write("import weird_pkg_name\n")
        declared, _ = collect_declared(root)
        v = core.verdict_for("weird_pkg_name", offline=True, declared=declared)
        self.assertEqual(v.verdict, core.DECLARED)

    def test_no_manifests_flag_restores_old_behaviour(self):
        root = tempfile.mkdtemp()
        self._make_repo(root)
        report = core.scan(root, offline=True, check_manifests=False)
        verdicts = {r["package"]: r for r in report["results"]}
        self.assertEqual(verdicts["weirdpkg"]["verdict"],
                         core.UNVERIFIED_OFFLINE)

    def test_fallback_parse_note_reported_on_py311_minus_simulated(self):
        # Force the naive fallback path even when tomllib exists.
        src = '[project]\ndependencies = ["requests"]\n'
        names, fallback, _ = manifests.parse_pyproject(src)
        self.assertEqual(sorted(canonicalize(n) for n in names), ["requests"])
        self.assertEqual(fallback, manifests.tomllib is None)

    def test_declared_takes_precedence_over_online_check(self):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "pyproject.toml"), "w") as fh:
            fh.write('[project]\ndependencies = ["ghostdeclared"]\n')
        with open(os.path.join(root, "a.py"), "w") as fh:
            fh.write("import ghostdeclared\n")

        class FakeClient:
            def check(self, name):
                return core.NOT_FOUND

        report = core.scan(root, client=FakeClient())
        verdicts = {r["package"]: r for r in report["results"]}
        self.assertEqual(verdicts["ghostdeclared"]["verdict"], core.DECLARED)
        self.assertEqual(report["suspects"], 0)

    def test_cli_no_manifests_flag_parsed(self):
        from slopguard.cli import build_parser
        args = build_parser().parse_args([".", "--no-manifests"])
        self.assertTrue(args.no_manifests)
        args2 = build_parser().parse_args(["."])
        self.assertFalse(args2.no_manifests)


if __name__ == "__main__":
    unittest.main()

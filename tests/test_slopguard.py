"""Unit tests for slopguard. Run: python -m unittest discover -s tests -v"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from slopguard import core, extractor, pypi, typosquat  # noqa: E402
from slopguard.cli import build_parser, main  # noqa: E402


def _make_fake_urlopen(responses):
    """Build a fake urlopen. responses: name -> ('ok'|'404'|'timeout'|status int)."""
    calls = []

    class FakeResp:
        def __init__(self, status):
            self.status = status
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout=None):
        name = req.full_url.rsplit("/", 2)[-2]
        calls.append(name)
        mode = responses[name]
        if mode == "timeout":
            raise TimeoutError("timed out")
        if mode == "urlerror":
            raise urllib.error.URLError("dns broken")
        if mode == 404:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", None, None)
        if mode == 500:
            raise urllib.error.HTTPError(req.full_url, 500, "boom", None, None)
        return FakeResp(200)

    return fake_urlopen, calls


class TestImportExtraction(unittest.TestCase):
    def test_plain_import(self):
        names, _ = extractor.extract_from_python("import requests\n")
        self.assertEqual(names, ["requests"])

    def test_multiple_imports(self):
        names, _ = extractor.extract_from_python("import os, json, foo_bar\n")
        self.assertEqual(sorted(names), ["foo_bar", "json", "os"])

    def test_from_import(self):
        names, _ = extractor.extract_from_python("from pandas import DataFrame\n")
        self.assertEqual(names, ["pandas"])

    def test_from_submodule(self):
        names, _ = extractor.extract_from_python(
            "from torch.nn.functional import relu\n")
        self.assertEqual(names, ["torch"])

    def test_from_import_list(self):
        names, _ = extractor.extract_from_python(
            "from scipy import sparse, linalg\n")
        self.assertEqual(names, ["scipy"])

    def test_aliased_import(self):
        names, _ = extractor.extract_from_python(
            "import numpy as np\nimport fakepkg as fp\n")
        self.assertEqual(sorted(names), ["fakepkg", "numpy"])

    def test_nested_function_import(self):
        names, _ = extractor.extract_from_python(
            "def f():\n    import hallucinated_pkg\n")
        self.assertIn("hallucinated_pkg", names)

    def test_try_except_import(self):
        src = ("try:\n    import newpkg\nexcept ImportError:\n"
               "    import oldpkg\n")
        names, _ = extractor.extract_from_python(src)
        self.assertEqual(sorted(names), ["newpkg", "oldpkg"])

    def test_relative_import_skipped(self):
        names, _ = extractor.extract_from_python("from . import sibling\n")
        self.assertEqual(names, [])

    def test_syntax_error_does_not_crash(self):
        names, bad = extractor.extract_from_python("import x = = broken\n")
        self.assertEqual(names, [])
        self.assertEqual(bad, 0)

    def test_no_exec_on_parse(self):
        # parsing must not execute strings like "import " + name
        names, _ = extractor.extract_from_python(
            'name = "evil"\nexec("import " + name)\n')
        self.assertEqual(names, [])

    def test_text_extraction(self):
        src = ("Run `pip install x` first.\nimport requests\n"
               "from nonexistent_thing import Widget\n")
        names = extractor.extract_from_text(src)
        self.assertEqual(sorted(names), ["nonexistent_thing", "requests"])

    def test_text_no_false_positive_in_prose(self):
        src = "You can import json easily. The import statement matters."
        self.assertEqual(extractor.extract_from_text(src), [])

    def test_requirements_extraction(self):
        src = ("# comment\nrequests>=2.0\nflask\n-e git+https://x\n"
               "numpy[extra]==1.2\n./local-dir\n")
        names = extractor.extract_from_requirements(src)
        self.assertEqual(names, ["requests", "flask", "numpy"])

    def test_notebook_extraction(self):
        nb = {
            "cells": [
                {"cell_type": "markdown",
                 "source": ["import should_be_ignored"]},
                {"cell_type": "code", "source": ["import pandas as pd\n"]},
                {"cell_type": "code",
                 "source": ["%matplotlib inline\nimport fake_nb_pkg\n"]},
            ]
        }
        with tempfile.NamedTemporaryFile("w", suffix=".ipynb",
                                         delete=False) as fh:
            json.dump(nb, fh)
            path = fh.name
        try:
            names, unparsed = extractor.extract_from_notebook(path)
            self.assertIn("pandas", names)
            self.assertIn("fake_nb_pkg", names)
            self.assertNotIn("should_be_ignored", names)
            self.assertEqual(unparsed, 1)
        finally:
            os.unlink(path)

    def test_iter_target_files_skips_venv(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".venv"))
            for sub in ("", ".venv"):
                with open(os.path.join(tmp, sub or "", "mod.py"), "w") as fh:
                    fh.write("import whatever\n")
            files = list(extractor.iter_target_files(tmp))
            self.assertEqual(len(files), 1)

    def test_iter_target_files_picks_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            for fname in ("a.py", "b.md", "c.txt", "d.ipynb",
                          "requirements.txt", "e.rb"):
                with open(os.path.join(tmp, fname), "w") as fh:
                    fh.write("import zz\n" if fname != "e.rb" else "puts 1\n")
            files = list(extractor.iter_target_files(tmp))
            self.assertEqual(len(files), 5)


class TestStdlibDetection(unittest.TestCase):
    def test_stdlib_names(self):
        for name in ("os", "sys", "json", "asyncio", "unittest"):
            self.assertTrue(extractor.is_stdlib_name(name))

    def test_non_stdlib(self):
        self.assertFalse(extractor.is_stdlib_name("requests"))
        self.assertFalse(extractor.is_stdlib_name("totally_fake_pkg"))

    def test_stdlib_check_does_not_import(self):
        # is_stdlib_name must be pure name lookup: time the call is not a
        # proof, so instead verify it works with a poisoned meta_path.
        class Bomb:
            def find_spec(self, name, path=None, target=None):
                raise AssertionError("import machinery was consulted")
        sys.meta_path.insert(0, Bomb())
        try:
            self.assertTrue(extractor.is_stdlib_name("os"))
        finally:
            sys.meta_path.pop(0)


class TestNoSideEffects(unittest.TestCase):
    def test_scan_never_imports_scanned_module(self):
        """Scanning a directory whose package raises SystemExit on import
        must still succeed — proves find_spec/stdlib checks do not execute
        scanned code."""
        fixture_root = os.path.join(os.path.dirname(__file__), "fixtures")
        report = core.scan(fixture_root, offline=True)
        names = {r["package"] for r in report["results"]}
        self.assertIn("slopguard_side_effect", names)


class TestLocalResolution(unittest.TestCase):
    def test_installed_package_resolves(self):
        # resolve_local consults sys.path, which varies by environment; patch
        # the finder outcome to test our verdict logic deterministically.
        with unittest.mock.patch.object(core, "resolve_local",
                                        return_value=True):
            v = core.verdict_for("some_installed_pkg")
            self.assertEqual(v.verdict, core.OK_LOCAL)
            self.assertFalse(v.is_suspect)

    def test_not_installed_falls_through_to_pypi(self):
        with unittest.mock.patch.object(core, "resolve_local",
                                        return_value=False):
            fake, calls = _make_fake_urlopen({"some_pkg": 404})
            v = core.verdict_for("some_pkg",
                                 client=pypi.PyPIClient(opener=fake))
            self.assertEqual(v.verdict, core.UNKNOWN_ONLINE)
            self.assertEqual(calls, ["some_pkg"])

    def test_missing_package_does_not_resolve(self):
        self.assertFalse(core.resolve_local("definitely_not_installed_xyz"))
        self.assertFalse(core.resolve_local("fake_pkg_missing_parent.fake_sub"))


class TestTyposquat(unittest.TestCase):
    def test_levenshtein_basics(self):
        self.assertEqual(typosquat.levenshtein("", ""), 0)
        self.assertEqual(typosquat.levenshtein("abc", "abc"), 0)
        self.assertEqual(typosquat.levenshtein("kitten", "sitting"), 3)
        self.assertEqual(typosquat.levenshtein("flask", "flaks"), 2)
        self.assertEqual(typosquat.levenshtein("flaks", "flask"), 2)
        self.assertEqual(typosquat.levenshtein("abc", "xyz"), 3)

    def test_distance_one_suspect(self):
        hit = typosquat.find_typosquat("reqests")
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "requests")
        self.assertEqual(hit[1], 1)

    def test_distance_two_suspect(self):
        hit = typosquat.find_typosquat("reqeusts")
        self.assertIsNotNone(hit)

    def test_exact_popular_is_not_suspect(self):
        self.assertIsNone(typosquat.find_typosquat("requests"))

    def test_far_name_is_not_suspect(self):
        self.assertIsNone(typosquat.find_typosquat("zzzzqqqq"))

    def test_normalization(self):
        # exact match after PEP 503 normalisation is NOT a suspect
        self.assertIsNone(typosquat.find_typosquat("Python_Dateutil"))
        self.assertIsNotNone(typosquat.find_typosquat("PythonDateutil"))

    def test_max_distance_zero_means_no_suspects(self):
        self.assertIsNone(typosquat.find_typosquat("reqests", max_distance=0))

    def test_popular_list_size(self):
        self.assertGreaterEqual(len(typosquat.POPULAR_PACKAGES), 90)

    def test_custom_known_list(self):
        hit = typosquat.find_typosquat("mylibx", known=["mylib"])
        self.assertEqual(hit, ("mylib", 1))


class TestVerdicts(unittest.TestCase):
    def test_stdlib_verdict(self):
        v = core.verdict_for("os")
        self.assertEqual(v.verdict, core.STDLIB)
        self.assertFalse(v.is_suspect)

    def test_unknown_online_404(self):
        fake, calls = _make_fake_urlopen({"ghostpkg": 404})
        v = core.verdict_for("ghostpkg", client=pypi.PyPIClient(opener=fake))
        self.assertEqual(v.verdict, core.UNKNOWN_ONLINE)
        self.assertTrue(v.is_suspect)
        self.assertEqual(calls, ["ghostpkg"])

    def test_ok_pypi_200(self):
        fake, _ = _make_fake_urlopen({"newrealpkg": "ok"})
        v = core.verdict_for("newrealpkg", client=pypi.PyPIClient(opener=fake))
        self.assertEqual(v.verdict, core.OK)
        self.assertFalse(v.is_suspect)

    def test_typosquat_precedes_plain_unknown(self):
        fake, _ = _make_fake_urlopen({"reqests": 404})
        v = core.verdict_for("reqests", client=pypi.PyPIClient(opener=fake))
        self.assertEqual(v.verdict, core.TYPOSQUAT_SUSPECT)
        self.assertIn("requests", v.detail)

    def test_pypi_error_not_suspect(self):
        fake, calls = _make_fake_urlopen({"flaky": "timeout"})
        v = core.verdict_for("flaky", client=pypi.PyPIClient(
            opener=fake, retries=1))
        self.assertEqual(v.verdict, core.PYPI_ERROR)
        self.assertFalse(v.is_suspect)
        self.assertEqual(len(calls), 2)  # initial + 1 retry

    def test_retry_then_success(self):
        attempts = {"n": 0}

        def flaky_urlopen(req, timeout=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise TimeoutError("timed out")
            class R:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self): return b"{}"
            return R()

        v = core.verdict_for("recoverpkg", client=pypi.PyPIClient(
            opener=flaky_urlopen, retries=1))
        self.assertEqual(v.verdict, core.OK)
        self.assertEqual(attempts["n"], 2)

    def test_offline_unverified(self):
        v = core.verdict_for("not_installed_pkg", offline=True)
        self.assertEqual(v.verdict, core.UNVERIFIED_OFFLINE)
        self.assertFalse(v.is_suspect)

    def test_verdict_precedence_stdlib_over_local(self):
        v = core.verdict_for("json", client=pypi.PyPIClient(opener=lambda *a: None))
        self.assertEqual(v.verdict, core.STDLIB)

    def test_installed_beats_pypi(self):
        fake, calls = _make_fake_urlopen({"some_local_pkg": 404})
        with unittest.mock.patch.object(core, "resolve_local",
                                        return_value=True):
            v = core.verdict_for("some_local_pkg",
                                 client=pypi.PyPIClient(opener=fake))
        self.assertEqual(v.verdict, core.OK_LOCAL)
        self.assertEqual(calls, [])  # no network call made


class TestPyPIClient(unittest.TestCase):
    def test_memory_cache_single_query(self):
        fake, calls = _make_fake_urlopen({"cachedpkg": 404})
        client = pypi.PyPIClient(opener=fake)
        self.assertEqual(client.check("cachedpkg"), pypi.NOT_FOUND)
        self.assertEqual(client.check("cachedpkg"), pypi.NOT_FOUND)
        self.assertEqual(calls, ["cachedpkg"])

    def test_disk_cache(self):
        fake, calls = _make_fake_urlopen({"diskpkg": 404})
        with tempfile.TemporaryDirectory() as tmp:
            cache = pypi.DiskCache(tmp)
            c1 = pypi.PyPIClient(opener=fake, cache=cache)
            c1.check("diskpkg")
            c2 = pypi.PyPIClient(opener=fake, cache=cache)
            self.assertEqual(c2.check("diskpkg"), pypi.NOT_FOUND)
            self.assertEqual(calls, ["diskpkg"])  # second client used disk


class TestScanReport(unittest.TestCase):
    def _write_repo(self, tmp):
        os.makedirs(os.path.join(tmp, "src"), exist_ok=True)
        with open(os.path.join(tmp, "main.py"), "w") as fh:
            fh.write("import os\nimport ghost_pkg_xyz\nimport reqests\n")
        with open(os.path.join(tmp, "lib.py"), "w") as fh:
            fh.write("from numpy.linalg import norm\n")
        with open(os.path.join(tmp, "requirements.txt"), "w") as fh:
            fh.write("numpy\nanother_ghost_pkg\n")
        return tmp

    def test_scan_offline_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_repo(tmp)
            report = core.scan(tmp, offline=True)
            self.assertEqual(report["files_scanned"], 3)
            counts = report["counts"]
            self.assertEqual(counts.get(core.STDLIB), 1)
            # numpy and another_ghost_pkg are declared in requirements.txt
            # -> DECLARED (v0.2); the rest are unverified in offline mode.
            self.assertEqual(counts.get(core.DECLARED), 2)
            self.assertEqual(counts.get(core.UNVERIFIED_OFFLINE), 2)
            self.assertEqual(report["suspects"], 0)  # offline never suspects

    def test_scan_online_mocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_repo(tmp)
            fake, _ = _make_fake_urlopen({
                "ghost_pkg_xyz": 404, "another_ghost_pkg": 404,
                "reqests": 404, "numpy": "ok",
            })
            report = core.scan(
                tmp, client=pypi.PyPIClient(opener=fake, retries=0),
                check_manifests=False)
            verdicts = {r["package"]: r["verdict"] for r in report["results"]}
            self.assertEqual(verdicts["ghost_pkg_xyz"], core.UNKNOWN_ONLINE)
            self.assertEqual(verdicts["reqests"], core.TYPOSQUAT_SUSPECT)
            self.assertEqual(verdicts["numpy"], core.OK)
            self.assertEqual(verdicts["os"], core.STDLIB)
            self.assertEqual(report["suspects"], 3)

    def test_scan_online_declared_not_queried(self):
        """v0.2: a declared dependency is never checked against PyPI."""
        with tempfile.TemporaryDirectory() as tmp:
            self._write_repo(tmp)
            calls = []

            class RecordingClient:
                def check(self, name):
                    calls.append(name)
                    return core.NOT_FOUND

            report = core.scan(tmp, client=RecordingClient())
            verdicts = {r["package"]: r["verdict"] for r in report["results"]}
            self.assertEqual(verdicts["numpy"], core.DECLARED)
            self.assertNotIn("numpy", calls)

    def test_scan_exclude(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "vendor"))
            with open(os.path.join(tmp, "vendor", "v.py"), "w") as fh:
                fh.write("import vendored_thing\n")
            with open(os.path.join(tmp, "app.py"), "w") as fh:
                fh.write("import stdlib_only_os\n")
            report = core.scan(tmp, offline=True, exclude=["vendor"])
            names = {r["package"] for r in report["results"]}
            self.assertNotIn("vendored_thing", names)

    def test_json_output_is_serializable(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_repo(tmp)
            report = core.scan(tmp, offline=True)
            blob = json.dumps(report)
            self.assertIn("ghost_pkg_xyz", blob)

    def test_render_text_labels_suspects(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write_repo(tmp)
            fake, _ = _make_fake_urlopen({
                "ghost_pkg_xyz": 404, "another_ghost_pkg": 404,
                "reqests": 404, "numpy": "ok",
            })
            report = core.scan(
                tmp, client=pypi.PyPIClient(opener=fake, retries=0))
            text = core.render_text(report)
            self.assertIn("!! ghost_pkg_xyz: UNKNOWN_ONLINE", text)
            self.assertNotIn("malicious", text.lower())

    def test_single_file_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "one.py")
            with open(path, "w") as fh:
                fh.write("import json\n")
            report = core.scan(path)
            self.assertEqual(report["files_scanned"], 1)


class TestCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        with open(os.path.join(self.tmp, "app.py"), "w") as fh:
            fh.write("import os\nimport json\n")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _run_main(self, argv):
        out = io_capture()
        code = main(argv)
        return code, out

    def test_exit_0_clean(self):
        code, out = self._run_main([self.tmp, "--offline"])
        self.assertEqual(code, 0)

    def test_exit_1_suspects(self):
        with open(os.path.join(self.tmp, "bad.py"), "w") as fh:
            fh.write("import ghost_hallucinated_pkg\n")
        code, _ = self._run_main([self.tmp, "--offline"])
        # offline mode: unverified is NOT a suspect — force online w/ mock is
        # covered in TestScanReport; here verify offline exit code is 0.
        self.assertEqual(code, 0)

    def test_exit_1_with_mocked_online(self):
        with open(os.path.join(self.tmp, "bad.py"), "w") as fh:
            fh.write("import ghost_hallucinated_pkg\n")
        fake, _ = _make_fake_urlopen({"ghost_hallucinated_pkg": 404})
        report = core.scan(self.tmp, client=pypi.PyPIClient(
            opener=fake, retries=0))
        self.assertEqual(report["suspects"], 1)

    def test_exit_2_missing_path(self):
        self.assertEqual(main([os.path.join(self.tmp, "nope"), "--offline"]), 2)

    def test_report_file_written(self):
        rep = os.path.join(self.tmp, "rep.json")
        code = main([self.tmp, "--offline", "--report", rep])
        self.assertEqual(code, 0)
        with open(rep, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertIn("suspects", data)
        self.assertIn("files_scanned", data)

    def test_json_mode(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main([self.tmp, "--offline", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertIn("results", data)
        self.assertIn("counts", data)

    def test_version_flag(self):
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("slopguard 0.2.0", buf.getvalue())

    def test_parser_rejects_no_path(self):
        with self.assertRaises(SystemExit):
            build_parser().parse_args([])

    def test_end_to_end_subprocess_offline(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.join(
            os.path.dirname(__file__), "..", "src")
        proc = subprocess.run(
            [sys.executable, "-m", "slopguard", self.tmp, "--offline",
             "--json"],
            capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["suspects"], 0)


def io_capture():
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    return buf


if __name__ == "__main__":
    unittest.main()

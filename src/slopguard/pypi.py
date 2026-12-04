"""PyPI JSON API client with timeout, retry and caching.

Queries ``https://pypi.org/pypi/<name>/json`` using only the stdlib
``urllib.request``. Results are cached in memory for the lifetime of a run
(and optionally on disk via :class:`DiskCache`) so a name is queried at most
once per scan.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.request

PYPI_URL_TEMPLATE = "https://pypi.org/pypi/{name}/json"
DEFAULT_TIMEOUT = 5.0
DEFAULT_RETRIES = 2
USER_AGENT = "slopguard/{version} (+https://github.com/draftbyte/slopguard)"

# Status codes
FOUND = "found"
NOT_FOUND = "not_found"
ERROR = "error"


class DiskCache:
    """Tiny JSON file cache in the system temp dir (or a given directory)."""

    def __init__(self, directory: str | None = None):
        self.directory = directory or os.path.join(
            tempfile.gettempdir(), "slopguard-cache"
        )
        self._data = None

    def _load(self):
        if self._data is None:
            path = os.path.join(self.directory, "pypi-verdicts.json")
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    self._data = json.load(fh)
            except (OSError, json.JSONDecodeError):
                self._data = {}
        return self._data

    def get(self, key):
        return self._load().get(key)

    def put(self, key, value):
        data = self._load()
        data[key] = value
        os.makedirs(self.directory, exist_ok=True)
        path = os.path.join(self.directory, "pypi-verdicts.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)


class PyPIClient:
    """Queries the PyPI JSON API. Network-free in offline mode."""

    def __init__(self, timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES,
                 cache=None, opener=None):
        self.timeout = timeout
        self.retries = retries
        self.cache = cache
        # opener lets tests inject a fake urlopen
        self._opener = opener or urllib.request.urlopen
        self._memory = {}

    def check(self, name: str) -> str:
        """Return FOUND / NOT_FOUND / ERROR for a package name."""
        if name in self._memory:
            return self._memory[name]
        if self.cache is not None:
            cached = self.cache.get(name)
            if cached is not None:
                self._memory[name] = cached
                return cached
        status = self._query(name)
        self._memory[name] = status
        if self.cache is not None and status != ERROR:
            self.cache.put(name, status)
        return status

    def _query(self, name: str) -> str:
        url = PYPI_URL_TEMPLATE.format(name=name)
        last_error = None
        for attempt in range(self.retries + 1):
            try:
                req = urllib.request.Request(
                    url, headers={"User-Agent": USER_AGENT}, method="GET"
                )
                with self._opener(req, timeout=self.timeout) as resp:
                    resp.read()
                    if resp.status == 200:
                        return FOUND
                    last_error = f"HTTP {resp.status}"
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return NOT_FOUND
                last_error = f"HTTP {exc.code}"
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                last_error = str(exc)
            if attempt < self.retries:
                # bounded backoff; no network hammering
                time.sleep(min(0.5 * (2 ** attempt), 2.0))
        return ERROR

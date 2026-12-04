"""Fixture module with import-time side effects.

This file contains real Python syntax but RAISES on import. slopguard must
scan it with ``ast`` / ``find_spec`` without ever executing it.
"""

import os  # noqa: F401  (real import statement, never executed by slopguard)

raise SystemExit("slopguard imported the module under scan — never do this")

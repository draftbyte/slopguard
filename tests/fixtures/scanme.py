"""Fixture that imports the side-effect package by name, so scans of the
fixtures directory must resolve 'slopguard_side_effect' (offline →
UNVERIFIED_OFFLINE) without ever importing it."""

import slopguard_side_effect  # noqa: F401

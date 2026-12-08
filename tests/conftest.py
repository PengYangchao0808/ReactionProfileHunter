"""
Pytest configuration for ReactionProfileHunter.

This conftest.py ensures rph_core can be imported even when not
installed with pip install -e.
"""
import sys
from pathlib import Path

# Add project root to sys.path for imports (needed when running tests without pip install -e)
project_root = Path(__file__).resolve().parents[1]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import logging

import pytest


@pytest.fixture(autouse=True)
def _restore_root_logger_after_test():
    """Keep root logging handlers from leaking capture streams across tests.

    ``setup_v4_logging`` intentionally preserves host handlers, and a handler
    created while a test owns pytest's capture stream must not keep writing to
    that closed stream in a later test.
    """

    root = logging.getLogger()
    handlers = list(root.handlers)
    level = root.level
    yield
    for handler in list(root.handlers):
        if handler in handlers:
            continue
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # pragma: no cover - best-effort test hygiene
            pass
    root.setLevel(level)

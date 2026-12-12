"""sys.path setup for the kernel's own test tree.

The tests run from a plain checkout without installing anything: the REPOSITORY
ROOT (which holds the import package ``acp_chem_core`` next to ``rph_core``) is
put on ``sys.path`` when ``acp_chem_core`` is not importable by other means.
The characterisation tests import the existing RPH packages from the same
checkout root.

When the wheel *is* installed, neither directory is added and the tests
exercise the installed artifact.
"""

from __future__ import annotations

import sys
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _TESTS_DIR.parents[2]          # RPH checkout (…/RPH/packages/acp-chem-core/tests)
_PROJECT_DIR = _TESTS_DIR.parent            # packages/acp-chem-core (distribution project)

try:
    import acp_chem_core  # noqa: F401
except ImportError:
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

try:
    import rph_core  # noqa: F401
except ImportError:
    if (_REPO_ROOT / "rph_core" / "__init__.py").is_file() and str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

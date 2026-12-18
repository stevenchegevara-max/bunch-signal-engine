import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _fresh_fca_limiter():
    """The FCA limiter is per process; each test starts with a new one so no test inherits another's attempt count."""
    from engine.sources import fca
    fca._LIMITER = None
    yield
    fca._LIMITER = None

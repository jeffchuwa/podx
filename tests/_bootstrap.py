"""Make podx importable from src/ and expose the fixture paths.

Every test runs against fixtures and temp directories. None of them touch the real
Podcasts database or the real transcript cache.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

SAMPLE_TTML = FIXTURES / "sample.ttml"

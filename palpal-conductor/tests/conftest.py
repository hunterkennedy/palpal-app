import sys
from pathlib import Path

# Allow running pytest from the repo root as well as palpal-conductor/.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

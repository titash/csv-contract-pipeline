"""python -m csv_contract.engines ENGINE CONTRACT CSV OUT_DIR"""

import json
import sys
from pathlib import Path

from . import ENGINES, get

if len(sys.argv) != 5 or sys.argv[1] not in ENGINES:
    sys.exit(f"usage: python -m csv_contract.engines {{{','.join(ENGINES)}}} "
             "CONTRACT CSV OUT_DIR")
Path(sys.argv[4]).mkdir(parents=True, exist_ok=True)
print(json.dumps(get(sys.argv[1])(*sys.argv[2:])))

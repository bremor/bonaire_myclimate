"""Protocol tests: import the HA-free `myclimate` package as a top-level module."""

import sys
from pathlib import Path

_PACKAGE_PARENT = Path(__file__).parents[2] / "custom_components" / "bonaire_myclimate"
if str(_PACKAGE_PARENT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_PARENT))

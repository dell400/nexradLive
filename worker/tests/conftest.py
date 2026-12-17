from datetime import UTC

import pytest

from nexrad_worker.model import Station

KOKX = Station("KOKX", 40.86555, -72.86389, "America/New_York")
KBOX = Station("KBOX", 41.95578, -71.13686, "America/New_York")
KMUX = Station("KMUX", 37.155, -121.898, "America/Los_Angeles")

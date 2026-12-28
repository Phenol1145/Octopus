"""Compatibility import for the independently packaged compshare source."""
import sys

from octopus.sources import require

sys.modules[__name__] = require("compshare")

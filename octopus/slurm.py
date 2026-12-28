"""Compatibility import for the independently packaged slurm source."""
import sys

from octopus.sources import require

sys.modules[__name__] = require("slurm")

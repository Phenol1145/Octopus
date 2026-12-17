"""Extract training scalars from a log tail without evaluating trainer output."""

from __future__ import annotations

import math
import re

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OTHER_PHASE = re.compile(r"\b(?:val|validation|eval|evaluation|test|downloading)\b", re.I)
# Recognize just the scalar fields. This also handles prefixed JSONL and the
# single-quoted dictionaries emitted by Trainer without exposing unrelated text.
_FIELD = re.compile(
    r"(?<![\w./-])(?P<key>(?:train[./_])?loss|(?:global_)?step|epoch|"
    r"total_steps|max_steps|total_epochs|num_train_epochs|progress(?:_pct)?)\b"
    r"""['"]?\s*(?:[:=]\s*)?['"\[]?"""
    r"(?P<value>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?![\w.])"
    r"(?:\s*(?:/|of\s)\s*(?P<total>\d+)(?![\w.]))?(?P<pct>%)?",
    re.I,
)
_BAR = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)%\|[^|]*\|\s*(\d+)/(\d+)\b")
_ALIASES = {
    "global_step": "step", "max_steps": "total_steps", "num_train_epochs": "total_epochs",
    "train/loss": "loss", "train_loss": "loss", "train.loss": "loss", "progress": "progress_pct",
}


def _record(line: str) -> dict[str, float]:
    values = {}
    # A single line may report both Train Loss and Val Loss.
    line = _OTHER_PHASE.split(line, maxsplit=1)[0]
    bar = _BAR.search(line)
    if bar:
        pct, count, total = map(float, bar.groups())
        if 0 <= pct <= 100 and 0 <= count <= total and total > 0 and math.isfinite(total):
            values.update(step=int(count), total_steps=int(total))
    for match in _FIELD.finditer(line):
        raw_key = match["key"].lower()
        key = _ALIASES.get(raw_key, raw_key)
        value = float(match["value"])
        if not math.isfinite(value):
            continue
        if key == "progress_pct":
            if 0 <= value <= 100 and (match["pct"] or raw_key == "progress_pct"):
                values[key] = value
        elif match["pct"]:
            continue
        elif key == "loss":
            values[key] = value
        elif value >= 0 and (key == "epoch" or value.is_integer()):
            if not key.startswith("total_") or value > 0:
                values[key] = value if key == "epoch" else int(value)
            if key in ("step", "epoch") and match["total"]:
                total = float(match["total"])
                if math.isfinite(total) and total > 0:
                    values[f"total_{key}s"] = int(total)
    return values


def parse_training_metrics(text: str) -> dict[str, float | None]:
    """Read the latest reported values. Missing metrics and unknown totals stay null."""
    empty: dict[str, float | None] = dict(
        loss=None, step=None, total_steps=None, epoch=None, total_epochs=None, progress_pct=None
    )
    result = empty.copy()
    for line in text.splitlines():  # includes carriage-return updates from tqdm
        current = _record(_ANSI.sub("", line))
        if not current:
            continue
        # Counter regression may indicate a new run in the same log file.
        if any(k in current and result[k] is not None and current[k] < result[k] for k in ("step", "epoch")):
            result = empty.copy()
        if "step" in current or "epoch" in current:
            result["progress_pct"] = None
        result.update(current)
    for key in ("step", "epoch"):
        value, total = result[key], result[f"total_{key}s"]
        if value is None or not total:
            continue
        if value > total:
            result[f"total_{key}s"] = None
        elif result["progress_pct"] is None:
            result["progress_pct"] = round(value / total * 100, 4)
    return result

"""Terminal step progress for the training run.

Each step prints a start line, throttled update lines (with an ETA), and a done
line with the elapsed time. On a terminal the update line is redrawn in place;
in a log file every update is its own line.
"""

from __future__ import annotations

import sys
import time
from typing import Callable, TextIO

from xgboost.callback import TrainingCallback

BAR_WIDTH = 20


def _fmt(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    return f"{m}m{s:02d}s"


class Progress:
    def __init__(self, steps: list[str], stream: TextIO = sys.stdout,
                 clock: Callable[[], float] = time.monotonic,
                 min_interval: float = 2.0):
        self.steps = list(steps)
        self.stream = stream
        self.clock = clock
        self.min_interval = min_interval
        self.records: list[dict] = []
        self._step: str | None = None
        self._t0 = 0.0
        self._last_print: float | None = None
        self._dirty = False
        self._width = 0

    # --- internal -------------------------------------------------------
    def _number(self, step: str) -> str:
        return f"[{self.steps.index(step) + 1}/{len(self.steps)}]"

    def _tty(self) -> bool:
        return bool(self.stream.isatty())

    def _clear_pending(self) -> None:
        if self._dirty and self._tty():
            self.stream.write("\r" + " " * self._width + "\r")
        self._dirty = False

    def _line(self, text: str) -> None:
        self._clear_pending()
        self.stream.write(text + "\n")
        self.stream.flush()

    # --- public ---------------------------------------------------------
    def start(self, step: str) -> None:
        if step not in self.steps:
            raise ValueError(f"unknown progress step: {step!r}")
        self._step = step
        self._t0 = self.clock()
        self._last_print = None
        self._line(f"{self._number(step)} ▶ {step}")

    def update(self, frac: float, note: str = "") -> None:
        if self._step is None:
            raise RuntimeError("update() before start()")
        frac = min(max(float(frac), 0.0), 1.0)
        now = self.clock()
        if (frac < 1.0 and self._last_print is not None
                and now - self._last_print < self.min_interval):
            return
        self._last_print = now

        elapsed = now - self._t0
        if frac > 0:
            eta = _fmt(elapsed / frac - elapsed)
        else:
            eta = "--"
        filled = int(frac * BAR_WIDTH)
        bar = "█" * filled + "░" * (BAR_WIDTH - filled)
        text = (f"{self._number(self._step)}   {self._step}  {int(frac * 100)}% "
                f"|{bar}| ETA {eta}")
        if note:
            text += f"  {note}"

        if self._tty():
            self.stream.write("\r" + text.ljust(self._width))
            self._width = max(self._width, len(text))
            self._dirty = True
            self.stream.flush()
        else:
            self.stream.write(text + "\n")
            self.stream.flush()

    def done(self, note: str = "") -> None:
        if self._step is None:
            raise RuntimeError("done() before start()")
        seconds = self.clock() - self._t0
        self.records.append({"step": self._step, "seconds": seconds})
        text = f"{self._number(self._step)} ✓ {self._step} ({_fmt(seconds)})"
        if note:
            text += f"  {note}"
        self._line(text)
        self._width = 0
        self._step = None


class _XGBProgress(TrainingCallback):
    def __init__(self, progress: Progress, total: int):
        super().__init__()
        self.progress = progress
        self.total = max(int(total), 1)

    def after_iteration(self, model, epoch, evals_log) -> bool:
        self.progress.update((epoch + 1) / self.total)
        return False


class _CatBoostProgress:
    def __init__(self, progress: Progress, total: int):
        self.progress = progress
        self.total = max(int(total), 1)

    def after_iteration(self, info) -> bool:
        self.progress.update((info.iteration + 1) / self.total)
        return True


def model_callbacks(progress: Progress | None, name: str, total: int) -> dict:
    """Keyword arguments that make a model report progress while it fits.

    CatBoost and LightGBM take them on fit(). XGBoost takes them through
    set_params() before fit(); the caller clears them afterwards.
    """
    if progress is None:
        return {}
    if name == "CatBoost":
        return {"callbacks": [_CatBoostProgress(progress, total)]}
    if name == "LightGBM":
        return {"callbacks": [
            lambda env: progress.update((env.iteration + 1) / env.end_iteration)
        ]}
    return {"callbacks": [_XGBProgress(progress, total)]}

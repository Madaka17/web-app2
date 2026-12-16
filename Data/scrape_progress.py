# -*- coding: utf-8 -*-
"""Single-line progress bar for the scrapers.

On a TTY the line is rewritten in place with a carriage return. Otherwise a
new line is written at most every THROTTLE seconds (and always on close).
"""

import sys
import time
from collections import deque

BAR_W = 20
WINDOW = 60.0      # seconds for the pages/min rate
THROTTLE = 10.0    # seconds between lines when not a TTY


def _dur(sec, eta=False):
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if eta:
        return f"{h}h{m:02d}m" if h else f"{m}m"
    return f"{m}m{s:02d}s"


class Progress:
    def __init__(self, site, total_jobs, stream=None, clock=None):
        self.site = site
        self.total_jobs = total_jobs
        self.stream = stream if stream is not None else sys.stdout
        self._clock = clock or time.monotonic
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.t0 = self._clock()

        self.jobs_done = 0          # finished + skipped
        self.fin_run_n = 0          # finished jobs that were actually run
        self.fin_pages = 0
        self.fin_totals = 0
        self.fin_unknown = 0        # run jobs (finished) without a known total
        self.cur_active = False
        self.job = ""
        self.cur_total = None
        self.cur_pages = 0
        self.listings = 0
        self._times = deque()
        self._last_write = None
        self._last_len = 0

    # ------------------------------------------------------------ events
    def start_job(self, job, total_pages):
        self.job = job
        self.cur_total = total_pages
        self.cur_pages = 0
        self.cur_active = True
        self._emit()

    def skip_job(self):
        """A job already finished in an earlier run."""
        self.jobs_done += 1
        self._emit()

    def page_done(self, unique_listings):
        self.cur_pages += 1
        self.listings = unique_listings
        self._times.append(self._clock())
        self._emit()

    def job_done(self):
        if self.cur_active:
            self.fin_run_n += 1
            self.fin_pages += self.cur_pages
            if self.cur_total is None:
                self.fin_unknown += 1
            else:
                self.fin_totals += self.cur_total
        self.jobs_done += 1
        self.cur_active = False
        self.cur_total = None
        self.cur_pages = 0
        self._emit()

    def note(self, msg):
        """Print a message above the bar without leaving the bar garbled."""
        if self.tty:
            self.stream.write("\r" + " " * self._last_len + "\r")
            self._last_len = 0
        self.stream.write(msg + "\n")
        self.stream.flush()

    def close(self):
        line = self.render()
        if self.tty:
            self.stream.write("\r" + line + " " * max(0, self._last_len - len(line)) + "\n")
        else:
            self.stream.write(line + "\n")
        self.stream.flush()
        self._last_len = 0

    # ----------------------------------------------------------- render
    def _rate(self, now):
        while self._times and self._times[0] < now - WINDOW:
            self._times.popleft()
        window = min(WINDOW, max(now - self.t0, 1.0))
        return len(self._times) * 60.0 / window

    def _progress(self):
        """Return (fraction 0..1, eta_seconds or None, is_page_based)."""
        cur_pages = self.cur_pages if self.cur_active else 0
        cur_total = self.cur_total if self.cur_active else None
        run_started = self.fin_run_n + (1 if self.cur_active else 0)
        remaining = max(0, self.total_jobs - self.jobs_done - (1 if self.cur_active else 0))
        known = self.fin_unknown == 0 and (not self.cur_active or cur_total is not None)
        if known and run_started > 0:
            tot_sum = self.fin_totals + (cur_total or 0)
            avg = tot_sum / run_started
            denom = tot_sum + avg * remaining
            num = self.fin_pages + cur_pages
            frac = min(1.0, num / denom) if denom > 0 else 0.0
            rate = self._rate(self._clock())
            eta = (denom - num) * 60.0 / rate if rate > 0 else None
            return frac, eta
        cur_frac = min(1.0, cur_pages / cur_total) if cur_total else 0.0
        frac = (self.jobs_done + cur_frac) / self.total_jobs if self.total_jobs else 1.0
        frac = min(1.0, frac)
        elapsed = self._clock() - self.t0
        eta = elapsed * (1 - frac) / frac if frac > 0 else None
        return frac, eta

    def render(self):
        now = self._clock()
        frac, eta = self._progress()
        filled = int(frac * BAR_W)
        bar = "█" * filled + "░" * (BAR_W - filled)
        job_no = min(self.total_jobs, self.jobs_done + 1) if self.cur_active else self.jobs_done
        cur_pages = self.cur_pages if self.cur_active else 0
        tot = str(self.cur_total) if (self.cur_active and self.cur_total is not None) else "?"
        eta_s = "?" if eta is None else _dur(eta, eta=True)
        return (
            f"[{bar}] {frac * 100:3.0f}% งาน {job_no}/{self.total_jobs} | "
            f"{self.job[:24]} หน้า {cur_pages}/{tot} | {self.listings:,} รายการ | "
            f"{round(self._rate(now))}/นาที | {_dur(now - self.t0)} เหลือ ~{eta_s}"
        )

    def _emit(self):
        line = self.render()
        if self.tty:
            pad = " " * max(0, self._last_len - len(line))
            self.stream.write("\r" + line + pad)
            self.stream.flush()
            self._last_len = len(line)
            return
        now = self._clock()
        if self._last_write is None or now - self._last_write >= THROTTLE:
            self.stream.write(line + "\n")
            self.stream.flush()
            self._last_write = now

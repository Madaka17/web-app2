"""Live progress window for the OpenPlot training job (tails train.log). Stdlib only."""
import re
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

DEFAULT_STEPS = [
    ("load + clean", 110), ("build fit frame", 40), ("build val/test views", 10),
    ("train CatBoost", 385), ("train LightGBM", 25), ("train XGBoost", 60),
    ("pick weights", 2), ("score test", 5), ("refit serve: build frame", 45),
    ("refit serve: train CatBoost", 450), ("refit serve: train LightGBM", 30),
    ("refit serve: train XGBoost", 70), ("write bundle", 30),
]
DEFAULT_NAMES = [n for n, _ in DEFAULT_STEPS]
AVG_W = sum(w for _, w in DEFAULT_STEPS) / len(DEFAULT_STEPS)

DONE_RE = re.compile(r"^\[(\d+)/(\d+)\]\s+✓\s+([^(]*[^(\s])\s*(?:\((\d+)m(\d+)s\).*)?$")
START_RE = re.compile(r"^\[(\d+)/(\d+)\]\s+▶\s+(.+?)\s*$")
UPDATE_RE = re.compile(r"^\[(\d+)/(\d+)\]\s+(.+?)\s+(\d+)% \|(.*)$")
ETA_RE = re.compile(r"ETA (\d+)m(\d+)s")

BG, PANEL, FG, DIM, ACCENT, RED = "#1e1e1e", "#2a2a2a", "#e6e6e6", "#8a8a8a", "#2F8FE0", "#e06060"


def weight(i):
    return DEFAULT_STEPS[i - 1][1] if i <= len(DEFAULT_STEPS) else AVG_W


def parse_log(text):
    """Pure: parse train.log text into a progress state dict."""
    total, names, done, pct, eta_by_idx = None, {}, {}, {}, {}
    for raw in text.splitlines():
        line = raw.strip()
        m = DONE_RE.match(line)
        if m:
            i, total = int(m.group(1)), int(m.group(2))
            names[i] = m.group(3).strip()
            done[i] = int(m.group(4)) * 60 + int(m.group(5)) if m.group(4) else 0
            continue
        m = UPDATE_RE.match(line)
        if m:
            i, total = int(m.group(1)), int(m.group(2))
            names.setdefault(i, m.group(3).strip())
            pct[i] = int(m.group(4))
            e = ETA_RE.search(m.group(5))
            if e:
                eta_by_idx[i] = int(e.group(1)) * 60 + int(e.group(2))
            continue
        m = START_RE.match(line)
        if m:
            i, total = int(m.group(1)), int(m.group(2))
            names.setdefault(i, m.group(3).strip())
    total = total or len(DEFAULT_STEPS)
    error = "Traceback" in text
    open_steps = [i for i in names if i not in done]
    cur = max(open_steps) if open_steps else None
    total_w = sum(weight(i) for i in range(1, total + 1))
    done_w = sum(weight(i) for i in done)
    act = sum(done.values())
    factor = act / done_w if done and done_w else 1.0
    cur_frac = (pct.get(cur, 0) / 100) if cur else 0.0
    overall = (done_w + (weight(cur) * cur_frac if cur else 0)) / total_w

    if error:
        status = "error"
    elif not names:
        status = "waiting"
    elif len(done) >= total:
        status = "done"
    else:
        status = "running"
    if status == "done":
        overall, eta = 1.0, 0.0
    elif cur is not None:
        tail = sum(weight(i) for i in range(cur + 1, total + 1))
        if cur in eta_by_idx:
            eta = eta_by_idx[cur] + tail * factor
        else:
            eta = (weight(cur) * (1 - cur_frac) + tail) * factor
    else:
        eta = (total_w - done_w) * factor

    steps = {}
    for i in range(1, total + 1):
        name = names.get(i) or (DEFAULT_NAMES[i - 1] if i <= len(DEFAULT_NAMES) else f"step {i}")
        st = "done" if i in done else ("current" if i == cur else "pending")
        steps[i] = {"name": name, "weight": weight(i), "status": st,
                    "secs": done.get(i), "pct": pct.get(i) if i == cur else None}
    return {"status": status, "total": total, "steps": steps, "current": cur,
            "overall": overall, "elapsed": act, "eta": eta, "error": error}


def fmt_secs(s):
    s = int(round(s))
    m, r = divmod(s, 60)
    return f"{m}m{r:02d}s" if m else f"{r}s"


class App:
    def __init__(self, root, path):
        self.root, self.path, self.mode = root, Path(path), None
        root.title("OpenPlot training")
        root.geometry("520x460")
        root.configure(bg=BG)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Accent.Horizontal.TProgressbar", troughcolor=PANEL,
                        background=ACCENT, bordercolor=PANEL, lightcolor=ACCENT, darkcolor=ACCENT)
        pad = dict(padx=16, anchor="w")
        tk.Label(root, text=str(self.path), bg=BG, fg=DIM, font=("Segoe UI", 8)).pack(pady=(10, 0), **pad)
        self.overall_lbl = tk.Label(root, bg=BG, fg=FG, font=("Segoe UI", 11))
        self.overall_lbl.pack(pady=(8, 2), **pad)
        self.overall_bar = ttk.Progressbar(root, style="Accent.Horizontal.TProgressbar",
                                           maximum=100, length=488)
        self.overall_bar.pack(padx=16)
        self.step_lbl = tk.Label(root, bg=BG, fg=FG, font=("Segoe UI", 10))
        self.step_lbl.pack(pady=(12, 2), **pad)
        self.step_bar = ttk.Progressbar(root, style="Accent.Horizontal.TProgressbar",
                                        maximum=100, length=488)
        self.step_bar.pack(padx=16)
        self.list = tk.Text(root, height=14, width=58, bg=PANEL, fg=FG, relief="flat",
                            font=("Consolas", 10), state="disabled")
        self.list.pack(pady=(12, 6), padx=16)
        self.status_lbl = tk.Label(root, bg=BG, fg=FG, font=("Segoe UI", 10))
        self.status_lbl.pack(pady=(0, 8), **pad)
        self.poll()

    def set_step_mode(self, indeterminate):
        want = "ind" if indeterminate else "det"
        if want == self.mode:
            return
        if self.mode == "ind":
            self.step_bar.stop()
        self.step_bar.configure(mode="indeterminate" if indeterminate else "determinate")
        if indeterminate:
            self.step_bar.start(12)
        self.mode = want

    def poll(self):
        text = None
        if self.path.exists():
            try:
                text = self.path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = None
        self.render(parse_log(text) if text is not None else None)
        self.root.after(2000, self.poll)

    def render(self, st):
        if st is None:
            self.overall_lbl.config(text="ทั้งหมด 0%")
            self.overall_bar.config(value=0)
            self.step_lbl.config(text="—")
            self.set_step_mode(False)
            self.step_bar.config(value=0)
            self._list("")
            self.status_lbl.config(text="รอ log…", fg=DIM)
            return
        eta_txt = "เสร็จแล้ว" if st["status"] == "done" else f"เหลือประมาณ {int(st['eta'] // 60)}m"
        self.overall_lbl.config(text=f"ทั้งหมด {round(st['overall'] * 100)}%  ·  "
                                     f"ผ่านไป {fmt_secs(st['elapsed'])}  ·  {eta_txt}")
        self.overall_bar.config(value=st["overall"] * 100)
        cur = st["current"]
        if st["status"] == "done":
            self.set_step_mode(False)
            self.step_bar.config(value=100)
            self.step_lbl.config(text=f"ขั้น {st['total']}/{st['total']}: ทุกขั้นเสร็จแล้ว")
        elif cur is None:
            self.set_step_mode(False)
            self.step_bar.config(value=0)
            self.step_lbl.config(text="—")
        else:
            s = st["steps"][cur]
            if s["pct"] is None:
                self.set_step_mode(True)
                self.step_lbl.config(text=f"ขั้น {cur}/{st['total']}: {s['name']}")
            else:
                self.set_step_mode(False)
                self.step_bar.config(value=s["pct"])
                self.step_lbl.config(text=f"ขั้น {cur}/{st['total']}: {s['name']}  {s['pct']}%")
        lines = []
        for i in range(1, st["total"] + 1):
            s = st["steps"][i]
            if s["status"] == "done":
                lines.append(f"✓ {s['name']:<26} {fmt_secs(s['secs'])}")
            elif s["status"] == "current":
                tail = f" {s['pct']}%" if s["pct"] is not None else ""
                lines.append(f"▶ {s['name']:<26}{tail}")
            else:
                lines.append(f"· {s['name']}")
        self._list("\n".join(lines))
        labels = {"done": ("เสร็จแล้ว ✓", FG), "error": ("เกิด error — ดู train.log", RED),
                  "waiting": ("รอ log…", DIM), "running": ("กำลังเทรน…", FG)}
        text, color = labels[st["status"]]
        self.status_lbl.config(text=text, fg=color)

    def _list(self, content):
        self.list.config(state="normal")
        self.list.delete("1.0", "end")
        self.list.insert("1.0", content)
        self.list.config(state="disabled")


def main():
    default = Path(__file__).parent / "models_2026-12" / "train.log"
    path = sys.argv[1] if len(sys.argv) > 1 else default
    root = tk.Tk()
    App(root, path)
    root.mainloop()


if __name__ == "__main__":
    main()

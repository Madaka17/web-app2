"""plan_ocr.status(): whether OCR can run, and why not. No network, no real model."""
import sys
from pathlib import Path

import plan_ocr


def _model_dir(tmp_path: Path, *, with_det: bool) -> Path:
    d = tmp_path / "OpenThai2.1-OCR-Text"
    d.mkdir()
    if with_det:
        (d / "det.onnx").write_bytes(b"x")
    return d


def test_status_ready_returns_true_and_model_dir(tmp_path, monkeypatch):
    d = _model_dir(tmp_path, with_det=True)
    monkeypatch.setattr(plan_ocr, "OCR_DIR", d)
    monkeypatch.setitem(sys.modules, "onnxruntime", object())

    ok, detail = plan_ocr.status()

    assert ok is True
    assert detail == str(d)
    assert plan_ocr.available() is True


def test_status_reports_model_missing(tmp_path, monkeypatch):
    d = _model_dir(tmp_path, with_det=False)
    monkeypatch.setattr(plan_ocr, "OCR_DIR", d)
    monkeypatch.setitem(sys.modules, "onnxruntime", object())

    assert plan_ocr.status() == (False, "model missing")
    assert plan_ocr.available() is False


def test_status_reports_onnxruntime_not_installed(tmp_path, monkeypatch):
    d = _model_dir(tmp_path, with_det=True)
    monkeypatch.setattr(plan_ocr, "OCR_DIR", d)
    # A None entry in sys.modules makes `import onnxruntime` raise ImportError.
    monkeypatch.setitem(sys.modules, "onnxruntime", None)

    assert plan_ocr.status() == (False, "onnxruntime not installed")
    assert plan_ocr.available() is False

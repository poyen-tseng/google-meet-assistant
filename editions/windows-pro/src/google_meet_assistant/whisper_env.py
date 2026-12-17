"""Shared faster-whisper loader: registers the pip-installed CUDA/cuDNN DLLs and picks GPU or CPU."""
from __future__ import annotations

import os
import sys
from pathlib import Path

MODEL_NAME = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
MODEL_DIR = Path(__file__).resolve().parent / "whisper_models"


def _register_cuda_dlls() -> None:
    site = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for sub in ("cublas", "cudnn", "cuda_nvrtc"):
        b = site / sub / "bin"
        if b.is_dir():
            os.add_dll_directory(str(b))
            os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")


def load_model(device: str | None = None):
    _register_cuda_dlls()
    from faster_whisper import WhisperModel
    import ctranslate2

    if device is None:
        device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    compute = "float16" if device == "cuda" else "int8"
    try:
        return WhisperModel(MODEL_NAME, device=device, compute_type=compute, download_root=str(MODEL_DIR)), device
    except Exception:
        if device == "cuda":
            return WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", download_root=str(MODEL_DIR)), "cpu"
        raise

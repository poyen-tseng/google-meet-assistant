"""Live meeting transcription: WASAPI loopback of the default speaker -> energy segmenter ->
ASR (GPU) -> POST to meet_bridge /caption (source="whisper").

ASR backend: --backend qwen3|whisper (start_whisper.ps1 passes meet_config.json "asr.backend").
  qwen3   : Qwen3-ASR-1.7B (run with .venv_qwen); output converted to Traditional Chinese (OpenCC s2twp).
            If it cannot load, this process relaunches itself with .venv + faster-whisper and exits.
  whisper : faster-whisper (run with .venv).
Env overrides: WHISPER_MODEL (large-v3-turbo), WHISPER_LANG (zh; "auto" = detect),
WHISPER_PROMPT (extra names/terms), WHISPER_DEVICE_MATCH (substring of loopback device name).
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pyaudiowpatch as pa

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

BRIDGE = "http://127.0.0.1:18765/caption"
LOG = BASE_DIR / "meet_whisper.log"
PID_FILE = BASE_DIR / "meet_whisper.pid"
STATUS_FILE = BASE_DIR / "meet_whisper_status.json"
QWEN_MODEL_DIR = BASE_DIR / "whisper_models" / "Qwen3-ASR-1.7B"

SR = 16000
FRAME_S = 0.03
MIN_SPEECH_S = 0.4
END_SILENCE_S = 0.7
MAX_SEG_S = 12.0
PRE_ROLL_S = 0.3

LANG = os.environ.get("WHISPER_LANG", "zh")
CONFIG_FILE = BASE_DIR / "meet_config.json"


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def participant_names(cfg: dict) -> list[str]:
    names = [str(cfg.get("assistant_name") or "小助手").strip()]
    al = cfg.get("assistant_aliases") or []
    names += [str(a).strip() for a in ([al] if isinstance(al, str) else al) if str(a).strip() and str(a).strip() not in names]
    extra = (cfg.get("asr") or {}).get("speaker_names") or []
    for n in ([extra] if isinstance(extra, str) else extra):
        s = str(n).strip()
        if s and s not in names:
            names.append(s)
    return names


def build_prompt() -> str:
    names = participant_names(load_config())
    return f"以下是繁體中文的會議逐字稿。與會者：{'、'.join(names)}。" + os.environ.get("WHISPER_PROMPT", "")


def build_context() -> str:
    """Qwen3-ASR context (system prompt): names and domain terms to bias recognition."""
    cfg = load_config()
    terms = (cfg.get("asr") or {}).get("context_terms") or []
    parts = ["會議語言：台灣華語（繁體中文），夾雜英文術語。", "人名：" + "、".join(participant_names(cfg)) + "。"]
    if terms:
        parts.append("常用術語：" + "、".join(str(t) for t in terms) + "。")
    extra = os.environ.get("WHISPER_PROMPT", "")
    return "".join(parts) + extra


# Typical Whisper hallucinations on silence/music.
HALLUCINATION = re.compile(
    r"^(謝謝(大家|觀看|收看|聆聽)?[。!！]*|請不吝點贊.*|字幕(由|提供).*|.*訂閱.*頻道.*|(嗯|啊|呃)[。，]*|Thank you\.?|you)$"
    r"|作詞|作曲|編曲|李宗盛|中文字幕|字幕志願者|明鏡與點點|MING PAO|Amara\.org",
    re.I,
)
# Degenerate repetition such as "CNNNNNNNN..." or "的的的的的的的的".
REPEAT_RUN = re.compile(r"(.)\1{7,}")
PERCENT = re.compile(r"([0-9零一二三四五六七八九十百點.]+)\s*(?:帕|趴|percent)", re.I)


def clean_text(text: str) -> str:
    return REPEAT_RUN.sub(r"\1", text).strip()


def log(msg: str) -> None:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")


STATUS = {"pid": os.getpid(), "started": datetime.now(timezone.utc).isoformat(), "segments": 0,
          "last_text": None, "last_ts": None, "device": None, "model_device": None, "errors": 0}


def write_status() -> None:
    try:
        STATUS_FILE.write_text(json.dumps(STATUS, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------- ASR backends

class WhisperBackend:
    name = "whisper"

    def __init__(self) -> None:
        import whisper_env
        self.model, self.device = whisper_env.load_model()
        self.label = f"{self.device}/{whisper_env.MODEL_NAME}"

    def transcribe(self, audio: np.ndarray) -> str:
        segs, _ = self.model.transcribe(audio, language=None if LANG == "auto" else LANG,
                                        initial_prompt=build_prompt(), vad_filter=True, beam_size=5,
                                        condition_on_previous_text=False)
        return "".join(s.text.strip() for s in segs if s.no_speech_prob < 0.6 and s.avg_logprob > -1.2)


class QwenBackend:
    name = "qwen3"

    def __init__(self) -> None:
        import torch
        from opencc import OpenCC
        from qwen_asr import Qwen3ASRModel
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA not available")
        if not (QWEN_MODEL_DIR / "config.json").is_file():
            raise RuntimeError(f"model not found: {QWEN_MODEL_DIR}")
        self.model = Qwen3ASRModel.from_pretrained(str(QWEN_MODEL_DIR), dtype=torch.bfloat16, device_map="cuda:0",
                                                   max_inference_batch_size=4, max_new_tokens=256)
        # s2tw (characters only); s2twp would also swap phrases, e.g. 循环 -> 迴圈, 数据 -> 資料.
        self.cc = OpenCC("s2tw")
        self.device = "cuda"
        self.label = f"cuda/{QWEN_MODEL_DIR.name}"
        self.transcribe(np.zeros(SR, dtype=np.float32))  # warm-up

    def transcribe(self, audio: np.ndarray) -> str:
        # Forcing "Chinese" stops noise/music being decoded as English gibberish; English terms still come through.
        lang = (load_config().get("asr") or {}).get("language", "Chinese") or None
        res = self.model.transcribe(audio=(audio.astype(np.float32), SR), context=build_context(), language=lang)
        text = (res[0].text if res else "") or ""
        text = self.cc.convert(text.strip())
        # "五十帕" / "50趴" / "6.45 percent" -> percent sign.
        return PERCENT.sub(r"\1%", text)


def relaunch_with_whisper(reason: str) -> None:
    py = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
    log(f"qwen3 unavailable ({reason}); falling back to faster-whisper")
    subprocess.Popen([str(py), "-u", str(BASE_DIR / "meet_whisper.py"), "--backend", "whisper"], cwd=str(BASE_DIR),
                     creationflags=0x00000008 | 0x00000200 | 0x08000000, close_fds=True)


def pick_backend() -> str:
    if "--backend" in sys.argv:
        i = sys.argv.index("--backend")
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return str((load_config().get("asr") or {}).get("backend") or "whisper")


# ---------------------------------------------------------------- capture

def to_16k_mono(raw: bytes, channels: int, rate: int) -> np.ndarray:
    a = np.frombuffer(raw, dtype=np.float32)
    if channels > 1:
        a = a.reshape(-1, channels).mean(axis=1)
    if rate == SR:
        return a
    if rate % SR == 0:  # 48k -> 16k: box filter + decimate
        k = rate // SR
        n = len(a) // k * k
        return a[:n].reshape(-1, k).mean(axis=1)
    x_new = np.arange(0, len(a), rate / SR)
    return np.interp(x_new, np.arange(len(a)), a).astype(np.float32)


def open_loopback(p: pa.PyAudio):
    match = os.environ.get("WHISPER_DEVICE_MATCH", "").lower()
    dev = None
    if match:
        for d in p.get_loopback_device_info_generator():
            if match in d["name"].lower():
                dev = d
                break
    if dev is None:
        dev = p.get_default_wasapi_loopback()
    ch = int(dev["maxInputChannels"])
    rate = int(dev["defaultSampleRate"])
    stream = p.open(format=pa.paFloat32, channels=ch, rate=rate, input=True,
                    input_device_index=dev["index"], frames_per_buffer=int(rate * FRAME_S))
    return stream, dev["name"], ch, rate


def capture_loop(seg_q: "queue.Queue[tuple[np.ndarray, float]]", stop: threading.Event) -> None:
    p = pa.PyAudio()
    while not stop.is_set():
        try:
            stream, name, ch, rate = open_loopback(p)
        except Exception as exc:
            log(f"open loopback failed: {exc}")
            STATUS["errors"] += 1
            time.sleep(5)
            continue
        STATUS["device"] = name
        write_status()
        log(f"capturing {name} ch={ch} rate={rate}")
        frame_n = int(rate * FRAME_S)
        noise = 0.003
        pre: list[np.ndarray] = []
        seg: list[np.ndarray] = []
        speech_s = silence_s = 0.0
        seg_start = 0.0
        try:
            while not stop.is_set():
                f = to_16k_mono(stream.read(frame_n, exception_on_overflow=False), ch, rate)
                rms = float(np.sqrt(np.mean(f * f))) if len(f) else 0.0
                thr = max(0.006, noise * 3.0)
                voiced = rms > thr
                if not voiced and not seg:
                    noise = 0.98 * noise + 0.02 * rms
                if seg:
                    seg.append(f)
                    if voiced:
                        speech_s += FRAME_S
                        silence_s = 0.0
                    else:
                        silence_s += FRAME_S
                    dur = len(seg) * FRAME_S
                    if silence_s >= END_SILENCE_S or dur >= MAX_SEG_S:
                        if speech_s >= MIN_SPEECH_S:
                            seg_q.put((np.concatenate(seg), seg_start))
                        seg, pre = [], []
                        speech_s = silence_s = 0.0
                elif voiced:
                    seg = pre + [f]
                    seg_start = time.time() - len(seg) * FRAME_S
                    speech_s, silence_s = FRAME_S, 0.0
                else:
                    pre.append(f)
                    if len(pre) * FRAME_S > PRE_ROLL_S:
                        pre.pop(0)
        except Exception as exc:
            log(f"capture error, reopening: {type(exc).__name__}: {exc}")
            STATUS["errors"] += 1
        finally:
            try:
                stream.close()
            except Exception:
                pass
        time.sleep(1)


def post(items: list[dict]) -> None:
    req = urllib.request.Request(BRIDGE, data=json.dumps({"items": items}, ensure_ascii=False).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as exc:
        log(f"bridge post failed: {exc}")
        STATUS["errors"] += 1


def main() -> None:
    PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    want = pick_backend()
    if want == "qwen3":
        try:
            backend = QwenBackend()
        except Exception as exc:
            relaunch_with_whisper(f"{type(exc).__name__}: {exc}")
            return
    else:
        backend = WhisperBackend()
    STATUS["model_device"] = backend.label
    STATUS["backend"] = backend.name
    write_status()
    log(f"model loaded ({backend.name}: {backend.label})")
    seg_q: "queue.Queue[tuple[np.ndarray, float]]" = queue.Queue()
    stop = threading.Event()
    threading.Thread(target=capture_loop, args=(seg_q, stop), daemon=True).start()
    n = 0
    while True:
        audio, t_start = seg_q.get()
        t0 = time.time()
        try:
            text = clean_text(backend.transcribe(audio))
        except Exception as exc:
            log(f"transcribe error: {type(exc).__name__}: {exc}")
            STATUS["errors"] += 1
            continue
        STATUS["last_latency_s"] = round(time.time() - t0, 2)
        if not text or HALLUCINATION.search(text):
            continue
        n += 1
        ts = datetime.fromtimestamp(t_start, timezone.utc).isoformat()
        post([{"id": f"whisper-{int(t_start * 1000)}-{n}", "text": text, "ts": ts,
               "is_final": True, "source": "whisper"}])
        STATUS.update(segments=STATUS["segments"] + 1, last_text=text, last_ts=ts)
        write_status()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"fatal: {type(exc).__name__}: {exc}")
        raise

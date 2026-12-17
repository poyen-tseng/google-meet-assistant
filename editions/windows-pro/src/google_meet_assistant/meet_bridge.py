"""Shared Google Meet caption bridge + JEV TypeSafe decision judge + OpenBot webhook trigger."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import os
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import decision_engine  # noqa: E402
from decision_engine import (  # noqa: E402
    CONFIG_FILE,
    DEFAULT_ASSISTANT_NAME,
    DEFAULT_MEETING_URL,
    VAULT_KEY_PATHS,
    build_jev_questions,
    get_assistant_name,
    get_assistant_names,
    get_meeting_url,
    load_typesafe_key,
    read_config,
)

def get_webhook_url() -> str:
    env_url = os.environ.get("OPENBOT_WEBHOOK_URL", "").strip()
    if env_url:
        return env_url
    cfg = read_config()
    return str(cfg.get("webhook_url") or (cfg.get("openbot") or {}).get("webhook_url") or "").strip()


def mentions_assistant(text: str) -> bool:
    return any(n in text for n in get_assistant_names())


def _parse_iso_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def recently_addressed_by_speaker(
    speaker: str,
    recent: list[dict[str, Any]],
    ref_ts: str | None = None,
    window_s: float = 15.0,
) -> bool:
    """True if the same speaker addressed the assistant by name in recent captions within window_s."""
    ref_dt = _parse_iso_ts(ref_ts) or datetime.now(timezone.utc)
    for item in recent or []:
        if not isinstance(item, dict):
            continue
        if (item.get("speaker") or "") != speaker:
            continue
        if not mentions_assistant(str(item.get("text") or "")):
            continue
        item_dt = _parse_iso_ts(item.get("ts"))
        if item_dt is None:
            continue
        diff = (ref_dt - item_dt).total_seconds()
        if -2.0 <= diff <= window_s:
            return True
    return False


def get_high_confidence_noul_threshold() -> float:
    try:
        return float(decision_engine.get_decision_config().get("high_confidence_noul_threshold", HIGH_CONFIDENCE_NOUL_THRESHOLD))
    except Exception:
        return HIGH_CONFIDENCE_NOUL_THRESHOLD


def compute_should_trigger(
    speaker: str,
    text: str,
    recent: list[dict[str, Any]],
    decision: dict[str, Any],
    ref_ts: str | None = None,
) -> bool:
    noul = decision.get("should_call_assistant")
    intent = decision.get("intent")
    conf = decision.get("intent_confidence", 0.0) or 0.0
    addressed = mentions_assistant(text) or recently_addressed_by_speaker(speaker, recent, ref_ts=ref_ts)
    hi_thresh = get_high_confidence_noul_threshold()
    high_conf_unaddressed = (
        noul is not None
        and noul >= hi_thresh
        and intent in {"direct_question_to_us", "action_request"}
    )
    return bool(
        (noul is not None and noul >= NOUL_TRIGGER_THRESHOLD and addressed)
        or (intent in {"direct_question_to_us", "action_request"} and conf >= CHOICE_TRIGGER_CONFIDENCE and addressed)
        or high_conf_unaddressed
    )


STATE_FILE = BASE_DIR / "meet_captions_state.json"
CAPTIONS_LOG = BASE_DIR / "meet_captions.jsonl"
DECISIONS_LOG = BASE_DIR / "jev_decisions.jsonl"
BRIDGE_LOG = BASE_DIR / "meet_bridge.log"

JEV_MODEL = "jev-1.13.0"
JEV_TIMEOUT_S = 8.0
NOUL_TRIGGER_THRESHOLD = 0.70
HIGH_CONFIDENCE_NOUL_THRESHOLD = 0.85
CHOICE_TRIGGER_CONFIDENCE = 0.80
DEBOUNCE_SECONDS = 1.3
MAX_WAIT_SECONDS = 6.0
WHISPER_ACTIVE_WINDOW_S = 20.0  # captions are hint-only only while Whisper is actually transcribing
SPEAKER_HINT_WINDOW_S = 10.0
NOTES_INTERVAL_S = 180.0  # at most one notes.tick per 3 min, only when new captions exist
NOTES_CURSOR = BASE_DIR / "notes_cursor.json"


VARIANT_FILE = BASE_DIR / "webhook_sign_variant.txt"


def get_webhook_secret() -> str:
    """Read the secret fresh on every call: the Windows User env var (registry) wins, so a
    newly saved secret takes effect without restarting the bridge."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            val, _ = winreg.QueryValueEx(k, "OPENBOT_WEBHOOK_SECRET")
            val = str(val).strip().strip('"').strip("'").strip()
            if val:
                return val
    except OSError:
        pass
    return os.environ.get("OPENBOT_WEBHOOK_SECRET", "").strip().strip('"').strip("'").strip()


def _decode_whsec(secret: str) -> bytes | None:
    if not secret.startswith("whsec_"):
        return None
    raw = secret[len("whsec_"):]
    for cand in (raw, raw.replace("-", "+").replace("_", "/")):
        try:
            return base64.b64decode(cand + "=" * (-len(cand) % 4), validate=True)
        except Exception:
            continue
    return None


def available_variants(secret: str) -> list[str]:
    # openbot_*: x-openbot-* headers, hex HMAC-SHA256 over "<ts>.<delivery id>.<body>" (documented format).
    variants = ["openbot_full"]
    if secret.startswith("whsec_"):
        variants.append("openbot_nopfx")
        if _decode_whsec(secret) is not None:
            variants += ["openbot_b64", "stdwebhooks"]
    return variants


def sign_headers(variant: str, secret: str, ts_sec: str, delivery_id: str, body: bytes) -> dict[str, str]:
    if variant == "stdwebhooks":
        key = _decode_whsec(secret) or b""
        msg = f"{delivery_id}.{ts_sec}.".encode("utf-8") + body
        sig = base64.b64encode(hmac.new(key, msg, hashlib.sha256).digest()).decode("ascii")
        return {"Content-Type": "application/json", "webhook-id": delivery_id,
                "webhook-timestamp": ts_sec, "webhook-signature": f"v1,{sig}"}
    if variant == "openbot_b64":
        key = _decode_whsec(secret) or b""
    elif variant == "openbot_nopfx":
        key = secret[len("whsec_"):].encode("utf-8")
    else:
        key = secret.encode("utf-8")
    msg = f"{ts_sec}.{delivery_id}.".encode("utf-8") + body
    sig = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "x-openbot-timestamp": ts_sec,
            "x-openbot-delivery-id": delivery_id, "x-openbot-signature": f"sha256={sig}"}


def read_cached_variant() -> str:
    try:
        return VARIANT_FILE.read_text(encoding="ascii").strip()
    except OSError:
        return ""


def write_cached_variant(variant: str) -> None:
    try:
        VARIANT_FILE.write_text(variant, encoding="ascii")
    except OSError:
        pass


def log_msg(msg: str) -> None:
    ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(BRIDGE_LOG, "a", encoding="utf-8") as f:
        f.write(f"[{ts_str}] {msg}\n")


def load_state() -> dict[str, Any]:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"seq": 0, "utterances": {}}


def save_state(state: dict[str, Any]) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


class CaptionCoordinator:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state = load_state()
        self.timers: dict[str, threading.Timer] = {}
        self.first_pending_at: dict[str, float] = {}
        self.last_whisper_at = 0.0
        self.speaker_hint: tuple[str, float] = ("", 0.0)
        self.last_notes_tick: dict[str, Any] | None = None
        self.slide_wanted = True  # one image at the start of each notes section
        self.presence: dict[str, Any] | None = None
        key = load_typesafe_key()
        if key:
            os.environ["TYPESAFE_API_KEY"] = key

    def ingest_caption(self, cap_id: str, speaker: str, text: str, ts_iso: str, is_final: bool = False) -> dict[str, Any]:
        text = text.strip()
        speaker = (speaker or "未知發言者").strip()
        if not text:
            return {"accepted": False, "reason": "empty"}

        now = time.time()
        with self.lock:
            utts = self.state["utterances"]
            entry = utts.get(cap_id)
            if entry is None:
                self.state["seq"] += 1
                entry = {
                    "seq": self.state["seq"],
                    "id": cap_id,
                    "speaker": speaker,
                    "text": text,
                    "first_ts": ts_iso,
                    "last_ts": ts_iso,
                    "evaluated_text": "",
                    "triggered": False,
                    "triggered_len": 0,
                    "last_trigger_ts": 0.0,
                }
                utts[cap_id] = entry
            else:
                if entry["text"] == text and entry["speaker"] == speaker and not is_final:
                    return {"accepted": True, "unchanged": True, "seq": entry["seq"]}
                entry["speaker"] = speaker
                entry["text"] = text
                entry["last_ts"] = ts_iso

            save_state(self.state)

            if cap_id in self.timers:
                self.timers[cap_id].cancel()

            first_pend = self.first_pending_at.setdefault(cap_id, now)
            ends_sentence = text.endswith(("。", "？", "！", "?", "!", "."))
            delay = 0.05 if is_final else (0.5 if ends_sentence else DEBOUNCE_SECONDS)
            if now - first_pend >= MAX_WAIT_SECONDS:
                delay = 0.05

            t = threading.Timer(delay, self.evaluate_utterance, args=(cap_id, True))
            t.daemon = True
            self.timers[cap_id] = t
            t.start()
            return {"accepted": True, "seq": entry["seq"]}

    def evaluate_utterance(self, cap_id: str, allow_webhook: bool = True) -> dict[str, Any]:
        with self.lock:
            self.first_pending_at.pop(cap_id, None)
            self.timers.pop(cap_id, None)
            utts = self.state["utterances"]
            entry = utts.get(cap_id)
            if entry is None:
                return {"error": "not_found"}
            text = entry["text"]
            if text == entry.get("evaluated_text", ""):
                return {"skipped": "already_evaluated"}
            speaker = entry["speaker"]
            seq = entry["seq"]
            trig_len = int(entry.get("triggered_len", 0) or 0)
            if trig_len > len(text):
                trig_len = 0
            eval_text = text[trig_len:].strip() if trig_len > 0 else text
            eval_end_len = len(text)
            ordered = sorted(utts.values(), key=lambda x: x["seq"])
            recent = [
                {"speaker": u["speaker"], "text": u["text"], "ts": u["last_ts"]}
                for u in ordered[-9:-1]
                if u["id"] != cap_id
            ][-8:]
            if trig_len > 0 and text[:trig_len].strip():
                recent = (recent + [{"speaker": speaker, "text": text[:trig_len].strip(), "ts": entry.get("first_ts", "")}])[-8:]
            entry["evaluated_text"] = text
            save_state(self.state)

        if not eval_text:
            return {"skipped": "no_new_text_after_trigger"}

        append_jsonl(
            CAPTIONS_LOG,
            {
                "seq": seq,
                "id": cap_id,
                "speaker": speaker,
                "text": text,
                "ts": entry["last_ts"],
            },
        )

        decision = self._call_jev(speaker=speaker, text=eval_text, recent=recent)
        should_trigger = compute_should_trigger(
            speaker=speaker,
            text=eval_text,
            recent=recent,
            decision=decision,
            ref_ts=entry.get("last_ts"),
        )

        webhook_result = {"status": "not_triggered"}
        if should_trigger and allow_webhook:
            with self.lock:
                cur = self.state["utterances"].get(cap_id)
                now = time.time()
                already_recent = cur and (now - cur.get("last_trigger_ts", 0.0) < 5.0)
                if cur and not already_recent:
                    cur["triggered"] = True
                    cur["triggered_len"] = max(int(cur.get("triggered_len", 0) or 0), eval_end_len)
                    cur["last_trigger_ts"] = now
                    save_state(self.state)
                    do_send = True
                else:
                    do_send = False
            if do_send:
                webhook_result = self._send_webhook(
                    cap_id=cap_id,
                    speaker=speaker,
                    text=eval_text,
                    recent=recent,
                    jev_info=decision,
                )
            else:
                webhook_result = {"status": "cooldown_skipped"}

        log_row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "seq": seq,
            "id": cap_id,
            "speaker": speaker,
            "text": eval_text,
            **decision,
            "should_trigger": should_trigger,
            "webhook": webhook_result,
        }
        append_jsonl(DECISIONS_LOG, log_row)
        return log_row

    def _call_jev(self, speaker: str, text: str, recent: list[dict[str, Any]]) -> dict[str, Any]:
        decision = decision_engine.judge_caption_wake(
            meeting_url=get_meeting_url(),
            assistant_names=get_assistant_names(),
            speaker=speaker,
            text=text,
            recent_captions=recent,
        )
        if decision.get("source") == "error":
            log_msg(f"Decision error: {decision.get('error')}")
        return decision

    def update_presence(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_total = body.get("total_participants")
        total: int | None = None
        if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool):
            total = int(raw_total)
        call_ended = bool(body.get("call_ended", False))
        in_call = bool(body.get("in_call", False))
        if call_ended:
            humans: int | None = 0
        elif total is not None and total >= 1:
            humans = max(0, total - 1)
        else:
            humans = None
        snap = {
            "in_call": in_call,
            "total_participants": total,
            "humans": humans,
            "call_ended": call_ended,
            "raw_label": str(body.get("raw_label") or "")[:120],
            "ts": str(body.get("ts") or datetime.now(timezone.utc).isoformat()),
            "received_at": time.time(),
        }
        with self.lock:
            self.presence = snap
        return {"ok": True, **snap}

    def _send_webhook(
        self,
        cap_id: str,
        speaker: str,
        text: str,
        recent: list[dict[str, Any]],
        jev_info: dict[str, Any],
    ) -> dict[str, Any]:
        return post_event("jev.trigger", {
            "meetingUrl": get_meeting_url(),
            "notesFile": str(notes_file_path()),
            "utteranceId": cap_id,
            "speaker": speaker,
            "text": text,
            "recentCaptions": recent,
            "jev": {
                "model": jev_info.get("model"),
                "should_call_assistant": jev_info.get("should_call_assistant"),
                "intent": jev_info.get("intent"),
                "confidence": jev_info.get("intent_confidence"),
                "latency_ms": jev_info.get("latency_ms"),
            },
        })

    def health(self) -> dict[str, Any]:
        with self.lock:
            utts = self.state["utterances"]
            last_ts = max((u["last_ts"] for u in utts.values()), default=None)
            count = len(utts)
            presence_copy = dict(self.presence) if self.presence else None
        de_cfg = decision_engine.get_decision_config()
        return {
            "ok": True,
            "pid": os.getpid(),
            "jev_available": decision_engine.is_decision_backend_available(),
            "decision_backend": de_cfg.get("caption_wake_backend", "jev"),
            "webhook_secret_set": bool(get_webhook_secret()),
            "webhook_secret_prefix_ok": get_webhook_secret().startswith("whsec_"),
            "webhook_sign_variant": read_cached_variant() or None,
            "webhook_url_set": bool(get_webhook_url()),
            "webhook_url": get_webhook_url(),
            "meeting_url": get_meeting_url(),
            "assistant_name": get_assistant_name(),
            "assistant_names": get_assistant_names(),
            "high_confidence_noul_threshold": get_high_confidence_noul_threshold(),
            "caption_count": count,
            "transcript_source": "whisper" if time.time() - self.last_whisper_at <= WHISPER_ACTIVE_WINDOW_S else "meet_captions",
            "speaker_hint": self.speaker_hint[0] or None,
            "last_caption_ts": last_ts,
            "notes_cursor": read_notes_cursor(),
            "last_notes_tick": self.last_notes_tick,
            "slides_total": len(read_slides()),
            "slides_unsent": len(unsent_slides()),
            "notes_file": str(notes_file_path()),
            "word_shortcut": (notes_file_path().parent / WORD_SHORTCUT_NAME).exists(),
            "slide_wanted": self.slide_wanted,
            "presence": presence_copy,
        }

    def build_notes_tick(self) -> dict[str, Any] | None:
        """notes.tick payload if there are captions past the notes cursor or slides not yet sent; else None."""
        with self.lock:
            max_seq = self.state.get("seq", 0)
        last_seq = read_notes_cursor()
        slides = unsent_slides()
        if max_seq <= last_seq and not slides:
            return None
        return {
            "meetingUrl": get_meeting_url(),
            "fromSeq": last_seq + 1,
            "toSeq": max(max_seq, last_seq),
            "newCaptions": max(0, max_seq - last_seq),
            "notesFile": str(notes_file_path()),
            "slides": [dict(sl, file=slide_rel_path(sl)) for sl in slides],
        }

    def send_notes_tick(self) -> dict[str, Any]:
        try:
            data = self.build_notes_tick()
        except Exception:
            self.slide_wanted = True  # a bad tick must not stop slide capture for the rest of the meeting
            raise
        if data is None:
            return {"status": "no_new_content", "notes_cursor": read_notes_cursor()}
        res = post_event("notes.tick", data)
        self.slide_wanted = True  # next section starts now: ask the page for its opening image
        if res.get("status") == "sent" and data["slides"]:
            mark_slides_sent(data["slides"][-1]["index"])
        self.last_notes_tick = {"ts": datetime.now(timezone.utc).isoformat(), "toSeq": data["toSeq"],
                                "slides": len(data["slides"]), "status": res.get("status"),
                                "http_status": res.get("http_status")}
        log_msg(f"notes.tick seq {data['fromSeq']}-{data['toSeq']} slides={len(data['slides'])}: "
                f"{res.get('status')} {res.get('http_status')}")
        return res

    def notes_tick_loop(self) -> None:
        """Every NOTES_INTERVAL_S, if there are new captions or new slides, send one notes.tick."""
        while True:
            time.sleep(NOTES_INTERVAL_S)
            try:
                self.send_notes_tick()
            except Exception as exc:
                log_msg(f"notes tick error: {type(exc).__name__}: {exc}")

    def save_slide(self, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("same"):
            self.slide_wanted = False  # presentation unchanged since the last image
            return {"ok": True, "skipped": "same_as_last"}
        url = str(body.get("dataUrl") or "")
        if not url.startswith("data:image/jpeg;base64,"):
            return {"ok": False, "error": "expected a JPEG data URL"}
        raw = base64.b64decode(url.split(",", 1)[1])
        if len(raw) > 8_000_000:
            return {"ok": False, "error": "image too large"}
        code = meeting_code()
        now = datetime.now()
        folder = day_dir(now.strftime("%Y-%m-%d")) / "slides"
        folder.mkdir(parents=True, exist_ok=True)
        name = now.strftime("%H%M%S") + ".jpg"
        (folder / name).write_bytes(raw)
        with self.lock:
            seq_at = self.state.get("seq", 0)
            idx = len(read_slides()) + 1
            row = {"index": idx, "ts": str(body.get("ts") or now.astimezone(timezone.utc).isoformat()),
                   "time": now.strftime("%H:%M:%S"), "meeting": code,
                   "file": f"slides/{name}", "path": str(folder / name),
                   "seq_at": seq_at, "label": str(body.get("label") or "")[:80]}
            append_jsonl(SLIDES_LOG, row)
        self.slide_wanted = False
        log_msg(f"slide saved {row['file']} ({len(raw)//1024} KB) at seq {seq_at}")
        return {"ok": True, **row}

SHARED_DIR = BASE_DIR.parent
SLIDES_LOG = BASE_DIR / "meet_slides.jsonl"
SLIDES_SENT = BASE_DIR / "meet_slides_sent.txt"


def meeting_code() -> str:
    return get_meeting_url().rstrip("/").split("/")[-1].split("?")[0] or "unknown"


LOCAL_NOTES_ROOT = SHARED_DIR / "meet_notes"  # fallback when the NAS is unreachable
NOTES_FILE_NAME = "會議筆記.md"


def notes_root() -> Path:
    """NAS folder from meet_config.json notes_root; local fallback if it is missing or unreachable."""
    root = str(read_config().get("notes_root") or "").strip()
    if root:
        p = Path(root)
        try:
            if p.is_dir():
                return p
        except OSError:
            pass
        log_msg(f"notes_root unreachable, using local fallback: {root}")
    return LOCAL_NOTES_ROOT


WORD_SHORTCUT_NAME = "雙擊我以輸出word.lnk"
WORD_EXE_REL = Path("_tools") / "MeetNotesToWord.exe"


def ensure_word_shortcut(d: Path) -> bool:
    """Put a "雙擊我以輸出word" shortcut in the day folder pointing at the single shared converter exe."""
    lnk = d / WORD_SHORTCUT_NAME
    if lnk.exists():
        return True
    exe = notes_root() / WORD_EXE_REL
    if not exe.exists():
        return False
    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:MN_LNK);"
        "$s.TargetPath=$env:MN_EXE;$s.Arguments='\"'+$env:MN_DIR+'\"';"
        "$s.WorkingDirectory=$env:MN_DIR;$s.Description='把這個資料夾的 會議筆記.md 輸出成 Word';$s.Save()"
    )
    env = dict(os.environ, MN_LNK=str(lnk), MN_EXE=str(exe), MN_DIR=str(d))
    try:
        import subprocess
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps], env=env,
                       timeout=30, capture_output=True, creationflags=0x08000000)
    except Exception as exc:
        log_msg(f"word shortcut error: {exc}")
    ok = lnk.exists()
    log_msg(f"word shortcut {'created' if ok else 'FAILED'}: {lnk}")
    return ok


def day_dir(day: str | None = None) -> Path:
    """<notes_root>/<meeting code>/<YYYY-MM-DD> (local date); also ensures the Word-export shortcut."""
    d = notes_root() / meeting_code() / (day or datetime.now().strftime("%Y-%m-%d"))
    d.mkdir(parents=True, exist_ok=True)
    ensure_word_shortcut(d)
    return d


def notes_file_path() -> Path:
    return day_dir() / NOTES_FILE_NAME


def read_slides() -> list[dict[str, Any]]:
    if not SLIDES_LOG.is_file():
        return []
    out = []
    for line in SLIDES_LOG.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def unsent_slides() -> list[dict[str, Any]]:
    try:
        sent = int(SLIDES_SENT.read_text(encoding="ascii").strip() or 0)
    except Exception:
        sent = 0
    code = meeting_code()
    today = datetime.now().strftime("%Y-%m-%d")
    return [s for s in read_slides() if s.get("index", 0) > sent and s.get("meeting") == code
            and slide_local_date(s) == today][:20]


def slide_local_date(sl: dict[str, Any]) -> str:
    try:
        return datetime.fromisoformat(str(sl.get("ts") or "").replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
    except Exception:
        return ""


def slide_rel_path(sl: dict[str, Any]) -> str:
    """Image path relative to today's notes file. Slides live in <day>/slides/, so fall back to the stored
    'slides/HHMMSS.jpg' when the absolute path is on another drive (e.g. saved before notes_root moved)."""
    try:
        return os.path.relpath(sl["path"], notes_file_path().parent).replace("\\", "/")
    except Exception:
        return str(sl.get("file") or "")


def mark_slides_sent(index: int) -> None:
    SLIDES_SENT.write_text(str(index), encoding="ascii")


def read_notes_cursor() -> int:
    try:
        return int(json.loads(NOTES_CURSOR.read_text(encoding="utf-8")).get("last_seq", 0))
    except Exception:
        return 0


def post_event(event_type: str, data: dict[str, Any], webhook_url: str | None = None) -> dict[str, Any]:
    secret = get_webhook_secret()
    if not secret:
        return {"status": "skipped_no_secret"}
    target_url = (webhook_url or get_webhook_url()).strip()
    if not target_url:
        return {"status": "skipped_no_webhook_url"}
    payload = {"type": event_type, "occurredAt": datetime.now(timezone.utc).isoformat(), "data": data}
    body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    variants = available_variants(secret)
    cached = read_cached_variant()
    if cached in variants:
        variants.remove(cached)
        variants.insert(0, cached)

    attempts = []
    for variant in variants:
        ts_sec = str(int(time.time()))
        delivery_id = f"jev-{ts_sec}-{uuid.uuid4().hex[:12]}"
        headers = sign_headers(variant, secret, ts_sec, delivery_id, body_bytes)
        req = urllib.request.Request(target_url, data=body_bytes, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_body = resp.read().decode("utf-8", "replace")
            write_cached_variant(variant)
            return {
                "status": "sent",
                "http_status": resp.status,
                "delivery_id": delivery_id,
                "variant": variant,
                "body": resp_body,
                "attempts": attempts,
            }
        except urllib.error.HTTPError as err:
            err_body = err.read().decode("utf-8", "replace")
            attempts.append({"variant": variant, "http_status": err.code, "body": err_body[:200]})
            if err.code != 401:
                return {"status": "http_error", "http_status": err.code, "delivery_id": delivery_id,
                        "variant": variant, "body": err_body, "attempts": attempts}
        except Exception as exc:
            return {"status": "error", "delivery_id": delivery_id, "variant": variant,
                    "error": f"{type(exc).__name__}: {exc}", "attempts": attempts}
    log_msg(f"webhook 401 for all signing variants: {[a['variant'] for a in attempts]}")
    return {"status": "http_error", "http_status": 401, "attempts": attempts,
            "hint": "secret rejected by every signing variant; regenerate the secret for this webhook"}



COORDINATOR = CaptionCoordinator()


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class BridgeHandler(http.server.BaseHTTPRequestHandler):
    def _send_cors_headers(self) -> None:
        origin = self.headers.get("Origin", "")
        allow_origin = origin if origin == "https://meet.google.com" else "*"
        self.send_header("Access-Control-Allow-Origin", allow_origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, code: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, COORDINATOR.health())
        elif self.path == "/slide-wanted":
            self._send_json(200, {"want": COORDINATOR.slide_wanted})
        elif self.path == "/state":
            with COORDINATOR.lock:
                self._send_json(200, COORDINATOR.state)
        else:
            self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8", "replace")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid_json"})
            return

        if self.path == "/caption":
            items = body.get("items") if isinstance(body.get("items"), list) else [body]
            results = []
            for item in items:
                cap_id = str(item.get("id") or f"cap-{uuid.uuid4().hex[:8]}")
                speaker = str(item.get("speaker") or "")
                text = str(item.get("text") or "")
                ts_iso = str(item.get("ts") or datetime.now(timezone.utc).isoformat())
                is_final = bool(item.get("is_final", False))
                now = time.time()
                if item.get("source") == "whisper":
                    # Whisper text is the primary transcript; borrow the speaker name from Meet captions.
                    COORDINATOR.last_whisper_at = now
                    hint, hint_at = COORDINATOR.speaker_hint
                    speaker = hint if hint and now - hint_at <= SPEAKER_HINT_WINDOW_S else "會議發言者"
                    results.append(COORDINATOR.ingest_caption(cap_id, speaker, text, ts_iso, True))
                    continue
                if speaker and speaker != "參與者" and text:
                    COORDINATOR.speaker_hint = (speaker, now)
                if now - COORDINATOR.last_whisper_at <= WHISPER_ACTIVE_WINDOW_S:
                    results.append({"accepted": False, "reason": "whisper_active_speaker_hint_only"})
                    continue
                results.append(COORDINATOR.ingest_caption(cap_id, speaker or "未知發言者", text, ts_iso, is_final))
            self._send_json(200, {"ok": True, "results": results})
        elif self.path == "/test-utterance":
            cap_id = str(body.get("id") or f"test-{uuid.uuid4().hex[:8]}")
            speaker = str(body.get("speaker") or "測試與會者")
            text = str(body.get("text") or "")
            allow_webhook = bool(body.get("send_webhook", True))
            persist = bool(body.get("persist", False))
            ts_iso = datetime.now(timezone.utc).isoformat()
            if persist:
                with COORDINATOR.lock:
                    COORDINATOR.state["seq"] += 1
                    COORDINATOR.state["utterances"][cap_id] = {
                        "seq": COORDINATOR.state["seq"],
                        "id": cap_id,
                        "speaker": speaker,
                        "text": text,
                        "first_ts": ts_iso,
                        "last_ts": ts_iso,
                        "evaluated_text": "",
                        "triggered": False,
                        "last_trigger_ts": 0.0,
                    }
                    save_state(COORDINATOR.state)
                res = COORDINATOR.evaluate_utterance(cap_id, allow_webhook=allow_webhook)
            else:
                recent = body.get("recent") if isinstance(body.get("recent"), list) else []
                decision = COORDINATOR._call_jev(speaker=speaker, text=text, recent=recent)
                should_trigger = compute_should_trigger(
                    speaker=speaker,
                    text=text,
                    recent=recent,
                    decision=decision,
                    ref_ts=ts_iso,
                )
                webhook_result = {"status": "not_triggered"}
                if should_trigger and allow_webhook:
                    webhook_result = COORDINATOR._send_webhook(
                        cap_id=cap_id,
                        speaker=speaker,
                        text=text,
                        recent=recent,
                        jev_info=decision,
                    )
                res = {
                    "ts": ts_iso,
                    "id": cap_id,
                    "speaker": speaker,
                    "text": text,
                    "persist": False,
                    **decision,
                    "should_trigger": should_trigger,
                    "webhook": webhook_result,
                }
            self._send_json(200, res)
        elif self.path == "/test-webhook":
            # Sends one signed jev.trigger directly (no JEV call) to verify the secret + signature.
            res = COORDINATOR._send_webhook(
                cap_id=f"selftest-{uuid.uuid4().hex[:8]}",
                speaker="維護者自我測試",
                text=str(body.get("text") or "[TEST] 橋接器簽章自我測試，請回報收到即可，不需在 Meet 發言。"),
                recent=[],
                jev_info={"model": "selftest"},
            )
            self._send_json(200, res)
        elif self.path == "/notes-tick":
            # Manual/test: send one notes.tick now if there are new captions or slides.
            self._send_json(200, COORDINATOR.send_notes_tick())
        elif self.path == "/slide":
            self._send_json(200, COORDINATOR.save_slide(body))
        elif self.path == "/presence":
            self._send_json(200, COORDINATOR.update_presence(body))
        elif self.path == "/reset":
            with COORDINATOR.lock:
                for t in COORDINATOR.timers.values():
                    t.cancel()
                COORDINATOR.timers.clear()
                COORDINATOR.first_pending_at.clear()
                COORDINATOR.state = {"seq": 0, "utterances": {}}
                save_state(COORDINATOR.state)
            self._send_json(200, {"ok": True, "reset": True})
        else:
            self._send_json(404, {"error": "not_found"})

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def main() -> None:
    port = int(os.environ.get("MEET_BRIDGE_PORT", "18765"))
    (BASE_DIR / "meet_bridge.pid").write_text(str(os.getpid()), encoding="ascii")
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer(("127.0.0.1", port), BridgeHandler)
    threading.Thread(target=COORDINATOR.notes_tick_loop, daemon=True).start()
    log_msg(f"meet_bridge listening on http://127.0.0.1:{port} pid={os.getpid()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

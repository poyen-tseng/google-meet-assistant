"""One-shot health check of the whole Google Meet assistant system.

Prints a JSON report: phase (idle | in_meeting | post_meeting), checks, problems (each with a
component and a hint), and wake (whether the maintainer agent should look now).

  python meet_health_check.py            # human/agent use: full report
  python meet_health_check.py --gate     # routine checkScript: last line is {"wakeAgent": true|false}

Wake rules (keeps the maintainer quiet when nothing happens; the gate runs every 3 min):
  - in_meeting: wake about every 10 min, or at once when a new problem appears.
  - post_meeting (from the ENDING line, up to 90 min): wake only on problems; a new problem wakes
    at once, the same problems again at most every 15 min. LINE must land within 5 min.
  - idle: wake only when the watcher itself is down, at most once per hour.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
GATE_STATE = BASE / "meet_health_gate_state.json"
POST_WINDOW_MIN = 90       # after the meeting ends, keep checking Word / rename / LINE for this long
LINE_GRACE_MIN = 5         # user rule 2026-12-17: the Word must reach LINE within 5 min of the meeting end
IN_MEETING_WAKE_S = 570    # gate runs every 3 min; in a meeting wake about every 10 min (sooner on new problems)
POST_REPEAT_WAKE_S = 900   # post-meeting: same problems wake again at most every 15 min
NOTES_STALE_MIN = 12       # notes.md must change at least this often during a meeting
TICK_ERR_WINDOW_MIN = 15


def now_local() -> datetime:
    return datetime.now()


def read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def http_json(url: str, timeout: float = 8.0) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except Exception:
        return None


def log_lines_since(path: Path, since: datetime, max_bytes: int = 400_000) -> list[tuple[datetime, str]]:
    out: list[tuple[datetime, str]] = []
    try:
        data = path.read_bytes()[-max_bytes:].decode("utf-8", errors="replace")
    except Exception:
        return out
    for line in data.splitlines():
        m = re.match(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] (.*)$", line)
        if not m:
            continue
        try:
            ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if ts >= since:
            out.append((ts, m.group(2)))
    return out


def log_lines_since_plain(path: Path, since: datetime) -> list[tuple[datetime, str]]:
    """Lines like 'YYYY-MM-DD HH:MM:SS msg' (line_send.log) at or after since."""
    out: list[tuple[datetime, str]] = []
    try:
        data = path.read_bytes()[-200_000:].decode("utf-8", errors="replace")
    except Exception:
        return out
    for line in data.splitlines():
        try:
            ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if ts >= since:
            out.append((ts, line[20:]))
    return out


def notes_root() -> Path:
    cfg = read_json(BASE / "meet_config.json")
    return Path(str(cfg.get("notes_root") or (BASE.parent / "meet_notes")))


def meeting_code(url: str | None) -> str:
    m = re.search(r"([a-z]{3}-[a-z]{4}-[a-z]{3})", url or "")
    return m.group(1) if m else ""


def last_meeting_window() -> tuple[datetime | None, datetime | None, str]:
    """(start, end, code) of the newest meeting from the watcher log; end None while it runs."""
    start = end = None
    code = ""
    for ts, msg in log_lines_since(BASE / "meet_watcher.log", now_local() - timedelta(hours=12)):
        if "-> STARTING" in msg:
            start, end = ts, None
            m = re.search(r"@([a-z]{3}-[a-z]{4}-[a-z]{3})", msg)
            code = m.group(1) if m else code
        elif "-> IN_MEETING" in msg and (start is None or end is not None):
            start, end = ts, None  # attached to a running bridge without a STARTING line
        elif start and end is None and ("-> ENDING" in msg or "-> IDLE" in msg or "-> COOLDOWN" in msg):
            end = ts  # meeting end = first ENDING after STARTING (the 5-minute LINE clock starts here)
    return start, end, code


def check() -> dict:
    problems: list[dict] = []
    checks: dict = {}
    now = now_local()

    def problem(component: str, issue: str, hint: str = "") -> None:
        problems.append({"component": component, "issue": issue, "hint": hint})

    # ---- watcher (must always run: it is what notices meetings) ----
    w = read_json(BASE / "meet_watcher_status.json")
    w_upd = parse_iso(w.get("updated_at"))
    w_age = (now - w_upd).total_seconds() if w_upd else None
    checks["watcher"] = {"state": w.get("state"), "age_s": round(w_age) if w_age is not None else None,
                         "reason": w.get("reason")}
    if w_age is None or w_age > 180:
        problem("watcher", f"監看程式沒有心跳（{round(w_age or -1)} 秒）", "start_watcher.ps1 重新啟動")
    state = str(w.get("state") or "")

    start, end, code = last_meeting_window()
    code = code or meeting_code(w.get("active_meeting_url") or w.get("meeting_url"))
    if state in ("STARTING", "IN_MEETING"):
        phase = "in_meeting"
    elif end and now - end <= timedelta(minutes=POST_WINDOW_MIN):
        phase = "post_meeting"
    else:
        phase = "idle"
    checks["meeting"] = {"code": code, "start": start.isoformat(sep=" ") if start else None,
                         "end": end.isoformat(sep=" ") if end else None}
    day = (start or now).strftime("%Y-%m-%d")
    day_dir = notes_root() / code / day if code else None
    checks["day_dir"] = str(day_dir) if day_dir else None

    if phase == "in_meeting":
        mins_in = (now - start).total_seconds() / 60 if start else 0
        # ---- bridge ----
        h = http_json("http://127.0.0.1:18765/health")
        if not h:
            problem("bridge", "橋接服務 18765 沒有回應", "start_bridge.ps1 重新啟動")
        else:
            nf = Path(str(h.get("notes_file") or ""))
            checks["bridge"] = {"transcript_source": h.get("transcript_source"), "notes_file": str(nf),
                                "word_shortcut": h.get("word_shortcut"), "last_notes_tick": h.get("last_notes_tick"),
                                "slides_unsent": h.get("slides_unsent"), "slide_wanted": h.get("slide_wanted")}
            if not str(nf).startswith(str(notes_root())):
                problem("bridge", f"筆記沒有寫到設定的位置：{nf}", "檢查 notes_root 是否可存取（Google Drive 是否掛載）")
            if not h.get("word_shortcut"):
                problem("bridge", "當天資料夾沒有「雙擊我以輸出word」捷徑", "檢查 _tools\\MeetNotesToWord.exe 是否存在")
            if mins_in > 5 and h.get("transcript_source") != "whisper":
                problem("whisper", "逐字稿沒有來自本機語音轉錄（只剩 Meet 字幕）", "檢查 start_whisper.ps1 / meet_whisper.log")
        # bridge log errors
        errs = [m for ts, m in log_lines_since(BASE / "meet_bridge.log", now - timedelta(minutes=TICK_ERR_WINDOW_MIN))
                if re.search(r"error|Traceback|failed", m, re.I)]
        checks["bridge_log_errors"] = errs[-5:]
        if errs:
            problem("bridge", f"橋接紀錄近 {TICK_ERR_WINDOW_MIN} 分鐘有 {len(errs)} 個錯誤：{errs[-1][:160]}",
                    "看 meet_bridge.log；notes tick 出錯會讓筆記和截圖都停")
        # ---- notes freshness ----
        if day_dir:
            md = day_dir / "會議筆記.md"
            if md.exists():
                age = (now - datetime.fromtimestamp(md.stat().st_mtime)).total_seconds() / 60
                checks["notes_md_age_min"] = round(age, 1)
                if mins_in > NOTES_STALE_MIN and age > NOTES_STALE_MIN:
                    problem("notes", f"會議筆記 {round(age)} 分鐘沒有更新", "檢查 notes.tick 是否送出、會議小助手是否在寫")
            elif mins_in > NOTES_STALE_MIN:
                problem("notes", "會議已開始超過 12 分鐘還沒有會議筆記.md", "檢查 notes.tick 與會議小助手")
        # ---- runner (Edge in the call) ----
        r = http_json("http://127.0.0.1:18767/status", timeout=25)
        if not r:
            problem("runner", "Edge 入會程式 18767 沒有回應", "start_edge_runner.ps1 -Url <會議網址>")
        else:
            obs = r.get("observer") or {}
            cg = obs.get("captionGuard") or {}
            sl = obs.get("slide") or {}
            checks["runner"] = {"state": r.get("state"), "blocking_dialog": r.get("blocking_dialog"),
                                "captions_on": cg.get("captionsOn"), "caption_error": cg.get("lastError"),
                                "observer_active": obs.get("active"), "slide": sl, "last_error": r.get("last_error")}
            if r.get("state") == "blocked_by_dialog":
                problem("runner", f"Edge 畫面被彈窗擋住：{(r.get('blocking_dialog') or {}).get('text')}",
                        "runner 會自動關；關不掉要看彈窗內容")
            elif r.get("state") != "in_call":
                problem("runner", f"小助手不在通話中（state={r.get('state')}）", "看 meet_edge_runner.log")
            if not obs.get("active"):
                problem("runner", "字幕擷取腳本沒有在跑", "runner 會自動重新注入")
            if r.get("state") == "in_call" and cg.get("captionsOn") is False:
                problem("runner", f"Meet 字幕沒開（{cg.get('lastError')}）", "runner 每 20 秒會再試")
            if sl.get("lastError"):
                problem("slides", f"截圖程式錯誤：{sl.get('lastError')}", "")
        # ---- slides: presenting but nothing saved lately ----
        if day_dir:
            shots = sorted((day_dir / "slides").glob("*.jpg")) if (day_dir / "slides").exists() else []
            last_shot = datetime.fromtimestamp(shots[-1].stat().st_mtime) if shots else None
            checks["slides"] = {"count": len(shots),
                                "last": last_shot.isoformat(sep=" ", timespec="seconds") if last_shot else None,
                                "last_file": str(shots[-1]) if shots else None}
            presenter = ((checks.get("runner") or {}).get("slide") or {}).get("presenter")
            if presenter and (not last_shot or now - last_shot > timedelta(minutes=10)):
                problem("slides", f"{presenter} 正在分享，但超過 10 分鐘沒有新截圖", "檢查 slide_wanted / notes.tick")
        # ---- whisper ----
        ws = read_json(BASE / "meet_whisper_status.json")
        last = parse_iso(ws.get("last_ts"))
        checks["whisper"] = {"backend": ws.get("backend"), "errors": ws.get("errors"),
                             "last_age_s": round((now - last).total_seconds()) if last else None}
        if ws.get("backend") and ws.get("backend") != "qwen3":
            problem("whisper", f"語音轉錄用的是備援模型 {ws.get('backend')}，不是 Qwen3", "看 meet_whisper.log")
        # ---- auto Word export (watcher every 15 min) ----
        bad = [m for ts, m in log_lines_since(BASE / "meet_watcher.log", start or now - timedelta(hours=1))
               if "auto export_word" in m and ("ok=False" in m or (mins_in > 20 and "NO_NOTES" in m))]
        if bad:
            problem("word", f"會議中自動轉 Word 失敗：{bad[-1][:160]}", "看 export_word.ps1")

    elif phase == "post_meeting" and day_dir:
        mins_after = (now - end).total_seconds() / 60
        mds = [p for p in day_dir.glob("*.md")] if day_dir.exists() else []
        docx = [p for p in day_dir.glob("*.docx") if not p.name.startswith("~$")] if day_dir.exists() else []
        renamed = [p.name for p in docx if re.match(r"\d{4}-\d{2}-\d{2}_會議筆記", p.name)]
        sent = day_dir / "line_sent.txt"
        checks["post"] = {"minutes_after_end": round(mins_after), "md": [p.name for p in mds],
                          "docx": [p.name for p in docx], "line_sent": sent.read_text(encoding="utf-8", errors="replace").strip() if sent.exists() else None}
        if mins_after > 3 and not mds:
            problem("notes", "會議結束了但沒有會議筆記", "")
        sent_after = None
        if sent.exists():
            sent_after = (datetime.fromtimestamp(sent.stat().st_mtime) - end).total_seconds() / 60
            checks["post"]["line_sent_after_min"] = round(sent_after, 1)
        if not renamed and mins_after > LINE_GRACE_MIN and (not sent.exists() or mins_after <= 20):
            problem("word", f"會議結束 {round(mins_after)} 分鐘，最終 Word 還沒依規則改名"
                    + ("（LINE 已先傳出未改名的檔案）" if sent.exists() else ""),
                    "會議小助手的 meet.end 流程要先 rename_meeting_notes.ps1 再交給 LINE傳送")
        if mins_after > LINE_GRACE_MIN and not sent.exists():
            problem("line", f"會議結束 {round(mins_after)} 分鐘，Word 還沒傳到 LINE 群組（目標 {LINE_GRACE_MIN} 分鐘內）",
                    "先跑 send_meeting_word_line.py --source maintainer；失敗看 line_send.log，再找 LINE傳送／Line控制者")
        elif sent_after is not None and sent_after > LINE_GRACE_MIN and mins_after <= 20:
            problem("line", f"LINE 這次在會議結束 {round(sent_after, 1)} 分鐘後才傳出，超過 {LINE_GRACE_MIN} 分鐘目標",
                    "看 line_send.log 與各隊友是否卡住或額度用完，找出慢在哪一步")
        fails = [m for ts, m in log_lines_since_plain(BASE / "line_send.log", end) if '"ok": false' in m]
        if fails and not sent.exists():
            checks["post"]["line_send_failures"] = [f[:300] for f in fails[-3:]]
            problem("line", f"LINE 傳送程式失敗 {len(fails)} 次：{fails[-1][:200]}",
                    "看 line_send.log；LINE 工具壞了找 Line控制者 修")
        slides_dir = day_dir / "slides"
        if slides_dir.exists() and mds:
            n_jpg = len(list(slides_dir.glob("*.jpg")))
            text = max(mds, key=lambda p: p.stat().st_mtime).read_text(encoding="utf-8", errors="replace")
            n_ref = len(re.findall(r"!\[[^\]]*\]\(slides/", text))
            checks["post"]["slides"] = {"files": n_jpg, "in_notes": n_ref}
            if n_jpg >= 2 and n_ref == 0:
                problem("slides", f"資料夾有 {n_jpg} 張截圖，但最終筆記一張都沒放", "看截圖內容與筆記備註")

    wake = phase == "in_meeting" or (phase == "post_meeting" and bool(problems)) or \
        (phase == "idle" and any(p["component"] == "watcher" for p in problems))
    return {"checked_at": now.isoformat(sep=" ", timespec="seconds"), "phase": phase,
            "ok": not problems, "problems": problems, "checks": checks, "wake": wake}


def main() -> None:
    rep = check()
    gate = "--gate" in sys.argv
    if gate and rep["wake"]:
        st = read_json(GATE_STATE)
        now_s = time.time()
        sig = "|".join(sorted(f"{p['component']}:{re.sub(r'[0-9.]+', '#', p['issue'])}" for p in rep["problems"]))
        since_wake = now_s - float(st.get("last_wake_at") or 0)
        new_problem = bool(sig) and sig != st.get("last_sig")
        if rep["phase"] == "idle":
            rep["wake"] = now_s - float(st.get("idle_wake_at") or 0) >= 3600
            if rep["wake"]:
                st["idle_wake_at"] = now_s
        elif rep["phase"] == "in_meeting":
            rep["wake"] = new_problem or since_wake >= IN_MEETING_WAKE_S
        else:  # post_meeting, problems only
            rep["wake"] = new_problem or since_wake >= POST_REPEAT_WAKE_S
        if rep["wake"]:
            st["last_wake_at"] = now_s
            st["last_sig"] = sig
            GATE_STATE.write_text(json.dumps(st), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1 if not gate else None))
    if gate:
        print(json.dumps({"wakeAgent": bool(rep["wake"])}))


if __name__ == "__main__":
    main()

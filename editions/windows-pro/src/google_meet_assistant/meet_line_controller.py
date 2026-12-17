#!/usr/bin/env python3
"""meet_line_controller.py — Google Meet 助理系統的 LINE 群組控制模組與 CLI。

負責處理指定 Google Meet 回報群組（由 meet_config.json 的 line_group_room
指定）中，由授權成員（meet_config.json 的 line_commanders）透過
@ 標記發送的指令：
  - 查詢會議監聽狀態、線上人數、Whisper 與橋接器健康狀態
  - 查詢目前設定（會議連結、喚醒名稱與別名、筆記路徑、授權清單）
  - 查詢／摘要 NAS 會議筆記內容
  - 應要求產生並傳送指定日期或最新會議筆記（Word .docx 或 Markdown .md）
  - 依授權指令修改 meet_config.json 的會議網址或喚醒名稱／別名
"""
import argparse
from datetime import datetime, timezone, timedelta
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

MEET_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(MEET_DIR, "meet_config.json")
WATCHER_STATUS_PATH = os.path.join(MEET_DIR, "meet_watcher_status.json")
WHISPER_STATUS_PATH = os.path.join(MEET_DIR, "meet_whisper_status.json")
FIND_WORD_PS1 = os.path.join(MEET_DIR, "find_meeting_word.ps1")
STAGED_NOTES_DIR = os.path.join(MEET_DIR, "staged_notes")
LOG_PATH = os.path.join(MEET_DIR, "meet_line_controller.log")
BRIDGE_HEALTH_URL = "http://127.0.0.1:18765/health"

DEFAULT_MEETING_URLS: list[str] = []
DEFAULT_ROOM_MID = ""
DEFAULT_ROOM_NAME = ""
DEFAULT_COMMANDERS: dict[str, str] = {}
TZ8 = timezone(timedelta(hours=8))
_MEET_CODE_RE = re.compile(r"^[a-z]{3}-[a-z]{4}-[a-z]{3}$")
_MEET_URL_RE = re.compile(
    r"^https://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})(?:[/?#].*)?$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _ensure_automation_path():
    cfg = _read_json(CONFIG_PATH)
    line_cfg = cfg.get("line") if isinstance(cfg.get("line"), dict) else {}
    auto_dir = (
        os.environ.get("LINE_RE_AUTOMATION_DIR", "").strip()
        or str(line_cfg.get("line_re_automation_dir") or "").strip()
    )
    if auto_dir and os.path.isdir(auto_dir) and auto_dir not in sys.path:
        sys.path.append(auto_dir)


def _log(msg):
    ts = datetime.now(TZ8).strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        os.makedirs(MEET_DIR, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8", errors="replace") as f:
            f.write(line)
    except OSError:
        pass


def _read_json(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json_utf8_nobom(path, data):
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(raw)


def load_meet_config():
    """Load meet_config.json with safe defaults for LINE routing and commanders."""
    cfg = _read_json(CONFIG_PATH)
    if not (cfg.get("line_group_room") or "").strip():
        cfg["line_group_room"] = DEFAULT_ROOM_MID
    if not (cfg.get("line_group_name") or "").strip():
        cfg["line_group_name"] = DEFAULT_ROOM_NAME
    cmds = cfg.get("line_commanders")
    if not isinstance(cmds, dict) or not cmds:
        cfg["line_commanders"] = dict(DEFAULT_COMMANDERS)
    else:
        cfg["line_commanders"] = {
            str(k).strip().lower(): str(v).strip()
            for k, v in cmds.items()
            if str(k).strip()
        }
    return cfg


def is_meet_room(room_mid):
    """Return True when `room_mid` matches the configured Meet report LINE group."""
    if not room_mid:
        return False
    cfg = load_meet_config()
    target = (cfg.get("line_group_room") or "").strip().lower()
    return bool(target and room_mid.strip().lower() == target)


def is_meet_commander(sender_mid):
    """Return True when `sender_mid` is in `line_commanders`."""
    if not sender_mid:
        return False
    cfg = load_meet_config()
    return sender_mid.strip().lower() in (cfg.get("line_commanders") or {})


def _meeting_code_from_url(url):
    u = (url or "").strip()
    m = _MEET_URL_RE.match(u)
    if m:
        return m.group(1).lower()
    tail = u.rstrip("/").split("/")[-1].split("?")[0].lower()
    return tail if _MEET_CODE_RE.match(tail) else ""


def _fetch_bridge_health():
    try:
        req = urllib.request.Request(BRIDGE_HEALTH_URL, method="GET")
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        if isinstance(data, dict):
            return {"reachable": True, "data": data}
    except Exception as e:
        return {"reachable": False, "error": str(e)}
    return {"reachable": False}


def _get_configured_meeting_urls(cfg):
    raw_list = cfg.get("meeting_urls")
    urls = []
    if isinstance(raw_list, list):
        for item in raw_list:
            norm, _ = _normalize_meet_url(str(item or ""))
            if norm and norm not in urls:
                urls.append(norm)
    if not urls:
        norm, _ = _normalize_meet_url(cfg.get("meeting_url"))
        if norm:
            urls.append(norm)
    return urls or list(DEFAULT_MEETING_URLS)


def _find_paired_docx(folder, stem):
    """Find newest .docx matching <stem>.docx or <stem>_HHmmss.docx in folder."""
    pat = re.compile(rf"^{re.escape(stem)}(?:_\d{{6}})?\.docx$", re.IGNORECASE)
    best = None
    best_mtime = -1.0
    try:
        entries = os.listdir(folder)
    except OSError:
        return None
    for fname in entries:
        if not pat.match(fname):
            continue
        p = os.path.join(folder, fname)
        if not os.path.isfile(p):
            continue
        try:
            mt = os.path.getmtime(p)
        except OSError:
            mt = 0.0
        if best is None or mt > best_mtime:
            best = p
            best_mtime = mt
    return best


def _find_latest_note_files(folder):
    """Find newest note .md and its paired .docx in a day folder (supports renamed & legacy names)."""
    best_md = None
    best_md_mtime = -1.0
    best_any_docx = None
    best_any_docx_mtime = -1.0
    try:
        entries = os.listdir(folder)
    except OSError:
        return None, None
    for fname in entries:
        if "會議筆記" not in fname:
            continue
        low = fname.lower()
        p = os.path.join(folder, fname)
        if not os.path.isfile(p):
            continue
        try:
            mt = os.path.getmtime(p)
        except OSError:
            mt = 0.0
        if low.endswith(".md"):
            if best_md is None or mt > best_md_mtime:
                best_md = p
                best_md_mtime = mt
        elif low.endswith(".docx"):
            if best_any_docx is None or mt > best_any_docx_mtime:
                best_any_docx = p
                best_any_docx_mtime = mt
    if best_md:
        stem = os.path.splitext(os.path.basename(best_md))[0]
        paired = _find_paired_docx(folder, stem)
        return best_md, paired
    return None, best_any_docx


def _list_meeting_dates(notes_root, code):
    """Return sorted descending list of date folder dicts with .md/.docx availability."""
    if not notes_root or not code or not os.path.isdir(notes_root):
        return []
    meet_dir = os.path.join(notes_root, code)
    if not os.path.isdir(meet_dir):
        return []
    out = []
    try:
        names = sorted(os.listdir(meet_dir), reverse=True)
    except OSError:
        return []
    for name in names:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
            continue
        folder = os.path.join(meet_dir, name)
        if not os.path.isdir(folder):
            continue
        md_path, docx_path = _find_latest_note_files(folder)
        has_md = bool(md_path and os.path.isfile(md_path))
        has_docx = bool(docx_path and os.path.isfile(docx_path))
        if has_md or has_docx:
            mtime = 0.0
            try:
                mtime = os.path.getmtime(md_path if has_md else docx_path)
            except OSError:
                pass
            out.append({
                "meeting_code": code,
                "date": name,
                "folder": folder,
                "md": md_path if has_md else None,
                "docx": docx_path if has_docx else None,
                "mtime": mtime,
            })
    return out


def _resolve_meeting_code(hint, configured_codes):
    """Resolve a user/LLM meeting hint (code, URL, or unique 3-char prefix) to a meeting code."""
    s = (hint or "").strip().lower()
    if not s:
        return None
    _, exact = _normalize_meet_url(s)
    if exact:
        return exact
    matches = [c for c in configured_codes if c.startswith(s) or s in c.split("-")]
    if len(matches) == 1:
        return matches[0]
    return None


def _extract_requested_meeting_code(command_text, configured_codes):
    txt = (command_text or "").lower()
    if not txt:
        return None
    m_code = re.search(r"\b([a-z]{3}-[a-z]{4}-[a-z]{3})\b", txt)
    if m_code:
        return m_code.group(1)
    for code in configured_codes:
        prefix = code.split("-")[0]
        if re.search(rf"(?<![a-z0-9]){re.escape(prefix)}(?![a-z0-9])", txt):
            return code
    return None


def collect_meet_context(command_text=""):
    """Collect live status, config, available note dates across meetings, and latest/requested note tail."""
    cfg = load_meet_config()
    watcher = _read_json(WATCHER_STATUS_PATH)
    whisper = _read_json(WHISPER_STATUS_PATH)
    bridge = _fetch_bridge_health()

    meeting_urls = _get_configured_meeting_urls(cfg)
    meeting_codes = [_meeting_code_from_url(u) for u in meeting_urls if _meeting_code_from_url(u)]

    active_url = ""
    if bridge.get("reachable") and isinstance(bridge.get("data"), dict):
        active_url = str(bridge["data"].get("meeting_url") or "").strip()
    if not active_url:
        active_url = str(watcher.get("active_meeting_url") or cfg.get("meeting_url") or "").strip()
    if not active_url and meeting_urls:
        active_url = meeting_urls[0]
    active_code = _meeting_code_from_url(active_url) or (meeting_codes[0] if meeting_codes else "")

    notes_root = (cfg.get("notes_root") or "").strip()
    nas_reachable = bool(notes_root and os.path.isdir(notes_root))

    requested_code = _extract_requested_meeting_code(command_text, meeting_codes)
    scan_codes = list(meeting_codes)
    if requested_code and requested_code not in scan_codes:
        scan_codes.append(requested_code)

    dates_by_meeting = {}
    all_entries = []
    if nas_reachable:
        for mc in scan_codes:
            ds = _list_meeting_dates(notes_root, mc)
            dates_by_meeting[mc] = ds
            all_entries.extend(ds)
        all_entries.sort(key=lambda d: (d["date"], d.get("mtime", 0.0)), reverse=True)

    wanted_date = None
    m_date = _DATE_RE.search(command_text or "")
    if m_date:
        wanted_date = m_date.group(1)

    pool = dates_by_meeting.get(requested_code, []) if (requested_code and dates_by_meeting.get(requested_code)) else all_entries

    selected_entry = None
    if wanted_date:
        date_matches = [d for d in pool if d["date"] == wanted_date]
        if date_matches:
            selected_entry = date_matches[0]
    if selected_entry is None and not requested_code and (bridge.get("reachable") or watcher.get("state") == "IN_MEETING"):
        active_entries = dates_by_meeting.get(active_code, [])
        if active_entries:
            selected_entry = active_entries[0]
    if selected_entry is None and pool:
        selected_entry = pool[0]

    notes_excerpt = ""
    notes_date_used = None
    notes_meeting_used = None
    if selected_entry and selected_entry.get("md"):
        notes_date_used = selected_entry["date"]
        notes_meeting_used = selected_entry.get("meeting_code")
        try:
            with open(selected_entry["md"], encoding="utf-8", errors="replace") as f:
                raw_md = f.read().strip()
            if len(raw_md) > 3000:
                notes_excerpt = "…（前略）…\n" + raw_md[-3000:]
            else:
                notes_excerpt = raw_md
        except OSError as e:
            notes_excerpt = f"（無法讀取筆記檔：{e}）"

    return {
        "config": {
            "meeting_url": cfg.get("meeting_url") or active_url,
            "meeting_code": active_code,
            "meeting_urls": meeting_urls,
            "meeting_codes": meeting_codes,
            "assistant_name": cfg.get("assistant_name"),
            "assistant_aliases": cfg.get("assistant_aliases") or [],
            "notes_root": notes_root,
            "line_group_name": cfg.get("line_group_name"),
            "line_group_room": cfg.get("line_group_room"),
            "line_commanders": cfg.get("line_commanders") or {},
        },
        "active_meeting_url": active_url,
        "active_meeting_code": active_code,
        "bridge": bridge,
        "watcher": watcher,
        "whisper": whisper,
        "nas_reachable": nas_reachable,
        "available_dates": [
            {
                "meeting_code": d["meeting_code"],
                "date": d["date"],
                "has_md": bool(d["md"]),
                "has_docx": bool(d["docx"]),
            }
            for d in all_entries[:16]
        ],
        "available_dates_by_meeting": {
            mc: [
                {"date": d["date"], "has_md": bool(d["md"]), "has_docx": bool(d["docx"])}
                for d in ds[:10]
            ]
            for mc, ds in dates_by_meeting.items()
        },
        "notes_meeting_used": notes_meeting_used,
        "notes_date_used": notes_date_used,
        "notes_excerpt": notes_excerpt,
    }


def _collapse_text(text, limit=300):
    _ensure_automation_path()
    try:
        import group_actions as ga
        return ga.collapse_text(text, limit=limit)
    except Exception:
        if not isinstance(text, str):
            return None
        s = re.sub(r"\s+", " ", text.replace("\r", " ")).strip()
        return s[:limit].rstrip() if s else None


def _extract_json_obj(raw):
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(s[start : end + 1])
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def build_meet_prompt(command, sender_name, transcript, now_s, net_note="", context=None):
    """Build the system/command prompt for the Google Meet LINE controller."""
    ctx = context if context is not None else collect_meet_context(command)
    cfg = ctx["config"]
    watcher = ctx["watcher"]
    whisper = ctx["whisper"]
    bridge = ctx["bridge"]

    watcher_summary = {
        "state": watcher.get("state"),
        "reason": watcher.get("reason"),
        "updated_at": watcher.get("updated_at"),
        "active_meeting_url": watcher.get("active_meeting_url"),
        "meeting_urls": watcher.get("meeting_urls"),
        "url_cooldowns": watcher.get("url_cooldowns"),
        "last_lobby_result": watcher.get("last_lobby_result"),
        "lobby_results": watcher.get("lobby_results"),
    }
    bridge_summary = bridge.get("data") if bridge.get("reachable") else {"reachable": False}
    shown = command if command else "（只被標記，沒有其他文字）"

    notes_hdr = (
        f"=== 會議筆記內容（會議：{ctx.get('notes_meeting_used')}，日期：{ctx['notes_date_used']}） ===\n{ctx['notes_excerpt']}\n\n"
        if ctx["notes_excerpt"]
        else "=== 會議筆記內容 ===\n（目前尚未載入筆記或找不到該日期筆記）\n\n"
    )

    return (
        "你是「Google Meet 助理系統」的 LINE 群組控制者（Meet助理｜LINE控制者）。\n"
        f"現在系統時間（Asia/Taipei, UTC+8）：{now_s}\n"
        f"{net_note}"
        "授權發送指令的成員（依 meet_config.json line_commanders 設定）已在群組中用 @ 標記你並下達請求。\n"
        "系統支援同時輪詢多個 Google Meet 會議室（依 config.meeting_urls 優先順序），哪一場先達標或人數較多就擇一加入並暫停另一場偵測，結束後僅冷卻剛結束的那一場。\n\n"
        "=== Google Meet 助理系統即時狀態與設定 ===\n"
        + json.dumps({
            "config": cfg,
            "active_meeting_url": ctx.get("active_meeting_url"),
            "bridge_health": bridge_summary,
            "watcher_status": watcher_summary,
            "whisper_status": whisper,
            "nas_reachable": ctx["nas_reachable"],
            "available_note_dates": ctx["available_dates"],
            "available_dates_by_meeting": ctx.get("available_dates_by_meeting"),
            "notes_meeting_loaded": ctx.get("notes_meeting_used"),
            "notes_date_loaded": ctx["notes_date_used"],
        }, ensure_ascii=False, indent=2)
        + "\n\n"
        + notes_hdr
        + "你只能輸出一個 JSON 物件，不要 markdown 程式碼區塊、不要額外解釋、不要呼叫工具。\n"
        '格式：{"actions":[ ... ]}\n'
        "允許的 action type（不能有其他 type）：\n"
        '- {"type":"send_text","text":"單行繁體中文回覆（不超過300字，不能換行）"}\n'
        '- {"type":"send_meet_notes","date":"YYYY-MM-DD 或 latest","format":"docx 或 md","meeting":"會議代碼如 abc-defg-hij（可省略，預設自動取最新或指定場次）"} （當使用者要求傳送、下載、查看某天或最新的會議筆記 Word/MD 檔案時使用）\n'
        '- {"type":"set_meeting_url","url":"https://meet.google.com/xxx-yyyy-zzz 或 xxx-yyyy-zzz","slot":1} 或 {"type":"set_meeting_url","urls":["網址1","網址2"]} （更新指定順位 slot 1/2，或一次重設完整優先監聽清單，亦可附帶 "action":"add" 或 "remove" 增刪單場）\n'
        '- {"type":"set_assistant_name","name":"新正式名稱（可省略）","aliases":["別名1","別名2"]} （當使用者明確要求修改小助手喚醒名稱或別名時使用）\n\n'
        "規則：\n"
        "- 一般詢問系統狀態（例如目前有沒有在開會、各會議室線上幾人、橋接器是否運作、監聽清單設定為何、最近筆記摘要或內容問答）：只輸出一個 send_text，直接根據上方即時狀態與筆記內容用繁體中文單行精簡回答，不要編造未見數據。\n"
        "- 若要修改設定（set_meeting_url / set_assistant_name）或傳送檔案（send_meet_notes），請輸出該 action；系統會自動產生確認文字與傳檔動作。\n"
        "- send_text 的 text 絕對不能包含換行符號，也不要 @ 標記任何人或提及密碼／金鑰。\n\n"
        f"群組指令：{shown}\n"
        f"發送者：{sender_name}\n\n"
        "群組近期對話（舊到新）：\n"
        + (transcript or "（無近期對話）")
    )


def _normalize_meet_url(raw):
    s = (raw or "").strip()
    m = _MEET_URL_RE.match(s)
    if m:
        code = m.group(1).lower()
        return f"https://meet.google.com/{code}", code
    if _MEET_CODE_RE.match(s.lower()):
        code = s.lower()
        return f"https://meet.google.com/{code}", code
    return None, None


def _format_meeting_list(urls):
    return "、".join(f"第{i + 1}順位 {_meeting_code_from_url(u)}" for i, u in enumerate(urls))


def _handle_set_meeting_url(raw_url_or_item, dry_run=False):
    cfg = _read_json(CONFIG_PATH)
    cur_urls = _get_configured_meeting_urls(cfg)

    if isinstance(raw_url_or_item, dict):
        raw_urls = raw_url_or_item.get("urls")
        raw_url = raw_url_or_item.get("url")
        slot = raw_url_or_item.get("slot")
        action = str(raw_url_or_item.get("action") or "").strip().lower()
    else:
        raw_urls = None
        raw_url = raw_url_or_item
        slot = None
        action = ""

    if isinstance(raw_urls, list) and raw_urls:
        new_urls = []
        for item in raw_urls:
            url, _ = _normalize_meet_url(str(item or ""))
            if not url:
                return [{"type": "send_text", "text": f"無效的 Google Meet 連結或代碼：{item}（格式應為 xxx-yyyy-zzz）"}]
            if url not in new_urls:
                new_urls.append(url)
    elif action == "remove":
        target_code = _resolve_meeting_code(str(raw_url or ""), [_meeting_code_from_url(u) for u in cur_urls])
        if not target_code:
            return [{"type": "send_text", "text": f"找不到要移除的會議：{raw_url}"}]
        target_url = f"https://meet.google.com/{target_code}"
        new_urls = [u for u in cur_urls if u != target_url]
        if not new_urls:
            return [{"type": "send_text", "text": "至少須保留一個監聽會議網址，未進行移除。"}]
    else:
        url, _ = _normalize_meet_url(raw_url)
        if not url:
            return [{"type": "send_text", "text": f"無效的 Google Meet 連結或代碼：{raw_url}（格式應為 xxx-yyyy-zzz）"}]
        if action == "add" and slot is None:
            new_urls = list(cur_urls)
            if url not in new_urls:
                new_urls.append(url)
        elif slot is not None:
            try:
                slot_idx = int(slot)
            except (TypeError, ValueError):
                return [{"type": "send_text", "text": f"無效的順位編號：{slot}（請指定 1、2 等正整數）"}]
            if slot_idx < 1:
                return [{"type": "send_text", "text": f"無效的順位編號：{slot}（請指定 1 以上的正整數）"}]
            new_urls = list(cur_urls)
            if slot_idx - 1 < len(new_urls):
                new_urls[slot_idx - 1] = url
            else:
                new_urls.append(url)
            dedup = []
            for i, u in enumerate(new_urls):
                if u not in dedup:
                    dedup.append(u)
                elif i == min(slot_idx - 1, len(new_urls) - 1):
                    dedup.remove(u)
                    dedup.append(u)
            new_urls = dedup
        else:
            new_urls = [url] + [u for u in cur_urls if u != url]

    if not dry_run:
        cfg["meeting_urls"] = new_urls
        cfg["meeting_url"] = new_urls[0]
        _write_json_utf8_nobom(CONFIG_PATH, cfg)
    _log(f"set_meeting_url dry_run={dry_run} urls={new_urls}")
    prefix = "[dry-run] 將" if dry_run else "已"
    return [{
        "type": "send_text",
        "text": f"{prefix}更新 Google Meet 監聽清單為：{_format_meeting_list(new_urls)}；若目前正在其他會議中，請重啟 Meet 小助手才會切換。",
    }]


def _handle_set_assistant_name(name, aliases, dry_run=False):
    cfg = _read_json(CONFIG_PATH)
    new_name = (name or "").strip() if isinstance(name, str) else ""
    new_aliases = None
    if isinstance(aliases, list):
        cleaned = []
        for a in aliases:
            s = str(a).strip()
            if s and s not in cleaned:
                cleaned.append(s)
        new_aliases = cleaned
    if not new_name and new_aliases is None:
        return [{"type": "send_text", "text": "未指定要更新的喚醒名稱或別名，設定未變更。"}]
    if new_name and len(new_name) > 20:
        return [{"type": "send_text", "text": "喚醒正式名稱不可超過 20 字，設定未變更。"}]
    if not dry_run:
        if new_name:
            cfg["assistant_name"] = new_name
        if new_aliases is not None:
            cfg["assistant_aliases"] = new_aliases
        _write_json_utf8_nobom(CONFIG_PATH, cfg)
    eff_name = new_name or cfg.get("assistant_name") or "小助手"
    eff_aliases = new_aliases if new_aliases is not None else (cfg.get("assistant_aliases") or [])
    _log(f"set_assistant_name dry_run={dry_run} name={eff_name} aliases={eff_aliases}")
    prefix = "[dry-run] 將" if dry_run else "已"
    alias_s = "、".join(eff_aliases) if eff_aliases else "（無）"
    return [{
        "type": "send_text",
        "text": f"{prefix}更新小助手喚醒名稱為「{eff_name}」，別名：{alias_s}。",
    }]


def _export_docx_if_needed(folder, md_path, docx_path, dry_run=False):
    stem = os.path.splitext(os.path.basename(md_path))[0] if md_path else "會議筆記"
    if docx_path and os.path.isfile(docx_path):
        if not md_path or os.path.getmtime(docx_path) >= os.path.getmtime(md_path):
            return docx_path, None
    if dry_run:
        return docx_path or os.path.join(folder, f"{stem}.docx"), None
    cfg = load_meet_config()
    exe = os.path.join(cfg.get("notes_root") or "", "_tools", "MeetNotesToWord.exe")
    if not os.path.isfile(exe):
        return None, "找不到 MeetNotesToWord.exe 轉檔工具，無法產生 Word 筆記。"
    target_arg = md_path if (md_path and os.path.isfile(md_path)) else folder
    try:
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            [exe, target_arg, "--no-open"],
            timeout=120,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=cflags,
        )
    except Exception as e:
        return None, f"轉出 Word 筆記失敗：{e}"
    target = _find_paired_docx(folder, stem)
    if target and os.path.isfile(target):
        return target, None
    return None, f"Word 筆記轉出後仍找不到 {stem}.docx。"


def _handle_send_meet_notes(date_arg, fmt_arg, meeting_arg=None, dry_run=False):
    cfg = load_meet_config()
    meeting_urls = _get_configured_meeting_urls(cfg)
    meeting_codes = [_meeting_code_from_url(u) for u in meeting_urls if _meeting_code_from_url(u)]
    notes_root = (cfg.get("notes_root") or "").strip()
    if not notes_root or not os.path.isdir(notes_root):
        return [{"type": "send_text", "text": f"目前無法存取會議筆記資料夾（Google Drive）：{notes_root}"}]

    target_code = _resolve_meeting_code(meeting_arg, meeting_codes) if meeting_arg else None
    if meeting_arg and not target_code:
        return [{"type": "send_text", "text": f"找不到指定的會議代碼：{meeting_arg}（目前設定：{', '.join(meeting_codes)}）"}]

    if target_code:
        dates = _list_meeting_dates(notes_root, target_code)
    else:
        dates = []
        for mc in meeting_codes:
            dates.extend(_list_meeting_dates(notes_root, mc))
        dates.sort(key=lambda d: (d["date"], d.get("mtime", 0.0)), reverse=True)

    if not dates:
        scope = target_code or "、".join(meeting_codes)
        return [{"type": "send_text", "text": f"在筆記資料夾中找不到會議 {scope} 的任何會議筆記資料夾。"}]

    want_date = (date_arg or "latest").strip().lower()
    entry = None
    if want_date in ("", "latest"):
        entry = dates[0]
    else:
        for d in dates:
            if d["date"] == want_date:
                entry = d
                break
    if entry is None:
        avail = "、".join(f"{d['meeting_code']}({d['date']})" for d in dates[:6])
        return [{"type": "send_text", "text": f"找不到 {want_date} 的會議筆記；目前可用的筆記有：{avail}"}]

    code = entry["meeting_code"]
    fmt = (fmt_arg or "docx").strip().lower()
    if fmt not in ("docx", "md"):
        fmt = "docx"

    if fmt == "docx":
        src_path, err = _export_docx_if_needed(
            entry["folder"], entry["md"], entry["docx"], dry_run=dry_run
        )
        if err:
            return [{"type": "send_text", "text": err}]
    else:
        src_path = entry["md"]
        if not src_path or not os.path.isfile(src_path):
            return [{"type": "send_text", "text": f"找不到 {entry['date']} 的 會議筆記.md。"}]

    src_base = os.path.basename(src_path)
    if re.match(r"^\d{4}-\d{2}-\d{2}_會議筆記", src_base):
        staged_name = src_base
    else:
        staged_name = f"{code}_{entry['date']}_會議筆記.{fmt}"
    staged_path = os.path.join(STAGED_NOTES_DIR, staged_name)
    if not dry_run:
        os.makedirs(STAGED_NOTES_DIR, exist_ok=True)
        shutil.copy2(src_path, staged_path)
    _log(f"send_meet_notes dry_run={dry_run} code={code} src={src_path} staged={staged_path}")
    return [
        {"type": "send_text", "text": f"即將傳送會議 {code}（{entry['date']}）的 {fmt.upper()} 筆記檔。"},
        {"type": "send_file", "path": staged_path},
    ]


def execute_meet_custom_actions(raw_obj_or_text, dry_run=False, max_actions=5):
    """Parse Meet controller JSON output and execute/resolve custom actions."""
    obj = _extract_json_obj(raw_obj_or_text)
    if not obj or not isinstance(obj.get("actions"), list):
        return [], "invalid", False

    raw_actions = obj["actions"]
    truncated = len(raw_actions) > max_actions
    out = []
    has_text = False

    for item in raw_actions[:max_actions]:
        if not isinstance(item, dict):
            continue
        kind = (item.get("type") or "").strip()
        if kind == "send_text":
            txt = _collapse_text(item.get("text"))
            if txt:
                out.append({"type": "send_text", "text": txt})
                has_text = True
        elif kind == "set_meeting_url":
            res = _handle_set_meeting_url(item, dry_run=dry_run)
            out.extend(res)
            has_text = True
        elif kind == "set_assistant_name":
            res = _handle_set_assistant_name(
                item.get("name"), item.get("aliases"), dry_run=dry_run
            )
            out.extend(res)
            has_text = True
        elif kind == "send_meet_notes":
            res = _handle_send_meet_notes(
                item.get("date"),
                item.get("format"),
                meeting_arg=item.get("meeting"),
                dry_run=dry_run,
            )
            for a in res:
                if a.get("type") == "send_text":
                    if has_text and any(x.get("type") == "send_file" for x in res):
                        continue
                    has_text = True
                out.append(a)

    return out, "meet_json", truncated


def handle_group_command(
    command,
    m,
    messages,
    contacts,
    self_mid,
    limit,
    chat_name,
    dry_run,
    call_fn,
    transcript,
    now_s,
    net_note="",
    max_actions=5,
):
    """Full pipeline called by line_cli.py for messages in the Meet report LINE group."""
    _ensure_automation_path()
    import line_common as lc

    sender_mid = (m.get("from") or "").strip()
    sender_name = lc.display_name(sender_mid, contacts)
    ctx = collect_meet_context(command)
    prompt = build_meet_prompt(
        command,
        sender_name,
        transcript,
        now_s,
        net_note=net_note,
        context=ctx,
    )
    raw = call_fn(prompt)
    if not raw:
        _log(f"empty LLM reply for id={m.get('_id')} from={sender_mid}")
        return [], "empty", False
    actions, source, truncated = execute_meet_custom_actions(
        raw, dry_run=dry_run, max_actions=max_actions
    )
    _log(
        f"cmd id={m.get('_id')} from={sender_name}({sender_mid}) "
        f"cmd={command!r} dry_run={dry_run} actions={actions}"
    )
    return actions, source, truncated


def _cmd_status(_args):
    ctx = collect_meet_context()
    print(json.dumps(ctx, ensure_ascii=False, indent=2))
    return 0


def _cmd_simulate(args):
    _ensure_automation_path()
    import group_actions as ga
    import line_cli

    cfg = load_meet_config()
    room = (args.to or cfg["line_group_room"]).strip()
    sender_mid = args.frm.strip()
    allowed_room = is_meet_room(room)
    allowed_cmd = is_meet_commander(sender_mid)
    sender_name = cfg["line_commanders"].get(sender_mid.lower(), sender_mid)

    fake_args = line_cli.build_parser().parse_args(
        ["ai", "--group-bot", "--dry-run"]
    )
    fake_m = {
        "_id": "sim-0",
        "from": sender_mid,
        "to": room,
        "text": args.text,
        "contentType": 0,
        "contentMeta": "",
    }
    if "@小助手" in args.text or "@雅英" in args.text or args.mention_meta:
        fake_m["contentMeta"] = json.dumps({
            "MENTION": json.dumps({
                "MENTIONEES": [{"S": 0, "E": 4, "M": fake_args.self_mid}]
            })
        })
    ignore_reason, path = line_cli._groupbot_decision(
        fake_m, fake_args, {sender_mid: sender_name}
    )
    out = {
        "room": room,
        "is_meet_room": allowed_room,
        "from": sender_mid,
        "is_meet_commander": allowed_cmd,
        "decision_ignore_reason": ignore_reason,
        "decision_mention_path": path,
    }
    if not ignore_reason:
        now = ga.now_taipei()
        actions, source, truncated = handle_group_command(
            command=args.text,
            m=fake_m,
            messages={},
            contacts={sender_mid: sender_name},
            self_mid=fake_args.self_mid,
            limit=8,
            chat_name=cfg["line_group_name"],
            dry_run=args.dry_run,
            call_fn=line_cli._call,
            transcript="",
            now_s=ga.iso8(now),
            net_note=line_cli._network_time_note(now),
        )
        out["source"] = source
        out["truncated"] = truncated
        out["actions"] = actions
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Google Meet LINE controller helper")
    sub = ap.add_subparsers(dest="sub", required=True)
    p_st = sub.add_parser("status", help="print collected Google Meet context")
    p_st.set_defaults(func=_cmd_status)

    p_sim = sub.add_parser("simulate", help="simulate a group message decision & response")
    p_sim.add_argument("--from", dest="frm", required=True, help="sender MID")
    p_sim.add_argument("--to", default=None, help="group room MID (defaults to meet_config.json)")
    p_sim.add_argument("--text", required=True, help="message text")
    p_sim.add_argument("--mention-meta", action="store_true", help="attach synthetic @bot metadata")
    p_sim.add_argument("--dry-run", action="store_true", default=True, help="do not mutate config or send")
    p_sim.set_defaults(func=_cmd_simulate)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

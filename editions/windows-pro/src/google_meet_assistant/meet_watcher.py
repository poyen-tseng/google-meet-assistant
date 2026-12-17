"""24/7 zero-token Google Meet lobby watcher & auto-lifecycle manager."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import decision_engine  # noqa: E402
import meet_bridge  # noqa: E402

PID_FILE = BASE_DIR / "meet_watcher.pid"
STATUS_FILE = BASE_DIR / "meet_watcher_status.json"
LOG_FILE = BASE_DIR / "meet_watcher.log"
LOG_MAX_BYTES = 2 * 1024 * 1024
ENABLE_FILE_LOG = True
MUTEX_NAME = r"Local\OpenBotGoogleMeetWatcherMutex"
DEFAULT_PROFILE_DIR = BASE_DIR / "watcher_edge_profile"
BRIDGE_HEALTH_URL = "http://127.0.0.1:18765/health"
NO_WINDOW_FLAGS = 0x08000000 if os.name == "nt" else 0
LOCK_FILES = ("SingletonLock", "SingletonSocket", "SingletonCookie")


def rotate_log_if_needed(log_path: Path = LOG_FILE, max_bytes: int = LOG_MAX_BYTES) -> None:
    try:
        if log_path.is_file() and log_path.stat().st_size >= max_bytes:
            backup = log_path.with_name(log_path.name + ".1")
            os.replace(log_path, backup)
    except OSError:
        pass


def log_msg(msg: str) -> None:
    if not ENABLE_FILE_LOG:
        return
    ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts_str}] {msg}"
    try:
        rotate_log_if_needed()
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def acquire_single_instance_mutex(name: str = MUTEX_NAME) -> tuple[Any, bool]:
    """Acquire a Windows named mutex to ensure only one watcher daemon runs at a time."""
    if os.name != "nt":
        return None, True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    handle = kernel32.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not handle:
        return None, True
    if err == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None, False
    return handle, True


def release_single_instance_mutex(handle: Any) -> None:
    if os.name != "nt" or not handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def _inspect_edge_profile_procs(profile_dir: Path) -> tuple[list[int], list[int]]:
    """Return (visible_pids, headless_pids) of msedge.exe processes using profile_dir."""
    needles = {str(profile_dir).lower()}
    try:
        needles.add(str(profile_dir.resolve()).lower())
    except OSError:
        pass

    visible_pids: list[int] = []
    headless_pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name != "msedge.exe":
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if not any(n in cmd for n in needles):
                continue
            if "--headless" in cmd:
                headless_pids.append(proc.info["pid"])
            else:
                visible_pids.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return visible_pids, headless_pids


def _cleanup_stale_profile(profile_dir: Path) -> str:
    """Clean stale headless Edge processes and Singleton* lock files without touching visible Edge."""
    visible_pids, headless_pids = _inspect_edge_profile_procs(profile_dir)
    if visible_pids:
        return "visible_in_use"

    if headless_pids:
        procs: list[psutil.Process] = []
        for pid in headless_pids:
            try:
                p = psutil.Process(pid)
                p.terminate()
                procs.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        _, alive = psutil.wait_procs(procs, timeout=3)
        for p in alive:
            try:
                p.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=1)
        log_msg(f"cleaned stale headless Edge pids for watcher profile: {headless_pids}")

    visible_after, headless_after = _inspect_edge_profile_procs(profile_dir)
    if visible_after:
        return "visible_in_use"
    if not headless_after and profile_dir.is_dir():
        for fname in LOCK_FILES:
            fpath = profile_dir / fname
            try:
                if fpath.exists() or fpath.is_symlink():
                    fpath.unlink(missing_ok=True)
                    log_msg(f"removed stale Edge lock file: {fname}")
            except OSError:
                pass
    return "ready"


def get_watcher_config() -> dict[str, Any]:
    raw = decision_engine.read_config().get("watcher")
    w = dict(raw) if isinstance(raw, dict) else {}
    return {
        "poll_interval_s": int(w.get("poll_interval_s") or 60),
        "in_meeting_poll_s": int(w.get("in_meeting_poll_s") or 15),
        "min_humans_to_start": int(w.get("min_humans_to_start") or 2),
        "min_humans_to_stay": int(w.get("min_humans_to_stay") or 2),
        "join_grace_seconds": int(w.get("join_grace_seconds") or 180),
        "end_grace_seconds": int(w.get("end_grace_seconds") or 180),
        "presence_stale_seconds": int(w.get("presence_stale_seconds") or 90),
        "rejoin_stale_seconds": int(w.get("rejoin_stale_seconds") or 180),
        "rejoin_cooldown_seconds": int(w.get("rejoin_cooldown_seconds") or 180),
        "out_of_call_grace_seconds": int(w.get("out_of_call_grace_seconds") or 20),
        "ending_timeout_seconds": int(w.get("ending_timeout_seconds") or 240),
        "start_cooldown_seconds": int(w.get("start_cooldown_seconds") or 300),
        "end_cooldown_seconds": int(w.get("end_cooldown_seconds") or 120),
        "word_export_interval_s": int(w.get("word_export_interval_s") or 900),
        "auth_retry_seconds": int(w.get("auth_retry_seconds") or 600),
        "auth_account": str(w.get("auth_account") or "").strip(),
        "edge_profile_dir": str(w.get("edge_profile_dir") or DEFAULT_PROFILE_DIR),
    }


def build_auth_meeting_url(meeting_url: str, auth_account: str) -> str:
    if not auth_account:
        return meeting_url
    sep = "&" if "?" in meeting_url else "?"
    return f"{meeting_url}{sep}authuser={auth_account}"


_LOBBY_SNAPSHOT_JS = """() => {
    const url = window.location.href || '';
    const text = (document.body && document.body.innerText) || '';
    const btns = Array.from(document.querySelectorAll('button, [role="button"]'));
    const hasJoinBtn = btns.some((b) => /立即加入|加入|要求加入|Join now|Ask to join/i.test(b.innerText || b.getAttribute('aria-label') || ''));
    const hasSignIn = /accounts\\.google\\.com/i.test(url) ||
        (!hasJoinBtn && /登入|Sign in|Use a different account|你無法加入這場視訊通話|無法加入這場視訊通話|You can't join this video call/i.test(text));
    const loading = /正在尋找這場通話的其他參與者|正在寻找这场通话的其他参与者|Getting ready|Looking for others/i.test(text);
    const settled = /目前沒有其他參與者|沒有其他參與者|正在通話中|在通話中|已加入這場通話|已加入這場視訊通話|已加入通話|in this call|joined this call|No one else is here/i.test(text);
    const avatars = document.querySelectorAll('img[src*="googleusercontent.com"]').length;
    return { url, title: document.title || '', text, hasJoinBtn, hasSignIn, loading, settled, avatars };
}"""


def inspect_lobbies_dom_with_edge(
    meeting_urls: list[str],
    profile_dir: str | Path,
    auth_account: str = "",
    wait_settle_s: float = 15.0,
) -> dict[str, dict[str, Any]]:
    """Open multiple Meet pre-join lobbies in parallel tabs within one headless Edge context."""
    from playwright.sync_api import sync_playwright

    urls = list(dict.fromkeys(str(u).strip() for u in meeting_urls if str(u or "").strip()))
    if not urls:
        return {}

    profile_path = Path(profile_dir)
    profile_path.mkdir(parents=True, exist_ok=True)

    if _cleanup_stale_profile(profile_path) == "visible_in_use":
        return {u: {"visible_in_use": True} for u in urls}

    target_urls = {u: build_auth_meeting_url(u, auth_account) for u in urls}
    results: dict[str, dict[str, Any]] = {}

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_path),
            channel="msedge",
            headless=True,
            args=[
                "--disable-gpu",
                "--mute-audio",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        )
        context.set_default_timeout(20000)
        try:
            pages: dict[str, Any] = {}
            first_page = context.pages[0] if context.pages else context.new_page()
            for idx, m_url in enumerate(urls):
                page = first_page if idx == 0 else context.new_page()
                pages[m_url] = page

            for m_url, page in pages.items():
                try:
                    page.goto(target_urls[m_url], wait_until="domcontentloaded", timeout=30000)
                except Exception as exc:
                    results[m_url] = {
                        "url": target_urls[m_url],
                        "error": f"{type(exc).__name__}: {exc}",
                    }

            snapshots: dict[str, dict[str, Any]] = {}
            settled_urls: set[str] = set()
            deadline = time.time() + wait_settle_s
            while time.time() < deadline:
                for m_url, page in pages.items():
                    if m_url in results or m_url in settled_urls:
                        continue
                    try:
                        snap = page.evaluate(_LOBBY_SNAPSHOT_JS)
                        snapshots[m_url] = snap
                        if snap.get("hasSignIn") or (snap.get("settled") and not snap.get("loading")):
                            settled_urls.add(m_url)
                    except Exception as exc:
                        snapshots[m_url] = {
                            "url": target_urls[m_url],
                            "text": "",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                if len(settled_urls) + len(results) >= len(pages):
                    break
                time.sleep(1.0)

            for m_url, page in pages.items():
                if m_url in results or m_url in snapshots:
                    continue
                try:
                    snapshots[m_url] = page.evaluate(_LOBBY_SNAPSHOT_JS)
                except Exception as exc:
                    snapshots[m_url] = {
                        "url": target_urls[m_url],
                        "text": "",
                        "error": f"{type(exc).__name__}: {exc}",
                    }

            for m_url in urls:
                if m_url in results:
                    continue
                snap = snapshots.get(m_url) or {}
                if snap.get("error") and not snap.get("text"):
                    results[m_url] = {
                        "url": snap.get("url", target_urls[m_url]),
                        "error": snap["error"],
                    }
                    continue
                results[m_url] = {
                    "url": snap.get("url", target_urls[m_url]),
                    "title": snap.get("title", ""),
                    "text": snap.get("text", ""),
                    "has_join_btn": bool(snap.get("hasJoinBtn")),
                    "has_sign_in": bool(snap.get("hasSignIn")),
                    "avatar_count": max(0, int(snap.get("avatars") or 0) - (1 if not snap.get("hasSignIn") else 0)),
                }
            return results
        finally:
            try:
                context.close()
            except Exception:
                pass
            _cleanup_stale_profile(profile_path)


def inspect_lobby_dom_with_edge(
    meeting_url: str,
    profile_dir: str | Path,
    auth_account: str = "",
    wait_settle_s: float = 15.0,
) -> dict[str, Any]:
    """Open Meet pre-join lobby using Edge persistent profile (headless) and inspect DOM."""
    res = inspect_lobbies_dom_with_edge(
        meeting_urls=[meeting_url],
        profile_dir=profile_dir,
        auth_account=auth_account,
        wait_settle_s=wait_settle_s,
    )
    return res.get(meeting_url, {})


def _build_lobby_verdict(
    meeting_url: str,
    dom: dict[str, Any],
    priority: int,
    assistant_names: list[str],
    min_humans: int,
    checked_at: str,
) -> dict[str, Any]:
    code = decision_engine.meeting_code_from_url(meeting_url)
    if dom.get("error"):
        return {
            "meeting_url": meeting_url,
            "meeting_code": code,
            "priority": priority,
            "ok": False,
            "auth_required": False,
            "recognized": False,
            "has_enough_humans": False,
            "human_count": None,
            "total_count": None,
            "source": "browser_error",
            "reason": str(dom.get("error")),
            "url": str(dom.get("url") or meeting_url),
            "checked_at": checked_at,
        }

    if dom.get("visible_in_use"):
        return {
            "meeting_url": meeting_url,
            "meeting_code": code,
            "priority": priority,
            "ok": False,
            "auth_required": False,
            "recognized": False,
            "has_enough_humans": False,
            "human_count": None,
            "total_count": None,
            "source": "profile_busy",
            "reason": "profile_in_use_by_visible_edge",
            "checked_at": checked_at,
        }

    url = str(dom.get("url") or "")
    text = str(dom.get("text") or "")
    needs_auth_text = bool(re.search(r"登入|Sign in|你無法加入這場視訊通話|無法加入這場視訊通話|you can'?t join this video call", text, re.I))
    if dom.get("has_sign_in") or ("accounts.google.com" in url) or (not dom.get("has_join_btn") and needs_auth_text):
        return {
            "meeting_url": meeting_url,
            "meeting_code": code,
            "priority": priority,
            "ok": True,
            "auth_required": True,
            "recognized": False,
            "has_enough_humans": False,
            "human_count": None,
            "total_count": None,
            "source": "auth_check",
            "reason": "login_required",
            "url": url,
            "checked_at": checked_at,
        }

    verdict = decision_engine.judge_lobby_participants(
        meeting_url=meeting_url,
        lobby_text=text,
        avatar_count=int(dom.get("avatar_count") or 0),
        assistant_names=assistant_names,
        min_humans=min_humans,
    )
    verdict["meeting_url"] = meeting_url
    verdict["meeting_code"] = code
    verdict["priority"] = priority
    verdict["ok"] = True
    verdict["auth_required"] = False
    verdict["url"] = url
    verdict["checked_at"] = checked_at
    return verdict


def select_winning_lobby(results: list[dict[str, Any]], min_humans: int) -> dict[str, Any] | None:
    """Pick the qualifying meeting with highest human_count; break ties by lowest priority number."""
    qualifying = [
        r for r in results
        if r.get("recognized") and (r.get("human_count") or 0) >= min_humans
    ]
    if not qualifying:
        return None
    return max(
        qualifying,
        key=lambda r: (int(r.get("human_count") or 0), -int(r.get("priority") or 999)),
    )


def check_lobbies_once(
    meeting_urls: list[str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect one or more configured Meet lobbies in parallel tabs and select a winner if any."""
    wcfg = cfg or get_watcher_config()
    all_configured = decision_engine.get_meeting_urls()
    raw_targets = meeting_urls if meeting_urls is not None else all_configured
    targets = list(dict.fromkeys(str(u).strip() for u in raw_targets if str(u or "").strip()))
    if not targets:
        targets = list(all_configured)

    assistant_names = decision_engine.get_assistant_names()
    checked_at = datetime.now(timezone.utc).isoformat()
    try:
        dom_map = inspect_lobbies_dom_with_edge(
            meeting_urls=targets,
            profile_dir=wcfg["edge_profile_dir"],
            auth_account=wcfg["auth_account"],
        )
    except Exception as exc:
        err_reason = f"{type(exc).__name__}: {exc}"
        results = [
            _build_lobby_verdict(
                meeting_url=u,
                dom={"error": err_reason},
                priority=(all_configured.index(u) + 1) if u in all_configured else (idx + 1),
                assistant_names=assistant_names,
                min_humans=wcfg["min_humans_to_start"],
                checked_at=checked_at,
            )
            for idx, u in enumerate(targets)
        ]
        return {
            "ok": False,
            "auth_required": False,
            "results": results,
            "selected": None,
            "reason": err_reason,
            "checked_at": checked_at,
        }

    results: list[dict[str, Any]] = []
    for idx, u in enumerate(targets):
        prio = (all_configured.index(u) + 1) if u in all_configured else (idx + 1)
        dom = dom_map.get(u) or {"error": "missing_dom_result"}
        results.append(
            _build_lobby_verdict(
                meeting_url=u,
                dom=dom,
                priority=prio,
                assistant_names=assistant_names,
                min_humans=wcfg["min_humans_to_start"],
                checked_at=checked_at,
            )
        )

    selected = select_winning_lobby(results, wcfg["min_humans_to_start"])
    any_ok = any(r.get("ok") for r in results)
    any_usable = any(r.get("ok") and not r.get("auth_required") for r in results)
    any_auth = any(r.get("auth_required") for r in results)
    return {
        "ok": any_ok,
        "auth_required": bool(any_auth and not any_usable),
        "results": results,
        "selected": selected,
        "checked_at": checked_at,
    }


def check_lobby_once(
    cfg: dict[str, Any] | None = None,
    meeting_url: str | None = None,
) -> dict[str, Any]:
    """Inspect single or configured lobbies once and return the winning or primary verdict."""
    if meeting_url:
        multi = check_lobbies_once(meeting_urls=[meeting_url], cfg=cfg)
        return dict(multi["results"][0])
    multi = check_lobbies_once(cfg=cfg)
    results = multi.get("results") or []
    primary = dict(multi.get("selected") or (results[0] if results else {
        "ok": False,
        "auth_required": bool(multi.get("auth_required")),
        "recognized": False,
        "has_enough_humans": False,
        "human_count": None,
        "total_count": None,
        "source": "empty",
        "reason": "no_meeting_urls",
        "checked_at": multi.get("checked_at"),
    }))
    if multi.get("auth_required") and not multi.get("selected"):
        primary["auth_required"] = True
    primary["lobby_results"] = results
    return primary


def get_bridge_health(timeout_s: float = 3.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(BRIDGE_HEALTH_URL, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _ps_exe() -> str:
    return shutil.which("pwsh") or shutil.which("powershell.exe") or "powershell.exe"


def _run_ps_script(script_name: str, extra_args: list[str] | None = None, timeout_s: int = 90) -> tuple[bool, str]:
    script_path = BASE_DIR / script_name
    cmd = [_ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)]
    if extra_args:
        cmd.extend(extra_args)
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            creationflags=NO_WINDOW_FLAGS,
        )
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        return res.returncode == 0, out
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


RUNNER_PORT = 18767
RUNNER_CHAT_API = f"POST http://127.0.0.1:{RUNNER_PORT}/chat  body: {{\"text\": \"...\"}}"
EDGE_JOIN_NOTE = (
    "join_backend=edge：小助手由本機實體 Edge（meet_edge_runner.py）入會，會議聲音由本機 Whisper 轉錄。"
    "請勿用 openbot_browser 開啟或加入 Meet；聊天室回覆請改用 " + RUNNER_CHAT_API +
    "；狀態查詢 GET http://127.0.0.1:%d/status；入會、重連與離會由 meet_watcher 自動處理。" % RUNNER_PORT
)


def apply_pending_join_backend() -> None:
    """After a meeting ends, promote watcher.join_backend_next to watcher.join_backend (one-time switch)."""
    cfg_path = BASE_DIR / "meet_config.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        w = cfg.get("watcher") or {}
        nxt = str(w.get("join_backend_next") or "").strip().lower()
        if not nxt:
            return
        old = w.get("join_backend") or "openbot"
        w["join_backend"] = nxt
        w.pop("join_backend_next", None)
        cfg["watcher"] = w
        tmp = cfg_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, cfg_path)
        log_msg(f"join_backend switched {old} -> {nxt} after meeting end")
    except Exception as exc:
        log_msg(f"apply_pending_join_backend failed: {exc}")


def join_backend() -> str:
    try:
        w = decision_engine.read_config().get("watcher") or {}
        return str(w.get("join_backend") or "openbot").strip().lower()
    except Exception:
        return "openbot"


def runner_call(path: str, body: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any] | None:
    import urllib.request

    data = json.dumps(body or {}).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{RUNNER_PORT}{path}", data=data, method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except Exception:
        return None


class WatcherActions:
    """Side-effect adapter for live execution vs dry-run/unit-testing."""

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self._export_lock = threading.Lock()

    def get_health(self) -> dict[str, Any] | None:
        return get_bridge_health()

    def check_lobbies(self, meeting_urls: list[str] | None = None) -> dict[str, Any]:
        return check_lobbies_once(meeting_urls=meeting_urls)

    def check_lobby(self, meeting_url: str | None = None) -> dict[str, Any]:
        return check_lobby_once(meeting_url=meeting_url)

    def _post_event_retry(
        self,
        event_type: str,
        data: dict[str, Any],
        attempts: int = 3,
        delay_s: float = 4.0,
    ) -> dict[str, Any]:
        last: dict[str, Any] = {"status": "not_sent"}
        for i in range(max(1, attempts)):
            last = meet_bridge.post_event(event_type, data)
            if last.get("status") == "sent":
                return last
            if i + 1 < attempts:
                log_msg(f"webhook {event_type} attempt {i + 1} failed ({last}); retrying in {delay_s}s")
                time.sleep(delay_s)
        return last

    def send_start_webhook(self, lobby: dict[str, Any]) -> dict[str, Any]:
        target_url = str(lobby.get("meeting_url") or "").strip() or decision_engine.get_meeting_url()
        if self.dry_run:
            log_msg(f"[DRY-RUN] would send meet.start ({target_url}): lobby={lobby}")
            return {"webhook_sent": True, "webhook": {"status": "dry_run"}}
        backend = join_backend()
        if backend == "edge" and lobby.get("rejoin_reason"):
            # Rejoin is handled locally by the Edge runner; no agent turn needed.
            self.ensure_runner(target_url, force_join=True)
            log_msg(f"edge runner rejoin requested ({target_url}, {lobby.get('rejoin_reason')})")
            return {"webhook_sent": True, "webhook": {"status": "edge_runner_rejoin"}}
        health = get_bridge_health() or {}
        notes_file = str(health.get("notes_file") or meet_bridge.notes_file_path())
        extra: dict[str, Any] = {"joinBackend": backend}
        if backend == "edge":
            extra.update({"assistantJoinedBy": "meet_edge_runner", "chatApi": RUNNER_CHAT_API, "note": EDGE_JOIN_NOTE})
        ev = self._post_event_retry(
            "meet.start",
            {
                "meetingUrl": target_url,
                "notesFile": notes_file,
                "source": "meet_watcher",
                **extra,
                "lobby": {
                    "human_count": lobby.get("human_count"),
                    "total_count": lobby.get("total_count"),
                    "reason": lobby.get("reason"),
                    "matched_line": lobby.get("matched_line"),
                    "priority": lobby.get("priority"),
                },
            },
        )
        sent = ev.get("status") == "sent"
        log_msg(f"sent meet.start webhook ({target_url}, sent={sent}): {ev}")
        return {"webhook_sent": sent, "webhook": ev}

    def send_end_webhook(self, reason: str, meeting_url: str | None = None) -> dict[str, Any]:
        health = get_bridge_health() or {}
        target_url = str(meeting_url or health.get("meeting_url") or "").strip() or decision_engine.get_meeting_url()
        if self.dry_run:
            log_msg(f"[DRY-RUN] would send meet.end ({target_url}): reason={reason}")
            return {"webhook_sent": True, "webhook": {"status": "dry_run"}}
        notes_file = str(health.get("notes_file") or meet_bridge.notes_file_path())
        extra: dict[str, Any] = {"joinBackend": join_backend()}
        if extra["joinBackend"] == "edge":
            left = runner_call("/leave", {}, timeout=30)
            log_msg(f"edge runner leave: {left}")
            extra["note"] = "join_backend=edge：本機 Edge 入會程式已離開通話，不需用 openbot_browser 離開 Meet。"
        ev = self._post_event_retry(
            "meet.end",
            {
                "meetingUrl": target_url,
                "notesFile": notes_file,
                "source": "meet_watcher",
                "reason": reason,
                **extra,
            },
        )
        sent = ev.get("status") == "sent"
        log_msg(f"sent meet.end webhook ({target_url}, {reason}, sent={sent}): {ev}")
        return {"webhook_sent": sent, "webhook": ev}

    def start_meeting(self, lobby: dict[str, Any]) -> dict[str, Any]:
        target_url = str(lobby.get("meeting_url") or "").strip() or decision_engine.get_meeting_url()
        if self.dry_run:
            log_msg(f"[DRY-RUN] would start meeting ({target_url}): lobby={lobby}")
            return {"bridge": True, "whisper": True, "webhook_sent": True, "webhook": {"status": "dry_run"}, "meeting_url": target_url}
        decision_engine.set_active_meeting_url(target_url)
        log_msg(f"activated meeting_url={target_url} (humans={lobby.get('human_count')}, priority={lobby.get('priority')})")
        ok_b, out_b = _run_ps_script("start_bridge.ps1", timeout_s=45)
        ok_w, out_w = _run_ps_script("start_whisper.ps1", timeout_s=60)
        log_msg(f"start_bridge={ok_b} ({out_b[:160]}); start_whisper={ok_w} ({out_w[:160]})")
        if join_backend() == "edge":
            self.ensure_runner(target_url, restart=True)
        wh = self.send_start_webhook(lobby)
        return {"bridge": ok_b, "whisper": ok_w, "meeting_url": target_url, **wh}

    _runner_started_at = 0.0

    def ensure_runner(self, meeting_url: str | None, restart: bool = False, force_join: bool = False) -> None:
        """join_backend=edge: keep meet_edge_runner.py alive and in the given meeting."""
        if self.dry_run or join_backend() != "edge":
            return
        url = str(meeting_url or decision_engine.get_meeting_url())
        alive = runner_call("/health", timeout=3) is not None
        if restart or (not alive and time.time() - self._runner_started_at >= 60):
            self._runner_started_at = time.time()
            ok, out = _run_ps_script("start_edge_runner.ps1", ["-Url", url], timeout_s=60)
            log_msg(f"start_edge_runner ok={ok} ({out[:200]})")
            return
        if alive and force_join:
            res = runner_call("/join", {"url": url}, timeout=95)
            log_msg(f"edge runner /join: {res}")

    def stop_runner(self) -> None:
        if self.dry_run:
            return
        if join_backend() == "edge" or runner_call("/health", timeout=2) is not None:
            ok, out = _run_ps_script("start_edge_runner.ps1", ["-Stop"], timeout_s=40)
            log_msg(f"stop_edge_runner ok={ok} ({out[:160]})")

    def end_meeting(self, reason: str, meeting_url: str | None = None) -> dict[str, Any]:
        return self.send_end_webhook(reason, meeting_url=meeting_url)

    def line_fallback(self) -> None:
        """Safety net: meeting ended ~3.5 min ago; send the Word to LINE unless already sent.

        send_meeting_word_line.py checks line_sent.txt and a lock, so it never double-sends
        when the LINE傳送 teammate already did (or is doing) it.
        """
        if self.dry_run:
            log_msg("[DRY-RUN] would run send_meeting_word_line.py --source watcher_fallback")
            return
        py = BASE_DIR / ".venv" / "Scripts" / "python.exe"
        cmd = [str(py if py.exists() else sys.executable), "-I", str(BASE_DIR / "send_meeting_word_line.py"),
               "--source", "watcher_fallback"]
        try:
            subprocess.Popen(cmd, cwd=str(BASE_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=NO_WINDOW_FLAGS)
            log_msg("line fallback started (send_meeting_word_line.py, result in line_send.log)")
        except Exception as exc:
            log_msg(f"line fallback failed to start: {exc}")

    def force_stop_services(self) -> None:
        if self.dry_run:
            log_msg("[DRY-RUN] would force stop whisper & bridge")
            return
        self.stop_runner()
        ok_w, out_w = _run_ps_script("start_whisper.ps1", ["-Stop"], timeout_s=30)
        ok_b, out_b = _run_ps_script("start_bridge.ps1", ["-Stop"], timeout_s=30)
        log_msg(f"force_stop_services whisper={ok_w} ({out_w}); bridge={ok_b} ({out_b})")

    def export_word(self) -> None:
        if self.dry_run:
            log_msg("[DRY-RUN] would run export_word.ps1")
            return
        if not self._export_lock.acquire(blocking=False):
            return

        def _worker() -> None:
            try:
                ok, out = _run_ps_script("export_word.ps1", timeout_s=140)
                log_msg(f"auto export_word ok={ok}: {out[:200]}")
            finally:
                self._export_lock.release()

        threading.Thread(target=_worker, daemon=True).start()


def _webhook_ok(res: Any) -> bool:
    if res is None:
        return True
    if isinstance(res, dict):
        if "webhook_sent" in res:
            return bool(res["webhook_sent"])
        return True
    return bool(res)


class WatcherStateMachine:
    """Deterministic state machine for 24/7 multi-lobby meeting lifecycle control."""

    def __init__(self, actions: Any, cfg: dict[str, Any] | None = None) -> None:
        self.actions = actions
        self.cfg = dict(cfg or get_watcher_config())
        self.state = "IDLE"
        self.active_meeting_url: str | None = None
        self.url_cooldown_until: dict[str, float] = {}
        self.last_lobby_results: dict[str, dict[str, Any]] = {}
        self._last_configured_urls: list[str] = []
        self.last_lobby_check_at = 0.0
        self.auth_retry_at = 0.0
        self.starting_since = 0.0
        self.meeting_started_at = 0.0
        self.last_word_export_at = 0.0
        self.low_humans_since: float | None = None
        self.out_of_call_since: float | None = None
        self.last_rejoin_at = 0.0
        self.rejoin_count = 0
        self.ending_since = 0.0
        self.cooldown_until = 0.0
        self.last_lobby_result: dict[str, Any] | None = None
        self.last_transition_reason = "init"
        self.start_webhook_sent = True
        self.start_webhook_last_try = 0.0
        self.start_lobby_ctx: dict[str, Any] | None = None
        self.end_webhook_sent = True
        self.end_webhook_last_try = 0.0
        self.end_reason_ctx = ""
        self.end_meeting_url_ctx: str | None = None
        self.webhook_retry_interval_s = 20.0
        self.line_fallback_due_at = 0.0
        self.heartbeat_ts = time.time()

    def _configured_urls(self) -> list[str]:
        return decision_engine.get_meeting_urls()

    def _eligible_urls(self, ts: float) -> list[str]:
        configured = self._configured_urls()
        expired = [u for u, until in self.url_cooldown_until.items() if until <= ts]
        for u in expired:
            self.url_cooldown_until.pop(u, None)
        return [u for u in configured if self.url_cooldown_until.get(u, 0.0) <= ts]

    def _record_url_cooldown(self, url: str | None, cooldown_s: int, ts: float) -> bool:
        """Record per-URL cooldown; return True if another configured URL can still be polled."""
        if url:
            self.url_cooldown_until[url] = ts + cooldown_s
        return len(self._eligible_urls(ts)) > 0

    def _poll_lobbies(self, urls: list[str]) -> dict[str, Any]:
        check_multi = getattr(self.actions, "check_lobbies", None)
        if callable(check_multi):
            multi = check_multi(urls)
            results = list(multi.get("results") or [])
            for r in results:
                u = r.get("meeting_url")
                if u:
                    self.last_lobby_results[u] = r
            selected = multi.get("selected")
            if selected is None:
                selected = select_winning_lobby(results, self.cfg["min_humans_to_start"])
            self.last_lobby_result = selected or (results[0] if results else None)
            return {
                "auth_required": bool(multi.get("auth_required")),
                "results": results,
                "selected": selected,
            }

        lobby = self.actions.check_lobby()
        u = str(lobby.get("meeting_url") or (urls[0] if urls else decision_engine.get_meeting_url()))
        lobby.setdefault("meeting_url", u)
        lobby.setdefault("meeting_code", decision_engine.meeting_code_from_url(u))
        lobby.setdefault("priority", 1)
        self.last_lobby_results[u] = lobby
        self.last_lobby_result = lobby
        selected = (
            lobby
            if lobby.get("recognized") and (lobby.get("human_count") or 0) >= self.cfg["min_humans_to_start"]
            else None
        )
        return {
            "auth_required": bool(lobby.get("auth_required")),
            "results": [lobby],
            "selected": selected,
        }

    def _poll_single_lobby(self, meeting_url: str | None) -> dict[str, Any]:
        check_fn = self.actions.check_lobby
        if meeting_url:
            try:
                lobby = check_fn(meeting_url=meeting_url)
            except TypeError:
                lobby = check_fn()
        else:
            lobby = check_fn()
        u = str(lobby.get("meeting_url") or meeting_url or "").strip()
        if u:
            lobby.setdefault("meeting_url", u)
            self.last_lobby_results[u] = lobby
        self.last_lobby_result = lobby
        return lobby

    def _set_state(self, new_state: str, reason: str) -> None:
        if self.state != new_state:
            log_msg(f"state {self.state} -> {new_state} ({reason})")
        self.state = new_state
        self.last_transition_reason = reason

    def _begin_start(self, lobby: dict[str, Any], ts: float, reason_prefix: str = "humans") -> None:
        target_url = str(lobby.get("meeting_url") or "").strip() or self._configured_urls()[0]
        self.active_meeting_url = target_url
        res = self.actions.start_meeting(lobby)
        self.start_webhook_sent = _webhook_ok(res)
        self.start_webhook_last_try = ts
        self.start_lobby_ctx = lobby
        self.starting_since = ts
        self.out_of_call_since = None
        self.last_rejoin_at = 0.0
        code = decision_engine.meeting_code_from_url(target_url)
        self._set_state("STARTING", f"{reason_prefix}={lobby.get('human_count')}@{code}")

    def _trigger_rejoin(self, lobby: dict[str, Any], reason: str, ts: float) -> None:
        target_url = str(lobby.get("meeting_url") or self.active_meeting_url or "").strip() or self._configured_urls()[0]
        ctx = dict(lobby)
        ctx["meeting_url"] = target_url
        ctx["rejoin_reason"] = reason
        if not getattr(self.actions, "dry_run", False):
            try:
                decision_engine.set_active_meeting_url(target_url)
            except Exception:
                pass
        send_fn = getattr(self.actions, "send_start_webhook", None)
        res = send_fn(ctx) if callable(send_fn) else self.actions.start_meeting(ctx)
        sent = _webhook_ok(res)
        self.last_rejoin_at = ts
        self.out_of_call_since = None
        if sent:
            self.rejoin_count += 1
        log_msg(f"triggered meet.start rejoin ({reason}, humans={lobby.get('human_count')}, sent={sent})")

    def _begin_end(self, reason: str, ts: float) -> None:
        ended_url = self.active_meeting_url
        try:
            res = self.actions.end_meeting(reason=reason, meeting_url=ended_url)
        except TypeError:
            res = self.actions.end_meeting(reason=reason)
        self.end_webhook_sent = _webhook_ok(res)
        self.end_webhook_last_try = ts
        self.end_reason_ctx = reason
        self.end_meeting_url_ctx = ended_url
        self.ending_since = ts
        self.line_fallback_due_at = ts + float(self.cfg.get("line_fallback_after_s", 210))
        self._set_state("ENDING", reason)

    def _maybe_line_fallback(self, ts: float) -> None:
        if not self.line_fallback_due_at or ts < self.line_fallback_due_at:
            return
        self.line_fallback_due_at = 0.0
        fn = getattr(self.actions, "line_fallback", None)
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                log_msg(f"line fallback error: {exc}")

    def _finish_ended_meeting(self, cooldown_s: int, base_reason: str, ts: float) -> None:
        ended_url = self.active_meeting_url or self.end_meeting_url_ctx
        ended_code = decision_engine.meeting_code_from_url(ended_url) if ended_url else "unknown"
        has_other = self._record_url_cooldown(ended_url, cooldown_s, ts)
        stop_runner = getattr(self.actions, "stop_runner", None)
        if callable(stop_runner):
            try:
                stop_runner()
            except Exception as exc:
                log_msg(f"stop_runner failed: {exc}")
        if not getattr(self.actions, "dry_run", False) and isinstance(self.actions, WatcherActions):
            apply_pending_join_backend()
        self.active_meeting_url = None
        self.end_meeting_url_ctx = None
        self.low_humans_since = None
        self.out_of_call_since = None
        self.last_rejoin_at = 0.0
        self.last_lobby_check_at = 0.0
        if has_other:
            self._set_state("IDLE", f"{base_reason}:{ended_code}_cooldown_{cooldown_s}s_check_others")
        else:
            self.cooldown_until = min(self.url_cooldown_until.values(), default=ts + cooldown_s)
            self._set_state("COOLDOWN", base_reason)

    def step(self, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        self.heartbeat_ts = ts
        c = self.cfg
        self._maybe_line_fallback(ts)

        if self.state == "IDLE":
            health = self.actions.get_health()
            if isinstance(health, dict) and health.get("ok"):
                attached_url = decision_engine.normalize_meeting_url(health.get("meeting_url")) or str(health.get("meeting_url") or "").strip()
                self.active_meeting_url = attached_url or self._configured_urls()[0]
                self.meeting_started_at = ts
                self.last_word_export_at = ts
                self.low_humans_since = None
                self.out_of_call_since = None
                self.last_rejoin_at = 0.0
                self._set_state("IN_MEETING", "attached_to_running_bridge")
                return self.snapshot(ts)

            configured = self._configured_urls()
            if configured != self._last_configured_urls:
                self._last_configured_urls = list(configured)
                self.last_lobby_check_at = 0.0

            eligible = self._eligible_urls(ts)
            if not eligible:
                self.cooldown_until = min(
                    (self.url_cooldown_until.get(u, ts + c["end_cooldown_seconds"]) for u in configured),
                    default=ts + c["end_cooldown_seconds"],
                )
                self._set_state("COOLDOWN", "all_urls_in_cooldown")
                return self.snapshot(ts)

            if self.last_lobby_check_at == 0.0 or (ts - self.last_lobby_check_at >= c["poll_interval_s"]):
                polled = self._poll_lobbies(eligible)
                self.last_lobby_check_at = ts
                if polled["auth_required"]:
                    self.auth_retry_at = ts + c["auth_retry_seconds"]
                    self._set_state("AUTH_REQUIRED", "login_required")
                elif polled["selected"]:
                    self._begin_start(polled["selected"], ts, reason_prefix="humans")
            return self.snapshot(ts)

        if self.state == "AUTH_REQUIRED":
            if ts >= self.auth_retry_at:
                eligible = self._eligible_urls(ts) or self._configured_urls()
                polled = self._poll_lobbies(eligible)
                self.last_lobby_check_at = ts
                if polled["auth_required"]:
                    self.auth_retry_at = ts + c["auth_retry_seconds"]
                elif polled["selected"]:
                    self._begin_start(polled["selected"], ts, reason_prefix="auth_recovered_humans")
                else:
                    self._set_state("IDLE", "auth_recovered")
            return self.snapshot(ts)

        if self.state == "STARTING":
            if not self.start_webhook_sent and (ts - self.start_webhook_last_try >= self.webhook_retry_interval_s):
                retry_fn = getattr(self.actions, "send_start_webhook", None)
                res = retry_fn(self.start_lobby_ctx or {}) if retry_fn else self.actions.start_meeting(self.start_lobby_ctx or {})
                self.start_webhook_last_try = ts
                self.start_webhook_sent = _webhook_ok(res)

            health = self.actions.get_health()
            if self.start_webhook_sent and isinstance(health, dict) and health.get("ok"):
                self.meeting_started_at = self.starting_since or ts
                self.last_word_export_at = ts
                self.low_humans_since = None
                self.out_of_call_since = None
                self._set_state("IN_MEETING", "bridge_healthy")
            elif ts - self.starting_since >= c["join_grace_seconds"]:
                self.actions.force_stop_services()
                self._finish_ended_meeting(c["start_cooldown_seconds"], "start_timeout", ts)
            return self.snapshot(ts)

        if self.state == "IN_MEETING":
            health = self.actions.get_health()
            if not isinstance(health, dict) or not health.get("ok"):
                self._finish_ended_meeting(c["end_cooldown_seconds"], "bridge_stopped_externally", ts)
                return self.snapshot(ts)

            if ts - self.last_word_export_at >= c["word_export_interval_s"]:
                self.last_word_export_at = ts
                self.actions.export_word()

            ensure_runner = getattr(self.actions, "ensure_runner", None)
            if callable(ensure_runner):
                try:
                    ensure_runner(self.active_meeting_url)
                except Exception as exc:
                    log_msg(f"ensure_runner failed: {exc}")

            pres = health.get("presence")
            pres_fresh = isinstance(pres, dict) and (ts - float(pres.get("received_at") or 0.0) <= c["presence_stale_seconds"])

            if pres_fresh:
                call_ended = bool(pres.get("call_ended"))
                in_call = pres.get("in_call")
                humans = pres.get("humans")
                if call_ended or (humans is not None and int(humans) < c["min_humans_to_stay"]):
                    self.out_of_call_since = None
                    if self.low_humans_since is None:
                        self.low_humans_since = ts
                        log_msg(f"low humans detected via presence (humans={humans}, call_ended={call_ended})")
                    if ts - self.low_humans_since >= c["end_grace_seconds"]:
                        reason = "call_ended" if call_ended else f"presence_humans={humans}_for_{c['end_grace_seconds']}s"
                        # Tile counts undercount right after a (re)join: confirm with the lobby before ending.
                        lobby = self._poll_single_lobby(self.active_meeting_url)
                        self.last_lobby_check_at = ts
                        lh = lobby.get("human_count") if lobby.get("recognized") and not lobby.get("auth_required") else None
                        if lh is not None and int(lh) >= c["min_humans_to_stay"] and not call_ended:
                            log_msg(f"presence low humans ({humans}) not confirmed by lobby (humans={lh}); keep meeting")
                            self.low_humans_since = None
                        else:
                            self._begin_end(reason, ts)
                elif in_call is False:
                    if self.low_humans_since is not None:
                        if ts - self.low_humans_since >= c["end_grace_seconds"]:
                            self._begin_end(f"out_of_call_low_humans_for_{c['end_grace_seconds']}s", ts)
                    elif ts - self.meeting_started_at >= c["join_grace_seconds"]:
                        if self.out_of_call_since is None:
                            self.out_of_call_since = ts
                            log_msg(f"assistant out_of_call detected via presence ({pres.get('raw_label') or 'no_leave_btn'})")
                        if (
                            ts - self.out_of_call_since >= c["out_of_call_grace_seconds"]
                            and ts - self.last_rejoin_at >= c["rejoin_cooldown_seconds"]
                        ):
                            lobby = self._poll_single_lobby(self.active_meeting_url)
                            self.last_lobby_check_at = ts
                            if not lobby.get("auth_required") and lobby.get("recognized"):
                                lobby_humans = lobby.get("human_count")
                                if lobby_humans is not None and int(lobby_humans) < c["min_humans_to_stay"]:
                                    self.low_humans_since = self.out_of_call_since
                                    self.out_of_call_since = None
                                    log_msg(f"out_of_call confirmed meeting ended via lobby (humans={lobby_humans})")
                                    if ts - self.low_humans_since >= c["end_grace_seconds"]:
                                        self._begin_end(f"out_of_call_lobby_humans={lobby_humans}", ts)
                                elif lobby_humans is not None and int(lobby_humans) >= c["min_humans_to_start"]:
                                    self._trigger_rejoin(lobby, "presence_out_of_call", ts)
                else:
                    self.out_of_call_since = None
                    if humans is not None and int(humans) >= c["min_humans_to_stay"]:
                        if self.low_humans_since is not None:
                            log_msg(f"humans recovered to {humans}; reset end timer")
                        self.low_humans_since = None
            elif ts - self.meeting_started_at >= c["join_grace_seconds"]:
                self.out_of_call_since = None
                if ts - self.last_lobby_check_at >= c["poll_interval_s"]:
                    lobby = self._poll_single_lobby(self.active_meeting_url)
                    self.last_lobby_check_at = ts
                    if not lobby.get("auth_required") and lobby.get("recognized"):
                        humans = lobby.get("human_count")
                        if humans is not None and int(humans) < c["min_humans_to_stay"]:
                            if self.low_humans_since is None:
                                self.low_humans_since = ts
                                log_msg(f"low humans detected via fallback lobby (humans={humans})")
                            if ts - self.low_humans_since >= c["end_grace_seconds"]:
                                reason = f"fallback_lobby_humans={humans}_for_{c['end_grace_seconds']}s"
                                self._begin_end(reason, ts)
                        elif humans is not None and int(humans) >= c["min_humans_to_stay"]:
                            if self.low_humans_since is not None:
                                log_msg(f"fallback lobby humans recovered to {humans}; reset end timer")
                            self.low_humans_since = None
                            last_pres_at = float(pres.get("received_at") or 0.0) if isinstance(pres, dict) else 0.0
                            stale_for = ts - max(last_pres_at, self.meeting_started_at)
                            if (
                                int(humans) >= c["min_humans_to_start"]
                                and stale_for >= c["rejoin_stale_seconds"]
                                and (ts - self.last_rejoin_at >= c["rejoin_cooldown_seconds"])
                            ):
                                self._trigger_rejoin(lobby, f"stale_presence_{int(stale_for)}s", ts)
            return self.snapshot(ts)

        if self.state == "ENDING":
            health = self.actions.get_health()
            if not isinstance(health, dict) or not health.get("ok"):
                self._finish_ended_meeting(c["end_cooldown_seconds"], "services_stopped", ts)
                return self.snapshot(ts)

            if not self.end_webhook_sent and (ts - self.end_webhook_last_try >= self.webhook_retry_interval_s):
                retry_fn = getattr(self.actions, "send_end_webhook", None)
                if retry_fn:
                    try:
                        res = retry_fn(self.end_reason_ctx, meeting_url=self.end_meeting_url_ctx)
                    except TypeError:
                        res = retry_fn(self.end_reason_ctx)
                else:
                    res = self.actions.end_meeting(reason=self.end_reason_ctx)
                self.end_webhook_last_try = ts
                self.end_webhook_sent = _webhook_ok(res)

            if ts - self.ending_since >= c["ending_timeout_seconds"]:
                self.actions.force_stop_services()
                self._finish_ended_meeting(c["end_cooldown_seconds"], "ending_timeout_forced_stop", ts)
            return self.snapshot(ts)

        if self.state == "COOLDOWN":
            if ts >= self.cooldown_until or len(self._eligible_urls(ts)) > 0:
                self.last_lobby_check_at = 0.0
                self.low_humans_since = None
                self._set_state("IDLE", "cooldown_complete")
            return self.snapshot(ts)

        self._set_state("IDLE", "unknown_state_reset")
        return self.snapshot(ts)

    def next_sleep_seconds(self) -> float:
        if self.state in {"STARTING", "IN_MEETING", "ENDING"}:
            return float(self.cfg["in_meeting_poll_s"])
        if self.state == "AUTH_REQUIRED":
            return 30.0
        if self.state == "COOLDOWN":
            return 10.0
        return 10.0

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        configured = self._configured_urls()
        cooldowns = {
            u: round(max(0.0, until - ts), 1)
            for u, until in self.url_cooldown_until.items()
            if until > ts
        }
        lobby_results = {
            u: self.last_lobby_results[u]
            for u in configured
            if u in self.last_lobby_results
        }
        return {
            "pid": os.getpid(),
            "state": self.state,
            "reason": self.last_transition_reason,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "heartbeat_age_s": round(max(0.0, ts - self.heartbeat_ts), 1),
            "meeting_url": self.active_meeting_url or decision_engine.get_meeting_url(),
            "active_meeting_url": self.active_meeting_url,
            "meeting_urls": configured,
            "url_cooldowns": cooldowns,
            "start_webhook_sent": self.start_webhook_sent,
            "end_webhook_sent": self.end_webhook_sent,
            "low_humans_elapsed_s": round(ts - self.low_humans_since, 1) if self.low_humans_since else 0.0,
            "out_of_call_elapsed_s": round(ts - self.out_of_call_since, 1) if self.out_of_call_since else 0.0,
            "rejoin_count": self.rejoin_count,
            "last_lobby_result": self.last_lobby_result,
            "lobby_results": lobby_results,
        }


def write_status(snap: dict[str, Any]) -> None:
    try:
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, STATUS_FILE)
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Google Meet lobby watcher")
    parser.add_argument("--once", action="store_true", help="Run one lobby check, print JSON, and exit")
    parser.add_argument("--dry-run", action="store_true", help="Run daemon loop without executing start/end")
    args = parser.parse_args()

    if args.once:
        res = check_lobbies_once()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    mutex_handle, acquired = acquire_single_instance_mutex()
    if not acquired:
        log_msg(f"another meet_watcher instance already holds mutex; exiting pid={os.getpid()}")
        return 0

    PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    log_msg(f"meet_watcher started pid={os.getpid()} dry_run={args.dry_run}")
    actions = WatcherActions(dry_run=args.dry_run)
    sm = WatcherStateMachine(actions=actions, cfg=get_watcher_config())
    write_status(sm.snapshot())

    try:
        while True:
            try:
                sm.cfg = get_watcher_config()
                snap = sm.step()
                write_status(snap)
            except Exception as exc:
                log_msg(f"watcher loop error: {type(exc).__name__}: {exc}")
                write_status(sm.snapshot())
            time.sleep(sm.next_sleep_seconds())
    except KeyboardInterrupt:
        log_msg("meet_watcher stopped by KeyboardInterrupt")
    finally:
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        release_single_instance_mutex(mutex_handle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

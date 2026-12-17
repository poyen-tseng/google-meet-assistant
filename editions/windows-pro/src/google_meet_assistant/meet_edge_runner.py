"""Join Google Meet in a real (unmuted) Microsoft Edge window so the call audio reaches the
system output device, where meet_whisper.py records it for local transcription.

The runner owns one Edge window with a dedicated signed-in profile (edge_meet_profile), keeps it
in the call, injects meet_observer.js, and exposes a small control API on 127.0.0.1:

  GET  /status            -> current state (joined, url, participants, observer, last error)
  POST /chat   {"text"}   -> post a message to the Meet chat panel
  POST /join   {"url"?}   -> (re)join the meeting (optionally switch URL)
  POST /leave             -> leave the call and stop auto-rejoin
  POST /quit              -> leave and exit the runner

Usage: python meet_edge_runner.py --url https://meet.google.com/xxx-xxxx-xxx
       [--port 18767] [--observer-bridge-port 18765] [--no-observer] [--create-test-meeting]
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

BASE_DIR = Path(__file__).resolve().parent
PROFILE_DIR = BASE_DIR / "edge_meet_profile"
OBSERVER_JS = BASE_DIR / "meet_observer.js"
LOG = BASE_DIR / "meet_edge_runner.log"
STATUS_FILE = BASE_DIR / "meet_edge_runner_status.json"
PID_FILE = BASE_DIR / "meet_edge_runner.pid"
CONFIG_FILE = BASE_DIR / "meet_config.json"

LEAVE_RE = re.compile(r"離開通話|退出通話|Leave call", re.I)
JOIN_RE = re.compile(r"^(切換到這裡|在這裡切換|改在這裡|Switch here|立即加入|要求加入|加入通話|也在這裡加入|在這裡加入|Join now|Ask to join|Join here too)", re.I)
SWITCH_RE = re.compile(r"^(切換到這裡|在這裡切換|改在這裡|Switch here)", re.I)
MIC_OFF_RE = re.compile(r"^(關閉麥克風|Turn off microphone)", re.I)
CAM_OFF_RE = re.compile(r"^(關閉攝影機|Turn off camera)", re.I)
NO_DEVICES_RE = re.compile(r"(不使用麥克風和攝影機|不使用麥克風|Continue without microphone|without microphone and camera)", re.I)
CHAT_BTN_RE = re.compile(r"(與所有人進行即時通訊|即時通訊|Chat with everyone)", re.I)
DISMISS_RE = re.compile(r"^(知道了|我知道了|略過|暫時不要|不用了|Got it|Dismiss|Not now|No thanks)$", re.I)
# Safe buttons inside a blocking modal after joining (never leave/end/stop/allow style actions).
MODAL_SAFE_RE = re.compile(r"^(知道了|我知道了|了解|我瞭解|瞭解|確定|好|好的|關閉|略過|暫時不要|不用了|稍後再說|以後再說|"
                           r"Got it|OK|Okay|Close|Dismiss|Not now|No thanks|Maybe later|Understood)$", re.I)
CC_BTN_ON_RE = re.compile(r"^(開啟字幕|开启字幕|Turn on captions)", re.I)
# Visible modal that covers the call UI: an aria-modal dialog, or anything sitting on top of the hang-up button.
BLOCKING_DIALOG_JS = r"""
() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 40 && r.height > 30 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05; };
  const txt = (e) => ((e.getAttribute('aria-label') || '') + ' ' + (e.innerText || '')).replace(/\s+/g, ' ').trim().slice(0, 160);
  const modals = Array.from(document.querySelectorAll('[role=dialog][aria-modal=true],[role=alertdialog],dialog[open]')).filter(vis);
  if (modals.length) return {kind: 'modal', text: txt(modals[modals.length - 1])};
  const leave = Array.from(document.querySelectorAll('button[aria-label]'))
    .find(b => /離開通話|退出通話|Leave call/i.test(b.getAttribute('aria-label') || '') && vis(b));
  if (!leave) return null;
  const r = leave.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (!top || leave.contains(top) || top.contains(leave)) return null;
  const box = top.closest('[role=dialog],[role=alertdialog],[aria-modal]') || top;
  return {kind: 'covered', text: txt(box)};
}
"""
# Modal such as「要讓其他人在會議中聽到你的聲音嗎？」(mic permission prompt) that blocks the join button.
DIALOG_CLOSE_RE = re.compile(r"^(關閉對話方塊|Close dialog)$", re.I)
ENDED_RE = re.compile(r"(你已離開通話|已將你移出通話|通話已結束|有人將你移出會議|You left the meeting|You left the call|You've been removed|The call ended)", re.I)


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def auth_account() -> str:
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        return str((cfg.get("watcher") or {}).get("auth_account") or "")
    except Exception:
        return ""


def with_authuser(url: str) -> str:
    acct = auth_account()
    if not acct or not url.startswith("https://meet.google.com/"):
        return url
    p = urlparse(url)
    q = dict(parse_qsl(p.query))
    q.setdefault("authuser", acct)
    return urlunparse(p._replace(query=urlencode(q)))


class Runner:
    def __init__(self, url: str | None, observer: bool, bridge_port: int, create_test: bool) -> None:
        self.url = url
        self.observer_enabled = observer
        self.bridge_port = bridge_port
        self.create_test = create_test
        self.want_in_call = bool(url) or create_test
        self.cmds: "queue.Queue[tuple[str, dict, dict, threading.Event]]" = queue.Queue()
        self.status: dict[str, Any] = {"state": "starting", "pid": os.getpid()}
        self.last_join_try = 0.0
        self.join_attempts = 0
        self.quit = False
        self.pw = self.ctx = self.page = None

    # ---------- browser ----------
    def launch(self) -> None:
        from playwright.sync_api import sync_playwright

        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self.pw = sync_playwright().start()
        self.ctx = self.pw.chromium.launch_persistent_context(
            str(PROFILE_DIR),
            channel="msedge",
            headless=False,
            ignore_default_args=["--mute-audio", "--enable-automation"],
            no_viewport=True,
            args=[
                "--no-first-run",
                "--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                # Let the Meet page POST to the local bridge (127.0.0.1) without Local Network Access prompts.
                "--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling,LocalNetworkAccessChecks,"
                "BlockInsecurePrivateNetworkRequests,PrivateNetworkAccessSendPreflights,PrivateNetworkAccessRespectPreflightResults",
                "--window-size=1280,860",
            ],
        )
        self.ctx.set_default_timeout(15000)
        for extra in self.ctx.pages[1:]:
            try:
                extra.close()
            except Exception:
                pass
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        log(f"edge launched profile={PROFILE_DIR}")

    def _page(self):
        if self.page is None or self.page.is_closed():
            pages = [p for p in self.ctx.pages if not p.is_closed()]
            self.page = pages[0] if pages else self.ctx.new_page()
        return self.page

    def _btn(self, rx: re.Pattern):
        page = self._page()
        for b in page.query_selector_all("button[aria-label], [role=button][aria-label]"):
            try:
                if rx.search((b.get_attribute("aria-label") or "").strip()) and b.is_visible():
                    return b
            except Exception:
                continue
        return None

    def _btn_text(self, rx: re.Pattern):
        page = self._page()
        for b in page.query_selector_all("button, [role=button]"):
            try:
                t = (b.inner_text() or "").strip()
                if t and rx.search(t) and b.is_visible():
                    return b
            except Exception:
                continue
        return None

    def in_call(self) -> bool:
        return self._btn(LEAVE_RE) is not None

    def blocking_dialog(self) -> dict | None:
        try:
            return self._page().evaluate(BLOCKING_DIALOG_JS)
        except Exception:
            return None

    def clear_blocking_dialog(self, rounds: int = 4) -> dict | None:
        """Close a popup that sits over the call UI. Returns the dialog still blocking, or None when clear."""
        page = self._page()
        dlg = self.blocking_dialog()
        for _ in range(rounds):
            if not dlg:
                return None
            log(f"blocking dialog ({dlg.get('kind')}): {dlg.get('text')}")
            clicked = False
            for sel in ('[role=dialog][aria-modal=true]', '[role=alertdialog]', 'dialog[open]', '[role=dialog]'):
                for box in page.query_selector_all(sel):
                    try:
                        if not box.is_visible():
                            continue
                        for b in box.query_selector_all("button, [role=button]"):
                            label = ((b.get_attribute("aria-label") or "") or (b.inner_text() or "")).strip()
                            if b.is_visible() and (MODAL_SAFE_RE.search(label) or DIALOG_CLOSE_RE.search(label)):
                                b.click(timeout=3000)
                                log(f"dialog dismissed via button '{label}'")
                                clicked = True
                                break
                    except Exception:
                        continue
                    if clicked:
                        break
                if clicked:
                    break
            if not clicked:
                try:
                    page.keyboard.press("Escape")
                    log("dialog: pressed Escape")
                except Exception:
                    pass
            time.sleep(1)
            dlg = self.blocking_dialog()
        if dlg:
            log(f"dialog still blocking after {rounds} tries: {dlg.get('text')}")
        return dlg

    def inject_observer(self) -> dict:
        if not self.observer_enabled:
            return {"skipped": True}
        page = self._page()
        src = OBSERVER_JS.read_text(encoding="utf-8")
        if self.bridge_port != 18765:
            src = src.replace("127.0.0.1:18765", f"127.0.0.1:{self.bridge_port}")
        page.evaluate("() => { try { window.__openbotMeetObserver && window.__openbotMeetObserver.stop(); } catch (e) {} }")
        res = page.evaluate(src)
        log(f"observer injected: {res}")
        return res if isinstance(res, dict) else {"result": res}

    def observer_state(self) -> dict | None:
        try:
            return self._page().evaluate(
                "() => { const o = window.__openbotMeetObserver; if (!o) return null;"
                " return {active: o.active, version: o.version, count: o.count,"
                " captionGuard: o.captionGuard || null, captionDiag: o.captionDiag || null,"
                " micOn: !!Array.from(document.querySelectorAll('button[aria-label]')).find(b => /^(關閉麥克風|Turn off microphone)/i.test(b.getAttribute('aria-label'))),"
                " camOn: !!Array.from(document.querySelectorAll('button[aria-label]')).find(b => /^(關閉攝影機|Turn off camera)/i.test(b.getAttribute('aria-label'))),"
                " ccButtons: Array.from(document.querySelectorAll('button[aria-label]')).map(b => b.getAttribute('aria-label')).filter(l => /字幕|caption/i.test(l)),"
                " slide: o.slideDiag ? {presenter: o.slideDiag.presenter || '', saved: o.slideDiag.saved,"
                " want: o.slideDiag.want, picked: o.slideDiag.picked, lastError: o.slideDiag.lastError,"
                " lastCheck: o.slideDiag.lastCheck} : null,"
                " presence: o.presenceDiag ? o.presenceDiag.lastPayload : null}; }"
            )
        except Exception:
            return None

    def create_test_meeting(self) -> None:
        page = self._page()
        page.goto(with_authuser("https://meet.google.com/new"), wait_until="domcontentloaded", timeout=45000)
        for _ in range(120):
            m = re.search(r"meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})", page.url)
            if m:
                self.url = f"https://meet.google.com/{m.group(1)}"
                log(f"created test meeting {self.url}")
                return
            time.sleep(0.5)
        raise RuntimeError(f"test meeting not created, url={page.url}")

    def join(self) -> dict:
        self.last_join_try = time.time()
        self.join_attempts += 1
        page = self._page()
        if self.create_test and not self.url:
            self.create_test_meeting()
        target = with_authuser(self.url or "")
        code = urlparse(self.url or "").path.strip("/")
        if code not in page.url:
            page.goto(target, wait_until="domcontentloaded", timeout=45000)
        deadline = time.time() + 60
        last_join_click = 0.0
        toggled: set[str] = set()
        while time.time() < deadline:
            if self.in_call():
                break
            b = self._btn_text(NO_DEVICES_RE)
            if b:
                b.click()
                time.sleep(1)
                continue
            self.dismiss_popups()
            for key, rx in (("mic", MIC_OFF_RE), ("cam", CAM_OFF_RE)):
                b = self._btn(rx)
                if b and key not in toggled:
                    b.click(timeout=5000)
                    toggled.add(key)
                    time.sleep(0.5)
            if time.time() - last_join_click >= 8:
                # Same account already in the call elsewhere: prefer moving the call here.
                b = self._btn_text(SWITCH_RE) or self._btn(SWITCH_RE) or self._btn_text(JOIN_RE) or self._btn(JOIN_RE)
                if b and not self._btn(MIC_OFF_RE):
                    try:
                        b.click(timeout=5000)
                        last_join_click = time.time()
                        log(f"clicked join ({target})")
                    except Exception as exc:
                        log(f"join click failed: {exc}")
                        # Something covers the button (usually a modal): close it and retry soon.
                        try:
                            page.keyboard.press("Escape")
                        except Exception:
                            pass
                        self.dismiss_popups()
                        last_join_click = 0.0
            time.sleep(1)
        if not self.in_call():
            btns = page.evaluate(
                "() => Array.from(document.querySelectorAll('button,[role=button]')).filter(b => b.offsetParent)"
                ".map(b => ((b.getAttribute('aria-label') || '') + '|' + (b.innerText || '').trim()).slice(0, 40))"
            )
            raise RuntimeError(f"not in call after 60s; buttons={btns}")
        self.join_attempts = 0
        time.sleep(2)
        self.dismiss_popups()
        blocked = self.clear_blocking_dialog()
        self.inject_observer()
        self.ensure_captions()
        if blocked:
            log(f"in call but UI blocked by dialog {self.url}")
            return {"ok": False, "in_call": True, "error": "blocked_by_dialog", "dialog": blocked, "url": self.url}
        log(f"in call {self.url}")
        return {"ok": True, "url": self.url}

    def captions_on(self) -> bool:
        return bool(self._page().query_selector('[role="region"][aria-label="字幕"], [role="region"][aria-label="Captions"]'))

    def ensure_captions(self) -> None:
        """Meet captions give speaker names to the Whisper transcript; click the CC button, else the 'c' shortcut."""
        if self.captions_on() or time.time() - getattr(self, "_last_cc_try", 0.0) < 20:
            return
        self._last_cc_try = time.time()
        page = self._page()
        if self.clear_blocking_dialog(rounds=2):
            log("ensure_captions skipped: dialog still blocking")
            return
        try:
            b = self._btn(CC_BTN_ON_RE)
            if b:
                b.click(timeout=5000)
                how = "button"
            else:
                page.evaluate("() => { const a = document.activeElement; if (a && /TEXTAREA|INPUT/.test(a.tagName)) a.blur(); }")
                page.keyboard.press("c")
                how = "'c'"
            time.sleep(1.5)
            log(f"captions toggled with {how}: now_on={self.captions_on()}")
        except Exception as exc:
            log(f"ensure_captions failed: {exc}")

    def dismiss_popups(self) -> None:
        for _ in range(3):
            b = self._btn_text(DISMISS_RE) or self._btn(DIALOG_CLOSE_RE)
            if not b:
                return
            try:
                b.click()
            except Exception:
                return
            time.sleep(0.5)

    def leave(self) -> dict:
        self.want_in_call = False
        b = self._btn(LEAVE_RE)
        if b:
            b.click()
            log("left call")
            time.sleep(1.5)
        try:
            self._page().goto("about:blank")
        except Exception:
            pass
        return {"ok": True, "left": bool(b)}

    def chat(self, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "empty_text"}
        if not self.in_call():
            return {"ok": False, "error": "not_in_call"}
        page = self._page()
        box = page.query_selector("textarea:visible")
        if not box:
            b = self._btn(CHAT_BTN_RE)
            if not b:
                return {"ok": False, "error": "chat_button_not_found"}
            b.click()
            page.wait_for_selector("textarea", state="visible", timeout=8000)
            box = page.query_selector("textarea:visible")
        if not box:
            return {"ok": False, "error": "chat_box_not_found"}
        if box.is_disabled():
            return {"ok": False, "error": "chat_disabled_by_host"}
        box.click()
        box.fill(text)
        box.press("Enter")
        time.sleep(1.2)
        shown = text[:30] in (page.inner_text("body") or "")
        log(f"chat sent shown={shown}: {text[:80]}")
        return {"ok": True, "shown": shown}

    # ---------- loop ----------
    def refresh_status(self, error: str | None = None) -> None:
        st: dict[str, Any] = {
            "pid": os.getpid(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "url": self.url,
            "want_in_call": self.want_in_call,
            "join_attempts": self.join_attempts,
        }
        blocked = None
        try:
            raw = self.in_call()
            blocked = self.blocking_dialog() if raw else None
            # in_call is only reported when the call UI is usable (no popup covering it).
            st["in_call"] = raw and not blocked
            st["in_call_raw"] = raw
            st["blocking_dialog"] = blocked
            st["page_url"] = self._page().url
            st["observer"] = self.observer_state()
        except Exception as exc:
            st["in_call"] = False
            st["error"] = f"{type(exc).__name__}: {exc}"
        if error:
            st["last_error"] = error
        elif self.status.get("last_error"):
            st["last_error"] = self.status["last_error"]
        if blocked:
            st["state"] = "blocked_by_dialog"
        else:
            st["state"] = "in_call" if st.get("in_call") else ("joining" if self.want_in_call else "idle")
        self.status = st
        try:
            STATUS_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass

    def handle(self, name: str, body: dict) -> dict:
        if name == "status":
            self.refresh_status()
            return self.status
        if name == "chat":
            return self.chat(str(body.get("text") or ""))
        if name == "join":
            if body.get("url"):
                self.url = str(body["url"]).split("?")[0]
            self.want_in_call = True
            return self.join()
        if name == "leave":
            return self.leave()
        if name == "quit":
            res = self.leave()
            self.quit = True
            return res
        return {"ok": False, "error": "unknown_command"}

    def run(self) -> None:
        self.launch()
        last_check = 0.0
        while not self.quit:
            try:
                name, body, out, ev = self.cmds.get(timeout=0.5)
                try:
                    out.update(self.handle(name, body))
                except Exception as exc:
                    out.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                    log(f"command {name} failed: {exc}")
                ev.set()
                continue
            except queue.Empty:
                pass
            now = time.time()
            if now - last_check < 5:
                continue
            last_check = now
            try:
                if self.want_in_call and not self.in_call():
                    backoff = min(120, 10 * (2 ** min(self.join_attempts, 4)))
                    if now - self.last_join_try >= (0 if self.join_attempts == 0 else backoff):
                        body_txt = ""
                        try:
                            body_txt = self._page().inner_text("body")[:400]
                        except Exception:
                            pass
                        if ENDED_RE.search(body_txt):
                            log(f"out of call: {ENDED_RE.search(body_txt).group(0)}; rejoining")
                        self.join()
                elif self.want_in_call:
                    # Popups can appear any time during the call (not only at join): clear them first.
                    if self.blocking_dialog():
                        self.clear_blocking_dialog(rounds=2)
                    obs = self.observer_state()
                    if self.observer_enabled and (not obs or not obs.get("active")):
                        self.inject_observer()
                    self.ensure_captions()
                self.refresh_status()
            except Exception as exc:
                log(f"loop error: {type(exc).__name__}: {exc}")
                self.refresh_status(error=f"{type(exc).__name__}: {exc}")
        try:
            self.ctx.close()
            self.pw.stop()
        except Exception:
            pass
        log("runner exited")


def serve(runner: Runner, port: int) -> None:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def _send(self, code: int, obj: dict) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _cmd(self, name: str, body: dict, timeout: float) -> None:
            out: dict = {}
            ev = threading.Event()
            runner.cmds.put((name, body, out, ev))
            if not ev.wait(timeout):
                self._send(504, {"ok": False, "error": "timeout"})
                return
            self._send(200, out)

        def do_GET(self):
            if self.path.startswith("/status"):
                self._cmd("status", {}, 15)
            elif self.path.startswith("/health"):
                self._send(200, {"ok": True, "pid": os.getpid(), "state": runner.status.get("state")})
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            name = self.path.strip("/").split("?")[0]
            if name not in {"chat", "join", "leave", "quit"}:
                self._send(404, {"error": "not_found"})
                return
            self._cmd(name, body, 90 if name == "join" else 30)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"control api on http://127.0.0.1:{port}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    ap.add_argument("--port", type=int, default=18767)
    ap.add_argument("--observer-bridge-port", type=int, default=18765)
    ap.add_argument("--no-observer", action="store_true")
    ap.add_argument("--create-test-meeting", action="store_true")
    a = ap.parse_args()
    PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    r = Runner(a.url.split("?")[0] if a.url else None, not a.no_observer, a.observer_bridge_port, a.create_test_meeting)
    serve(r, a.port)
    log(f"meet_edge_runner started pid={os.getpid()} url={a.url} test={a.create_test_meeting}")
    r.run()


if __name__ == "__main__":
    main()

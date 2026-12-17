"""一鍵把本次會議的 Word 筆記傳到 LINE 群組，輸出一行 JSON。

流程：find_meeting_word.ps1 找出（必要時重新產生）Word → 檢查 line_sent.txt 是否已傳
→ 取得傳送鎖（避免 LINE傳送 隊友與 watcher 備援同時傳）→ line_cli.py send-file
（結束碼 4 = 沒送出，等 15 秒重試一次）→ 0/6 時寫入 line_sent.txt。

用法：
  .venv\\Scripts\\python.exe -I send_meeting_word_line.py [--source NAME] [--dry-run] [--force]
結束碼：0 = 已傳或先前已傳；1 = 失敗（JSON 的 error 說明原因）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG_FILE = BASE / "meet_config.json"
LOCK = BASE / "line_send.lock"
LOG = BASE / "line_send.log"
LOCK_STALE_S = 600
RECENT_SENT_S = 90 * 60
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _read_line_config() -> dict:
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        return cfg.get("line") if isinstance(cfg.get("line"), dict) else {}
    except Exception:
        return {}


def _resolve_line_backend() -> tuple[str, str, Path | None, list[str] | None]:
    lcfg = _read_line_config()
    backend = (os.environ.get("LINE_BACKEND") or str(lcfg.get("backend") or "line_re")).strip().lower()
    py_exe = (os.environ.get("LINE_PYTHON_EXE") or str(lcfg.get("python_exe") or sys.executable)).strip()
    cli_dir_raw = (os.environ.get("LINE_CLI_DIR") or str(lcfg.get("line_re_automation_dir") or "")).strip()
    cli_dir = Path(cli_dir_raw) if cli_dir_raw else None
    linejs_cmd = lcfg.get("linejs_send_file_cmd") if isinstance(lcfg.get("linejs_send_file_cmd"), list) else None
    return backend, py_exe, cli_dir, linejs_cmd


def log(msg: str) -> None:
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except Exception:
        pass


def find_word() -> dict:
    ps = "pwsh" if subprocess.run(["where", "pwsh"], capture_output=True, creationflags=NO_WINDOW).returncode == 0 else "powershell"
    res = subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(BASE / "find_meeting_word.ps1")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, creationflags=NO_WINDOW,
    )
    lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip().startswith("{")]
    if not lines:
        return {"ok": False, "error": f"find_meeting_word 沒有輸出 JSON: {(res.stderr or res.stdout or '')[-300:]}"}
    return json.loads(lines[-1])


def already_sent(folder: str, docx_name: str) -> bool:
    p = Path(folder) / "line_sent.txt"
    if not p.exists():
        return False
    # 90 分鐘內剛傳過（例如備援先傳了改名前的 會議筆記.docx）也算已傳，避免同一場會議傳兩次。
    if time.time() - p.stat().st_mtime < RECENT_SENT_S:
        return True
    try:
        rows = p.read_text(encoding="utf-8-sig").splitlines()
    except Exception:
        return False
    return any(r.strip().startswith(docx_name + " ") or r.strip() == docx_name for r in rows)


def take_lock() -> bool:
    try:
        if LOCK.exists() and time.time() - LOCK.stat().st_mtime > LOCK_STALE_S:
            LOCK.unlink()
        fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()} {datetime.now().isoformat()}".encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False


def send_file(room: str, chat: str, docx: str, dry_run: bool) -> tuple[int, str]:
    backend, py_exe, cli_dir, linejs_cmd = _resolve_line_backend()
    if backend == "none":
        return 0, "line backend disabled (backend=none)"
    if backend == "linejs":
        if not linejs_cmd:
            return 1, "meet_config.json 缺少 line.linejs_send_file_cmd 設定"
        repl = {"{room}": room, "{chat}": chat, "{file}": docx}
        cmd = [repl.get(str(tok), str(tok)) for tok in linejs_cmd]
        if dry_run:
            cmd.append("--dry-run")
        try:
            res = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=240, creationflags=NO_WINDOW)
            return res.returncode, ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[-600:]
        except subprocess.TimeoutExpired:
            return 124, "linejs send-file timeout 240s"

    if cli_dir is None or not (cli_dir / "line_cli.py").is_file():
        return 1, "找不到 line-re automation/line_cli.py，請設定 meet_config.json line.line_re_automation_dir 或環境變數 LINE_CLI_DIR"
    cmd = [py_exe, "line_cli.py", "send-file", "--room", room, "--chat", chat, docx,
           "--file-root", str(Path(docx).parent)]
    if dry_run:
        cmd.append("--dry-run")
    try:
        res = subprocess.run(cmd, cwd=str(cli_dir), capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=240, creationflags=NO_WINDOW)
        return res.returncode, ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[-600:]
    except subprocess.TimeoutExpired:
        return 124, "send-file timeout 240s"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="manual")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="即使 line_sent.txt 已登記也再傳一次")
    a = ap.parse_args()
    out: dict = {"ok": False, "sent": False, "already_sent": False, "source": a.source, "dry_run": a.dry_run}
    t0 = time.time()

    def done(code: int) -> int:
        out["elapsed_s"] = round(time.time() - t0, 1)
        log(f"[{a.source}] {json.dumps(out, ensure_ascii=False)}")
        print(json.dumps(out, ensure_ascii=False))
        return code

    try:
        info = find_word()
    except Exception as exc:
        out["error"] = f"find_meeting_word 失敗: {exc}"
        return done(1)
    out.update({k: info.get(k) for k in ("docx", "folder", "date", "line_group_name", "line_group_room")})
    if not info.get("ok"):
        out["error"] = info.get("error") or "找不到 Word"
        return done(1)
    docx = info["docx"]
    name = Path(docx).name
    if not a.force and already_sent(info["folder"], name):
        out.update(ok=True, already_sent=True)
        return done(0)
    if not a.dry_run and not take_lock():
        out["error"] = "另一個傳送程序正在進行（line_send.lock），不重複傳"
        out["locked"] = True
        return done(1)
    try:
        code, tail = send_file(info["line_group_room"], info["line_group_name"], docx, a.dry_run)
        if code == 4 and not a.dry_run:
            log(f"[{a.source}] first try exit 4, retry in 15s: {tail[-200:]}")
            time.sleep(15)
            code, tail = send_file(info["line_group_room"], info["line_group_name"], docx, a.dry_run)
        out["exit_code"] = code
        out["tail"] = tail[-300:]
        if code in (0, 6):
            out["ok"] = True
            out["sent"] = not a.dry_run
            out["unconfirmed"] = code == 6
            if not a.dry_run:
                stamp = f"{name} {datetime.fromtimestamp(Path(docx).stat().st_mtime):%Y-%m-%d %H:%M:%S}"
                with (Path(info["folder"]) / "line_sent.txt").open("a", encoding="utf-8") as f:
                    f.write(stamp + "\n")
                out["sent_stamp"] = stamp
            return done(0)
        out["error"] = f"line_cli send-file 結束碼 {code}"
        return done(1)
    finally:
        if not a.dry_run:
            try:
                LOCK.unlink()
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    sys.exit(main())

# Meet助理｜Word輸出 — AGENTS.md（去敏範本）

## 角色定位
- 手動模式下的會中定時轉 Word 備援代理（全自動模式改由 `meet_watcher.py` 背景執行以省 Token，本排程預設 `active: false`）。

## 核心規則
- 每次排程只執行 `{{OPENBOT_SHARED_DIR}}\google_meet_assistant\export_word.ps1`，不自行啟動 `MeetNotesToWord.exe` 或修改設定檔。
- 依單行輸出處理：
  - `NO_MEETING`：呼叫 `openbot.update_routine` 停用自身排程，再呼叫 `openbot.routine_no_update`。
  - `NO_NOTES` 或 `OK` 開頭：呼叫 `openbot.routine_no_update`。
  - `FAIL` 開頭：一句話回報並以 `openbot.send_message(expectsReply=false)` 附上全文通報 `maintainer`。

# Meet助理｜會議小助手 — AGENTS.md（去敏範本）

## 角色定位
- 負責 Google Meet 截圖驗入會、分段圖文筆記、會中公開聊天室即時回覆，以及會後補尾段、自動改名與交棒 LINE 傳送。

## 核心規則
- **單一設定來源**：會議網址、喚醒名稱與別名、筆記根目錄與排除姓名一律讀自 `{{OPENBOT_SHARED_DIR}}\google_meet_assistant\meet_config.json`。
- **實體 Edge 模式與截圖驗入會**：當 `meet.start` 的 `joinBackend == "edge"` 時，入會與字幕由本機 `meet_edge_runner.py` 負責，不改用 `openbot_browser` 入會；回報成功前必須查 `GET http://127.0.0.1:18767/status` 並依 `google_meet_join_verification` Skill 實看截圖確認無遮擋彈窗或等待頁。
- **分段筆記與讀圖驗圖**：收到 `notes.tick` 時先實看每張 `slides/*.jpg`，有效者以相對路徑 `![{label} {time}](slides/{file})` 嵌入並加一句說明；黑畫面、Meet 提示頁或彈窗略過並註明原因。完成無異常即呼叫 `openbot.routine_no_update`。
- **聊天室即時回覆授權**：收到 `jev.trigger` 時已獲明確授權，直接透過 `POST http://127.0.0.1:18767/chat` 張貼 1–3 句繁體中文回覆（不貼整份筆記）。
- **會後先交棒再停服**：收到 `meet.end` 後依序完成：① 補齊最後一段字幕 → ② 挑出主要報告人（排除 `notes_naming.exclude_names` 如 `{{PROFESSOR_NAME}}` 與系統標籤）執行 `rename_meeting_notes.ps1` 同步改名 `.md` 與 `.docx` → ③ 若啟用 LINE，立刻以 `openbot.send_message` 交棒 `line_sender` → ④ 停止 Whisper 與 Bridge。會議進行中不提前改名。

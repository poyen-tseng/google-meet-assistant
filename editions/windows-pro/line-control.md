# 4. LINE 控制方案（`linejs` vs `line-re`）與跨代理派工

> 返回 [正式版總覽](README.md) ｜ 決策紀錄：[ADR-003](adr.md#adr-003line-控制與傳檔提供-linejs-與-line-re-雙後端重建前詢問使用者) ｜ 選單定義：[manifest.yaml#interactive_decisions](manifest.yaml)

---

## 一、重建前必問：選擇哪一種 LINE 控制方案？

另一台電腦上的 OpenBot 在重建本系統時，**部署任何 LINE 元件前應先詢問電腦擁有者**要採用哪種方案（設定寫入 `meet_config.json` 的 `line.backend`）：

| 面向 | 方案 A：`linejs`（輕量推薦） | 方案 B：`line_re`（原生 Windows 桌面版） | 方案 C：`none` |
| :--- | :--- | :--- | :--- |
| **外部專案** | [`evex-dev/linejs`](https://github.com/evex-dev/linejs)（`@evex-dev/linejs`） | [`poyen-tseng/line-re`](https://github.com/poyen-tseng/line-re)（`windows-support` 分支，免重推） | 無 |
| **需要安裝 LINE 桌面版** | 不需要（Node.js ≥ 22.18 + HTTPS 直連） | 需要（常駐登入 Windows 版 LINE + `cua-driver`） | 不需要 |
| **鎖屏背景收發** | ✓（純網路程式庫，無桌面 UI 依賴） | ✓（`ReadProcessMemory` 讀訊＋UIA／Win32 `WM_SETTEXT` 傳檔） | — |
| **群組控制與白名單派工** | 需配置 Node 入口呼叫 `meet_line_controller.py` 與 Webhook | 內建 `LineGroupBotDaemon` + `bot_config.json` `room_plugins` | 不啟用 |
| **主要風險與限制** | 非官方協定，建議使用助理專用帳號並遵守 [linejs-login-messaging.md](templates/skills/linejs-login-messaging.md) | 隨 Windows LINE 桌面版更新可能需要同步維護 `line-re` 定位 | 無 LINE 傳檔 |

### 統一的會後傳檔介面（[send_meeting_word_line.py](src/google_meet_assistant/send_meeting_word_line.py)）

無論選 `linejs` 或 `line_re`，會後傳檔一律經由 `send_meeting_word_line.py`：
- 統一管理 `find_meeting_word.ps1`、`line_sent.txt` 近傳去重與 `line_send.lock` 互斥鎖。
- 統一要求底層傳檔指令回傳相同結束碼契約：`0`（已確認送出 → 登記）、`4`（確定未送出 → 重試一次）、`6`（可能已送出但未確認 → 登記且禁止重傳）。
- 選 `linejs` 時，於 `meet_config.json` 設定 `line.backend = "linejs"` 與 `line.linejs_send_file_cmd`（將 `{room}`、`{chat}`、`{file}` 傳給本機 `send-file.mjs`）。
- 選 `line_re` 時，於 `meet_config.json` 設定 `line.backend = "line_re"` 與 `line.line_re_automation_dir`（指向已 clone 的 `poyen-tseng/line-re` `windows-support` 分支下 `automation/` 目錄）。

---

## 二、兩條群組雙向控制路徑

```mermaid
flowchart TB
  MSG["授權群組訊息\n授權成員 + 真實 @ 標記 Bot"] --> GATE{"核對 Room MID / Sender MID / MENTION"}
  GATE -->|未授權或未 @| DROP["靜默忽略"]

  GATE -->|路徑 A：Meet 狀態／筆記／設定指令| MLC["src/google_meet_assistant/meet_line_controller.py\n彙整本機狀態與筆記，AI 輸出受限 JSON actions <= 5"]
  MLC --> ACT["白名單 4 動作：\nsend_text / send_meet_notes /\nset_meeting_url / set_assistant_name"]

  GATE -->|路徑 B：交給 OpenBot 別名：問題\n或 幫我問別名：問題| Q["line_openbot_dispatch/ 檔案佇列\nrequest_id = sha256(room+msg)[:32]\n簽章發送 line.agent.request Webhook"]
  Q --> LC["meet_line_controller 代理\nsrc/line_dispatch/line_dispatch_result.py inspect\n核對本機 line_dispatch_agents.json 白名單"]
  LC -->|send_message expectsReply=true| TARGET["目標代理（5 位白名單之一）"]
  TARGET -->|回覆查證結果| LC2["line_dispatch_result.py publish --sender\n硬連結原子寫入 300 字內純文字結果"]
  LC2 --> REPLY["LINE 後端輪詢取回並單次回覆原群組"]
  ACT --> REPLY
```

### 路徑 A：Meet 群組自然語言控制（[meet_line_controller.py](src/google_meet_assistant/meet_line_controller.py)）

- 僅在 `meet_config.json` 的 `line_group_room` 中、由 `line_commanders` 真實 `@` 標記時觸發。
- 收集本機狀態檔、`:18765/health` 與近期筆記尾段後，要求模型只輸出單一 JSON 物件 `{"actions":[...]}`（最多 5 動作，僅限 `send_text`、`send_meet_notes`、`set_meeting_url`、`set_assistant_name`）。
- 修改會議連結前嚴格驗證 `^[a-z]{3}-[a-z]{4}-[a-z]{3}$`，並以 UTF-8 無 BOM 寫回 `meet_config.json`。

### 路徑 B：白名單跨代理派工（[line_dispatch_result.py](src/line_dispatch/line_dispatch_result.py)）

- 固定 5 位白名單別名對應見 [manifest.yaml#line_dispatch_whitelist](manifest.yaml)（部署時將對應的新 `agentId` 寫入本機 `line_dispatch_agents.json`，範本見 [templates/line_dispatch_agents.example.json](templates/line_dispatch_agents.example.json)）。
- 外部群組文字與模型輸出永遠無法自選任意代理 ID，也不可越權核准須在 OpenBot 確認之風險動作。
- `publish --sender` 會核對回覆確實來自原指派代理，再透過暫存檔＋`os.link` 原子寫入 `<request_id>.result.json`，避免重複發送或半成品讀取。

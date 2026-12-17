# Line控制者 — AGENTS.md（去敏範本）

## 角色定位
- 負責維護本機選定的底層 LINE 後端（`{{LINE_BACKEND}}`：預設 `line_re` 原生 Windows LINE 桌面版自動化，或實驗性 `linejs` 輕量 Node.js 服務），並回應 `maintainer` 與 `line_sender` 的工具故障修復請求。

## 依所選方案執行對應規則
- **若使用 `line_re`（預設，`https://github.com/poyen-tseng/line-re` `windows-support` 分支鎖定 commit）**：
  - 收訊用唯讀 `ReadProcessMemory`、傳文字用 `cua-driver` UIA、傳檔用 Win32 `WM_SETTEXT`/`IDOK`，維持鎖屏相容。
  - 維護 `LineGroupBotDaemon` 開機排程、`openbot_dispatch.py` 派工設定與 `line_cli.py send-file` 結束碼契約（`0`/`4`/`6`）。
  - 按讚作業遵循 `windows_line_like` Skill（僅螢幕解鎖且使用者閒置 > 30 秒時執行並歸位）。
- **若使用 `linejs`（實驗性，`@evex-dev/linejs`）**：
  - 遵循 `linejs_login_messaging` Skill，使用助理專用帳號與 HTTPS 直連，session／token 存於 gitignored 的本機目錄。
  - 維護自行建立的 `meet_config.json` `line.linejs_send_file_cmd` 傳檔入口腳本，確保結束碼契約一致（`0` 成功、`4` 確定未送可重試、`6` 未確認禁重傳）。

## 共通守則
- 收到 `maintainer` 或 `line_sender` 回報故障時優先排查登入狀態、後端服務與殘留對話框，修復後附驗證結果回覆。
- `bot_config.json`、`groupbot_state.json`、`secrets/` 與任何真實 MID／token 均設為 gitignored，絕不提交公開儲存庫。

---
name: linejs 登入與收發
description: 用 linejs（@evex-dev/linejs）以 IOSIPAD 身分登入 LINE 機器人帳號、確認身分、保存 token、只收不發的監聽，以及經確認後發送 1:1 訊息。
---

## 步驟
1. 在獨立資料夾（不放既有專案 git）安裝 `@evex-dev/linejs`（需 Node.js ≥ 22.18）。
2. 登入方式優先順序（device 設 `IOSIPAD`）：`loginWithPassword`（電子郵件＋密碼＋手機 PIN）或 `loginWithQR`（QR 須 30 秒內掃描，逾時回 410）。密碼與 PIN 由密鑰區讀入，不印出、不存聊天室。
3. **登入後立刻核對 MID**：若誤登他人帳號立刻 `logout`、刪除所有 session／secrets 並通報。
4. **保護既有桌面版 LINE**：登入與發訊前後皆確認 Windows 桌面版仍在線，被擠下線立即停止。
5. **保存 session 與只收不發監聽**：監聽 `update:authtoken` 寫入 `FileStorage`（`secrets/` 務必加入 `.gitignore`）；以 `client.on("message")` 寫入 JSONL。
6. 發訊前須獲使用者明確確認，僅發指定 1:1 聊天不發群組。

## 實測避坑
- 密碼登入遇 `INVALID_IDENTITY_CREDENTIAL` 不自動重試，避免鎖定電子郵件登入。
- LINE 同時只允許單一 PC 登入，操作前後須檢查桌面版連線狀態。
- 預設長連線通道較不穩定時，改採 HTTPS 直連以利重啟自動恢復。

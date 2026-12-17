---
name: LINE 群組檔案傳送
description: 在 Windows 上透過 line-re（windows-support 分支）的 line_cli.py send-file 將檔案傳送至授權 LINE 群組，含 dry-run 驗證、結束碼判讀與 line_sent.txt 防重登記（當 line_backend == line_re 時使用）。
---

## 流程
1. 使用維護中的 `poyen-tseng/line-re`（`windows-support` 分支，支援 UIA／Win32 鎖屏背景操作），不使用早期需前景視窗選檔的舊版腳本。
2. 進入 `{{LINE_RE_AUTOMATION_DIR}}`，先執行 dry-run 驗證群組：
   `python line_cli.py send-file --dry-run --room {room} --chat "{group_name}" "{docx_path}" --file-root "{folder}"`
   確認 exit code 為 `0` 才繼續。
3. 正式送出（檔案路徑為位置參數，沒有 `--file` 旗標；群組名加引號）：
   `python line_cli.py send-file --room {room} --chat "{group_name}" "{docx_path}" --file-root "{folder}"`
4. 嚴格依結束碼判讀：
   - `0`：已送出且已確認 → 寫入 `line_sent.txt`。
   - `6`：可能已送出但未確認 → **禁止重送**，改回報請人工複查。
   - `4`：確定未送出 → 修正原因後最多重試一次。
   - 其他非零值：視為未送出，回報原因不盲目重試。
5. 送出前先檢核 `line_sent.txt`；已登記即跳過避免重傳。

## 注意事項與回報
- 只傳指定單一檔案、指定單一群組、單次任務只傳一次；已獲排程授權則直接執行不二次確認。
- 若殘留檔案對話框導致失敗，取消關閉對話框再重試。
- 回報包含群組名、檔名與大小、結束碼、是否寫入 `line_sent.txt`，不貼完整群組 MID 或個資。

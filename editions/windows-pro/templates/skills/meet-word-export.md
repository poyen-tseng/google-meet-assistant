---
name: Meet 筆記 Word 匯出
description: 在 Google Meet 會議結束或使用者要求匯出筆記時使用：定位最近一次會議筆記 Word 檔，必要時從 Markdown 重轉、依規則改名，並在 SLA 內傳送至指定 LINE 群組。也涵蓋 MarkText 圖片路徑排查。
---

## 適用情境
會議結束的「結束 Meet 小助手」workflow、自動退場流程，或使用者要求輸出、重做、傳送會議 Word。

## 流程
1. **不從橋接器取得路徑，也不自行拼湊路徑。** 會議結束後橋接器已停止，讀取它會失敗或得到過期資訊。
2. **定位 Word 檔**：執行共用資料夾中的 `find_meeting_word.ps1`，讀取回傳的 Word 路徑、目標群組與「是否已傳送」旗標。
   - 先找 `{meeting_code}/{today}`；今天無筆記時改用該會議最近一天的資料夾。
   - 同時相容會議中檔名（`會議筆記.md`）與會後改名檔（`{date}_會議筆記_{names}.md`），自動取最新一份。
   - 若對應 Word 不存在或比 `.md` 舊，腳本會自動重轉；若 `.docx` 被鎖定無法覆寫會存為帶 `_HHmmss` 檔名，回報須附實際路徑。
3. **轉換（需要時）**：使用 `_tools/MeetNotesToWord.exe`（相依 Microsoft Word COM，不需 Python），圖片內嵌進 `.docx`。全機只保留單一執行檔，每日資料夾只放捷徑。
4. **會後改名（僅於會後輸出最終 Word 後、LINE 傳送前執行）**：
   - 呼叫 `rename_meeting_notes.ps1 -Folder "{day_dir}" -Names "{names}"` 同步改名為 `{date}_會議筆記_{names}`（會議中不提前改名；須確認兩檔皆已改名才傳送）。
5. **傳送到 LINE**（目標門檻見 `manifest.yaml#sla_and_timing`；未啟用 LINE 時略過）：
   - 改名完畢立刻交棒 LINE 傳送，排在停止背景服務之前。
   - 統一呼叫 `send_meeting_word_line.py`（含 `line_sent.txt` 防重、互斥鎖與結束碼判讀），嚴禁改傳他群。
   - 實測傳送僅限核准測試群組。
6. **結束順序**：最後筆記並離會 → 產 Word → 改名 `.md/.docx` → 傳送 LINE → 停止 Whisper 與 Bridge（確認 `:18765` 釋放）→ 通知。

## 在 MarkText 檢視 Markdown 圖片
- 一律以掛載磁碟代號（如 `G:`）開啟筆記，勿從 `\\` UNC 網路路徑開啟，否則相對圖片會顯示 `Load image failed`。

## 驗證與回報
- 確認 `.docx` 存在、與 `.md` 同主檔名、修改時間不早於 `.md`、大小合理。
- 一句話說明結果，附路徑、群組、送出狀態與是否符合時限。

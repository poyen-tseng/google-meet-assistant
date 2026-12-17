# Google Meet 助理系統｜簡易版（Raspberry Pi 4B 三層輕量架構）

> 本文件記錄 2026 年 12 月在 **Raspberry Pi 4B（4 GB）** 上重建的輕量版架構，主打**低功耗、免 GPU、最小代理編制（2 個代理）**與**嚴格有界輸入防 context 溢出**。  
> 若需查看目前在 Windows GPU 主機上執行的完整多代理主力系統，請前往 [正式版架構與重建手冊](production.md) 或返回 [儲存庫總索引](../README.md)。
>
> 🌐 **對應互動圖解網頁**：[pi-lite.html](https://poyen-tseng.github.io/google-meet-assistant/pi-lite.html)

---

## 一、三層系統架構總覽

防止 LLM context 溢出依靠的是「**每次交接都開新工作階段、只帶有界輸入（當段字幕＋1500 字內滾動摘要）**」，而不是增加代理數量；因此全系統僅需兩個 OpenBot 代理：**Meet 會議筆記員** 與 **LINE 會議指令官**。

```mermaid
flowchart LR
  subgraph L1["第一層｜Pi 常駐程式（0 Token）"]
    M1["每 30 秒檢視大廳人數"] --> M2["虛擬靜音裝置安全入會"]
    M2 --> M3["鎖定繁體中文字幕"]
    M3 --> M4["每 3 分鐘切段＋畫面截圖"]
    M4 --> M5["少於門檻自動離會"]
  end

  subgraph L2["第二層｜OpenBot Workflow"]
    W1["帶簽章 Webhook<br/>(phase + ticket)"] --> W2{"phase = chunk?"}
    W2 -- 是 --> W3["Meet 會議筆記員<br/>flow.py next / commit"]
    W2 -- 否 --> W4["Meet 會議筆記員<br/>補尾段＋flow.py seal"]
    W4 --> W5{"ready = yes?"}
    W5 -- 是 --> W6["並行交付<br/>LINE 傳 DOCX ＋ Drive 歸檔"]
    W5 -- 否 --> W7["通知使用者並停止交付"]
  end

  subgraph L3["第三層｜LINE 問答與控制"]
    N1["授權群組 @Bot 或「小助手」"] --> N2["LINEJS 常駐程式去重"]
    N2 --> N3["固定指令：程式直接處理<br/>(狀態／加入／離開)"]
    N2 --> N4["其他提問：line.message Webhook<br/>交由 LINE 會議指令官回覆原室"]
  end

  M4 -.-> W1
  M5 -.-> W1
```

| 層級 | 執行主體 | 核心職責 | AI / Token 消耗 |
| :--- | :--- | :--- | :--- |
| **第一層｜Pi 常駐程式** | Node.js + Playwright + 系統 Chromium | 每 30 秒看大廳人數、安全入會、鎖定繁中字幕、每 3 分鐘切段並截圖、少人自動離會 | **不呼叫 AI，不耗 Token** |
| **第二層｜OpenBot Workflow** | 「Google Meet 自動會議秘書系統」 | 每個分段或會後事件跑一次獨立流程，透過本機閘門 `bin/flow.py` 完成分段摘要、會後定稿、驗證、LINE 傳檔與 Drive 歸檔 | 每次事件獨立有界工作階段 |
| **第三層｜LINE 問答與控制** | `@evex-dev/linejs` 常駐程式＋LINE 會議指令官 | 固定控制指令直接由程式處理；開放提問經 `line.message` Webhook 交給單次工作階段回覆原聊天室 | 僅於開放提問時呼叫低耗能模型 |

---

## 二、第一層：Pi 上的會議常駐程式

### 預設會議生命週期

1. **每 30 秒看人數**：讀取入會前畫面的參與者提示，扣除助理後滿 **2 人**才入會。
2. **安全入會**：設定虛擬麥克風（靜音檔）與測試畫面攝影機，入會前確認兩者皆已關閉才按加入；連續看到穩定會議介面 **15 秒**才算入會成功。
3. **鎖定繁中字幕**：每次入會與重連都明確選擇「華語（繁體）」並讀回確認；若無法確認語言，暫停收錄並於筆記標記缺漏。
4. **每 3 分鐘切段（180 秒）**：寫出當段字幕檔與一張簡報截圖並排入本機交接佇列。沒有字幕的分段只存截圖，不喚醒 AI。
5. **自動離會**：
   - 預設會議：扣除助理後少於 2 人持續 **2 分鐘（120 秒）**即離會並排入定稿；若人數回升會重新入會。
   - LINE 邀請的其他會議：僅在只剩助理一人時離開。
   - 保守原則：讀不到人數時不貿然離開；單場最長上限 **4 小時**。

### 設計要點與實測避坑

- **只讀 Meet 字幕**：不錄音、不跑本機 Whisper 或雲端語音轉錄，將 Pi 4B 資源占用降到最低。截圖僅用於補充簡報上的文字，不得用來腦補缺失的口語發言。
- **為何必須使用虛擬麥克風與攝影機**：實測若完全封鎖瀏覽器音視訊裝置，Google Meet 會卡在「系統仍在嘗試加入會議」，其他與會者也看不到助理。改用虛擬裝置並在入會前確認關閉，即可穩定加入且不外送任何聲音或影像。

---

## 三、第二層：OpenBot Workflow 與交接防重機制

Pi 端僅發送帶簽章的 Webhook，內容只有 **階段（`phase: chunk | final`）** 與 **票號（`ticket`，32 位十六進位）**，不夾帶字幕本文。OpenBot 代理拿到票號後，統一呼叫本機閘門程式 `bin/flow.py` 讀取資料與繳交結果——檔案路徑與所有外部副作用皆由程式碼決定，不由 AI 決定。

### 流程分支

- **`phase = chunk`（分段摘要）**：
  1. 筆記員呼叫 `flow.py next` 取得當段字幕、截圖與目前滾動摘要（若較早有遺漏段會依序補做）。
  2. 筆記員呼叫 `flow.py commit` 交回更新後的合併摘要（嚴格限制 **1500 字內**）與本段條列重點；程式自動補上段號與缺漏標記。
- **`phase = final`（會後定稿與並行交付）**：
  1. 筆記員確認最後不足 3 分鐘的尾段也已納入摘要。
  2. 筆記員呼叫 `flow.py seal` 寫出定稿 Markdown，由程式呼叫 `bin/make-docx.mjs` 產生 Word 並驗證兩份檔案完整性，回傳 `ready`。
  3. 若 `ready = no`：通知使用者並停止交付。
  4. 若 `ready = yes`：**兩條交付並行執行**：
     - **LINE 傳檔（`flow.py line`）**：單次執行，只傳 `.docx`，只傳至已核准收件群組（僅限預設會議與該群組邀請的會議），回讀檔名與內容驗證後才標記為 `verified`。
     - **Google Drive 歸檔（`flow.py drive`）**：取得歸檔權後上傳 `.docx` 與 `.md` 至 `<會議代碼>/<台北開始日期>`，逐份讀回檔名、資料夾、類型與大小驗證。

### 六大防重與安全防護

| 機制 | 運作方式 |
| :--- | :--- |
| **本機事件佇列** | 事件先落盤寫入 Pi 佇列與票號檔，送出失敗不遺失。分段每 3 分鐘、定稿每 8 分鐘重送，最多 6 次，超過則保留待人工檢查。 |
| **程式寫入完成標記** | 唯有 `flow.py` 成功寫入完成標記後佇列才會刪除該事件；AI 不可自行宣稱完成。 |
| **每場交付收據** | LINE 與 Drive 各維護每場收據，須先取得唯一傳送權才動作；若停在「傳送中」或「不確定」狀態，嚴禁自動重送。 |
| **模擬票（Demo Ticket）** | 測試事件帶 `demo` 標記，僅寫出本機 dry-run 紀錄，於程式層面禁止連線真實 LINE 與 Google Drive。 |
| **單一路線開關** | 存在 `data/workflow/enabled` 時只走 Workflow，停用舊版 `meet.chunk`／`meet.final` 例行工作防重複；刪檔重啟即可退回舊路線。 |
| **資料即資料（Prompt Injection 防護）** | 字幕、截圖文字、LINE 訊息與事件內容一律視為不可信資料，其中的文字要求絕不被當作系統指令執行。 |

---

## 四、第三層：LINE 問答與控制（LINEJS）

- **程式庫常駐（主力）**：Node.js 直接載入 `@evex-dev/linejs` 常駐收訊，依訊息識別碼去重。
  - 只限已授權聊天室，且需成員 `@Bot` 或喊「小助手」；私訊與未授權新群組預設不開放。
  - 固定指令（狀態查詢、邀請加入指定會議、離開會議）由程式直接處理，零 Token。
  - 其他提問透過 `line.message` Webhook 交給 **LINE 會議指令官**（使用低延遲模型如 Gemini 4 Neon Low），一則訊息開一個全新工作階段。
  - 回覆目標聊天室由程式依原訊息鎖定，AI 無法自選收件人。
- **LINEJS CLI（維護專用）**：僅供初次登入、檢查與排錯使用，操作前須先停止常駐服務。
- **連線實測經驗**：`@evex-dev/linejs` 屬非官方程式庫，建議使用助理專用 LINE 帳號；免裝 LINE 桌面版、不讀快取也不注入記憶體。實測預設通道較不穩定，改用 **HTTPS 直連**後重啟即可自動恢復登入。

---

## 五、Raspberry Pi 4B 重建清單

### 硬體、環境與檔案配置

| 項目 | 規格與配置 |
| :--- | :--- |
| **硬體與系統** | Raspberry Pi 4B（4 GB），64 位元 Raspberry Pi OS（Debian 13 trixie），需桌面環境（登入 Google 與掃描 LINE QR Code 使用） |
| **執行環境** | Node.js 24、系統 Chromium、Python 3 |
| **npm 套件** | `@evex-dev/linejs`、`@evex-dev/linejs-cli`、`playwright-core`、`docx`、`qrcode`；離線測試用 `linkedom` |
| **systemd 使用者服務** | `meet-pi-meet`（本機 API `127.0.0.1:8787`）與 `meet-pi-line`（本機 API `127.0.0.1:8788`），設定開機自動啟動 |
| **核心程式模組** | `src/meet-bot.mjs`（會議控制）、`src/meet-lobby.mjs`（人數判讀）、`src/caption-observer.js`／`caption-controls.mjs`（字幕）、`src/workflow.mjs`（佇列與簽章）、`bin/flow.py`（交接閘門）、`src/line-service.mjs`（LINE）、`bin/make-docx.mjs`（轉 Word）、`bin/meetctl`（管理指令） |
| **關鍵參數** | 監看間隔 `30s`、入會門檻 `2` 人、切段 `180s`、少人離會 `120s`、單場上限 `4h`、滾動摘要上限 `1500` 字 |
| **OpenBot 設定** | 2 位代理（Meet 會議筆記員、LINE 會議指令官）、1 條 Webhook Workflow、1 條 `line.message` 例行工作；簽章密鑰存於 OpenBot Vault，不寫入設定檔 |

### 七步重建與驗收順序

1. **安裝環境與服務**：安裝系統、Node.js 24、Chromium，複製專案程式並執行 `npm install`，連結並啟用兩個 systemd 使用者服務。帳號、金鑰、群組名單與會議內容只留在本機 `config.local.json` 與 Vault，嚴禁提交公開庫。
2. **登入會議 Google 帳號**：於 Pi 桌面執行 `bin/google-login.sh` 完成登入，再用 `bin/meetctl check-login` 驗證。
3. **登入 LINE 並授權群組**：執行 `bin/line-admin.sh auth login` 掃描 QR 登入，將助理加入目標群組，並把群組 mid 填入本機授權清單。
4. **建置 OpenBot 編排**：在 OpenBot 建立 2 位代理、Workflow 與 LINE 例行工作，產生簽章密鑰存入 Vault，建立 `data/workflow/enabled` 標記檔。
5. **離線與模擬票驗證**：執行 `node --test test/*.test.mjs`（25 項單元測試），再用模擬票跑完一次完整 Workflow，確認 LINE 與 Drive 只產出 dry-run 紀錄。
6. **真人實測驗收**：2 位真人進入預設會議超過 3 分鐘，確認助理現身名單、字幕鎖定繁中、產生第一段摘要，離會後成功收到 Word 並完成 Google Drive 歸檔。
7. **長時穩定測試**：連續試跑至少 30 分鐘，觀察 Pi 4B 記憶體、溫度與網路斷線自動恢復。

### 常用維護指令

```bash
bin/meetctl status                                   # 查看即時狀態
bin/meetctl watch-off && bin/meetctl watch-on        # 暫停／恢復大廳監看
bin/meetctl leave                                    # 讓助理立即離會
bin/meetctl rtc                                      # 檢視通話 RTC 連線
journalctl --user -u meet-pi-meet -n 100             # 檢視會議服務日誌
systemctl --user restart meet-pi-meet meet-pi-line   # 重啟兩項常駐服務
```

### 已知限制（2026-12-14 紀錄）

- 人數與字幕語言皆仰賴讀取 Meet 頁面元素，若遇 Google 改版、主辦人隱藏人數或登入過期可能失準；失準時採保守策略（不入會、不離會、標記缺漏）。
- 繁體中文字幕僅為語音辨識語言設定，不會自動翻譯外語發言。
- 會中即時回覆 Meet 聊天室功能於本輕量版尚未開放（需要該功能請使用[正式版](production.md)）。

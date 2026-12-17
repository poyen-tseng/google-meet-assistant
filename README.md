# Google Meet 助理系統（OpenBot）

> 本儲存庫收錄兩套平行維護的 **OpenBot Google Meet 助理系統**架構說明與從零重建指南：**現行 Windows 多代理正式版**，以及 **Raspberry Pi 4B 輕量簡易版**。

- 🌐 **線上圖解總索引（GitHub Pages）**：[https://poyen-tseng.github.io/google-meet-assistant/](https://poyen-tseng.github.io/google-meet-assistant/)
  - 📘 [正式版圖解頁面（Windows + GPU + OpenBot 多代理）](https://poyen-tseng.github.io/google-meet-assistant/production.html)
  - 📗 [簡易版圖解頁面（Raspberry Pi 4B 三層輕量架構）](https://poyen-tseng.github.io/google-meet-assistant/pi-lite.html)

---

## 版本索引與文件導覽

| 版本 | 適用情境 | Markdown 完整重建文件 | HTML 圖解導覽頁 |
| :--- | :--- | :--- | :--- |
| **正式版（現行主力）**<br>Windows + GPU + OpenBot 多代理 | 實驗室／個人桌機長期常駐；需要本地 GPU 高精準語音轉錄、雙會議室監聽、會中即時回應、4 層自動巡檢自癒與 LINE 雙向控制／派工 | [`docs/production.md`](docs/production.md) | [`production.html`](https://poyen-tseng.github.io/google-meet-assistant/production.html) |
| **簡易版（輕量部署）**<br>Raspberry Pi 4B 三層架構 | 低功耗單板電腦 24 小時待命；不依賴 GPU 與本機語音辨識，只讀 Meet 內建字幕、以最小雙代理結構完成分段摘要、Word 與 Drive 歸檔 | [`docs/pi-lite.md`](docs/pi-lite.md) | [`pi-lite.html`](https://poyen-tseng.github.io/google-meet-assistant/pi-lite.html) |

---

## 兩套版本核心差異一覽

| 比較項目 | 正式版（Windows 多代理） | 簡易版（Raspberry Pi 4B） |
| :--- | :--- | :--- |
| **部署主機** | Windows 10/11 PC（建議配備 NVIDIA GPU） | Raspberry Pi 4B（4 GB RAM，64 位元 Raspberry Pi OS） |
| **入會與瀏覽器** | 實體不靜音 Microsoft Edge（`meet_edge_runner.py`，port `18767`）＋ Headless Edge 雙分頁大廳巡檢 | Node.js + Playwright 控制系統 Chromium（搭配虛擬靜音麥克風與測試攝影機） |
| **語音／文字來源** | WASAPI Loopback 本機 GPU **Qwen3-ASR-1.7B**（自動備援 `faster-whisper`）＋ Meet 字幕借用發言人姓名＋簡報畫面截圖 | 僅讀 Google Meet 繁體中文即時字幕＋簡報畫面截圖（不錄音、不用本機 ASR） |
| **監聽能力** | 支援多會議室優先清單平行巡檢、擇一參與、個別網址冷卻 | 預設會議室每 30 秒巡檢＋可由 LINE 邀請加入其他會議 |
| **OpenBot 代理編制** | **6 位專任代理**（系統維護、會議小助手、Word 輸出、LINE 傳送、Meet LINE 控制者、LINE 控制者），附統一色系 512×512 識別頭像 | **2 位精簡代理**（Meet 會議筆記員、LINE 會議指令官） |
| **自動化編排** | 本機常駐狀態機（`meet_watcher.py`）＋本機橋接器（`18765`）＋ Webhook 事件（`meet.start` / `notes.tick` / `jev.trigger` / `meet.end`）＋手動啟停 Workflow | 本機事件佇列與票號閘門（`bin/flow.py`）＋單一 Webhook 觸發的 OpenBot Workflow |
| **會中即時互動** | 支援（TypeSafe JEV 意圖判斷，自動於 Meet 聊天室回覆） | 尚未開放（專注會議記錄） |
| **自我維修與自癒** | **4 層自癒架構**：OS 看門狗、Edge 彈窗／重連自救、3 分鐘省 Token 巡檢閘門、維護者主動補傳 LINE 與三家強模型額度自動輪替 | 本機事件佇列重送（最多 6 次）與每場傳送收據防重機制 |
| **LINE 整合方式** | 原生 Windows LINE 桌面版（`line-re-live` 記憶體讀取＋UIA 背景操作，鎖屏仍可傳檔），支援雙向控制與 OpenBot 跨代理派工；會後 **5 分鐘內**必達 Word | `@evex-dev/linejs` 程式庫 HTTPS 直連常駐（免裝桌面版 LINE），支援固定指令與問答 |
| **筆記儲存與 Word 匯出** | Google Drive 同步目錄（`<會議代碼>/<YYYY-MM-DD>/`），會後自動依主要報告人改名為 `YYYY-MM-DD_會議筆記_人名.md/.docx`；由 `MeetNotesToWord.exe` 透過 Word COM 內嵌圖片轉檔 | Pi 本機暫存並透過 `docx` 套件產 Word，會後並行交付 LINE 群組與 Google Drive 歸檔 |

---

## 儲存庫目錄結構

```text
google-meet-assistant/
├── README.md              # 本檔：Markdown 總索引與版本比較
├── index.html             # GitHub Pages 入口索引頁
├── production.html        # 正式版圖解網頁（Windows 多代理＋頭像＋自癒＋LINE 控制）
├── pi-lite.html           # 簡易版圖解網頁（Raspberry Pi 4B 三層架構）
└── docs/
    ├── production.md      # 正式版完整架構與新電腦從零重建手冊
    └── pi-lite.md         # 簡易版完整架構與 Pi 4B 重建手冊
```

---

## 隱私與安全約定

本公開儲存庫**僅存放系統架構說明、流程設計、去敏設定範本與重建步驟**。實際程式碼、Google／LINE 帳號、授權聊天室與成員識別碼（MID）、會議連結代碼、會議筆記內容、以及所有 Webhook 簽章密鑰與 API 金鑰都只留在本機部署環境與 OpenBot Vault 中，**嚴禁提交至公開儲存庫**。

# Google Meet 助理系統（OpenBot）

> 作者：曾柏諺 ｜ 指導老師：羅一峰  
> 線上瀏覽：[GitHub Pages（Docsify 檢視頁）](https://poyen-tseng.github.io/google-meet-assistant/)  
> 結構原則：**所有數值、模型清單、套件清單、代理鍵值、佔位符與驗收標準僅在 `manifest.yaml` 維護一份**（受 [edition-manifest.schema.json](schemas/edition-manifest.schema.json) 與 CI 約束）；Markdown 只記錄架構流程、操作指引與設計取捨（ADR）。

---

## 一、版本對照

| 項目 | 正式版（`windows-pro`） | 簡易版（`pi-lite`） |
| :--- | :--- | :--- |
| **狀態** | `production`（核心 24 支程式碼已去敏收錄於 `src/`） | `deployed_external_src`（部署於 Pi 4B；Pi 端原始碼尚未匯入本庫） |
| **入口與藍圖** | [總覽](editions/windows-pro/README.md) ｜ [manifest.yaml](editions/windows-pro/manifest.yaml) | [手冊](editions/pi-lite/README.md) ｜ [manifest.yaml](editions/pi-lite/manifest.yaml) |
| **主機與基準** | Windows 10/11 + NVIDIA GPU（2026-12-17 實測 RTX 5060 Ti 16 GB） | Raspberry Pi 4B 4 GB + Debian 13 + Node.js 24 |
| **監聽與入會** | Headless Edge 多分頁巡檢＋實體不靜音 Edge 入會（`src/google_meet_assistant/meet_edge_runner.py`） | Playwright 系統 Chromium＋虛擬靜音裝置（單一預設會議） |
| **語音／文字** | WASAPI Loopback → 本地 `Qwen3-ASR-1.7B`（降級 `faster-whisper`）＋Meet 字幕講者提示 | 僅讀 Meet 繁體中文字幕（不錄音、無本地 ASR） |
| **代理編制** | 最多 6 位專任代理（依是否啟用 LINE 調整），附 512×512 頭像 | 2 位代理（筆記員＋指令官）＋本機 `flow.py` 票號閘門 |
| **會中即時回覆** | 支援（`decision_engine.py` + `:18767/chat`） | 未支援 |
| **LINE 控制方案** | **重建時由擁有者選擇**：預設 [`poyen-tseng/line-re`](https://github.com/poyen-tseng/line-re)（`windows-support` 鎖定 commit，原生桌面）、實驗性 [`evex-dev/linejs`](https://github.com/evex-dev/linejs)（輕量免裝桌面版），亦可停用 | 固定使用 `@evex-dev/linejs`（HTTPS 直連） |

---

## 二、交給另一台電腦的 OpenBot 重建

在已安裝 OpenBot 的 Windows 電腦上貼上以下提示詞：

```text
請讀取儲存庫 https://github.com/poyen-tseng/google-meet-assistant，
依照 editions/windows-pro/manifest.yaml、editions/windows-pro/rebuild.md、
editions/windows-pro/src/ 與 templates/ 在這台電腦重建 Google Meet 助理系統。
開始部署前，請先依 manifest.yaml 的 interactive_decisions 詢問我要選哪一種 LINE 控制方案
（line_re 預設原生 Windows 桌面版／linejs 實驗性輕量免裝桌面版／暫不啟用 LINE），
確認後再列出對應需要收集的 placeholders 與本機密鑰（切勿在聊天室或 Git 貼入密鑰或個資），
最後依序完成部署與 manifest.yaml#verification_gates 驗收。
```

---

## 三、儲存庫結構

```text
google-meet-assistant/
├── README.md                          # 總入口、版本對照與 OpenBot 重建提示詞
├── index.html                         # Docsify 檢視殼（鎖定精確 CDN 版本，無重複內文）
├── _sidebar.md                        # 側邊導覽
├── .github/workflows/ci.yml           # Schema、佔位符、Key 引用、src 同步與 gitleaks 檢查
├── schemas/edition-manifest.schema.json
├── scripts/
│   ├── validate_repo.py               # 本機與 CI 共用驗證腳本
│   └── export_live_state.py           # 匯出本機實機狀態並比對 repo 差異（防漂移）
└── editions/
    ├── windows-pro/                   # 正式版（可獨立重建）
    │   ├── manifest.yaml              # 單一數值、模型池、佔位符、代理與驗收來源
    │   ├── README.md                  # 系統全貌與架構圖
    │   ├── adr.md                     # 架構決策紀錄（為什麼這樣設計）
    │   ├── lifecycle.md               # 會議生命週期（IDLE → STARTING → IN_MEETING → ENDING）
    │   ├── agents-and-avatars.md      # 代理編制、三色頭像與手動 Workflow
    │   ├── self-healing.md            # 四層維護機制與額度輪替規則
    │   ├── line-control.md            # line-re（預設）vs linejs（實驗性）選型、群組控制與白名單派工
    │   ├── rebuild.md                 # 重建步驟與實測紀錄
    │   ├── src/                       # 24 支去敏核心程式碼（Python / PS1 / JS / C#）
    │   ├── assets/avatars/            # 6 顆向量預覽頭像
    │   └── templates/                 # 設定範本、頭像腳本、AGENTS.md、Skills、Routines、Workflows
    └── pi-lite/                       # 簡易版（架構藍圖與設定範本）
```

> **擴充新版本**：在 `editions/{edition-name}/` 新增符合 [edition-manifest.schema.json](schemas/edition-manifest.schema.json) 的 `manifest.yaml`、`README.md` 與 `templates/`，補上本檔與 `_sidebar.md` 連結，CI 會自動納入檢核。

---

## 四、隱私與機密邊界

- **不進公開庫**：帳號信箱、群組名稱、成員 MID、真實會議代碼、指導老師／成員姓名（作者與指導老師署名除外）、本機使用者路徑、Webhook 網址與密鑰（`whsec_*`）、API 金鑰與會議筆記。
- **本機選用禁用詞檢查**：可在儲存庫根目錄建立已設為 gitignored 的 `.local-denylist.txt`（每行一詞）供 `scripts/validate_repo.py` 本機掃描，或於 CI 透過環境變數 `EXTRA_DENYLIST` 注入；不要將私有詞明文寫入追蹤檔案。

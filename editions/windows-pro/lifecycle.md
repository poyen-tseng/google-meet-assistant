# 1. 端到端會議生命週期

> 返回 [正式版總覽](README.md) ｜ 所有計時門檻數值見 [manifest.yaml#sla_and_timing](manifest.yaml) ｜ 對應程式位於 `src/google_meet_assistant/`

---

## 狀態機總覽

由常駐的 [meet_watcher.py](src/google_meet_assistant/meet_watcher.py) 管理，並以 Windows Named Mutex（`Local\OpenBotGoogleMeetWatcherMutex`）防止多實例並存：

```mermaid
stateDiagram-v2
  [*] --> IDLE: 開機啟動 meet_watcher.py
  IDLE --> AUTH_REQUIRED: 偵測到 Google 登入失效
  AUTH_REQUIRED --> IDLE: 定期重試恢復登入
  AUTH_REQUIRED --> STARTING: 恢復且有會議達人數門檻
  IDLE --> STARTING: 多分頁探測達標 (人數多優先，同數依順位)
  IDLE --> IN_MEETING: 偵測到既有 bridge :18765 運作中
  STARTING --> IN_MEETING: bridge /health=ok 且 meet.start 送達
  STARTING --> COOLDOWN: 逾 join_grace 強制停服 (僅冷卻該網址)
  IN_MEETING --> ENDING: presence 低於門檻或 call_ended 且大廳複查確認
  IN_MEETING --> IDLE: bridge 被外部停止 (僅冷卻剛結束網址)
  ENDING --> IDLE: 停服完成且尚有其他非冷卻會議室
  ENDING --> COOLDOWN: 停服完成或逾 ending_timeout 且全部網址冷卻中
  COOLDOWN --> IDLE: 冷卻結束
```

---

## 階段 0｜閒置巡檢（`IDLE`）

1. **開機常駐**：[install_watcher_autostart.ps1](src/google_meet_assistant/install_watcher_autostart.ps1) 註冊 `GoogleMeetWatcher_Watchdog` 排程與開機 Startup `.vbs`，透過 [start_watcher.ps1](src/google_meet_assistant/start_watcher.ps1) `-Ensure` 維持單一健康程序。
2. **多分頁低耗探測**：週期開啟單一 Headless Edge（`watcher_edge_profile`），平行開啟 `meet_config.json` 的 `meeting_urls` 讀取大廳文字；偵測到可見 Edge 正使用同設定檔時略過避免檔案鎖衝突；偵測登入頁時轉 `AUTH_REQUIRED`。
3. **純程式人數解析**：[decision_engine.py](src/google_meet_assistant/decision_engine.py) 優先用正規表達式排除小助手名稱與別名後算出 `human_count`（不呼叫 AI）；僅於頁版變動無法解析時退回備援模型。
4. **多會議室擇一**：達 `min_humans_to_start` 時，真人較多者優先、同數依清單順位勝出；寫入活躍 `meeting_url` 並轉入 `STARTING`。

---

## 階段 1｜啟服、實體 Edge 入會與截圖驗證（`STARTING`）

三個會議期間服務皆透過 WMI `Win32_Process.Create` 脫離啟動（見 [windows-detached-launch.md](templates/skills/windows-detached-launch.md)）：

1. **橋接器（[start_bridge.ps1](src/google_meet_assistant/start_bridge.ps1) → [meet_bridge.py](src/google_meet_assistant/meet_bridge.py) `:18765`）**：從 `HKCU\Environment` 讀取 `OPENBOT_WEBHOOK_SECRET`、從 `meet_config.json`（或環境變數 `OPENBOT_WEBHOOK_URL`）讀取目標 Webhook 網址、從 OpenBot Vault／環境變數讀取 `TYPESAFE_API_KEY`。
2. **語音轉錄（[start_whisper.ps1](src/google_meet_assistant/start_whisper.ps1) → [meet_whisper.py](src/google_meet_assistant/meet_whisper.py)）**：若 `asr.pause_local_llm` 為真且已設定 `asr.local_llm`，先暫停本機 LLM 並建立 `llm_paused.json`；啟動 `.venv_qwen` 載入 `Qwen3-ASR-1.7B`，失敗降級 `.venv` 的 `faster-whisper`。
3. **實體 Edge 入會器（[start_edge_runner.ps1](src/google_meet_assistant/start_edge_runner.ps1) → [meet_edge_runner.py](src/google_meet_assistant/meet_edge_runner.py) `:18767`）**：以 `edge_meet_profile` 開啟不靜音實體 Edge，自動關麥／關鏡頭入會、清遮擋彈窗、注入 [meet_observer.js](src/google_meet_assistant/meet_observer.js) 並開啟繁體中文字幕。
4. **送出 `meet.start` 與實畫面驗入會**：`assistant` 代理收到後查 `GET :18767/status` 並依 [google-meet-join-verification.md](templates/skills/google-meet-join-verification.md) 截圖確認畫面無彈窗或等待頁，才回報入會成功。逾 `join_grace_seconds` 未就緒則停服並冷卻該網址。

---

## 階段 2｜會議進行中（`IN_MEETING`）

```mermaid
flowchart TB
  S1["Meet 即時字幕 (meet_observer.js)\n提供講者提示與 ASR 斷線備援"] --> BR
  S2["本地 ASR (meet_whisper.py)\nWASAPI Loopback 轉錄主文字"] --> BR
  S3["共享簡報截圖 (meet_observer.js)\n160x90 像素差異去重存 slides/*.jpg"] --> BR
  BR["meet_bridge.py (:18765)\n三源融合 / notes_cursor / JEV 意圖判斷"] --> O1["notes.tick\nassistant 驗圖寫筆記 + Watcher 定期轉 Word"]
  BR --> O2["jev.trigger\nassistant 經 :18767/chat 回覆公開聊天室"]
```

- **頁面觀測（[meet_observer.js](src/google_meet_assistant/meet_observer.js)）**：透過 Web Worker 心跳、rAF 回退與隱藏 keepalive `<video>` 防止背景分頁凍結；持續擷取字幕區、偵測字幕意外關閉並重開、比對 160×90 縮圖差異（≥ 0.05%）儲存 `slides/HHMMSS.jpg`、定期回報 `/presence`。
- **三源融合（[meet_bridge.py](src/google_meet_assistant/meet_bridge.py)）**：`whisper_active_window_s` 內採用本地 ASR 文字，並向 `speaker_hint_window_s` 內的 Meet 字幕借用真實講者名；ASR 靜默逾時自動改用 Meet 字幕。建立當日資料夾時同步建立 `雙擊我以輸出word.lnk`。
- **分段筆記與定期 Word**：橋接器每 `notes_tick_interval_s` 檢查 `seq > notes_cursor.json` 或未送截圖（皆無時不發 Webhook）。`assistant` 實看每張截圖排除無效畫面後寫入 `會議筆記.md`（雲端硬碟失敗時降級寫入 `<OPENBOT_SHARED_DIR>\meet_notes\`）。`meet_watcher.py` 每 `word_export_interval_s` 背景執行 [export_word.ps1](src/google_meet_assistant/export_word.ps1)（逾時殺程序樹並重試一次）。
- **會中即時回覆與斷線重連**：發言經 `decision_engine.py`（預設 TypeSafe `jev-1.13.0`，可換 OpenAI-Compatible API）達門檻時觸發 `jev.trigger`，`assistant` 經 `POST :18767/chat` 回覆 1–3 句繁中。被踢出或失聯時由 `meet_edge_runner.py` 指數退避重連，或由 Watcher 複查大廳後呼叫 `/join`。

---

## 階段 3｜全員退出、改名與交付（`ENDING`）

```mermaid
sequenceDiagram
  autonumber
  participant W as meet_watcher.py
  participant E as Edge Runner (:18767)
  participant A2 as assistant
  participant A4 as line_sender
  participant S as send_meeting_word_line.py
  participant A1 as maintainer
  participant L as 授權 LINE 群組

  Note over W: humans < 門檻或 call_ended -> Headless Edge 複查大廳確認散會
  W->>E: POST /leave
  W-->>A2: 送出 meet.end Webhook
  Note over W: 排定保險絲計時器 (line_watcher_fallback_seconds)

  A2->>A2: 1. 補齊尾段筆記 會議筆記.md
  A2->>A2: 2. 執行 rename_meeting_notes.ps1 改名 .md/.docx
  A2->>A4: 3. 若啟用 LINE，優先 send_message 交棒傳檔
  A2->>A2: 4. 停止 Whisper (恢復本機 LLM) 與 Bridge

  A4->>S: send_meeting_word_line.py --source line_agent
  S->>S: find_meeting_word.ps1 + line_sent.txt + line_send.lock
  S->>L: 依 line.backend 呼叫 line-re (預設) 或 linejs (實驗性) 傳檔
  S->>S: 結束碼 0/6 -> 登記 line_sent.txt 並釋放鎖

  alt 達保險絲時間主路線未完成
    W->>S: --source watcher_fallback (共用防重鎖)
  end
  alt 逾 LINE SLA 仍未見 line_sent.txt
    A1->>S: --source maintainer 直接補傳，工具故障追交 line_core_controller
  end
```

### 收尾關鍵機制

1. **會後改名（[rename_meeting_notes.ps1](src/google_meet_assistant/rename_meeting_notes.ps1)）**：會中維持 `會議筆記.md/.docx`；會後同步改名為 `{date}_會議筆記_{names}.md/.docx`（無人名時省略人名）。自動排除 `notes_naming.exclude_names`、助理名稱與系統標籤，處理撞名序號（`_2`）與長路徑截斷。
2. **先交棒傳檔、再停服**：將傳檔排在停服前以符合 SLA；[start_whisper.ps1](src/google_meet_assistant/start_whisper.ps1) `-Stop` 若見 `llm_paused.json` 會背景重啟本機 LLM。
3. **統一傳檔閘門（[send_meeting_word_line.py](src/google_meet_assistant/send_meeting_word_line.py)）**：三路呼叫共用 `line_sent.txt`（含近傳去重）、互斥鎖 `line_send.lock`（`O_CREAT | O_EXCL`）與結束碼契約（`0` 成功登記、`4` 確定未送出重試一次、`6` 可能已送出但未確認則登記且禁止重傳）。
4. **個別網址冷卻**：僅對剛結束的會議室套用冷卻，清單仍有其他非冷卻會議室時立刻回 `IDLE`。

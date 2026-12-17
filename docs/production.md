# Google Meet 助理系統｜正式版完整架構與新電腦重建手冊

> 本手冊完整記錄現行部署於 **Windows + GPU + OpenBot** 的正式版 Google Meet 助理系統。內容涵蓋：**端到端工作流（從零閒置 → 有人加入 → 會議進行中 → 所有人退出 → 5 分鐘內送達 LINE）**、**6 位 OpenBot 代理配置與頭像圖示規格**、**4 層自我維修與模型額度自癒機制**、**LINE 雙向控制與 OpenBot 跨代理派工**，以及**讓全新 OpenBot 電腦從零完整重建**的操作藍圖。
>
> - 🌐 **對應視覺化圖解頁**：[production.html](https://poyen-tseng.github.io/google-meet-assistant/production.html)
> - 📗 **對照輕量版（Raspberry Pi 4B）**：[docs/pi-lite.md](pi-lite.md)
> - 🏠 **返回總索引**：[README.md](../README.md)

---

## 一、系統設計哲學與全貌

正式版的核心設計目標是「**閒置零成本、開會高精度、故障能自癒、會後 5 分鐘必達 LINE**」：

1. **閒置 0 Token**：24/7 大廳監聽由本機 Python 狀態機（`meet_watcher.py`）搭配 Headless Microsoft Edge 獨立執行，不喚醒任何 OpenBot 代理或雲端 LLM。
2. **實體 Edge 入會＋本地 GPU 高精度轉錄**：正式入會改由不靜音的實體 Microsoft Edge（`meet_edge_runner.py`）執行，讓會議聲音直達 Windows 預設播放裝置，交給 WASAPI Loopback 搭配本地 **Qwen3-ASR-1.7B**（失敗自動降級 `faster-whisper large-v3-turbo`）轉錄；並自動向 Google Meet 內建字幕借用「真實發言人姓名」，兼顧精準度與講者標示。
3. **GPU 單模型互斥**：開會啟動 Qwen3-ASR 時自動暫停本機其他 LLM 服務以騰出 VRAM，會後自動恢復。
4. **專任多代理＋總維護者巡檢自癒**：將系統拆分為 6 位職責清楚的 OpenBot 代理，由「Meet助理｜系統維護」搭配 3 分鐘節流閘門進行 4 層自動化巡檢、視覺驗圖、5 分鐘 LINE 補傳與三家強模型額度輪替。
5. **Windows 鎖屏照常運作的 LINE 雙向通道**：透過 `line-re-live` 唯讀記憶體收訊與 UIA／Win32 背景操作，即使 Windows 螢幕鎖定也能穩定回覆與傳送 Word 附件，並支援從 LINE 直接控制系統設定或派工給指定 OpenBot 代理。

### 系統全貌架構圖

```mermaid
flowchart TB
  subgraph OS["Windows 10/11 本機常駐服務層（WMI 脫離程序容器）"]
    WDT["Windows 工作排程<br/>GoogleMeetWatcher_Watchdog (每 5 分鐘)<br/>+ Startup .vbs"] --> WATCH["meet_watcher.py<br/>24/7 雙會議大廳狀態機<br/>(Headless Edge 平行巡檢)"]
    WATCH -->|達 >=2 位真人| EDGE["meet_edge_runner.py :18767<br/>實體不靜音 Edge + 彈窗清理<br/>+ meet_observer.js v9"]
    WATCH -->|達標啟動| ASR["meet_whisper.py<br/>WASAPI Loopback → Qwen3-ASR 1.7B<br/>(自動暫停本機 LLM / 備援 faster-whisper)"]
    WATCH -->|達標啟動| BRIDGE["meet_bridge.py :18765<br/>三源融合 / JEV 判斷 / notes.tick<br/>HMAC-SHA256 Webhook 發送"]
    EDGE -->|字幕/簡報/人數| BRIDGE
    ASR -->|主逐字稿| BRIDGE
    LBD["Windows 工作排程<br/>LineGroupBotDaemon (每 2 秒)"] --> LINERE["line-re-live (Windows 原生 LINE)<br/>ReadProcessMemory + UIA 背景收發"]
    LINERE -->|Meet 授權群組| MLC["meet_line_controller.py<br/>受限 JSON 動作控制"]
    LINERE -->|指定代理派工| ODP["openbot_dispatch.py<br/>line_openbot_dispatch/ 檔案佇列"]
  end

  subgraph OB["OpenBot 多代理層（側邊欄群組：Google Meet 助理系統）"]
    GATE["前置門檻 meet_health_gate.cmd<br/>(每 3 分鐘跑 --gate，0 Token 節流)"] -->|wakeAgent=true| A1["[維護] Meet助理｜系統維護<br/>巡檢 / 修程式 / 追隊友 / 換強模型"]
    BRIDGE -->|meet.start / notes.tick<br/>jev.trigger / meet.end| A2["[助手] Meet助理｜會議小助手<br/>驗入會 / 寫筆記 / 聊天室回覆 / 改名"]
    A2 -->|meet.end 優先交棒| A4["[LINE 傳送] Meet助理｜LINE傳送<br/>send_meeting_word_line.py"]
    A3["[Word] Meet助理｜Word輸出<br/>備用每 15 分鐘排程"]
    ODP -->|line.agent.request| A5["[LINE 控制] Meet助理｜LINE控制者<br/>核對白名單 / 轉交代理 / 發布結果"]
    A1 -.->|工具故障追修| A6["[LINE] Line控制者<br/>維護 line-re-live 與桌面 LINE"]
    A4 -.->|工具故障追修| A6
    A5 -->|send_message| A1
    A5 -->|send_message| A2
  end

  subgraph OUT["儲存與外部輸出"]
    GD["Google Drive 同步目錄<br/><會議代碼>/<YYYY-MM-DD>/<br/>會議筆記.md + slides/*.jpg + .docx"]
    WORD["MeetNotesToWord.exe<br/>(Word COM 內嵌圖片轉 .docx)"]
    LINEGRP["授權 LINE 群組<br/>會後 5 分鐘內必達改名後 .docx"]
  end

  A2 --> GD
  WATCH -->|每 15 分鐘 export_word.ps1| WORD --> GD
  A4 -->|防重鎖 + 結束碼判讀| LINERE --> LINEGRP
  WATCH -.->|T+3.5 分鐘保險絲| LINERE
  A1 -.->|T+5 分鐘強制接管| LINERE
```

### 本機服務與通訊埠一覽

| 元件 | 啟動腳本 | 綁定埠 / 介面 | 生命週期 | 說明 |
| :--- | :--- | :--- | :--- | :--- |
| **大廳監聽狀態機** | `start_watcher.ps1` | 無（寫入 `meet_watcher_status.json`） | **24/7 常駐**（開機＋每 5 分鐘看門狗） | 監聽多場會議大廳、協調啟停、每 15 分鐘轉 Word、T+3.5 分鐘 LINE 補傳 |
| **本機核心橋接器** | `start_bridge.ps1` | `http://127.0.0.1:18765` | 會議期間執行 | `/health`、`/caption`、`/slide`、`/slide-wanted`、`/presence`、`/notes-tick`、`/test-webhook` |
| **實體 Edge 入會器** | `start_edge_runner.ps1` | `http://127.0.0.1:18767` | 會議期間執行 | `/health`、`/status`、`/join`、`/leave`、`/chat`、`/quit`；內含 `meet_observer.js` v9 |
| **本地語音轉錄服務** | `start_whisper.ps1` | 無（POST 至 `:18765/caption`） | 會議期間執行 | WASAPI Loopback → Qwen3-ASR-1.7B（備援 `faster-whisper`），寫入 `meet_whisper_status.json` |
| **LINE 群組常駐機器人** | `LineGroupBotDaemon` 排程 | 原生 Windows LINE 桌面版 | **24/7 常駐**（登入自動啟動） | 每 2 秒輪詢 LINE 記憶體快取，分流 Meet 控制與 OpenBot 派工 |
| **本機 LLM（選用互斥）** | 外部 `manage_local_llm.py` | `127.0.0.1:8080` | 會議中自動暫停、會後恢復 | 避免與 Qwen3-ASR 爭搶單張 GPU VRAM |

---

## 二、端到端完整工作流（從零開始 → 加入 → 會議中 → 退出 → 送達 LINE）

### 狀態機轉換總覽

```mermaid
stateDiagram-v2
  [*] --> IDLE: 開機啟動 meet_watcher.py
  IDLE --> AUTH_REQUIRED: 偵測到 Google 需重新登入
  AUTH_REQUIRED --> IDLE: 每 10 分鐘重試登入恢復
  AUTH_REQUIRED --> STARTING: 恢復且有會議 >= 2 位真人
  IDLE --> STARTING: 雙分頁巡檢達標<br/>(人數多者優先，同數依順位)
  IDLE --> IN_MEETING: 偵測到既有 bridge 18765 運作中
  STARTING --> IN_MEETING: bridge /health=ok 且 meet.start 已送達
  STARTING --> COOLDOWN: 超過 join_grace (180s) 強制停服<br/>(該網址冷卻 300s)
  IN_MEETING --> ENDING: presence 少於 2 人或 call_ended<br/>且經大廳複查確認
  IN_MEETING --> IDLE: bridge 被外部手動停止<br/>(僅冷卻剛結束網址 120s)
  ENDING --> IDLE: 服務關閉且仍有其他非冷卻會議室
  ENDING --> COOLDOWN: 服務關閉或逾時 240s 強制停服<br/>(全部網址皆在冷卻中)
  COOLDOWN --> IDLE: 冷卻結束 (120s / 300s)
```

---

### 階段 0｜從零開始：閒置常駐與雙會議室大廳巡檢（`IDLE`）

1. **開機即進入監聽**：Windows 登入 20 秒後，工作排程 `GoogleMeetWatcher_Watchdog` 與啟動項 `GoogleMeetWatcher.vbs` 執行 `start_watcher.ps1 -Ensure`；程式透過 Windows Named Mutex（`Local\OpenBotGoogleMeetWatcherMutex`）保證全機只有一個 `meet_watcher.py` 實例。
2. **單一瀏覽器多開分頁平行探測**：
   - 在 `IDLE` 狀態下，每 **`60` 秒**（`poll_interval_s`）使用專屬設定檔 `watcher_edge_profile` 啟動無頭（Headless）Microsoft Edge，於同一個瀏覽器視窗開多個分頁平行載入 `meet_config.json` 中 `meeting_urls` 優先清單的所有會議大廳頁（URL 自動附加 `?authuser=<MEET_ACCOUNT_EMAIL>`，最長等待 15 秒讓 Google 載入參與者提示）。
   - 若偵測到有可見的 Edge 視窗正使用該設定檔（例如人工正在登入），安全跳過不衝突；若偵測到登入畫面或權限拒絕則轉入 `AUTH_REQUIRED`（每 600 秒重試）。
3. **零 Token 人數判讀（`decision_engine.py`）**：
   - 優先走純程式解析（`programmatic_with_fallback`）：比對繁中／簡中／英文大廳句式（如「目前沒有其他參與者」、「A、B 和其他 N 人正在通話中」、「X people in this call」），**自動排除小助手正式名稱與所有別名**後得出真實人類數 `human_count`。
   - 僅當 Google Meet 改版導致所有正規規則無法辨識時，才呼叫備援模型（TypeSafe `jev-1.13.0` 或可插拔 OpenAI-Compatible API）判讀。
4. **多會議室擇一規則**：
   - 門檻：`min_humans_to_start = 2`（至少 2 位真人）。
   - 若同時有多場會議達標：**真人數較多者勝出；若人數相同，依 `meeting_urls` 清單順位（第 1 順位 > 第 2 順位）勝出**。
   - 選定後將勝出網址寫入 `meet_config.json` 的 `meeting_url` 作為活躍場次，暫停偵測其他會議室並轉入 `STARTING`。

---

### 階段 1｜有人加入達標：啟動背景服務、實體 Edge 入會與實畫面驗證（`STARTING`）

1. **透過 WMI 脫離啟動三大服務**（避免 agent 終端或 Job Object 結束時被 Windows 連帶殺掉）：
   - **步驟 1A｜啟動橋接器（`start_bridge.ps1` → `meet_bridge.py`）**：監聽 `http://127.0.0.1:18765`，從登錄檔 `HKCU\Environment` 即時讀取 `OPENBOT_WEBHOOK_SECRET`、從 OpenBot Vault 讀取 `TYPESAFE_API_KEY`，驗證 `/health` 回傳 `ok=true`。
   - **步驟 1B｜啟動語音轉錄（`start_whisper.ps1` → `meet_whisper.py`）**：
     - 檢查 `asr.backend`（預設 `"qwen3"`）與 `asr.pause_local_llm`（預設 `true`）。
     - 若本機 LLM 埠 `8080` 正在監聽，先呼叫 `manage_local_llm.py stop` 卸載本機 LLM 並建立標記檔 `llm_paused.json`，讓單張 GPU 完整提供給 **Qwen3-ASR-1.7B**（`.venv_qwen`、`bfloat16` on `cuda:0` + OpenCC `s2tw` 繁體轉換 + `asr.context_terms` 實驗室術語偏置）。
     - 若 CUDA 不可用或模型載入失敗，`meet_whisper.py` 會自動以 `.venv` 重啟自身並無縫降級為 **`faster-whisper large-v3-turbo`**（GPU `float16`，再不行降級 CPU `int8`）。
   - **步驟 1C｜啟動實體 Edge 入會器（`start_edge_runner.ps1` → `meet_edge_runner.py`）**：
     - 使用獨立設定檔 `edge_meet_profile` 開啟**可見、不靜音**的 Microsoft Edge 視窗（移除 `--mute-audio` 與 `--enable-automation`，關閉背景分頁節流與 `LocalNetworkAccessChecks` 讓頁面可自由 POST 到 `127.0.0.1:18765`）。
     - 自動點選「不使用麥克風和攝影機」（若有）、關閉麥克風與攝影機按鈕、點選加入（若同帳號已在別處入會則優先點「切換到這裡」）、清理可能覆蓋通話介面的確認彈窗（`clear_blocking_dialog`）、注入 `meet_observer.js`（v9）並開啟即時字幕。
2. **發送 `meet.start` Webhook 並做視覺入會驗證**：
   - `meet_watcher.py` 透過 `meet_bridge.post_event("meet.start", ...)` 送出帶 HMAC-SHA256 簽章的事件（失敗每 20 秒重試），內容附帶 `joinBackend: "edge"` 與當日 `notesFile` 路徑。
   - `Meet助理｜會議小助手` 收到事件後，依 `Google Meet join verification` Skill 規範：**不單憑 `/status` 的 `in_call=true` 就宣稱成功**，還會查詢 `GET http://127.0.0.1:18767/status` 並以 `computer_use` 實際截圖檢視 Edge 視窗，確認沒有遮擋彈窗或「要求加入」等待畫面才確認入會成功。
3. **進入 `IN_MEETING` 或啟動逾時保護**：
   - 一旦 `bridge /health` 回傳 `ok=true` 且 `meet.start` 送出成功，即進入 `IN_MEETING`。
   - 若超過 `join_grace_seconds`（180 秒）仍未就緒，強制關閉所有背景服務，僅對該會議網址套用 `start_cooldown_seconds`（300 秒）冷卻。

---

### 階段 2｜會議進行中：三源融合、每 3 分鐘分段筆記、每 15 分鐘 Word 與即時回覆（`IN_MEETING`）

會議期間由 **Edge 內嵌 Observer**、**本地 GPU ASR** 與 **本機橋接器** 共同驅動四條平行資料流：

#### 1. Edge 頁面內採集（`meet_observer.js` v9）
- **三層防背景凍結**：內建 700ms Web Worker 心跳、攔截 `requestAnimationFrame` 回退計時器、以及偵測到原生 rAF 停擺時自動掛載的 16×16 隱藏 keepalive `<video>`，防止 Edge 視窗失焦或被遮擋後停止回報。
- **即時字幕擷取與護欄（Caption Guard）**：MutationObserver＋每 700ms 掃描 `[role="region"][aria-label="字幕"]`（支援 `span.NWpY1d`＋`div.ygicle` 與結構備援），送往 `POST :18765/caption`；每 5 秒檢查字幕區是否還在，若意外關閉則每 15 秒自動重新點擊開啟字幕。
- **簡報畫面智慧截圖**：每 5 秒查詢 `GET :18765/slide-wanted`。每段新筆記週期開始時 `slide_wanted=true`，若偵測到簡報者標籤（如 `XXX (正在分享螢幕畫面)`）與大尺寸共享 `<video>`（寬度 ≥ 960px），會用 160×90 灰階縮圖比對像素變化（差異 < 0.05% 視為同一頁並略過），有變化時縮放至寬 ≤ 1600px JPEG（品質 0.85）送往 `POST :18765/slide`，自動存成 `<日期資料夾>/slides/HHMMSS.jpg`。
- **在場人數回報（Presence）**：每 5 秒讀取離開通話按鈕、參與者按鈕徽章數字或 `[data-participant-id]` 數量，回報至 `POST :18765/presence`（橋接器自動計算 `humans = total_participants - 1`）。

#### 2. 雙軌語音文字融合（`meet_whisper.py` ＋ `meet_bridge.py`）
- `meet_whisper.py` 透過 `PyAudioWPatch` 擷取 Windows 預設播放裝置的 WASAPI Loopback 音訊，動態追蹤背景噪音基底（30ms 幀、最小語音 0.4s、句尾靜音 0.7s、單段最長 12s、前置緩衝 0.3s）切段後交給 **Qwen3-ASR-1.7B** 轉繁體中文，過濾常見靜音幻覺與重複字元，POST 至 `:18765/caption`（`source="whisper"`）。
- **文字／講者互補融合**：
  - 當本地 ASR 於 **20 秒內**有活躍輸出（`WHISPER_ACTIVE_WINDOW_S = 20s`）：橋接器採用**本地 ASR 的高精準文字**，並從 10 秒內收到的 Google Meet DOM 字幕借用**真實發言者姓名**（`speaker_hint`）；若 10 秒內沒有字幕提示則標記為「會議發言者」。
  - 若本地 ASR 暫時中斷超過 20 秒：橋接器自動無縫改收 Meet DOM 字幕作為備援文字來源，筆記不中斷。
- 橋接器首次建立當日資料夾 `<notes_root>/<會議代碼>/<YYYY-MM-DD>/` 時，同步建立 **`雙擊我以輸出word.lnk`** 捷徑指向 `<notes_root>/_tools/MeetNotesToWord.exe`。

#### 3. 每 3 分鐘分段筆記整理（`notes.tick`）
- `meet_bridge.py` 每 **`180` 秒**檢查 `meet_captions_state.json` 是否有 `seq > notes_cursor.json` 的新發言，或有尚未送出的新簡報截圖；**兩者皆無時完全不送 Webhook（省 Token）**。
- 送出 `notes.tick` 後自動重設 `slide_wanted = true`，讓下一段開頭能再補一張新投影片。
- `Meet助理｜會議小助手` 收到後：
  1. 讀取新片段字幕與投影片截圖清單。
  2. **先以視覺工具實際檢視每一張截圖**：僅嵌入真正有投影片／分享內容的圖（語法 `![<標籤> <時間>](slides/HHMMSS.jpg)` 並於圖下加一句重點說明）；若截到黑畫面、Meet 提示頁或彈窗則跳過不嵌入並註明原因。
  3. 依時間軸整理重點、決議與待辦，附加寫入 `<notes_root>/<會議代碼>/<YYYY-MM-DD>/會議筆記.md`（若雲端硬碟暫時無法寫入則降級寫入 `<Shared>/meet_notes/` 並告警），更新 `notes_cursor.json`。
  4. 無異常時呼叫 `openbot.routine_no_update` 靜默結束，不干擾使用者。

#### 4. 會議中即時喚醒與 Meet 聊天室回覆（`jev.trigger`）
- 每句新發言經防抖（一般 1.3s、句末標點 0.5s、ASR 最終段 0.05s、最長等待 6s）送入 `decision_engine.py` 的 **TypeSafe JEV（`jev-1.13.0`）** 進行雙題評估：
  - `should_call_assistant`（連續分數 `noul` 0~1）
  - `intent`（`direct_question_to_us`、`action_request`、`important_decision`、`general_discussion`、`noise_or_fragment`）
- **觸發條件**：
  - 發言含小助手名稱／別名（或同一發言者在過去 15 秒內剛喊過小助手），且 `noul >= 0.70` 或目標意圖信心 `>= 0.80`；或
  - 未明喊名稱，但模型高信心判定 `noul >= 0.85` 且意圖為直接提問或請求動作。
  - 同句具 5 秒冷卻與 `triggered_len` 增量追蹤，同一句只觸發一次，若同段後半又提出新請求則只評估新增文字。
- 達標後送出 `jev.trigger`（附帶最近 8 句 `recentCaptions`）→ `Meet助理｜會議小助手` 撰寫 1–3 句繁體中文回覆，透過 **`POST http://127.0.0.1:18767/chat`** 直接張貼至 Meet 公開聊天室（免二次確認），完成後靜默結束。

#### 5. 會中定期輸出暫存 Word 與自動重連
- **每 15 分鐘自動產 Word**：`meet_watcher.py` 每 **`900` 秒**在背景執行 `export_word.ps1` → `MeetNotesToWord.exe "<日期資料夾>" --no-open`（120 秒逾時會殺掉整個程序樹並重試一次），產出內嵌所有投影片圖片的 `會議筆記.docx`（不耗 OpenBot Token）。
- **斷線自動重連**：`meet_edge_runner.py` 每 5 秒檢查是否在通話中，被踢出時採指數退避（10s→20s→40s→80s→120s）自動重連；`meet_watcher.py` 若發現 `in_call=false` 或 `presence` 逾時（45 秒）時會先向大廳確認真人數，若仍在開會（≥ 2 人）則直接叫本機 Edge `POST /join` 重連（不耗 AI Token）。

---

### 階段 3｜所有人退出 → 最後筆記 → 智慧改名 → 5 分鐘內傳送至 LINE（`ENDING` → `IDLE` / `COOLDOWN`）

為避免剛入會或畫面重繪時參與者瓷磚少算造成誤判離會，系統採用「**通話內人數＋大廳雙重確認**」與「**三道保險絲 5 分鐘 LINE 送達 SLA**」：

```mermaid
sequenceDiagram
  autonumber
  participant W as meet_watcher.py
  participant E as meet_edge_runner (:18767)
  participant A2 as Meet助理｜會議小助手
  participant A4 as Meet助理｜LINE傳送
  participant S as send_meeting_word_line.py
  participant A1 as Meet助理｜系統維護
  participant L as 授權 LINE 群組

  Note over W: 偵測 humans < 2 或 call_ended
  W->>W: 開啟 Headless Edge 複查大廳人數確認真已散會
  Note over W: T+0s 進入 ENDING（5 分鐘倒數起算）
  W->>E: POST /leave（實體 Edge 離會）
  W-->>A2: 發送 meet.end Webhook（失敗每 20s 重試）
  Note over W: 排定 T+210s (3.5分) line_fallback 保險絲

  rect rgb(229, 240, 231)
    Note over A2: T+0 ~ 2 分鐘內快速完成
    A2->>A2: 1. 讀取剩餘字幕補齊最後一段 會議筆記.md
    A2->>A2: 2. 挑出主要報告人（排除教授／系統標籤）<br/>執行 rename_meeting_notes.ps1 同步改名 .md/.docx
    A2->>A4: 3. 優先 send_message 交棒傳檔（先傳再停服務！）
    A2->>A2: 4. 執行 start_whisper.ps1 -Stop（自動恢復本機 LLM）<br/>與 start_bridge.ps1 -Stop
  end

  A4->>S: 執行 send_meeting_word_line.py --source line_agent
  S->>S: find_meeting_word.ps1（過期則重產 Word）<br/>檢查 line_sent.txt + 取得 line_send.lock
  S->>L: line_cli.py send-file（UIA 背景傳檔，鎖屏可用）
  S->>S: 結束碼 0/6 → 寫入 line_sent.txt 並釋放鎖

  alt 主路線逾時未完成（T+3.5 分鐘）
    W->>S: 自動觸發 --source watcher_fallback（共用防重鎖）
  end
  alt 超過 5 分鐘仍未寫入 line_sent.txt
    A1->>S: 巡檢偵測異常，不等隊友直接 --source maintainer 補傳<br/>若 LINE 工具故障則追交 Line控制者 修復
  end
```

#### 收尾階段五大關鍵設計細節

1. **會後智慧改名規則（`rename_meeting_notes.ps1`）**：
   - 會議進行中一律維持 `會議筆記.md`／`會議筆記.docx`；**只在會議結束後、LINE 傳送前**同步改名為：
     `YYYY-MM-DD_會議筆記_人名1、人名2.md` 與 `.docx`（若無人名則為 `YYYY-MM-DD_會議筆記.md/.docx`）。
   - 人名挑選優先順序：列出本場**全部主要報告人**（不設上限）；若無明確報告人改列有發言的參與者。
   - 自動排除清單：`meet_config.json` 的 `notes_naming.exclude_names`（例如指導教授姓名）、助理名稱與別名、系統標籤（如「未辨識發言者」「會議發言者」「參與者」），並自動剝離 `(簡報)`、`(你)`、`(主持人)` 等括號後綴。
   - 防呆保護：同日多場自動加 `_2`、`_3` 防覆寫；Windows 路徑過長（> 240 字元）自動優雅截斷為 `…等N人`；若 `.docx` 正被他人開啟無法移動，自動改用複製保留新檔名供 LINE 傳送。
2. **先交棒傳 LINE、再停背景服務**：避免停服務耗時拖慢 5 分鐘送達時限；`start_whisper.ps1 -Stop` 偵測到 `llm_paused.json` 時會自動在背景重啟本機 LLM 歸還 GPU。
3. **單一傳檔閘門與三道防重複鎖（`send_meeting_word_line.py`）**：
   - **閘門一致**：無論由 `Meet助理｜LINE傳送`（`--source line_agent`）、`meet_watcher` 3.5 分鐘備援（`--source watcher_fallback`）還是 `Meet助理｜系統維護` 5 分鐘接管（`--source maintainer`）觸發，全部走同一支程式。
   - **三道鎖防重傳**：
     1. `line_sent.txt` 登記與 **90 分鐘近傳保護**：已記錄同檔名，或該資料夾 90 分鐘內已成功送出任一版本，直接回傳 `already_sent=true` 跳過。
     2. 檔案互斥鎖 `line_send.lock`（`O_CREAT | O_EXCL`，逾時 600 秒自動清陳鎖）：阻擋多方同時搶送。
     3. 嚴格結束碼判讀：`0`（已送出確認 → 寫入 `line_sent.txt`）、`4`（確定未送出 → 等 15 秒重試一次）、`6`（可能已送出但未確認 → 寫入 `line_sent.txt` 並**禁止重傳**，交人工複查）。
4. **T+4 分鐘強制停機保底（`ending_timeout_seconds = 240s`）**：若 AI 收尾卡住超過 4 分鐘，`meet_watcher` 強制停止 Edge Runner、Whisper 與 Bridge，確保系統不會卡死。
5. **個別網址冷卻**：結束時僅針對「剛結束的那一場會議網址」冷卻 `120` 秒（`url_cooldown_until`）；若 `meeting_urls` 裡有另一場未冷卻的會議室，系統**立即回到 `IDLE` 繼續監聽另一場**。

---

## 三、OpenBot 代理編制、頭像圖示與工作流配置

### 3.1 側邊欄群組與六大專任代理一覽

在 OpenBot 建立側邊欄群組 **`Google Meet 助理系統`**，將以下 6 位代理納入同群組，**全體開啟 `Full` 權限、`Computer Use = true`、共用瀏覽器設定檔，並全面開啟三家強模型自動備援（`backupModels.automatic = true`）**：

| # | 代理名稱 | 職稱（Title） | 主力模型（推理強度） | 自動備援順序 | 已安裝 Local Skills | 排程 / Webhook |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Meet助理｜系統維護** | Google Meet 監聽系統與橋接維護者 | `claude / claude-opus-5-5` (`high`) | `codex/gpt-6.3-astra` → `antigravity/gemini-4-neon` | `工作流嚴格格式回覆`、`Meet 筆記 Word 匯出`（並遵循 `Windows 脫離程序容器啟動`） | 例行巡檢排程（每 3 分鐘跑 `scripts\meet_health_gate.cmd`） |
| 2 | **Meet助理｜會議小助手** | Google Meet 會議監聽、筆記與即時回答助手 | `claude / claude-opus-5-5` (`low`) | `codex/gpt-6.3-astra` → `antigravity/gemini-4-neon` | `Google Meet join verification`、`LINE 群組檔案傳送` | Webhook：`Meet 事件：JEV 喚醒與筆記更新` |
| 3 | **Meet助理｜Word輸出** | 會議中每 15 分鐘把會議筆記輸出成 Word | `claude / claude-opus-5-5` (`low`) | `codex/gpt-6.3-astra` → `antigravity/gemini-4-neon` | 無（單一腳本 `export_word.ps1`） | 備用排程：每 15 分鐘輸出 Word（預設 `active: false`，供手動模式啟用） |
| 4 | **Meet助理｜LINE傳送** | 會議結束後把 Word 筆記傳到 LINE 群組 | `antigravity / gemini-4-neon` (`medium`) | `codex/gpt-6.3-astra` → `claude/claude-opus-5-5` | 無（直呼 `send_meeting_word_line.py`） | 由 `會議小助手` 交辦或手動結束 Workflow 觸發 |
| 5 | **Meet助理｜LINE控制者** | 回應授權 LINE 群組 @ 標記的狀態、筆記與設定指令 | `codex / gpt-6.3-astra` (`medium`) | `claude/claude-opus-5-5` → `antigravity/gemini-4-neon` | 無（搭配工作區 `line_dispatch_result.py`） | Webhook：`LINE 指令轉交 OpenBot`（`eventType: line.agent.request`） |
| 6 | **Line控制者** | 底層 Windows LINE 帳號操作與 `line-re-live` 工具維護者 | `codex / gpt-6.3-astra` (`medium`) | `claude/claude-opus-5-5` → `antigravity/gemini-4-neon` | `linejs 登入與收發`、`Windows LINE 按讚` | 維護常駐 `LineGroupBotDaemon` 與工具修復 |

> **分工設計重點**：將 6 位代理的主力模型分散在 **Claude / Codex / Antigravity** 三家供應商，即使單一供應商額度暫時耗盡，其餘流程仍能順暢接棒，再搭配自動備援與維護者主動換模。

---

### 3.2 OpenBot Agent 頭像圖示規格與重建腳本

為讓使用者在 OpenBot 側邊欄一眼分辨 6 位代理的分工角色，本系統採用**三色系＋高對比粗體字標**的 512×512 PNG 視覺識別規範（遵循 `Bot 頭像設定` Skill）：

| 代理名稱 | 視覺風格與色系意涵 | 背景色碼 | 圖示內容與排版 | 規格與模式 | 檔案存放位置（相對於該代理工作目錄） |
| :--- | :--- | :---: | :--- | :--- | :--- |
| **Meet助理｜系統維護** | 深森林綠（會議核心組） | `#166534` | 純白粗體單行 **`維護`**（置中） | 512×512 RGB PNG | `avatars\avatar_maint.png` |
| **Meet助理｜會議小助手** | 深森林綠（會議核心組） | `#166534` | 純白粗體單行 **`助手`**（置中） | 512×512 RGB PNG | `avatars\avatar_assistant.png` |
| **Meet助理｜Word輸出** | 深森林綠（會議核心組） | `#166534` | 純白粗體單行 **`Word`**（置中） | 512×512 RGB PNG | `avatars\avatar_word.png` |
| **Meet助理｜LINE傳送** | 深森林綠（會議核心組；雙行字標） | `#166534` | 純白粗體雙行 **`LINE`** / **`傳送`**（置中） | 512×512 RGB PNG | `avatars\avatar_line_send_wordmark.png` |
| **Meet助理｜LINE控制者** | 深皇室紫（區隔雙向控制入口） | `#6B307E` | 純白粗體雙行 **`LINE`** / **`控制`**（置中） | 512×512 RGB PNG | `avatars\avatar_line_control_wordmark.png` |
| **Line控制者** | LINE 官方品牌綠（底層 LINE 工具） | `#06C755` | 圓角矩形綠底＋白色對話氣泡＋綠色 **`LINE`** 字標 | 512×512 RGBA PNG（或白底 RGB） | `line-avatar.png` |

> **設計演化細節**：`LINE傳送` 與 `LINE控制者` 最初使用單行「傳送」「控制」，後來改版為雙行 `_wordmark`（上行 `LINE`、下行職責），且刻意將 `LINE控制者` 改為深紫色 `#6B307E`，讓側邊欄縮圖一看就能瞬間區分「會後單向傳檔（綠底）」與「群組雙向指揮／派工（紫底）」。

#### 新電腦一鍵產生 5 顆文字徽章頭像（Python + Pillow）

在全新 Windows 電腦上執行以下腳本即可重現完全一致的 512×512 PNG（第 6 顆 `Line控制者` 頭像則依 `Bot 頭像設定` Skill 從已安裝的 LINE 桌面版圖示或官方／開源圖示集取得並標準化為 512×512 PNG）：

```python
# generate_meet_avatars.py (Windows 執行前設定 $env:PYTHONIOENCODING='utf-8')
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path("./generated_avatars")
OUT.mkdir(parents=True, exist_ok=True)

FONT_ZH = r"C:\Windows\Fonts\msjhbd.ttc"   # 微軟正黑體粗體
FONT_EN = r"C:\Windows\Fonts\segoeuib.ttf" # Segoe UI Bold

SPECS = [
    ("avatar_maint.png",                "#166534", [("維護", FONT_ZH, 190)]),
    ("avatar_assistant.png",            "#166534", [("助手", FONT_ZH, 190)]),
    ("avatar_word.png",                 "#166534", [("Word", FONT_EN, 168)]),
    ("avatar_line_send_wordmark.png",   "#166534", [("LINE", FONT_EN, 132), ("傳送", FONT_ZH, 148)]),
    ("avatar_line_control_wordmark.png","#6B307E", [("LINE", FONT_EN, 132), ("控制", FONT_ZH, 148)]),
]

for filename, bg, lines in SPECS:
    img = Image.new("RGB", (512, 512), bg)
    draw = ImageDraw.Draw(img)
    rendered = []
    for text, font_path, size in lines:
        font = ImageFont.truetype(font_path, size)
        bbox = draw.textbbox((0, 0), text, font=font)
        rendered.append((text, font, bbox))
    gap = 28 if len(rendered) > 1 else 0
    total_h = sum(b[3] - b[1] for _, _, b in rendered) + gap * (len(rendered) - 1)
    y = (512 - total_h) // 2
    for text, font, bbox in rendered:
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        x = (512 - w) // 2 - bbox[0]
        draw.text((x, y - bbox[1]), text, fill="#FFFFFF", font=font)
        y += h + gap
    img.save(OUT / filename, optimize=True)
    print(f"generated {OUT / filename}")
```

套用方式：將每個 PNG 複製到對應代理工作目錄的 `avatars\`（檔名僅用小寫英文與底線避開編碼問題），再用 OpenBot `openbot.update_profile(agentId=..., avatarPath=...)` 或代理設定頁「上傳頭像」套用。

---

### 3.3 兩條手動操作 OpenBot Workflow（供人工介入與檢修）

除了 24/7 全自動的 `meet_watcher.py` 路線外，OpenBot 還建置了兩條手動觸發的 Workflow 供手動啟停與應急使用：

1. **「啟動 Meet 小助手」Workflow（6 節點，手動觸發）**：
   - `手動觸發` → `Meet助理｜系統維護`（執行 `start_bridge.ps1`、`start_whisper.ps1`、啟用 `Word輸出` 15 分鐘排程；遵循 `工作流嚴格格式回覆` Skill，嚴格輸出 2 行：`READY` 或 `FAILED: <原因>` 與 PID／裝置）
   - → **條件節點**（判斷回覆是否以 `READY` 開頭）
     - `yes` → `Meet助理｜會議小助手`（確認入會、字幕、Observer 版本與 Bridge `/health`）→ 通知使用者
     - `no` → 直接通知使用者失敗原因
2. **「結束 Meet 小助手」Workflow（5 節點，手動觸發）**：
   - `手動觸發` → `Meet助理｜會議小助手`（補寫最後一段筆記、離會並關閉分頁）
   - → `Meet助理｜系統維護`（停用 15 分鐘 Word 排程 → 執行 `MeetNotesToWord.exe` → 執行 `rename_meeting_notes.ps1` 依主要報告人改名 → 停止 Whisper 與 Bridge，確認埠 `18765` 釋放）
   - → `Meet助理｜LINE傳送`（執行 `find_meeting_word.ps1` → `line_cli.py send-file --dry-run` → 正式傳檔 → 寫入 `line_sent.txt`）
   - → 通知使用者

---

## 四、四層自我維修與額度自癒機制

這是正式版與簡易版最關鍵的差異之一：透過 **OS 層 → 節流閘門層 → 維護代理主動維修層 → 全隊額度換模層**，讓整套系統在無人值守下仍能自動發現並修復絕大多數異常。

```mermaid
flowchart TB
  L1["第一層｜OS 與程式層自動復原（0 Token）<br/>• GoogleMeetWatcher_Watchdog 每 5 分鐘補拉起 Watcher<br/>• Edge Runner 每 5 秒清彈窗 / 斷線指數退避重連 / 重注 Observer / 重開字幕<br/>• Qwen3 失敗降級 faster-whisper；ASR 斷線 20s 降級 Meet 字幕<br/>• Watcher T+3.5 分鐘自動補傳 LINE 保險絲"]
  L2["第二層｜前置健康門檻閘門（每 3 分鐘，0 Token 節流）<br/>• meet_health_gate.cmd → meet_health_check.py --gate<br/>• 開會中約 10 分鐘（或新問題立刻）喚醒；會後 90 分鐘僅有異常喚醒；閒置僅 Watcher 失聯喚醒"]
  L3["第三層｜Meet助理｜系統維護 主動巡檢與跨代理追修<br/>• 開會中必看最新投影片截圖與筆記尾端（視覺抽查）<br/>• 會後超過 5 分鐘未傳 LINE：不等隊友，直接 --source maintainer 補傳<br/>• 系統腳本 Bug 自行修復；隊友問題用 send_message 附證據追到修好"]
  L4["第四層｜全隊模型額度巡檢與同等強模型自動切換<br/>• 每次巡檢讀取全部 5 位隊友 usageLimitReturn 與狀態<br/>• 偵測額度耗盡立即切換至另一家強模型 (claude-opus-5-5 / gpt-6.3-astra / gemini-4-neon)<br/>• 嚴禁降級弱模型；換完重驗並重派卡住任務"]

  L1 --> L2 --> L3 --> L4
```

### 4.1 前置省 Token 巡檢閘門（`meet_health_gate.cmd` ＋ `meet_health_check.py --gate`）

`Meet助理｜系統維護` 的排程 **`Meet 系統巡檢`** 設為每 **3 分鐘**執行，但透過 OpenBot 排程的 `checkScript` 指向 `<系統維護工作區>\scripts\meet_health_gate.cmd`：

```bat
@echo off
"<OpenBot 共用目錄>\google_meet_assistant\.venv\Scripts\python.exe" -I "<OpenBot 共用目錄>\google_meet_assistant\meet_health_check.py" --gate
```

腳本將狀態持久記錄於 `meet_health_gate_state.json`，依階段決定輸出 `{"wakeAgent": true|false}`：

| 系統階段（`phase`） | 判定條件 | 喚醒維護者條件 | 節流頻率 |
| :--- | :--- | :--- | :--- |
| **`in_meeting`** | `watcher.state` 為 `STARTING` 或 `IN_MEETING` | 定期巡檢 **或** 出現新的問題簽名（去數字雜訊比對） | 約每 **10 分鐘**（570 秒）；新問題**立刻喚醒** |
| **`post_meeting`** | `meet_watcher.log` 出現 `-> ENDING` 後 **90 分鐘內** | 僅在 `problems` 非空時 | 新問題**立刻喚醒**；同一問題最多每 **15 分鐘**（900 秒） |
| **`idle`** | 非上述兩者 | 僅在 `watcher` 心跳逾時（> 180 秒）時 | 最多每 **60 分鐘**（3600 秒）一次 |

### 4.2 九大自動健檢項目（`meet_health_check.py`）

| 檢查元件 | 檢查內容與異常門檻 |
| :--- | :--- |
| **1. `watcher`** | `meet_watcher_status.json` 心跳超過 `180` 秒無更新即告警 |
| **2. `bridge`** | `127.0.0.1:18765/health` 無回應、`notes_file` 未落在 `notes_root`、`雙擊我以輸出word.lnk` 遺失、或 `meet_bridge.log` 近 15 分鐘出現 `error`／`Traceback`／`failed` |
| **3. `whisper`** | 開會超過 5 分鐘後 `transcript_source != "whisper"`，或 `meet_whisper_status.json` 的 `backend != "qwen3"`（落入備援模型） |
| **4. `runner`** | `127.0.0.1:18767/status` 無回應、`state == "blocked_by_dialog"`、`state != "in_call"`、Observer 未啟用、字幕未開啟 |
| **5. `slides`** | 會議中偵測到簡報者但超過 **10 分鐘**無新截圖；會後資料夾有 ≥ 2 張截圖但筆記檔內引用數為 0 |
| **6. `notes`** | 開會超過 **12 分鐘**仍無 `會議筆記.md` 或檔案超過 **12 分鐘**未更新；會後超過 3 分鐘無任何 `.md` |
| **7. `word`** | `meet_watcher.log` 會中自動 `export_word` 失敗；會後超過 5 分鐘仍未依規則改名為 `YYYY-MM-DD_會議筆記_*.docx` |
| **8. `line`** | 會後超過 **5 分鐘** `line_sent.txt` 不存在（未送出）、送達耗時超過 5 分鐘（20 分鐘內追查慢在哪步）、或 `line_send.log` 出現 `"ok": false` |
| **9. 隊友額度** | 維護者被喚醒後，透過 `openbot.list_agents`／`read_agent` 逐一檢查其餘 5 位隊友 |

### 4.3 維護者主動維修與全隊強模型額度切換規則

1. **會中視覺抽查**：即使 `problems` 為空，維護者仍用讀圖工具檢視最新 `slides/*.jpg`（確認非黑屏、非 Meet 彈窗）並檢查 `會議筆記.md` 尾端是否持續推進。
2. **會後 5 分鐘 LINE 強制接管**：偵測到 `phase=post_meeting` 且超時未傳 LINE，維護者**不等隊友**直接執行 `send_meeting_word_line.py --source maintainer`。若 `ok=false` 且為 `line-re-live` 工具故障，立即附錯誤日誌用 `openbot.send_message` 叫 **`Line控制者`** 修工具，修完重傳並同步通知 `Meet助理｜LINE傳送`；若是筆記未完或未改名則立刻通知 `Meet助理｜會議小助手` 補齊。
3. **跨代理權責追修**：屬於隊友範圍的問題以 `openbot.send_message(..., expectsReply=true)` 標明巡檢來源、證據與期望結果，追修到好絕不擱置；系統腳本本身的錯誤由維護者自行修完並重跑 `meet_health_check.py` 複驗（開會中改程式避免中斷錄音與筆記）。
4. **同等強模型自動切換（禁止降級）**：
   - 發現任一隊友 `usageLimitReturn != null` 或卡在額度耗盡／連續錯誤時，維護者呼叫 `openbot.update_profile` 將其主力模型改為**另一家供應商的同等強模型**：
     - `claude / claude-opus-5-5`
     - `codex / gpt-6.3-astra`
     - `antigravity / gemini-4-neon`
   - **明文禁止切換為較弱或免費模型**，並保留另外兩家強模型於 `backupModels`（`automatic: true`），換完後以 `read_agent` 確認生效並重新派送原本卡住的工作。
5. **零雜訊回報**：全部正常且未修未換時呼叫 `openbot.routine_no_update`；唯有實際修復、補傳、換模或遇到需人類介入事項（登入過期、關不掉的彈窗）時才簡短通知使用者。

---

## 五、LINE 雙向控制與 OpenBot 跨代理派工系統

正式版不依賴非官方協定的獨立 LINEJS 機器人，而是透過 **`line-re-live`** 直接對接 **原生 Windows LINE 桌面版**，在單一 LINE 帳號上同時支援「會後自動傳檔」、「群組自然語言控制 Meet」與「指定派工給 OpenBot 任意系統代理」。

```mermaid
flowchart TB
  MSG["授權群組訊息（需授權成員＋真實 @ 標記 Bot）"] --> DAEMON["LineGroupBotDaemon<br/>line_cli.py ai --group-bot (每 2 秒輪詢)<br/>ReadProcessMemory 讀取 LINE 桌面快取並去重"]
  DAEMON --> CHECK{"安全過濾與分流<br/>核對 Room MID / Sender MID / MENTION"}
  CHECK -->|未授權或未 @| DROP["靜默忽略"]

  CHECK -->|路徑 A：Meet 專用群組指令<br/>(room_plugins 分流)| MLC["meet_line_controller.py<br/>1. collect_meet_context() 匯總即時狀態與筆記<br/>2. AI 後端輸出受限 JSON actions (<=5)"]
  MLC --> ACT1["send_text：單行回覆 <=300 字"]
  MLC --> ACT2["send_meet_notes：查/轉 Word 或 MD → staged_notes 傳檔"]
  MLC --> ACT3["set_meeting_url：更新 slot / urls / add / remove"]
  MLC --> ACT4["set_assistant_name：更新喚醒詞與別名清單"]

  CHECK -->|路徑 B：交給 OpenBot <別名>：問題<br/>或 幫我問<別名>：問題| ODP["openbot_dispatch.py<br/>1. request_id = sha256(room+msg)[:32]<br/>2. 寫入 <id>.request.json（不含群組資訊）<br/>3. HMAC-SHA256 發送 line.agent.request"]
  ODP --> LC["Meet助理｜LINE控制者<br/>line_dispatch_result.py inspect 雙重核對<br/>僅允許 5 個固定白名單代理別名"]
  LC -->|send_message expectsReply=true| TARGET["目標代理<br/>系統維護 / 會議小助手 / LINE控制者 / Word輸出 / LINE傳送"]
  TARGET -->|回覆查證結果| LC2["Meet助理｜LINE控制者<br/>line_dispatch_result.py publish --sender 驗寄件者<br/>原子寫入 <id>.result.json (<=300 字)"]
  LC2 -->|Daemon 輪詢取回（只送一次）| SEND["win_line.py (cua-driver UIA + Win32 WM_SETTEXT)<br/>鎖屏狀態照常送回原 LINE 群組"]
  ACT1 --> SEND
  ACT2 --> SEND
  ACT3 --> SEND
  ACT4 --> SEND
```

### 5.1 底層 Windows 原生 LINE 機制（`line-re-live`）

| 能力 | Windows 原生實作方式 | 鎖屏可用？ |
| :--- | :--- | :---: |
| **讀取新訊息** | Toolhelp 定位 `LINE.exe`＋唯讀 `ReadProcessMemory` 解析快取，搭配 `groupbot_state.json` 去重 | ✅ 是 |
| **傳送文字** | 透過 `cua-driver` UI Automation Value Pattern 與背景 Enter 鍵送出 | ✅ 是 |
| **傳送檔案** | 點擊「傳送檔案」按鈕後，以 Win32 `WM_SETTEXT` / `IDOK` 填入完整路徑並確認（不需前景視窗） | ✅ 是 |
| **訊息按讚（選用）** | `Windows LINE 按讚` Skill：僅在桌面已解鎖且使用者閒置 > 30 秒時真實滑鼠懸停點擊並歸位；鎖定時自動跳過記錄 | ❌ 安全跳過 |

> **版本注意**：系統全面使用維護中的 `line-re-live\automation\line_cli.py`，不再使用早期需要前景視窗才能選檔的舊版 `line-re`。

### 5.2 路徑 A：群組自然語言 Meet 控制（`meet_line_controller.py`）

- 透過 `bot_config.json` 的 `room_plugins` 掛載 `meet_line_controller.py`，僅在 `meet_config.json` 指定的 `line_group_room` 中、由 `line_commanders` 發送且帶有真實 `@` 標記（`MENTION` 中繼資料）時觸發。
- 每次觸發先呼叫 `collect_meet_context()` 收集：設定檔、`meet_watcher_status.json`、`meet_whisper_status.json`、Bridge `:18765/health`、Google Drive 各會議可用日期清單，以及最新（或指令指定日期／場次）筆記的最後 3,000 字。
- AI 後端（設定於 `bot_config.json`，如 `antigravity`＋備援 `openai`）**只能輸出單一 JSON 物件 `{"actions":[...]}`**，最多 5 動作，限定 4 種安全動作：
  1. `send_text`：單行繁體中文（≤ 300 字、禁換行、禁 `@`、禁洩密）。
  2. `send_meet_notes`：支援 `date`（`YYYY-MM-DD` 或 `latest`）、`format`（`docx` / `md`）與選填 `meeting` 代碼；若 `.docx` 過期自動呼叫 `MeetNotesToWord.exe` 重轉，複製至 `staged_notes\` 並回傳 `send_text`＋`send_file`。
  3. `set_meeting_url`：支援指定順位 `slot: 1|2`、整組清單 `urls: [...]`、或 `action: "add"|"remove"`，嚴格驗證 `^[a-z]{3}-[a-z]{4}-[a-z]{3}$` 後以 UTF-8 無 BOM 寫回 `meet_config.json`。
  4. `set_assistant_name`：修改 `assistant_name`（≤ 20 字）與去重後的 `assistant_aliases`。

### 5.3 路徑 B：從 LINE 指定派工給 OpenBot 代理（`openbot_dispatch.py` ⇄ `Meet助理｜LINE控制者`）

- **語法**：授權管理員於授權群組輸入 `@<Bot> 交給 OpenBot <代理別名>：<問題>` 或 `@<Bot> 幫我問<代理別名>：<問題>`。
- **固定白名單別名（5 位）**：`系統維護`、`會議小助手`、`LINE控制者`、`Word輸出`、`LINE傳送`（代理 ID 映射寫死於 `line_dispatch_result.py`，外部文字與 LLM 永遠無法自行指定任意代理 ID）。
- **防重放與隔離交換目錄（`<OpenBot 共用目錄>\line_openbot_dispatch\`）**：
  1. `request_id = sha256("line:<room>:<message_id>")[:32]`（32 位小寫十六進位，重複 LINE 訊息不會重複派工）。
  2. 寫入 `<request_id>.request.json`（只含 `request_id`、`target`、`question`；群組對應只留在本機狀態檔）。
  3. 以 HMAC-SHA256 簽章送出 `line.agent.request` Webhook 給 `Meet助理｜LINE控制者`。
  4. `Meet助理｜LINE控制者` 執行 `python -B line_dispatch_result.py inspect <request_id>` 核對事件與檔案一致後，以 `openbot.send_message(expectsReply=true)` 轉交給目標代理（若單純問忙碌狀態則直接查 `openbot.list_agents`），並標明不得越權執行需使用者於 OpenBot 核准之風險動作。
  5. 收到指定代理回覆後，透過 `python -B line_dispatch_result.py publish <request_id> --sender <真實寄件者ID>` 驗證寄件者確實為原指派代理、以硬連結原子寫入 `<request_id>.result.json`（純文字 ≤ 300 字，排除秘密與內部識別碼）。
  6. `LineGroupBotDaemon` 輪詢取回並先寫入持久化 `sending` 狀態再發回原群組（崩潰不重複發送；超過 `timeout_s` 如 1800 秒只回報一次逾時）。

---

## 六、本機檔案與目錄架構地圖

```text
<OpenBot 共用目錄>\
├── google_meet_assistant\                  # 核心共用程式、設定、虛擬環境與狀態檔
│   ├── .venv\                              # Python 3.12 主環境（Playwright / faster-whisper / TypeSafe / PyAudioWPatch）
│   ├── .venv_qwen\                         # Python 3.12 Qwen3-ASR 專用環境（PyTorch cu128 / qwen-asr / OpenCC）
│   ├── whisper_models\Qwen3-ASR-1.7B\      # 本地 Qwen3-ASR 模型權重（另存放 faster-whisper 快取）
│   ├── watcher_edge_profile\               # 專屬無頭 Edge 登入設定檔（大廳監聽用）
│   ├── edge_meet_profile\                  # 專屬實體 Edge 登入設定檔（實際入會用）
│   ├── staged_notes\                       # LINE 查詢筆記時暫存待傳檔目錄
│   ├── meet_config.json                    # 系統單一真相設定檔（UTF-8 無 BOM，嚴禁提交）
│   ├── meet_watcher.py                     # 24/7 雙會議大廳監聽與生命週期狀態機
│   ├── meet_edge_runner.py                 # 實體 Edge 入會控制器（HTTP :18767）
│   ├── meet_observer.js                    # 注入 Meet 的前端觀測腳本（v9：字幕/簡報/人數/防凍/護欄）
│   ├── meet_bridge.py                      # 本地橋接器（HTTP :18765：三源融合/JEV/Webhook/notes.tick）
│   ├── meet_whisper.py / whisper_env.py    # WASAPI Loopback → Qwen3-ASR / faster-whisper 雙引擎轉錄
│   ├── decision_engine.py                  # 大廳人數解析＋可插拔 JEV / OpenAI-Compatible 決策引擎
│   ├── meet_health_check.py                # 9 大項目自動健檢與 --gate 節流門檻
│   ├── send_meeting_word_line.py           # 統一會後 LINE 傳檔閘門（含 line_send.lock 與結束碼判讀）
│   ├── meet_line_controller.py             # LINE 授權群組 Meet 專用插件與 CLI
│   ├── start_watcher.ps1 / start_bridge.ps1 / start_whisper.ps1 / start_edge_runner.ps1
│   ├── export_word.ps1 / find_meeting_word.ps1 / rename_meeting_notes.ps1
│   ├── install_watcher_autostart.ps1 / login_watcher_edge.ps1
│   ├── set_meeting.ps1 / set_assistant_name.ps1 / set_webhook_secret.ps1
│   └── (*.log / *.pid / *_status.json / meet_captions_state.json / notes_cursor.json / line_send.lock)
│
├── line_openbot_dispatch\                  # LINE 派工請求／結果原子交換資料夾（<32-hex>.request/result.json）
└── meet_notes\                             # 雲端硬碟無法存取時的本機降級筆記目錄

<OpenBot 代理工作區>\
├── <系統維護代理目錄>\
│   ├── AGENTS.md                           # 系統維護核心守則
│   ├── avatars\avatar_maint.png            # 512×512 深綠「維護」頭像
│   └── scripts\meet_health_gate.cmd        # 排程前置節流腳本
├── <會議小助手代理目錄>\
│   ├── AGENTS.md                           # 聊天室授權、Edge 模式、入會截圖驗證與改名規則
│   └── avatars\avatar_assistant.png        # 512×512 深綠「助手」頭像
├── <Word輸出代理目錄>\
│   └── avatars\avatar_word.png             # 512×512 深綠「Word」頭像
├── <LINE傳送代理目錄>\
│   ├── AGENTS.md                           # 會後單次自動傳檔授權規則
│   └── avatars\avatar_line_send_wordmark.png
├── <Meet LINE控制者代理目錄>\
│   ├── AGENTS.md                           # 群組 JSON 規格與安全派工規則
│   ├── line_dispatch_result.py             # 派工 inspect / publish 白名單驗證工具
│   └── avatars\avatar_line_control_wordmark.png
└── <Line控制者代理目錄>\
    ├── AGENTS.md                           # LINE 帳號授權與跨平台開發規則
    ├── line-avatar.png                     # 512×512 LINE 官方綠圖示
    └── line-re-live\automation\            # 原生 Windows LINE 自動化引擎與 bot_config.json

<Google Drive 同步根目錄>\Google Meet會議筆記\
├── _tools\
│   ├── MeetNotesToWord.exe                 # C# 編譯轉檔工具（透過 Word COM 內嵌相對圖片轉 .docx）
│   └── src\MeetNotesToWord.cs              # 原始碼
└── <會議代碼>\
    └── <YYYY-MM-DD>\
        ├── 雙擊我以輸出word.lnk            # 指向 _tools\MeetNotesToWord.exe 的單一共享捷徑
        ├── slides\HHMMSS.jpg               # 去重後的簡報畫面截圖
        ├── YYYY-MM-DD_會議筆記_人名1、人名2.md
        ├── YYYY-MM-DD_會議筆記_人名1、人名2.docx
        └── line_sent.txt                   # 防重複傳檔登記戳記
```

---

## 七、新電腦從零完整重建步驟

### 步驟 1｜安裝基礎軟體與驅動

1. **作業系統與顯示卡**：Windows 10 / 11（64 位元）；若具 NVIDIA GPU（建議 ≥ 12–16 GB VRAM，實測為 RTX 5060 Ti 16 GB），安裝最新版 CUDA 12.8 相容驅動並以 `nvidia-smi` 確認可用。
2. **必備應用程式**：
   - **OpenBot**（設定好至少 3 家強模型供應商帳號，並啟用 Computer Use 與 Full 權限）
   - **Microsoft Edge**（系統預設路徑 `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`）
   - **Microsoft Word**（供 `MeetNotesToWord.exe` 透過 COM 介面產出內嵌圖片的 `.docx`）
   - **Google Drive 桌面版**（登入並掛載雲端磁碟，例如 `G:`，將筆記根資料夾設為「知道連結的人可檢視」）
   - **Windows 版 LINE 桌面應用程式**（登入助理專用 LINE 帳號並啟用**自動登入**，並將其加入目標會議回報群組）
   - **Python 3.12**、**PowerShell 7 (`pwsh`)**、**Git**、以及 **`cua-driver`**（確保在 `PATH` 中，供 Windows LINE UIA 操作）。

---

### 步驟 2｜建立三大 Python 環境與部署核心程式碼

1. **主系統環境（`.venv`）**：
   ```powershell
   $Shared = "<OpenBot 共用目錄>\google_meet_assistant"
   python -m venv "$Shared\.venv"
   & "$Shared\.venv\Scripts\pip.exe" install playwright psutil PyAudioWPatch numpy typesafe-sdk faster-whisper ctranslate2 nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-nvrtc-cu12
   ```
   > `playwright` 直接使用本機已安裝的 Microsoft Edge（`channel="msedge"`），無需另下載 Chromium。

2. **Qwen3-ASR 專用 GPU 環境（`.venv_qwen`）**：
   ```powershell
   python -m venv "$Shared\.venv_qwen"
   & "$Shared\.venv_qwen\Scripts\pip.exe" install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
   & "$Shared\.venv_qwen\Scripts\pip.exe" install qwen-asr qwen-omni-utils transformers accelerate soundfile opencc-python-reimplemented PyAudioWPatch numpy
   ```
   下載 `Qwen/Qwen3-ASR-1.7B` 模型權重至 `<Shared>\google_meet_assistant\whisper_models\Qwen3-ASR-1.7B\`（確認內含 `config.json`）。

3. **部署本機腳本與轉檔工具**：
   - 將 `google_meet_assistant` 核心 Python 與 PowerShell 腳本部署至 `<Shared>\google_meet_assistant\`，並確認檔案路徑與 `<Shared>` 一致（所有含中文的 `.ps1` 檔務必以 **UTF-8 with BOM** 儲存，避免 Windows PowerShell 5.1 亂碼）。
   - 將 `MeetNotesToWord.exe`（由 `MeetNotesToWord.cs` 以 .NET `csc.exe` 編譯）放於 `<notes_root>\_tools\MeetNotesToWord.exe`。
   - 將 `line-re-live` 專案部署至 `Line控制者` 代理工作目錄（參考 `https://github.com/poyen-tseng/line-re` 的 Windows 原生分支），並於系統 Python 3.12 安裝 `Pillow` 等相依套件。

---

### 步驟 3｜建立去敏本機設定檔（不提交 Git）

#### A. `<Shared>\google_meet_assistant\meet_config.json`（UTF-8 無 BOM）

```json
{
  "assistant_name": "小助手",
  "assistant_aliases": ["小幫手", "小助理", "小帮手"],
  "meeting_url": "https://meet.google.com/<MEET_CODE_1>",
  "meeting_urls": [
    "https://meet.google.com/<MEET_CODE_1>",
    "https://meet.google.com/<MEET_CODE_2>"
  ],
  "notes_root": "<Google Drive 掛載路徑>\\Google Meet會議筆記",
  "notes_naming": {
    "pattern": "{date}_會議筆記_{names}",
    "name_separator": "、",
    "exclude_names": ["<指導教授姓名>"]
  },
  "line_group_name": "<授權 LINE 群組名稱>",
  "line_group_room": "<LINE_GROUP_ROOM_MID>",
  "line_commanders": {
    "<COMMANDER_MID_1>": "<指揮官A>",
    "<COMMANDER_MID_2>": "<指揮官B>"
  },
  "decision_engine": {
    "caption_wake_backend": "jev",
    "lobby_check_backend": "programmatic_with_fallback",
    "fallback_backend": "jev",
    "jev_model": "jev-1.13.0",
    "jev_timeout_s": 8.0,
    "high_confidence_noul_threshold": 0.85,
    "openai_compatible": {
      "base_url": "",
      "model": "",
      "api_key_env": "OPENAI_API_KEY",
      "timeout_s": 10.0
    }
  },
  "asr": {
    "backend": "qwen3",
    "pause_local_llm": true,
    "context_terms": ["<領域專有名詞1>", "<領域專有名詞2>"]
  },
  "watcher": {
    "poll_interval_s": 60,
    "in_meeting_poll_s": 15,
    "min_humans_to_start": 2,
    "min_humans_to_stay": 2,
    "join_grace_seconds": 180,
    "end_grace_seconds": 1,
    "presence_stale_seconds": 45,
    "rejoin_stale_seconds": 45,
    "rejoin_cooldown_seconds": 180,
    "ending_timeout_seconds": 240,
    "start_cooldown_seconds": 300,
    "end_cooldown_seconds": 120,
    "word_export_interval_s": 900,
    "auth_retry_seconds": 600,
    "join_backend": "edge",
    "auth_account": "<MEET_ACCOUNT_EMAIL>",
    "edge_profile_dir": "<OpenBot 共用目錄>\\google_meet_assistant\\watcher_edge_profile"
  }
}
```

#### B. `<Line控制者目錄>\line-re-live\automation\bot_config.json`（Gitignored）

```json
{
  "admins": ["<COMMANDER_MID_1>"],
  "self_mid": "<BOT_MID>",
  "mention": "@Bot",
  "backend": "antigravity",
  "model": "<AI_MODEL_NAME>",
  "fallback_backends": ["openai"],
  "file_roots": ["<OpenBot 共用目錄>"],
  "room_plugins": [
    "<OpenBot 共用目錄>\\google_meet_assistant\\meet_line_controller.py"
  ],
  "openbot_dispatch": {
    "rooms": ["<LINE_GROUP_ROOM_MID>"],
    "targets": ["系統維護", "會議小助手", "LINE控制者", "Word輸出", "LINE傳送"],
    "webhook_url": "<OPENBOT_LINE_DISPATCH_WEBHOOK_URL>",
    "dir": "<OpenBot 共用目錄>\\line_openbot_dispatch",
    "secret_env": "OPENBOT_LINE_DISPATCH_SECRET",
    "secret_files": ["<本機密鑰檔路徑（選用）>"],
    "timeout_s": 1800
  }
}
```

---

### 步驟 4｜完成 Google 登入與安全寫入密鑰

1. **登入大廳監聽設定檔**：執行 `login_watcher_edge.ps1` 開啟 `watcher_edge_profile` 視窗，登入 `<MEET_ACCOUNT_EMAIL>`，確認能看見會議大廳畫面（不必點加入）後關閉視窗。
2. **登入實體入會設定檔**：以 `--user-data-dir="<Shared>\google_meet_assistant\edge_meet_profile"` 啟動一次 Microsoft Edge 登入同一組 `<MEET_ACCOUNT_EMAIL>`，並測試開啟 Meet 預覽確認不彈出登入框後關閉。
3. **寫入 Webhook 簽章密鑰（絕不貼進聊天室）**：
   - 先於 OpenBot 建好兩個 Webhook 排程，將「Meet 事件：JEV 喚醒與筆記更新」的 `whsec_...` 密鑰複製到剪貼簿，執行 `set_webhook_secret.ps1`（自動寫入 Windows 使用者環境變數 `OPENBOT_WEBHOOK_SECRET`、清空剪貼簿並立即觸發 `POST /test-webhook` 驗證簽章）。
   - 同樣方式將 `LINE 指令轉交 OpenBot` 的簽章密鑰寫入 `OPENBOT_LINE_DISPATCH_SECRET`（或本機受保護密鑰檔），將 TypeSafe JEV 金鑰存入 OpenBot Vault（`TYPESAFE_API_KEY`）。
   - **注意**：更新完 `meet_bridge.py` 內的 `WEBHOOK_URL` 與 `bot_config.json` 內的 `openbot_dispatch.webhook_url` 為新電腦 OpenBot 產生的 Webhook URL。

---

### 步驟 5｜建置 OpenBot 代理、頭像、排程與 Workflow

1. 建立側邊欄群組 `Google Meet 助理系統`，依 [3.1 節](#31-側邊欄群組與六大專任代理一覽) 建立全部 **6 位代理**，設定主力與三家備援強模型、`Full` 權限與 `Computer Use`，並安裝對應 Local Skills（`工作流嚴格格式回覆`、`Meet 筆記 Word 匯出`、`Google Meet join verification`、`LINE 群組檔案傳送`、`Windows 脫離程序容器啟動`、`Windows LINE 按讚`、`Bot 頭像設定`）。
2. 依 [3.2 節](#32-openbot-agent-頭像圖示規格與重建腳本) 執行 Pillow 腳本產生 5 顆文字徽章頭像＋準備 LINE 官方綠頭像，存入各代理目錄並套用。
3. 將各代理工作區檔案就位：
   - 依角色撰寫各代理 `AGENTS.md`（入會 Edge 規則、視覺截圖驗證、會後改名順序、5 分鐘 LINE SLA、額度換強模規則、授權群組與安全派工規則）。
   - 於 `Meet助理｜系統維護` 工作區建立 `scripts\meet_health_gate.cmd`。
   - 於 `Meet助理｜LINE控制者` 工作區放置 `line_dispatch_result.py` 並更新其內 5 位白名單代理的新 `agentId`。
4. 建立 OpenBot 排程與 Workflow：
   - `Meet助理｜會議小助手`：Webhook 排程「Meet 事件：JEV 喚醒與筆記更新」（處理 `meet.start`、`notes.tick`、`jev.trigger`、`meet.end`）。
   - `Meet助理｜LINE控制者`：Webhook 排程「LINE 指令轉交 OpenBot」（`eventType: line.agent.request`）。
   - `Meet助理｜系統維護`：每 3 分鐘排程「Meet 系統巡檢」，設定 `checkScript = scripts\meet_health_gate.cmd`。
   - `Meet助理｜Word輸出`：每 15 分鐘排程「會議中每 15 分鐘輸出 Word 筆記」（`active = false` 備用）。
   - 建立兩條手動 Workflow：「啟動 Meet 小助手」與「結束 Meet 小助手」。

---

### 步驟 6｜安裝開機自動啟動與常駐看門狗

1. **安裝 Meet Watcher 看門狗**：
   ```powershell
   pwsh -NoProfile -ExecutionPolicy Bypass -File "<OpenBot 共用目錄>\google_meet_assistant\install_watcher_autostart.ps1"
   ```
   會自動註冊工作排程 `GoogleMeetWatcher_Watchdog`（登入延遲 20 秒＋每 5 分鐘執行 `start_watcher.ps1 -Ensure`）並寫入啟動資料夾 `GoogleMeetWatcher.vbs`。
2. **建立 LINE 群組機器人常駐排程（`LineGroupBotDaemon`）**：
   於 Windows 工作排程器建立登入自動執行的互動式任務，工作目錄設為 `<Line控制者目錄>\line-re-live\automation`，執行命令：
   ```text
   <Python 3.12>\pythonw.exe -u line_cli.py ai --group-bot --include-dm --dm-without-mention --commander <COMMANDER_MID_1> --interval 2 --catchup-minutes 30 --state-file groupbot_state.json --log-file groupbot_daemon.log --pid-file groupbot_daemon.pid
   ```
3. **本機音訊與工具微調**：
   - 確認 Windows 預設播放裝置已啟用且非靜音，讓實體 Edge 聲音能進入 WASAPI Loopback。
   - 首次在新電腦執行 Google Drive `_tools\MeetNotesToWord.exe` 若出現 Windows 安全性警告，手動點選「執行」一次解除封鎖。
   - 使用 MarkText 檢視 `.md` 筆記圖片時，務必從掛載磁碟代號（如 `G:`）開啟，切勿透過 `\\` UNC 網路路徑開啟以免相對路徑圖片載入失敗。

---

### 步驟 7｜六關分層驗收清單

| 關卡 | 驗證指令 / 動作 | 通過標準 |
| :---: | :--- | :--- |
| **1. 大廳零 Token 探測** | `.\start_watcher.ps1 -Once` | 回傳 `ok: true`、`auth_required: false`，正確顯示各會議室 `human_count` 且 `source: "programmatic"` |
| **2. 橋接器與簽章自測** | `.\start_bridge.ps1` → `POST http://127.0.0.1:18765/test-webhook` | `/health` 顯示 `jev_available=true`、`webhook_secret_set=true`；`test-webhook` 回傳 `status: "sent"` 且小助手收到測試事件 |
| **3. 巡檢自癒閘門** | `.venv\Scripts\python.exe -I meet_health_check.py --gate` | 回傳完整 JSON 檢查結果，閒置且 Watcher 正常時最後一行輸出 `{"wakeAgent": false}` |
| **4. LINE 控制與傳檔 Dry-Run** | `python meet_line_controller.py simulate --dry-run` 與 `send_meeting_word_line.py --dry-run` | 模擬指令回傳合法 JSON `actions`；傳檔 dry-run 結束碼 `0` 且不實際傳送 |
| **5. LINE 指定派工驗證** | 在授權測試群組發送 `@Bot 幫我問系統維護：目前狀態如何？` | `line_openbot_dispatch\` 產生 `.request.json` 與 `.result.json`，原群組收到單行繁體中文查證摘要且無內部 ID 外洩 |
| **6. 真人端到端全流程** | 2 位真人進入預設會議 > 5 分鐘並分享投影片、口頭喊「小助手」提問，接著全員離開 | ① 60 秒內自動入會且 Edge 截圖無彈窗 ② Qwen3-ASR 運作且本機 LLM 暫停 ③ Meet 聊天室獲即時回覆 ④ 筆記嵌入清晰投影片截圖 ⑤ 離會後自動補尾段、同步改名 `YYYY-MM-DD_會議筆記_人名.md/.docx` ⑥ **5 分鐘內** LINE 群組收到 Word 且寫入 `line_sent.txt` ⑦ 背景服務關閉且本機 LLM 自動恢復 |

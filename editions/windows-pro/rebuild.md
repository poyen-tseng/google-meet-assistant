# 5. 新電腦從零重建手順

> 返回 [正式版總覽](README.md) ｜ **唯一規格清單**：[manifest.yaml](manifest.yaml) ｜ **實機差異比對**：[scripts/export_live_state.py](../../scripts/export_live_state.py)  
> 所有套件名稱、檔案部署路徑、佔位符說明與六關驗收指令均定義於 [manifest.yaml](manifest.yaml)，本頁僅記錄執行順序與操作注意事項。

---

## 本機目錄配置

```text
{{OPENBOT_SHARED_DIR}}\
├── google_meet_assistant\          # 部署自 editions/windows-pro/src/google_meet_assistant/
│   ├── .venv\                      # Python 3.12 主環境
│   ├── .venv_qwen\                 # Python 3.12 Qwen3-ASR GPU 環境
│   ├── whisper_models\Qwen3-ASR-1.7B\
│   ├── watcher_edge_profile\       # 大廳監聽用 Headless Edge 設定檔
│   ├── edge_meet_profile\          # 正式入會用實體 Edge 設定檔
│   ├── meet_config.json            # 複製自 templates/meet_config.example.json (UTF-8 無 BOM)
│   └── (*.py / *.ps1 / meet_observer.js / 執行期日誌與狀態檔)
├── line_openbot_dispatch\          # LINE 跨代理派工交換目錄（啟用 LINE 時）
└── meet_notes\                     # 雲端硬碟無法寫入時的本機備援目錄

{{NOTES_ROOT}}\
├── _tools\MeetNotesToWord.exe      # 編譯自 src/word_exporter/MeetNotesToWord.cs
└── {meeting_code}\{date}\          # 筆記、slides/*.jpg、Word 捷徑與 line_sent.txt
```

---

## 重建七步驟

### 步驟 0｜詢問電腦擁有者 LINE 方案並收集佔位符

1. 依 `manifest.yaml#interactive_decisions` 詢問擁有者想採用的 LINE 後端：`line_re`（預設，原生 Windows LINE 桌面版，實機驗證）、`linejs`（實驗性，輕量免裝桌面版）或 `none`。
2. 依選定方案對照 `manifest.yaml#placeholders` 列出需要收集的本機參數與 `secrets_never_in_git`（密鑰一律走剪貼簿腳本或 OpenBot Vault，不貼進聊天室或 Git）。

### 步驟 1｜安裝基礎軟體與 Python 環境

1. 安裝 `manifest.yaml#host_requirements` 所列基礎與條件軟體（預設 `line_re` 需 Windows 版 LINE 桌面應用程式與 `cua-driver`；選實驗性 `linejs` 需 Node.js ≥ 22.18）。
2. 依 `manifest.yaml#python_environments` 建立 `core_venv`（`.venv`）、`qwen_asr_venv`（`.venv_qwen`，若主機有 CUDA GPU）並於系統 Python 3.12 安裝 `Pillow`；下載 `Qwen/Qwen3-ASR-1.7B` 至 `whisper_models\Qwen3-ASR-1.7B\`。

### 步驟 2｜部署核心程式碼與 LINE 後端

1. 依 `manifest.yaml#source_tree` 複製 `editions/windows-pro/src/google_meet_assistant/` 全部 22 支檔案至 `{{OPENBOT_SHARED_DIR}}\google_meet_assistant\`（確認含中文 `.ps1` 維持 UTF-8 with BOM）。
2. 依 `source_tree` 的 `build_step` 以 `.NET Framework csc.exe` 將 `src/word_exporter/MeetNotesToWord.cs` 編譯至 `{{NOTES_ROOT}}\_tools\MeetNotesToWord.exe`。
3. 依步驟 0 所選 LINE 後端部署（選 `none` 則略過）：
   - **`line_re`（預設）**：`git clone -b windows-support https://github.com/poyen-tseng/line-re` 至 `line_core_controller` 工作區後，依 `manifest.yaml#external_dependencies` 執行 `git checkout <鎖定 commit>`，再複製 [templates/bot_config.example.json](templates/bot_config.example.json) 為 `automation\bot_config.json`。
   - **`linejs`（實驗性）**：於獨立資料夾安裝 `@evex-dev/linejs`（參考 [`evex-dev/linejs`](https://github.com/evex-dev/linejs) 與 [linejs-login-messaging.md](templates/skills/linejs-login-messaging.md)）；因本庫尚未內建 Windows 版轉接腳本，須自行實作 `meet_config.json` `line.linejs_send_file_cmd` 對應的 `send-file.mjs`（支援 `--room`、`--file`、`--dry-run` 並遵守結束碼 `0`/`4`/`6`）與群組指令轉接。

### 步驟 3｜建立 OpenBot 代理、頭像、Skills、排程與 Workflow

1. 依 `manifest.yaml#openbot_scope` 與 `manifest.yaml#agents` 建立側邊欄群組與對應代理（選 `none` 時只建前 3 位），套用 `strong_model_pool` 指定的模型與自動備援。
2. 執行 [templates/generate_meet_avatars.py](templates/generate_meet_avatars.py) 產生 5 顆文字徽章頭像（啟用 LINE 時依 [bot-avatar-setup.md](templates/skills/bot-avatar-setup.md) 準備 `line_core_controller` 頭像），複製到各工作區並以 `openbot.update_profile` 套用。
3. 依各代理 `agents_md_template` 與 `extra_workspace_files` 部署 `AGENTS.md`、`scripts\meet_health_gate.cmd`、`line_dispatch_result.py` 與 `line_dispatch_agents.json`（將所有 `manifest.yaml#placeholders` 佔位符替換為實值）。
4. 依 `manifest.yaml#skills` 註冊並安裝對應 Local Skills。
5. 依 [templates/routines.yaml](templates/routines.yaml) 與 [templates/workflows.yaml](templates/workflows.yaml) 建立排程、Webhook 與手動 Workflow，記下 OpenBot 產生的 Webhook 網址與簽章密鑰。

### 步驟 4｜建立設定檔、安全寫入密鑰與登入瀏覽器

1. 複製 [templates/meet_config.example.json](templates/meet_config.example.json) 為 `{{OPENBOT_SHARED_DIR}}\google_meet_assistant\meet_config.json`（**UTF-8 無 BOM**），填入 `webhook_url`（由步驟 3 取得）、`line.backend` 與各本機參數；若無本機 LLM 互斥需求，將 `asr.local_llm` 欄位留空即可。
2. 依 `manifest.yaml#secrets_never_in_git` 寫入密鑰：將 `assistant_meet_events` 的 `whsec_...` 複製到剪貼簿後執行 `set_webhook_secret.ps1`；寫入 `OPENBOT_LINE_DISPATCH_SECRET`（若啟用 LINE）與 `TYPESAFE_API_KEY`。
3. 登入兩個獨立 Edge 設定檔：
   - 執行 `login_watcher_edge.ps1` 登入 `watcher_edge_profile` 並確認能看見會議大廳後關閉。
   - 以 `--user-data-dir="{{OPENBOT_SHARED_DIR}}\google_meet_assistant\edge_meet_profile"` 啟動 Edge 登入同帳號後關閉。

### 步驟 5｜註冊開機常駐排程

1. 執行看門狗安裝腳本：
   ```powershell
   pwsh -NoProfile -ExecutionPolicy Bypass -File "{{OPENBOT_SHARED_DIR}}\google_meet_assistant\install_watcher_autostart.ps1"
   ```
2. 若選 `line_re`，於 Windows 工作排程器建立開機登入執行的 `LineGroupBotDaemon`，工作目錄設為 `{{LINE_RE_AUTOMATION_DIR}}`，命令為：
   ```text
   {{PYTHON_312_DIR}}\pythonw.exe -u line_cli.py ai --group-bot --include-dm --dm-without-mention --commander {{COMMANDER_MID_1}} --interval 2 --catchup-minutes 30 --state-file groupbot_state.json --log-file groupbot_daemon.log --pid-file groupbot_daemon.pid
   ```
3. 確認 Windows 預設播放裝置已啟用且未靜音；使用 MarkText 看筆記圖片時從掛載磁碟代號（如 `G:`）開啟，勿用 `\\` UNC 路徑。

### 步驟 6｜逐關驗收與防漂移比對

- 逐項執行 [manifest.yaml#verification_gates](manifest.yaml) 定義的 6 道驗收關卡（未啟用 LINE 時略過第 4、5 關）。
- 日後維護可執行 `python scripts/export_live_state.py --shared-dir "{{OPENBOT_SHARED_DIR}}\google_meet_assistant"` 檢查本機檔案與設定結構是否與儲存庫漂移。

---

## 重建實測紀錄

| 日期 | 測試環境 | LINE 方案 | 結果 | 備註 |
| :--- | :--- | :--- | :--- | :--- |
| — | 尚未於空白機器執行完整從零重建 | — | 待測 | 2026-12-17 僅於原實機驗證檔案語法、CI 與 `export_live_state.py` |

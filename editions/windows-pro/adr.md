# 架構決策紀錄（ADR）

> 返回 [正式版總覽](README.md) ｜ 參數定義：[manifest.yaml](manifest.yaml)  
> 本頁集中記錄關鍵取捨與證據來源，避免把理由散落在操作手冊裡。

---

## ADR-001｜大廳巡檢用 Headless Edge，正式入會改用實體不靜音 Edge

- **日期**：2026-12-17（對應程式：[src/google_meet_assistant/meet_watcher.py](src/google_meet_assistant/meet_watcher.py)、[src/google_meet_assistant/meet_edge_runner.py](src/google_meet_assistant/meet_edge_runner.py)）
- **背景**：24/7 巡檢需要低資源且不搶畫面，但正式入會後需要擷取會議語音給本地 ASR。
- **決策**：
  - 巡檢階段使用獨立設定檔 `watcher_edge_profile` 跑 Headless Edge 多分頁探測。
  - 達標入會後改由 `meet_edge_runner.py` 啟動可見、不帶 `--mute-audio` 的實體 Microsoft Edge（獨立設定檔 `edge_meet_profile`），並關閉背景分頁節流與 `LocalNetworkAccessChecks`。
- **取捨**：實體視窗會佔用桌面且須處理彈窗（由 `clear_blocking_dialog` 與 `google_meet_join_verification` 截圖複檢補救），但聲音可直接進入 Windows 預設播放裝置供 WASAPI Loopback 錄音，不需額外虛擬音效卡。

---

## ADR-002｜本地 GPU Qwen3-ASR 1.7B 搭配 Meet 字幕講者提示與可選本機 LLM 互斥

- **日期**：2026-12-17（對應程式：[src/google_meet_assistant/meet_whisper.py](src/google_meet_assistant/meet_whisper.py)、[src/google_meet_assistant/start_whisper.ps1](src/google_meet_assistant/start_whisper.ps1)、[src/google_meet_assistant/meet_bridge.py](src/google_meet_assistant/meet_bridge.py)）
- **背景**：Google Meet 內建字幕在中英文專有名詞混講時錯誤率較高，但可提供準確的發言者姓名；單張 16 GB GPU（2026-12-17 實測 RTX 5060 Ti）同時載入本機 LLM 與 ASR 會爆 VRAM。
- **決策**：
  - 主力使用 `.venv_qwen` 執行本地 `Qwen3-ASR-1.7B`（`bfloat16` + OpenCC `s2tw` + `asr.context_terms` 偏置）；若 CUDA 或模型不可用，自動降級為 `.venv` 的 `faster-whisper`。
  - 若 `meet_config.json` 有設定 `asr.local_llm`，`start_whisper.ps1` 開會前先停止本機 LLM 並寫入 `llm_paused.json`，`-Stop` 時再背景啟動恢復。
  - 橋接器於 `whisper_active_window_s` 內採用本地 ASR 文字並向 `speaker_hint_window_s` 內的 Meet 字幕借用講者名；ASR 靜默逾時自動退回 Meet 字幕。
- **取捨**：多出一個獨立 Python 虛擬環境（`.venv_qwen`）與數 GB 模型權重，但無需將會議音訊送往外部雲端轉錄 API。

---

## ADR-003｜LINE 控制與傳檔以 `line-re` 為預設，並提供實驗性 `linejs` 選項（重建前詢問使用者）

- **日期**：2026-12-17（對應程式：[src/google_meet_assistant/send_meeting_word_line.py](src/google_meet_assistant/send_meeting_word_line.py)、[manifest.yaml](manifest.yaml) `interactive_decisions` 與 `external_dependencies`）
- **背景**：原實機採用 Windows 原生 LINE 桌面版自動化（[`poyen-tseng/line-re`](https://github.com/poyen-tseng/line-re) `windows-support` 分支），支援鎖屏傳檔、`meet_line_controller.py` 插件與 `openbot_dispatch.py` 跨代理派工；但安裝桌面版 LINE 與 `cua-driver` 的門檻較高，部分新電腦可能偏好免裝桌面版的輕量方案。
- **決策**：
  - 以 [`poyen-tseng/line-re`](https://github.com/poyen-tseng/line-re)（`windows-support` 分支，不複製原碼進本庫）作為**預設方案（`line_re`）**，並在 `manifest.yaml` 鎖定已含 `openbot_dispatch.py` 與傳檔修正的完整 commit SHA，避免分支浮動造成重建不一致。
  - 在 `send_meeting_word_line.py` 與 `manifest.yaml` 保留 [`evex-dev/linejs`](https://github.com/evex-dev/linejs)（`@evex-dev/linejs`，Node.js HTTPS 直連）作為**實驗性輕量選項（`linejs`）**，以及 `none`（停用 LINE）。
  - 在 `manifest.yaml#interactive_decisions` 規定：重建系統的 OpenBot **開始部署 LINE 前必須先詢問該電腦擁有者**想選哪種方案。
- **取捨**：統一由 `send_meeting_word_line.py` 管理防重鎖與結束碼契約（`0`/`4`/`6`）；`line_re` 可立即對應原實機完整功能，而選用實驗性 `linejs` 時目前仍需使用者或該電腦的 OpenBot 自行補齊 `send-file.mjs` 與群組指令轉接並實機驗證。

---

## ADR-004｜多代理職責隔離與本機 0 Token 前置巡檢閘門

- **日期**：2026-12-17（對應程式：[src/google_meet_assistant/meet_health_check.py](src/google_meet_assistant/meet_health_check.py)、[templates/meet_health_gate.example.cmd](templates/meet_health_gate.example.cmd)）
- **背景**：單一代理長期兼顧巡檢、會議筆記、聊天室回覆、Word 匯出與 LINE 操作，容易因對話過長失焦或在閒置期間白耗雲端 Token。
- **決策**：
  - 依職責拆分為最多 6 位代理（詳見 `manifest.yaml#agents`），將外部不可信文字（LINE 訊息、Meet 字幕）與具系統修改權限的 `maintainer` 隔離。
  - 閒置巡檢（`meet_watcher.py`）與健康節流（`meet_health_check.py --gate`）先由本機 Python 執行，僅在符合喚醒條件時回傳 `{"wakeAgent": true}` 啟動維護者代理。
- **取捨**：初次建置代理數量較多，因此以 `manifest.yaml` 與 `templates/` 標準化降低重複設定成本。

---

## ADR-005｜`meet_bridge.py` 的 4 種 HMAC 簽章探測屬相容性權宜做法

- **日期**：2026-12-17（對應程式：[src/google_meet_assistant/meet_bridge.py](src/google_meet_assistant/meet_bridge.py)）
- **背景**：實作初期 OpenBot Webhook 端點的 HMAC-SHA256 標頭與密鑰前綴規則未明文固定，單一格式易遇 `401`。
- **決策**：`post_event()` 依序嘗試 `openbot_full`、`openbot_nopfx`、`openbot_b64`、`stdwebhooks` 四種簽章變體，首次成功後將格式名稱快取於 `webhook_sign_variant.txt`，後續直接沿用。
- **取捨**：這是為相容不同簽章約定的權宜設計（workaround），並非安全強化；若後續 OpenBot 固定單一官方簽章規格，可將其他三種變體移除。

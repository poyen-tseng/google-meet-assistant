# 3. 四層維護機制與模型額度輪替

> 返回 [正式版總覽](README.md) ｜ 計時門檻與強模型池見 [manifest.yaml](manifest.yaml)  
> 巡檢腳本：[src/google_meet_assistant/meet_health_check.py](src/google_meet_assistant/meet_health_check.py) ｜ 排程指令：[templates/routines.yaml](templates/routines.yaml)

---

## 四層分級防護

```mermaid
flowchart TB
  L1["第一層｜OS 與程式層自動復原 (0 Token)\n• start_watcher.ps1 -Ensure 檢查單一實例與心跳，逾時清理並 WMI 重啟\n• meet_edge_runner.py 清彈窗、指數退避重連、重注 Observer 與重開字幕\n• Qwen3 失敗降級 faster-whisper；ASR 斷線降級 Meet 字幕\n• meet_watcher.py 會後保險絲觸發 send_meeting_word_line.py"]
  L2["第二層｜前置健康門檻閘門 (0 Token 節流)\n• templates/meet_health_gate.example.cmd -> meet_health_check.py --gate\n• 依 phase (in_meeting / post_meeting / idle) 與問題簽名決定是否喚醒"]
  L3["第三層｜maintainer 主動抽查、補傳與跨代理追修\n• 開會中讀圖抽查最新 slides/*.jpg 與 會議筆記.md 尾端\n• 會後逾 SLA 未見 line_sent.txt 時直接 --source maintainer 補傳\n• 本機腳本錯誤自修複驗；隊友問題以 send_message 附證據追修"]
  L4["第四層｜強模型池額度巡檢與自動輪替\n• 全體代理開啟 automatic_backup\n• 每次喚醒檢查群組隊友 usageLimitReturn，額度用盡時依 manifest.yaml#strong_model_pool 切換至另一家供應商"]

  L1 --> L2 --> L3 --> L4
```

---

## 一、前置節流閘門（`meet_health_check.py --gate`）

`maintainer_health_patrol` 排程透過 OpenBot 的 `checkScript` 先跑 [meet_health_gate.example.cmd](templates/meet_health_gate.example.cmd)，狀態紀錄於 `meet_health_gate_state.json`，僅在需要介入時輸出 `{"wakeAgent": true}`（具體節流秒數見 `manifest.yaml#sla_and_timing`）：

- **`in_meeting`**（`STARTING` 或 `IN_MEETING`）：定期巡檢喚醒；出現新問題簽名（去數字雜訊比對）立即喚醒。
- **`post_meeting`**（`meet_watcher.log` 出現 `-> ENDING` 後的觀察視窗內）：僅在 `problems` 非空時喚醒，相同問題受重覆間隔節流。
- **`idle`**：僅在 `watcher` 心跳逾時（門檻早於 OS 看門狗）時喚醒。

---

## 二、九項健康檢查範圍

[meet_health_check.py](src/google_meet_assistant/meet_health_check.py) 輸出 `phase`、`problems`、`checks` JSON，檢查以下項目（第 9 項由喚醒後的 `maintainer` 執行）：

1. **`watcher`**：`meet_watcher_status.json` 心跳是否過期。
2. **`bridge`**：`:18765/health` 回應、`notes_file` 落點、Word 捷徑存在性與近期錯誤日誌。
3. **`whisper`**：開會後 `transcript_source` 是否切至本地 ASR，以及是否維持在預期主模型而非降級。
4. **`runner`**：`:18767/status` 是否為 `in_call`、有無 `blocked_by_dialog`、Observer 與字幕狀態。
5. **`slides`**：有簡報者時是否久無新截圖，以及會後筆記是否實際引用已存截圖。
6. **`notes`**：開會後筆記是否建立與持續更新，會後是否有 `.md` 落盤。
7. **`word`**：會中自動 `export_word` 是否失敗，以及會後是否完成改名 `.docx`。
8. **`line`**（啟用 LINE 時）：會後逾 SLA 是否仍缺 `line_sent.txt`、耗時超標或 `line_send.log` 報錯。
9. **隊友額度**：以 `openbot.list_agents` 與 `openbot.read_agent` 檢查同群組隊友狀態。

---

## 三、維護者處理與換模原則

- **視覺抽查不依賴程式狀態**：`phase=in_meeting` 時就算 `problems` 為空，維護者仍須實看最新 `slides/*.jpg` 與 `會議筆記.md` 尾端。
- **會後補傳不乾等隊友**：若啟用 LINE 且超時未送，直接以 `send_meeting_word_line.py --source maintainer` 補傳（共用防重鎖）；屬 LINE 工具故障即通報 `line_core_controller` 並同步通知 `line_sender`。
- **模型輪替規則**：只能從 `manifest.yaml#strong_model_pool` 選擇另一家供應商的同等強模型，**禁止降級至較弱或免費模型**；透過 `openbot.update_profile` 更新後以 `read_agent` 複驗，並重派原本卡住的工作。
- **零雜訊回報**：無異常且無修復／補傳／換模時呼叫 `openbot.routine_no_update`；僅在實際處理動作或需要人類介入（登入過期、無法自動排除的視窗）時簡短回報。

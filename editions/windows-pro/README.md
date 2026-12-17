# 正式版｜Windows + GPU + OpenBot 多代理架構

> 狀態：`production`（基準日期：`2026-12-17`）  
> **唯一規格來源**：[manifest.yaml](manifest.yaml) ｜ **核心程式碼**：`src/`（24 支，已去敏參數化）  
> 返回 [總索引](../../README.md) ｜ 對照 [Raspberry Pi 4B 簡易版](../pi-lite/README.md)

---

## 章節導覽

| 文件 | 說明 |
| :--- | :--- |
| [架構決策紀錄 (ADR)](adr.md) | 實體 Edge、Qwen3-ASR 互斥、LINE 後端選型（預設 `line-re` vs 實驗性 `linejs`）、前置閘門與 HMAC 相容層的取捨理由 |
| [1. 會議生命週期](lifecycle.md) | `IDLE` → `STARTING` → `IN_MEETING` → `ENDING` 狀態機、三源融合、改名與交付流程 |
| [2. 代理、頭像與手動工作流](agents-and-avatars.md) | 側邊欄群組編制、三色 512×512 頭像產生與兩條手動應急 Workflow |
| [3. 四層維護與額度輪替](self-healing.md) | 看門狗、前置節流閘門、9 項自動健檢與強模型池輪替 |
| [4. LINE 控制方案](line-control.md) | `line-re`（預設，原生桌面）與 `linejs`（實驗性，輕量）比較、群組指令與 5 位白名單跨代理派工 |
| [5. 新電腦重建手順](rebuild.md) | 依 `manifest.yaml` 從 `src/` 與 `templates/` 重建的步驟與實測紀錄 |

---

## 系統全貌架構圖

本圖展示各元件資料流；實際通訊埠、計時參數、套件清單與代理鍵值皆定義於 [manifest.yaml](manifest.yaml)。

```mermaid
flowchart TB
  subgraph OS["Windows 本機服務層（src/google_meet_assistant/，WMI 脫離啟動）"]
    WDT["Windows 排程 GoogleMeetWatcher_Watchdog\nstart_watcher.ps1 -Ensure"] --> WATCH["meet_watcher.py\n多會議大廳狀態機 (Headless Edge)"]
    WATCH -->|人數達標| EDGE["meet_edge_runner.py :18767\n實體不靜音 Edge + meet_observer.js"]
    WATCH -->|人數達標| ASR["meet_whisper.py\nWASAPI Loopback -> Qwen3-ASR / faster-whisper"]
    WATCH -->|人數達標| BRIDGE["meet_bridge.py :18765\n三源融合 / JEV 判斷 / Webhook 簽章"]
    EDGE -->|字幕 / 簡報 / 人數| BRIDGE
    ASR -->|主逐字稿| BRIDGE
    LINEBE["LINE 後端（可選或停用）\n預設 line-re (poyen-tseng/line-re 鎖定 commit)\n或實驗性 linejs (@evex-dev/linejs)"] -->|群組指令| MLC["meet_line_controller.py\n受限 4 動作 JSON"]
    LINEBE -->|指定派工| ODP["LINE 派工通道\nline_openbot_dispatch/ 檔案佇列"]
  end

  subgraph OB["OpenBot 多代理層（群組：Google Meet 助理系統）"]
    GATE["前置閘門 meet_health_gate.cmd\nmeet_health_check.py --gate"] -->|wakeAgent=true| A1["maintainer\n巡檢 / 修程式 / 補傳 / 換強模型"]
    BRIDGE -->|meet.start / notes.tick\njev.trigger / meet.end| A2["assistant\n驗入會 / 寫筆記 / 聊天室回覆 / 改名"]
    A2 -->|meet.end 交棒| A4["line_sender\nsend_meeting_word_line.py"]
    A3["word_exporter\n手動模式備援轉 Word"]
    ODP -->|line.agent.request| A5["meet_line_controller\nline_dispatch_result.py 白名單派工"]
    A1 -.->|工具故障追修| A6["line_core_controller\n維護 line-re 或實驗性 linejs"]
    A4 -.->|工具故障追修| A6
    A5 -->|send_message| A1
    A5 -->|send_message| A2
  end

  subgraph OUT["輸出目標"]
    GD["Google Drive 同步目錄\n會議筆記.md + slides + .docx"]
    WORD["MeetNotesToWord.exe\n(src/word_exporter/MeetNotesToWord.cs)"]
    LINEGRP["授權 LINE 群組（若啟用 LINE）"]
  end

  A2 --> GD
  WATCH -->|export_word.ps1| WORD --> GD
  A4 -->|共用鎖與結束碼判讀| LINEBE --> LINEGRP
  WATCH -.->|保險絲補傳| LINEBE
  A1 -.->|超時接管補傳| LINEBE
```

> 服務清單與端點定義見 [manifest.yaml#services_and_ports](manifest.yaml)；24 支核心檔案對應目標見 [manifest.yaml#source_tree](manifest.yaml)。

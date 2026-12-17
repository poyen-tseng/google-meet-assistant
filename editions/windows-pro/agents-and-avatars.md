# 2. 代理編制、頭像圖示與手動工作流

> 返回 [正式版總覽](README.md) ｜ 完整代理／模型／Skill 定義：[manifest.yaml](manifest.yaml)  
> 排程原文：[templates/routines.yaml](templates/routines.yaml) ｜ 手動工作流原文：[templates/workflows.yaml](templates/workflows.yaml)

---

## 一、OpenBot 側邊欄群組與代理編制

在 OpenBot 建立側邊欄群組 `Google Meet 助理系統`（僅含以下 6 位代理；主機上其他個人例行或封存代理不屬本系統）。各代理主力模型、推理強度與備援順序統一由 [manifest.yaml#strong_model_pool](manifest.yaml) 與 [manifest.yaml#agents](manifest.yaml) 定義，不在此重複列出模型名稱。

| 預覽 | Agent Key 與顯示名稱 | 條件 | 職責與範本 |
| :---: | :--- | :--- | :--- |
| ![維護](assets/avatars/avatar_maint.svg) | `maintainer`<br>**Meet助理｜系統維護** | 必建 | 巡檢、修本機程式、會後 LINE 補傳兜底、隊友額度輪替<br>[maintainer.AGENTS.md](templates/agents/maintainer.AGENTS.md) |
| ![助手](assets/avatars/avatar_assistant.svg) | `assistant`<br>**Meet助理｜會議小助手** | 必建 | 截圖驗入會、分段圖文筆記、聊天室即時回覆、會後改名交棒<br>[assistant.AGENTS.md](templates/agents/assistant.AGENTS.md) |
| ![Word](assets/avatars/avatar_word.svg) | `word_exporter`<br>**Meet助理｜Word輸出** | 必建 | 手動模式定時轉 Word 備援（全自動模式由 Watcher 執行，排程預設停用）<br>[word-exporter.AGENTS.md](templates/agents/word-exporter.AGENTS.md) |
| ![LINE 傳送](assets/avatars/avatar_line_send.svg) | `line_sender`<br>**Meet助理｜LINE傳送** | 啟用 LINE | 會後單次呼叫 `send_meeting_word_line.py` 傳送改名後 `.docx`<br>[line-sender.AGENTS.md](templates/agents/line-sender.AGENTS.md) |
| ![LINE 控制](assets/avatars/avatar_line_control.svg) | `meet_line_controller`<br>**Meet助理｜LINE控制者** | 啟用 LINE | 維護 `meet_line_controller.py` 並處理 `line.agent.request` 白名單派工<br>[meet-line-controller.AGENTS.md](templates/agents/meet-line-controller.AGENTS.md) |
| ![Line控制者](assets/avatars/avatar_line_core.svg) | `line_core_controller`<br>**Line控制者** | 啟用 LINE | 維護本機選定的 LINE 後端（預設 `line-re`，實驗性 `linejs`）與故障排除<br>[line-core-controller.AGENTS.md](templates/agents/line-core-controller.AGENTS.md) |

> 若新電腦選擇 `line_backend = none`，只需建立前 3 位代理（`maintainer`、`assistant`、`word_exporter`）。

---

## 二、頭像圖示設計與一鍵產生

採三色系 512×512 PNG 區分角色群組：

- **深森林綠（`#166534`）**：會議核心與單向傳檔（`maintainer`、`assistant`、`word_exporter`、`line_sender`）
- **深皇室紫（`#6B307E`）**：群組雙向控制與派工入口（`meet_line_controller`）
- **LINE 品牌綠（`#06C755`）**：底層 LINE 工具維護者（`line_core_controller`，依 [bot-avatar-setup.md](templates/skills/bot-avatar-setup.md) 標準化）

執行儲存庫內建腳本 [templates/generate_meet_avatars.py](templates/generate_meet_avatars.py) 即可產生前 5 顆 PNG（詳細檔名與字標定義見 `manifest.yaml#agents[].avatar`）：

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python editions\windows-pro\templates\generate_meet_avatars.py --out .\generated_avatars
```

將產出的 PNG 複製到各代理工作目錄後，透過 `openbot.update_profile(agentId=..., avatarPath=...)` 套用。

---

## 三、兩條手動應急 Workflow

除 24/7 自動狀態機外，保留兩條手動觸發 Workflow（完整節點、條件與邊見 [templates/workflows.yaml](templates/workflows.yaml)）：

1. **`start_meet_assistant`（啟動 Meet 小助手）**：`maintainer` 啟動 Bridge／Whisper 並啟用 `word_exporter` 排程（嚴格輸出 `READY` 或 `FAILED:`）→ 條件分支 → `assistant` 驗證入會與字幕 → 通知。
2. **`stop_meet_assistant`（結束 Meet 小助手）**：`assistant` 補尾段筆記並離會 → `maintainer` 停排程、轉 Word、改名並停服 → `line_sender` 傳檔（啟用 LINE 時）→ 通知。

# 簡易版｜Raspberry Pi 4B 三層輕量架構

> **狀態**：`deployed_external_src`（已於 Raspberry Pi 4B 實機部署，但 Pi 端程式原始碼 `src/*.mjs`、`bin/flow.py` 尚未匯入本儲存庫；本目錄目前僅收錄架構藍圖與去敏設定範本）。  
> 唯一數值與套件清單：[manifest.yaml](manifest.yaml) ｜ 設定範本：[config.local.example.json](templates/config.local.example.json)  
> 返回 [總索引](../../README.md) ｜ 前往 [Windows 正式版](../windows-pro/README.md)

---

## 一、三層架構與有界輸入原則

本版本不靠增加代理數量，而是讓**每次 Webhook 交接都開新工作階段，且只帶有界輸入（當段字幕＋有字數上限的滾動摘要）**，避免長會議造成 LLM context 溢出；因此全系統僅需 2 位代理（`pi_note_taker`、`pi_line_commander`）。所有計時門檻、重試次數與套件清單以 [manifest.yaml](manifest.yaml) 為準。

```mermaid
flowchart LR
  subgraph L1["第一層｜Pi 常駐程式 (0 Token)"]
    M1["定期檢視大廳人數"] --> M2["虛擬靜音裝置入會"]
    M2 --> M3["鎖定繁體中文字幕"]
    M3 --> M4["定期切段與簡報截圖"]
    M4 --> M5["低於門檻自動離會"]
  end

  subgraph L2["第二層｜OpenBot Workflow"]
    W1["簽章 Webhook\nphase + 32-hex ticket"] --> W2{"phase = chunk?"}
    W2 -- 是 --> W3["pi_note_taker\nflow.py next / commit"]
    W2 -- 否 --> W4["pi_note_taker\n補尾段 + flow.py seal"]
    W4 --> W5{"ready = yes?"}
    W5 -- 是 --> W6["並行交付\nLINE 傳 DOCX + Drive 歸檔"]
    W5 -- 否 --> W7["通知使用者並停止交付"]
  end

  subgraph L3["第三層｜LINE 問答與控制 (@evex-dev/linejs)"]
    N1["授權群組 @Bot 或小助手"] --> N2["LINEJS HTTPS 常駐去重"]
    N2 --> N3["固定指令：程式直接處理\n狀態 / 加入 / 離開"]
    N2 --> N4["開放提問：line.message Webhook\n由 pi_line_commander 回覆原室"]
  end

  M4 -.-> W1
  M5 -.-> W1
```

---

## 二、第一層：Pi 會議常駐程式（`meet-pi-meet`）

1. **大廳探測與入會**：扣除助理後達人數門檻才入會，連續看到穩定通話畫面後才確認入會。
2. **虛擬靜音裝置（實測經驗）**：若直接封鎖瀏覽器音視訊裝置，Google Meet 會停在「系統仍在嘗試加入會議」；改設虛擬靜音麥克風與測試畫面攝影機，並在入會前確認兩者關閉，才能穩定入會且不外送音訊畫面。
3. **只讀繁中字幕**：每次入會與重連明確鎖定「華語（繁體）」並讀回驗證；無法確認時暫停收錄並於筆記標記缺漏。不錄音、不跑本地 ASR；截圖僅供補充簡報文字。
4. **保守離會**：預設會議低於門檻持續超過設定時間才離會；LINE 邀請的其他會議僅剩助理一人時離開；讀不到人數時不貿然離開，另設單場最長上限。

---

## 三、第二層：票號閘門與防重機制（`bin/flow.py`）

Pi 端 Webhook 只送 `phase`（`chunk` 或 `final`）與 `ticket`（32-hex），不夾帶字幕本文。檔案路徑與所有外部寫入皆由 `bin/flow.py` 控制：

- **`chunk` 分支**：`flow.py next` 取出當段字幕、截圖與滾動摘要 → `flow.py commit` 繳回更新後的滾動摘要與本段條列重點。
- **`final` 分支**：補齊尾段 → `flow.py seal` 呼叫 `bin/make-docx.mjs` 產出 Word 並驗檔 → `ready=yes` 時並行執行 `flow.py line`（單群單檔回讀驗證）與 `flow.py drive`（上傳 `.docx`/`.md` 並逐份回讀驗證）。
- **六項防護**：本機落盤事件佇列重送、程式端寫入完成標記、每場交付收據（不確定狀態禁止自動重送）、`demo` 模擬票隔離真實外部系統、`data/workflow/enabled` 單一路線開關、字幕與 LINE 訊息一律視為不可信資料。

---

## 四、第三層：LINE 控管（`@evex-dev/linejs`）

- 透過 [`evex-dev/linejs`](https://github.com/evex-dev/linejs) 常駐收訊並依訊息 ID 去重，免裝 LINE 桌面版、不讀記憶體。
- 固定指令（狀態、加入指定會議、離開）由程式直接處理（0 Token）；開放提問轉 `line.message` Webhook，每則開新工作階段並鎖定回覆原聊天室。
- 實測預設通道較不穩定，改用 **HTTPS 直連**後重啟可自動恢復登入；CLI（`@evex-dev/linejs-cli`）僅供首次登入與維護，操作前須停常駐服務。

---

## 五、重建、常用指令與已知限制

部署環境、套件與五道驗收標準見 [manifest.yaml](manifest.yaml)；重建前須先從 Pi 主機取得原始碼（尚未同步進本庫）。

```bash
bin/meetctl status                                   # 查看即時狀態
bin/meetctl watch-off && bin/meetctl watch-on        # 暫停／恢復大廳監看
bin/meetctl leave                                    # 立即離會
bin/meetctl rtc                                      # 檢視通話 RTC 連線
journalctl --user -u meet-pi-meet -n 100             # 檢視會議服務日誌
systemctl --user restart meet-pi-meet meet-pi-line   # 重啟常駐服務
```

### 已知限制（截至 2026-12-17）

- 人數與字幕語言依賴 Meet DOM，若遇改版或登入過期可能失準（採保守策略）。
- 繁體中文字幕不自動翻譯外語發言；本版本不支援會中即時回覆 Meet 聊天室。
- Workflow 已以模擬票驗證分段與定稿；Drive 歸檔與 LINE 會後傳檔仍待首場真實會議完整驗證。

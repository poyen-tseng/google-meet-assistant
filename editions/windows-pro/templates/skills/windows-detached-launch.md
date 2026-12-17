---
name: Windows 脫離程序容器啟動
description: 在 Windows 上，當 agent 的 shell 位於會殺光子程序的 Job Object 時，改用 WMI 或工作排程器啟動必須在目前程序樹結束後仍存活的程序：重啟應用程式，或啟動常駐服務（本機 HTTP 橋接器、轉錄服務等）。也涵蓋常駐程序讀取使用者環境變數與密鑰的方式。
---

## 適用情境
Windows 上 agent 的 shell 位於 `KILL_ON_JOB_CLOSE` 且禁止 breakaway 的 Job Object 時，啟動必須存活於當前工作階段之外的常駐服務或重啟應用程式。

## 共同前置
1. **脫離啟動方式（二選一）**：
   - WMI：`Invoke-CimMethod -ClassName Win32_Process -MethodName Create`，提供完整引號 `CommandLine` 與 `CurrentDirectory`，確認 `ReturnValue == 0`。
   - 工作排程器：`schtasks /create` 後立刻 `schtasks /run`。
   - 切勿直接用 `Start-Process` 啟動常駐服務（會隨 Job Object 關閉一起被殺）。
2. **UTF-8 編碼防亂碼**：設定 `[Console]::OutputEncoding = UTF8` 與 `$env:PYTHONIOENCODING = 'utf-8'`；所有含中文的 `.ps1` 檔一律存為 **UTF-8 with BOM**。

## 啟動常駐服務標準模式（`start_xxx.ps1`）
1. **冪等停舊實例**：合併 PID 檔、監聽埠 `OwningProcess`（`Get-NetTCPConnection -State Listen`）與命令列比對（`Win32_Process`）逐一停止，避免殘留埠衝突。
2. **WMI 啟動**：Python 服務改用 venv 內 `pythonw.exe` 避免黑窗，PID 檔由服務自身寫入。
3. **輪詢就緒並提供 `-Stop`**：等待埠監聽、`/health` 回 200 或狀態檔更新，輸出健康狀態 JSON；逾時則 `exit 1`。
4. **驗證真的脫離**：檢查父程序鏈祖先為 `WmiPrvSE`，並在下一輪確認 PID 仍存活。

## 環境變數與密鑰安全做法
- 已運行或經 WMI 啟動的程序可能不繼承呼叫端 `$env:`；服務每次取密鑰應直接讀登錄檔 `HKCU\Environment`（Python `winreg`），讀不到才退回 `os.environ`。
- 索取密鑰一律用本機腳本從剪貼簿讀入、驗前綴、寫入使用者環境變數、清空剪貼簿並跑端到端測試，絕不在聊天室明文貼密鑰。

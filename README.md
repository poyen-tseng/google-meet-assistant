# Google Meet 助理系統

[開啟系統介紹](https://poyen-tseng.github.io/google-meet-assistant/)

用流程圖了解 OpenBot 如何整理會議、從 LINE 接收指令，以及在代理之間交接工作。

介紹頁的「Raspberry Pi 4B 重建指南」記錄目前的三層架構，供日後重建：

1. **Pi 常駐程式**：每 30 秒看預設會議人數、自動入會、鎖定繁中字幕、每 3 分鐘切段截圖、少人時自動離會。不呼叫 AI。
2. **OpenBot Workflow**：每個分段或會後事件各跑一次獨立流程，完成分段摘要、定稿驗證、LINE 傳檔與 Google Drive 歸檔。
3. **LINE 問答**：LINEJS 常駐收訊，提問交給 LINE 代理回覆原聊天室。

本庫只放說明。程式、帳號、聊天室名單、會議內容與密鑰都留在部署主機，請勿提交。

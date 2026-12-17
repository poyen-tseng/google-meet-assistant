---
name: Bot 頭像設定
description: 為指定 bot 設定頭像：取得品牌標誌（本機安裝圖示、開源圖示集或品牌官方來源），標準化成 512×512 RGB PNG，存入該 agent 工作目錄的 avatars 資料夾，並誠實回報驗證範圍。
---

## 步驟
1. **釐清對象與版本**：確認目標 bot 名稱與品牌標誌版本。
2. **依序取得標誌來源**：
   - (a) 本機已安裝應用程式圖示（`dist`、`resources` 下 `icon-512.png`、`*.ico`、`*logo*`）。
   - (b) 開源圖示集（如 LobeHub 靜態 PNG：`https://unpkg.com/@lobehub/icons-static-png@latest/light/{name}-color.png`）。
   - (c) 品牌官方頁的 `og:image`、`apple-touch-icon` 或 `favicon`。
   - 同一來源失敗兩次即切換來源，不使用母公司通用標誌代替子產品標誌。
3. **安全檢查與標準化為 512×512 RGB PNG**：
   - 下載至空暫存目錄，用 `python -I` 與 PIL 驗證尺寸與透明通道；先等比例縮放置中於白底（若品牌圖本身有深色底則保留原底色）再轉 RGB 存檔。
4. **存檔與套用**：
   - 存入 `{agent_dir}/avatars/avatar_{ascii_name}.png`（檔名限小寫英文與底線，執行腳本前設 `PYTHONIOENCODING=utf-8`）。
   - 透過 OpenBot `update_profile` 或設定頁套用，並明確區分「檔案驗證」與「介面實看驗證」。

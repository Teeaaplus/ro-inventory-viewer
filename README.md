# RO 庫存檢視器（ro-inventory-viewer）

免裝第三方套件（純 Python 3 標準函式庫）的 `ro-idle.app` 多帳號背包與倉庫檢視工具。所有抓取皆為**純唯讀 `GET`**，帳密與庫存檔只留在本機電腦，絕不上傳任何外部伺服器。

## 快速上手（電腦版：網頁設定＋一鍵同步）

1. 下載並解壓本專案（需先安裝 Python 3，免 `pip install`）。
2. **Windows 雙擊 `start.bat`**（macOS 雙擊 `start.command`），會自動在本機 `127.0.0.1` 啟動並打開瀏覽器（預設先顯示 3 帳號／14 角色示範資料）。
3. 點右上角 **「⚙️ 帳號設定」** 填入自己的遊戲帳號與密碼 → 點 **「🔄 立即同步」** 即可全自動抓取並更新畫面。

## 替代方式（免裝 Python：瀏覽器書籤匯出）

直接雙擊 `dashboard.html` → 點 **「📌 安裝匯出書籤」** 拖曳到書籤列 → 到已登入的 `https://ro-idle.app/` 點一下即可匯出 JSON（免給密碼），再回到 `dashboard.html` 載入檢視（支援多檔合併）。

## 檔案結構

| 檔案 | 說明 |
|---|---|
| `start.bat` / `start.command` | Windows / macOS 雙擊一鍵啟動腳本 |
| `server.py` | 本機 `127.0.0.1` 網頁伺服器（含隨機 CSRF Token、停止同步端點、絕不回傳密碼） |
| `dashboard.html` | 庫存儀表板（支援精煉／插卡／裝備中標示、停止同步按鈕、中文職業對照、書籤安裝器） |
| `login.py` | 唯讀帳號登入介面（嚴格唯讀防線、stdin 傳密碼、cookie `0600`、每帳最多登入 1 次、HTTP 403/429／擋頁急停） |
| `sync_inventory.py` | 多帳號慢速唯讀抓取器（同帳 2.0～3.2 秒隨機節流、帳間 25～35 秒隨機等待、連續失敗熔斷、不覆蓋舊檔） |
| `ro-idle-exporter.user.js` | 選配：Tampermonkey 油猴一鍵匯出腳本（含精煉／插卡／中文職業對照與 403/429 急停） |
| `accounts.example.json` / `passwords.example.json` | 帳號與密碼範本（實際檔案已列入 `.gitignore`） |
| `item_names.json` / `sample_inventory.json` | 公開物品對照表與範例資料 |
| `test_viewer.py` | 單元與本機伺服器整合測試 |
| `LICENSE` | MIT 授權條款 |

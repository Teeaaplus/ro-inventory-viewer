# RO 庫存檢視器（ro-inventory-viewer）

免裝第三方套件（純 Python 3 標準函式庫）的 `ro-idle.app` 多帳號背包與倉庫檢視工具。所有抓取皆為**純唯讀 `GET`**，帳密與庫存檔只留在本機電腦，絕不上傳任何外部伺服器。

## 快速上手（電腦版：網頁設定＋一鍵同步）

1. 下載並解壓本專案（需先安裝 Python 3，免 `pip install`）。
2. **Windows 雙擊 `start.bat`**（macOS 雙擊 `start.command`），會自動在本機 `127.0.0.1` 啟動並打開瀏覽器（預設先顯示 3 帳號／14 角色示範資料）。
3. 點右上角 **「⚙️ 帳號設定」** 填入自己的遊戲帳號與密碼 → 點 **「🔄 立即同步」** 即可全自動抓取並更新畫面。

## 替代方式（免裝 Python：瀏覽器書籤匯出）

直接雙擊 `dashboard.html` → 點 **「📌 安裝匯出書籤」** 拖曳到書籤列 → 到已登入的 `https://ro-idle.app/` 點一下即可匯出 JSON（免給密碼），再回到 `dashboard.html` 載入檢視（支援多檔合併）。

## 檔案結構

```text
ro-inventory-viewer/
├── start.bat                    # Windows 雙擊啟動
├── start.command                # macOS 雙擊啟動
├── dashboard.html               # 庫存儀表板（8 套深／淺主題配色、免裝 Python 亦可雙擊開啟）
├── README.md
├── LICENSE                      # MIT 授權條款
├── src/                         # 核心程式
│   ├── server.py                # 本機 127.0.0.1 伺服器（隨機 CSRF Token、停止同步端點）
│   ├── login.py                 # 唯讀登入介面（stdin 傳密碼、cookie 0600、403/429 急停）
│   └── sync_inventory.py        # 慢速唯讀抓取器（2.0～3.2s 節流、帳間 25～35s、精煉／插卡）
├── data/                        # 公開對照表、範例資料與設定範本
│   ├── item_names.json
│   ├── sample_inventory.json
│   ├── accounts.example.json
│   └── passwords.example.json
├── extras/                      # 選配工具
│   └── ro-idle-exporter.user.js # Tampermonkey 油猴一鍵匯出腳本
└── tests/
    └── test_viewer.py           # 單元與本機伺服器整合測試
```

> 個人帳號設定檔（`accounts.json`、`passwords.json`）、登入狀態（`cookies/`）與同步結果（`inventory.json`）皆自動儲存在專案根目錄並已列入 `.gitignore`，絕不上傳至 Git。

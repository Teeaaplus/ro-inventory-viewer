# RO 庫存檢視器（ro-inventory-viewer）

免裝第三方套件（純 Python 3 標準函式庫；本機同步另使用 Windows 10+／macOS 內建的 `curl`）的 `ro-idle.app` 多帳號背包與倉庫檢視工具。所有抓取皆為**純唯讀 `GET`**，帳密與庫存檔只留在本機電腦，絕不上傳任何外部伺服器。

> [!IMPORTANT]
> ## 免責聲明（Disclaimer）
>
> - **非官方第三方工具**：本專案為玩家個人製作的開源輔助工具，與 `ro-idle.app` 及其開發團隊無任何從屬、合作或官方授權關係；後續亦將與遊戲作者協調使用許可，如遊戲官方或權利人要求調整或停止公開，將立即配合處理。
> - **使用風險自負**：使用本軟體（包含自動登入、API 讀取或瀏覽器腳本匯出）所產生之一切風險與後果——包含但不限於帳號異常、頻率限制、停權／封鎖、資料遺失或違反遊戲服務條款——**均由使用者自行評估並完全承擔**。
> - **無擔保條款**：本專案依 MIT 授權條款「現狀（AS IS）」免費提供，作者不對本軟體之可用性、正確性、安全性或適用性作任何明示或默示擔保，亦不對任何直接、間接或衍生損害負擔任何法律或賠償責任。
> - 使用本工具即表示你已閱讀、理解並同意上述所有條款；若不同意，請勿下載或執行本專案。

## 介面預覽（示範資料）

**總覽、卡片欄與跨帳號倉庫明細**

![RO 庫存檢視器總覽預覽](docs/preview-overview.jpg)

**各帳號角色清單與背包檢視**

![RO 庫存檢視器帳號與角色預覽](docs/preview-characters.jpg)

## 使用方式

### 方式一：免密碼瀏覽器匯出（推薦，不需儲存帳密）

1. 在瀏覽器安裝 Tampermonkey 後，前往 **[Greasy Fork 一鍵安裝油猴腳本](https://greasyfork.org/zh-TW/scripts/607910-ro-idle-%E5%BA%AB%E5%AD%98%E4%B8%80%E9%8D%B5%E5%8C%AF%E5%87%BA%E5%99%A8-%E5%94%AF%E8%AE%80)**（備用：[GitHub Raw 一鍵安裝](https://raw.githubusercontent.com/Teeaaplus/ro-inventory-viewer/main/extras/ro-idle-exporter.user.js)，或手動匯入 `extras/ro-idle-exporter.user.js`）。
2. 到已登入的 `https://ro-idle.app/` 點右下角「匯出庫存」下載 JSON（全程不需輸入密碼，直接使用現有登入狀態）。
3. 直接雙擊 `dashboard.html`，點右上角 **「載入庫存檔（可多選）」** 即可合併檢視多個帳號。

### 方式二：本機網頁一鍵同步（進階）

1. 下載並解壓本專案（需先安裝 Python 3，免 `pip install`）。
2. **Windows 雙擊 `start.bat`**（macOS 雙擊 `start.command`），會自動在本機 `127.0.0.1` 啟動並打開瀏覽器（預設先顯示 3 帳號／14 角色示範資料）。
3. 點右上角 **「帳號設定」** 填入遊戲帳號與密碼（Windows 會自動以系統 **DPAPI** 加密存於本機） → 點 **「立即同步」** 即可慢速唯讀抓取並更新畫面。
4. 同步兩次以上後，上方會自動出現 **「庫存變動」** 面板，可直接比對上次與本次的 Zeny 與物品增減；「倉庫總覽」亦支援 **含角色背包** 與 **精煉／已插卡／裝備中** 複合篩選。

## 檔案結構

```text
ro-inventory-viewer/
├── start.bat                    # Windows 雙擊啟動
├── start.command                # macOS 雙擊啟動
├── dashboard.html               # 庫存儀表板（8 套深／淺主題＋4 段字型縮放、免裝 Python 亦可雙擊開啟）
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

> 個人帳號設定檔（`accounts.json`、`passwords.json`）、登入狀態（`cookies/`）、同步快照（`inventory.json`、`inventory_prev.json`）與公開物品名稱快取（`item_names_cache.json`）皆自動儲存在專案根目錄並已列入 `.gitignore`，絕不上傳至 Git。

## 安全與使用提醒

- **本機密碼與 Cookie 儲存**：
  - **Windows**：`passwords.json` 內的密碼會透過 Windows 原生 **DPAPI（`CryptProtectData`）** 加密儲存，僅限同一台電腦與同一個 Windows 使用者帳號可解密（既有明文檔會在下次儲存時自動平滑升級為密文）。但需注意 **`cookies/ck_*` 登入憑證在 Windows 上為明文檔案**（POSIX `0600` 權限不適用 Windows）。
  - **macOS／Linux**：`accounts.json`、`passwords.json` 與 `cookies/` 建檔即設為 `0600`（僅目前使用者可讀）。
  - **分享資料夾提醒**：若要直接壓縮或複製整個專案資料夾給他人，請務必先移除 `accounts.json`、`passwords.json`、`cookies/`、`inventory.json` 與 `inventory_prev.json`；在公用電腦上建議改用免密碼的 `extras/ro-idle-exporter.user.js` 匯出模式。
- **DNS Rebinding 與 CSRF 防護**：本機伺服器僅監聽 `127.0.0.1`，所有請求都會檢查 `Host` 標頭，寫入／同步 `POST` 皆須驗證隨機 `X-CSRF-Token` 與 `Origin`；移除帳號時也會同步刪除對應的本機 cookie 檔。
- **服務條款提醒**：自動登入與資料抓取是否符合 `ro-idle.app` 的使用規範，請自行確認並審慎評估風險。

## 更新物品名稱資料庫（含自訂道具與裝備洞數）

同步時只要偵測到未知的數字編號，且本機快取不存在或距離上次更新已超過 **12 小時**，程式會自動免登入從 `ro-idle.app` 公開資料庫更新一次名稱表並補齊名稱；也可隨時手動更新：

```bash
python src/sync_inventory.py --update-items
```

## 常見問題與故障回報

- **`start.bat` 打開就閃退／找不到 Python**：請安裝 Python 3，安裝畫面記得勾選 **Add Python to PATH**，再重新雙擊 `start.bat`。
- **同步跳出 403／429 急停**：代表遊戲端回傳頻率限制或驗證擋頁，程式已自動停止且保留舊資料；請過一段時間再手動同步，或改用「方式一：免密碼瀏覽器匯出」。
- **更換電腦或 Windows 帳號後無法解密密碼**：DPAPI 密文僅限原電腦與原 Windows 使用者可解密，請在「帳號設定」重新儲存密碼即可。
- **如何安全回報問題**：點儀表板右上角 **「問題回報 ▾」**，會先顯示完整的去敏診斷資訊（已排除帳密、Cookie、帳號名稱／ID、角色名、物品明細與電腦路徑），確認內容無誤後再複製貼至 [GitHub Issues](https://github.com/Teeaaplus/ro-inventory-viewer/issues/new?template=bug_report.md)。請勿附上 `passwords.json`、`accounts.json` 或 `cookies/`。

## 執行測試

```bash
python tests/test_viewer.py
# 或使用標準 unittest：
python -m unittest discover -s tests -v
```

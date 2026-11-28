# RO 庫存檢視器（ro-inventory-viewer）

免裝 Python、免帳密、純瀏覽器離線運作的 `ro-idle.app` 多帳號倉庫與背包檢視工具。所有資料均由玩家於已登入的遊戲頁面**手動點擊唯讀匯出**，於本機 `dashboard.html` 離線整理，絕不上傳任何外部伺服器。

> [!IMPORTANT]
> ## 合規聲明與免責聲明（Compliance & Disclaimer）
>
> - **嚴守遊戲規範**：本專案僅提供**瀏覽器手動唯讀匯出腳本**與**純離線檢視頁**，不透過遊戲網頁以外的程式登入帳號，亦不包含任何自動化操作。
> - **匯出腳本兩項原則**：
>   1. **只讀取**：僅發送唯讀 `GET` 讀取目前瀏覽器已登入之倉庫與角色背包，不呼叫登入、不執行任何寫入或遊戲操作。
>   2. **僅玩家手動觸發**：只有在玩家親手點擊「匯出庫存」按鈕時才執行一次。
> - **非官方第三方工具與無擔保條款**：本專案為玩家個人製作的 MIT 開源工具，與 `ro-idle.app` 無任何從屬或官方授權關係，依「現狀（AS IS）」提供且不附任何擔保；使用本工具之所有風險與後果均由使用者自行評估並承擔。

## 介面預覽（示範資料）

**總覽、卡片欄與跨帳號倉庫明細**

![RO 庫存檢視器總覽預覽](docs/preview-overview.jpg)

**各帳號角色清單與背包檢視**

![RO 庫存檢視器帳號與角色預覽](docs/preview-characters.jpg)

## 快速上手（免裝 Python、免密碼）

1. 在瀏覽器安裝 Tampermonkey 後，前往 **[Greasy Fork 一鍵安裝油猴腳本](https://greasyfork.org/zh-TW/scripts/607910-ro-idle-%E5%BA%AB%E5%AD%98%E4%B8%80%E9%8D%B5%E5%8C%AF%E5%87%BA%E5%99%A8-%E5%94%AF%E8%AE%80)**（備用：[GitHub Raw 一鍵安裝](https://raw.githubusercontent.com/Teeaaplus/ro-inventory-viewer/main/extras/ro-idle-exporter.user.js)，或手動匯入 `extras/ro-idle-exporter.user.js`）。
2. 到已登入的 `https://ro-idle.app/` 點右下角 **「匯出庫存」**，將目前帳號的倉庫與角色背包下載成 JSON 檔案（若有多帳號，切換登入後各按一次即可）。
3. 開啟檢視器（兩種方式功能完全相同，資料皆僅留在瀏覽器本機、絕不上傳）：
   - **免下載直接開啟**：前往 **[線上檢視器（GitHub Pages）](https://teeaaplus.github.io/ro-inventory-viewer/)**。
   - **本機離線開啟**：到 **[最新版下載頁（Releases）](https://github.com/Teeaaplus/ro-inventory-viewer/releases/latest)** 下載 `Source code (zip)` 解壓後雙擊 **`dashboard.html`**。
4. 點右上角 **「載入庫存檔（可多選）」** 一次選取多個帳號的 JSON 檔，即可合併檢視（預設會先顯示 3 帳號／14 角色示範資料）。

## 主要功能

- **多帳號統一總覽**：整合跨帳號倉庫、角色背包、Zeny 總額與明細、卡片持有位置點擊展開。
- **裝備辨識與篩選**：區分精煉值、插卡與裝備中狀態，支援 **含角色背包** 與 **精煉 +1↑／已插卡／裝備中** 複合篩選。
- **多期歷史快照與庫存變動比對（純本機）**：每次載入庫存檔會自動於瀏覽器 `localStorage` 保留最近 **30 筆歷史快照**（附單筆刪除與全部清除），可在 **「庫存變動 ▾」** 自由選擇「跟上次比」、「跟昨天比」或「跟一週前比」，檢視 Zeny 與物品增減；自動排除新增／移除帳號避免虛假增減。
- **匯出 CSV 表格**：一鍵匯出含 UTF-8 BOM 的完整道具明細 `.csv`（含倉庫／角色背包、精煉、插卡、裝備中、數量），可直接用 Excel 或 Google Sheets 開啟記帳與定價，並內建試算表公式注入防護。
- **外觀客製化**：內建 8 套深／淺色主題、進階自訂配色與 4 段字型縮放，自動記憶於目前瀏覽器。
- **容錯匯入與安全防護**：匯入缺欄位或異常型態的 JSON 時自動容錯修復並回報；全畫面採用純 DOM `textContent` 防範 XSS；右上角 **「問題回報 ▾」** 可先親眼預覽去敏診斷資訊再自行複製。

## 檔案結構

```text
ro-inventory-viewer/
├── dashboard.html               # 純離線庫存儀表板（直接雙擊開啟，免裝 Python）
├── README.md
├── LICENSE                      # MIT 授權條款
├── data/                        # 內建公開道具對照表與示範資料
│   ├── item_names.json
│   └── sample_inventory.json
├── docs/                        # README 示範預覽圖
├── extras/
│   └── ro-idle-exporter.user.js # Tampermonkey 純手動唯讀匯出腳本
└── tests/
    └── test_viewer.py           # 單元、合規防線與前端核心邏輯測試
```

## 常見問題與故障回報

- **匯出按鈕沒出現在遊戲頁**：確認瀏覽器已啟用 Tampermonkey 且網址為 `https://ro-idle.app/*`，重新整理頁面即可。
- **匯出時跳出 HTTP 403／429**：代表遊戲端回傳頻率限制，腳本已立即停止；請稍候一段時間再手動點匯出。
- **歷史快照存在哪裡？會不會上傳？**：所有匯入資料與最近 30 筆歷史快照**只存在你目前瀏覽器的本機 `localStorage`**，絕不上傳任何伺服器；隨時可在「庫存變動」面板一鍵清除。
- **如何安全回報問題**：點儀表板右上角 **「問題回報 ▾」**，先親眼檢查預覽框內的去敏診斷資訊（不含任何帳號名稱、角色名、物品明細或電腦路徑），再複製貼至 [GitHub Issues](https://github.com/Teeaaplus/ro-inventory-viewer/issues/new?template=bug_report.md)。

## 執行測試

```bash
python -m unittest discover -s tests -v
```

# TW-Pro v6.9 主動式 ETF 每日持股自動更新設定指南

本指南說明如何把 **台股＋海外/美股主動式 ETF 每日持股進出追蹤**（`GitHub Actions` Python 爬蟲 → 靜態 JSON → `TW-Pro v6.9` 前端）部署到你的 GitHub Pages repo，實現每日盤後 100% 免費自動更新與歷史比對。

---

## 1. 需要上傳到 GitHub Pages repo 的檔案

請將以下檔案與資料夾結構放到你的 GitHub Pages repo 根目錄（可保留原本的 `index.html`，或將 `tw_pro_v6_9.html` 複製／改名為 `index.html` 作為首頁）：

```text
你的-repo/
├── tw_pro_v6_9.html                   # 主程式（亦可同時覆蓋為 index.html）
├── data/
│   └── aetf/
│       ├── latest.json                # 初始示範資料（首次 Actions 成功後自動覆蓋為真實資料）
│       └── index.json                 # 歷史日期索引
├── scripts/
│   ├── fetch_active_etfs.py           # 主動式 ETF 抓取與快照差分引擎
│   └── requirements.txt               # Python 套件清單
└── .github/
    └── workflows/
        └── update-active-etfs.yml     # GitHub Actions 排程設定
```

> **提示**：如果你直接用 GitHub Pages 打開 `tw_pro_v6_9.html`（同網域），前端會**自動讀取 `./data/aetf/latest.json`**，不需填任何額外網址！

---

## 2. 開啟 GitHub Actions 寫入權限（必做）

1. 進入你的 GitHub repository → 點上方 **Settings**
2. 左側選單 → **Actions** → **General**
3. 拉到最下方 **Workflow permissions**
4. 選擇 **Read and write permissions** → 按 **Save**

---

## 3. （選填）設定 FinMind API Token 作為優先資料源

預設爬蟲**完全免費免金鑰**（直接抓取 TWSE/TPEx OpenAPI 自動探索新掛牌 `00xxxA` 主動式 ETF 與收盤價，搭配 MoneyDJ 持股明細頁 `Basic0007a.xdjhtm` / `Basic0007.xdjhtm`）。

如果你未來升級為 FinMind **Sponsor** 方案，可以加上 Secret 讓爬蟲優先使用 `TaiwanStockActiveETFHolding`：
1. Repo → **Settings** → **Secrets and variables** → **Actions**
2. **New repository secret** → Name 填 `FINMIND_TOKEN`，Value 貼上你的 Token。

---

## 4. 手動觸發第一次抓取與自動排程時間

1. 進入 Repo → **Actions** 分頁 → 左側點 **Update Active ETF Holdings**
2. 點右側 **Run workflow** → **Run workflow** 手動執行一次
   - 第一次執行會建立基準日快照 `data/aetf/snapshots/YYYY-MM-DD.json`。
   - **從第二個交易日起**，就能自動比對連續兩個交易日（T 日 vs T-1 日），完整顯示：
     - 新建倉 / 加碼 / 減碼 / 清倉 / 持平
     - 張數（台股）或 股數（海外/美股）異動量
     - 持股數增減比例（%）與權重日變動（Δ%）
     - 估算進出金額（億 TWD）與跨 ETF 共識（共同買進 / 共同賣出 / 意見相反）
3. 自動排程已設定為每個交易日（週一至週五）：
   - **台灣時間 19:30**（`cron: '30 11 * * 1-5'`）
   - **台灣時間 21:30**（`cron: '30 13 * * 1-5'`，補抓較晚更新的投信）

---

## 5. 本機測試與前端備援功能

- **本機單元測試**（驗證解析器、差分計算與防重複日保護）：
  ```bash
  python scripts/fetch_active_etfs.py --self-test
  ```
- **前端手動匯入備援**：若在離線模式、APK 或想臨時匯入其他日期的 JSON，可在 `TW-Pro v6.9` 主動ETF分頁點 **「📥 匯入」**，選擇或貼上 JSON 即可立即檢視（儲存在本機瀏覽器 `localStorage`）。
- **指定遠端 JSON 網址**：若 `tw_pro_v6_9.html` 與 `data/aetf/` 不同網域，請在 **「🔑 設定」** 的 **「🏦 主動ETF JSON 網址」** 填入你的 GitHub Pages `latest.json` 完整網址。

---

## 6. 已內建追蹤的主動式 ETF（並支援自動探索新增 `00xxxA`）

- **台股主動式 ETF（12 檔，單位：張）**：`00980A`、`00981A`、`00982A`、`00984A`、`00985A`、`00987A`、`00991A`、`00992A`、`00400A`、`00401A`、`00403A`、`00406A`
- **海外 / 美股主動式 ETF（5 檔，單位：股）**：`00983A`、`00986A`、`00988A`、`00989A`、`00990A`

若日後台灣新掛牌其他股票型主動式 ETF（符合 `00xxxA`），爬蟲會在每次執行時透過 TWSE / TPEx OpenAPI 自動發現並納入追蹤。

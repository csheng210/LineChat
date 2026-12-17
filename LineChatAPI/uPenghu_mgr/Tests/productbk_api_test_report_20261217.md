# productbk_api.py 測試報告

- 測試日期:2026-12-17(台北)
- 測試機器:192.168.1.99(本機)
- 測試對象:`LineChatAPI/uPenghu_mgr/api_clients/productbk_api.py`
- Token 來源:`LineChatAPI/.env` 的 `MGR_TOKEN`(PenghuLookAccessToken JWT,exp=2028-01,用戶:飛樂米)
- 端點:`http://mgr125.u-penghu.tw/mgr/freeproductquery`(POST,Cookie 驗證)
- 執行環境:`LineChatAPI/.venv`(Python 3.12),設 `PYTHONIOENCODING=utf-8`

## 測試方法

```powershell
cd C:\Users\Administrator\Documents\LineChat\LineChatAPI
$env:PYTHONIOENCODING='utf-8'
[Console]::OutputEncoding=[Text.Encoding]::UTF8

# 1) 診斷:只看狀態碼 / 是否含 product_calendar 資料
.\.venv\Scripts\python.exe -m uPenghu_mgr.api_clients.productbk_api --probe

# 2) 三家公司空房查詢(預設 dtStart = 今天)
.\.venv\Scripts\python.exe -m uPenghu_mgr.api_clients.productbk_api --cpid 1
.\.venv\Scripts\python.exe -m uPenghu_mgr.api_clients.productbk_api --cpid 2
.\.venv\Scripts\python.exe -m uPenghu_mgr.api_clients.productbk_api --cpid 105

# 3) 指定日期 + JSON 輸出
.\.venv\Scripts\python.exe -m uPenghu_mgr.api_clients.productbk_api --cpid 1 --dtstart 2026-12-19
.\.venv\Scripts\python.exe -m uPenghu_mgr.api_clients.productbk_api --cpid 1 --dtstart 2026-12-19 --json
```

## 測試結果

### 1. Probe(TOKEN 有效性)

```json
{
  "status": 200,
  "final_url": "http://mgr125.u-penghu.tw/mgr/freeproductquery?pdtypeid=1&inner=1&cpid=1&dtStart=2026-12-17",
  "content_type": "text/html; charset=utf-8",
  "has_product_calendar": true,
  "www_authenticate": null
}
```

HTTP 200、未被導向登入頁、頁面含 `product_calendar` 資料 → **新 MGR_TOKEN 有效**。

### 2. 三家公司空房查詢(dtStart=2026-12-17,exit code 皆為 0)

| cpid | 公司 | 房型數 | 尚有空房 | 可訂總數 | 候補 |
|------|------|--------|----------|----------|------|
| 1 | 藍海風晴 | 42 | 42 | 42 | 0 |
| 2 | 藍海天晴 | 63 | 62 | 62 | 1 |
| 105 | 飛樂米 | 119 | 119 | 119 | 0 |

輸出範例(cpid=1):

```text
公司: 藍海風晴  (房型 42 種)
  - 馬公海景四人房 | 2026-12-17 | 可訂 1/1 候補 0 | 2500 元(淡季) [可訂]
  - 七美海景四人房 | 2026-12-17 | 可訂 1/1 候補 0 | 2500 元(淡季) [可訂]
  ...
合計: 房型 42 種, 尚有空房 42 種, 可訂總數 42, 候補 0
```

### 3. 指定日期(dtstart=2026-12-19)與 --json

```text
公司: 藍海風晴  (房型 42 種)
  - 馬公海景四人房 | 2026-12-19 | 可訂 1/1 候補 0 | 2500 元(淡季) [可訂]
  - 七美海景四人房 | 2026-12-19 | 可訂 1/1 候補 0 | 2500 元(淡季) [可訂]
  - 吉貝四人房 | 2026-12-19 | 可訂 1/1 候補 0 | 2500 元(淡季) [可訂]
  ...
```

`--json` 輸出結構完整,每筆含:`CPID / CPName / PDID / PDName / Date / PriceNet / PriceName /
PdCount / NowPdCount / NowQueueCount / subProduct(加床) / extProduct(休息房)` 等欄位,
可正常被 `json.loads` / `ConvertFrom-Json` 解析。

## 結論

**productbk_api.py 搭配新 MGR_TOKEN 可正常運作**:probe、三家 cpid 查詢、指定日期、JSON
輸出全部通過,無 401 / 登入導向 / 解析錯誤。

## 備註

1. PowerShell 主控台預設編碼非 UTF-8,直接跑會顯示亂碼;設 `$env:PYTHONIOENCODING='utf-8'`
   與 `[Console]::OutputEncoding=[Text.Encoding]::UTF8` 即正常(程式本身輸出沒問題)。
2. 目前请求走公網 `mgr125.u-penghu.tw`(解析到 114.33.35.230,經路由器繞回 IIS 192.168.1.81)。
   若要改區網直連,可在 `.env` 設
   `MGR_FREEROOM_URL=http://192.168.1.81/mgr/freeproductquery` 搭配 hosts / 內部 DNS,
   模組已支援此環境變數,無需改程式碼。
3. cpid=2 在 2026-12-17 有 1 筆候補(NowQueueCount=1),屬正常資料,非錯誤。

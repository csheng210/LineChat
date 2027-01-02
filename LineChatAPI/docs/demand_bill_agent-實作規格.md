# demand_bill_agent.py 實作規格(第 8 類消費明細確定性 Agent)

> 狀態:已實作並接線(2026-12-31)。程式:`uPenghu_mgr/agents/demand_bill_agent.py`;測試:`uPenghu_mgr/Tests/test_demand_bill_agent.py`(25 例)。
> 定位:LINE 聊天第 8 類「訂單查詢與訂單變更與訂單取消」的消費明細查詢。
> **無 LLM**:路由、候選選單、明細全部確定性;金額定稿,模型不重算不改寫。

## 1. 位置與外殼

| 項目 | 位置 |
|---|---|
| Agent 本體 | `LineChatAPI/uPenghu_mgr/agents/demand_bill_agent.py` |
| 明細計算 | `uPenghu_mgr/api_clients/demand_billing_api.py`(與網頁面板同口徑) |
| 需求單反查 | `uPenghu_mgr/lib/demand_link_lib.py`(mgr `/demand/listlineuserid`) |
| userId 解析 | `Line-Data\line_user_map\line_user_map.json`(民宿+顯示名) |
| HTTP 端點 | `POST /api/demand-bill/ask`(main.py,`DemandBillAskRequest`) |
| 測試 | `uPenghu_mgr/Tests/test_demand_bill_agent.py`(離線,25 例) |

注意:CLI 與測試一律用 `LineChatAPI\.venv\Scripts\python.exe`。

CLI:

```
.venv\Scripts\python.exe -m uPenghu_mgr.agents.demand_bill_agent \
    --line-user-id U6bc... --question "給我消費明細" [--chat-text "..."] [--show-state]
```

## 2. 路由(_route,question 關鍵字,確定性)

| 條件 | route | 說明 |
|---|---|---|
| 取消/退款/退訂/退費/退刷/改日期/改期/換日期/改房型/換房型/換房/發票/收據/颱風/延期 | manual | **優先**,即使帶單號也轉人工(取消單慎重) |
| `#52726` / `需求單|訂單|明細 52726` | dmid | 直接用該單出明細 |
| 其他(預設) | bill | 明細流程 |

## 3. 明細流程(bill)

1. 無 line_user_id → **notfound**。
2. `resolve_demands(uid)`:
   - uid 含 `:` → 複合值直接用;
   - 否則 line_user_map 查 hotelname → `demand_link_lib._hotel_variants` 組「民宿:userId」→ mgr `/demand/listlineuserid` 反查(變體逐一嘗試,精確比對)。
   - map 未命中 → 試 `_DEFAULT_HOTELS`(藍海天晴/藍海風晴/飛樂米 各變體)。
   - 抓取例外 → **error**。
3. **日期前置比對**(問句含 `M/D-M/D`、`M月D日到M月D日` 或單一日期時):`_q_date_span` 抽日期 + `_pick_date_match` 與需求單列比對(重疊即命中; 年份未明示時先試今年、再試列上出現過的年)。命中取消/作廢單 → 直接告知該單狀態(state=bill 定稿);無命中 → 降級 `pick_candidate` 最近一筆, 回覆開頭加「找不到 M/D~M/D 的訂單, 改列最近的一筆:」。`#編號` 明確指定時永遠優先於日期。
4. 候選選單 `pick_candidate`:
   - 有效日期 = start 符合 `YYYY-MM-DD` 且年≠0001;
   - **未來**(start >= 今天)取最近一筆,同日取 dmid 較大;
   - 無未來 → 最近一筆**過去**住宿(開頭標「您已入住的訂單」);
   - 全部零日期 → dmid 最大;
   - 入選單為取消/作廢/移除/刪除狀態 → **manual**(固定文字)。
5. 明細:`demand_billing_api.build_billing_summary(dmid)` + `format_report`(例外 → error)。
6. 組合回覆:開場intro + 明細 + `_others_note`(空行 + `----` 區隔 + 「其他訂單:」標題,其他有效未來單逐行 `#dmid (起~訖)`,取 start 最近前 3 筆,超過加「…還有 N 筆」,末行「如需其他筆的明細,請告知訂單編號(#編號)或入住日期。」)。

## 4. State 與固定文字

| state | 情境 | 文字 |
|---|---|---|
| bill | 正常出明細 | intro + 明細 + 其他單提示 |
| manual | 取消/退款/修改 或 選到取消單 | 「取消/退款/修改訂單這部分需要由店員親自為您處理~ 已通知店員,會盡快與您聯絡喔~ 謝謝」 |
| notfound | 無 uid / 查無需求單 | 「抱歉,查詢不到訂單,無法取得消費明細。若已訂房,請提供入住日期與旅客大名,或由管理者協助查詢。」 |
| error | API 例外 | 「系統暫時查詢不到訂單資料,請稍後再試;造成不便,敬請見諒。」 |

intro 三種:未來單(預設)/「您已入住的訂單,消費明細如下:」/「您的需求單消費明細如下:」(全零日期)。

## 5. API 介面

```python
run_detail(line_user_id="", *, question="", chat_text="") -> {"state","reply","route","dmid"}
run(line_user_id="", *, question="", chat_text="") -> str   # reply 文字
```

**注意:第一個位置參數是 line_user_id**(呼叫端曾踩過 question 誤塞 positional 的雷)。

HTTP:`POST /api/demand-bill/ask`,body `DemandBillAskRequest{prompt(必填), question, chat_text, line_user_id}` → `{"report","state","route","dmid"}`。

## 6. LINE 聊天接線

1. **分類**:`maps.json` 第 8 類 → `demand_bill_agent`(agents.json 註冊 URL)。
2. **第一回**:`chat_vllm_suggest.py` `is_structured` 含 `demand_bill`,structured 分支帶 `chat_text`+`question`+`line_user_id` 呼叫 agent;`line_user_id` 未給時由聊天檔(民宿+顯示名)查 line_user_map 解析(需 `CHAT_HISTORY_DIR` 環境變數)。
3. **第二回直通**:`message_recevied_handler._demand_bill_override` — refs 中 `agent_state=="bill"` 時,reply 直接用 agent 數字定稿(跳過 vLLM 改寫);manual/notfound/error 仍交 vLLM 潤飾。呼叫時序在 `_booking_success_override` 之後。
4. **開關**:只看「AI 自動回覆」(`Line-Data\debug_send_only.json` sendOnlySpecialUser)。

## 7. 實測紀錄(2026-12-31,陳建聖b)

| 輸入 | 結果 |
|---|---|
| 「給我消費明細」 | bill #52726(陳小鈞 2027-06-05~06-08,住宿 8240 + 續住優惠 3×-300 = 7340, 應收合計口徑 ✓; mgr PayTotal 租車不乘天數、不採用) |
| 「我想取消訂房」 | manual |
| uid="" | notfound |
| 「明細 #52727」 | dmid route → #52727(7460)✓ |
| chat_vllm_suggest 串接(cat 8) | agent ref 363 chars,vLLM 正確轉錄明細 ✓ |

已知資料面quirk:#52727 續住優惠顯示「1 x -300」對 2 晚,屬 mgr ConfirmCount 資料quirk,agent 與面板同口徑轉錄,非 agent bug。

## 8. 往後可精煉

- 模式二(單人分攤:大人/小孩/baby 價格)規則已記錄,待歲數資料完善再實作。
- 分攤規則:大人 12 歲以上;小孩 3~12 未滿;婴儿未滿 3 歲;住宿不足 6 歲不佔床不算房費;行程按產品大人/小孩/婴儿價;租車/接送大人均攤。

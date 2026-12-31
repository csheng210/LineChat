// api.js - 前端唯一的後端呼叫封裝。
//   讀(/api, Python LineChatAPI) 與 動作(/actions, Node LineChatActions)。
//   送訊息已移出前端(不再用 Vite dev plugin), 改經 Vite proxy /actions/* 轉到獨立服務。
const ACTIONS = '/actions'

// 輪詢非同步分析任務(POST 回 jobId -> GET /analysis-job 輪詢)。
//   每次輪詢都是短請求, 避免外部網域 NAT 切斷 20~60 秒的長連線。
async function pollAnalysisJob(jobId, { intervalMs = 1500, maxMs = 360000 } = {}) {
  const start = Date.now()
  while (Date.now() - start < maxMs) {
    await new Promise((r) => setTimeout(r, intervalMs))
    const res = await fetch(ACTIONS + '/analysis-job?id=' + encodeURIComponent(jobId))
    const data = await res.json().catch(() => ({}))
    if (data.done) return { httpStatus: res.status, data }
  }
  return { httpStatus: 0, data: { done: true, ok: false, error: '分析逾時（等待超過 360 秒）' } }
}

export async function sendChatMessage({ account, person, message }) {
  const res = await fetch(ACTIONS + '/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ account, person, message }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: !!(res.ok && data.ok), error: data.error }
}

// 把一則剛傳送的訊息附加進 chat_history JSON(讀端 Python LineChatAPI)。
export async function appendChatMessage(fileId, message) {
  try {
    const res = await fetch('/api/chats/' + encodeURIComponent(fileId) + '/append', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(message),
    })
    const data = await res.json().catch(() => ({}))
    return { httpStatus: res.status, ok: !!(res.ok && data.ok), error: data.error || data.detail }
  } catch (err) {
    return { httpStatus: 0, ok: false, error: err.message }
  }
}

// 對某個聊天紀錄执行分析（往後端 LineChatActions POST /analyze，內部跑 chat_vllm_anlaysis.py）。
//   range = { startIndex, endIndex } 時只分析該段聊天紀錄（含起訖兩則）。
export async function analyzeChat(chatFile, range) {
  try {
    const res = await fetch(ACTIONS + '/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chatFile,
        startIndex: range?.startIndex,
        endIndex: range?.endIndex,
      }),
    })
    const start = await res.json().catch(() => ({}))
    if (!res.ok || !start.started) {
      return { httpStatus: res.status, ok: false, result: null, error: start.error || ('啟動分析失敗 (HTTP ' + res.status + ')') }
    }
    const { httpStatus, data } = await pollAnalysisJob(start.jobId)
    return { httpStatus, ok: !!(data.ok && data.done), result: data.result, error: data.error }
  } catch (err) {
    return { httpStatus: 0, ok: false, error: err.message }
  }
}

// 依分析結果(狀態說明 + 問題分類與分數)取得建議回覆(後端 POST /suggest)。
//   payload: { chatFile, startIndex?, endIndex?, finalStatus, pendingQuestion, summary, classification }
export async function suggestReply(payload) {
  try {
    const res = await fetch(ACTIONS + '/suggest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const data = await res.json().catch(() => ({}))
    return { httpStatus: res.status, ok: !!(res.ok && data.ok), result: data.result, error: data.error }
  } catch (err) {
    return { httpStatus: 0, ok: false, error: err.message }
  }
}

// 一次跑完「分析 + 建議回覆」(後端 POST /analyze-suggest)。
//   回傳 result = { analysis, suggest }; analysis 供分析 Tab, suggest 供建議回覆 Tab。
export async function analyzeAndSuggest(chatFile, range) {
  try {
    const res = await fetch(ACTIONS + '/analyze-suggest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chatFile,
        startIndex: range?.startIndex,
        endIndex: range?.endIndex,
      }),
    })
    const start = await res.json().catch(() => ({}))
    if (!res.ok || !start.started) {
      return { httpStatus: res.status, ok: false, result: null, analysis: null, error: start.error || ('啟動分析＋推論失敗 (HTTP ' + res.status + ')') }
    }
    const { httpStatus, data } = await pollAnalysisJob(start.jobId)
    return {
      httpStatus,
      ok: !!(data.ok && data.done),
      result: data.result,
      analysis: data.analysis,
      error: data.error,
    }
  } catch (err) {
    return { httpStatus: 0, ok: false, error: err.message }
  }
}

export async function getActionsStatus() {
  try {
    const res = await fetch(ACTIONS + '/status')
    return res.ok ? await res.json() : null
  } catch {
    return null
  }
}

// 同步聊天紀錄(長任務): 啟動後回 202, 由 getSyncStatus 輪詢進度。
export async function startSync({ days, includeUnread, onlyUnread, autoWindow } = {}) {
  const res = await fetch(ACTIONS + '/sync', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ days, includeUnread, onlyUnread, autoWindow }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: !!(res.ok && (data.ok || data.started)), started: !!data.started, error: data.error }
}

export async function getSyncStatus() {
  try {
    const res = await fetch(ACTIONS + '/sync/status')
    return res.ok ? await res.json() : null
  } catch {
    return null
  }
}

// 取得 chat_history 中最近有訊息的日期與時間(供同步按鈕旁顯示)。
// 讀取某聊天紀錄對應的「分析＋推論」(後端 GET /analysis, 來源 chat_vllm_suggest)。
//   found=true 時 result = { savedAt, chatFile, analysis, suggest }。
export async function getAnalysis(chatFile) {
  try {
    const res = await fetch(ACTIONS + '/analysis?chatFile=' + encodeURIComponent(chatFile))
    const data = await res.json().catch(() => ({}))
    return { httpStatus: res.status, ok: !!(res.ok && data.ok), found: !!data.found, result: data.result, history: data.history, chatFile: data.chatFile, savedAt: data.savedAt, error: data.error }
  } catch (err) {
    return { httpStatus: 0, ok: false, found: false, error: err.message }
  }
}

export async function getLatest() {
  try {
    const res = await fetch(ACTIONS + '/latest')
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}


// 經 Kafka 觸發同步: 發布一則 events-line-sync(後端 /api/sync/trigger, 由 LineChatEventHandle 消費觸發)。
export async function triggerSyncKafka({ days, includeUnread, onlyUnread, autoWindow } = {}) {
  try {
    const res = await fetch('/api/sync/trigger', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ days, includeUnread, onlyUnread, autoWindow }),
    })
    const data = await res.json().catch(() => ({}))
    return { httpStatus: res.status, ok: !!(res.ok && data.ok), topic: data.topic, requestedAt: data.requestedAt, error: data.error }
  } catch (err) {
    return { httpStatus: 0, ok: false, error: err.message }
  }
}

// 讀取最後一次同步完成(topic events-line-synced): { ok, found, receivedAt, message }。
export async function getSyncedLatest() {
  try {
    const res = await fetch('/api/sync/latest')
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

// AI 自動回覆開關(寫 Line-Data/debug_send_only.json, LineChatEventHandle 每輪重讀):
//   sendOnlySpecialUser=false -> AI 直回所有客人; true -> AI 只直回 userId(管理者自己回其他客人)。
export async function getReplyMode() {
  try {
    const res = await fetch('/api/debug/reply-mode')
    return res.ok ? await res.json() : null
  } catch {
    return null
  }
}

// 聊天紀錄 -> 相關 mgr 需求單 (C2): 後端由 line_user_map 解析 userId,
// 再以「民宿:userId」複合值查 mgr /demand/listlineuserid。
export async function getChatDemands(chatFile) {
  const res = await fetch('/api/chats/' + encodeURIComponent(chatFile) + '/demands')
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

export async function setReplyMode(sendOnlySpecialUser) {
  try {
    const res = await fetch('/api/debug/reply-mode', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sendOnlySpecialUser }),
    })
    const data = await res.json().catch(() => ({}))
    return { ok: res.ok, state: data }
  } catch (err) {
    return { ok: false, error: err.message }
  }
}


// 需求單消費明細 (C2+): 後端由 svc125 ProductBK + PayFlow 組確定性報告。
export async function getDemandBilling(dmid) {
  const res = await fetch('/api/demands/' + encodeURIComponent(dmid) + '/billing')
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

// Manual send: push billing report to the demand's LineUserId (drawer / chat menu).
// text 有帶 -> 推該文字 (編輯過); 空 -> 後端自動組稿。
export async function sendDemandBilling(dmid, text) {
  const res = await fetch('/api/demands/' + encodeURIComponent(dmid) + '/send-billing', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text: text || '' }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

// 組稿預覽 (不推): 明細訊息 + gate 狀態, 供編輯後再送
export async function getBillingPreview(dmid) {
  const res = await fetch('/api/demands/' + encodeURIComponent(dmid) + '/billing-preview')
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

// 手動連結 (D): 關鍵字搜尋需求單 / 預覽 / 寫入複合值
export async function searchDemands(keyword) {
  const res = await fetch('/api/demands/search?q=' + encodeURIComponent(keyword || ''))
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

export async function previewDemand(dmid, contact) {
  const res = await fetch('/api/demands/' + encodeURIComponent(dmid) + '/preview?contact='
    + encodeURIComponent(contact || ''))
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

export async function linkDemand(chatFile, dmid) {
  const res = await fetch('/api/chats/' + encodeURIComponent(chatFile) + '/link-demand', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ dmid }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

// Sidebar badges: batch link status per chat file (backend caches 10 min)
export async function getLinkStatus(files) {
  const res = await fetch('/api/chats/link-status', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ files: files || [] }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

// Sidebar check-in filter: startin demands of a date -> matched chat files + unmatched
export async function getCheckinFilter(qDate) {
  const res = await fetch('/api/chats/checkin?qDate=' + encodeURIComponent(qDate || ''))
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

// ---- 工作排程設定頁 (Windows Task Scheduler 四支任務) ----
export async function getSchedules() {
  const res = await fetch('/api/schedules')
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

export async function toggleSchedule(name, enabled) {
  const res = await fetch('/api/schedules/' + encodeURIComponent(name) + '/toggle', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

export async function setScheduleTime(name, value) {
  const res = await fetch('/api/schedules/' + encodeURIComponent(name) + '/time', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

// ---- 設定頁: 聊天頁設定 (settings.json) + 行前通知 gate ----
export async function getSettings() {
  try {
    const res = await fetch('/api/settings')
    return res.ok ? await res.json() : null
  } catch {
    return null
  }
}

export async function saveSettings(patch) {
  const res = await fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch || {}),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

export async function getPretripGate() {
  try {
    const res = await fetch('/api/pretrip/gate')
    return res.ok ? await res.json() : null
  } catch {
    return null
  }
}

export async function savePretripGate(g) {
  const res = await fetch('/api/pretrip/gate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      enabled: !!(g && g.enabled),
      allow_all: !!(g && g.allow_all),
      allow: (g && g.allow) || [],
    }),
  })
  const data = await res.json().catch(() => ({}))
  return { httpStatus: res.status, ok: res.ok, ...data }
}

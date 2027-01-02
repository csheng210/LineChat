import { useEffect, useRef, useState } from 'react'
import './App.css'
import { analyzeAndSuggest, analyzeChat, appendChatMessage, getAnalysis, getReplyMode, getChatDemands, getCheckinFilter, getDemandBilling, getSettings, sendDemandBilling, searchDemands, previewDemand, linkDemand, getLinkStatus, sendChatMessage, setReplyMode, triggerSyncKafka, getSyncedLatest, suggestReply, getLatest } from './api.js'
import SchedulesPage from './SchedulesPage'
import ChatItemMenu, { SendBillingModal } from './ChatItemMenu'
import SettingsPage from './SettingsPage'

const MOBILE_MQ = '(max-width: 860px)' // <= 此寬度走行動版: 左右面板改為 overlay
const isMobileViewport = () =>
  typeof window !== 'undefined' && window.matchMedia(MOBILE_MQ).matches

const PAGE_SIZE = 50
// 「同步聊天紀錄」可選範圍: autoWindow=true=從上次同步(增量高水位); false=固定回看 days 天。
const SYNC_RANGE_OPTIONS = [
  { value: 'last', label: '從上次同步', autoWindow: true, days: 2 },
  { value: '1', label: '1天', autoWindow: false, days: 1 },
  { value: '2', label: '2天', autoWindow: false, days: 2 },
  { value: '3', label: '3天', autoWindow: false, days: 3 },
  { value: '7', label: '一週', autoWindow: false, days: 7 },
  { value: '30', label: '一個月', autoWindow: false, days: 30 },
  { value: '60', label: '二個月', autoWindow: false, days: 60 },
]
const SYNC_RANGE_DEFAULT = '2' // 預設 2 天

// 多图 URL 以 unit separator \x1f 串接(避免 URL 内逗号被误拆); 无 \x1f 且多个 http 时退回逗号拆。
function splitImageUrls(s) {
  const str = s || ''
  if (str.includes('\u001f')) return str.split('\u001f')
  if ((str.match(/https?:\/\//g) || []).length > 1) return str.split(',')
  return [str]
}

// '2026-03-25' + '16:55' -> '2026-03-25 16:55'(缺時只显示日期)
function ts(m) {
  if (!m) return ''
  return [m.date, m.time].filter(Boolean).join(' ')
}

// ISO 時間字串 -> 'YYYY/MM/DD HH:MM:SS'(本地時區); 無法解析則原樣回傳。
function fmtDateTime(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

// events-line-synced 訊息 -> 一行同步摘要(沿用 Actions 的 summary 結構)。
function fmtSyncSummary(msg) {
  const sm = msg && msg.summary
  let txt = sm ? `更新 ${sm.changed} 檔（已讀 ${sm.readChanged}／未讀 ${sm.unreadChanged}${sm.clearedUnread ? `，解除未讀 ${sm.clearedUnread}` : ''}，清理 ${sm.pruned}）` : '完成'
  if (sm && sm.fill) {
    txt += `，語意回填 ${sm.fill.ok} 成功`
    if (sm.fill.fail) txt += `／${sm.fill.fail} 失敗`
    if (sm.fill.skipped) txt += `／${sm.fill.skipped} 跳過(已回填)`
  }
  if (msg && msg.durationMs) txt += `（耗時 ${Math.round(msg.durationMs / 1000)}s）`
  return txt
}

// 聊天檔名 {帳號}-{日期}-{客人}.json: 同步時同 {帳號,客人} 的舊日期檔會合併進新日期檔,
// 舊檔被 prune 刪除(Actions sync_flow)。前端保留舊 selected 名稱會 404,
// 故同步後用同 {帳號,客人} 的新檔名重映射選取; 找不到再清除選取。
function chatNameKey(name) {
  const m = /^(.*)-(\d{4}_\d{2}_\d{2})-(.*)\.json$/.exec(name || '')
  return m ? { acc: m[1], person: m[3] } : null
}

function remapSelectedId(oldName, ids) {
  const list = ids || []
  if (list.includes(oldName)) return oldName
  const k = chatNameKey(oldName)
  if (!k) return null
  for (const id of list) {
    const k2 = chatNameKey(id)
    if (k2 && k2.acc === k.acc && k2.person === k.person) return id
  }
  return null
}

// 從分析的摘要表格抓「N. 分類」的編號, 組成分類清單(已結案時 classification 是空的)。
function categoriesFromSummary(md) {
  const table = parseMarkdownTable(md)
  if (!table) return []
  const nums = []
  const seen = new Set()
  for (const row of table.rows) {
    for (const m of String(row[0] || '').matchAll(/(\d{1,2})\s*\./g)) {
      const n = Number(m[1])
      if (n >= 1 && n <= 12 && !seen.has(n)) {
        seen.add(n)
        nums.push(n)
      }
    }
  }
  return nums.slice(0, 3).map((n, i) => ({ category: n + '. (依摘要归类)', score: 80 - i * 10 }))
}

function fmtLocalDate(d) {
  const p = (n) => String(n).padStart(2, '0')
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
}

function tomorrowStr() {
  const d = new Date()
  d.setDate(d.getDate() + 1)
  return fmtLocalDate(d)
}

function App() {
  const [accounts, setAccounts] = useState([])
  const [account, setAccount] = useState('')
  const [queryInput, setQueryInput] = useState('')
  const [query, setQuery] = useState('')

  const [chats, setChats] = useState([])
  const [offset, setOffset] = useState(0)
  const [total, setTotal] = useState(0)
  const [hasMore, setHasMore] = useState(false)
  const [loadingFirst, setLoadingFirst] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')

  const [selected, setSelected] = useState(null)
  const [detail, setDetail] = useState(null)
  const [loadingDetail, setLoadingDetail] = useState(false)

  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [sendMsg, setSendMsg] = useState(null)
  const [detailNonce, setDetailNonce] = useState(0)

  const [sidebarWidth, setSidebarWidth] = useState(320)
  const [sidebarOpen, setSidebarOpen] = useState(() => !isMobileViewport()) // 行動版預設收合
  const [isMobile, setIsMobile] = useState(() => isMobileViewport())
  const [analysisOpen, setAnalysisOpen] = useState(() => !isMobileViewport()) // 行動版預設收合
  const [analysisWidth, setAnalysisWidth] = useState(360)
  const [analysisResult, setAnalysisResult] = useState(null)
  const [analysisLoading, setAnalysisLoading] = useState(false)
  const [analysisError, setAnalysisError] = useState('')
  const [analysisTab, setAnalysisTab] = useState('result') // 'result' 分析結果 | 'reply' 建議回覆
  const [analysisHistory, setAnalysisHistory] = useState([]) // 同一份聊天的多份分析/建議歷史(最新在最後)
  const [analysisIndex, setAnalysisIndex] = useState(-1) // 目前瀏覽的歷史索引
  const [suggestResult, setSuggestResult] = useState(null) // 推算出的建議回覆
  const [suggestLoading, setSuggestLoading] = useState(false)
  const [suggestError, setSuggestError] = useState('')
  const [demandsOpen, setDemandsOpen] = useState(false)    // 需求單抽屜 (C2/A)
  const [demandsBusy, setDemandsBusy] = useState(false)
  const [demandsData, setDemandsData] = useState(null)
  const [demandsError, setDemandsError] = useState('')
  const [billingFor, setBillingFor] = useState(null)       // A: 抽屜內正在看消費明細的需求單 (null=清單頁)
  const [billingBusy, setBillingBusy] = useState(false)
  const [billingText, setBillingText] = useState('')
  const [billingError, setBillingError] = useState('')
  const [billingSendBusy, setBillingSendBusy] = useState(false)  // send-billing button
  const [billingSendMsg, setBillingSendMsg] = useState('')
  const billingReqRef = useRef(0)                          // 防舊回應覆蓋新請求
  const demandsCacheRef = useRef({}) // A: 聊天檔 -> 需求單清單快取 (session 內)
  // ---- Sidebar link badges: per-page batch query (backend caches 10 min) ----
  const [linkStatus, setLinkStatus] = useState({})           // file -> link status
  const [linkStatusNonce, setLinkStatusNonce] = useState(0)  // bump to recompute
  const linkStatusAskedRef = useRef(new Set())               // files already asked

  function bumpLinkStatus(file) {
    // file=null: invalidate all (after sync); otherwise invalidate that file (after link)
    if (file == null) linkStatusAskedRef.current = new Set()
    else linkStatusAskedRef.current.delete(file)
    setLinkStatusNonce((n) => n + 1)
  }

  useEffect(() => {
    if (!chats || chats.length === 0) return
    const missing = []
    for (const c of chats) {
      if (c.id && !linkStatusAskedRef.current.has(c.id)) {
        linkStatusAskedRef.current.add(c.id)
        missing.push(c.id)
      }
    }
    if (missing.length === 0) return
    let alive = true
    getLinkStatus(missing)
      .then((r) => {
        if (!alive || !r || !r.ok || !Array.isArray(r.items)) return
        setLinkStatus((prev) => {
          const next = { ...prev }
          for (const it of r.items) if (it && it.file) next[it.file] = it
          return next
        })
      })
      .catch(() => {})
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chats, linkStatusNonce])

  // ---- Sidebar check-in filter: startin demands of a date -> chat files ----
  const [checkinDate, setCheckinDate] = useState('')
  const [checkinData, setCheckinData] = useState(null)
  const [checkinBusy, setCheckinBusy] = useState(false)
  const [checkinError, setCheckinError] = useState('')

  function toggleCheckin() {
    if (checkinDate) { setCheckinDate(''); setCheckinData(null); setCheckinError('') }
    else setCheckinDate(tomorrowStr())
  }

  useEffect(() => {
    if (!checkinDate) { setCheckinData(null); setCheckinError(''); setCheckinBusy(false); return }
    let alive = true
    setCheckinBusy(true)
    setCheckinError('')
    getCheckinFilter(checkinDate)
      .then((r) => {
        if (!alive) return
        if (r.ok) setCheckinData(r)
        else { setCheckinData(null); setCheckinError(r.detail || ('HTTP ' + r.httpStatus)) }
      })
      .catch((e) => { if (alive) setCheckinError(e.message) })
      .finally(() => { if (alive) setCheckinBusy(false) })
    return () => { alive = false }
  }, [checkinDate])

  const checkinActive = !!checkinDate
  const checkinByFile = {}
  if (checkinData && checkinData.matched) {
    for (const m of checkinData.matched) if (m.chatFile) checkinByFile[m.chatFile] = m
  }
  const visibleChats = (checkinActive && checkinData)
    ? chats.filter((c) => checkinByFile[c.id]) : chats
  const checkinRestCount = (checkinActive && checkinData)
    ? (checkinData.matched || []).length - visibleChats.length : 0

  function checkinSummaryText() {
    if (checkinBusy) return '載入中…'
    if (checkinError) return '載入失暫: ' + checkinError
    if (!checkinData) return ''
    const m = (checkinData.matched || []).length
    const u = (checkinData.unmatched || []).length
    return '入住 ' + checkinData.date + ': ' + m + ' 筆需求單 / '
      + Object.keys(checkinByFile).length + ' 位旅客'
      + (u ? ' ・未匹配 ' + u + ' 筆' : '')
  }

  // 人物圖示 (lucide user 同樣路徑): 側欄 LineUserId 巒狀
  const LkUserIcon = (
    <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor"
      strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2" />
      <circle cx="12" cy="7" r="4" />
    </svg>
  )

  function renderLinkBadges(chat) {
    const st = linkStatus[chat.id]
    if (!st) {
      const t = linkStatusAskedRef.current.has(chat.id) ? '計算中…' : ''
      return [
        <span key="u" className="lk-dot lk-user" title={t}>{LkUserIcon}</span>,
        <span key="n" className="lk-dot" title={t} />,
      ]
    }
    if (st.error) {
      const t = '連結狀態計算失暫'
      return [
        <span key="u" className="lk-dot lk-user" title={t}>{LkUserIcon}</span>,
        <span key="n" className="lk-dot" title={t} />,
      ]
    }
    const uid = st.userId || ''
    const n = st.demandCount || 0
    const cntOn = !!uid && n > 0
    const uidTitle = uid ? ('LINE 已連結: ' + (st.composite || uid))
      : '無 LineUserId'
    const cntTitle = !uid ? '無 LineUserId'
      : (n > 0
        ? ('已連結需求單 ' + n + '筆'
          + (st.dmids && st.dmids.length ? (' (#' + st.dmids.join(', #') + ')') : ''))
        : '尚無連結需求單')
    return [
      <span key="u" className={'lk-dot lk-user' + (uid ? ' on' : '')} title={uidTitle}>{LkUserIcon}</span>,
      <span key="n" className={'lk-dot' + (cntOn ? ' on' : '')} title={cntTitle}>{cntOn ? n : '-'}</span>,
    ]
  }

  const demandsInflightRef = useRef({}) // 聊天檔 -> 進行中請求 (去重)
  // ---- 手動連結 modal (D) ----
  const [linkOpen, setLinkOpen] = useState(false)
  const [linkQuery, setLinkQuery] = useState('')
  const [linkRows, setLinkRows] = useState(null)
  const [linkBusy, setLinkBusy] = useState(false)
  const [linkError, setLinkError] = useState('')
  const [linkSel, setLinkSel] = useState(null)
  const [linkPrev, setLinkPrev] = useState(null)
  const [linkPrevBusy, setLinkPrevBusy] = useState(false)
  const [linkBilling, setLinkBilling] = useState('')
  const [linkBillingBusy, setLinkBillingBusy] = useState(false)
  const [linkApplyBusy, setLinkApplyBusy] = useState(false)
  const [linkMsg, setLinkMsg] = useState('')
  const [linkConfirm, setLinkConfirm] = useState(false)
  const linkReqRef = useRef(0)
  const [pickRange, setPickRange] = useState(false) // 範圍點選模式 (預設關閉, 須手動開啟「範圍選取」)
  const [picked, setPicked] = useState([]) // 依點選順序最多兩則: { index, date, time }
  const [syncing, setSyncing] = useState(false)
  const [syncRange, setSyncRange] = useState(SYNC_RANGE_DEFAULT) // 同步範圍(天數/從上次同步)
  const [syncOnlyUnread] = useState(false) // 只同步未讀(跳過已讀備份)
  const [latest, setLatest] = useState(null) // chat_history 最近訊息日期/時間(同步按鈕旁顯示)
  const [syncStatusText, setSyncStatusText] = useState('')
  const [syncTone, setSyncTone] = useState('run')
  const [lastSyncedAt, setLastSyncedAt] = useState('') // 最後同步完成時間(顯示用)
  const [replyMode, setReplyModeState] = useState(null) // AI 自動回覆開關狀態(讀自 /api/debug/reply-mode)
  const [replyModeBusy, setReplyModeBusy] = useState(false)
  const [replyModeError, setReplyModeError] = useState('')
  const [page, setPage] = useState('chat') // 'chat' | 'schedules' | 'settings'
  // ---- 聊天項目 長按/右鍵/⋯ 選單 + 行前通知編輯送出 ----
  const [ctxMenu, setCtxMenu] = useState(null)   // {chat, x, y}
  const [sendFor, setSendFor] = useState(null)   // {dmid, person}
  const longPressRef = useRef({ timer: 0, x: 0, y: 0, fired: false })
  // 設定頁: 同步範圍預設值 (mount 時載入, 蓋過 SYNC_RANGE_DEFAULT)
  useEffect(() => {
    getSettings().then((r) => {
      if (r && r.syncDefaultRange && SYNC_RANGE_OPTIONS.some((o) => o.value === r.syncDefaultRange)) {
        setSyncRange(r.syncDefaultRange)
      }
    }).catch(() => {})
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  function openCtxMenu(chat, x, y) { setCtxMenu({ chat, x, y }) }
  function closeCtxMenu() { setCtxMenu(null) }

  function startLongPress(chat, e) {
    const t = e.touches && e.touches[0]
    if (!t) return
    cancelLongPress()
    const timer = window.setTimeout(() => {
      longPressRef.current.fired = true
      openCtxMenu(chat, t.clientX, t.clientY)
    }, 500)
    longPressRef.current = { timer, x: t.clientX, y: t.clientY, fired: false }
  }
  function moveLongPress(e) {
    const st = longPressRef.current
    if (!st.timer) return
    const t = e.touches && e.touches[0]
    if (t && (Math.abs(t.clientX - st.x) > 10 || Math.abs(t.clientY - st.y) > 10)) cancelLongPress()
  }
  function cancelLongPress() {
    if (longPressRef.current.timer) window.clearTimeout(longPressRef.current.timer)
    longPressRef.current.timer = 0
  }

  function menuSend(d) {
    setSendFor({ dmid: d.dmid, person: d.contact || '' })
    closeCtxMenu()
  }
  function menuOpenDemands(chat) {
    closeCtxMenu()
    if (selectedRef.current === chat.id) {
      setDemandsOpen(true)
      loadDemands({ force: true })
    } else {
      selectChat(chat.id)
      setDemandsOpen(true)
    }
  }
  function menuLink(chat) {
    closeCtxMenu()
    if (selectedRef.current !== chat.id) selectChat(chat.id)
    openLinkModal()
  }

  const scrollRef = useRef(null)
  const reqRef = useRef(0)
  const lastSyncedAtRef = useRef('') // 已套用的同步完成時間(去重)
  const firstSyncedRef = useRef(true) // 僅第一次 tick 視為「載入時已存在的同步」(只顯示不重載)
  const accountRef = useRef(account) // 供輪詢閉包讀取「目前」帳號過濾(避免捕獲初始值)
  const queryRef = useRef(query) // 供輪詢閉包讀取「目前」搜尋字(避免捕獲初始值)
  const selectedRef = useRef(selected) // 供非同步回呼比對「目前」選取聊天(避免捕獲初始值)
  accountRef.current = account
  queryRef.current = query
  selectedRef.current = selected
  const analysisOpenRef = useRef(analysisOpen) // 供 status bar 事件閉包讀取最新開合狀態
  analysisOpenRef.current = analysisOpen

  // 斷點切換: 進入行動版把兩側面板收合, 回到桌面則張開
  useEffect(() => {
    const mq = window.matchMedia(MOBILE_MQ)
    const onChange = (e) => {
      setIsMobile(e.matches)
      setSidebarOpen(!e.matches)
      setAnalysisOpen(!e.matches)
    }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  // Esc 關閉行動版的 overlay 面板
  useEffect(() => {
    if (!isMobile) return
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      setSidebarOpen(false)
      setAnalysisOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [isMobile])

  // 首頁圖示(dock bar): 收合行動版 overlay 並回到清單頂端
  useEffect(() => {
    const onHome = () => {
      if (isMobile) { setSidebarOpen(false); setAnalysisOpen(false) }
      if (scrollRef.current) scrollRef.current.scrollTo({ top: 0, behavior: 'smooth' })
    }
    window.addEventListener('linechat-home', onHome)
    return () => window.removeEventListener('linechat-home', onHome)
  }, [isMobile])

  // status bar 的「清單/分析」按鈕透過自訂事件驅動面板開合(按鈕在 AuthGate status bar)
  useEffect(() => {
    const onToggleSidebar = () => setSidebarOpen((v) => !v)
    const onToggleAnalysis = () => {
      const next = !analysisOpenRef.current
      setAnalysisOpen(next)
    }
    window.addEventListener('linechat-toggle-sidebar', onToggleSidebar)
    window.addEventListener('linechat-toggle-analysis', onToggleAnalysis)
    return () => {
      window.removeEventListener('linechat-toggle-sidebar', onToggleSidebar)
      window.removeEventListener('linechat-toggle-analysis', onToggleAnalysis)
    }
  }, [isMobile])

  // 面板開合狀態回報給 status bar(讓「清單/分析」按鈕顯示高亮)
  useEffect(() => {
    window.dispatchEvent(new CustomEvent('linechat-panel-state', { detail: { sidebarOpen, analysisOpen } }))
  }, [sidebarOpen, analysisOpen])

  // 帳號下拉選項: 從後端的宅數據派生, 新壞帳號會自動出現
  useEffect(() => {
    fetch('/api/accounts')
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error('HTTP ' + res.status))))
      .then((d) => setAccounts(d.accounts))
      .catch(() => {})
  }, [])

  // AI 自動回覆開關: 載入目前狀態(載入失敗不擋畫面, 開關保持 disabled)
  useEffect(() => {
    getReplyMode().then((state) => { if (state) setReplyModeState(state) })
  }, [])

  // 搜尋字防抖(300ms)，避免每敲一字就打後端
  useEffect(() => {
    const t = setTimeout(() => setQuery(queryInput.trim()), 300)
    return () => clearTimeout(t)
  }, [queryInput])

  function buildUrl(off) {
    const p = new URLSearchParams()
    // 用 ref 讀取, 讓輪詢閉包(捕獲首次渲染)也能拿到「目前」過濾條件, 重載時不遺失帳號/搜尋。
    if (accountRef.current) p.set('account', accountRef.current)
    if (queryRef.current) p.set('q', queryRef.current)
    p.set('limit', String(PAGE_SIZE))
    p.set('offset', String(off))
    return '/api/chats?' + p.toString()
  }

  async function loadFirstPage() {
    const id = ++reqRef.current
    setLoadingFirst(true)
    setError('')
    try {
      const res = await fetch(buildUrl(0))
      if (!res.ok) throw new Error('HTTP ' + res.status)
      const data = await res.json()
      if (id !== reqRef.current) return
      setChats(data.chats)
      setOffset(data.chats.length)
      setTotal(data.total)
      setHasMore(data.hasMore)
      if (scrollRef.current) scrollRef.current.scrollTop = 0
      return (data.chats || []).map((c) => c.id)
    } catch (err) {
      if (id !== reqRef.current) return
      setError('無法取得聊天列表: ' + err.message)
      return null
    } finally {
      if (id === reqRef.current) setLoadingFirst(false)
    }
  }

  // 帳號或搜尋項變更 -> 重載首頁
  useEffect(() => {
    loadFirstPage()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [account, query])

  // 載入「最近有訊息的日期與時間」(掃描 chat_history 最新日期)
  async function loadLatest() {
    const d = await getLatest()
    if (d && d.ok) setLatest(d)
  }

  useEffect(() => {
    loadLatest()
  }, [])

  async function loadMore() {
    if (loadingFirst || loadingMore || !hasMore) return
    const id = reqRef.current
    setLoadingMore(true)
    try {
      const res = await fetch(buildUrl(offset))
      if (!res.ok) throw new Error('HTTP ' + res.status)
      const data = await res.json()
      if (id !== reqRef.current) return
      setChats((prev) => prev.concat(data.chats))
      setOffset((prev) => prev + data.chats.length)
      setTotal(data.total)
      setHasMore(data.hasMore)
    } catch (err) {
      if (id === reqRef.current) setError('載入更多失敗: ' + err.message)
    } finally {
      if (id === reqRef.current) setLoadingMore(false)
    }
  }

  function onListScroll(e) {
    const el = e.currentTarget
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 240) loadMore()
  }

  useEffect(() => {
    if (!selected) return
    let alive = true
    setLoadingDetail(true)
    setDetail(null)
    setDraft('')
    setSendMsg(null)
    clearAnalysis()
    setPicked([])
    // 清單對應的「分析＋推論」(chat_vllm_suggest 除錯檔): 有就回載到分析結果與建議回覆兩個 Tab。
    getAnalysis(selected)
      .then((r) => { if (alive) applySavedAnalysis(r) })
      .catch(() => {})
    fetch('/api/chats/' + encodeURIComponent(selected))
      .then(async (res) => {
        if (!res.ok) {
          const data = await res.json().catch(() => ({}))
          throw new Error(data.detail || 'HTTP ' + res.status)
        }
        return res.json()
      })
      .then((d) => { if (alive) setDetail(d) })
      .catch((err) => { if (alive) setError('無法取得聊天紀錄: ' + err.message) })
      .finally(() => { if (alive) setLoadingDetail(false) })
    return () => {
      alive = false
    }
  }, [selected, detailNonce])

  async function handleSend(textArg) {
    // textArg 為字串時直接採用(直接回覆用); 非字串(如事件物件)則退回用輸入框 draft
    const text = String(typeof textArg === "string" ? textArg : draft).trim()
    if (!detail || !text || sending) return
    setSending(true)
    setSendMsg(null)
    try {
      const { httpStatus, ok, error } = await sendChatMessage({
        account: detail.account,
        person: detail.person,
        message: text,
      })
      if (ok) {
        setDraft('')
        // 附加進 chat_history JSON，再重新載入聊天紀錄（會自動捲到最新一則）
        const now = new Date()
        const pad = (n) => String(n).padStart(2, '0')
        const ap = await appendChatMessage(selected, {
          content: text,
          sender: detail.account,
          type: 'text',
          read: null,
          // 附加標記: merge.mjs 近時窗去重用(涵蓋附加記時與 LINE 顯示的漂移)
          src: 'web_manual',
          date: now.getFullYear() + '/' + pad(now.getMonth() + 1) + '/' + pad(now.getDate()),
          time: pad(now.getHours()) + ':' + pad(now.getMinutes()),
        })
        if (ap.ok) {
          setDetailNonce((n) => n + 1)
          setSendMsg({ type: 'ok', text: '已傳送給 ' + detail.person + '（已寫入聊天紀錄）' })
        } else {
          setSendMsg({ type: 'err', text: '訊息已傳送，但寫入本地紀錄失敗：' + (ap.error || '未知錯誤') })
        }
      } else {
        setSendMsg({ type: 'err', text: error || ('傳送失敗 (HTTP ' + httpStatus + ')') })
      }
    } catch (err) {
      setSendMsg({ type: 'err', text: '傳送失敗: ' + err.message })
    } finally {
      setSending(false)
    }
  }

  async function refreshAfterSync() {
    try {
      const d = await fetch('/api/accounts').then((r) => (r.ok ? r.json() : null))
      if (d && d.accounts) setAccounts(d.accounts)
    } catch {
      /* 忽略 */
    }
    const ids = await loadFirstPage()
    // 同步可能把目前選取對話的舊日期檔合併進新日期檔並刪除舊檔: 按 {帳號,客人} 重映射。
    setSelected((prev) => (prev == null ? null : remapSelectedId(prev, ids)))
    await loadLatest()
    // 同步後重載聊天清單與聊天紀錄: 保留目前選取的對話, 用 detailNonce 觸發其內容重新載入
    // (聊天紀錄的 useEffect 依賴 [selected, detailNonce], bump 後會重抓; 未選取時自動略過)
    setDetailNonce((n) => n + 1)
  }

  // 輪詢 events-line-synced(每 5 秒, 不需按同步按鈕也持續): 更新最後同步時間; 收到新的同步完成 -> 重載聊天清單與聊天紀錄。
  useEffect(() => {
    let alive = true
    const tick = async () => {
      const d = await getSyncedLatest()
      if (!alive) return
      // 只有「第一次 tick」視為載入時已存在的同步(只顯示時間, 不重載); 之後一律算新同步。
      const isFirst = firstSyncedRef.current
      firstSyncedRef.current = false
      if (d && d.ok && d.found && d.message) {
        const msg = d.message
        const topic = d.topic || ''
        // events-line-sync 是「同步請求」(帶 requestedAt); events-line-synced /
        // events-line-message-recevied 是「同步完成」(帶 syncedAt/finishedAt)。
        const at = msg.syncedAt || msg.finishedAt || msg.requestedAt || d.receivedAt
        if (at && at !== lastSyncedAtRef.current) {
          lastSyncedAtRef.current = at
          setLastSyncedAt(at)
          if (topic === 'events-line-sync') {
            // 收到同步請求: 標記進行中, 同時更新聊天清單與最後同步時間
            setSyncing(true)
            setSyncTone('run')
            setSyncStatusText('同步進行中（會開啟 Chrome，依未讀/貼圖辨識可能需數分鐘）…')
            if (!isFirst) { await refreshAfterSync() }
          } else if (msg.ok === false) {
            setSyncing(false)
            setSyncTone('err')
            setSyncStatusText('同步未成功：' + (msg.error || '未知錯誤'))
            if (!isFirst) { await refreshAfterSync() }
          } else {
            setSyncing(false)
            setSyncTone('ok')
            setSyncStatusText('同步完成：' + fmtSyncSummary(msg))
            // 載入時已存在的同步只顯示; 之後任何新的同步完成 -> 重載清單與聊天紀錄
            if (!isFirst) { await refreshAfterSync() }
          }
        }
      }
    }
    tick()
    const iv = setInterval(tick, 5000)
    return () => {
      alive = false
      clearInterval(iv)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // AI 自動回覆開關: 開=AI 直回所有客人; 關=只有管理者自己回(AI 只直回其 userId)。
  // 寫入後由 LineChatEventHandle 主迴圈下一輪 poll 生效, 不用重啟任何服務。
  const aiAutoReplyOn = replyMode ? replyMode.sendOnlySpecialUser === false : true
  async function onReplyModeToggle() {
    if (replyModeBusy || !replyMode) return
    const nextAiAuto = !aiAutoReplyOn
    setReplyModeBusy(true)
    setReplyModeError('')
    const r = await setReplyMode(!nextAiAuto)
    if (r.ok && r.state && typeof r.state.sendOnlySpecialUser === 'boolean') {
      setReplyModeState(r.state)
    } else {
      setReplyModeError('切換失敗')
    }
    setReplyModeBusy(false)
  }

  async function onSyncClick() {
    if (syncing) return
    setSyncing(true)
    setSyncTone('run')
    setSyncStatusText('已發送同步請求…')
    try {
      const opt = SYNC_RANGE_OPTIONS.find((o) => o.value === syncRange) || SYNC_RANGE_OPTIONS[2]
      const s = await triggerSyncKafka({ days: opt.days, includeUnread: true, onlyUnread: syncOnlyUnread, autoWindow: opt.autoWindow })
      if (!s.ok) {
        setSyncing(false)
        setSyncTone('err')
        setSyncStatusText(s.error || ('發送同步請求失敗 (HTTP ' + s.httpStatus + ')'))
        return
      }
      bumpLinkStatus(null)  // sync triggered: recompute all badges
      setSyncStatusText('同步進行中（會開啟 Chrome，依未讀/貼圖辨識可能需數分鐘）…')
      // syncing 由上方輪詢收到 events-line-synced 後解除
    } catch (err) {
      setSyncing(false)
      setSyncTone('err')
      setSyncStatusText('發送同步請求失敗：' + err.message)
    }
  }

  function startResize(e) {
    e.preventDefault()
    const onMove = (ev) => {
      setSidebarWidth(Math.min(640, Math.max(240, ev.clientX)))
    }
    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      document.body.style.userSelect = ''
    }
    document.body.style.userSelect = 'none'
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }

  function startAnalysisResize(e) {
    e.preventDefault()
    const onMove = (ev) => {
      setAnalysisWidth(Math.min(560, Math.max(240, window.innerWidth - ev.clientX)))
    }
    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      document.body.style.userSelect = ''
    }
    document.body.style.userSelect = 'none'
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }

  // 範圍點選: 只點 1 則 = 分析開頭至該則(含本則); 點 2 則 = 分析兩則之間(含兩端); 第 3 點起重新選
    // 行動版: 選完聊天清單就收合左側 overlay
  function selectChat(id) {
    setSelected(id)
    if (isMobile) {
      // 行動版: 選完就收合左欄
      setSidebarOpen(false)
    }
  }

  function closeOverlays() {
    setSidebarOpen(false)
    setAnalysisOpen(false)
  }

  // 換對話、重載或重新分析前: 清掉分析與建議回覆的所有結果
  // 只清右側兩個 Tab 的顯示結果(分析/建議), 保留歷史清單與索引, 供導覽套用时使用。
  function clearAnalysisDisplay() {
    setAnalysisResult(null)
    setAnalysisError('')
    setAnalysisLoading(false)
    setSuggestResult(null)
    setSuggestError('')
    setSuggestLoading(false)
    setAnalysisTab('result')
  }

  // 換對話/重載/重新分析前: 清掉顯示結果, 並重置歷史清單與索引。
  function clearAnalysis() {
    clearAnalysisDisplay()
    setAnalysisHistory([])
    setAnalysisIndex(-1)
  }

  // 把一則歷史({ analysis, suggest })套到右側兩個 Tab(與即時跑完的填法一致)。
  // 把某一筆歷史({ analysis, suggest })套到右側兩個 Tab(與即時跑完的填法一致)。
  function applyHistoryEntry(entry) {
    clearAnalysisDisplay()
    if (!entry) return
    const { analysis, suggest } = entry
    if (analysis) setAnalysisResult(analysis)
    if (!suggest) return
    if (suggest.skipped) setSuggestError(suggest.reason || '未進行建議回覆')
    else if (suggest.error) setSuggestError(suggest.error)
    else {
      setSuggestResult(suggest)
      setAnalysisTab('reply') // 有建議回覆資料時, 預設顯示建議回覆 Tab
    }
  }

  // 載入 chat_vllm_suggest 還原的歷史清單, 預設顯示最新一則。
  function applySavedAnalysis(res) {
    if (!res || !res.found) return
    let history = Array.isArray(res.history) ? res.history : []
    if (history.length === 0 && res.result) {
      const { analysis, suggest } = res.result
      if (analysis) history = [{ savedAt: res.savedAt || null, analysis, suggest: suggest ?? null, range: analysis.range || null }]
    }
    if (history.length === 0) return
    setAnalysisHistory(history)
    setAnalysisIndex(history.length - 1)
    applyHistoryEntry(history[history.length - 1])
  }

  // 上一則/下一則: 只在已存檔的歷史清單間導覽, 不重新跑分析。
  function gotoHistory(delta) {
    if (analysisHistory.length === 0) return
    const next = analysisIndex + delta
    if (next < 0 || next >= analysisHistory.length) return
    setAnalysisIndex(next)
    applyHistoryEntry(analysisHistory[next])
  }

  function onPickMessage(info) {
    setPicked((prev) => (prev.length >= 2 ? [info] : prev.concat(info)))
  }

  function togglePickRange() {
    setPickRange((v) => !v)
    setPicked([])
  }

  const hasPick = picked.length > 0
  const rangeLo = !hasPick
    ? -1
    : picked.length === 2
      ? Math.min(picked[0].index, picked[1].index)
      : 0
  const rangeHi = !hasPick
    ? -1
    : picked.length === 2
      ? Math.max(picked[0].index, picked[1].index)
      : picked[0].index
  const pickedIdx = picked.map((x) => x.index)
  const rangeText =
    picked.length === 1
      ? '分析開頭 ~ ' + ts(picked[0]) + '（含本則，共 ' + (picked[0].index + 1) + ' 則）'
      : picked.length === 2
        ? '選取區間 ' + ts(pickedIdx[0] <= pickedIdx[1] ? picked[0] : picked[1]) + ' ~ ' +
          ts(pickedIdx[0] <= pickedIdx[1] ? picked[1] : picked[0]) +
          '（' + (rangeHi - rangeLo + 1) + ' 則）'
        : ''

  async function handleAnalyze() {
    if (!selected) {
      setAnalysisResult(null)
      setAnalysisError('請先選擇一個聊天紀錄')
      return
    }
    // 未點選=整份; 點 1 則=開頭至該則; 點 2 則=兩則之間
    const useRange = picked.length > 0
    setAnalysisLoading(true)
    setAnalysisError('')
    setAnalysisResult(null)
    setSuggestResult(null)
    setSuggestError('')
    const r = await analyzeChat(
      selected,
      useRange ? { startIndex: rangeLo, endIndex: rangeHi } : undefined,
    )
    setAnalysisLoading(false)
    if (r.ok) setAnalysisResult(r.result)
    else setAnalysisError(r.error || '分析失敗')
  }

  // 一次跑完「分析＋推論」: 呼叫後端 /analyze-suggest, 同時填充分析與建議回覆兩個 Tab。
  async function handleAnalyzeSuggest() {
    if (!selected) {
      setAnalysisResult(null)
      setAnalysisError('請先選擇一個聊天紀錄')
      return
    }
    if (analysisLoading || suggestLoading) return
    const useRange = picked.length > 0
    setAnalysisLoading(true)
    setSuggestLoading(true)
    setAnalysisError('')
    setAnalysisResult(null)
    setSuggestResult(null)
    setSuggestError('')
    setAnalysisTab('result')
    const r = await analyzeAndSuggest(
      selected,
      useRange ? { startIndex: rangeLo, endIndex: rangeHi } : undefined,
    )
    setAnalysisLoading(false)
    setSuggestLoading(false)
    // 分析結果: 成功取 result.analysis; 整體失敗時也尽量帶回 server 附上的 analysis。
    const analysis = r.ok ? (r.result && r.result.analysis) : r.analysis
    if (analysis) setAnalysisResult(analysis)
    if (!r.ok) {
      setAnalysisError(r.error || '分析＋推論失敗')
      return
    }
    const sug = r.result && r.result.suggest
    if (!sug) setSuggestError('未取得建議回覆結果')
    else if (sug.skipped) setSuggestError(sug.reason || '未進行建議回覆')
    else if (sug.error) setSuggestError(sug.error)
    else setSuggestResult(sug)
    // 本次「分析＋推論」已落盤: 同步追加到歷史清單並跳到最新一則。
    if (analysis) {
      const entry = { savedAt: new Date().toISOString(), analysis, suggest: sug ?? null, range: analysis.range || null }
      const next = [...analysisHistory, entry]
      const capped = next.length > 20 ? next.slice(-20) : next
      setAnalysisHistory(capped)
      setAnalysisIndex(capped.length - 1)
    }
  }

  // 依分析結果(狀態說明 + 問題分類與分數)請後端取建議回覆; 沿用同一次的區間切片
  async function handleSuggest() {
    if (!selected || !analysisResult || suggestLoading) return
    const cls =
      analysisResult.classification && analysisResult.classification.length
        ? analysisResult.classification
        : categoriesFromSummary(analysisResult.summary)
    if (!cls.length) {
      setSuggestError('缺少問題分類可依據，請先完成分析')
      return
    }
    const rg = analysisResult.range || null
    setAnalysisTab('reply')
    setSuggestLoading(true)
    setSuggestError('')
    setSuggestResult(null)
    const r = await suggestReply({
      chatFile: selected,
      startIndex: rg ? rg.start_index : undefined,
      endIndex: rg ? rg.end_index : undefined,
      finalStatus: analysisResult.final_status,
      pendingQuestion: analysisResult.pending_question,
      summary: analysisResult.summary,
      classification: cls,
    })
    setSuggestLoading(false)
    if (r.ok && r.result) setSuggestResult(r.result)
    else setSuggestError(r.error || '取得建議回覆失敗')
  }

  async function copyReply() {
    if (!suggestResult || !suggestResult.reply) return
    try {
      await navigator.clipboard.writeText(suggestResult.reply)
    } catch {
      const ta = document.createElement('textarea')
      ta.value = suggestResult.reply
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      ta.remove()
    }
  }

  // 把建議回覆填進中間的訊息輸入框, 方便再手改後傳送
  function fillComposer() {
    if (!suggestResult || !suggestResult.reply) return
    setDraft(suggestResult.reply)
    if (isMobile) setAnalysisOpen(false)
  }

  // 直接回覆: 把建議回覆內容貼上並立即傳送(等同填入後按傳送)
  function sendReplyDirect() {
    if (!suggestResult || !suggestResult.reply || sending) return
    handleSend(suggestResult.reply)
  }

  // 客人端最後一則有文字的訊息: 供建議回覆頂端顯示「詢問的最後訊息」
  const lastCustomerMsg = (() => {
    const msgs = detail && Array.isArray(detail.messages) ? detail.messages : []
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m = msgs[i]
      if (m && m.sender !== detail.account && m.content && String(m.content).trim()) return m
    }
    return null
  })()

  // ---- 需求單抽屜 (C2/A): 聊天檔 -> userId -> mgr 需求單 ----
  function applyDemands(file, cache, silentErr) {
    if (selectedRef.current !== file) return // 過期回應: 已切換聊天
    const d = cache[file]
    if (d && d.ok) {
      setDemandsData(d)
      setDemandsError('')
    } else if (d && !silentErr) {
      setDemandsData(null)
      setDemandsError(d.detail || d.note || ('HTTP ' + d.httpStatus))
    }
  }

  async function loadDemands(opts) {
    const o = opts || {}
    const file = selectedRef.current
    if (!file) return
    if (o.background && demandsCacheRef.current[file]) return // 背景預載: 已有快取就跳過
    if (demandsInflightRef.current[file]) return // 已在進行中: 去重
    demandsInflightRef.current[file] = true
    setDemandsBusy(true)
    if (!o.background) setDemandsError('')
    try {
      const d = await getChatDemands(file)
      demandsCacheRef.current[file] = d
      applyDemands(file, demandsCacheRef.current, o.background)
    } catch (e) {
      if (!o.background) setDemandsError(e.message)
    } finally {
      delete demandsInflightRef.current[file]
      if (selectedRef.current === file) setDemandsBusy(false)
    }
  }

  function resetBillingView() {
    ++billingReqRef.current
    setBillingFor(null)
    setBillingText('')
    setBillingError('')
    setBillingBusy(false)
  }

  function onSendBilling() {
    if (!billingFor || billingSendBusy) return
    setBillingSendBusy(true)
    setBillingSendMsg('')
    sendDemandBilling(billingFor.dmid)
      .then((r) => {
        if (r.ok) setBillingSendMsg('已傳送 -> ' + (r.lineuserid || ''))
        else setBillingSendMsg(r.detail || ('傳送失暫 (HTTP ' + r.httpStatus + ')'))
      })
      .catch((e) => setBillingSendMsg(e.message))
      .finally(() => setBillingSendBusy(false))
  }

  function closeDrawer() { setDemandsOpen(false); resetBillingView() }

  function onDemandsToggle() {
    const next = !demandsOpen
    setDemandsOpen(next)
    if (!next) return
    // 剛好只有 1 筆: 開抽屜後直接到消費明細
    const list = (demandsData && demandsData.demands) || []
    if (list.length === 1) openBilling(list[0])
    else loadDemands({ force: !demandsCacheRef.current[selectedRef.current] })
  }

  // 切換聊天对象時: 重設抽屜明細狀態; 抽屜開著就重載, 沒快取則背景預載
  useEffect(() => {
    resetBillingView()
    resetLinkState()
    setDemandsData(null)
    setDemandsError('')
    if (!selected) return
    if (demandsOpen) loadDemands({ force: true })
    else if (!demandsCacheRef.current[selected]) loadDemands({ background: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected])

  // Esc 關閉抽屜
  useEffect(() => {
    if (!demandsOpen) return
    const onKey = (e) => { if (e.key === 'Escape') closeDrawer() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [demandsOpen])

  // 點需求單列 -> 原位切換到消費明細 (確定性報告)
  function openBilling(d) {
    const reqId = ++billingReqRef.current
    setBillingFor(d)
    setBillingBusy(true)
    setBillingText('')
    setBillingError('')
    getDemandBilling(d.dmid)
      .then((r) => {
        if (reqId !== billingReqRef.current) return
        if (r.ok && r.text) setBillingText(r.text)
        else setBillingError(r.detail || r.note || ('查詢失敗 (HTTP ' + r.httpStatus + ')'))
      })
      .catch((e) => { if (reqId === billingReqRef.current) setBillingError(e.message) })
      .finally(() => { if (reqId === billingReqRef.current) setBillingBusy(false) })
  }
  // ---- 手動連結 (D): 搜尋 -> 預覽 -> 連結 ----
  function resetLinkState() {
    ++linkReqRef.current
    setLinkOpen(false)
    setLinkQuery('')
    setLinkRows(null)
    setLinkSel(null)
    setLinkPrev(null)
    setLinkBilling('')
    setLinkError('')
    setLinkMsg('')
    setLinkConfirm(false)
    setLinkBusy(false)
    setLinkPrevBusy(false)
    setLinkBillingBusy(false)
    setLinkApplyBusy(false)
  }

  function openLinkModal() {
    resetLinkState()
    setLinkOpen(true)
    setLinkQuery((detail && detail.person) || ((chats.find((c) => c.id === selected) || {}).person) || '')
    if (selected && !demandsCacheRef.current[selected]) loadDemands({ background: true })
  }

  async function onLinkSearch() {
    const kw = linkQuery.trim()
    if (!kw) { setLinkError('請輸入關鍵字 (姓名/電話)'); return }
    setLinkBusy(true); setLinkError(''); setLinkRows(null)
    setLinkSel(null); setLinkPrev(null); setLinkBilling(''); setLinkConfirm(false); setLinkMsg('')
    try {
      const r = await searchDemands(kw)
      if (r.ok) setLinkRows(r.rows || [])
      else setLinkError(r.detail || r.note || ('搜尋失敗 (HTTP ' + r.httpStatus + ')'))
    } catch (e) { setLinkError(e.message) }
    finally { setLinkBusy(false) }
  }

  function onSelectLinkRow(d) {
    setLinkSel(d); setLinkPrev(null); setLinkBilling(''); setLinkConfirm(false); setLinkMsg('')
    const reqId = ++linkReqRef.current
    setLinkPrevBusy(true)
    previewDemand(d.dmid, d.contact)
      .then((r) => { if (reqId === linkReqRef.current) setLinkPrev(r) })
      .catch((e) => { if (reqId === linkReqRef.current) setLinkPrev({ ok: false, detail: e.message }) })
      .finally(() => { if (reqId === linkReqRef.current) setLinkPrevBusy(false) })
  }

  function onLoadLinkBilling() {
    if (!linkSel || linkBillingBusy) return
    setLinkBillingBusy(true); setLinkBilling('')
    getDemandBilling(linkSel.dmid)
      .then((r) => setLinkBilling(r.ok && r.text ? r.text : (r.detail || r.note || '明細查詢失敗')))
      .catch((e) => setLinkBilling(e.message))
      .finally(() => setLinkBillingBusy(false))
  }

  function linkNeedsConfirm() {
    const cur = ((linkPrev && linkPrev.lineuserid) || '').trim()
    const comp = (demandsData && demandsData.resolvedComposite) || ''
    return !!(cur && cur !== comp)
  }

  function onLinkApply() {
    if (!linkSel || linkApplyBusy) return
    if (linkNeedsConfirm() && !linkConfirm) { setLinkConfirm(true); return }
    setLinkApplyBusy(true); setLinkMsg(''); setLinkConfirm(false)
    linkDemand(selected, linkSel.dmid)
      .then((r) => {
        if (r.ok) {
          setLinkMsg('已連結 #' + linkSel.dmid + ' -> ' + (r.composite || ''))
          if (selected) delete demandsCacheRef.current[selected]
          if (demandsOpen) loadDemands({ force: true })
          bumpLinkStatus(selected)
        } else {
          setLinkMsg(r.detail || r.note || ('連結失敗 (HTTP ' + r.httpStatus + ')'))
        }
      })
      .catch((e) => setLinkMsg(e.message))
      .finally(() => setLinkApplyBusy(false))
  }

  if (page === 'schedules') return <SchedulesPage onBack={() => setPage('chat')} />
  if (page === 'settings') return (
    <SettingsPage
      onBack={() => setPage('chat')}
      replyMode={replyMode}
      replyModeBusy={replyModeBusy}
      onReplyModeToggle={onReplyModeToggle}
    />
  )

  return (
    <div className="app-root">
      <header className="topbar">
        <select
          className="sync-days"
          value={syncRange}
          onChange={(e) => setSyncRange(e.target.value)}
          disabled={syncing}
          title="同步最近多少天的聊天紀錄"
        >
          {SYNC_RANGE_OPTIONS.map((o) => (
            <option key={o.value} value={o.value}>{o.label}</option>
          ))}
        </select>
        <button
          className="sync-btn"
          disabled={syncing}
          onClick={onSyncClick}
        >
          {syncing ? '同步中…' : '同步聊天紀錄'}
        </button>
                <label
          className={'ai-reply-switch' + (replyModeBusy ? ' busy' : '')}
          title={
            (replyMode && replyMode.userId)
              ? '開: AI 直接回覆所有客人。關: 其他客人由您手動回覆(AI 只直接回覆您 ' + replyMode.userId + ')。切換後立即生效, 不用重啟。'
              : '開: AI 直接回覆所有客人。關: 其他客人由您手動回覆。切換後立即生效, 不用重啟。'
          }
        >
          <input
            type="checkbox"
            checked={aiAutoReplyOn}
            disabled={replyModeBusy || !replyMode}
            onChange={onReplyModeToggle}
            aria-label="AI 自動回覆"
          />
          <span className="ai-reply-track" aria-hidden="true">
            <span className="ai-reply-thumb" />
          </span>
          <span className="ai-reply-label">AI 自動回覆</span>
          <span className={'ai-reply-state ' + (aiAutoReplyOn ? 'on' : 'off')}>
            {replyMode ? (aiAutoReplyOn ? '開' : '關') : '…'}
          </span>
          {replyModeError && <span className="ai-reply-error">{replyModeError}</span>}
        </label>
        <button
          className="sched-entry"
          onClick={() => setPage('schedules')}
          title="工作排程設定 (LineChat + EPC/mgr 同步)"
        >
          ⚙ 排程
        </button>
        <button
          className="sched-entry"
          onClick={() => setPage('settings')}
          title="聊天頁設定 (AI 回覆/同步/行前通知 gate)"
        >
          ⚙ 設定
        </button>
        {latest && (latest.date || latest.time) && (
          <span className="latest-info" title="chat_history 中最近有訊息的日期與時間">
            最近：{latest.date}
            {(latest.time || latest.hhmm) ? ' ' + (latest.time || latest.hhmm) : ''}
          </span>
        )}
        {lastSyncedAt && (
          <span className="last-synced" title="最後同步時間（events-line-sync / events-line-message-recevied / events-line-synced）">
            最後同步：{fmtDateTime(lastSyncedAt)}
          </span>
        )}
        {syncStatusText && (
          <span className={'sync-status ' + syncTone}>{syncStatusText}</span>
        )}
      </header>
      {demandsOpen && (
      <>
      <div className="drw-scrim" onClick={closeDrawer} />
      <aside className="drw" role="dialog" aria-label="需求單抽屜">
        {billingFor ? (
          <>
            <div className="drw-head">
              <button className="drw-back" onClick={resetBillingView} title="回清單">← 回</button>
              <strong className="drw-title">{'#' + billingFor.dmid + ' 消費明細'}</strong>
              <button
                className="drw-send"
                onClick={onSendBilling}
                disabled={billingBusy || !!billingError || billingSendBusy}
                title="推送消費明細到此需求單的 LineUserId"
              >
                {billingSendBusy ? '傳送中…' : '傳送明細'}
              </button>
              <a className="drw-icon" href={'http://mgr125.u-penghu.tw/demand/item/' + billingFor.dmid} target="_blank" rel="noreferrer" title="mgr125 開啟" aria-label="mgr125 開啟">↗</a>
              <button className="drw-close" onClick={closeDrawer} aria-label="關閉">×</button>
            </div>
            <div className="drw-body drw-detail">
              {billingBusy && <div className="drw-spin"><span /><p>載入中…</p></div>}
              {!billingBusy && billingError && <p className="demands-note err">{billingError}</p>}
              {!billingBusy && billingSendMsg && <p className="demands-note">{billingSendMsg}</p>}
              {!billingBusy && !billingError && <pre className="billing-text">{billingText}</pre>}
            </div>
          </>
        ) : (
          <>
            <div className="drw-head">
              <strong className="drw-title">需求單</strong>
              {demandsData && demandsData.userId && (
                <span className="demands-uid" title="LINE userId (民宿:userId)">{demandsData.composite || demandsData.userId}</span>
              )}
              <span className="drw-spacer" />
              <button className="drw-icon" onClick={() => loadDemands({ force: true })} title="重新整理清單" aria-label="重新整理">↻</button>
              <button className="drw-close" onClick={closeDrawer} aria-label="關閉">×</button>
            </div>
            <div className="drw-body">
              {demandsError && <p className="demands-note err">{demandsError}</p>}
              {!demandsError && demandsBusy && <p className="demands-note">載入中…</p>}
              {demandsData && !demandsData.userId && (
                <p className="demands-note">{demandsData.note || '解析不到 userId (line_user_map 尚無紀錄)'}</p>
              )}
              {demandsData && demandsData.userId && !(demandsData.demands || []).length && (
                <p className="demands-note">此 userId 沒有符合的需求單</p>
              )}
              {(demandsData && demandsData.demands || []).map((d) => (
                <div
                  key={d.dmid}
                  className="demands-row"
                  role="button"
                  tabIndex={0}
                  title="看消費明細"
                  onClick={() => openBilling(d)}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openBilling(d) } }}
                >
                  <span className="demands-dmid">#{d.dmid}</span>
                  <span className="demands-main">{d.contact} <span className="demands-co">{d.company}</span></span>
                  <span className="demands-dates">{d.start}~{d.end}</span>
                  <span className="demands-state">{d.state}</span>
                  <span className="demands-pay">NT${(d.pay_total || 0).toLocaleString()}</span>
                  <a className="demands-mgr" href={'http://mgr125.u-penghu.tw/demand/item/' + d.dmid} target="_blank" rel="noreferrer" title="mgr125 開啟" onClick={(e) => e.stopPropagation()}>↗</a>
                </div>
              ))}
            </div>
          </>
        )}
      </aside>
      </>
      )}
      {ctxMenu && (
        <ChatItemMenu
          chat={ctxMenu.chat}
          person={ctxMenu.chat.person}
          x={ctxMenu.x}
          y={ctxMenu.y}
          status={linkStatus[ctxMenu.chat.id]}
          onClose={closeCtxMenu}
          onSend={menuSend}
          onOpenDemands={() => menuOpenDemands(ctxMenu.chat)}
          onLink={() => menuLink(ctxMenu.chat)}
        />
      )}
      {sendFor && (
        <SendBillingModal
          dmid={sendFor.dmid}
          person={sendFor.person}
          onClose={() => setSendFor(null)}
        />
      )}
      {linkOpen && (
      <div className="lk-overlay" onClick={resetLinkState}>
        <div className="lk-modal" role="dialog" aria-label="手動連結需求單" onClick={(e) => e.stopPropagation()}>
          <div className="lk-head">
            <strong>手動連結需求單</strong>
            <span className="lk-ctx" title="將寫入需求單 LineUserId 的複合值">
              {(detail && detail.person) || ''} ・ {(demandsData && (demandsData.resolvedComposite || demandsData.userId)) || '解析不到 userId'}
            </span>
            <button className="lk-close" onClick={resetLinkState} aria-label="關閉">×</button>
          </div>
          <div className="lk-search">
            <input
              className="lk-input"
              type="search"
              value={linkQuery}
              placeholder="用暱稱 / 姓名 / 電話搜尋需求單"
              onChange={(e) => setLinkQuery(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') onLinkSearch() }}
            />
            <button className="lk-go" onClick={onLinkSearch} disabled={linkBusy}>{linkBusy ? '搜尋中…' : '搜尋'}</button>
          </div>
          <div className="lk-tip">mgr 關鍵字比對較慢: 完整姓名或電話最快, 單一字數可能需数十秒</div>
          <div className="lk-body">
            <div className="lk-list">
              {linkError && <p className="demands-note err">{linkError}</p>}
              {linkBusy && <p className="demands-note">搜尋中…</p>}
              {linkRows && !linkRows.length && <p className="demands-note">沒有符合的需求單</p>}
              {(linkRows || []).map((d) => {
                const comp = (demandsData && demandsData.resolvedComposite) || ''
                const linked = !!d.lineuserid && d.lineuserid === comp
                return (
                  <div
                    key={d.dmid}
                    className={'lk-row' + (linkSel && linkSel.dmid === d.dmid ? ' sel' : '')}
                    role="button"
                    tabIndex={0}
                    onClick={() => onSelectLinkRow(d)}
                    onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelectLinkRow(d) } }}
                  >
                    <span className="demands-dmid">#{d.dmid}</span>
                    <span className="demands-main">{d.contact} <span className="demands-co">{d.company}</span></span>
                    <span className="demands-dates">{d.start}~{d.end}</span>
                    <span className="demands-state">{d.state}</span>
                    {!!d.lineuserid && (linked
                      ? <span className="lk-badge lk-badge-ok">已連結</span>
                      : <span className="lk-badge lk-badge-other" title={d.lineuserid}>已連結·其他</span>)}
                  </div>
                )
              })}
            </div>
            <div className="lk-prev">
              {linkPrevBusy && <p className="demands-note">載入預覽…</p>}
              {!linkPrevBusy && linkPrev && !linkPrev.ok && <p className="demands-note err">{linkPrev.detail || '預覽失敗'}</p>}
              {!linkPrevBusy && linkPrev && linkPrev.ok && (
                <>
                  <div className="lk-line">{linkPrev.contact} <span className="demands-co">{linkPrev.company}</span></div>
                  <div className="lk-line">{linkPrev.travel_start} ~ {linkPrev.travel_end}</div>
                  <div className="lk-line" title="需求單現有的 LineUserId">目前 LineUserId: {linkPrev.lineuserid || '(空)'}</div>
                  <button className="lk-bill" onClick={onLoadLinkBilling} disabled={linkBillingBusy}>{linkBillingBusy ? '明細載入中…' : '看消費明細'}</button>
                  {linkBilling && <pre className="billing-text lk-bill-text">{linkBilling}</pre>}
                  {linkConfirm && (
                    <div className="lk-warn">
                      此單目前連結 {linkPrev.lineuserid}，確定覆蓋為 {(demandsData && demandsData.resolvedComposite) || ''}？
                      <button className="lk-warn-ok" onClick={onLinkApply}>確定覆蓋</button>
                      <button className="lk-warn-no" onClick={() => setLinkConfirm(false)}>取消</button>
                    </div>
                  )}
                </>
              )}
              {linkMsg && <p className={'lk-msg' + (linkMsg.indexOf('已連結') === 0 ? ' ok' : ' err')}>{linkMsg}</p>}
            </div>
          </div>
          <div className="lk-foot">
            <button
              className="lk-apply"
              disabled={!linkSel || linkApplyBusy || !(demandsData && demandsData.resolvedComposite)}
              onClick={onLinkApply}
            >
              {linkApplyBusy ? '連結中…' : '加入連結'}
            </button>
          </div>
        </div>
      </div>
      )}
      <div className="app">
      {sidebarOpen && (
      <aside className="sidebar" style={isMobile ? undefined : { width: sidebarWidth }}>
        <div className="sidebar-header">
          <strong>歷史聊天清單</strong>
          <button
            className="panel-collapse"
            onClick={() => setSidebarOpen(false)}
            title="收合對話清單"
            aria-label="收合對話清單"
          >
            {isMobile ? '✕' : '«'}
          </button>
        </div>
        <div className="filter-bar">
          <select
            className="account-select"
            value={account}
            onChange={(e) => setAccount(e.target.value)}
          >
            <option value="">全部帳號</option>
            {accounts.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
          <input
            className="search-input"
            type="search"
            placeholder="搜尋對話對象 / 帳號"
            value={queryInput}
            onChange={(e) => setQueryInput(e.target.value)}
          />
        </div>
        <div className="filter-bar checkin-bar">
          <button
            className={'ci-toggle' + (checkinActive ? ' on' : '')}
            onClick={toggleCheckin}
            title="篩選某日入住且有需求單的旅客"
          >
            入住
          </button>
          {checkinActive && (
            <>
              <input
                className="ci-date"
                type="date"
                value={checkinDate}
                onChange={(e) => setCheckinDate(e.target.value)}
              />
              <button
                className="ci-clear"
                onClick={toggleCheckin}
                title="關閉入住篩選"
                aria-label="關閉入住篩選"
              >
                ×
              </button>
            </>
          )}
        </div>
        {checkinActive && (
          <>
            <div className="ci-summary">{checkinSummaryText()}</div>
            {checkinData && (checkinData.unmatched || []).length > 0 && (
              <div className="ci-unmatched">
                <div className="ci-unmatched-head">
                  未匹配 ({checkinData.unmatched.length})
                </div>
                {checkinData.unmatched.map((u) => (
                  <div className="ci-unmatched-row" key={u.dmid} title={u.lineuserid || ''}>
                    <span>#{u.dmid} {u.contact}・{u.company}</span>
                    <span className="ci-unmatched-why">
                      {u.error || (u.lineuserid ? '找不到聊天檔' : '無 LineUserId')}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
        {error && <p className="error">{error}</p>}
        <div className="list-scroll" ref={scrollRef} onScroll={onListScroll}>
          {loadingFirst && <p className="hint">載入中…</p>}
          {!loadingFirst && visibleChats.length === 0 && (
            <p className="hint">沒有符合的對話</p>
          )}
          <ul className="chat-list">
            {visibleChats.map((chat) => (
              <li key={chat.id}>
                <button
                  className={'chat-item' + (selected === chat.id ? ' active' : '') + (chat.Unread ? ' unread' : '')}
                  onClick={() => {
                    if (longPressRef.current.fired) { longPressRef.current.fired = false; return }
                    selectChat(chat.id)
                  }}
                  onTouchStart={(e) => startLongPress(chat, e)}
                  onTouchMove={moveLongPress}
                  onTouchEnd={cancelLongPress}
                  onTouchCancel={cancelLongPress}
                  onContextMenu={(e) => { e.preventDefault(); openCtxMenu(chat, e.clientX, e.clientY) }}
                >
                  <span className="chat-links">
                    {renderLinkBadges(chat)}
                    <span
                      className="chat-more"
                      title="更多動作 (長按/右鍵)"
                      onClick={(e) => {
                        e.stopPropagation()
                        const r = e.currentTarget.getBoundingClientRect()
                        openCtxMenu(chat, r.right, r.bottom)
                      }}
                    >
                      ⋯
                    </span>
                  </span>
                  <span className="chat-person">
                    {chat.person}
                    {chat.Unread && (
                      <span className="unread-dot" title="未讀" aria-label="未讀" />
                    )}
                  </span>
                  <span className="chat-meta">
                    {chat.account}・{chat.startDate} ~ {chat.endDate}・{chat.totalMessages} 則{checkinByFile[chat.id] ? '・入住 #' + checkinByFile[chat.id].dmid : ''}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {checkinActive && checkinData && checkinRestCount > 0 && (
            <p className="hint ci-rest">
              {checkinRestCount} 筆在更深頁，捲動載入
            </p>
          )}
          {!loadingFirst && chats.length > 0 && (
            <div className="list-footer">
              {loadingMore
                ? '載入中…'
                : hasMore
                  ? '往下捲動載入更多'
                  : '已全部載入（共 ' + total + ' 則）'}
            </div>
          )}
        </div>
      </aside>
      )}
      {!isMobile && sidebarOpen && (
        <div
          className="resizer"
          onPointerDown={startResize}
          role="separator"
          aria-orientation="vertical"
        />
      )}
      <main className="chat-panel">
        {!selected && <p className="placeholder">請選擇左側的對話</p>}
        {loadingDetail && <p className="placeholder">載入中…</p>}
        {detail && (
          <ChatMessages
            data={detail}
            pickRange={pickRange}
            pickedIdx={pickedIdx}
            rangeLo={rangeLo}
            rangeHi={rangeHi}
            onPick={onPickMessage}
            onOpenDemands={onDemandsToggle}
            onLinkClick={openLinkModal}
            demandsCount={(demandsData && demandsData.demands || []).length}
            demandsOpen={demandsOpen}
          />
        )}
        {detail && (
          <div className="composer">
            {sendMsg && <div className={'send-status ' + sendMsg.type}>{sendMsg.text}</div>}
            <div className="composer-row">
              <textarea
                className="composer-input"
                value={draft}
                placeholder={'輸入要傳送给 ' + detail.person + ' 的訊息（Enter 換行，按「傳送」按鈕發送）'}
                rows={2}
                disabled={sending}
                onChange={(e) => setDraft(e.target.value)}
              />
              <button
                className="composer-send"
                onClick={() => handleSend()}
                disabled={sending || !draft.trim()}
              >
                {sending ? '傳送中…' : '傳送'}
              </button>
            </div>
            {sending && (
              <p className="composer-hint">
                正在開啟 LINE 並進入「{detail.person}」聊天室傳送，請看瀏覽器視窗…
              </p>
            )}
          </div>
        )}
      </main>
      {analysisOpen && (
        <>
          {!isMobile && (
            <div
              className="analysis-resizer"
              onPointerDown={startAnalysisResize}
              role="separator"
              aria-orientation="vertical"
            />
          )}
          <aside className="analysis-panel" style={isMobile ? undefined : { width: analysisWidth }}>
            <header className="analysis-header">
              <strong>聊天紀錄分析</strong>
              {analysisHistory.length > 1 && (
                <div className="analysis-nav">
                  <button
                    className="analysis-nav-btn"
                    onClick={() => gotoHistory(-1)}
                    disabled={analysisIndex <= 0}
                    title="上一則分析"
                  >
                    ‹
                  </button>
                  <span className="analysis-nav-count">
                    {analysisIndex + 1}/{analysisHistory.length}
                  </span>
                  <button
                    className="analysis-nav-btn"
                    onClick={() => gotoHistory(1)}
                    disabled={analysisIndex >= analysisHistory.length - 1}
                    title="下一則分析"
                  >
                    ›
                  </button>
                </div>
              )}
              <button
                className="analysis-collapse"
                onClick={() => setAnalysisOpen(false)}
                title="收合分析面板"
                aria-label="收合分析面板"
              >
                {isMobile ? '✕' : '»'}
              </button>
            </header>
            <div className="analysis-tabs" role="tablist">
              <button
                role="tab"
                aria-selected={analysisTab === 'result'}
                className={'analysis-tab' + (analysisTab === 'result' ? ' active' : '')}
                onClick={() => setAnalysisTab('result')}
              >
                分析結果
              </button>
              <button
                role="tab"
                aria-selected={analysisTab === 'reply'}
                className={'analysis-tab' + (analysisTab === 'reply' ? ' active' : '')}
                onClick={() => setAnalysisTab('reply')}
              >
                建議回覆
              </button>
            </div>
            <div className="analysis-body">
              {analysisTab === 'result' ? (
                <>
                  {analysisLoading && (
                    <p className="analysis-hint">分析中…（呼叫 vLLM，可能需數十秒）</p>
                  )}
                  {!analysisLoading && analysisError && (
                    <p className="analysis-error">{analysisError}</p>
                  )}
                  {!analysisLoading && !analysisError && analysisResult && (
                    <>
                      <AnalysisView data={analysisResult} />
                      {analysisResult.parse_ok !== false && (
                        <div className="suggest-bar">
                          <button
                            className="suggest-run"
                            onClick={handleSuggest}
                            disabled={suggestLoading}
                            title="依問題分類與對應的參考文檔, 請模型擬出建議回覆"
                          >
                            {suggestLoading ? '推算中…' : '推算回覆'}
                          </button>
                          {suggestError && !suggestResult && (
                            <p className="analysis-error">{suggestError}</p>
                          )}
                        </div>
                      )}
                    </>
                  )}
                  {!analysisLoading && !analysisError && !analysisResult && (
                    <p className="analysis-hint">選擇對話後按「分析」，分析內容將顯示於此。</p>
                  )}
                </>
              ) : (
                <>
                  <div className="suggest-content">
                    {!suggestLoading && suggestResult && suggestResult.parse_ok !== false && lastCustomerMsg && (
                      <div className="suggest-question">
                        <div className="analysis-section-title">詢問的最後訊息</div>
                        <p className="suggest-question-text">{lastCustomerMsg.content}</p>
                      </div>
                    )}
                    {suggestLoading && (
                      <p className="analysis-hint">推算中…（呼叫 vLLM，可能需數十秒）</p>
                    )}
                    {!suggestLoading && suggestError && !suggestResult && (
                      <p className="analysis-error">{suggestError}</p>
                    )}
                    {!suggestLoading && !suggestResult && (
                      <p className="analysis-hint">
                        {analysisResult
                          ? '在「分析結果」按「推算回覆」，建議回覆將顯示於此。'
                          : '請先完成分析，再推算建議回覆。'}
                      </p>
                    )}
                    {!suggestLoading && suggestResult && suggestResult.parse_ok === false && (
                      <>
                        <p className="analysis-error">無法解析模型回應</p>
                        <pre className="analysis-content">{suggestResult.raw || '（模型回覆為空）'}</pre>
                        {suggestResult.debug_file && (
                          <p className="analysis-hint">已存檔供檢查：{suggestResult.debug_file}</p>
                        )}
                      </>
                    )}
                    {!suggestLoading && suggestResult && suggestResult.parse_ok !== false && (
                      <>
                        <p className="suggest-reply">{suggestResult.reply}</p>
                        {suggestResult.basis && suggestResult.basis.length > 0 && (
                          <>
                            <div className="analysis-section-title">依據</div>
                            <ul className="suggest-basis">
                              {suggestResult.basis.map((b, i) => (
                                <li key={i}>{b}</li>
                              ))}
                            </ul>
                          </>
                        )}
                        {suggestResult.caveat && (
                          <p className="suggest-caveat">發送前請先確認：{suggestResult.caveat}</p>
                        )}
                        {Array.isArray(suggestResult.references) && suggestResult.references.length > 0 && (
                          <p className="analysis-hint">
                            參考文檔：
                            {suggestResult.references
                              .map((r) => {
                                if (!r.file) return r.category + '（無對應文檔）'
                                if (!r.chars) return r.file + '（空檔）'
                                return r.file
                              })
                              .join('、')}
                          </p>
                        )}
                      </>
                    )}
                  </div>
                  {!suggestLoading && suggestResult && suggestResult.parse_ok !== false && (
                    <footer className="suggest-actions">
                      <button className="suggest-btn primary" onClick={sendReplyDirect} disabled={sending} title="把建議回覆貼上並立即傳送">
                        {sending ? '傳送中…' : '直接回覆'}
                      </button>
                      <button className="suggest-btn" onClick={fillComposer}>
                        填入訊息框
                      </button>
                      <button className="suggest-btn" onClick={copyReply}>
                        複製
                      </button>
                    </footer>
                  )}
                </>
              )}
            </div>
            <div className="analysis-footer">
              <div className="analysis-tools">
                <label
                  className={'analysis-switch' + (pickRange ? ' on' : '')}
                  title="開: 可在聊天紀錄點選兩則訊息，只分析這段區間。關: 點訊息無作用。"
                >
                  <input
                    type="checkbox"
                    checked={!!pickRange}
                    disabled={!detail}
                    onChange={togglePickRange}
                    aria-label="範圍選取"
                  />
                  <span className="sched-switch-track" aria-hidden="true">
                    <span className="sched-switch-thumb" />
                  </span>
                  <span className="analysis-switch-label">範圍選取</span>
                  <span className={'analysis-switch-state ' + (pickRange ? 'on' : 'off')}>
                    {pickRange ? '開' : '關'}
                  </span>
                </label>
                {hasPick && (
                  <button className="analysis-clear" onClick={() => setPicked([])}>
                    清除選取
                  </button>
                )}
              </div>
              {pickRange && (
                <p className="analysis-range">
                  {rangeText || '點選 1 則=分析該則以前(含本則)；再點 1 則=只分析兩則之間'}
                </p>
              )}
              <div className="analysis-run-row">
                <button
                  className="analysis-run"
                  onClick={handleAnalyze}
                  disabled={!selected || analysisLoading}
                >
                  {analysisLoading
                    ? '分析中…'
                    : picked.length === 1
                      ? '分析至此訊息'
                      : picked.length === 2
                        ? '分析選取區間'
                        : '分析'}
                </button>
                <button
                  className="analysis-run combined"
                  onClick={handleAnalyzeSuggest}
                  disabled={!selected || analysisLoading}
                  title="一次跑完分析與建議回覆"
                >
                  {analysisLoading ? '進行中…' : '分析＋推論'}
                </button>
              </div>
            </div>
          </aside>
        </>
      )}

      {isMobile && (sidebarOpen || analysisOpen) && (
        <div className="scrim" onClick={closeOverlays} />
      )}
      </div>
    </div>
  )
}

function ChatMessages({ data, pickRange = false, pickedIdx = [], rangeLo = -1, rangeHi = -1, onPick, onOpenDemands, demandsCount = 0, demandsOpen = false, onLinkClick }) {
  const messagesRef = useRef(null)
  const stickBottomRef = useRef(true) // 是否停留在底部附近(剛載入時為 true)
  let lastDate = ''

  // 切換對話時預設捲動到最下方，讓頁面看到最新的聊天紀錄
  useEffect(() => {
    const el = messagesRef.current
    if (!el) return
    stickBottomRef.current = true // 切換對話重新貼底
    const toBottom = () => {
      if (stickBottomRef.current) el.scrollTop = el.scrollHeight
    }
    toBottom()
    let raf = requestAnimationFrame(toBottom)
    // 圖片/貼圖會在載入後才決定高度，載入完成時再次捲到底，確保真正到最底
    const handlers = []
    el.querySelectorAll('img').forEach((img) => {
      if (img.complete) return
      const h = () => {
        if (!stickBottomRef.current) return // 使用者已往上捲動: 不再打斷
        toBottom()
        cancelAnimationFrame(raf)
        raf = requestAnimationFrame(toBottom)
      }
      img.addEventListener('load', h)
      img.addEventListener('error', h)
      handlers.push([img, h])
    })
    return () => {
      cancelAnimationFrame(raf)
      handlers.forEach(([img, h]) => {
        img.removeEventListener('load', h)
        img.removeEventListener('error', h)
      })
    }
  }, [data])

  // 使用者捲動時更新是否貼底: 偏離底部即解除鎖底
  function onMessagesScroll() {
    const el = messagesRef.current
    if (!el) return
    const fromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    stickBottomRef.current = fromBottom <= 64
  }

  return (
    <>
      <header className="chat-header">
        <strong>{data.person}</strong>
        <span className="chat-account">{data.account}</span>
        <button
          className={'demands-btn' + (demandsOpen ? ' open' : '')}
          disabled={demandsCount === 0}
          onClick={onOpenDemands}
          title={demandsCount === 0 ? '此客人目前沒有 mgr 需求單' : '此客人的 mgr 需求單(由 line_user_map 解析 LINE userId 比對)'}
        >
          {'需求單' + (demandsCount > 0 ? ' · ' + demandsCount : '')}
        </button>
        <button
          className="link-btn"
          onClick={onLinkClick}
          title="用暱稱/關鍵字搜尋需求單, 手動連結到這個聊天的 LineUserId"
        >
          +
        </button>
      </header>
      <div className="messages" ref={messagesRef} onScroll={onMessagesScroll}>
        {data.messages.map((msg, i) => {
          const showDate = msg.date !== lastDate
          lastDate = msg.date
          const mine = msg.sender === data.account
          const urls = (msg.image_urls && msg.image_urls.length
            ? msg.image_urls
            : splitImageUrls(msg.image_url).map((u) => u.trim()).filter(Boolean))
          const hasText = !!(msg.content && String(msg.content).trim())
          const isStickerOnly = msg.type === 'sticker' && !!msg.sticker_url && !hasText
          return (
            <div
              key={i}
              className={
                pickRange
                  ? 'msg-selectable' +
                    (pickedIdx.includes(i) ? ' msg-picked' : '') +
                    (rangeLo !== -1 && i >= rangeLo && i <= rangeHi ? ' msg-inrange' : '')
                  : ''
              }
              onClick={
                pickRange
                  ? () => onPick({ index: i, date: msg.date, time: msg.time })
                  : undefined
              }
            >
              {showDate && <div className="date-divider">{msg.date}</div>}
              <div className={'bubble-row' + (mine ? ' mine' : '')}>
                <div className="bubble-col">
                  {pickRange && pickedIdx.includes(i) && (
                    <span className="msg-order">{pickedIdx.indexOf(i) + 1}</span>
                  )}
                  {!mine && <div className="sender">{msg.sender}</div>}
                  <div className={'bubble' + (msg.type !== 'text' ? ' media' : '') + (isStickerOnly ? ' sticker' : '')}>
                    {msg.type === 'sticker' && msg.sticker_url ? (
                      <img
                        className="sticker"
                        src={msg.sticker_url}
                        alt={msg.sticker_info || '貼圖'}
                        title={msg.sticker_info || '貼圖'}
                      />
                    ) : null}
                    {msg.type === 'image' ? (
                      <span className="image-stack">
                        {urls.map((src2, k) => (
                          <img
                            key={k}
                            className="photo"
                            src={src2}
                            loading="lazy"
                            alt={msg.image_info || '圖片'}
                            title={msg.image_info || ''}
                          />
                        ))}
                      </span>
                    ) : null}
                    {msg.type === 'image' && msg.image_info ? (
                      <span className="image-caption">{msg.image_info}</span>
                    ) : null}
                    <span className="bubble-text">{msg.content}</span>
                    <span className="bubble-time">{msg.time}</span>
                  </div>
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </>
  )
}

function parseMarkdownTable(md) {
  if (!md || typeof md !== 'string') return null
  const lines = md.split('\n').map((l) => l.trim()).filter((l) => l.startsWith('|'))
  if (lines.length < 2) return null
  const cells = (l) => l.replace(/^\|/, '').replace(/\|\s*$/, '').split('|').map((c) => c.trim())
  const header = cells(lines[0])
  const isSep = (l) => l.includes('-') && /^\|?[\s:|-]+\|?$/.test(l)
  const rows = lines.slice(1).filter((l) => !isSep(l)).map(cells)
  return header.length ? { header, rows } : null
}

function AnalysisView({ data }) {
  if (!data) return null
  if (data.parse_ok === false) {
    return (
      <>
        {data.range && (
          <p className="analysis-excerpt">
            擷取區間：{data.range.label || data.range.from + ' ~ ' + data.range.to}（
            {data.range.count}/{data.range.total} 則）
          </p>
        )}
        <div className="analysis-status">
          <span className="analysis-badge bad">無法解析模型回應</span>
        </div>
        <pre className="analysis-content">{data.raw || '（模型回覆為空）'}</pre>
        {data.debug_file && (
          <p className="analysis-hint">已存檔供檢查：{data.debug_file}</p>
        )}
      </>
    )
  }
  const waiting = data.final_status === '等待回覆'
  const table = parseMarkdownTable(data.summary)
  return (
    <>
      {data.range && (
        <p className="analysis-excerpt">
          擷取區間：{data.range.label || data.range.from + ' ~ ' + data.range.to}（
          {data.range.count}/{data.range.total} 則）
        </p>
      )}
      <div className="analysis-status">
        <span className="analysis-label">最後狀態</span>
        <span className={'analysis-badge ' + (waiting ? 'wait' : 'done')}>{data.final_status}</span>
        {data.top_category && (
          <span className="analysis-top">最相近：{data.top_category.category}（{data.top_category.score}）</span>
        )}
      </div>
      {waiting && data.pending_question && (
        <p className="analysis-pending">待回覆：{data.pending_question}</p>
      )}
      {table && (
        <>
          <div className="analysis-section-title">摘要</div>
          <table className="analysis-table">
            <thead>
              <tr>{table.header.map((h, i) => (<th key={i}>{h}</th>))}</tr>
            </thead>
            <tbody>
              {table.rows.map((r, ri) => (
                <tr key={ri}>{table.header.map((_, ci) => (<td key={ci}>{r[ci] || ''}</td>))}</tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {!table && data.summary && (
        <>
          <div className="analysis-section-title">摘要</div>
          <pre className="analysis-content">{data.summary}</pre>
        </>
      )}
      {waiting && Array.isArray(data.classification) && data.classification.length > 0 && (
        <>
          <div className="analysis-section-title">問題分類（0-100 相近度）</div>
          <ul className="classification-list">
            {data.classification.map((c) => (
              <li key={c.category} className="classification-item">
                <div className="classification-row">
                  <span className="classification-name">{c.category}</span>
                  <span className="classification-score">{c.score}</span>
                </div>
                <div className="classification-bar">
                  <div
                    className="classification-bar-fill"
                    style={{ width: Math.max(0, Math.min(100, c.score)) + '%' }}
                  />
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  )
}

export default App





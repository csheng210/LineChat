import { useEffect, useState } from 'react'
import { getChatDemands, getBillingPreview, sendDemandBilling } from './api'

function todayStr() {
  const d = new Date()
  const p = (n) => String(n).padStart(2, '0')
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
}

// 聊天項目長按/右鍵/⋯ 的 popover 選單。
// 動作: 傳送行前通知 (編輯後再送) / 查看需求單明細 / 連結需求單。
export default function ChatItemMenu({ chat, person, x, y, status, onClose, onSend, onOpenDemands, onLink }) {
  const [rows, setRows] = useState(null)   // 未來需求單 (end >= 今天)
  const [showFuture, setShowFuture] = useState(false)

  useEffect(() => {
    let dead = false
    getChatDemands(chat.id)
      .then((r) => {
        if (dead) return
        const t = todayStr()
        const list = (r.demands || []).filter((d) => (d.end || '9999-12-31') >= t)
        setRows(list)
      })
      .catch(() => { if (!dead) setRows([]) })
    return () => { dead = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chat.id])

  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const hasUid = !!(status && status.userId)
  const isMobile = window.innerWidth <= 860
  const W = isMobile ? 320 : 250
  const H = rows && rows.length > 1 ? 120 + rows.length * 34 : 190
  const left = Math.max(8, Math.min(x, window.innerWidth - W - 8))
  const top = Math.max(8, Math.min(y, window.innerHeight - H - 8))

  const futureCount = (rows || []).length

  return (
    <div className="ctxm-backdrop" onClick={onClose}>
      <div className="ctxm" style={{ left, top }} role="menu" aria-label="聊天動作" onClick={(e) => e.stopPropagation()}>
        <div className="ctxm-head">{person || chat.person}</div>
        {hasUid ? (
          rows == null ? (
            <div className="ctxm-item disabled">載入需求單…</div>
          ) : futureCount === 0 ? (
            <div className="ctxm-item disabled" title="沒有未來(未結束)的需求單">傳送行前通知 (無未來需求單)</div>
          ) : futureCount === 1 ? (
            <button className="ctxm-item" role="menuitem" onClick={() => onSend(rows[0])}>
              傳送行前通知 <span className="ctxm-sub">#{rows[0].dmid} {rows[0].start}~{rows[0].end}</span>
            </button>
          ) : (
            <>
              <button className="ctxm-item" role="menuitem" onClick={() => setShowFuture((v) => !v)}>
                傳送行前通知 <span className="ctxm-sub">{futureCount} 筆未來需求單</span>
                <span className="ctxm-arrow">{showFuture ? '▾' : '▸'}</span>
              </button>
              {showFuture && rows.map((d) => (
                <button key={d.dmid} className="ctxm-item ctxm-child" role="menuitem" onClick={() => onSend(d)}>
                  #{d.dmid} {d.contact} <span className="ctxm-sub">{d.start}~{d.end}</span>
                </button>
              ))}
            </>
          )
        ) : (
          <div className="ctxm-item disabled" title="此聊天尚無 LineUserId">傳送行前通知 (無 LineUserId)</div>
        )}
        {hasUid && rows && rows.length > 0 && (
          <button className="ctxm-item" role="menuitem" onClick={onOpenDemands}>
            查看需求單明細
          </button>
        )}
        {hasUid && (
          <button className="ctxm-item" role="menuitem" onClick={onLink}>
            連結需求單
          </button>
        )}
      </div>
    </div>
  )
}

// 編輯後再送: 預填自動組稿, 可修改, 送出走 send-billing (gate 控管)
export function SendBillingModal({ dmid, person, onClose }) {
  const [prev, setPrev] = useState(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(true)
  const [sending, setSending] = useState(false)
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')

  useEffect(() => {
    let dead = false
    setBusy(true)
    getBillingPreview(dmid)
      .then((r) => {
        if (dead) return
        setPrev(r)
        if (r.ok) setText(r.message || '')
        else setErr(r.detail || ('預覽失敗 (HTTP ' + r.httpStatus + ')'))
      })
      .catch((e) => { if (!dead) setErr(e.message) })
      .finally(() => { if (!dead) setBusy(false) })
    return () => { dead = true }
  }, [dmid])

  const gateOff = !!(prev && prev.gate && !prev.gate.enabled)

  const doSend = () => {
    if (sending || busy) return
    setSending(true)
    setMsg('')
    sendDemandBilling(dmid, text)
      .then((r) => {
        if (r.ok) {
          setMsg('已傳送 -> ' + (r.lineuserid || ''))
          window.setTimeout(onClose, 1600)
        } else {
          setErr(r.detail || ('傳送失敗 (HTTP ' + r.httpStatus + ')'))
        }
      })
      .catch((e) => setErr(e.message))
      .finally(() => setSending(false))
  }

  return (
    <div className="sbm-backdrop" onClick={onClose}>
      <div className="sbm" role="dialog" aria-label="傳送行前通知" onClick={(e) => e.stopPropagation()}>
        <div className="sbm-head">
          <strong>{'#' + dmid + ' 行前通知'}</strong>
          <span className="sbm-sub">{person || ''}{prev && prev.travel_start ? ' ・ ' + prev.travel_start + '~' + (prev.travel_end || '') : ''}</span>
          <span className="sbm-spacer" />
          <button className="sbm-close" onClick={onClose} aria-label="關閉">×</button>
        </div>
        {prev && prev.lineuserid && (
          <div className="sbm-uid" title="推送目標">LINE: {prev.lineuserid}</div>
        )}
        {busy && <p className="sbm-note">組稿中…</p>}
        {!busy && err && !prev?.ok && <p className="sbm-note err">{err}</p>}
        {prev && prev.ok && (
          <>
            {gateOff && <p className="sbm-note err">gate 停用 (enabled=false): 無法推送, 請先在 gate.json 開啟</p>}
            <textarea
              className="sbm-text"
              value={text}
              rows={14}
              onChange={(e) => setText(e.target.value)}
              aria-label="訊息內容"
            />
            {msg && <p className="sbm-note ok">{msg}</p>}
            {err && <p className="sbm-note err">{err}</p>}
            <div className="sbm-foot">
              <button className="sbm-cancel" onClick={onClose} disabled={sending}>取消</button>
              <button className="sbm-send" onClick={doSend} disabled={sending || gateOff || !text.trim()}>
                {sending ? '傳送中…' : '送出'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
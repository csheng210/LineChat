import { useEffect, useState } from 'react'
import { getSettings, saveSettings, getPretripGate, savePretripGate } from './api'

// 與 App.jsx SYNC_RANGE_OPTIONS 同值 (前端同步範圍)
const RANGE_OPTIONS = [
  { value: 'last', label: '從上次同步' },
  { value: '1', label: '1天' },
  { value: '2', label: '2天' },
  { value: '3', label: '3天' },
  { value: '7', label: '一週' },
  { value: '30', label: '一個月' },
  { value: '60', label: '二個月' },
]

export default function SettingsPage({ onBack, replyMode, replyModeBusy, onReplyModeToggle }) {
  const [settings, setSettings] = useState(null)
  const [daysDraft, setDaysDraft] = useState('')
  const [rangeDraft, setRangeDraft] = useState('2')
  const [methodDraft, setMethodDraft] = useState('web')
  const [gate, setGate] = useState(null)
  const [allowDraft, setAllowDraft] = useState('')
  const [busy, setBusy] = useState('')
  const [msgs, setMsgs] = useState({})

  const load = () => {
    getSettings().then((r) => {
      if (r && r.nightlyDays != null) {
        setSettings(r)
        setDaysDraft(String(r.nightlyDays))
        setRangeDraft(r.syncDefaultRange || '2')
        if (r.pretripMethod) setMethodDraft(r.pretripMethod)
      }
    })
    getPretripGate().then((g) => {
      if (g && g.enabled !== undefined) {
        setGate(g)
        setAllowDraft((g.allow || []).join('\n'))
      }
    })
  }

  useEffect(() => { load() }, [])

  const flash = (sec, type, text) => {
    setMsgs((p) => ({ ...p, [sec]: { type, text } }))
    window.setTimeout(() => {
      setMsgs((p) => {
        const q = { ...p }
        delete q[sec]
        return q
      })
    }, 3500)
  }

  const aiOn = replyMode ? replyMode.sendOnlySpecialUser === false : true

  const doSaveSync = async () => {
    const d = parseInt(daysDraft, 10)
    if (!d || d < 1 || d > 30) { flash('sync', 'err', '天數須為 1~30'); return }
    setBusy('sync')
    try {
      const r = await saveSettings({ nightlyDays: d })
      if (r.ok) { setSettings(r); flash('sync', 'ok', '已儲存 (夜間同步每輪現讀)') }
      else flash('sync', 'err', r.detail || ('HTTP ' + r.httpStatus))
    } catch (e) { flash('sync', 'err', e.message) }
    finally { setBusy('') }
  }

  const doSaveRange = async () => {
    setBusy('range')
    try {
      const r = await saveSettings({ syncDefaultRange: rangeDraft })
      if (r.ok) { setSettings(r); flash('range', 'ok', '已儲存') }
      else flash('range', 'err', r.detail || ('HTTP ' + r.httpStatus))
    } catch (e) { flash('range', 'err', e.message) }
    finally { setBusy('') }
  }

  const doSaveMethod = async () => {
    setBusy('method')
    try {
      const r = await saveSettings({ pretripMethod: methodDraft })
      if (r.ok) { setSettings(r); flash('method', 'ok', '傳送方式已儲存') }
      else flash('method', 'err', r.detail || ('HTTP ' + r.httpStatus))
    } catch (e) { flash('method', 'err', e.message) }
    finally { setBusy('') }
  }

  const parsedAllow = () => allowDraft.split('\n').map((s) => s.trim()).filter(Boolean)

  const doSaveGate = async () => {
    setBusy('gate')
    try {
      const r = await savePretripGate({ enabled: gate.enabled, allow_all: gate.allow_all, allow: parsedAllow() })
      if (r.ok) { setGate(r); flash('gate', 'ok', 'gate 已儲存') }
      else flash('gate', 'err', r.detail || ('HTTP ' + r.httpStatus))
    } catch (e) { flash('gate', 'err', e.message) }
    finally { setBusy('') }
  }

  const gateQuick = async (field, val) => {
    setBusy('gate')
    try {
      const next = { ...gate, [field]: val }
      const r = await savePretripGate(next)
      if (r.ok) { setGate(r); flash('gate', 'ok', field === 'enabled' ? (val ? '行前通知: 開' : '行前通知: 關') : (val ? 'allow_all: 開' : 'allow_all: 關')) }
      else flash('gate', 'err', r.detail || ('HTTP ' + r.httpStatus))
    } catch (e) { flash('gate', 'err', e.message) }
    finally { setBusy('') }
  }

  return (
    <div className="sched-page">
      <header className="sched-head">
        <button className="sched-back" onClick={onBack} title="回聊天頁">← 回</button>
        <strong className="sched-title">設定</strong>
        <span className="sched-spacer" />
        <button className="sched-refresh" onClick={load} title="重新整理">↻ 重新整理</button>
      </header>

      <div className="set-grid">
        {/* AI 自動回覆 */}
        <div className="sched-card">
          <div className="sched-card-head">
            <span className="sched-name">AI 自動回覆</span>
            <span className={'sched-state ' + (aiOn ? 'on' : 'off')}>{replyMode ? (aiOn ? '開' : '關') : '…'}</span>
          </div>
          <p className="sched-desc">
            開: AI 直接回覆所有客人。關: 其他客人由您手動回覆 (AI 只直接回覆您)。與 topbar 開關同步。
          </p>
          <div className="set-row">
            <label className="sched-switch">
              <input
                type="checkbox"
                checked={aiOn}
                disabled={replyModeBusy || !replyMode}
                onChange={onReplyModeToggle}
                aria-label="AI 自動回覆"
              />
              <span className="sched-switch-track" aria-hidden="true"><span className="sched-switch-thumb" /></span>
              <span className="sched-switch-label">啟用</span>
            </label>
          </div>
        </div>

        {/* 夜間同步天數 */}
        <div className="sched-card">
          <div className="sched-card-head">
            <span className="sched-name">夜間聊天同步</span>
          </div>
          <p className="sched-desc">每天 02:00 同步的回看天數 (1~30), 夜間排程每輪現讀。</p>
          <div className="set-row">
            <span className="set-label">回看天數</span>
            <input
              className="sched-time-input num"
              type="number"
              min="1"
              max="30"
              value={daysDraft}
              disabled={busy === 'sync'}
              onChange={(e) => setDaysDraft(e.target.value)}
              aria-label="回看天數"
            />
            <button className="sched-time-save" disabled={busy === 'sync' || !settings} onClick={doSaveSync}>儲存</button>
          </div>
          {msgs.sync && <p className={'sched-err' + (msgs.sync.type === 'ok' ? ' ok' : '')}>{msgs.sync.text}</p>}
        </div>

        {/* 同步範圍預設 */}
        <div className="sched-card">
          <div className="sched-card-head">
            <span className="sched-name">同步範圍預設值</span>
          </div>
          <p className="sched-desc">聊天頁「同步聊天紀錄」下拉選單的預設選項。</p>
          <div className="set-row">
            <select
              className="set-select"
              value={rangeDraft}
              disabled={busy === 'range'}
              onChange={(e) => setRangeDraft(e.target.value)}
              aria-label="同步範圍預設"
            >
              {RANGE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <button className="sched-time-save" disabled={busy === 'range' || !settings} onClick={doSaveRange}>儲存</button>
          </div>
          {msgs.range && <p className={'sched-err' + (msgs.range.type === 'ok' ? ' ok' : '')}>{msgs.range.text}</p>}
        </div>

        {/* 行前通知傳送方式 */}
        <div className="sched-card set-wide">
          <div className="sched-card-head">
            <span className="sched-name">行前通知 傳送方式</span>
            <span className={'sched-state ' + (methodDraft === 'web' ? 'on' : 'off')}>
              {methodDraft === 'web' ? 'WEB' : 'Push'}
            </span>
          </div>
          <p className="sched-desc">
            行前通知與手動「傳送消費明細」的傳送通道。
            WEB: 透過 LINE 網頁傳送 (Playwright)，解析不到好友或傳送失敗時直接報告，不自動改用 Push。
            Push: 走 LINE Messaging API。
          </p>
          <div className="set-row">
            <select
              className="set-select"
              value={methodDraft}
              disabled={busy === 'method'}
              onChange={(e) => setMethodDraft(e.target.value)}
              aria-label="傳送方式"
            >
              <option value="web">WEB (LINE 網頁)</option>
              <option value="push">Push (Messaging API)</option>
            </select>
            <button className="sched-time-save" disabled={busy === 'method' || !settings} onClick={doSaveMethod}>儲存</button>
          </div>
          {msgs.method && <p className={'sched-err' + (msgs.method.type === 'ok' ? ' ok' : '')}>{msgs.method.text}</p>}
        </div>

        {/* 行前通知 gate */}
        <div className="sched-card set-wide">
          <div className="sched-card-head">
            <span className="sched-name">行前通知 gate</span>
            <span className={'sched-state ' + (gate && gate.enabled ? 'on' : 'off')}>{gate ? (gate.enabled ? '開' : '關') : '…'}</span>
          </div>
          <p className="sched-desc">
            控制自動行前通知與手動「傳送明細」: 總開關 + allow_all + 允許清單 (每行一個「民宿:userId」或 userId)。
          </p>
          {gate && (
            <>
              <div className="set-row">
                <label className="sched-switch">
                  <input type="checkbox" checked={!!gate.enabled} disabled={busy === 'gate'} onChange={(e) => gateQuick('enabled', e.target.checked)} aria-label="gate 總開關" />
                  <span className="sched-switch-track" aria-hidden="true"><span className="sched-switch-thumb" /></span>
                  <span className="sched-switch-label">總開關</span>
                </label>
                <label className="sched-switch">
                  <input type="checkbox" checked={!!gate.allow_all} disabled={busy === 'gate'} onChange={(e) => gateQuick('allow_all', e.target.checked)} aria-label="allow_all" />
                  <span className="sched-switch-track" aria-hidden="true"><span className="sched-switch-thumb" /></span>
                  <span className="sched-switch-label">允許全部旅客</span>
                </label>
              </div>
              <textarea
                className="set-allow"
                rows={5}
                value={allowDraft}
                disabled={busy === 'gate'}
                placeholder={'每行一個, 例:\n藍海天晴:U6bc6f0978a82e677bd7acc527f7d5803\nU6bc6f0978a82e677bd7acc527f7d5803'}
                onChange={(e) => setAllowDraft(e.target.value)}
                aria-label="允許清單"
              />
              <div className="set-row">
                <button className="sched-time-save" disabled={busy === 'gate'} onClick={doSaveGate}>儲存清單</button>
              </div>
            </>
          )}
          {msgs.gate && <p className={'sched-err' + (msgs.gate.type === 'ok' ? ' ok' : '')}>{msgs.gate.text}</p>}
        </div>
      </div>
    </div>
  )
}
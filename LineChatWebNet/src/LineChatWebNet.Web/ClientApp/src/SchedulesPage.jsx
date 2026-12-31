import { useEffect, useState } from 'react'
import { getSchedules, toggleSchedule, setScheduleTime } from './api'

// 四支任務的中文說明與編輯類型 (daily=每日時間, interval=每 N 分鐘)
const TASK_META = {
  EPCBookingWatcher: {
    label: 'EPC 訂位 Watcher',
    desc: '每 N 分鐘輪詢 Expedia EPC 新訂位/取消, 同步到 mgr; 結果通知管理者',
    kind: 'interval',
  },
  'LineChat-Nightly-Sync': {
    label: '夜間聊天同步',
    desc: '每天從 Kafka 同步 LINE 聊天紀錄到 chat_history',
    kind: 'daily',
  },
  SyncRoomsMgrToEpc: {
    label: 'Mgr→EPC 房況同步',
    desc: '每天將 mgr 房況同步到 Expedia (關房/開房, diff 報告)',
    kind: 'daily',
  },
  'LineChat-PretripNotify': {
    label: '行前通知',
    desc: '每天推送「隔天開始入住」旅客的消費明細 (gate 控管)',
    kind: 'daily',
  },
}

function hhmmOf(startTime) {
  const m = /T(\d{2}:\d{2})/.exec(startTime || '')
  return m ? m[1] : ''
}

export default function SchedulesPage({ onBack }) {
  const [items, setItems] = useState(null)
  const [busy, setBusy] = useState('')
  const [errs, setErrs] = useState({})
  const [timeDraft, setTimeDraft] = useState({})
  const [loadErr, setLoadErr] = useState('')

  const load = () => {
    getSchedules().then((r) => {
      if (r.ok && Array.isArray(r.schedules)) {
        setItems(r.schedules)
        setLoadErr('')
        const drafts = {}
        r.schedules.forEach((s) => {
          const meta = TASK_META[s.name]
          drafts[s.name] = meta && meta.kind === 'interval'
            ? String(s.intervalMin || '')
            : hhmmOf(s.startTime)
        })
        setTimeDraft(drafts)
      } else {
        setLoadErr(r.detail || ('HTTP ' + r.httpStatus))
      }
    }).catch((e) => setLoadErr(e.message))
  }

  useEffect(() => { load() }, [])

  const setErr = (name, msg) => setErrs((p) => ({ ...p, [name]: msg }))

  const doToggle = async (s) => {
    setBusy(s.name)
    setErr(s.name, '')
    try {
      const r = await toggleSchedule(s.name, !s.enabled)
      if (r.ok) load()
      else setErr(s.name, r.detail || ('HTTP ' + r.httpStatus))
    } catch (e) {
      setErr(s.name, e.message)
    } finally {
      setBusy('')
    }
  }

  const doTime = async (s) => {
    const v = (timeDraft[s.name] || '').trim()
    if (!v) { setErr(s.name, '請輸入值'); return }
    setBusy(s.name)
    setErr(s.name, '')
    try {
      const r = await setScheduleTime(s.name, v)
      if (r.ok) load()
      else setErr(s.name, r.detail || ('HTTP ' + r.httpStatus))
    } catch (e) {
      setErr(s.name, e.message)
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="sched-page">
      <header className="sched-head">
        <button className="sched-back" onClick={onBack} title="回聊天頁">← 回</button>
        <strong className="sched-title">工作排程</strong>
        <span className="sched-spacer" />
        <button className="sched-refresh" onClick={load} title="重新整理">↻ 重新整理</button>
      </header>
      {loadErr && <p className="sched-err">{loadErr}</p>}
      {!items && !loadErr && <p className="sched-note">載入中…</p>}
      <div className="sched-grid">
        {(items || []).map((s) => {
          const meta = TASK_META[s.name] || { label: s.name, desc: '', kind: 'daily' }
          const isDaily = meta.kind === 'daily'
          const lastOk = s.lastResult === 0
          const hasLast = !!s.lastRun
          return (
            <div className="sched-card" key={s.name}>
              <div className="sched-card-head">
                <span className="sched-name">{meta.label}</span>
                <span className={'sched-state ' + (s.enabled ? 'on' : 'off')}>{s.enabled ? '開' : '關'}</span>
              </div>
              <p className="sched-desc">{meta.desc}</p>
              <div className="sched-ctrl">
                <label className={'sched-switch' + (busy === s.name ? ' busy' : '')}>
                  <input
                    type="checkbox"
                    checked={!!s.enabled}
                    disabled={busy === s.name}
                    onChange={() => doToggle(s)}
                    aria-label={meta.label}
                  />
                  <span className="sched-switch-track" aria-hidden="true">
                    <span className="sched-switch-thumb" />
                  </span>
                  <span className="sched-switch-label">啟用 / 停用</span>
                </label>
                <div className="sched-time">
                  {isDaily ? (
                    <input
                      className="sched-time-input"
                      type="time"
                      value={timeDraft[s.name] || ''}
                      disabled={busy === s.name}
                      onChange={(e) => setTimeDraft((p) => ({ ...p, [s.name]: e.target.value }))}
                      aria-label="每日執行時間"
                    />
                  ) : (
                    <span className="sched-interval">
                      每
                      <input
                        className="sched-time-input num"
                        type="number"
                        min="5"
                        max="240"
                        step="5"
                        value={timeDraft[s.name] || ''}
                        disabled={busy === s.name}
                        onChange={(e) => setTimeDraft((p) => ({ ...p, [s.name]: e.target.value }))}
                        aria-label="間隔分鐘"
                      />
                      分鐘
                    </span>
                  )}
                  <button className="sched-time-save" disabled={busy === s.name} onClick={() => doTime(s)}>
                    儲存
                  </button>
                </div>
              </div>
              <div className="sched-meta">
                <span>下次：{s.nextRun || '—'}</span>
                <span title={hasLast ? (lastOk ? '上次執行成功' : '上次執行結果碼 ' + s.lastResult) : '尚未執行過'}>
                  上次：{s.lastRun || '—'}{hasLast ? (lastOk ? ' ✓' : ' ✗(' + s.lastResult + ')') : ''}
                </span>
              </div>
              {errs[s.name] && <p className="sched-err small">{errs[s.name]}</p>}
            </div>
          )
        })}
      </div>
    </div>
  )
}
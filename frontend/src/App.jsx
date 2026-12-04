import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ConveyorMap from './ConveyorMap.jsx'
import CloudWatchPanel from './CloudWatchPanel.jsx'
import CustomerApp from './CustomerApp.jsx'
import SignIn from './SignIn.jsx'
import useLive from './useLive.js'
import { clearSession, createCognito, isStaff, loadSession } from './cognito.js'

const API = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')
const KEY_STORE = 'cloudnex-admin-key'

function loadKey() {
  try { return window.localStorage.getItem(KEY_STORE) || '' } catch { return '' }
}
function saveKey(k) {
  try { k ? window.localStorage.setItem(KEY_STORE, k) : window.localStorage.removeItem(KEY_STORE) } catch { /* private mode */ }
}

async function call(path, method = 'GET', key = '', token = null) {
  const headers = key ? { 'X-Admin-Key': key } : {}
  if (token) headers.Authorization = `Bearer ${token}`
  const r = await fetch(`${API}${path}`, { method, headers })
  if (r.status === 401) throw Object.assign(new Error('Admin key needed'), { status: 401 })
  if (!r.ok) throw new Error(`${r.status} ${path}`)
  return r.json()
}

const STATUS_LABEL = {
  IN_TRANSIT: 'In transit', DELAYED: 'Delayed', MISROUTED: 'Misrouted', LOADED: 'Loaded',
  RECONCILED: 'Reconciled', OFFLOADED: 'Offloaded', LEFT_BEHIND: 'Left behind', HELD: 'Held',
}

function ago(ts, now) {
  const s = Math.max(0, Math.round((now - ts) / 1000))
  return s < 60 ? `${s}s ago` : `${Math.floor(s / 60)}m ${s % 60}s ago`
}

function countdown(ms) {
  if (ms <= 0) return 'now'
  const s = Math.round(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

export default function App() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [toast, setToast] = useState(null)
  const [filter, setFilter] = useState('ALL')
  const [key, setKey] = useState(loadKey)
  const [unlocking, setUnlocking] = useState(false)
  const [draft, setDraft] = useState('')
  const [config, setConfig] = useState(null)
  const [session, setSession] = useState(loadSession)
  const busy = useRef(false)
  const toastTimer = useRef(null)
  const sessionRef = useRef(session)
  sessionRef.current = session

  useEffect(() => { call('/api/config').then(setConfig).catch(() => setConfig({ cognito: null, wsUrl: null })) }, [])
  const cognito = useMemo(() => (config?.cognito ? createCognito(config.cognito) : null), [config])
  const staff = isStaff(session)

  // A fresh Cognito ID token (refreshed a minute before it expires), or null when signed out.
  const getToken = useCallback(async () => {
    const s = sessionRef.current
    if (!s || !cognito) return null
    if (s.exp - Date.now() > 60000) return s.idToken
    try {
      const fresh = await cognito.refresh(s)
      setSession(fresh)
      return fresh.idToken
    } catch {
      clearSession(); setSession(null)
      return null
    }
  }, [cognito, session?.sub]) // eslint-disable-line react-hooks/exhaustive-deps

  // The board is for staff (or the admin key). Everyone else sees the sign-in page first.
  const boardAllowed = !!config && (!config.auth || staff || !!key)
  const boardRef = useRef(boardAllowed)
  boardRef.current = boardAllowed

  const refresh = useCallback(async () => {
    if (busy.current || !boardRef.current) return
    busy.current = true
    try {
      const token = staff ? await getToken() : null
      setData(await call('/api/dashboard', 'GET', loadKey(), token))
      setError(null)
    } catch (e) {
      if (e.status === 401) {
        // A saved admin key or sign-in the server no longer accepts: forget it and go back to the sign-in page.
        saveKey(''); setKey('')
        clearSession(); setSession(null)
        setData(null); setError(null)
        say('Please sign in again: the saved sign-in or admin key on this browser is no longer valid.')
      } else {
        setError(e.message)
      }
    } finally {
      busy.current = false
    }
  }, [staff, getToken])

  // Live updates: signed-in staff connect with their token (the admin key falls back to polling).
  const live = useLive(config && staff ? config.wsUrl : null, getToken, msg => { if (msg.kind === 'update') refresh() })

  useEffect(() => {
    refresh()
    // the simulator runs on the server; the page only watches (pushes make this a slow safety net)
    const id = setInterval(refresh, live === 'live' ? 8000 : 2000)
    return () => clearInterval(id)
  }, [refresh, live, boardAllowed])

  const say = msg => {
    setToast(msg)
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(null), 4000)
  }

  const authNeeded = data?.auth
  const canAct = !authNeeded || !!key || staff

  const act = async (path, label) => {
    if (!canAct) { setUnlocking(true); return }
    try {
      const r = await call(path, 'POST', key, staff ? await getToken() : null)
      say(r.ok === false ? `${label}: ${r.reason}` : `${label} ✓ ${r.tag_id || r.passenger_id || r.flight_id || ''}`)
      refresh()
    } catch (e) {
      if (e.status === 401) { saveKey(''); setKey(''); setUnlocking(true); say('That admin key was not accepted') }
      else say(`${label} failed: ${e.message}`)
    }
  }

  const unlock = async ev => {
    ev.preventDefault()
    const k = draft.trim()
    if (!k) return
    try {
      await call('/api/admin/check', 'POST', k)
      saveKey(k); setKey(k); setDraft(''); setUnlocking(false); say('Controls unlocked')
    } catch {
      say('That admin key was not accepted')
    }
  }

  const lock = () => { saveKey(''); setKey(''); setData(null); say('Controls locked') }
  const signedIn = s => { setSession(s); setUnlocking(false); say(isStaff(s) ? `Signed in as staff: ${s.email}` : `Welcome, ${s.name}`) }
  const signOut = useCallback(() => {
    const s = sessionRef.current
    setSession(null)
    setData(null)
    if (cognito) cognito.signOut(s); else clearSession()
  }, [cognito])

  const bags = useMemo(() => {
    if (!data) return []
    if (filter === 'ALL') return data.bags
    if (filter === 'ATTENTION') return data.bags.filter(b => ['DELAYED', 'MISROUTED', 'OFFLOADED', 'LEFT_BEHIND'].includes(b.status))
    return data.bags.filter(b => b.flight_id === filter)
  }, [data, filter])

  if (!config) {
    return <div className="loading">Connecting to baggage telemetry…</div>
  }

  if (session && !staff && config.cognito) {
    return <CustomerApp session={session} getToken={getToken} wsUrl={config.wsUrl} onSignOut={signOut} />
  }

  if (!boardAllowed) {
    return (
      <div className="app authpage" data-testid="authpage">
        <header>
          <div className="brand">
            <div className="logo">◧</div>
            <div>
              <h1>Baggage Reconciliation &amp; Routing Ops</h1>
              <p>Real-time RFID tracking · anomaly detection · passenger–bag matching</p>
            </div>
          </div>
          <div className="controls"><span className={`mode ${config.mode}`}>{config.mode === 'aws' ? 'Live on AWS · ap-south-1' : 'Local demo mode'}</span></div>
        </header>
        <div className="authwrap">
          <div className="authintro">
            <h2>Sign in to continue</h2>
            <p className="muted">Passengers track their own bags live. Staff run the operations board.</p>
          </div>
          {cognito
            ? <SignIn cognito={cognito} onSignedIn={signedIn} />
            : <div className="signin"><div className="signin-head"><b>Staff sign-in</b><span className="muted small">Passenger and staff accounts are available on the AWS deployment. Locally, staff use the admin key below.</span></div></div>}
          <details className="keybox" open={!cognito}>
            <summary>Operations admin key (automation and fallback)</summary>
            <form className="unlock" onSubmit={unlock}>
              <span>Admin key (AWS Secrets Manager → <code>cloudnex-baggage/admin-key</code>):</span>
              <input type="password" autoComplete="off" value={draft} onChange={e => setDraft(e.target.value)} placeholder="paste the admin key" />
              <button type="submit" className="primary">Unlock controls</button>
            </form>
          </details>
          {toast && <div className="toast authtoast">{toast}</div>}
        </div>
        <footer>Team Void · GM University · CloudNex 2K26 — sign-in by Amazon Cognito · data on AWS Lambda + DynamoDB</footer>
      </div>
    )
  }

  if (!data) {
    return (
      <div className="loading">
        {error ? `Cannot reach the API (${error}). Please check your connection.` : 'Connecting to baggage telemetry…'}
        {error && <div><button className="primary" onClick={() => { saveKey(''); setKey(''); signOut(); setError(null) }}>Back to sign-in</button></div>}
      </div>
    )
  }
  const s = data.summary
  const now = data.now
  const running = data.sim?.running
  const modeLabel = data.mode === 'aws' ? (data.stream ? 'AWS · Kinesis → Lambda → DynamoDB' : 'AWS · Lambda → DynamoDB') : 'Local demo mode'

  return (
    <div className="app">
      <header>
        <div className="brand">
          <div className="logo">◧</div>
          <div>
            <h1>Baggage Reconciliation &amp; Routing Ops</h1>
            <p>Real-time RFID tracking · anomaly detection · passenger–bag matching</p>
          </div>
        </div>
        <div className="controls">
          <span className={`mode ${data.mode}`}>{modeLabel}</span>
          <span className={`dot ${error ? 'bad' : 'ok'}`} title={error || 'Live'} />
          {live !== 'off' && <span className={`livepill ${live}`} data-testid="live-state" title="Real-time updates over WebSocket">● {live === 'live' ? 'Live push' : live === 'connecting' ? 'Connecting…' : 'Reconnecting…'}</span>}
          <span className={`simstate ${running ? 'on' : ''}`}>
            {running ? `Simulation running · stops in ${countdown(data.sim.stop_at - now)}` : 'Simulation stopped'}
          </span>
          {running
            ? <button disabled={!canAct} onClick={() => act('/api/sim/stop', 'Stop')}>❚❚ Stop</button>
            : <button className="primary" disabled={!canAct} onClick={() => act('/api/sim/start', 'Start')}>▶ Start simulation</button>}
          <button disabled={!canAct} onClick={() => act('/api/sim/reset', 'Reset')}>↺ Reset day</button>
          {staff && <>
            <span className="who">👤 {session.email} · Staff</span>
            <button className="signout" onClick={signOut}>Sign out</button>
          </>}
          {authNeeded && !staff && (key
            ? <button className="lockbtn" onClick={lock} title="Forget the admin key and return to the sign-in page">🔓 Admin · Lock</button>
            : <button className="lockbtn" onClick={() => setUnlocking(v => !v)}>{cognito ? '🔒 View only · Sign in' : '🔒 View only · Unlock'}</button>)}
        </div>
      </header>

      {unlocking && authNeeded && !key && !staff && cognito && (
        <SignIn cognito={cognito} onSignedIn={signedIn} onCancel={() => setUnlocking(false)} />
      )}
      {unlocking && authNeeded && !key && !staff && (
        <form className="unlock" onSubmit={unlock}>
          <span>{cognito ? 'Or unlock this browser with the admin key' : 'Admin key'} (AWS Secrets Manager → <code>cloudnex-baggage/admin-key</code>):</span>
          <input type="password" autoComplete="off" value={draft} onChange={e => setDraft(e.target.value)} placeholder="paste the admin key" autoFocus={!cognito} />
          <button type="submit" className="primary">Unlock controls</button>
          <button type="button" onClick={() => setUnlocking(false)}>Cancel</button>
        </form>
      )}

      <section className="kpis">
        <Kpi label="Bags tracked" value={s.total_bags} />
        <Kpi label="In transit" value={s.IN_TRANSIT} tone="cyan" />
        <Kpi label="Delayed" value={s.DELAYED} tone={s.DELAYED ? 'amber' : ''} />
        <Kpi label="Misrouted" value={s.MISROUTED} tone={s.MISROUTED ? 'amber' : ''} />
        <Kpi label="Loaded / reconciled" value={`${s.LOADED} / ${s.RECONCILED}`} tone="green" />
        <Kpi label="Offloaded" value={s.OFFLOADED} tone={s.OFFLOADED ? 'red' : ''} />
        <Kpi label="Open alerts" value={s.open_alerts} sub={s.critical_alerts ? `${s.critical_alerts} critical` : 'none critical'} tone={s.critical_alerts ? 'red' : ''} />
      </section>

      <section className="inject">
        <span>Inject anomaly:</span>
        <button disabled={!canAct} onClick={() => act('/api/sim/inject/misroute', 'Misroute')}>⤳ Misroute a bag</button>
        <button disabled={!canAct} onClick={() => act('/api/sim/inject/jam', 'Conveyor jam')}>⛔ Jam a bag</button>
        <button disabled={!canAct} onClick={() => act('/api/sim/inject/no_show', 'Passenger no-show')}>🚶 Passenger no-show</button>
        <button disabled={!canAct} onClick={() => act('/api/sim/inject/unknown_tag', 'Unknown tag')}>？ Unknown tag read</button>
        <button disabled={!canAct} onClick={() => act('/api/sim/inject/clear_jams', 'Clear jams')}>✓ Clear jams</button>
        {!canAct && <span className="muted small">Unlock with the admin key to use the controls</span>}
        {toast && <span className="toast">{toast}</span>}
      </section>

      <div className="grid">
        <div className="panel map">
          <h2>Live conveyor map</h2>
          <ConveyorMap bags={data.bags} flights={data.flights} />
        </div>

        <div className="panel alerts">
          <h2>Alerts <small>{s.open_alerts} open</small></h2>
          <div className="alert-list">
            {data.alerts.length === 0 && <div className="empty">No anomalies yet.</div>}
            {data.alerts.map(a => (
              <div key={a.alert_id} className={`alert ${a.severity} ${a.resolved ? 'resolved' : ''}`}>
                <div className="alert-top">
                  <span className="sev">{a.severity}</span>
                  <b>{a.type.replaceAll('_', ' ')}</b>
                  <span className="when">{ago(a.ts, now)}</span>
                </div>
                <div className="msg">{a.message}</div>
                <div className="action">→ {a.action}</div>
                {!a.resolved && canAct && <button className="tiny" onClick={() => act(`/api/alerts/${a.alert_id}/resolve`, 'Resolved')}>Mark handled</button>}
              </div>
            ))}
          </div>
        </div>
      </div>

      <section className="flights">
        {data.flights.map(f => {
          const left = f.departure - now
          return (
            <div key={f.flight_id} className={`flight ${f.status.toLowerCase()}`}>
              <div className="ftop">
                <div><b>{f.flight_id}</b> <span className="muted">→ {f.dest}</span></div>
                <span className={`pill ${f.status === 'CLOSED' ? 'done' : left < 150000 ? 'boarding' : ''}`}>
                  {f.status === 'CLOSED' ? 'Closed' : left < 150000 ? 'Boarding' : 'Check-in'}
                </span>
              </div>
              <div className="muted small">Chute {f.chute} · {f.status === 'CLOSED' ? 'reconciled at gate close' : `gate closes in ${countdown(left)}`}</div>
              <Bar label="Bags loaded" a={f.loaded} b={f.bags} />
              <Bar label="Passengers boarded" a={f.boarded} b={f.bags} tone="violet" />
              {f.status === 'CLOSED' ? (
                <div className="recon">
                  <span className="g">✓ {f.reconciled} reconciled</span>
                  <span className="r">⚠ {f.offloaded} offloaded</span>
                  <span className="a">✈ {f.left_behind} left behind</span>
                </div>
              ) : (
                <div className="frow">
                  <span className={f.at_risk ? 'risk' : 'muted small'}>{f.at_risk ? `${f.at_risk} bag(s) at risk` : 'No bags at risk'}</span>
                  <button className="tiny" disabled={!canAct} onClick={() => act(`/api/flights/${f.flight_id}/close`, `Close ${f.flight_id}`)}>Close gate</button>
                </div>
              )}
            </div>
          )
        })}
      </section>

      <CloudWatchPanel load={async path => call(path, 'GET', loadKey(), staff ? await getToken() : null)} />

      <div className="panel">
        <div className="table-head">
          <h2>Bags</h2>
          <div className="filters">
            {['ALL', 'ATTENTION', ...data.flights.map(f => f.flight_id)].map(k => (
              <button key={k} className={`tiny ${filter === k ? 'on' : ''}`} onClick={() => setFilter(k)}>{k === 'ATTENTION' ? 'Needs attention' : k === 'ALL' ? 'All' : k}</button>
            ))}
          </div>
        </div>
        <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Bag tag</th><th>Passenger</th><th>Flight</th><th>Last seen</th><th>Next reader</th><th>Status</th><th>Pax boarded</th><th>Scans</th></tr>
          </thead>
          <tbody>
            {bags.slice(0, 60).map(b => (
              <tr key={b.tag_id}>
                <td className="mono">{b.tag_id}</td>
                <td>{b.passenger_name}</td>
                <td>{b.flight_id}</td>
                <td><span className="mono">{b.location}</span> <span className="muted small">{ago(b.last_scan, now)}</span></td>
                <td className="mono">{b.next_reader || '—'}</td>
                <td><span className={`status ${b.status}`}>{STATUS_LABEL[b.status] || b.status}</span></td>
                <td>{b.passenger_boarded ? <span className="g">✓</span> : <span className="muted">—</span>}</td>
                <td>{b.scans}</td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        {bags.length === 0 && <div className="empty">No bags match this filter.</div>}
      </div>

      <footer>Team Void · GM University · CloudNex 2K26 — RFID readers → API Gateway → Lambda rules engine → DynamoDB → live push (WebSocket) → this dashboard · Cognito sign-in · monitored by CloudWatch</footer>
    </div>
  )
}

function Kpi({ label, value, sub, tone = '' }) {
  return (
    <div className={`kpi ${tone}`}>
      <div className="kv">{value}</div>
      <div className="kl">{label}</div>
      {sub && <div className="ks">{sub}</div>}
    </div>
  )
}

function Bar({ label, a, b, tone = 'teal' }) {
  const pct = b ? Math.round((a / b) * 100) : 0
  return (
    <div className="bar">
      <div className="bl"><span>{label}</span><span>{a}/{b}</span></div>
      <div className="bt"><div className={`bf ${tone}`} style={{ width: `${pct}%` }} /></div>
    </div>
  )
}

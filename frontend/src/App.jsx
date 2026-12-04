import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ConveyorMap from './ConveyorMap.jsx'

const API = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')

async function call(path, method = 'GET') {
  const r = await fetch(`${API}${path}`, { method })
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
  if (ms <= 0) return 'departed'
  const s = Math.round(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

export default function App() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [live, setLive] = useState(true)
  const [toast, setToast] = useState(null)
  const [filter, setFilter] = useState('ALL')
  const busy = useRef(false)

  const refresh = useCallback(async () => {
    try {
      setData(await call('/api/dashboard'))
      setError(null)
    } catch (e) {
      setError(e.message)
    }
  }, [])

  useEffect(() => {
    refresh()
    const id = setInterval(async () => {
      if (busy.current) return
      busy.current = true
      try {
        if (live) await call('/api/sim/step', 'POST')
        await refresh()
      } catch (e) {
        setError(e.message)
      } finally {
        busy.current = false
      }
    }, 2000)
    return () => clearInterval(id)
  }, [live, refresh])

  const act = async (path, label) => {
    try {
      const r = await call(path, 'POST')
      setToast(r.ok === false ? `${label}: ${r.reason}` : `${label} ✓ ${r.tag_id || r.passenger_id || r.flight_id || ''}`)
      refresh()
    } catch (e) {
      setToast(`${label} failed: ${e.message}`)
    }
    setTimeout(() => setToast(null), 3500)
  }

  const bags = useMemo(() => {
    if (!data) return []
    if (filter === 'ALL') return data.bags
    if (filter === 'ATTENTION') return data.bags.filter(b => ['DELAYED', 'MISROUTED', 'OFFLOADED', 'LEFT_BEHIND'].includes(b.status))
    return data.bags.filter(b => b.flight_id === filter)
  }, [data, filter])

  if (!data) {
    return <div className="loading">{error ? `Cannot reach API (${error}). Is the backend running?` : 'Connecting to baggage telemetry…'}</div>
  }
  const s = data.summary
  const now = data.now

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
          <span className={`mode ${data.mode}`}>{data.mode === 'aws' ? 'AWS · Kinesis + Lambda + DynamoDB' : 'Local demo mode'}</span>
          <span className={`dot ${error ? 'bad' : 'ok'}`} title={error || 'Live'} />
          <button className={live ? 'primary' : ''} onClick={() => setLive(v => !v)}>{live ? '❚❚ Pause simulation' : '▶ Run simulation'}</button>
          <button onClick={() => act('/api/sim/reset', 'Reset')}>↺ Reset day</button>
        </div>
      </header>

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
        <button onClick={() => act('/api/sim/inject/misroute', 'Misroute')}>⤳ Misroute a bag</button>
        <button onClick={() => act('/api/sim/inject/jam', 'Conveyor jam')}>⛔ Jam a bag</button>
        <button onClick={() => act('/api/sim/inject/no_show', 'Passenger no-show')}>🚶 Passenger no-show</button>
        <button onClick={() => act('/api/sim/inject/unknown_tag', 'Unknown tag')}>？ Unknown tag read</button>
        <button onClick={() => act('/api/sim/inject/clear_jams', 'Clear jams')}>✓ Clear jams</button>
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
            {data.alerts.length === 0 && <div className="empty">No anomalies yet. Try injecting one.</div>}
            {data.alerts.map(a => (
              <div key={a.alert_id} className={`alert ${a.severity} ${a.resolved ? 'resolved' : ''}`}>
                <div className="alert-top">
                  <span className="sev">{a.severity}</span>
                  <b>{a.type.replaceAll('_', ' ')}</b>
                  <span className="when">{ago(a.ts, now)}</span>
                </div>
                <div className="msg">{a.message}</div>
                <div className="action">→ {a.action}</div>
                {!a.resolved && <button className="tiny" onClick={() => act(`/api/alerts/${a.alert_id}/resolve`, 'Resolved')}>Mark handled</button>}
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
              <div className="muted small">Chute {f.chute} · {f.status === 'CLOSED' ? 'reconciled at gate close' : `departs in ${countdown(left)}`}</div>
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
                  <button className="tiny" onClick={() => act(`/api/flights/${f.flight_id}/close`, `Close ${f.flight_id}`)}>Close gate</button>
                </div>
              )}
            </div>
          )
        })}
      </section>

      <div className="panel">
        <div className="table-head">
          <h2>Bags</h2>
          <div className="filters">
            {['ALL', 'ATTENTION', ...data.flights.map(f => f.flight_id)].map(k => (
              <button key={k} className={`tiny ${filter === k ? 'on' : ''}`} onClick={() => setFilter(k)}>{k === 'ATTENTION' ? 'Needs attention' : k === 'ALL' ? 'All' : k}</button>
            ))}
          </div>
        </div>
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
        {bags.length === 0 && <div className="empty">No bags match this filter.</div>}
      </div>

      <footer>Team Void · GM University · CloudNex 2K26 — RFID → Kinesis → Lambda rules engine → DynamoDB → this dashboard</footer>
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

import React, { useEffect, useState } from 'react'

const API = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')

function fmt(v, unit = '') {
  if (v === null || v === undefined) return '—'
  return `${Number(v).toLocaleString('en-IN')}${unit}`
}

function clock(ts) {
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

/** Live figures read straight from AWS CloudWatch by the API (refreshed every 30 s). */
export default function CloudWatchPanel({ load: loadFn }) {
  const [cw, setCw] = useState(null)
  const [err, setErr] = useState(null)

  useEffect(() => {
    let alive = true
    const load = async () => {
      try {
        let body
        if (loadFn) body = await loadFn('/api/cloudwatch')
        else {
          const r = await fetch(`${API}/api/cloudwatch`)
          if (!r.ok) throw new Error(`${r.status}`)
          body = await r.json()
        }
        if (alive) { setCw(body); setErr(null) }
      } catch (e) {
        if (alive) setErr(e.message)
      }
    }
    load()
    const id = setInterval(load, 30000)
    return () => { alive = false; clearInterval(id) }
  }, [])

  const firing = (cw?.alarms || []).filter(a => a.state === 'ALARM').length

  return (
    <div className="panel cw" data-testid="cloudwatch">
      <div className="table-head">
        <h2>AWS CloudWatch <small>{cw?.connected ? `live from ${cw.region} · last ${cw.window_min} min` : 'live metrics, alarms and logs'}</small></h2>
        {cw?.connected && (
          <div className="cwlinks">
            <a href={cw.links.dashboard} target="_blank" rel="noreferrer">Ops dashboard ↗</a>
            <a href={cw.links.alarms} target="_blank" rel="noreferrer">Alarms ↗</a>
            <a href={cw.links.logs} target="_blank" rel="noreferrer">Logs ↗</a>
          </div>
        )}
      </div>

      {!cw && <div className="empty">{err ? `CloudWatch figures unavailable (${err}).` : 'Reading CloudWatch…'}</div>}
      {cw && !cw.connected && <div className="empty">{cw.reason}</div>}

      {cw?.connected && (
        <>
          <div className="cwtiles">
            <Tile label="Events processed" value={fmt(cw.app?.events)} />
            <Tile label="Alerts raised" value={fmt(cw.app?.alerts)} />
            <Tile label="Critical alerts" value={fmt(cw.app?.critical)} tone={cw.app?.critical ? 'red' : ''} />
            <Tile label="Engine p95 / event" value={fmt(cw.app?.engine_p95_ms, ' ms')} />
            <Tile label="API requests" value={fmt(cw.api?.requests)} />
            <Tile label="API 5xx errors" value={fmt(cw.api?.errors_5xx)} tone={cw.api?.errors_5xx ? 'red' : 'green'} />
            <Tile label="API p95 latency" value={fmt(cw.api?.latency_p95_ms, ' ms')} />
          </div>

          <div className="cwalarms">
            <span className="muted small">Alarms {firing ? <b className="r">· {firing} firing</b> : '· all OK'}</span>
            {(cw.alarms || []).map(a => (
              <span key={a.name} className={`alarm ${a.state}`} title={`${a.state} since ${clock(a.since)}`}>
                {a.state === 'ALARM' ? '●' : a.state === 'OK' ? '✓' : '○'} {a.name}
              </span>
            ))}
            {(cw.alarms || []).length === 0 && <span className="muted small">none found</span>}
          </div>

          <div className="cwgrid">
            <div className="table-wrap">
              <table className="cwtable">
                <thead><tr><th>Lambda</th><th>Invocations</th><th>Errors</th><th>Throttles</th><th>p95 ms</th></tr></thead>
                <tbody>
                  {(cw.lambdas || []).map(f => (
                    <tr key={f.name}>
                      <td>{f.name}</td>
                      <td>{fmt(f.invocations)}</td>
                      <td className={f.errors ? 'r' : ''}>{fmt(f.errors)}</td>
                      <td className={f.throttles ? 'r' : ''}>{fmt(f.throttles)}</td>
                      <td>{fmt(f.duration_p95_ms)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="cwlogs">
              <div className="muted small">Important log events · <span className="mono">{cw.log_group}</span></div>
              {(cw.logs || []).length === 0 && <div className="empty">No warnings or errors in the last 30 minutes.</div>}
              {(cw.logs || []).map((l, i) => (
                <div key={`${l.ts}-${i}`} className={`logline ${l.level}`}>
                  <span className="mono muted">{clock(l.ts)}</span>
                  <span className="lvl">{l.level}</span>
                  <span className="fn">{l.fn}</span>
                  <span className="lmsg">{l.msg}</span>
                </div>
              ))}
            </div>
          </div>

          <div className="muted small cwfoot">
            Read from CloudWatch at {clock(cw.updated)}. Only metrics, critical/high alerts and errors are stored; logs are kept 7 days.
            {cw.problems && <span className="r"> Could not read: {cw.problems.join(', ')}.</span>}
          </div>
        </>
      )}
    </div>
  )
}

function Tile({ label, value, tone = '' }) {
  return (
    <div className={`kpi ${tone}`}>
      <div className="kv">{value}</div>
      <div className="kl">{label}</div>
    </div>
  )
}

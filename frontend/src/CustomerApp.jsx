import React, { useCallback, useEffect, useRef, useState } from 'react'
import useLive from './useLive.js'

const API = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')
const STEP_LABEL = { CHECK_IN: 'Checked in', SORTER: 'Sorting', CHUTE: 'At the gate belt', AIRCRAFT: 'On the aircraft' }
const STATUS = {
  IN_TRANSIT: ['On its way', 'ok'], DELAYED: ['Delayed', 'warn'], MISROUTED: ['Rerouting', 'warn'], LOADED: ['On board', 'good'],
  RECONCILED: ['Flying with you', 'good'], OFFLOADED: ['Taken off the aircraft', 'bad'], LEFT_BEHIND: ['Will follow on next flight', 'bad'],
  HELD: ['Held for staff', 'warn'],
}

function mins(ms) {
  if (ms <= 0) return 'now'
  const s = Math.round(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

function clock(ts) {
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export default function CustomerApp({ session, getToken, wsUrl, onSignOut }) {
  const [me, setMe] = useState(null)
  const [err, setErr] = useState(null)
  const [note, setNote] = useState(null)
  const [flight, setFlight] = useState('')
  const [tag, setTag] = useState('')
  const [surname, setSurname] = useState('')
  const [flash, setFlash] = useState({})
  const [now, setNow] = useState(Date.now())
  const busy = useRef(false)

  const api = useCallback(async (path, method = 'GET', body) => {
    const token = await getToken()
    const r = await fetch(`${API}${path}`, {
      method, headers: { Authorization: `Bearer ${token}`, ...(body ? { 'content-type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    })
    if (r.status === 401) { onSignOut(); throw new Error('Please sign in again') }
    if (!r.ok) throw new Error(`${r.status}`)
    return r.json()
  }, [getToken, onSignOut])

  const load = useCallback(async () => {
    if (busy.current) return
    busy.current = true
    try { setMe(await api('/api/me')); setErr(null) } catch (e) { setErr(e.message) } finally { busy.current = false }
  }, [api])

  const live = useLive(wsUrl, getToken, msg => {
    if (msg.kind !== 'mine') return
    setFlash(Object.fromEntries((msg.tags || []).map(t => [t, Date.now()])))
    if (msg.alerts?.length) setNote(msg.alerts[0].customer_message)
    load()
  })

  useEffect(() => {
    load()
    const id = setInterval(load, live === 'live' ? 20000 : 4000)
    return () => clearInterval(id)
  }, [load, live])
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id) }, [])
  useEffect(() => {
    if (me?.bookable?.length && !me.bookable.some(f => f.flight_id === flight)) setFlight(me.bookable[0].flight_id)
  }, [me, flight])

  const book = async ev => {
    ev.preventDefault()
    try {
      const r = await api('/api/me/trip', 'POST', { flight_id: flight })
      setNote(r.ok ? `Bag ${r.tag_id} checked in for ${r.flight_id}. Watch it move below.` : r.reason)
      load()
    } catch (e) { setNote(e.message) }
  }
  const claim = async ev => {
    ev.preventDefault()
    try {
      const r = await api('/api/me/claim', 'POST', { tag_id: tag.trim(), surname: surname.trim() })
      setNote(r.ok ? `Bag ${r.tag_id} added to your account.` : r.reason)
      if (r.ok) { setTag(''); setSurname('') }
      load()
    } catch (e) { setNote(e.message) }
  }
  const toggleEmail = async () => {
    try {
      const r = await api('/api/me/alerts', 'POST', { enabled: !me.alerts_email })
      setNote(r.alerts_status === 'pending' ? `Check ${me.email} and click "Confirm subscription" in the email from AWS.`
        : r.alerts_email ? 'Email alerts are on.' : 'Email alerts are off.')
      load()
    } catch (e) { setNote(e.message) }
  }

  const liveLabel = { live: 'Live', connecting: 'Connecting…', offline: 'Reconnecting…', off: 'Auto-refresh' }[live]

  return (
    <div className="app customer">
      <header>
        <div className="brand">
          <div className="logo">◧</div>
          <div>
            <h1>My bags</h1>
            <p>Real-time tracking for {me?.name || session.name}</p>
          </div>
        </div>
        <div className="controls">
          <span className={`livepill ${live}`} data-testid="live-state">● {liveLabel}</span>
          <span className="who">👤 {session.email} · Passenger</span>
          <button className="signout" onClick={onSignOut}>Sign out</button>
        </div>
      </header>

      {note && <div className="cnote" role="status">{note} <button className="tiny" onClick={() => setNote(null)}>OK</button></div>}
      {err && !me && <div className="loading">Loading your bags… ({err})</div>}

      {me && (
        <>
          {!me.sim_running && <div className="cnote warn">The airport simulation is paused right now; your bag starts moving when staff start it.</div>}

          <section className="mybags" data-testid="my-bags">
            {me.bags.length === 0 && (
              <div className="panel empty-bags">
                <h2>No bags on your account yet</h2>
                <p className="muted">Book a demo trip to check a bag in now, or add a bag you already checked in.</p>
              </div>
            )}
            {me.bags.map(b => {
              const [label, tone] = STATUS[b.status] || [b.status, 'ok']
              const left = (b.departure || 0) - now
              return (
                <div key={b.tag_id} className={`panel bagcard ${flash[b.tag_id] && now - flash[b.tag_id] < 2500 ? 'flash' : ''}`} data-tag={b.tag_id}>
                  <div className="bagtop">
                    <div>
                      <div className="mono bagtag">🧳 {b.tag_id}</div>
                      <div className="muted small">{b.flight_id} → {b.dest} · {b.flight_status === 'CLOSED' ? 'gate closed' : `departs in ${mins(left)}`}</div>
                    </div>
                    <span className={`cstatus ${tone}`}>{label}</span>
                  </div>
                  <ol className="tracker">
                    {b.steps.map((s, i) => (
                      <li key={s} className={i < b.stage ? 'done' : i === b.stage ? 'now' : ''}>
                        <span className="dot" /><span className="lbl">{STEP_LABEL[s]}</span>
                      </li>
                    ))}
                  </ol>
                  <div className="bagmeta small">
                    <span>Last seen <b className="mono">{b.location}</b> at {clock(b.last_scan)}</span>
                    {b.next_reader && <span>Next: <b className="mono">{b.next_reader}</b></span>}
                    <span>{b.boarded ? '✓ You are boarded' : 'Not boarded yet'}</span>
                  </div>
                </div>
              )
            })}
          </section>

          <div className="cgrid">
            <div className="panel">
              <h2>Updates about your bags</h2>
              {me.alerts.length === 0 && <div className="empty">Nothing to report. We will tell you here, instantly, if anything happens.</div>}
              {me.alerts.map(a => (
                <div key={a.alert_id} className={`calert ${a.severity}`}>
                  <span className="muted small">{clock(a.ts)}</span> {a.customer_message || a.message}
                </div>
              ))}
              <div className="emailrow">
                <div>
                  <b>Email me when something happens</b>
                  <div className="muted small">
                    {me.alerts_status === 'on' && `On · sent to ${me.email}`}
                    {me.alerts_status === 'pending' && `Waiting for you to confirm the email from AWS sent to ${me.email}`}
                    {me.alerts_status === 'off' && 'Problems with your bag and "your bag is on board", by email (Amazon SNS)'}
                  </div>
                </div>
                <button className={me.alerts_email ? '' : 'primary'} onClick={toggleEmail} data-testid="email-toggle">
                  {me.alerts_email ? 'Turn off' : 'Turn on'}
                </button>
              </div>
            </div>

            <div className="panel">
              <h2>Add a bag</h2>
              <form className="cform" onSubmit={book}>
                <b>Book a demo trip</b>
                <span className="muted small">Checks a bag in for you now on a real simulated flight.</span>
                {me.bookable.length ? (
                  <div className="srow">
                    <select value={flight} onChange={e => setFlight(e.target.value)} aria-label="Flight">
                      {me.bookable.map(f => <option key={f.flight_id} value={f.flight_id}>{f.flight_id} → {f.dest} (departs in {mins(f.departure - now)})</option>)}
                    </select>
                    <button type="submit" className="primary" data-testid="book-trip">Check in my bag</button>
                  </div>
                ) : <span className="muted small">Bag drop is closed on every flight right now. A new day of flights starts soon.</span>}
              </form>
              <form className="cform" onSubmit={claim}>
                <b>Already checked in?</b>
                <span className="muted small">Enter the tag number on your bag receipt and your surname.</span>
                <div className="srow">
                  <input value={tag} onChange={e => setTag(e.target.value)} placeholder="Tag, e.g. 0098000012" required maxLength={32} />
                  <input value={surname} onChange={e => setSurname(e.target.value)} placeholder="Surname" required maxLength={40} />
                  <button type="submit">Add</button>
                </div>
              </form>
            </div>
          </div>
        </>
      )}
      <footer>Signed in with Amazon Cognito · live updates over API Gateway WebSocket · email alerts by Amazon SNS</footer>
    </div>
  )
}

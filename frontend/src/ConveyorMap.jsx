import React, { useMemo } from 'react'

// Illustrated airport baggage hall: desks -> belts -> sorter -> chutes -> aircraft.
// Bags are suitcase icons that glide to the reader where they were last scanned.

const CHECKIN = ['CHK-1', 'CHK-2', 'CHK-3']
const CHUTES = ['MU-01', 'MU-02', 'MU-03', 'MU-04', 'MU-05', 'MU-06']
const COLORS = {
  IN_TRANSIT: '#38BDF8', DELAYED: '#F59E0B', MISROUTED: '#FB923C', LOADED: '#34D399',
  RECONCILED: '#34D399', OFFLOADED: '#F87171', LEFT_BEHIND: '#F87171', HELD: '#94A3B8',
}
const PROBLEM = ['DELAYED', 'MISROUTED', 'OFFLOADED', 'LEFT_BEHIND']
const SORTER = { x: 330, y: 210 }
const chuteY = i => 46 + i * 66
const deskY = i => 90 + i * 120

function hash(s) {
  let h = 0
  for (const c of s) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return h
}

function Desk({ y, label }) {
  return (
    <g className="desk">
      <rect x="18" y={y - 34} width="34" height="22" rx="3" className="screen" />
      <line x1="35" y1={y - 12} x2="35" y2={y - 6} className="stroke" />
      <rect x="10" y={y - 6} width="96" height="34" rx="5" className="counter" />
      <text x="58" y={y + 44} className="lbl">{label}</text>
    </g>
  )
}

function Antenna({ x, y }) {
  return (
    <g className="antenna">
      <line x1={x} y1={y} x2={x} y2={y + 16} />
      <circle cx={x} cy={y} r="2.5" className="dot" />
      <path d={`M${x - 6} ${y - 3}A8 8 0 0 1 ${x + 6} ${y - 3}`} className="wave w1" />
      <path d={`M${x - 11} ${y - 7}A14 14 0 0 1 ${x + 11} ${y - 7}`} className="wave w2" />
    </g>
  )
}

function Plane({ y, flight, closed }) {
  return (
    <g className={`plane ${closed ? 'closed' : ''}`} transform={`translate(676 ${y - 26})`}>
      <path d="M8 26C8 16 30 12 60 12H150L176 -6H188L178 14C190 16 196 21 196 26C196 32 186 38 170 38H30C16 38 8 33 8 26Z" className="body" />
      <path d="M78 32H124L100 54H74Z" className="wing" />
      {[44, 58, 72, 86, 100, 114, 128, 142].map(x => <circle key={x} cx={x} cy="22" r="2.2" className="win" />)}
      <rect x="30" y="27" width="16" height="9" rx="2" className="hold" />
      <text x="104" y="-2" className="plbl">{flight.flight_id} → {flight.dest}</text>
      {closed && <text x="104" y="68" className="closed-tag">Gate closed</text>}
    </g>
  )
}

function Suitcase({ x, y, color, problem }) {
  return (
    <g style={{ transform: `translate(${x}px, ${y}px)` }} className="bag">
      {problem && <circle r="13" className="ring" stroke={color} />}
      <path d="M-4 -8V-11H4V-8" className="handle" stroke={color} />
      <rect x="-8" y="-8" width="16" height="13" rx="2.5" fill={color} />
      <line x1="-3" y1="-8" x2="-3" y2="5" className="strap" />
      <line x1="3" y1="-8" x2="3" y2="5" className="strap" />
      {problem && <g transform="translate(9 -10)"><circle r="5.5" fill="#F87171" /><text y="3.5" className="bang">!</text></g>}
    </g>
  )
}

export default function ConveyorMap({ bags, flights }) {
  const chuteFlight = useMemo(() => Object.fromEntries(flights.map(f => [f.chute, f])), [flights])

  // Where a bag sits when it was last seen at each reader.
  const spot = useMemo(() => {
    const s = {}
    CHECKIN.forEach((id, i) => (s[id] = { x: 138, y: deskY(i) + 6, w: 26, h: 10 }))
    s['SORT-A'] = { x: SORTER.x, y: SORTER.y, w: 44, h: 44 }
    CHUTES.forEach((id, i) => (s[id] = { x: 560, y: chuteY(i) + 2, w: 40, h: 8 }))
    flights.forEach(f => {
      const i = CHUTES.indexOf(f.chute)
      if (i >= 0) s[`LOAD-${f.flight_id}`] = { x: 716, y: chuteY(i) + 6, w: 18, h: 4 }
    })
    return s
  }, [flights])

  const counts = {}
  bags.forEach(b => (counts[b.location] = (counts[b.location] || 0) + 1))

  return (
    <svg viewBox="0 0 900 450" className="conveyor">
      {CHECKIN.map((id, i) => {
        const y = deskY(i) + 10
        const d = `M106 ${y}C200 ${y} 220 ${SORTER.y} ${SORTER.x - 52} ${SORTER.y}`
        return <g key={id}><path d={d} className="belt" /><path d={d} className="belt-move" /></g>
      })}
      {CHUTES.map((id, i) => {
        const y = chuteY(i)
        const d = `M${SORTER.x + 52} ${SORTER.y}C430 ${SORTER.y} 440 ${y} 512 ${y}`
        const f = chuteFlight[id]
        return (
          <g key={id}>
            <path d={d} className="belt" />
            <path d={d} className="belt-move" />
            {f && <path d={`M612 ${y + 4}L686 ${y + 8}`} className="loader" />}
          </g>
        )
      })}

      {CHECKIN.map((id, i) => <Desk key={id} y={deskY(i)} label={id} />)}
      {CHECKIN.map((id, i) => <Antenna key={id} x={150} y={deskY(i) - 22} />)}

      <g className="sorter">
        <circle cx={SORTER.x} cy={SORTER.y} r="52" className="drum" />
        <g className="spin" style={{ transformOrigin: `${SORTER.x}px ${SORTER.y}px` }}>
          {[0, 45, 90, 135].map(a => (
            <line key={a} x1={SORTER.x - 44} y1={SORTER.y} x2={SORTER.x + 44} y2={SORTER.y} transform={`rotate(${a} ${SORTER.x} ${SORTER.y})`} />
          ))}
        </g>
        <circle cx={SORTER.x} cy={SORTER.y} r="10" className="hub" />
        <text x={SORTER.x} y={SORTER.y + 72} className="lbl">Sorter · {counts['SORT-A'] || 0} bags</text>
      </g>
      <Antenna x={SORTER.x} y={SORTER.y - 76} />

      {CHUTES.map((id, i) => {
        const y = chuteY(i)
        const f = chuteFlight[id]
        return (
          <g key={id} className={`chute ${f ? '' : 'idle'}`}>
            <path d={`M512 ${y - 12}H600L612 ${y + 12}H524Z`} className="slide" />
            <text x="556" y={y + 30} className="lbl small">{id}{f ? '' : ' · spare'}</text>
            <Antenna x={494} y={y - 22} />
          </g>
        )
      })}

      {flights.map(f => {
        const i = CHUTES.indexOf(f.chute)
        return i >= 0 ? <Plane key={f.flight_id} y={chuteY(i)} flight={f} closed={f.status === 'CLOSED'} /> : null
      })}

      {bags.map(b => {
        const s = spot[b.location]
        if (!s) return null
        const h = hash(b.tag_id)
        const x = s.x + ((h % 100) / 100 - 0.5) * s.w
        const y = s.y + (((h >> 7) % 100) / 100 - 0.5) * s.h
        return (
          <g key={b.tag_id}>
            <title>{`${b.tag_id} · ${b.passenger_name} · ${b.flight_id} · ${b.status}`}</title>
            <Suitcase x={x} y={y} color={COLORS[b.status] || '#fff'} problem={PROBLEM.includes(b.status)} />
          </g>
        )
      })}

      <g className="legend" transform="translate(16 436)">
        {[['In transit', '#38BDF8'], ['Delayed / misrouted', '#F59E0B'], ['Loaded', '#34D399'], ['Offloaded / left behind', '#F87171']].map(([l, c], i) => (
          <g key={l} transform={`translate(${i * 200} 0)`}>
            <rect x="0" y="-11" width="14" height="11" rx="2" fill={c} />
            <path d="M4 -11V-14H10V-11" fill="none" stroke={c} strokeWidth="1.5" />
            <text x="22" y="-1">{l}</text>
          </g>
        ))}
      </g>
    </svg>
  )
}

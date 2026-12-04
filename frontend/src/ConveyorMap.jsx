import React, { useMemo } from 'react'

const CHECKIN = ['CHK-1', 'CHK-2', 'CHK-3']
const CHUTES = ['MU-01', 'MU-02', 'MU-03', 'MU-04', 'MU-05', 'MU-06']
const COLORS = {
  IN_TRANSIT: '#38BDF8', DELAYED: '#F59E0B', MISROUTED: '#FB923C', LOADED: '#34D399',
  RECONCILED: '#34D399', OFFLOADED: '#F87171', LEFT_BEHIND: '#F87171', HELD: '#94A3B8',
}

function hash(s) {
  let h = 0
  for (const c of s) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return h
}

export default function ConveyorMap({ bags, flights }) {
  const nodes = useMemo(() => {
    const n = {}
    CHECKIN.forEach((id, i) => (n[id] = { x: 30, y: 70 + i * 110, w: 96, h: 46, kind: 'chk', label: id }))
    n['SORT-A'] = { x: 300, y: 180, r: 50, kind: 'sorter', label: 'SORT-A' }
    CHUTES.forEach((id, i) => (n[id] = { x: 500, y: 22 + i * 58, w: 100, h: 40, kind: 'chute', label: id }))
    flights.forEach(f => {
      const c = n[f.chute]
      if (c) n[`LOAD-${f.flight_id}`] = { x: 700, y: c.y, w: 150, h: 40, kind: 'load', label: `✈ ${f.flight_id}`, closed: f.status === 'CLOSED' }
    })
    return n
  }, [flights])

  const center = id => {
    const n = nodes[id]
    if (!n) return null
    return n.r ? { x: n.x, y: n.y } : { x: n.x + n.w / 2, y: n.y + n.h / 2 }
  }

  const links = []
  CHECKIN.forEach(id => links.push([nodes[id].x + nodes[id].w, nodes[id].y + nodes[id].h / 2, 250, 180]))
  CHUTES.forEach(id => links.push([350, 180, nodes[id].x, nodes[id].y + 20]))
  flights.forEach(f => {
    const c = nodes[f.chute]
    if (c) links.push([c.x + c.w, c.y + 20, 700, c.y + 20])
  })

  const counts = {}
  bags.forEach(b => (counts[b.location] = (counts[b.location] || 0) + 1))

  return (
    <svg viewBox="0 0 870 400" className="conveyor">
      {links.map(([x1, y1, x2, y2], i) => {
        const mx = (x1 + x2) / 2
        const d = `M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`
        return (
          <g key={i}>
            <path d={d} className="belt" />
            <path d={d} className="belt-flow" />
          </g>
        )
      })}
      {Object.entries(nodes).map(([id, n]) =>
        n.r ? (
          <g key={id}>
            <circle cx={n.x} cy={n.y} r={n.r} className="node sorter" />
            <text x={n.x} y={n.y - 4} className="nl">SORTER</text>
            <text x={n.x} y={n.y + 14} className="ns">{counts[id] || 0} bags</text>
          </g>
        ) : (
          <g key={id}>
            <rect x={n.x} y={n.y} width={n.w} height={n.h} rx="8" className={`node ${n.kind} ${n.closed ? 'closed' : ''}`} />
            <text x={n.x + n.w / 2} y={n.y + n.h / 2 + 4} className="nl">{n.label}</text>
            {counts[id] ? <text x={n.x + n.w - 6} y={n.y - 5} className="nc">{counts[id]}</text> : null}
          </g>
        ),
      )}
      {bags.map(b => {
        const c = center(b.location)
        if (!c) return null
        const h = hash(b.tag_id)
        const n = nodes[b.location]
        const spreadX = n.r ? 60 : n.w - 16
        const spreadY = n.r ? 60 : n.h - 14
        const x = c.x + ((h % 100) / 100 - 0.5) * spreadX
        const y = c.y + (((h >> 7) % 100) / 100 - 0.5) * spreadY
        const alert = ['DELAYED', 'MISROUTED', 'OFFLOADED', 'LEFT_BEHIND'].includes(b.status)
        return (
          <circle key={b.tag_id} cx={x} cy={y} r={alert ? 5.5 : 4} fill={COLORS[b.status] || '#fff'} className={alert ? 'bag pulse' : 'bag'}>
            <title>{`${b.tag_id} · ${b.passenger_name} · ${b.flight_id} · ${b.status}`}</title>
          </circle>
        )
      })}
      <g className="legend" transform="translate(20 392)">
        {[['In transit', '#38BDF8'], ['Delayed / misrouted', '#F59E0B'], ['Loaded', '#34D399'], ['Offloaded / left behind', '#F87171']].map(([l, c], i) => (
          <g key={l} transform={`translate(${i * 190} 0)`}>
            <circle r="5" fill={c} cy="-4" />
            <text x="10" y="0">{l}</text>
          </g>
        ))}
      </g>
    </svg>
  )
}

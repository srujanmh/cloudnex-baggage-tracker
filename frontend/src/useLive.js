import { useEffect, useRef, useState } from 'react'

// One WebSocket to the live-updates API. Reconnects with back-off, sends a
// keep-alive every 4 minutes (API Gateway closes idle sockets after 10), and
// reports 'live' | 'connecting' | 'offline' | 'off' (no WebSocket configured).
export default function useLive(url, getToken, onMessage) {
  const [state, setState] = useState(url ? 'connecting' : 'off')
  const handler = useRef(onMessage)
  handler.current = onMessage

  useEffect(() => {
    if (!url) { setState('off'); return undefined }
    let ws = null, closed = false, retry = 0, timer = null, ping = null
    const open = async () => {
      if (closed) return
      setState('connecting')
      let token = null
      try { token = getToken ? await getToken() : null } catch { token = null }
      if (closed) return
      ws = new WebSocket(token ? `${url}?token=${encodeURIComponent(token)}` : url)
      ws.onopen = () => {
        retry = 0
        setState('live')
        ping = setInterval(() => { try { ws.send(JSON.stringify({ action: 'ping' })) } catch { /* reconnects below */ } }, 240000)
      }
      ws.onmessage = ev => {
        try {
          const msg = JSON.parse(ev.data)
          if (msg.kind && msg.kind !== 'pong') handler.current?.(msg)
        } catch { /* ignore malformed */ }
      }
      ws.onclose = () => {
        clearInterval(ping)
        if (closed) return
        setState('offline')
        retry = Math.min(retry + 1, 6)
        timer = setTimeout(open, 1000 * 2 ** (retry - 1))
      }
      ws.onerror = () => { try { ws.close() } catch { /* already closed */ } }
    }
    open()
    return () => {
      closed = true
      clearTimeout(timer)
      clearInterval(ping)
      try { ws?.close() } catch { /* ignore */ }
    }
  }, [url, getToken])

  return state
}

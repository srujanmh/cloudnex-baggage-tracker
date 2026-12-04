import React, { useState } from 'react'
import { isStaff } from './cognito.js'

const API = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')

async function post(path, body, token) {
  const r = await fetch(`${API}${path}`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(body),
  })
  return { status: r.status, body: await r.json().catch(() => ({})) }
}

// Sign in / create account for passengers and staff.
// The role buttons decide which kind of account may sign in here: a passenger
// account is refused on the Staff side and a staff account on the Passenger side.
// New staff need the staff access code (AWS Secrets Manager); with it their new
// account is put straight into the Cognito "staff" group.
export default function SignIn({ cognito, onSignedIn, onCancel }) {
  const [role, setRole] = useState('passenger')
  const [mode, setMode] = useState('signin')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [code, setCode] = useState('')
  const [staffCode, setStaffCode] = useState('')
  const [newPass, setNewPass] = useState('')
  const [challenge, setChallenge] = useState(null)
  const [joining, setJoining] = useState(false)   // a new staff sign-up that still has to join the staff group
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState(null)
  const staffSide = role === 'staff'

  const pickRole = r => { setRole(r); setMode('signin'); setMsg(null); setJoining(false) }

  const run = fn => async ev => {
    ev?.preventDefault()
    setBusy(true); setMsg(null)
    try { await fn() } catch (e) {
      if (e.code === 'UserNotConfirmedException') { setMode('confirm'); cognito.resend(email.trim()).catch(() => {}) }
      setMsg({ bad: true, text: e.message })
    } finally { setBusy(false) }
  }

  // Every successful Cognito sign-in ends here: enforce the chosen role.
  const finish = async session => {
    if (staffSide && !isStaff(session)) {
      if (joining) {
        const r = await post('/api/staff/join', { code: staffCode.trim() }, session.idToken)
        if (r.status !== 200) {
          await cognito.signOut(session)
          throw new Error('That staff access code is not right, so the account was not made staff.')
        }
        const fresh = await cognito.refresh(session)   // the new token carries the staff group
        if (!isStaff(fresh)) throw new Error('Could not finish joining staff. Please sign in again.')
        setJoining(false)
        return onSignedIn(fresh)
      }
      await cognito.signOut(session)
      throw new Error('This is a passenger account, so it cannot sign in as staff. Choose Passenger above.')
    }
    if (!staffSide && isStaff(session)) {
      await cognito.signOut(session)
      throw new Error('This is a staff account. Choose Staff above to sign in.')
    }
    return onSignedIn(session)
  }

  const signIn = run(async () => {
    const r = await cognito.signIn(email.trim(), password)
    if (r.challenge) { setChallenge(r.session); setMode('newpass'); setMsg({ text: 'First sign-in: choose your own password.' }); return }
    await finish(r)
  })
  const signUp = run(async () => {
    if (staffSide) {
      const v = await post('/api/staff/verify-code', { code: staffCode.trim() })
      if (!v.body.ok) throw new Error('That staff access code is not right. Ask your supervisor for the current code.')
      setJoining(true)
    }
    await cognito.signUp(name.trim(), email.trim(), password)
    setMode('confirm'); setMsg({ text: `We emailed a 6-digit code to ${email.trim()}.` })
  })
  const confirm = run(async () => {
    await cognito.confirm(email.trim(), code.trim())
    await finish(await cognito.signIn(email.trim(), password))
  })
  const setNew = run(async () => finish(await cognito.newPassword(email.trim(), newPass, challenge)))
  const forgot = run(async () => {
    await cognito.forgot(email.trim())
    setMode('reset'); setMsg({ text: `If ${email.trim()} has an account, a reset code is on its way.` })
  })
  const reset = run(async () => {
    await cognito.reset(email.trim(), code.trim(), newPass)
    await finish(await cognito.signIn(email.trim(), newPass))
  })

  const field = (label, value, set, type = 'text', extra = {}) => (
    <label className="sfield"><span>{label}</span>
      <input type={type} value={value} onChange={e => set(e.target.value)} required disabled={busy} {...extra} />
    </label>
  )
  const who = staffSide ? 'staff' : 'passenger'
  const title = {
    signin: staffSide ? 'Staff sign in' : 'Passenger sign in',
    signup: staffSide ? 'Create a staff account' : 'Create a passenger account',
    confirm: 'Confirm your email', newpass: 'Set your password', forgot: 'Reset your password', reset: 'Reset your password',
  }[mode]

  return (
    <div className="signin" data-testid="signin">
      <div className="roles" role="tablist" aria-label="Sign in as">
        <button type="button" role="tab" aria-selected={!staffSide} className={`roletab ${!staffSide ? 'on' : ''}`}
                data-testid="role-passenger" onClick={() => pickRole('passenger')} disabled={busy}>
          <span className="ico">🧳</span><span><b>Passenger</b><small>Track my own bags</small></span>
        </button>
        <button type="button" role="tab" aria-selected={staffSide} className={`roletab ${staffSide ? 'on' : ''}`}
                data-testid="role-staff" onClick={() => pickRole('staff')} disabled={busy}>
          <span className="ico">🛂</span><span><b>Staff</b><small>Run the operations board</small></span>
        </button>
      </div>
      <div className="signin-head">
        <b>{title}</b>
        <span className="muted small">
          {staffSide ? 'Only staff accounts can sign in here. New staff need the staff access code from their supervisor.'
            : 'Passengers see only their own bags, live.'}
        </span>
      </div>
      {mode === 'signin' && (
        <form onSubmit={signIn}>
          {field('Email', email, setEmail, 'email', { autoComplete: 'username', autoFocus: true })}
          {field('Password', password, setPassword, 'password', { autoComplete: 'current-password' })}
          <div className="srow">
            <button type="submit" className="primary" disabled={busy}>{busy ? 'Signing in…' : `Sign in as ${who}`}</button>
            <button type="button" data-testid="go-signup" onClick={() => { setMode('signup'); setMsg(null) }}>
              {staffSide ? 'New staff? Create staff account' : 'New passenger? Create account'}
            </button>
            <button type="button" className="linkish" onClick={() => { setMode('forgot'); setMsg(null) }}>Forgot password</button>
            {onCancel && <button type="button" className="linkish" onClick={onCancel}>Cancel</button>}
          </div>
        </form>
      )}
      {mode === 'signup' && (
        <form onSubmit={signUp}>
          {field('Your name', name, setName, 'text', { autoComplete: 'name', maxLength: 60, autoFocus: true })}
          {field('Email', email, setEmail, 'email', { autoComplete: 'username' })}
          {field('Password (8+ characters, with a number)', password, setPassword, 'password', { autoComplete: 'new-password', minLength: 8 })}
          {staffSide && field('Staff access code', staffCode, setStaffCode, 'text', { autoComplete: 'off', minLength: 4, 'data-testid': 'staff-code' })}
          <div className="srow">
            <button type="submit" className="primary" disabled={busy}>{staffSide ? 'Create staff account' : 'Create account'}</button>
            <button type="button" onClick={() => { setMode('signin'); setMsg(null) }}>I have an account</button>
          </div>
        </form>
      )}
      {mode === 'confirm' && (
        <form onSubmit={confirm}>
          {field('6-digit code from the email', code, setCode, 'text', { inputMode: 'numeric', autoComplete: 'one-time-code', autoFocus: true })}
          {!password && field('Password', password, setPassword, 'password', { autoComplete: 'current-password' })}
          <div className="srow">
            <button type="submit" className="primary" disabled={busy}>Confirm and sign in</button>
            <button type="button" onClick={run(async () => { await cognito.resend(email.trim()); setMsg({ text: 'New code sent.' }) })}>Send a new code</button>
          </div>
        </form>
      )}
      {mode === 'newpass' && (
        <form onSubmit={setNew}>
          {field('New password (8+ characters, with a number)', newPass, setNewPass, 'password', { autoComplete: 'new-password', minLength: 8, autoFocus: true })}
          <div className="srow"><button type="submit" className="primary" disabled={busy}>Save and sign in</button></div>
        </form>
      )}
      {mode === 'forgot' && (
        <form onSubmit={forgot}>
          {field('Email', email, setEmail, 'email', { autoComplete: 'username', autoFocus: true })}
          <div className="srow">
            <button type="submit" className="primary" disabled={busy}>Email me a code</button>
            <button type="button" onClick={() => setMode('signin')}>Back</button>
          </div>
        </form>
      )}
      {mode === 'reset' && (
        <form onSubmit={reset}>
          {field('Code from the email', code, setCode, 'text', { inputMode: 'numeric', autoFocus: true })}
          {field('New password', newPass, setNewPass, 'password', { autoComplete: 'new-password', minLength: 8 })}
          <div className="srow"><button type="submit" className="primary" disabled={busy}>Reset and sign in</button></div>
        </form>
      )}
      {msg && <div className={`smsg ${msg.bad ? 'bad' : ''}`} role="status">{msg.text}</div>}
    </div>
  )
}

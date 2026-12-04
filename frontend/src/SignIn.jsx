import React, { useState } from 'react'

// Sign in / create account / confirm email / set a new password / reset password.
export default function SignIn({ cognito, onSignedIn, onCancel }) {
  const [mode, setMode] = useState('signin')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [code, setCode] = useState('')
  const [newPass, setNewPass] = useState('')
  const [challenge, setChallenge] = useState(null)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState(null)

  const run = fn => async ev => {
    ev?.preventDefault()
    setBusy(true); setMsg(null)
    try { await fn() } catch (e) {
      if (e.code === 'UserNotConfirmedException') { setMode('confirm'); cognito.resend(email).catch(() => {}) }
      setMsg({ bad: true, text: e.message })
    } finally { setBusy(false) }
  }

  const signIn = run(async () => {
    const r = await cognito.signIn(email.trim(), password)
    if (r.challenge) { setChallenge(r.session); setMode('newpass'); setMsg({ text: 'Choose your own password to finish setting up your staff account.' }); return }
    onSignedIn(r)
  })
  const signUp = run(async () => {
    await cognito.signUp(name.trim(), email.trim(), password)
    setMode('confirm'); setMsg({ text: `We emailed a 6-digit code to ${email.trim()}.` })
  })
  const confirm = run(async () => {
    await cognito.confirm(email.trim(), code.trim())
    onSignedIn(await cognito.signIn(email.trim(), password))
  })
  const setNew = run(async () => onSignedIn(await cognito.newPassword(email.trim(), newPass, challenge)))
  const forgot = run(async () => {
    await cognito.forgot(email.trim())
    setMode('reset'); setMsg({ text: `If ${email.trim()} has an account, a reset code is on its way.` })
  })
  const reset = run(async () => {
    await cognito.reset(email.trim(), code.trim(), newPass)
    onSignedIn(await cognito.signIn(email.trim(), newPass))
  })

  const field = (label, value, set, type = 'text', extra = {}) => (
    <label className="sfield"><span>{label}</span>
      <input type={type} value={value} onChange={e => set(e.target.value)} required disabled={busy} {...extra} />
    </label>
  )

  return (
    <div className="signin" data-testid="signin">
      <div className="signin-head">
        <b>{{ signin: 'Sign in', signup: 'Create a passenger account', confirm: 'Confirm your email', newpass: 'Set your password', forgot: 'Reset your password', reset: 'Reset your password' }[mode]}</b>
        <span className="muted small">Staff and passengers use the same sign-in. Passengers see only their own bags.</span>
      </div>
      {mode === 'signin' && (
        <form onSubmit={signIn}>
          {field('Email', email, setEmail, 'email', { autoComplete: 'username', autoFocus: true })}
          {field('Password', password, setPassword, 'password', { autoComplete: 'current-password', minLength: 8 })}
          <div className="srow">
            <button type="submit" className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
            <button type="button" onClick={() => { setMode('signup'); setMsg(null) }}>New passenger? Create account</button>
            <button type="button" className="linkish" onClick={() => { setMode('forgot'); setMsg(null) }}>Forgot password</button>
            {onCancel && <button type="button" className="linkish" onClick={onCancel}>Cancel</button>}
          </div>
        </form>
      )}
      {mode === 'signup' && (
        <form onSubmit={signUp}>
          {field('Your name (as on your ticket)', name, setName, 'text', { autoComplete: 'name', maxLength: 60, autoFocus: true })}
          {field('Email', email, setEmail, 'email', { autoComplete: 'username' })}
          {field('Password (8+ characters, with a number)', password, setPassword, 'password', { autoComplete: 'new-password', minLength: 8 })}
          <div className="srow">
            <button type="submit" className="primary" disabled={busy}>Create account</button>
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

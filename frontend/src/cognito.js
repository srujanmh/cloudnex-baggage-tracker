// Amazon Cognito sign-in from the browser: plain HTTPS calls to the user pool API.
// The session (ID + refresh token) is kept in localStorage so a reload stays signed in.

const STORE = 'cloudnex-session'

const FRIENDLY = {
  NotAuthorizedException: 'Wrong email or password.',
  UserNotFoundException: 'Wrong email or password.',
  UserNotConfirmedException: 'Please confirm your email first. We have sent you a code.',
  UsernameExistsException: 'An account with this email already exists. Sign in instead.',
  CodeMismatchException: 'That code is not right. Check the latest email.',
  ExpiredCodeException: 'That code has expired. Ask for a new one.',
  LimitExceededException: 'Too many attempts. Please wait a minute and try again.',
  TooManyRequestsException: 'Too many attempts. Please wait a minute and try again.',
  InvalidParameterException: 'Please check the details you entered.',
}

export function createCognito({ region, userPoolId, clientId }) {
  const endpoint = `https://cognito-idp.${region}.amazonaws.com/`

  async function call(target, body) {
    const r = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-amz-json-1.1', 'X-Amz-Target': `AWSCognitoIdentityProviderService.${target}` },
      body: JSON.stringify({ ClientId: clientId, ...body }),
    })
    const j = await r.json().catch(() => ({}))
    if (!r.ok) {
      const code = (j.__type || '').split('#').pop()
      const msg = code === 'InvalidPasswordException' ? (j.message || '').replace(/^.*?: /, '') : (FRIENDLY[code] || j.message || 'Sign-in failed')
      throw Object.assign(new Error(msg), { code })
    }
    return j
  }

  const toSession = (res, email, prevRefresh) => {
    const idToken = res.AuthenticationResult.IdToken
    const claims = decode(idToken)
    const s = {
      idToken, refreshToken: res.AuthenticationResult.RefreshToken || prevRefresh,
      exp: claims.exp * 1000, sub: claims.sub, email: claims.email || email,
      name: claims.name || (claims.email || email || '').split('@')[0], groups: claims['cognito:groups'] || [],
    }
    save(s)
    return s
  }

  return {
    userPoolId,
    async signIn(email, password) {
      const r = await call('InitiateAuth', { AuthFlow: 'USER_PASSWORD_AUTH', AuthParameters: { USERNAME: email, PASSWORD: password } })
      if (r.ChallengeName === 'NEW_PASSWORD_REQUIRED') return { challenge: 'NEW_PASSWORD_REQUIRED', session: r.Session }
      if (r.ChallengeName) throw new Error(`Unsupported sign-in step: ${r.ChallengeName}`)
      return toSession(r, email)
    },
    async newPassword(email, password, session) {
      const r = await call('RespondToAuthChallenge', {
        ChallengeName: 'NEW_PASSWORD_REQUIRED', Session: session,
        ChallengeResponses: { USERNAME: email, NEW_PASSWORD: password },
      })
      return toSession(r, email)
    },
    signUp: (name, email, password) => call('SignUp', {
      Username: email, Password: password,
      UserAttributes: [{ Name: 'email', Value: email }, { Name: 'name', Value: name }],
    }),
    confirm: (email, code) => call('ConfirmSignUp', { Username: email, ConfirmationCode: code }),
    resend: email => call('ResendConfirmationCode', { Username: email }),
    forgot: email => call('ForgotPassword', { Username: email }),
    reset: (email, code, password) => call('ConfirmForgotPassword', { Username: email, ConfirmationCode: code, Password: password }),
    async refresh(s) {
      const r = await call('InitiateAuth', { AuthFlow: 'REFRESH_TOKEN_AUTH', AuthParameters: { REFRESH_TOKEN: s.refreshToken } })
      return toSession(r, s.email, s.refreshToken)
    },
    async signOut(s) {
      clearSession()
      if (s?.refreshToken) await call('RevokeToken', { Token: s.refreshToken }).catch(() => {})
    },
  }
}

export function decode(jwt) {
  const part = jwt.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')
  const json = decodeURIComponent(atob(part).split('').map(c => '%' + c.charCodeAt(0).toString(16).padStart(2, '0')).join(''))
  return JSON.parse(json)
}

export function loadSession() {
  try { return JSON.parse(window.localStorage.getItem(STORE) || 'null') } catch { return null }
}
function save(s) {
  try { window.localStorage.setItem(STORE, JSON.stringify(s)) } catch { /* private mode: session lasts this tab */ }
}
export function clearSession() {
  try { window.localStorage.removeItem(STORE) } catch { /* ignore */ }
}

export const isStaff = s => !!s && (s.groups || []).includes('staff')

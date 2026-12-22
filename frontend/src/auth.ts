/** JWT 鉴权前端封装：token 存储、登录、带鉴权头的 fetch。 */
const TOKEN_KEY = 'agent_token'

export interface LoginResult {
  access_token: string
  token_type: string
  expires_in: number
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token)
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY)
}

/** 登录：成功后把 token 存 localStorage，失败抛错供界面提示。 */
export async function login(username: string, password: string): Promise<void> {
  const resp = await fetch('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password })
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) {
    throw new Error(data.detail || '登录失败')
  }
  setToken((data as LoginResult).access_token)
}

/** 校验当前 token 是否有效；失效返回 false（触发回到登录页）。 */
export async function verifyToken(): Promise<boolean> {
  const token = getToken()
  if (!token) return false
  try {
    const resp = await fetch('/auth/me', {
      headers: { Authorization: 'Bearer ' + token }
    })
    if (!resp.ok) {
      clearToken()
      return false
    }
    return true
  } catch {
    return false
  }
}

/** 带鉴权头的 fetch 包装：自动附加 Bearer token。 */
export function authFetch(url: string, init: RequestInit = {}): Promise<Response> {
  const token = getToken()
  const headers = new Headers(init.headers)
  if (token) headers.set('Authorization', 'Bearer ' + token)
  return fetch(url, { ...init, headers })
}

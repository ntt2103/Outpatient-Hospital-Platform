import { useCallback, useEffect, useRef, useState } from 'react'

function csrfCookie() {
  const cookies = document.cookie.split(';').map(value => value.trim())
  for (const name of ['__Host-cnpm_csrf=', 'cnpm_csrf=']) {
    const match = cookies.find(value => value.startsWith(name))
    if (match) return match.slice(name.length)
  }
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
    readonly fields: Record<string, string | string[]>,
    readonly details: unknown,
  ) {
    super(message)
  }
}

export interface MutationKey {
  key: string
  signature: string
}

export function mutationKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

interface ApiOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH'
  body?: unknown
  signal?: AbortSignal
  key?: string
}

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  const { method = 'GET', body, signal, key } = options
  const headers = new Headers({ Accept: 'application/json' })
  if (method !== 'GET' && path !== '/auth/login') {
    if (!csrfCookie()) await api('/auth/csrf', { signal })
    const csrfToken = csrfCookie()
    if (csrfToken) headers.set('X-CSRF-Token', csrfToken)
  }
  if (body !== undefined && !(body instanceof FormData)) headers.set('Content-Type', 'application/json')
  if (key) headers.set('Idempotency-Key', key)
  const response = await fetch(`/api/v1${path}`, {
    method,
    headers,
    signal,
    credentials: 'same-origin',
    body: body === undefined || body instanceof FormData ? body : JSON.stringify(body),
  })

  if (response.status === 204) return undefined as T
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    if (response.status === 401 && path !== '/auth/login' && path !== '/auth/me') {
      window.dispatchEvent(new Event('session-expired'))
    }
    throw new ApiError(
      payload?.message ?? (response.status >= 500 ? 'Máy chủ tạm thời chưa phản hồi.' : 'Không thể hoàn tất thao tác.'),
      response.status,
      payload?.code ?? 'REQUEST_FAILED',
      payload?.field_errors ?? {},
      payload?.details,
    )
  }
  return payload as T
}

export function useMutation() {
  const attempt = useRef<MutationKey | null>(null)
  return useCallback(<T,>(path: string, method: ApiOptions['method'], body?: unknown, idempotent = false) => {
    let key: string | undefined
    if (idempotent) {
      const signature = JSON.stringify({ path, method, body })
      if (attempt.current?.signature !== signature) {
        attempt.current = { key: mutationKey(), signature }
      }
      key = attempt.current.key
    }
    return api<T>(path, { method, body, key })
  }, [])
}

export function query(path: string, params: Record<string, string | number | undefined>) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  return search.size ? `${path}?${search}` : path
}

export function useResource<T>(path: string | null, revision = 0) {
  const [data, setData] = useState<T | undefined>()
  const [loading, setLoading] = useState(Boolean(path))
  const [error, setError] = useState<unknown>()
  const [reloadToken, setReloadToken] = useState(0)
  const reload = useCallback(() => setReloadToken(current => current + 1), [])

  useEffect(() => {
    if (!path) {
      setLoading(false)
      return
    }
    const controller = new AbortController()
    setLoading(true)
    setError(undefined)
    api<T>(path, { signal: controller.signal })
      .then(result => {
        if (!controller.signal.aborted) setData(result)
      })
      .catch(failure => {
        if (!controller.signal.aborted) setError(failure)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [path, revision, reloadToken])

  return { data, loading, error, reload }
}

export function errorText(error: unknown) {
  return error instanceof ApiError ? error.message : 'Không thể kết nối. Hãy kiểm tra mạng và thử lại.'
}

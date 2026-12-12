import { config, userManager } from "@/lib/auth"

/** A failed API call, carrying the server's stable error code and correlation ID (RFC 9457 problem). */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly correlationId: string | null

  constructor(status: number, code: string, message: string, correlationId: string | null) {
    super(message)
    this.status = status
    this.code = code
    this.correlationId = correlationId
  }

  get forbidden() {
    return this.status === 403
  }
}

async function problemOf(res: Response): Promise<ApiError> {
  const cid = res.headers.get("X-Correlation-ID")
  try {
    const body = await res.json()
    if (typeof body?.title === "string") {
      return new ApiError(res.status, body.title, body.detail ?? body.title, body.correlation_id ?? cid)
    }
    if (Array.isArray(body?.detail)) {
      // FastAPI request validation: report the first field, never echo the raw input back.
      const first = body.detail[0]
      const where = Array.isArray(first?.loc) ? first.loc.slice(1).join(".") : "request"
      return new ApiError(res.status, "VALIDATION_ERROR", `Invalid ${where}: ${first?.msg ?? "rejected"}`, cid)
    }
  } catch {
    /* not JSON */
  }
  return new ApiError(res.status, `HTTP_${res.status}`, res.statusText || "Request failed", cid)
}

export async function api<T>(path: string, init: { method?: "GET" | "POST"; body?: unknown } = {}): Promise<T> {
  const user = await userManager.getUser()
  if (!user || user.expired) {
    throw new ApiError(401, "UNAUTHENTICATED", "Your session has expired. Sign in again.", null)
  }
  let res: Response
  try {
    res = await fetch(`${config.apiUrl}${path}`, {
      method: init.method ?? "GET",
      headers: {
        Authorization: `Bearer ${user.access_token}`,
        ...(init.body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
    })
  } catch {
    throw new ApiError(0, "API_UNREACHABLE", "The PromoOps API is unreachable. Is the stack running?", null)
  }
  if (!res.ok) throw await problemOf(res)
  return (await res.json()) as T
}

export const qs = (params: Record<string, string | number | boolean | null | undefined>) => {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "" && v !== false) sp.set(k, String(v))
  }
  const s = sp.toString()
  return s ? `?${s}` : ""
}

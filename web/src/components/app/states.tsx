import { AlertTriangle, Inbox, Lock, LogIn, RefreshCw, ServerCrash } from "lucide-react"
import type { ReactNode } from "react"

import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { ApiError } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { cn } from "@/lib/utils"

/** Placeholder rows shaped like the table that will replace them. */
export function TableSkeleton({ rows = 8, cols = 6 }: { rows?: number; cols?: number }) {
  return (
    <div className="divide-y" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, r) => (
        <div key={r} className="flex gap-4 px-3 py-2.5">
          {Array.from({ length: cols }).map((_, c) => (
            <Skeleton key={c} className={cn("h-3.5", c === 0 ? "w-28" : "flex-1")} />
          ))}
        </div>
      ))}
    </div>
  )
}

function StateFrame({ icon, title, children, tone = "neutral", className }: {
  icon: ReactNode
  title: string
  children?: ReactNode
  tone?: "neutral" | "danger" | "warning"
  className?: string
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center gap-2 px-6 py-12 text-center", className)}>
      <div
        className={cn(
          "flex size-9 items-center justify-center rounded-full",
          tone === "danger" && "bg-red-50 text-red-600",
          tone === "warning" && "bg-amber-50 text-amber-600",
          tone === "neutral" && "bg-muted text-muted-foreground",
        )}
      >
        {icon}
      </div>
      <p className="text-sm font-medium">{title}</p>
      {children && <div className="max-w-md text-[13px] text-muted-foreground">{children}</div>}
    </div>
  )
}

export function EmptyState({ title, children, className }: { title: string; children?: ReactNode; className?: string }) {
  return <StateFrame icon={<Inbox className="size-4" />} title={title} className={className}>{children}</StateFrame>
}

export function Forbidden({ what }: { what: string }) {
  return (
    <StateFrame icon={<Lock className="size-4" />} title="You don't have access to this" tone="warning">
      Your role does not include {what}. Access is enforced by the API, not just hidden here. Ask an
      operations manager if you need it.
    </StateFrame>
  )
}

export function SessionExpired() {
  const { signIn } = useAuth()
  return (
    <StateFrame icon={<LogIn className="size-4" />} title="Your session has expired" tone="warning">
      <p>Sign in again to continue. Nothing you were viewing was changed.</p>
      <Button size="sm" className="mt-3 h-7" onClick={() => void signIn()}>
        <LogIn className="size-3.5" /> Sign in
      </Button>
    </StateFrame>
  )
}

export function ErrorState({ error, onRetry, className }: { error: unknown; onRetry?: () => void; className?: string }) {
  if (error instanceof ApiError && error.forbidden) return <Forbidden what="this data" />
  if (error instanceof ApiError && error.status === 401) return <SessionExpired />
  const api = error instanceof ApiError ? error : null
  const upstream = api && (api.status === 503 || api.status === 502 || api.status === 0)
  return (
    <StateFrame
      icon={upstream ? <ServerCrash className="size-4" /> : <AlertTriangle className="size-4" />}
      title={upstream ? "A system this page depends on is unavailable" : "This data could not be loaded"}
      tone="danger"
      className={className}
    >
      <p>{api?.message ?? (error instanceof Error ? error.message : "Unexpected error.")}</p>
      {api && (
        <p className="mt-1 font-mono text-[11px] text-muted-foreground/80">
          {api.code}
          {api.correlationId && ` · correlation ${api.correlationId}`}
        </p>
      )}
      {onRetry && (
        <Button variant="outline" size="sm" className="mt-3 h-7" onClick={onRetry}>
          <RefreshCw className="size-3.5" /> Retry
        </Button>
      )}
    </StateFrame>
  )
}

/** A non-blocking notice: some of the page loaded, some did not. */
export function InlineNotice({ tone = "warning", children }: { tone?: "warning" | "danger" | "info"; children: ReactNode }) {
  return (
    <div
      role="status"
      className={cn(
        "flex items-start gap-2 rounded-md border px-3 py-2 text-[13px]",
        tone === "warning" && "border-amber-200 bg-amber-50 text-amber-900",
        tone === "danger" && "border-red-200 bg-red-50 text-red-900",
        tone === "info" && "border-teal-200 bg-teal-50/60 text-teal-900",
      )}
    >
      <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
      <div>{children}</div>
    </div>
  )
}

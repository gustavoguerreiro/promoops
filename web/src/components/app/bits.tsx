import { Database, FlaskConical } from "lucide-react"
import type { ReactNode } from "react"

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { fmtAgo, fmtDateTime, humanize } from "@/lib/format"
import { cn } from "@/lib/utils"

type Tone = "neutral" | "teal" | "green" | "amber" | "red" | "blue"

const TONES: Record<Tone, string> = {
  neutral: "bg-zinc-100 text-zinc-700 ring-zinc-200",
  teal: "bg-teal-50 text-teal-800 ring-teal-200",
  green: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  amber: "bg-amber-50 text-amber-800 ring-amber-200",
  red: "bg-red-50 text-red-700 ring-red-200",
  blue: "bg-sky-50 text-sky-800 ring-sky-200",
}

const DOTS: Record<Tone, string> = {
  neutral: "bg-zinc-400",
  teal: "bg-teal-600",
  green: "bg-emerald-500",
  amber: "bg-amber-500",
  red: "bg-red-500",
  blue: "bg-sky-500",
}

/** Status words map to a tone once, here, so the same state looks the same on every page. */
const STATUS_TONES: Record<string, Tone> = {
  UP: "green", SUCCEEDED: "green", APPROVED: "green", SUBMITTED: "green", completed: "green", success: "green",
  SHIPPED: "green", DELIVERED: "green", OPEN: "amber", PENDING: "amber", DEGRADED: "amber", WARNING: "amber",
  RUNNING: "blue", IN_PRODUCTION: "blue", IN_TRANSIT: "blue", PRE_PRODUCTION: "blue", SUBMITTING: "blue",
  SKIPPED_LOCKED: "neutral", EXPIRED: "neutral", RESOLVED: "neutral", INFO: "teal", partial: "amber",
  DOWN: "red", FAILED: "red", REJECTED: "red", CRITICAL: "red", EXCEPTION: "red", ON_HOLD: "red",
  NEEDS_ATTENTION: "red", EXECUTION_UNCERTAIN: "amber", failed: "red", forbidden: "red", tool_error: "amber",
  upstream_error: "red", internal_error: "red", budget_exceeded: "amber", refused: "red",
}

export function toneOf(status: string): Tone {
  return STATUS_TONES[status] ?? "neutral"
}

export function Badge({ tone = "neutral", children, className }: { tone?: Tone; children: ReactNode; className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center gap-1 whitespace-nowrap rounded px-1.5 text-[11px] font-medium ring-1 ring-inset",
        TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  )
}

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const tone = toneOf(status)
  return (
    <Badge tone={tone}>
      <span className={cn("size-1.5 rounded-full", DOTS[tone])} />
      {label ?? humanize(status)}
    </Badge>
  )
}

export function PageHeader({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3 border-b bg-card px-6 py-4">
      <div className="min-w-0">
        <h1 className="text-[15px] font-semibold tracking-tight">{title}</h1>
        {description && <p className="mt-0.5 text-[13px] text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  )
}

/** A bordered panel with a compact title bar: the building block of every page. */
export function Panel({ title, meta, actions, children, className, bodyClassName }: {
  title?: ReactNode
  meta?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  bodyClassName?: string
}) {
  return (
    <section className={cn("overflow-hidden rounded-lg border bg-card", className)}>
      {(title || actions) && (
        <header className="flex min-h-10 items-center justify-between gap-3 border-b px-3 py-1.5">
          <div className="flex min-w-0 items-baseline gap-2">
            {title && <h2 className="truncate text-[13px] font-semibold">{title}</h2>}
            {meta && <span className="truncate text-xs text-muted-foreground">{meta}</span>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-1.5">{actions}</div>}
        </header>
      )}
      <div className={bodyClassName}>{children}</div>
    </section>
  )
}

/** Where the numbers came from and how fresh they are. Every upstream read is labelled synthetic. */
export function SourceNote({ source, retrievedAt, simulated = true }: { source: string; retrievedAt?: string | null; simulated?: boolean }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      <Database className="size-3" />
      <span className="font-mono">{source}</span>
      {simulated && <span className="text-muted-foreground/70">(simulated)</span>}
      {retrievedAt && (
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="tabular cursor-default">· {fmtAgo(retrievedAt)}</span>
          </TooltipTrigger>
          <TooltipContent>Retrieved {fmtDateTime(retrievedAt)}</TooltipContent>
        </Tooltip>
      )}
    </span>
  )
}

export function SyntheticTag() {
  return (
    <Badge tone="amber" className="gap-1">
      <FlaskConical className="size-3" /> Synthetic data
    </Badge>
  )
}

/** Key figures in one bordered strip: dense, scannable, no decorative cards. */
export function StatStrip({ items }: {
  items: { label: string; value: ReactNode; hint?: ReactNode; tone?: "default" | "warn" | "bad" | "good"; testId?: string }[]
}) {
  return (
    <div className="grid overflow-hidden rounded-lg border bg-card sm:grid-cols-3 xl:grid-cols-6">
      {items.map((it, i) => (
        <div key={it.label} data-testid={it.testId} className={cn("px-4 py-3", i > 0 && "border-t sm:border-l sm:border-t-0")}>
          <div className="text-xs text-muted-foreground">{it.label}</div>
          <div
            className={cn(
              "tabular mt-1 text-xl font-semibold tracking-tight",
              it.tone === "warn" && "text-amber-700",
              it.tone === "bad" && "text-red-600",
              it.tone === "good" && "text-emerald-700",
            )}
          >
            {it.value}
          </div>
          {it.hint && <div className="mt-0.5 truncate text-[11px] text-muted-foreground">{it.hint}</div>}
        </div>
      ))}
    </div>
  )
}

export function KeyValues({ rows, className }: { rows: [string, ReactNode][]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[140px_1fr] gap-x-4 gap-y-1.5 text-[13px]", className)}>
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted-foreground">{k}</dt>
          <dd className="min-w-0 break-words">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

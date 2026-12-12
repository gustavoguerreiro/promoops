import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ArrowUp, ChevronDown, FileText, History, Plus, Wrench } from "lucide-react"
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react"

import { Badge, KeyValues, StatusBadge } from "@/components/app/bits"
import { EmptyState, ErrorState, InlineNotice, TableSkeleton } from "@/components/app/states"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import { ApiError, api } from "@/lib/api"
import { fmtAgo, fmtDateTime, fmtDuration, fmtInt, fmtMoney, humanize } from "@/lib/format"
import type { AgentRun, QuoteRef, RunSummary } from "@/lib/types"
import { cn } from "@/lib/utils"

const SUGGESTIONS = [
  "Can we ship 2,000 customized blue water bottles to Miami within 10 business days?",
  "Why hasn't PO-10245 shipped?",
  "Can we ship 500 black mugs to Chicago within 7 business days?",
  "What is the status of PO-10247?",
]

const RUN_STATUS_TEXT: Record<string, string> = {
  completed: "Completed",
  budget_exceeded: "Stopped: budget reached",
  refused: "Refused",
  truncated: "Answer truncated",
  timeout: "Timed out",
  provider_error: "Model provider error",
  unsupported: "Not supported",
  failed: "Failed",
}

type Exchange = { id: string; question: string; run?: AgentRun; error?: unknown; pending?: boolean }

function QuoteCard({ quote, customers, onDraft, busy }: {
  quote: QuoteRef
  customers: { customer_number: string; customer_name: string }[]
  onDraft: (quoteId: string, customer: string) => void
  busy: boolean
}) {
  const [customer, setCustomer] = useState("")
  const tone = quote.verdict === "FEASIBLE" ? "green" : quote.verdict === "AT_RISK" ? "amber" : "red"
  const expired = quote.expires_at ? new Date(quote.expires_at).getTime() < Date.now() : false
  return (
    <div className="rounded-md border bg-card" data-testid="quote-card">
      <div className="flex items-center justify-between gap-2 border-b px-3 py-2">
        <div className="flex items-center gap-2 text-[13px] font-medium">
          <FileText className="size-3.5 text-muted-foreground" /> Quotation preview
        </div>
        <Badge tone={tone}>{humanize(quote.verdict)}</Badge>
      </div>
      <div className="flex flex-wrap items-end justify-between gap-3 px-3 py-2.5">
        <KeyValues
          className="grid-cols-[90px_1fr]"
          rows={[
            ["Total", <span className="tabular text-base font-semibold">{fmtMoney(quote.grand_total, quote.currency)}</span>],
            ["Valid until", <span>{fmtDateTime(quote.expires_at)} {expired && <Badge tone="neutral" className="ml-1">Expired</Badge>}</span>],
            ["Quote", <span className="font-mono text-xs">{quote.quote_id ?? "not saved"}</span>],
          ]}
        />
        {quote.quote_id && quote.verdict !== "NOT_FEASIBLE" && customers.length > 0 && !expired && (
          <div className="flex items-center gap-2">
            <Select value={customer} onValueChange={setCustomer}>
              <SelectTrigger className="h-8 w-52 text-[13px]" aria-label="Customer for the draft">
                <SelectValue placeholder="Choose customer" />
              </SelectTrigger>
              <SelectContent>
                {customers.map((c) => (
                  <SelectItem key={c.customer_number} value={c.customer_number}>{c.customer_number} · {c.customer_name}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button size="sm" className="h-8" disabled={!customer || busy} onClick={() => onDraft(quote.quote_id!, customer)}>
              Draft purchase order
            </Button>
          </div>
        )}
      </div>
    </div>
  )
}

function ToolSummary({ run }: { run: AgentRun }) {
  const [open, setOpen] = useState(false)
  const tools = run.steps.filter((s) => s.kind !== "model_turn")
  return (
    <div className="rounded-md border">
      <button type="button" onClick={() => setOpen((o) => !o)} className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-muted-foreground hover:bg-muted/40" aria-expanded={open}>
        <Wrench className="size-3.5" />
        <span>
          {fmtInt(run.tool_calls)} tool call(s) · {fmtInt(run.model_turns)} model turn(s) · {fmtInt(run.input_tokens + run.output_tokens)} tokens · est. ${run.estimated_cost_usd}
        </span>
        <ChevronDown className={cn("ml-auto size-3.5 transition-transform", open && "rotate-180")} />
      </button>
      {open && (
        <table className="w-full border-t text-xs" data-testid="tool-steps">
          <tbody>
            {(tools.length ? tools : run.steps).map((s) => (
              <tr key={s.seq} className="border-b last:border-b-0">
                <td className="w-8 px-3 py-1.5 text-muted-foreground tabular">{s.seq}</td>
                <td className="px-2 py-1.5 font-mono">{s.name}</td>
                <td className="px-2 py-1.5 text-muted-foreground">{humanize(s.kind)}</td>
                <td className="px-2 py-1.5"><StatusBadge status={s.outcome} />{s.error_code && <span className="ml-1 font-mono text-[11px] text-muted-foreground">{s.error_code}</span>}</td>
                <td className="px-3 py-1.5 text-right tabular text-muted-foreground">{fmtDuration(s.duration_ms)}</td>
              </tr>
            ))}
            {run.steps.length === 0 && <tr><td className="px-3 py-2 text-muted-foreground">No steps recorded.</td></tr>}
          </tbody>
        </table>
      )}
    </div>
  )
}

function Answer({ ex, customers, onDraft, busy }: { ex: Exchange; customers: { customer_number: string; customer_name: string }[]; onDraft: (q: string, c: string) => void; busy: boolean }) {
  if (ex.pending) {
    return (
      <div className="flex items-center gap-2 text-[13px] text-muted-foreground" role="status">
        <span className="size-1.5 animate-pulse rounded-full bg-teal-600" /> Working: calling PromoOps tools on your behalf…
      </div>
    )
  }
  if (ex.error) {
    const e = ex.error instanceof ApiError ? ex.error : null
    return (
      <InlineNotice tone="danger">
        {e?.message ?? "The assistant could not answer."}
        {e && <span className="ml-1 font-mono text-[11px]">({e.code}{e.correlationId ? ` · ${e.correlationId}` : ""})</span>}
      </InlineNotice>
    )
  }
  const run = ex.run!
  const partial = Object.keys(run.unavailable_servers).length > 0
  return (
    <div className="space-y-3" data-testid="agent-answer">
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge status={run.status === "completed" ? (partial ? "partial" : "completed") : run.status === "unsupported" ? "INFO" : "failed"} label={partial && run.status === "completed" ? "Partial answer" : RUN_STATUS_TEXT[run.status] ?? humanize(run.status)} />
        <span className="text-xs text-muted-foreground">{run.provider_label}</span>
      </div>
      {partial && (
        <InlineNotice>
          Some systems were unavailable, so this answer may be incomplete:{" "}
          {Object.entries(run.unavailable_servers).map(([k, v]) => `${k} (${humanize(v)})`).join(", ")}.
        </InlineNotice>
      )}
      <div className="whitespace-pre-wrap text-[13px] leading-relaxed">{run.answer || <span className="text-muted-foreground">No answer text.</span>}</div>
      {run.ungrounded_figures.length > 0 && (
        <InlineNotice>
          These figures were not found in any tool result, so treat them as unverified: {run.ungrounded_figures.join(", ")}
        </InlineNotice>
      )}
      {run.quotes.map((q, i) => (
        <QuoteCard key={q.quote_id ?? i} quote={q} customers={customers} onDraft={onDraft} busy={busy} />
      ))}
      <ToolSummary run={run} />
    </div>
  )
}

export default function AssistantPage() {
  const qc = useQueryClient()
  const [thread, setThread] = useState<Exchange[]>([])
  const [input, setInput] = useState("")
  const endRef = useRef<HTMLDivElement>(null)
  const history = useQuery({ queryKey: ["agent-history"], queryFn: () => api<RunSummary[]>("/api/v1/agent/history") })
  const customers = useQuery({ queryKey: ["my-customers"], queryFn: () => api<{ customer_number: string; customer_name: string }[]>("/api/v1/me/customers") })

  const ask = useMutation({
    mutationFn: async (question: string) => {
      const created = await api<AgentRun>("/api/v1/agent/runs", { method: "POST", body: { question } })
      // The stored run carries the step-by-step tool summary; fall back to the immediate result.
      const stored = await api<AgentRun>(`/api/v1/agent/runs/${created.run_id}`).catch(() => null)
      return stored ? { ...stored, quotes: created.quotes } : created
    },
    onMutate: (question) => {
      const id = crypto.randomUUID()
      setThread((t) => [...t, { id, question, pending: true }])
      return { id }
    },
    onSuccess: (run, _q, ctx) => setThread((t) => t.map((e) => (e.id === ctx?.id ? { ...e, run, pending: false } : e))),
    onError: (error, _q, ctx) => setThread((t) => t.map((e) => (e.id === ctx?.id ? { ...e, error, pending: false } : e))),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["agent-history"] })
      void qc.invalidateQueries({ queryKey: ["approvals"] })
    },
  })

  const openPast = useMutation({
    mutationFn: (s: RunSummary) => api<AgentRun>(`/api/v1/agent/runs/${s.run_id}`),
    onSuccess: (run, s) => setThread([{ id: s.run_id, question: s.question, run }]),
  })

  useEffect(() => {
    // Braces matter: scrollIntoView may return a Promise, which React would take for a cleanup function.
    void endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" })
  }, [thread])

  const send = (text: string) => {
    const q = text.trim()
    if (!q || ask.isPending || q.length > 2000) return
    setInput("")
    ask.mutate(q)
  }
  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    send(input)
  }
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault()
      send(input)
    }
  }
  const draft = (quoteId: string, customer: string) => send(`Draft a purchase order from quote ${quoteId} for customer ${customer}`)

  return (
    <div className="flex h-full min-h-0">
      <aside className="hidden w-72 shrink-0 flex-col border-r bg-card lg:flex">
        <div className="flex h-12 items-center justify-between border-b px-3">
          <span className="flex items-center gap-2 text-[13px] font-semibold"><History className="size-3.5 text-muted-foreground" /> Your questions</span>
          <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => setThread([])}><Plus className="size-3.5" /> New</Button>
        </div>
        <div className="flex-1 overflow-y-auto">
          {history.isPending ? (
            <TableSkeleton rows={8} cols={1} />
          ) : history.isError ? (
            <ErrorState error={history.error} onRetry={() => void history.refetch()} />
          ) : history.data.length === 0 ? (
            <EmptyState title="No questions yet" />
          ) : (
            <ul className="divide-y" data-testid="agent-history">
              {history.data.map((s) => (
                <li key={s.run_id}>
                  <button type="button" onClick={() => openPast.mutate(s)} className="w-full px-3 py-2 text-left hover:bg-muted/50">
                    <div className="line-clamp-2 text-[13px]">{s.question}</div>
                    <div className="mt-1 flex items-center gap-2 text-[11px] text-muted-foreground">
                      <StatusBadge status={s.status} label={RUN_STATUS_TEXT[s.status] ?? s.status} />
                      <span className="tabular">{fmtAgo(s.started_at)}</span>
                      <span className="tabular ml-auto">{fmtInt(s.tool_calls)} tools</span>
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex h-12 shrink-0 items-center justify-between border-b bg-card px-6">
          <div>
            <h1 className="text-[15px] font-semibold tracking-tight">Assistant</h1>
          </div>
          <span className="text-xs text-muted-foreground">Acts with your permissions only · answers are grounded in tool results</span>
        </div>

        <div className="flex-1 overflow-y-auto">
          <div className="mx-auto max-w-3xl space-y-6 px-6 py-6">
            {thread.length === 0 && !openPast.isPending && (
              <div className="pt-8">
                <h2 className="text-base font-semibold">Ask about feasibility, orders or quotes</h2>
                <p className="mt-1 text-[13px] text-muted-foreground">
                  The assistant calls inventory, catalog, logistics and order tools as you, then explains the result. Prices and
                  dates come from Python rules, never from the model.
                </p>
                <div className="mt-5 grid gap-2 sm:grid-cols-2" data-testid="suggestions">
                  {SUGGESTIONS.map((s) => (
                    <button key={s} type="button" onClick={() => send(s)} className="rounded-md border bg-card px-3 py-2.5 text-left text-[13px] hover:border-teal-300 hover:bg-teal-50/40">
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {openPast.isPending && <TableSkeleton rows={4} cols={1} />}
            {openPast.isError && <ErrorState error={openPast.error} />}
            {thread.map((ex) => (
              <div key={ex.id} className="space-y-3">
                <div className="flex justify-end">
                  <div className="max-w-[85%] rounded-lg bg-zinc-900 px-3 py-2 text-[13px] text-white">{ex.question}</div>
                </div>
                <Answer ex={ex} customers={customers.data ?? []} onDraft={draft} busy={ask.isPending} />
              </div>
            ))}
            <div ref={endRef} />
          </div>
        </div>

        <form onSubmit={onSubmit} className="shrink-0 border-t bg-card px-6 py-3">
          <div className="mx-auto flex max-w-3xl items-end gap-2">
            <Textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKey}
              placeholder="Ask a question… (Enter to send, Shift+Enter for a new line)"
              aria-label="Question"
              rows={2}
              maxLength={2000}
              className="min-h-[44px] resize-none text-[13px]"
            />
            <Button type="submit" size="icon" className="size-9 shrink-0" disabled={!input.trim() || ask.isPending} aria-label="Send">
              <ArrowUp className="size-4" />
            </Button>
          </div>
          <p className="mx-auto mt-1.5 max-w-3xl text-[11px] text-muted-foreground">
            Drafting a purchase order never submits it: a manager must approve it first. Data is synthetic.
          </p>
        </form>
      </section>
    </div>
  )
}

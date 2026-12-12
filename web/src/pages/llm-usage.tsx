import { keepPreviousData, useQuery } from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"

import { PageHeader, Panel, StatStrip, StatusBadge } from "@/components/app/bits"
import { DataTable } from "@/components/app/data-table"
import { EmptyState, ErrorState, TableSkeleton } from "@/components/app/states"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import { api } from "@/lib/api"
import { fmtDate, fmtDateTime, fmtDuration, fmtInt, shortId } from "@/lib/format"
import type { RunSummary, Usage } from "@/lib/types"
import { useState } from "react"

const usd = (s: string) => `$${Number(s).toFixed(4)}` // estimates only; display precision, not accounting

const runColumns: ColumnDef<RunSummary>[] = [
  { accessorKey: "started_at", header: "Started", cell: ({ getValue }) => <span className="tabular">{fmtDateTime(getValue<string>())}</span> },
  { accessorKey: "requested_by", header: "User", cell: ({ getValue }) => <span className="font-mono text-xs">{shortId(getValue<string>())}</span> },
  { accessorKey: "question", header: "Question", meta: { className: "w-full max-w-0" }, cell: ({ getValue }) => <span className="block truncate">{getValue<string>()}</span> },
  { accessorKey: "status", header: "Status", cell: ({ getValue }) => <StatusBadge status={getValue<string>()} /> },
  { accessorKey: "model", header: "Model", cell: ({ row }) => <span className="font-mono text-xs text-muted-foreground">{row.original.model}{row.original.mode === "scripted" && " (simulated)"}</span> },
  { accessorKey: "model_turns", header: "Requests", meta: { align: "right" } },
  { accessorKey: "tool_calls", header: "Tools", meta: { align: "right" } },
  { id: "tokens", header: "Tokens in/out", meta: { align: "right" }, accessorFn: (r) => r.input_tokens + r.output_tokens, cell: ({ row }) => `${fmtInt(row.original.input_tokens)} / ${fmtInt(row.original.output_tokens)}` },
  { accessorKey: "estimated_cost_usd", header: "Est. cost", meta: { align: "right" }, sortingFn: (a, b) => Number(a.original.estimated_cost_usd) - Number(b.original.estimated_cost_usd), cell: ({ getValue }) => usd(getValue<string>()) },
  { accessorKey: "duration_ms", header: "Latency", meta: { align: "right" }, cell: ({ getValue }) => fmtDuration(getValue<number | null>()) },
]

export default function LlmUsagePage() {
  const [days, setDays] = useState("14")
  const q = useQuery({ queryKey: ["llm-usage", days], queryFn: () => api<Usage>(`/api/v1/llm-usage?days=${days}`), placeholderData: keepPreviousData })
  const d = q.data
  const maxRuns = Math.max(1, ...(d?.daily.map((x) => x.runs) ?? [1]))

  return (
    <>
      <PageHeader
        title="LLM usage"
        description="Model requests, tool invocations, tokens, estimated cost and latency of agent runs."
        actions={
          <Select value={days} onValueChange={setDays}>
            <SelectTrigger className="h-8 w-36 text-[13px]" aria-label="Window"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="1">Last 24 hours</SelectItem>
              <SelectItem value="7">Last 7 days</SelectItem>
              <SelectItem value="14">Last 14 days</SelectItem>
              <SelectItem value="30">Last 30 days</SelectItem>
            </SelectContent>
          </Select>
        }
      />
      <div className="space-y-4 p-6">
        {q.isPending ? (
          <Skeleton className="h-[84px] w-full rounded-lg" />
        ) : q.isError ? (
          <Panel><ErrorState error={q.error} onRetry={() => void q.refetch()} /></Panel>
        ) : (
          <StatStrip
            items={[
              { label: "Agent runs", value: fmtInt(d!.totals.runs), hint: Object.entries(d!.by_status).map(([k, v]) => `${v} ${k}`).join(" · ") || "none", testId: "stat-runs" },
              { label: "Model requests", value: fmtInt(d!.totals.model_requests) },
              { label: "Tool invocations", value: fmtInt(d!.totals.tool_invocations) },
              { label: "Tokens in / out", value: `${fmtInt(d!.totals.input_tokens)} / ${fmtInt(d!.totals.output_tokens)}`, hint: `${fmtInt(d!.totals.cache_read_input_tokens)} cache-read` },
              { label: "Estimated cost", value: usd(d!.totals.estimated_cost_usd), hint: "From the pricing table" },
              { label: "Run latency", value: fmtDuration(d!.totals.avg_duration_ms), hint: `p95 ${fmtDuration(d!.totals.p95_duration_ms)}` },
            ]}
          />
        )}

        {d && (
          <div className="grid gap-4 xl:grid-cols-2">
            <Panel title="Daily activity" meta={`${d.window_days}-day window`}>
              {d.daily.length === 0 ? (
                <EmptyState title="No agent runs in this window" />
              ) : (
                <table className="w-full text-[13px]">
                  <thead><tr className="border-b bg-muted/40 text-xs text-muted-foreground"><th className="h-8 px-3 text-left font-medium">Day</th><th className="px-3 text-left font-medium">Runs</th><th className="px-3 text-right font-medium">Tools</th><th className="px-3 text-right font-medium">Est. cost</th></tr></thead>
                  <tbody>
                    {d.daily.map((x) => (
                      <tr key={x.date} className="border-b last:border-b-0">
                        <td className="tabular h-9 px-3">{fmtDate(x.date)}</td>
                        <td className="px-3">
                          <div className="flex items-center gap-2">
                            <div className="h-1.5 w-40 rounded-full bg-zinc-100"><div className="h-full rounded-full bg-teal-600" style={{ width: `${(x.runs / maxRuns) * 100}%` }} /></div>
                            <span className="tabular">{x.runs}</span>
                          </div>
                        </td>
                        <td className="tabular px-3 text-right">{fmtInt(x.tool_invocations)}</td>
                        <td className="tabular px-3 text-right">{usd(x.estimated_cost_usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Panel>
            <Panel title="By model" meta={d.pricing_note}>
              {d.by_model.length === 0 ? (
                <EmptyState title="No model usage" />
              ) : (
                <table className="w-full text-[13px]">
                  <thead><tr className="border-b bg-muted/40 text-xs text-muted-foreground"><th className="h-8 px-3 text-left font-medium">Model</th><th className="px-3 text-left font-medium">Mode</th><th className="px-3 text-right font-medium">Runs</th><th className="px-3 text-right font-medium">Output tokens</th><th className="px-3 text-right font-medium">Est. cost</th></tr></thead>
                  <tbody>
                    {d.by_model.map((m) => (
                      <tr key={m.mode + m.model} className="border-b last:border-b-0">
                        <td className="h-9 px-3 font-mono text-xs">{m.model}</td>
                        <td className="px-3">{m.mode === "scripted" ? <span className="text-muted-foreground">Scripted (simulated)</span> : m.mode}</td>
                        <td className="tabular px-3 text-right">{fmtInt(m.runs)}</td>
                        <td className="tabular px-3 text-right">{fmtInt(m.output_tokens)}</td>
                        <td className="tabular px-3 text-right">{usd(m.estimated_cost_usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Panel>
          </div>
        )}

        <Panel title="Recent sessions" meta="Latest 50 runs in the window, all users">
          {q.isPending ? (
            <TableSkeleton cols={8} />
          ) : q.isError ? null : (
            <DataTable data={d!.recent} columns={runColumns} testId="usage-runs-table" getRowId={(r) => r.run_id} empty={<EmptyState title="No agent runs in this window" />} />
          )}
        </Panel>
      </div>
    </>
  )
}

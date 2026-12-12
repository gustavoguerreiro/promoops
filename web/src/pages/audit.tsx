import { keepPreviousData, useQuery } from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"
import { Search, X } from "lucide-react"
import { useDeferredValue, useState } from "react"

import { PageHeader, Panel, StatusBadge } from "@/components/app/bits"
import { DataTable } from "@/components/app/data-table"
import { EmptyState, ErrorState, InlineNotice, TableSkeleton } from "@/components/app/states"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { api, qs } from "@/lib/api"
import { fmtDateTime, fmtDuration, fmtMoney, shortId } from "@/lib/format"
import type { Decision, ToolInvocation } from "@/lib/types"

const OUTCOMES = ["success", "tool_error", "upstream_error", "forbidden", "internal_error"] as const

function CorrelationLink({ id, onPick }: { id: string | null; onPick: (id: string) => void }) {
  if (!id) return <span className="text-muted-foreground">—</span>
  return (
    <button type="button" onClick={(e) => { e.stopPropagation(); onPick(id) }} className="font-mono text-xs text-teal-700 hover:underline" title="Show every call with this correlation ID">
      {id.slice(0, 13)}
    </button>
  )
}

function ToolInvocations() {
  const [outcome, setOutcome] = useState("all")
  const [tool, setTool] = useState("")
  const [correlation, setCorrelation] = useState("")
  const toolTerm = useDeferredValue(tool.trim())
  const corrTerm = useDeferredValue(correlation.trim())
  const invalid = (toolTerm !== "" && !/^[a-z_]{1,64}$/.test(toolTerm)) || (corrTerm !== "" && !/^[A-Za-z0-9-]{8,64}$/.test(corrTerm))
  const q = useQuery({
    queryKey: ["audit-tools", outcome, toolTerm, corrTerm],
    queryFn: () => api<ToolInvocation[]>(`/api/v1/audit/tool-invocations${qs({ outcome: outcome === "all" ? null : outcome, tool: toolTerm, correlation_id: corrTerm, limit: 200 })}`),
    enabled: !invalid,
    placeholderData: keepPreviousData,
  })
  const columns: ColumnDef<ToolInvocation>[] = [
    { accessorKey: "occurred_at", header: "Time", cell: ({ getValue }) => <span className="tabular">{fmtDateTime(getValue<string>())}</span> },
    { accessorKey: "server_name", header: "Server", cell: ({ getValue }) => <span className="font-mono text-xs text-muted-foreground">{getValue<string>()}</span> },
    { accessorKey: "tool_name", header: "Tool", cell: ({ getValue }) => <span className="font-mono text-xs font-medium">{getValue<string>()}</span> },
    { accessorKey: "outcome", header: "Outcome", cell: ({ row }) => <span className="flex items-center gap-1.5"><StatusBadge status={row.original.outcome} />{row.original.error_code && <span className="font-mono text-[11px] text-muted-foreground">{row.original.error_code}</span>}</span> },
    { accessorKey: "subject", header: "Subject", cell: ({ getValue }) => <span className="font-mono text-xs" title={getValue<string | null>() ?? ""}>{shortId(getValue<string | null>())}</span> },
    { accessorKey: "client_id", header: "Client", cell: ({ getValue }) => <span className="font-mono text-xs text-muted-foreground">{getValue<string | null>() ?? "—"}</span> },
    { accessorKey: "duration_ms", header: "Duration", meta: { align: "right" }, cell: ({ getValue }) => fmtDuration(getValue<number>()) },
    { accessorKey: "correlation_id", header: "Correlation", enableSorting: false, cell: ({ getValue }) => <CorrelationLink id={getValue<string | null>()} onPick={setCorrelation} /> },
  ]
  return (
    <>
      <div className="flex flex-wrap items-center gap-3 border-b px-3 py-2">
        <Select value={outcome} onValueChange={setOutcome}>
          <SelectTrigger className="h-8 w-44 text-[13px]" aria-label="Outcome"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All outcomes</SelectItem>
            {OUTCOMES.map((o) => <SelectItem key={o} value={o}>{o === "forbidden" ? "Authorization failures" : o.replace("_", " ")}</SelectItem>)}
          </SelectContent>
        </Select>
        <div className="relative">
          <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input value={tool} onChange={(e) => setTool(e.target.value)} placeholder="Tool name, e.g. get_order_status" aria-label="Tool name" className="h-8 w-64 pl-7 font-mono text-xs" maxLength={64} />
        </div>
        <div className="relative">
          <Input value={correlation} onChange={(e) => setCorrelation(e.target.value)} placeholder="Correlation ID" aria-label="Correlation ID" className="h-8 w-72 pr-7 font-mono text-xs" maxLength={64} />
          {correlation && <button type="button" onClick={() => setCorrelation("")} className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground" aria-label="Clear correlation filter"><X className="size-3.5" /></button>}
        </div>
      </div>
      {invalid ? (
        <div className="p-3"><InlineNotice>Tool names are lowercase with underscores; correlation IDs are 8–64 letters, digits or hyphens.</InlineNotice></div>
      ) : q.isPending ? (
        <TableSkeleton cols={8} />
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <DataTable data={q.data} columns={columns} testId="audit-tools-table" getRowId={(r) => r.id} empty={<EmptyState title="No tool invocations match these filters" />} />
      )}
    </>
  )
}

function Decisions() {
  const q = useQuery({ queryKey: ["audit-decisions"], queryFn: () => api<Decision[]>("/api/v1/audit/decisions") })
  const columns: ColumnDef<Decision>[] = [
    { accessorKey: "created_at", header: "Requested", cell: ({ getValue }) => <span className="tabular">{fmtDateTime(getValue<string>())}</span> },
    { accessorKey: "approval_id", header: "Approval", cell: ({ getValue }) => <span className="font-mono text-xs">{getValue<string>().slice(0, 8)}</span> },
    { accessorKey: "requester", header: "Requester", cell: ({ getValue }) => <span className="font-mono text-xs">{shortId(getValue<string>())}</span> },
    { accessorKey: "amount", header: "Amount", meta: { align: "right" }, sortingFn: (a, b) => Number(a.original.amount) - Number(b.original.amount), cell: ({ row }) => fmtMoney(row.original.amount, row.original.currency) },
    { accessorKey: "status", header: "Decision", cell: ({ getValue }) => <StatusBadge status={getValue<string>()} /> },
    { accessorKey: "decided_by", header: "Decided by", cell: ({ getValue }) => <span className="font-mono text-xs">{shortId(getValue<string | null>())}</span> },
    { accessorKey: "decided_at", header: "Decided", cell: ({ getValue }) => <span className="tabular text-muted-foreground">{fmtDateTime(getValue<string | null>())}</span> },
    { accessorKey: "execution_status", header: "Execution outcome", cell: ({ row }) => (row.original.execution_status ? <span className="flex items-center gap-1.5"><StatusBadge status={row.original.execution_status} />{row.original.erp_purchase_order_number && <span className="font-mono text-[11px] text-muted-foreground">{row.original.erp_purchase_order_number}</span>}</span> : <span className="text-muted-foreground">—</span>) },
    { accessorKey: "decision_note", header: "Note", meta: { className: "max-w-56" }, cell: ({ getValue }) => <span className="block truncate text-muted-foreground">{getValue<string | null>() ?? "—"}</span> },
  ]
  if (q.isPending) return <TableSkeleton cols={8} />
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />
  return <DataTable data={q.data} columns={columns} testId="audit-decisions-table" getRowId={(r) => r.approval_id} empty={<EmptyState title="No approval requests recorded" />} />
}

export default function AuditPage() {
  const [tab, setTab] = useState<"tools" | "decisions">("tools")
  return (
    <>
      <PageHeader title="Audit and activity" description="Every MCP tool call, authorization failure, approval decision and ERP execution outcome, newest first." />
      <div className="p-6">
        <Panel
          title={
            <Tabs value={tab} onValueChange={(v) => setTab(v as typeof tab)}>
              <TabsList className="h-8">
                <TabsTrigger value="tools" className="text-xs">Tool invocations</TabsTrigger>
                <TabsTrigger value="decisions" className="text-xs">Approvals and execution</TabsTrigger>
              </TabsList>
            </Tabs>
          }
          meta="Append-only records · latest 200"
        >
          {tab === "tools" ? <ToolInvocations /> : <Decisions />}
        </Panel>
      </div>
    </>
  )
}

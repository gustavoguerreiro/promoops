import { useQuery } from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"
import { RefreshCw } from "lucide-react"

import { PageHeader, Panel, StatusBadge } from "@/components/app/bits"
import { DataTable } from "@/components/app/data-table"
import { EmptyState, ErrorState, TableSkeleton } from "@/components/app/states"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { api } from "@/lib/api"
import { fmtAgo, fmtDateTime, fmtDuration } from "@/lib/format"
import type { Integration, Job } from "@/lib/types"
import { cn } from "@/lib/utils"

const DESCRIPTIONS: Record<string, string> = {
  legacy_erp: "Legacy ERP (SOAP simulator): orders and purchase-order submission",
  carrier_api: "Carrier REST simulator: rates, transit times, tracking",
  catalog_graphql: "Product catalog (GraphQL simulator): products and pricing",
  object_storage: "S3-compatible object storage: product assets",
  identity_provider: "Keycloak: token signing keys (JWKS)",
}

/** Each bar is one recorded check (oldest left). Height is latency; colour is the recorded status. */
function CheckHistory({ recent }: { recent: Integration["recent"] }) {
  const points = [...recent].reverse()
  const max = Math.max(...points.map((p) => p.latency_ms ?? 0), 1)
  return (
    <div className="flex h-6 items-end gap-0.5" aria-label="Recent checks">
      {points.map((p, i) => (
        <Tooltip key={i}>
          <TooltipTrigger asChild>
            <span
              className={cn("w-1.5 rounded-sm", p.status === "UP" ? "bg-teal-500/80" : p.status === "DEGRADED" ? "bg-amber-500" : "bg-red-500")}
              style={{ height: p.status === "DOWN" ? "100%" : `${Math.max(12, ((p.latency_ms ?? 0) / max) * 100)}%` }}
            />
          </TooltipTrigger>
          <TooltipContent>{p.status} · {p.latency_ms ?? "—"} ms · {fmtDateTime(p.checked_at)}</TooltipContent>
        </Tooltip>
      ))}
    </div>
  )
}

const integrationColumns: ColumnDef<Integration>[] = [
  {
    accessorKey: "integration",
    header: "Integration",
    cell: ({ getValue }) => (
      <div>
        <div className="font-mono text-xs font-medium">{getValue<string>()}</div>
        <div className="text-xs text-muted-foreground">{DESCRIPTIONS[getValue<string>()] ?? ""}</div>
      </div>
    ),
  },
  { accessorKey: "status", header: "Status", cell: ({ getValue }) => <StatusBadge status={getValue<string>()} /> },
  { accessorKey: "latency_ms", header: "Latency", meta: { align: "right" }, cell: ({ getValue }) => (getValue<number | null>() === null ? "—" : `${getValue<number>()} ms`) },
  { accessorKey: "last_success_at", header: "Last success", cell: ({ getValue }) => <span className="tabular" title={fmtDateTime(getValue<string | null>())}>{fmtAgo(getValue<string | null>())}</span> },
  { accessorKey: "checked_at", header: "Checked (freshness)", cell: ({ getValue }) => <span className="tabular text-muted-foreground">{fmtAgo(getValue<string>())}</span> },
  { accessorKey: "error_code", header: "Error", cell: ({ getValue }) => (getValue<string | null>() ? <span className="font-mono text-xs text-red-700">{getValue<string>()}</span> : <span className="text-muted-foreground">—</span>) },
  { id: "history", header: "Recent checks", enableSorting: false, cell: ({ row }) => <CheckHistory recent={row.original.recent} /> },
]

const jobColumns: ColumnDef<Job>[] = [
  { accessorKey: "started_at", header: "Started", cell: ({ getValue }) => <span className="tabular">{fmtDateTime(getValue<string>())}</span> },
  { accessorKey: "job_name", header: "Job", cell: ({ getValue }) => <span className="font-mono text-xs font-medium">{getValue<string>()}</span> },
  { accessorKey: "status", header: "Status", cell: ({ getValue }) => <StatusBadge status={getValue<string>()} /> },
  { accessorKey: "duration_ms", header: "Duration", meta: { align: "right" }, cell: ({ getValue }) => fmtDuration(getValue<number | null>()) },
  { accessorKey: "error_code", header: "Error", cell: ({ getValue }) => (getValue<string | null>() ? <span className="font-mono text-xs text-red-700">{getValue<string>()}</span> : <span className="text-muted-foreground">—</span>) },
  {
    accessorKey: "summary",
    header: "Outcome",
    enableSorting: false,
    meta: { className: "w-full max-w-0" },
    cell: ({ getValue }) => (
      <span className="block truncate font-mono text-[11px] text-muted-foreground">
        {Object.entries(getValue<Record<string, unknown>>()).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join("  ")}
      </span>
    ),
  },
]

export default function IntegrationsPage() {
  const integrations = useQuery({ queryKey: ["integrations"], queryFn: () => api<Integration[]>("/api/v1/integrations"), refetchInterval: 30_000 })
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => api<Job[]>("/api/v1/jobs"), refetchInterval: 30_000 })
  return (
    <>
      <PageHeader
        title="Integrations"
        description="Health of the simulated upstream systems, probed every minute by the check_integrations background job."
        actions={
          <Button variant="outline" size="sm" className="h-7" onClick={() => { void integrations.refetch(); void jobs.refetch() }}>
            <RefreshCw className={integrations.isFetching ? "size-3.5 animate-spin" : "size-3.5"} /> Refresh
          </Button>
        }
      />
      <div className="space-y-4 p-6">
        <Panel title="Upstream systems" meta="All endpoints are local simulators">
          {integrations.isPending ? (
            <TableSkeleton rows={5} cols={6} />
          ) : integrations.isError ? (
            <ErrorState error={integrations.error} onRetry={() => void integrations.refetch()} />
          ) : (
            <DataTable data={integrations.data} columns={integrationColumns} testId="integrations-table" getRowId={(r) => r.integration} empty={<EmptyState title="No checks recorded yet">The worker records the first check within a minute of starting.</EmptyState>} />
          )}
        </Panel>
        <Panel title="Background job runs" meta="Celery worker · every run is recorded, including skipped and failed runs">
          {jobs.isPending ? (
            <TableSkeleton rows={8} cols={6} />
          ) : jobs.isError ? (
            <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} />
          ) : (
            <DataTable data={jobs.data} columns={jobColumns} testId="jobs-table" getRowId={(r) => r.id} empty={<EmptyState title="No job runs recorded" />} />
          )}
        </Panel>
      </div>
    </>
  )
}

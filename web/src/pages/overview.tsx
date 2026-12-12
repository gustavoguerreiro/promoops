import { useQuery } from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"
import { ArrowRight, RefreshCw } from "lucide-react"
import { Link } from "react-router-dom"

import { PageHeader, Panel, StatStrip, StatusBadge } from "@/components/app/bits"
import { DataTable } from "@/components/app/data-table"
import { EmptyState, ErrorState, TableSkeleton } from "@/components/app/states"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { api } from "@/lib/api"
import { fmtAgo, fmtDuration, fmtInt, humanize } from "@/lib/format"
import type { Alert, Overview } from "@/lib/types"

export const alertColumns: ColumnDef<Alert>[] = [
  { accessorKey: "severity", header: "Severity", cell: ({ getValue }) => <StatusBadge status={getValue<string>()} /> },
  { accessorKey: "kind", header: "Alert", cell: ({ getValue }) => <span className="font-medium">{humanize(getValue<string>())}</span> },
  {
    accessorKey: "message",
    header: "Details",
    meta: { className: "w-full max-w-0" },
    cell: ({ getValue }) => <span className="block truncate text-muted-foreground">{getValue<string>()}</span>,
  },
  { accessorKey: "source_job", header: "Raised by", cell: ({ getValue }) => <span className="font-mono text-xs text-muted-foreground">{getValue<string>()}</span> },
  { accessorKey: "last_seen_at", header: "Last seen", cell: ({ getValue }) => <span className="tabular text-muted-foreground">{fmtAgo(getValue<string>())}</span> },
]

export default function OverviewPage() {
  const q = useQuery({ queryKey: ["overview"], queryFn: () => api<Overview>("/api/v1/overview"), refetchInterval: 30_000 })
  const d = q.data
  const up = d?.integrations.filter((i) => i.status === "UP").length ?? 0
  const total = d?.integrations.length ?? 0

  const stats = d
    ? [
        ...(d.orders
          ? [
              { label: "Open orders", value: fmtInt(d.orders.open_orders), hint: d.orders.as_of ? `ERP scan ${fmtAgo(d.orders.as_of)}` : "Awaiting first scan", testId: "stat-open-orders" },
              { label: "Delayed orders", value: fmtInt(d.orders.delayed), tone: d.orders.delayed ? ("bad" as const) : undefined, hint: "Past ship or delivery date" },
              { label: "Orders at risk", value: fmtInt(d.orders.at_risk), tone: d.orders.at_risk ? ("warn" as const) : undefined, hint: "Delivery after in-hands date" },
            ]
          : []),
        ...(d.inventory
          ? [{ label: "Low-stock positions", value: fmtInt(d.inventory.low_stock), tone: d.inventory.low_stock ? ("warn" as const) : undefined, hint: `${d.inventory.stale} stale reading(s)`, testId: "stat-low-stock" }]
          : []),
        ...(d.approvals
          ? [{ label: "Pending approvals", value: fmtInt(d.approvals.pending), tone: d.approvals.pending ? ("warn" as const) : undefined, hint: "Awaiting a decision" }]
          : []),
        {
          label: "Integrations up",
          value: total ? `${up}/${total}` : "—",
          tone: total && up < total ? ("bad" as const) : total ? ("good" as const) : undefined,
          hint: total ? "Checked every minute" : "No checks recorded yet",
        },
      ]
    : []

  return (
    <>
      <PageHeader
        title="Operations overview"
        description="Figures come from background monitoring jobs over the simulated ERP, carrier and inventory systems."
        actions={
          <Button variant="outline" size="sm" className="h-7" onClick={() => void q.refetch()} disabled={q.isFetching}>
            <RefreshCw className={q.isFetching ? "size-3.5 animate-spin" : "size-3.5"} /> Refresh
          </Button>
        }
      />
      <div className="space-y-4 p-6">
        {q.isPending ? (
          <Skeleton className="h-[84px] w-full rounded-lg" />
        ) : q.isError ? (
          <Panel><ErrorState error={q.error} onRetry={() => void q.refetch()} /></Panel>
        ) : (
          <StatStrip items={stats} />
        )}

        <div className="grid gap-4 xl:grid-cols-[1fr_340px]">
          <Panel
            title="Recent operational alerts"
            meta="Open alerts you are allowed to see"
            actions={
              <Button asChild variant="ghost" size="sm" className="h-7 text-xs">
                <Link to="/integrations">Jobs <ArrowRight className="size-3" /></Link>
              </Button>
            }
          >
            {q.isPending ? (
              <TableSkeleton rows={6} cols={4} />
            ) : q.isError ? null : (
              <DataTable
                data={d!.recent_alerts}
                columns={alertColumns}
                testId="overview-alerts"
                empty={<EmptyState title="No open alerts">Monitoring jobs found nothing that needs attention.</EmptyState>}
              />
            )}
          </Panel>

          <div className="space-y-4">
            <Panel title="Integrations" actions={<Button asChild variant="ghost" size="sm" className="h-7 text-xs"><Link to="/integrations">Details <ArrowRight className="size-3" /></Link></Button>}>
              {q.isPending ? (
                <TableSkeleton rows={5} cols={2} />
              ) : d && d.integrations.length ? (
                <ul className="divide-y">
                  {d.integrations.map((i) => (
                    <li key={i.integration} className="flex h-9 items-center justify-between px-3 text-[13px]">
                      <span className="font-mono text-xs">{i.integration}</span>
                      <span className="flex items-center gap-2">
                        <span className="tabular text-xs text-muted-foreground">{fmtAgo(i.checked_at)}</span>
                        <StatusBadge status={i.status} />
                      </span>
                    </li>
                  ))}
                </ul>
              ) : (
                !q.isError && <EmptyState title="No integration checks yet">The check_integrations job runs every minute.</EmptyState>
              )}
            </Panel>
            <Panel title="Background jobs" meta="Latest run of each">
              {q.isPending ? (
                <TableSkeleton rows={5} cols={2} />
              ) : d && d.jobs.length ? (
                <ul className="divide-y">
                  {d.jobs.map((j) => (
                    <li key={j.id} className="flex h-9 items-center justify-between gap-2 px-3 text-[13px]">
                      <span className="truncate font-mono text-xs">{j.job_name}</span>
                      <span className="flex shrink-0 items-center gap-2">
                        <span className="tabular text-xs text-muted-foreground">{fmtDuration(j.duration_ms)} · {fmtAgo(j.started_at)}</span>
                        <StatusBadge status={j.status} />
                      </span>
                    </li>
                  ))}
                </ul>
              ) : (
                !q.isError && <EmptyState title="No job runs recorded">Start the worker and beat services.</EmptyState>
              )}
            </Panel>
          </div>
        </div>
      </div>
    </>
  )
}

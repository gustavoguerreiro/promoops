import { keepPreviousData, useQuery } from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"
import { Search, Truck } from "lucide-react"
import { useDeferredValue, useState, type FormEvent } from "react"

import { Badge, KeyValues, PageHeader, Panel, SourceNote, StatusBadge } from "@/components/app/bits"
import { DataTable } from "@/components/app/data-table"
import { EmptyState, ErrorState, InlineNotice, TableSkeleton } from "@/components/app/states"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { api, qs } from "@/lib/api"
import { fmtAgo, fmtDate, fmtDateTime, fmtInt, fmtMoney, humanize } from "@/lib/format"
import { useMe } from "@/lib/queries"
import type { Alert, OpenOrder, OpenOrders, OrderDetail, Shipment } from "@/lib/types"
import { cn } from "@/lib/utils"

const columns: ColumnDef<OpenOrder>[] = [
  { accessorKey: "purchase_order_number", header: "PO", cell: ({ getValue }) => <span className="font-mono text-xs font-medium">{getValue<string>()}</span> },
  { accessorKey: "factory_order_number", header: "Factory order", cell: ({ getValue }) => <span className="font-mono text-xs text-muted-foreground">{getValue<string>()}</span> },
  { accessorKey: "lifecycle", header: "Status", cell: ({ getValue }) => <StatusBadge status={getValue<string>()} /> },
  { accessorKey: "expected_ship_date", header: "Ship by", cell: ({ getValue }) => <span className="tabular">{fmtDate(getValue<string | null>())}</span> },
  { accessorKey: "expected_delivery_date", header: "Delivery", cell: ({ getValue }) => <span className="tabular">{fmtDate(getValue<string | null>())}</span> },
  { accessorKey: "requested_in_hands_date", header: "In-hands", cell: ({ getValue }) => <span className="tabular">{fmtDate(getValue<string | null>())}</span> },
  {
    accessorKey: "days_late",
    header: "Days late",
    meta: { align: "right" },
    cell: ({ getValue }) => {
      const n = getValue<number>()
      return n > 0 ? <span className="font-medium text-red-600">{n}</span> : <span className="text-muted-foreground">0</span>
    },
  },
  {
    id: "risk",
    header: "Risk",
    accessorFn: (o) => (o.is_delayed ? 2 : o.at_risk ? 1 : 0),
    cell: ({ row }) =>
      row.original.is_delayed ? (
        <Badge tone="red">Delayed</Badge>
      ) : row.original.at_risk ? (
        <Badge tone="amber">At risk</Badge>
      ) : (
        <span className="text-muted-foreground">—</span>
      ),
  },
  {
    accessorKey: "delay_reasons",
    header: "Reasons",
    enableSorting: false,
    cell: ({ getValue }) => <span className="text-xs text-muted-foreground">{getValue<string[]>().map(humanize).join(", ") || "—"}</span>,
  },
]

type TimelineItem = { at: string | null; label: string; detail?: string; note?: string; state: "done" | "due" | "late" | "info" }

function Timeline({ items }: { items: TimelineItem[] }) {
  return (
    <ol className="relative ml-1.5 space-y-3 border-l pl-4" data-testid="order-timeline">
      {items.map((it, i) => (
        <li key={i} className="relative">
          <span
            className={cn(
              "absolute -left-[21px] top-1 size-2.5 rounded-full border-2 border-card",
              it.state === "done" && "bg-teal-600",
              it.state === "due" && "bg-zinc-300",
              it.state === "late" && "bg-red-500",
              it.state === "info" && "bg-sky-500",
            )}
          />
          <div className="flex items-baseline justify-between gap-3 text-[13px]">
            <span className={cn("font-medium", it.state === "late" && "text-red-700")}>{it.label}</span>
            <span className="tabular shrink-0 text-xs text-muted-foreground">{it.at}</span>
          </div>
          {it.detail && <p className="text-xs text-muted-foreground">{it.detail}</p>}
          {it.note && (
            <p className="mt-0.5 border-l-2 border-amber-300 pl-2 text-xs text-muted-foreground">
              <span className="font-medium text-amber-800">ERP note (unverified):</span> “{it.note}”
            </p>
          )}
        </li>
      ))}
    </ol>
  )
}

function timelineOf(d: OrderDetail): TimelineItem[] {
  const today = d.status.as_of_business_date
  const items: TimelineItem[] = []
  if (d.purchase_order) items.push({ at: fmtDate(d.purchase_order.order_date), label: "Order placed", detail: d.purchase_order.customer_name, state: "done" })
  for (const e of d.promoops_executions) {
    items.push({ at: fmtDateTime(e.submitted_at), label: "Submitted by PromoOps", detail: `${e.client_reference} · ${humanize(e.status)}`, state: "info" })
  }
  for (const f of d.status.factory_orders) {
    // ERP status text and explanations are upstream free text: shown as quoted, unverified notes, never as
    // labels the reader could mistake for PromoOps' own words (review R5-12).
    if (f.status_as_of) items.push({ at: fmtDateTime(f.status_as_of), label: `${f.factory_order_number}: ${humanize(f.lifecycle)}`, note: [f.erp_status_text, f.erp_explanation].filter(Boolean).join(" · ") || undefined, state: "done" })
    const due = (date: string | null, label: string, reason: string) =>
      date && items.push({ at: fmtDate(date), label, state: f.delay_reasons.includes(reason) ? "late" : date < today ? "done" : "due" })
    due(f.expected_ship_date, `Expected ship (${f.factory_order_number})`, "SHIP_DATE_PASSED")
    due(f.expected_delivery_date, `Expected delivery (${f.factory_order_number})`, "DELIVERY_DATE_PASSED")
  }
  if (d.purchase_order?.requested_in_hands_date) {
    items.push({ at: fmtDate(d.purchase_order.requested_in_hands_date), label: "Customer in-hands date", state: "due" })
  }
  return items
}

function OrderSheet({ po, onClose }: { po: string | null; onClose: () => void }) {
  const q = useQuery({ queryKey: ["order", po], queryFn: () => api<OrderDetail>(`/api/v1/orders/${po}`), enabled: !!po })
  const d = q.data
  return (
    <Sheet open={!!po} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-xl">
        <SheetHeader className="border-b">
          <SheetTitle className="font-mono">{po}</SheetTitle>
          <SheetDescription>{d?.purchase_order ? `${d.purchase_order.customer_name} · ${d.purchase_order.customer_number}` : "Order details from the ERP"}</SheetDescription>
        </SheetHeader>
        {q.isPending ? (
          <TableSkeleton rows={6} cols={2} />
        ) : q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <div className="space-y-5 p-4">
            {!d!.purchase_order && <InlineNotice>Status loaded, but the purchase-order lines could not be retrieved from the ERP.</InlineNotice>}
            {d!.purchase_order && (
              <KeyValues
                rows={[
                  ["Customer", d!.purchase_order.customer_name],
                  ["Order date", fmtDate(d!.purchase_order.order_date)],
                  ["In-hands date", fmtDate(d!.purchase_order.requested_in_hands_date)],
                  ["Order total", <span className="tabular font-medium">{fmtMoney(d!.purchase_order.order_total, d!.purchase_order.currency)}</span>],
                  ["Status", d!.status.is_delayed ? <Badge tone="red">Delayed</Badge> : <Badge tone="green">On track</Badge>],
                ]}
              />
            )}
            <section>
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">Timeline</h3>
              <Timeline items={timelineOf(d!)} />
            </section>
            {d!.purchase_order && (
              <section>
                <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">Lines</h3>
                <div className="overflow-hidden rounded-md border">
                  <table className="w-full text-[13px]">
                    <thead className="bg-muted/40 text-xs text-muted-foreground">
                      <tr><th className="px-2 py-1.5 text-left font-medium">Item</th><th className="px-2 py-1.5 text-right font-medium">Qty</th><th className="px-2 py-1.5 text-right font-medium">Shipped</th><th className="px-2 py-1.5 text-right font-medium">Amount</th></tr>
                    </thead>
                    <tbody>
                      {d!.purchase_order.lines.map((l) => (
                        <tr key={l.line_number} className="border-t">
                          <td className="px-2 py-1.5"><div className="font-mono text-xs">{l.erp_item_number}</div><div className="text-xs text-muted-foreground">{l.description}</div></td>
                          <td className="tabular px-2 py-1.5 text-right">{fmtInt(l.quantity_ordered)}</td>
                          <td className="tabular px-2 py-1.5 text-right text-muted-foreground">{fmtInt(l.quantity_shipped)}</td>
                          <td className="tabular px-2 py-1.5 text-right">{fmtMoney(l.extended_price, d!.purchase_order!.currency)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
            <section>
              <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">Factory orders</h3>
              <ul className="divide-y rounded-md border">
                {d!.status.factory_orders.map((f) => (
                  <li key={f.factory_order_number} className="flex items-center justify-between gap-2 px-3 py-2 text-[13px]">
                    <span className="font-mono text-xs">{f.factory_order_number}</span>
                    <span className="flex items-center gap-2">
                      {f.days_late > 0 && <span className="text-xs text-red-600">{f.days_late}d late</span>}
                      <StatusBadge status={f.lifecycle} />
                    </span>
                  </li>
                ))}
              </ul>
            </section>
            <SourceNote source={d!.status.source_system} retrievedAt={d!.status.retrieved_at} />
          </div>
        )}
      </SheetContent>
    </Sheet>
  )
}

function ShipmentTracker() {
  const [input, setInput] = useState("")
  const [tracking, setTracking] = useState<string | null>(null)
  const valid = /^PZ[0-9]{10}$/.test(input.trim().toUpperCase())
  const q = useQuery({ queryKey: ["shipment", tracking], queryFn: () => api<Shipment>(`/api/v1/shipments/${tracking}`), enabled: !!tracking })
  const alerts = useQuery({ queryKey: ["alerts", "OPEN"], queryFn: () => api<Alert[]>("/api/v1/alerts") })
  const exceptions = alerts.data?.filter((a) => a.kind === "SHIPMENT_EXCEPTION") ?? []
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (valid) setTracking(input.trim().toUpperCase())
  }
  const s = q.data
  return (
    <Panel title="Shipment tracking" meta="Carrier status by tracking number" className="h-fit">
      <form onSubmit={submit} className="flex gap-2 border-b p-3">
        <Input value={input} onChange={(e) => setInput(e.target.value)} placeholder="PZ0000000001" aria-label="Tracking number" className="h-8 font-mono text-[13px]" maxLength={12} />
        <Button type="submit" size="sm" className="h-8" disabled={!valid}><Truck className="size-3.5" /> Track</Button>
      </form>
      {exceptions.length > 0 && (
        <div className="border-b px-3 py-2">
          <div className="mb-1 text-xs text-muted-foreground">Open shipment exceptions</div>
          <div className="flex flex-wrap gap-1.5">
            {exceptions.map((a) => (
              <button key={a.id} type="button" onClick={() => { setInput(a.subject); setTracking(a.subject) }} className="rounded border border-red-200 bg-red-50 px-1.5 py-0.5 font-mono text-[11px] text-red-700 hover:bg-red-100">
                {a.subject}
              </button>
            ))}
          </div>
        </div>
      )}
      {!tracking ? (
        <EmptyState title="Enter a tracking number">Or pick a shipment with an open exception.</EmptyState>
      ) : q.isPending ? (
        <TableSkeleton rows={4} cols={2} />
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <div className="space-y-4 p-3" data-testid="shipment-detail">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[13px] font-medium">{s!.tracking_number}</span>
            <StatusBadge status={s!.status} />
          </div>
          {s!.exception_reason && <InlineNotice tone="danger">Exception: {humanize(s!.exception_reason)}</InlineNotice>}
          <KeyValues
            rows={[
              ["Service", humanize(s!.service_level)],
              ["Route", <span className="font-mono text-xs">{s!.origin_postal_code} → {s!.destination_postal_code}</span>],
              ["Promised", <span>{fmtDate(s!.promised_delivery_date)} {s!.is_late && <Badge tone="red" className="ml-1">{s!.days_late}d late</Badge>}</span>],
            ]}
          />
          <div className="text-[11px] text-muted-foreground">Events as reported by the carrier (unverified text)</div>
          <ol className="space-y-2 border-l pl-3">
            {s!.events.map((e, i) => (
              <li key={i} className="text-[13px]">
                <div className="flex justify-between gap-2"><span className="font-medium">{e.description}</span><span className="tabular text-xs text-muted-foreground">{fmtDateTime(e.occurred_at)}</span></div>
                <div className="text-xs text-muted-foreground">{e.location} · {e.code}</div>
              </li>
            ))}
          </ol>
          <SourceNote source={s!.source_system} retrievedAt={s!.retrieved_at} />
        </div>
      )}
    </Panel>
  )
}

export default function OrdersPage() {
  const me = useMe()
  const [filter, setFilter] = useState<"all" | "delayed" | "at_risk">("all")
  const [search, setSearch] = useState("")
  const [selected, setSelected] = useState<string | null>(null)
  const term = useDeferredValue(search.trim().toUpperCase())
  const invalid = term !== "" && !/^[A-Z0-9-]{1,20}$/.test(term)
  const q = useQuery({
    queryKey: ["orders", filter, term],
    queryFn: () => api<OpenOrders>(`/api/v1/orders${qs({ filter: filter === "all" ? null : filter, search: term })}`),
    enabled: !invalid,
    placeholderData: keepPreviousData,
  })

  return (
    <>
      <PageHeader title="Orders" description="Open purchase orders from the legacy ERP, with delay and in-hands risk computed by PromoOps." />
      <div className="grid items-start gap-4 p-6 xl:grid-cols-[minmax(0,1fr)_340px]">
        <Panel
          title="Open orders"
          meta={q.data ? `${fmtInt(q.data.orders.length)} shown · ${fmtInt(q.data.orders_scanned)} scanned · business date ${fmtDate(q.data.as_of_business_date)}` : undefined}
          actions={q.data && <SourceNote source={q.data.source_system} retrievedAt={q.data.retrieved_at} />}
        >
          <div className="flex flex-wrap items-center gap-3 border-b px-3 py-2">
            <Tabs value={filter} onValueChange={(v) => setFilter(v as typeof filter)}>
              <TabsList className="h-8">
                <TabsTrigger value="all" className="text-xs">All open</TabsTrigger>
                <TabsTrigger value="delayed" className="text-xs">Delayed</TabsTrigger>
                <TabsTrigger value="at_risk" className="text-xs">At risk</TabsTrigger>
              </TabsList>
            </Tabs>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="PO or factory order" aria-label="Search orders" className="h-8 w-56 pl-7 text-[13px]" maxLength={20} />
            </div>
            {q.isFetching && !q.isPending && <span className="text-xs text-muted-foreground">Updating…</span>}
          </div>
          {invalid ? (
            <div className="p-3"><InlineNotice>Order numbers contain letters, digits and hyphens only.</InlineNotice></div>
          ) : q.isPending ? (
            <TableSkeleton cols={8} />
          ) : q.isError ? (
            <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          ) : (
            <>
              {q.data.truncated && <div className="p-3"><InlineNotice>The ERP returned more open orders than PromoOps scans; the list is partial.</InlineNotice></div>}
              <DataTable
                data={q.data.orders}
                columns={columns}
                testId="orders-table"
                getRowId={(o) => o.factory_order_number}
                activeRowId={q.data.orders.find((o) => o.purchase_order_number === selected)?.factory_order_number}
                onRowClick={(o) => setSelected(o.purchase_order_number)}
                initialSort={[{ id: "days_late", desc: true }]}
                empty={<EmptyState title="No orders match">{filter === "all" ? "No open orders match this search." : `No ${filter === "delayed" ? "delayed" : "at-risk"} orders right now.`}</EmptyState>}
              />
            </>
          )}
          <p className="border-t px-3 py-2 text-[11px] text-muted-foreground">
            Cached for 30 s (Redis) to protect the ERP; the source time shows when the ERP was actually read. Last refresh {q.data ? fmtAgo(q.data.retrieved_at) : "—"}.
          </p>
        </Panel>
        {me.data?.pages.shipments && <ShipmentTracker />}
      </div>
      <OrderSheet po={selected} onClose={() => setSelected(null)} />
    </>
  )
}

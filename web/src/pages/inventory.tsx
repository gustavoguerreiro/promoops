import { keepPreviousData, useQuery } from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"
import { Search } from "lucide-react"
import { useDeferredValue, useMemo, useState } from "react"

import { Badge, PageHeader, Panel, SourceNote, StatusBadge } from "@/components/app/bits"
import { DataTable } from "@/components/app/data-table"
import { EmptyState, ErrorState, InlineNotice, TableSkeleton } from "@/components/app/states"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { api, qs } from "@/lib/api"
import { fmtAgo, fmtInt } from "@/lib/format"
import type { Alert, InventoryLevel, InventoryLevels } from "@/lib/types"

function Availability({ row }: { row: InventoryLevel }) {
  if (row.available_to_promise <= 0) return <Badge tone="red">Out of stock</Badge>
  if (row.below_safety_stock) return <Badge tone="amber">Below safety stock</Badge>
  return <Badge tone="green">Available</Badge>
}

function AtpBar({ row }: { row: InventoryLevel }) {
  // Share of on-hand that can still be promised; the tick marks safety stock.
  const max = Math.max(row.on_hand, row.safety_stock, 1)
  const atp = Math.max(0, row.available_to_promise) / max
  const safety = row.safety_stock / max
  return (
    <div className="relative h-1.5 w-24 rounded-full bg-zinc-100" aria-hidden>
      <div
        className={row.below_safety_stock ? "h-full rounded-full bg-amber-500" : "h-full rounded-full bg-teal-600"}
        style={{ width: `${Math.min(100, atp * 100)}%` }}
      />
      <div className="absolute -top-0.5 h-2.5 w-px bg-zinc-500" style={{ left: `${Math.min(100, safety * 100)}%` }} />
    </div>
  )
}

const columns: ColumnDef<InventoryLevel>[] = [
  { accessorKey: "sku", header: "SKU", cell: ({ getValue }) => <span className="font-mono text-xs font-medium">{getValue<string>()}</span> },
  { accessorKey: "product_name", header: "Product", cell: ({ row }) => <span>{row.original.product_name} <span className="text-muted-foreground">· {row.original.color}</span></span> },
  { accessorKey: "warehouse_code", header: "Warehouse", cell: ({ row }) => <span title={row.original.warehouse_name} className="font-mono text-xs">{row.original.warehouse_code}</span> },
  { accessorKey: "on_hand", header: "On hand", meta: { align: "right" }, cell: ({ getValue }) => fmtInt(getValue<number>()) },
  { accessorKey: "reserved", header: "Reserved", meta: { align: "right" }, cell: ({ getValue }) => <span className="text-muted-foreground">{fmtInt(getValue<number>())}</span> },
  { accessorKey: "available_to_promise", header: "Available", meta: { align: "right" }, cell: ({ getValue }) => <span className="font-medium">{fmtInt(getValue<number>())}</span> },
  { accessorKey: "safety_stock", header: "Safety", meta: { align: "right" }, cell: ({ getValue }) => <span className="text-muted-foreground">{fmtInt(getValue<number>())}</span> },
  { id: "bar", header: "", enableSorting: false, cell: ({ row }) => <AtpBar row={row.original} /> },
  { id: "availability", header: "Availability", accessorFn: (r) => (r.available_to_promise <= 0 ? 0 : r.below_safety_stock ? 1 : 2), cell: ({ row }) => <Availability row={row.original} /> },
  {
    accessorKey: "last_updated_at",
    header: "Updated",
    cell: ({ row }) => (
      <span className="tabular text-muted-foreground">
        {fmtAgo(row.original.last_updated_at)} {row.original.is_stale && <Badge tone="amber" className="ml-1">Stale</Badge>}
      </span>
    ),
  },
]

export default function InventoryPage() {
  const [search, setSearch] = useState("")
  const [warehouse, setWarehouse] = useState("all")
  const [lowOnly, setLowOnly] = useState(false)
  const term = useDeferredValue(search.trim())
  const invalid = term !== "" && !/^[A-Za-z0-9 -]{1,40}$/.test(term)

  const levels = useQuery({
    queryKey: ["inventory", term, warehouse, lowOnly],
    queryFn: () =>
      api<InventoryLevels>(
        `/api/v1/inventory/levels${qs({ search: term, warehouse: warehouse === "all" ? null : warehouse, low_stock_only: lowOnly })}`,
      ),
    enabled: !invalid,
    placeholderData: keepPreviousData,
  })
  // Warehouse options come from the unfiltered list (cached), so filtering never empties the picker.
  const all = useQuery({ queryKey: ["inventory", "", "all", false], queryFn: () => api<InventoryLevels>("/api/v1/inventory/levels") })
  const warehouses = useMemo(() => {
    const m = new Map<string, string>()
    all.data?.levels.forEach((l) => m.set(l.warehouse_code, l.warehouse_name))
    return [...m.entries()].sort()
  }, [all.data])

  const alerts = useQuery({ queryKey: ["alerts", "OPEN"], queryFn: () => api<Alert[]>("/api/v1/alerts") })
  const stockAlerts = alerts.data?.filter((a) => a.kind === "LOW_STOCK" || a.kind === "STALE_INVENTORY") ?? []

  return (
    <>
      <PageHeader title="Inventory" description="Stock positions per SKU and warehouse. Available = on hand minus reserved." />
      <div className="space-y-4 p-6">
        {stockAlerts.length > 0 && (
          <Panel title="Stock alerts" meta={`${stockAlerts.length} open · raised by monitor_inventory`}>
            <ul className="divide-y" data-testid="stock-alerts">
              {stockAlerts.map((a) => (
                <li key={a.id} className="flex h-9 items-center gap-3 px-3 text-[13px]">
                  <StatusBadge status={a.severity} />
                  <span className="truncate">{a.message}</span>
                  <span className="tabular ml-auto shrink-0 text-xs text-muted-foreground">since {fmtAgo(a.first_seen_at)}</span>
                </li>
              ))}
            </ul>
          </Panel>
        )}

        <Panel
          title="Stock positions"
          meta={levels.data ? `${levels.data.levels.length} rows` : undefined}
          actions={levels.data && <SourceNote source={levels.data.source_system} retrievedAt={levels.data.retrieved_at} />}
        >
          <div className="flex flex-wrap items-center gap-3 border-b px-3 py-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search SKU or product"
                aria-label="Search SKU or product"
                className="h-8 w-64 pl-7 text-[13px]"
                maxLength={40}
              />
            </div>
            <Select value={warehouse} onValueChange={setWarehouse}>
              <SelectTrigger className="h-8 w-56 text-[13px]" aria-label="Warehouse">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All warehouses</SelectItem>
                {warehouses.map(([code, name]) => (
                  <SelectItem key={code} value={code}>{code} · {name}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            <div className="flex items-center gap-2">
              <Switch id="low-only" checked={lowOnly} onCheckedChange={setLowOnly} />
              <Label htmlFor="low-only" className="text-[13px] font-normal">Below safety stock only</Label>
            </div>
          </div>
          {invalid ? (
            <div className="p-3"><InlineNotice>Search accepts letters, digits, spaces and hyphens only.</InlineNotice></div>
          ) : levels.isPending ? (
            <TableSkeleton cols={8} />
          ) : levels.isError ? (
            <ErrorState error={levels.error} onRetry={() => void levels.refetch()} />
          ) : (
            <>
              {levels.data.truncated && <div className="p-3"><InlineNotice>Showing the first {levels.data.levels.length} rows. Narrow the search to see the rest.</InlineNotice></div>}
              <DataTable
                data={levels.data.levels}
                columns={columns}
                testId="inventory-table"
                getRowId={(r) => `${r.sku}@${r.warehouse_code}`}
                empty={<EmptyState title="No stock positions match">Try a different search or warehouse.</EmptyState>}
              />
            </>
          )}
        </Panel>
      </div>
    </>
  )
}

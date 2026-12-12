import {
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table"
import { ArrowDown, ArrowUp } from "lucide-react"
import { useState } from "react"

import { cn } from "@/lib/utils"

declare module "@tanstack/react-table" {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  interface ColumnMeta<TData, TValue> {
    align?: "left" | "right"
    className?: string
  }
}

/** Dense, sortable table. Row click opens details; the active row stays highlighted. */
export function DataTable<T>({ data, columns, onRowClick, activeRowId, getRowId, initialSort, empty, testId }: {
  data: T[]
  columns: ColumnDef<T, any>[] // eslint-disable-line @typescript-eslint/no-explicit-any
  onRowClick?: (row: T) => void
  activeRowId?: string | null
  getRowId?: (row: T) => string
  initialSort?: SortingState
  empty?: React.ReactNode
  testId?: string
}) {
  const [sorting, setSorting] = useState<SortingState>(initialSort ?? [])
  const table = useReactTable({
    data,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getRowId,
  })

  if (data.length === 0 && empty) return <>{empty}</>

  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-[13px]" data-testid={testId}>
        <thead>
          {table.getHeaderGroups().map((hg) => (
            <tr key={hg.id} className="border-b bg-muted/40">
              {hg.headers.map((h) => {
                const sorted = h.column.getIsSorted()
                const right = h.column.columnDef.meta?.align === "right"
                return (
                  <th
                    key={h.id}
                    scope="col"
                    className={cn(
                      "h-8 whitespace-nowrap px-3 text-left text-xs font-medium text-muted-foreground",
                      right && "text-right",
                      h.column.columnDef.meta?.className,
                    )}
                  >
                    {h.isPlaceholder ? null : h.column.getCanSort() ? (
                      <button
                        type="button"
                        onClick={h.column.getToggleSortingHandler()}
                        className={cn("inline-flex items-center gap-1 hover:text-foreground", right && "flex-row-reverse")}
                      >
                        {flexRender(h.column.columnDef.header, h.getContext())}
                        {sorted === "asc" && <ArrowUp className="size-3" />}
                        {sorted === "desc" && <ArrowDown className="size-3" />}
                      </button>
                    ) : (
                      flexRender(h.column.columnDef.header, h.getContext())
                    )}
                  </th>
                )
              })}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((row) => (
            <tr
              key={row.id}
              data-row-id={row.id}
              onClick={onRowClick ? () => onRowClick(row.original) : undefined}
              onKeyDown={
                onRowClick
                  ? (e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault()
                        onRowClick(row.original)
                      }
                    }
                  : undefined
              }
              tabIndex={onRowClick ? 0 : undefined}
              className={cn(
                "border-b last:border-b-0",
                onRowClick && "cursor-pointer outline-none hover:bg-muted/50 focus-visible:bg-muted/60",
                activeRowId && row.id === activeRowId && "bg-teal-50/70 hover:bg-teal-50",
              )}
            >
              {row.getVisibleCells().map((cell) => (
                <td
                  key={cell.id}
                  className={cn(
                    "h-9 whitespace-nowrap px-3 align-middle",
                    cell.column.columnDef.meta?.align === "right" && "tabular text-right",
                    cell.column.columnDef.meta?.className,
                  )}
                >
                  {flexRender(cell.column.columnDef.cell, cell.getContext())}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import type { ColumnDef } from "@tanstack/react-table"
import { Check, ShieldAlert, ShieldCheck, X } from "lucide-react"
import { useState } from "react"

import { Badge, KeyValues, PageHeader, Panel, StatusBadge } from "@/components/app/bits"
import { DataTable } from "@/components/app/data-table"
import { EmptyState, ErrorState, InlineNotice, TableSkeleton } from "@/components/app/states"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { ApiError, api } from "@/lib/api"
import { fmtDate, fmtDateTime, fmtInt, fmtMoney, humanize, shortId, fmtUntil } from "@/lib/format"
import { useMe } from "@/lib/queries"
import type { Approval, ApprovalLine, ApprovalStatus } from "@/lib/types"

function Person({ id, me }: { id: string | null; me?: string }) {
  if (!id) return <span className="text-muted-foreground">—</span>
  if (me && id === `user:${me}`) return <span className="font-medium">You</span>
  return <span className="font-mono text-xs" title={id}>{shortId(id)}</span>
}

function lineLabel(l: ApprovalLine) {
  switch (l.kind) {
    case "MERCHANDISE":
      return `${l.sku} × ${fmtInt(l.quantity ?? 0)} @ ${fmtMoney(l.unit_price ?? "0")}`
    case "SETUP":
      return `Decoration setup (${l.decoration_method_code})`
    case "RUN_CHARGES":
      return `Run charges (${l.decoration_method_code})`
    case "FREIGHT":
      return `Freight: ${fmtInt(l.cartons ?? 0)} cartons, ${humanize(l.service_level ?? "")} from ${l.origin_warehouse_code}`
  }
}

function ApprovalSheet({ approval, me, onClose }: { approval: Approval | null; me?: string; onClose: () => void }) {
  const qc = useQueryClient()
  const [dialog, setDialog] = useState<"approve" | "reject" | null>(null)
  const [note, setNote] = useState("")
  const decide = useMutation({
    mutationFn: (kind: "approve" | "reject") =>
      api<Approval>(`/api/v1/approvals/${approval!.approval_id}/${kind}`, {
        method: "POST",
        // Approval is bound to the exact payload reviewed here: the digest travels with the decision.
        body: kind === "approve" ? { payload_digest: approval!.payload_digest, ...(note.trim() ? { note: note.trim() } : {}) } : { note: note.trim() },
      }),
    onSuccess: () => {
      setDialog(null)
      setNote("")
      void qc.invalidateQueries({ queryKey: ["approvals"] })
      void qc.invalidateQueries({ queryKey: ["overview"] })
      onClose()
    },
  })
  const a = approval
  const own = !!a && !!me && a.requester === `user:${me}`
  const expired = !!a && new Date(a.expires_at).getTime() < Date.now()
  const canDecide = !!a && a.status === "PENDING" && a.integrity_verified && !expired

  return (
    <Sheet open={!!a} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-xl">
        {a && (
          <>
            <SheetHeader className="border-b">
              <SheetTitle className="flex items-center gap-2">
                Purchase order for {a.payload.customer_name} <StatusBadge status={a.status} />
              </SheetTitle>
              <SheetDescription className="font-mono text-xs">{a.payload.client_reference} · approval {a.approval_id.slice(0, 8)}</SheetDescription>
            </SheetHeader>
            <div className="space-y-5 p-4">
              {a.integrity_verified ? (
                <div className="flex items-center gap-2 text-[13px] text-emerald-700"><ShieldCheck className="size-4" /> Payload matches its digest and its draft.</div>
              ) : (
                <InlineNotice tone="danger">Integrity check failed: the payload no longer matches its digest or draft. Do not approve.</InlineNotice>
              )}
              <KeyValues
                rows={[
                  ["Requested action", "Submit purchase order to the ERP"],
                  ["Amount", <span className="tabular text-base font-semibold">{fmtMoney(a.amount, a.currency)}</span>],
                  ["Customer", `${a.payload.customer_name} (${a.payload.customer_number})`],
                  ["Requester", <Person id={a.requester} me={me} />],
                  ["Requested", fmtDateTime(a.created_at)],
                  ["Expires", <span>{fmtDateTime(a.expires_at)} {a.status === "PENDING" && <span className="text-muted-foreground">({fmtUntil(a.expires_at)})</span>}</span>],
                ]}
              />
              <section>
                <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">Quotation</h3>
                <KeyValues
                  className="mb-3"
                  rows={[
                    ["Product", <span className="font-mono text-xs">{a.payload.content.product_code} · {a.payload.content.sku}</span>],
                    ["Quantity", fmtInt(a.payload.content.quantity)],
                    ["Ship date", fmtDate(a.payload.content.ship_date)],
                    ["Deadline", fmtDate(a.payload.content.deadline_date)],
                    ["Destination", <span className="font-mono text-xs">{a.payload.content.destination_postal_code}</span>],
                    ["Quote", <span className="font-mono text-xs">{a.payload.quote_id.slice(0, 8)} · valid to {fmtDateTime(a.payload.content.quote_expires_at)}</span>],
                  ]}
                />
                <div className="overflow-hidden rounded-md border" data-testid="approval-lines">
                  <table className="w-full text-[13px]">
                    <tbody>
                      {a.payload.content.lines.map((l, i) => (
                        <tr key={i} className="border-b last:border-b-0">
                          <td className="px-3 py-1.5"><Badge className="mr-2">{humanize(l.kind)}</Badge><span className="text-muted-foreground">{lineLabel(l)}</span></td>
                          <td className="tabular px-3 py-1.5 text-right">{fmtMoney(l.amount, a.currency)}</td>
                        </tr>
                      ))}
                      <tr className="bg-muted/40 font-medium"><td className="px-3 py-1.5">Total</td><td className="tabular px-3 py-1.5 text-right">{fmtMoney(a.amount, a.currency)}</td></tr>
                    </tbody>
                  </table>
                </div>
              </section>
              {a.status !== "PENDING" && (
                <section>
                  <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">Decision and execution</h3>
                  <KeyValues
                    rows={[
                      ["Decided by", <Person id={a.decided_by} me={me} />],
                      ["Decided", fmtDateTime(a.decided_at)],
                      ["Note", a.decision_note ?? "—"],
                      ["Execution", a.execution_status ? <StatusBadge status={a.execution_status} /> : <span className="text-muted-foreground">{a.status === "APPROVED" ? "Not submitted yet" : "—"}</span>],
                      ["ERP PO", a.erp_purchase_order_number ? <span className="font-mono text-xs">{a.erp_purchase_order_number}</span> : "—"],
                    ]}
                  />
                </section>
              )}
              <p className="break-all font-mono text-[11px] text-muted-foreground">sha256 {a.payload_digest}</p>
              {a.status === "PENDING" && (
                <div className="space-y-2 border-t pt-4">
                  {own && <InlineNotice>You requested this purchase order. Separation of duties: someone else must decide it.</InlineNotice>}
                  {expired && <InlineNotice>This request has expired and can no longer be decided.</InlineNotice>}
                  <div className="flex gap-2">
                    <Button onClick={() => setDialog("approve")} disabled={!canDecide || own} className="flex-1"><Check className="size-4" /> Approve</Button>
                    <Button variant="outline" onClick={() => setDialog("reject")} disabled={!canDecide || own} className="flex-1 text-red-700 hover:text-red-800"><X className="size-4" /> Reject</Button>
                  </div>
                </div>
              )}
            </div>
            <Dialog open={!!dialog} onOpenChange={(o) => { if (!o) { setDialog(null); decide.reset() } }}>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>{dialog === "approve" ? "Approve this purchase order?" : "Reject this purchase order?"}</DialogTitle>
                  <DialogDescription>
                    {dialog === "approve"
                      ? `You approve exactly the payload you reviewed (${fmtMoney(a.amount, a.currency)} for ${a.payload.customer_name}). Any change to it voids this approval.`
                      : "The requester will see your reason. A rejected request cannot be reopened."}
                  </DialogDescription>
                </DialogHeader>
                <div className="space-y-1.5">
                  <Label htmlFor="decision-note">{dialog === "approve" ? "Note (optional)" : "Reason (required)"}</Label>
                  <Textarea id="decision-note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} rows={3} />
                </div>
                {decide.isError && (
                  <InlineNotice tone="danger">
                    {decide.error.message}
                    {decide.error instanceof ApiError && <span className="ml-1 font-mono text-[11px]">({decide.error.code})</span>}
                  </InlineNotice>
                )}
                <DialogFooter>
                  <Button variant="outline" onClick={() => setDialog(null)}>Cancel</Button>
                  <Button
                    variant={dialog === "reject" ? "destructive" : "default"}
                    disabled={decide.isPending || (dialog === "reject" && !note.trim())}
                    onClick={() => decide.mutate(dialog!)}
                  >
                    {decide.isPending ? "Saving…" : dialog === "approve" ? "Approve" : "Reject"}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          </>
        )}
      </SheetContent>
    </Sheet>
  )
}

export default function ApprovalsPage() {
  const me = useMe()
  const [status, setStatus] = useState<ApprovalStatus>("PENDING")
  const [selected, setSelected] = useState<Approval | null>(null)
  const q = useQuery({ queryKey: ["approvals", status], queryFn: () => api<Approval[]>(`/api/v1/approvals?status=${status}`), refetchInterval: 30_000 })
  const subject = me.data?.subject

  const columns: ColumnDef<Approval>[] = [
    { accessorKey: "created_at", header: "Requested", cell: ({ getValue }) => <span className="tabular">{fmtDateTime(getValue<string>())}</span> },
    { id: "customer", header: "Customer", accessorFn: (a) => a.payload.customer_name, cell: ({ row }) => <span>{row.original.payload.customer_name} <span className="font-mono text-xs text-muted-foreground">{row.original.payload.customer_number}</span></span> },
    { id: "item", header: "Item", accessorFn: (a) => a.payload.content.sku, cell: ({ row }) => <span className="font-mono text-xs">{row.original.payload.content.sku} × {fmtInt(row.original.payload.content.quantity)}</span> },
    { accessorKey: "amount", header: "Amount", meta: { align: "right" }, sortingFn: (a, b) => Number(a.original.amount) - Number(b.original.amount), cell: ({ row }) => <span className="font-medium">{fmtMoney(row.original.amount, row.original.currency)}</span> },
    { accessorKey: "requester", header: "Requester", cell: ({ getValue }) => <Person id={getValue<string>()} me={subject} /> },
    ...(status === "PENDING"
      ? [{ accessorKey: "expires_at", header: "Expires", cell: ({ getValue }: { getValue: () => unknown }) => <span className="tabular text-muted-foreground">{fmtDateTime(getValue() as string)}</span> } as ColumnDef<Approval>]
      : [
          { accessorKey: "decided_by", header: "Decided by", cell: ({ getValue }) => <Person id={getValue<string | null>()} me={subject} /> } as ColumnDef<Approval>,
          { accessorKey: "execution_status", header: "Execution", cell: ({ row }) => (row.original.execution_status ? <StatusBadge status={row.original.execution_status} /> : <span className="text-muted-foreground">—</span>) } as ColumnDef<Approval>,
        ]),
    { accessorKey: "integrity_verified", header: "Integrity", cell: ({ getValue }) => (getValue<boolean>() ? <ShieldCheck className="size-4 text-emerald-600" aria-label="verified" /> : <ShieldAlert className="size-4 text-red-600" aria-label="failed" />) },
  ]

  return (
    <>
      <PageHeader title="Approvals" description="Purchase orders drafted by the assistant wait here for a human decision before anything reaches the ERP." />
      <div className="p-6">
        <Panel
          title={
            <Tabs value={status} onValueChange={(v) => setStatus(v as ApprovalStatus)}>
              <TabsList className="h-8">
                {(["PENDING", "APPROVED", "REJECTED", "EXPIRED"] as const).map((s) => (
                  <TabsTrigger key={s} value={s} className="text-xs">{humanize(s)}</TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          }
          meta={q.data ? `${q.data.length} request(s)` : undefined}
        >
          {q.isPending ? (
            <TableSkeleton cols={7} />
          ) : q.isError ? (
            <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          ) : (
            <DataTable
              data={q.data}
              columns={columns}
              testId="approvals-table"
              getRowId={(a) => a.approval_id}
              activeRowId={selected?.approval_id}
              onRowClick={setSelected}
              empty={
                <EmptyState title={status === "PENDING" ? "Nothing waiting for a decision" : `No ${status.toLowerCase()} requests`}>
                  {status === "PENDING" ? "New requests appear when a sales rep asks the assistant to draft a purchase order." : undefined}
                </EmptyState>
              }
            />
          )}
        </Panel>
      </div>
      <ApprovalSheet approval={selected} me={subject} onClose={() => setSelected(null)} />
    </>
  )
}

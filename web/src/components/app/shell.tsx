import { useQuery } from "@tanstack/react-query"
import {
  Boxes,
  ClipboardCheck,
  Gauge,
  LayoutDashboard,
  LogOut,
  MessageSquareText,
  Package,
  PlugZap,
  ScrollText,
} from "lucide-react"
import type { ReactNode } from "react"
import { NavLink } from "react-router-dom"

import { Badge } from "@/components/app/bits"
import { Button } from "@/components/ui/button"
import { api } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { useMe } from "@/lib/queries"
import type { Approval, Page } from "@/lib/types"
import { cn } from "@/lib/utils"

export const NAV: { to: string; label: string; icon: typeof Boxes; page?: Page }[] = [
  { to: "/", label: "Overview", icon: LayoutDashboard },
  { to: "/assistant", label: "Assistant", icon: MessageSquareText, page: "assistant" },
  { to: "/inventory", label: "Inventory", icon: Boxes, page: "inventory" },
  { to: "/orders", label: "Orders", icon: Package, page: "orders" },
  { to: "/approvals", label: "Approvals", icon: ClipboardCheck, page: "approvals" },
  { to: "/audit", label: "Audit", icon: ScrollText, page: "audit" },
  { to: "/integrations", label: "Integrations", icon: PlugZap },
  { to: "/llm-usage", label: "LLM usage", icon: Gauge, page: "llm_usage" },
]

function PendingCount() {
  const { data } = useQuery({
    queryKey: ["approvals", "PENDING"],
    queryFn: () => api<Approval[]>("/api/v1/approvals?status=PENDING"),
    refetchInterval: 30_000,
  })
  if (!data?.length) return null
  return (
    <span className="ml-auto rounded bg-amber-100 px-1.5 text-[11px] font-medium text-amber-800 tabular">{data.length}</span>
  )
}

export function AppShell({ children }: { children: ReactNode }) {
  const { signOut } = useAuth()
  const me = useMe()
  const pages = me.data?.pages
  const items = NAV.filter((n) => !n.page || pages?.[n.page])

  return (
    <div className="flex h-screen min-h-0">
      <aside className="flex w-[220px] shrink-0 flex-col border-r bg-sidebar">
        <div className="flex h-12 items-center gap-2 border-b px-4">
          <img src="/favicon.svg" alt="" className="size-5" />
          <span className="text-[13px] font-semibold tracking-tight">PromoOps</span>
          <span className="ml-auto text-[11px] text-muted-foreground">Operations</span>
        </div>
        <nav className="flex-1 space-y-px overflow-y-auto p-2" aria-label="Main">
          {me.isPending
            ? Array.from({ length: 6 }).map((_, i) => <div key={i} className="mx-2 my-2 h-3.5 rounded bg-muted" />)
            : items.map(({ to, label, icon: Icon, page }) => (
                <NavLink
                  key={to}
                  to={to}
                  end={to === "/"}
                  className={({ isActive }) =>
                    cn(
                      "flex h-8 items-center gap-2.5 rounded-md px-2.5 text-[13px] text-zinc-600 hover:bg-zinc-200/50 hover:text-foreground",
                      isActive && "bg-white font-medium text-foreground shadow-[0_0_0_1px_var(--color-border)]",
                    )
                  }
                >
                  {({ isActive }) => (
                    <>
                      <Icon className={cn("size-4", isActive ? "text-teal-700" : "text-zinc-400")} />
                      {label}
                      {page === "approvals" && <PendingCount />}
                    </>
                  )}
                </NavLink>
              ))}
        </nav>
        <div className="space-y-2 border-t p-3">
          <Badge tone="amber" className="w-full justify-center">Synthetic data · simulated systems</Badge>
          <div className="flex items-center gap-2">
            <div className="flex size-7 shrink-0 items-center justify-center rounded-full bg-teal-700 text-[11px] font-semibold uppercase text-white">
              {(me.data?.username ?? "?").slice(0, 2)}
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[13px] font-medium" data-testid="current-user">{me.data?.username ?? "…"}</div>
              <div className="truncate text-[11px] text-muted-foreground">{me.data ? `${me.data.scopes.length} scopes` : ""}</div>
            </div>
            <Button variant="ghost" size="icon" className="size-7" onClick={() => void signOut()} aria-label="Sign out" title="Sign out">
              <LogOut className="size-3.5" />
            </Button>
          </div>
        </div>
      </aside>
      <main className="flex min-w-0 flex-1 flex-col overflow-y-auto">{children}</main>
    </div>
  )
}

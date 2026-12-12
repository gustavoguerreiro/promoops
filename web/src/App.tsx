import { LogIn } from "lucide-react"
import type { ReactNode } from "react"
import { Navigate, Route, Routes } from "react-router-dom"

import { PageBoundary } from "@/components/app/boundary"
import { AppShell } from "@/components/app/shell"
import { ErrorState, Forbidden } from "@/components/app/states"
import { Button } from "@/components/ui/button"
import { useAuth } from "@/lib/auth"
import { useMe } from "@/lib/queries"
import type { Page } from "@/lib/types"
import ApprovalsPage from "@/pages/approvals"
import AssistantPage from "@/pages/assistant"
import AuditPage from "@/pages/audit"
import IntegrationsPage from "@/pages/integrations"
import InventoryPage from "@/pages/inventory"
import LlmUsagePage from "@/pages/llm-usage"
import OrdersPage from "@/pages/orders"
import OverviewPage from "@/pages/overview"

function SignIn({ error }: { error?: string }) {
  const { signIn } = useAuth()
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-6">
      <div className="w-full max-w-sm rounded-lg border bg-card p-6">
        <div className="flex items-center gap-2">
          <img src="/favicon.svg" alt="" className="size-6" />
          <span className="font-semibold tracking-tight">PromoOps</span>
        </div>
        <h1 className="mt-5 text-base font-semibold">Sign in to operations</h1>
        <p className="mt-1 text-[13px] text-muted-foreground">
          You sign in with the PromoOps identity provider. Your role decides which pages and data you see.
        </p>
        {error && <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-[13px] text-red-700">{error}</p>}
        <Button className="mt-5 w-full" onClick={() => void signIn()}>
          <LogIn className="size-4" /> Continue with single sign-on
        </Button>
        <p className="mt-4 border-t pt-3 text-[11px] leading-relaxed text-muted-foreground">
          Portfolio demo. All data is synthetic and every integration is a local simulator. Not affiliated with
          any real supplier.
        </p>
      </div>
    </div>
  )
}

function Guard({ page, what, children }: { page: Page; what: string; children: ReactNode }) {
  const me = useMe()
  if (me.isPending) return null
  if (me.data && !me.data.pages[page]) return <Forbidden what={what} />
  return <>{children}</>
}

export default function App() {
  const { state } = useAuth()
  const me = useMe(state.status === "authenticated")

  if (state.status === "loading") return null
  if (state.status === "anonymous") return <SignIn error={state.error} />
  if (me.isError) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <ErrorState error={me.error} onRetry={() => void me.refetch()} />
      </div>
    )
  }

  return (
    <AppShell>
      <PageBoundary>
      <Routes>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/assistant" element={<Guard page="assistant" what="the AI assistant"><AssistantPage /></Guard>} />
        <Route path="/inventory" element={<Guard page="inventory" what="inventory data"><InventoryPage /></Guard>} />
        <Route path="/orders" element={<Guard page="orders" what="order tracking"><OrdersPage /></Guard>} />
        <Route path="/approvals" element={<Guard page="approvals" what="purchase-order approval"><ApprovalsPage /></Guard>} />
        <Route path="/audit" element={<Guard page="audit" what="the audit trail"><AuditPage /></Guard>} />
        <Route path="/integrations" element={<IntegrationsPage />} />
        <Route path="/llm-usage" element={<Guard page="llm_usage" what="LLM usage reporting"><LlmUsagePage /></Guard>} />
        {/* Renders nothing: AuthProvider navigates to the page the user started from. A redirect here would
            win the race against that navigation, which React Router runs as a transition. */}
        <Route path="/callback" element={null} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      </PageBoundary>
    </AppShell>
  )
}

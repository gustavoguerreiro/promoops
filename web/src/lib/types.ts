// Response shapes of the PromoOps API (src/promoops/api/*). Money and quantities that the API sends as
// Decimal strings stay strings here: the UI formats them, it never does arithmetic on money.

export type Page = "inventory" | "orders" | "shipments" | "assistant" | "approvals" | "audit" | "llm_usage"

export interface Me {
  subject: string
  username: string | null
  scopes: string[]
  pages: Record<Page, boolean>
  synthetic_data: boolean
}

export interface Alert {
  id: string
  kind: string
  severity: "INFO" | "WARNING" | "CRITICAL"
  subject: string
  message: string
  details: Record<string, unknown>
  status: "OPEN" | "RESOLVED"
  source_job: string
  first_seen_at: string
  last_seen_at: string
  resolved_at: string | null
}

export interface Job {
  id: string
  job_name: string
  status: "RUNNING" | "SUCCEEDED" | "FAILED" | "SKIPPED_LOCKED"
  started_at: string
  finished_at: string | null
  duration_ms: number | null
  error_code: string | null
  summary: Record<string, unknown>
}

export interface Overview {
  generated_at: string
  orders: { open_orders: number | null; delayed: number; at_risk: number; as_of: string | null } | null
  inventory: { low_stock: number; stale: number; as_of: string | null } | null
  approvals: { pending: number } | null
  integrations: { integration: string; status: IntegrationStatus; checked_at: string }[]
  recent_alerts: Alert[]
  jobs: Job[]
}

export type IntegrationStatus = "UP" | "DEGRADED" | "DOWN"

export interface Integration {
  integration: string
  status: IntegrationStatus
  latency_ms: number | null
  error_code: string | null
  checked_at: string
  last_success_at: string | null
  recent: { status: IntegrationStatus; latency_ms: number | null; checked_at: string }[]
}

export interface InventoryLevel {
  sku: string
  product_name: string
  color: string
  warehouse_code: string
  warehouse_name: string
  on_hand: number
  reserved: number
  available_to_promise: number
  safety_stock: number
  allocatable: number
  below_safety_stock: boolean
  last_updated_at: string
  is_stale: boolean
}

export interface Sourced {
  source_system: string
  retrieved_at: string
}

export interface InventoryLevels extends Sourced {
  levels: InventoryLevel[]
  truncated: boolean
}

export interface OpenOrder {
  purchase_order_number: string
  factory_order_number: string
  status_code: number
  lifecycle: string
  expected_ship_date: string | null
  expected_delivery_date: string | null
  requested_in_hands_date: string | null
  days_late: number
  delay_reasons: string[]
  is_delayed: boolean
  at_risk: boolean
}

export interface OpenOrders extends Sourced {
  as_of_business_date: string
  orders: OpenOrder[]
  orders_scanned: number
  truncated: boolean
}

export interface FactoryOrder {
  factory_order_number: string
  status_code: number
  lifecycle: string
  erp_status_text: string
  expected_ship_date: string | null
  expected_delivery_date: string | null
  erp_explanation: string | null
  status_as_of: string | null
  is_delayed: boolean
  delay_reasons: string[]
  days_late: number
}

export interface OrderDetail {
  status: Sourced & {
    purchase_order_number: string
    factory_orders: FactoryOrder[]
    is_delayed: boolean
    as_of_business_date: string
  }
  purchase_order:
    | (Sourced & {
        purchase_order_number: string
        customer_number: string
        customer_name: string
        order_date: string
        requested_in_hands_date: string | null
        currency: string
        order_total: string
        lines: {
          line_number: number
          erp_item_number: string
          description: string
          quantity_ordered: number
          quantity_shipped: number
          unit_price: string
          extended_price: string
          decoration_code: string | null
        }[]
      })
    | null
  promoops_executions: {
    client_reference: string
    status: string
    submitted_at: string | null
    amount: string
    currency: string
    approval_id: string
  }[]
}

export interface Shipment extends Sourced {
  tracking_number: string
  status: string
  service_level: string
  origin_postal_code: string
  destination_postal_code: string
  promised_delivery_date: string | null
  is_late: boolean
  days_late: number
  exception_reason: string | null
  last_event: ShipmentEvent | null
  events: ShipmentEvent[]
  as_of_business_date: string
}

export interface ShipmentEvent {
  occurred_at: string
  code: string
  location: string
  description: string
}

export interface ApprovalLine {
  kind: "MERCHANDISE" | "SETUP" | "RUN_CHARGES" | "FREIGHT"
  amount: string
  sku?: string
  quantity?: number
  unit_price?: string
  decoration_method_code?: string
  cartons?: number
  service_level?: string
  origin_warehouse_code?: string
}

export type ApprovalStatus = "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED"

export interface Approval {
  approval_id: string
  draft_id: string
  status: ApprovalStatus
  payload_digest: string
  amount: string
  currency: string
  expires_at: string
  requester: string
  payload: {
    customer_number: string
    customer_name: string
    client_reference: string
    quote_id: string
    content: {
      sku: string
      product_code: string
      quantity: number
      ship_date: string
      deadline_date: string
      destination_postal_code: string
      quote_expires_at: string
      lines: ApprovalLine[]
    }
  }
  created_at: string
  decided_by: string | null
  decided_at: string | null
  decision_note: string | null
  integrity_verified: boolean
  execution_status: string | null
  erp_purchase_order_number: string | null
}

export interface QuoteRef {
  quote_id: string | null
  verdict: string
  grand_total: string | null
  currency: string
  expires_at: string | null
}

export interface AgentStep {
  seq: number
  kind: string
  name: string
  outcome: string
  error_code: string | null
  duration_ms: number
}

export interface AgentRun {
  run_id: string
  status: string
  answer: string
  mode: string
  provider_label: string
  quotes: QuoteRef[]
  ungrounded_figures: string[]
  unavailable_servers: Record<string, string>
  estimated_cost_usd: string
  model_turns: number
  tool_calls: number
  input_tokens: number
  output_tokens: number
  steps: AgentStep[]
}

export interface RunSummary {
  run_id: string
  requested_by: string
  question: string
  status: string
  mode: string
  model: string
  model_turns: number
  tool_calls: number
  input_tokens: number
  output_tokens: number
  estimated_cost_usd: string
  started_at: string
  duration_ms: number | null
  quote_ids: string[]
}

export interface ToolInvocation {
  id: string
  occurred_at: string
  server_name: string
  tool_name: string
  subject: string | null
  client_id: string | null
  outcome: string
  error_code: string | null
  duration_ms: number
  correlation_id: string | null
}

export interface Decision {
  approval_id: string
  requester: string
  status: ApprovalStatus
  amount: string
  currency: string
  created_at: string
  decided_by: string | null
  decided_at: string | null
  decision_note: string | null
  execution_status: string | null
  erp_purchase_order_number: string | null
}

export interface Usage {
  window_days: number
  totals: {
    runs: number
    model_requests: number
    tool_invocations: number
    input_tokens: number
    output_tokens: number
    cache_read_input_tokens: number
    estimated_cost_usd: string
    avg_duration_ms: number | null
    p95_duration_ms: number | null
  }
  by_status: Record<string, number>
  by_model: { mode: string; model: string; runs: number; estimated_cost_usd: string; output_tokens: number }[]
  daily: { date: string; runs: number; tool_invocations: number; estimated_cost_usd: string }[]
  recent: RunSummary[]
  pricing_note: string
}

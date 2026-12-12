import { expect, test } from "@playwright/test"

import { login, navLabels } from "./helpers"

test.describe("roles shape the dashboard (FR-5-7)", () => {
  test("ops manager sees every page", async ({ page }) => {
    await login(page, "olivia.ops")
    expect(await navLabels(page)).toEqual(["Overview", "Assistant", "Inventory", "Orders", "Approvals", "Audit", "Integrations", "LLM usage"])
  })

  test("warehouse operator sees no orders, approvals, audit or usage, and the API refuses them", async ({ page }) => {
    await login(page, "will.warehouse")
    expect(await navLabels(page)).toEqual(["Overview", "Assistant", "Inventory", "Integrations"])
    await page.goto("/approvals")
    await expect(page.getByText("You don't have access to this")).toBeVisible()
    // The control is the API, not the hidden link: call it directly with this user's token.
    const status = await page.evaluate(async () => {
      const key = Object.keys(sessionStorage).find((k) => k.startsWith("oidc.user:"))!
      const token = JSON.parse(sessionStorage.getItem(key)!).access_token
      return (await fetch("http://localhost:8000/api/v1/audit/tool-invocations", { headers: { Authorization: `Bearer ${token}` } })).status
    })
    expect(status).toBe(403)
  })

  test("auditor sees the audit trail and LLM usage but cannot run the assistant", async ({ page }) => {
    await login(page, "andy.auditor")
    expect(await navLabels(page)).toEqual(["Overview", "Audit", "Integrations", "LLM usage"])
    await page.getByRole("link", { name: "Audit" }).click()
    await expect(page.getByTestId("audit-tools-table").locator("tbody tr").first()).toBeVisible()
    await page.getByRole("link", { name: "LLM usage" }).click()
    await expect(page.getByTestId("stat-runs")).toBeVisible()
  })
})

test.describe("pages consume real backend data (FR-5-6)", () => {
  test("overview and inventory show alerts raised by background jobs", async ({ page }) => {
    await login(page, "olivia.ops")
    await expect(page.getByTestId("stat-open-orders")).not.toContainText("—")
    await expect(page.getByTestId("overview-alerts")).toContainText(/monitor_(inventory|orders|shipments)/)
    await page.getByRole("link", { name: "Inventory" }).click()
    await expect(page.getByTestId("stock-alerts")).toContainText("BAG-600-RED at CHI-01")
    await page.getByLabel("Search SKU or product").fill("MUG-200")
    // The previous rows stay on screen while the search runs: wait until no other SKU is left.
    const rows = page.getByTestId("inventory-table").locator("tbody tr")
    await expect(rows.filter({ hasNotText: "MUG-200" })).toHaveCount(0)
    await expect(rows).not.toHaveCount(0)
  })

  test("orders: delayed filter, detail with timeline, shipment tracking", async ({ page }) => {
    await login(page, "olivia.ops")
    await page.getByRole("link", { name: "Orders" }).click()
    await page.getByRole("tab", { name: "Delayed" }).click()
    const rows = page.getByTestId("orders-table").locator("tbody tr")
    await expect(rows.first()).toContainText("Delayed")
    await rows.first().click()
    await expect(page.getByTestId("order-timeline")).toContainText("Order placed")
    await page.keyboard.press("Escape")
    await page.getByLabel("Tracking number").fill("PZ0000000003")
    await page.getByRole("button", { name: "Track" }).click()
    await expect(page.getByTestId("shipment-detail")).toContainText("Address issue")
  })

  test("an upstream failure is shown as an understandable error, not a blank page", async ({ page }) => {
    await login(page, "olivia.ops")
    await page.route("**/api/v1/orders?*", (route) =>
      route.fulfill({
        status: 503,
        contentType: "application/problem+json",
        body: JSON.stringify({ title: "ERP_UNAVAILABLE", status: 503, detail: "The ERP did not respond.", correlation_id: "e2e-corr-0001" }),
      }),
    )
    await page.route("**/api/v1/orders", (route) =>
      route.fulfill({ status: 503, contentType: "application/problem+json", body: JSON.stringify({ title: "ERP_UNAVAILABLE", status: 503, detail: "The ERP did not respond.", correlation_id: "e2e-corr-0001" }) }),
    )
    await page.getByRole("link", { name: "Orders" }).click()
    await expect(page.getByText("A system this page depends on is unavailable")).toBeVisible()
    await expect(page.getByText("ERP_UNAVAILABLE · correlation e2e-corr-0001")).toBeVisible()
    await expect(page.getByRole("button", { name: "Retry" })).toBeVisible()
  })
})

test.describe("approval flow through the interface (FR-5-6)", () => {
  test("a rep drafts from a quote and another manager approves it", async ({ browser }) => {
    const rep = await (await browser.newContext()).newPage()
    await login(rep, "rita.rep")
    await rep.getByRole("link", { name: "Assistant" }).click()
    await rep.getByLabel("Question").fill("Can we ship 2,000 customized blue water bottles to Miami within 10 business days?")
    await rep.getByRole("button", { name: "Send" }).click()
    const quote = rep.getByTestId("quote-card").last()
    await expect(quote).toBeVisible({ timeout: 45_000 })
    await quote.getByLabel("Customer for the draft").click()
    await rep.getByRole("option", { name: /C1001/ }).click()
    await quote.getByRole("button", { name: "Draft purchase order" }).click()
    const answer = rep.getByTestId("agent-answer").last()
    await expect(answer).toContainText("PENDING", { timeout: 45_000 })
    const approvalId = (await answer.innerText()).match(/Approval request ([0-9a-f-]{36})/)![1]

    const manager = await (await browser.newContext()).newPage()
    await login(manager, "otto.ops")
    await manager.getByRole("link", { name: "Approvals" }).click()
    const row = manager.getByTestId("approvals-table").locator(`tbody tr[data-row-id="${approvalId}"]`)
    await row.click()
    await expect(manager.getByTestId("approval-lines")).toContainText("Freight")
    await manager.getByRole("button", { name: "Approve" }).click()
    await manager.getByRole("dialog").getByRole("button", { name: "Approve" }).click()
    await expect(manager.getByRole("dialog")).toBeHidden()
    await manager.getByRole("tab", { name: "Approved" }).click()
    await expect(manager.getByTestId("approvals-table").locator(`tbody tr[data-row-id="${approvalId}"]`)).toBeVisible()
  })

  test("the requester sees the separation-of-duties lock on their own request", async ({ browser }) => {
    const page = await (await browser.newContext()).newPage()
    await login(page, "olivia.ops")
    await page.getByRole("link", { name: "Assistant" }).click()
    await page.getByLabel("Question").fill("Can we ship 2,000 customized blue water bottles to Miami within 10 business days?")
    await page.getByRole("button", { name: "Send" }).click()
    const quote = page.getByTestId("quote-card").last()
    await expect(quote).toBeVisible({ timeout: 45_000 })
    await quote.getByLabel("Customer for the draft").click()
    await page.getByRole("option").first().click()
    await quote.getByRole("button", { name: "Draft purchase order" }).click()
    const answer = page.getByTestId("agent-answer").last()
    await expect(answer).toContainText("PENDING", { timeout: 45_000 })
    const approvalId = (await answer.innerText()).match(/Approval request ([0-9a-f-]{36})/)![1]
    await page.getByRole("link", { name: "Approvals" }).click()
    await page.getByTestId("approvals-table").locator(`tbody tr[data-row-id="${approvalId}"]`).click()
    await expect(page.getByText("Separation of duties")).toBeVisible()
    await expect(page.getByRole("button", { name: "Approve" })).toBeDisabled()
  })
})

test.describe("sign-in and sign-out", () => {
  test("after sign-in the user lands on the page they asked for", async ({ page }) => {
    await login(page, "olivia.ops", "/inventory")
    await expect(page).toHaveURL(/\/inventory$/)
    await expect(page.getByTestId("inventory-table")).toBeVisible()
  })

  test("sign-out ends the SSO session: signing in again asks for credentials", async ({ page }) => {
    await login(page, "rita.rep")
    await page.getByRole("button", { name: "Sign out" }).click()
    await expect(page.getByRole("button", { name: "Continue with single sign-on" })).toBeVisible()
    await page.getByRole("button", { name: "Continue with single sign-on" }).click()
    await expect(page.locator("#username")).toBeVisible()
  })
})

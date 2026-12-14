import { expect, test, type Page } from "@playwright/test"

import { login } from "../e2e/helpers"

// Real screenshots of the dashboard for the README. Data is the deterministic synthetic seed.
const OUT = "../docs/screenshots"

async function shot(page: Page, name: string) {
  await page.waitForLoadState("networkidle")
  await page.screenshot({ path: `${OUT}/${name}.png` })
}

test("overview", async ({ page }) => {
  await login(page, "olivia.ops")
  await expect(page.getByTestId("stat-open-orders")).not.toContainText("—")
  await expect(page.getByTestId("overview-alerts")).toContainText(/monitor_/)
  await shot(page, "overview")
})

test("assistant quote and pending approval", async ({ browser }) => {
  const rep = await (await browser.newContext()).newPage()
  await login(rep, "rita.rep")
  await rep.getByRole("link", { name: "Assistant" }).click()
  await rep.getByLabel("Question").fill("Can we ship 2,000 customized blue water bottles to Miami within 10 business days?")
  await rep.getByRole("button", { name: "Send" }).click()
  const quote = rep.getByTestId("quote-card").last()
  await expect(quote).toBeVisible({ timeout: 45_000 })
  await shot(rep, "assistant-quote")

  await quote.getByLabel("Customer for the draft").click()
  await rep.getByRole("option", { name: /C1001/ }).click()
  await quote.getByRole("button", { name: "Draft purchase order" }).click()
  const answer = rep.getByTestId("agent-answer").last()
  await expect(answer).toContainText("PENDING", { timeout: 45_000 })
  const approvalId = (await answer.innerText()).match(/Approval request ([0-9a-f-]{36})/)![1]

  const manager = await (await browser.newContext()).newPage()
  await login(manager, "otto.ops")
  await manager.getByRole("link", { name: "Approvals" }).click()
  await manager.getByTestId("approvals-table").locator(`tbody tr[data-row-id="${approvalId}"]`).click()
  await expect(manager.getByTestId("approval-lines")).toContainText("Freight")
  await shot(manager, "approval-review")
})

test("orders", async ({ page }) => {
  await login(page, "olivia.ops")
  await page.getByRole("link", { name: "Orders" }).click()
  await page.getByRole("tab", { name: "Delayed" }).click()
  await expect(page.getByTestId("orders-table").locator("tbody tr").first()).toContainText("Delayed")
  await shot(page, "orders-delayed")
})

test("audit", async ({ page }) => {
  await login(page, "andy.auditor")
  await page.getByRole("link", { name: "Audit" }).click()
  await page.waitForLoadState("networkidle")
  await shot(page, "audit")
})

test("integrations", async ({ page }) => {
  await login(page, "olivia.ops")
  await page.getByRole("link", { name: "Integrations" }).click()
  await page.waitForLoadState("networkidle")
  await shot(page, "integrations")
})

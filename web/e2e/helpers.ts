import { expect, type Page } from "@playwright/test"

export const PASSWORD = process.env.DEMO_USERS_PASSWORD ?? ""

/** Signs in through the real Keycloak login page (authorization code + PKCE). */
export async function login(page: Page, username: string, startAt = "/") {
  if (!PASSWORD) throw new Error("DEMO_USERS_PASSWORD is not set (run through `make test-web`).")
  await page.goto(startAt)
  await page.getByRole("button", { name: "Continue with single sign-on" }).click()
  await page.locator("#username").fill(username)
  await page.locator("#password").fill(PASSWORD)
  await page.locator("#kc-login").click()
  await expect(page.getByTestId("current-user")).toHaveText(username)
}

export async function navLabels(page: Page) {
  return (await page.getByRole("navigation", { name: "Main" }).getByRole("link").allInnerTexts()).map((t) => t.replace(/\d+$/, "").trim())
}

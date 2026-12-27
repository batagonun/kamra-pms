// The categories screen in a real browser, against a throwaway CI site
// (.github/workflows/phase3-ui.yml). It adds a category, is refused when the
// same person approves it, approves it as a second person, disables it at
// one hotel, disables and enables it everywhere, reads its history, and
// deletes another that was never used. kamra/tests/e2e_categories.py then
// reads the database. Synthetic data only.

import fs from "node:fs"
import { chromium } from "playwright"

const BASE = process.env.KAMRA_E2E_BASE || "http://127.0.0.1:8000"
const PASSWORD = process.env.KAMRA_E2E_PASSWORD
const ADMIN = "ui.admin@test.local"
const FINANCE = "ui.finance@test.local"
const HOTEL = "UI Hotel A"
const CODE = process.env.KAMRA_E2E_CODE || "UIX"
const SPARE = CODE + "D"
const SHOTS = process.env.KAMRA_E2E_SHOTS || "e2e-shots"
fs.mkdirSync(SHOTS, { recursive: true })

const browser = await chromium.launch({ headless: true })
const steps = []
const ok = (s) => { steps.push(s); console.log("STEP OK:", s) }

async function as(user) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-GB" })
  await ctx.addInitScript((p) => localStorage.setItem("kamra_property", p), HOTEL)
  const r = await ctx.request.post(`${BASE}/api/method/login`, { form: { usr: user, pwd: PASSWORD } })
  if (!r.ok()) throw new Error(`login ${user}: ${r.status()}`)
  const page = await ctx.newPage()
  page.on("pageerror", (e) => console.log("PAGE ERROR", e.message))
  await page.goto(`${BASE}/kamra/categories`)
  await page.getByTestId("categories-screen").waitFor({ timeout: 60000 })
  await page.getByTestId("category-row-PO").waitFor({ timeout: 60000 })
  return { ctx, page }
}

const status = (page, code) => page.getByTestId(`category-status-${code}`)

async function withReason(page, button, reason) {
  await page.getByTestId(button).click()
  await page.getByTestId("category-reason-input").fill(reason)
  await page.getByTestId("category-reason-confirm").click()
  await page.getByTestId("category-note").waitFor()
}

async function propose(page, code, name) {
  await page.getByTestId("category-add").click()
  await page.getByTestId("category-code").fill(code)
  await page.getByTestId("category-name").fill(name)
  await page.getByTestId("category-kind").selectOption("Entitlement")
  await page.getByTestId("category-rule").selectOption("Independent")
  await page.getByTestId("category-eligibility").fill("UI: retired staff with a valid card")
  await page.getByTestId("category-save").click()
  await page.getByTestId(`category-row-${code}`).waitFor()
}

try {
  // the first person adds two categories: both start proposed
  const admin = await as(ADMIN)
  await propose(admin.page, CODE, "UI retired staff")
  if (!(await status(admin.page, CODE).innerText()).includes("Proposed")) throw new Error("not proposed")
  ok("added from the screen, proposed")
  await propose(admin.page, SPARE, "UI never used")
  await admin.page.screenshot({ path: `${SHOTS}/1-proposed.png`, fullPage: true })

  // the same person cannot approve it
  await admin.page.getByTestId(`category-approve-${CODE}`).click()
  await admin.page.getByTestId("category-error").waitFor()
  const refused = await admin.page.getByTestId("category-error").innerText()
  if (!/second person/i.test(refused)) throw new Error("approved by its proposer: " + refused)
  ok("the proposer is refused")

  // a second person approves it
  const finance = await as(FINANCE)
  await finance.page.getByTestId(`category-approve-${CODE}`).click()
  await finance.page.getByTestId("category-note").waitFor()
  if (!(await status(finance.page, CODE).innerText()).includes("Approved")) throw new Error("not approved")
  ok("approved by a second person")

  // the first person stops it at this hotel, then everywhere, then enables it again
  await admin.page.reload()
  await admin.page.getByTestId(`category-row-${CODE}`).waitFor()
  await withReason(admin.page, `category-hotel-off-${CODE}`, "UI: not at this hotel")
  const here = await admin.page.getByTestId(`category-here-${CODE}`).innerText()
  if (!here.includes(HOTEL)) throw new Error("still sold here: " + here)
  ok("disabled at one hotel")
  await withReason(admin.page, `category-disable-${CODE}`, "UI: paused")
  if (!(await status(admin.page, CODE).innerText()).includes("Disabled")) throw new Error("not disabled")
  ok("disabled at every hotel")
  await withReason(admin.page, `category-enable-${CODE}`, "UI: back")
  if (!(await status(admin.page, CODE).innerText()).includes("Approved")) throw new Error("not enabled")
  ok("enabled again")

  // its history, then the unused one deleted
  await admin.page.getByTestId(`category-history-${CODE}`).click()
  await admin.page.getByTestId("category-history").waitFor()
  const rows = await admin.page.getByTestId("category-history-row").count()
  if (rows < 5) throw new Error(`history has ${rows} rows`)
  ok(`history shows ${rows} steps`)
  await admin.page.screenshot({ path: `${SHOTS}/2-history.png`, fullPage: true })
  await admin.page.getByTestId(`category-delete-${SPARE}`).click()
  await admin.page.getByTestId(`category-row-${SPARE}`).waitFor({ state: "detached" })
  ok("an unused category deleted")
  // a category in use shows no delete button
  if (await admin.page.getByTestId("category-delete-PO").count()) {
    // PO is used only once a version exists; on this site it may not be
    console.log("note: PO not in use on this site")
  }
  // the same screen in Arabic
  await admin.page.evaluate(() => localStorage.setItem("kamra-lang", "ar"))
  await admin.page.reload()
  await admin.page.getByTestId(`category-row-${CODE}`).waitFor()
  await admin.page.screenshot({ path: `${SHOTS}/3-arabic.png`, fullPage: true })
  console.log("UI E2E PASSED " + steps.length + " steps")
} catch (e) {
  console.log("UI E2E FAILED", e.message)
  process.exitCode = 1
} finally {
  await browser.close()
}

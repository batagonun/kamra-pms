// The teams screen in a real browser, against the throwaway CI site of
// .github/workflows/phase3-ui.yml (after categories.mjs). It reads the
// required example seeded by kamra/tests/e2e_teams.py (20 trainees, 30
// nights, 500 a person a night, 6 nights exempt), then, from the screen:
// adds a team, prepares its contract (refused for its preparer, approved by
// a second person), adds a weekly holiday and has it approved, opens a stay
// from today, adds four trainees, puts two in each of two rooms and has one
// arrive. kamra/tests/e2e_teams.py then reads the database. Synthetic data.

import fs from "node:fs"
import { chromium } from "playwright"

const BASE = process.env.KAMRA_E2E_BASE || "http://127.0.0.1:8000"
const PASSWORD = process.env.KAMRA_E2E_PASSWORD
const ADMIN = "ui.admin@test.local"
const APPROVER = "ui.approver@test.local"
const HOTEL = "UI Hotel A"
const SHOTS = process.env.KAMRA_E2E_SHOTS || "e2e-shots"
const D = JSON.parse(process.env.KAMRA_E2E_DATES || "{}")
fs.mkdirSync(SHOTS, { recursive: true })

const browser = await chromium.launch({ headless: true })
const pages = []
const steps = []
const ok = (s) => { steps.push(s); console.log("STEP OK:", s) }
const shot = (page, name) => page.screenshot({ path: `${SHOTS}/${name}.jpg`, fullPage: true, type: "jpeg", quality: 70 })

async function as(user, lang = "en") {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-GB" })
  await ctx.addInitScript(([p, l]) => {
    localStorage.setItem("kamra_property", p)
    localStorage.setItem("kamra-lang", l)
  }, [HOTEL, lang])
  const r = await ctx.request.post(`${BASE}/api/method/login`, { form: { usr: user, pwd: PASSWORD } })
  if (!r.ok()) throw new Error(`login ${user}: ${r.status()}`)
  const page = await ctx.newPage()
  pages.push(page)
  page.on("pageerror", (e) => console.log("PAGE ERROR", e.message))
  await page.goto(`${BASE}/kamra/teams`)
  await page.getByTestId("teams-screen").waitFor({ timeout: 60000 })
  await page.getByTestId("team-row-UI-SIGNALS").waitFor({ timeout: 60000 })
  return { ctx, page }
}

async function noteOrError(page) {
  await page.locator('[data-testid="teams-note"], [data-testid="teams-error"]').first().waitFor({ timeout: 20000 })
  const err = page.getByTestId("teams-error")
  return (await err.count()) ? await err.innerText() : null
}

try {
  // 1. the required example, as seeded: the billing card reads it
  const admin = await as(ADMIN)
  await admin.page.getByTestId("stay-UI-SIGNALS").click()
  await admin.page.getByTestId("stay-billing").waitFor({ timeout: 30000 })
  const billing = await admin.page.getByTestId("stay-billing").innerText()
  for (const v of ["600", "480", "120", "300,000", "60,000", "240,000"]) {
    if (!billing.includes(v)) throw new Error(`billing card lacks ${v}: ${billing}`)
  }
  await admin.page.getByTestId("room-210").waitFor()
  ok("the 20 x 30 example: 600 / 480 / 120 person-nights, 300,000 / 60,000 / 240,000")
  await shot(admin.page, "t1-example-20x30")

  // 2. a new team from the screen
  await admin.page.getByTestId("team-add").click()
  await admin.page.getByTestId("team-code").fill("UI-MEDICS")
  await admin.page.getByTestId("team-name").fill("UI Medics course")
  await admin.page.getByTestId("team-party").selectOption({ label: "UI Training Academy" })
  await admin.page.getByTestId("team-category").selectOption("TRN")
  await admin.page.getByTestId("team-program").fill("UI first aid course")
  await admin.page.getByTestId("team-planned").fill("4")
  await admin.page.getByTestId("team-save").click()
  await admin.page.getByTestId("team-row-UI-MEDICS").waitFor({ timeout: 20000 })
  ok("a team added")

  // 3. its contract, prepared here, refused for its preparer, approved by a second person
  await admin.page.getByTestId("contract-add").click()
  await admin.page.getByTestId("contract-party").selectOption({ label: "UI Training Academy" })
  await admin.page.getByTestId("contract-category").selectOption("TRN")
  await admin.page.getByTestId("contract-ref").fill("UI-CT-2027/2")
  await admin.page.getByTestId("contract-from").fill(D.from)
  await admin.page.getByTestId("contract-to").fill(D.to)
  await admin.page.getByTestId("contract-acc").fill("450")
  await admin.page.getByTestId("contract-meal").fill("150")
  await admin.page.getByTestId("contract-save").click()
  await noteOrError(admin.page)
  // no scope chosen yet: the screen lists what the contract does not say
  const draft = admin.page.locator('[data-testid^="contract-missing-"]').first()
  await draft.waitFor({ timeout: 20000 })
  const cname = (await draft.getAttribute("data-testid")).replace("contract-missing-", "")
  ok("the draft lists what it does not say yet")
  await shot(admin.page, "t2-contract-incomplete")
  await admin.page.getByTestId(`contract-approve-${cname}`).click()
  const refused = await noteOrError(admin.page)
  if (!refused) throw new Error("the preparer approved the contract")
  ok("the preparer is refused")
  // complete it the way the contract says (the approver cannot edit a draft from here: a new one)
  await admin.page.getByTestId("contract-add").click()
  await admin.page.getByTestId("contract-party").selectOption({ label: "UI Training Academy" })
  await admin.page.getByTestId("contract-category").selectOption("TRN")
  await admin.page.getByTestId("contract-ref").fill("UI-CT-2027/3")
  await admin.page.getByTestId("contract-from").fill(D.from)
  await admin.page.getByTestId("contract-to").fill(D.to)
  await admin.page.getByTestId("contract-acc").fill("450")
  await admin.page.getByTestId("contract-meal").fill("150")
  await admin.page.getByTestId("contract-scope").selectOption("Accommodation only")
  await admin.page.getByTestId("contract-night").selectOption("Night starting on the holiday")
  await admin.page.getByTestId("contract-save").click()
  await noteOrError(admin.page)
  const approver = await as(APPROVER)
  const full = approver.page.locator('[data-testid^="contract-approve-"]').first()
  await full.waitFor({ timeout: 20000 })
  const fname = (await full.getAttribute("data-testid")).replace("contract-approve-", "")
  await full.click()
  await approver.page.getByTestId(`contract-status-${fname}`).filter({ hasText: "Approved" }).waitFor({ timeout: 20000 })
  ok("approved by a second person")

  // 4. a weekly holiday, prepared and approved
  await admin.page.reload()
  await admin.page.getByTestId(`holiday-add-${fname}`).click()
  await admin.page.getByTestId("holiday-days").fill("Friday")
  await admin.page.getByTestId("holiday-from").fill(D.from)
  await admin.page.getByTestId("holiday-to").fill(D.to)
  await admin.page.getByTestId("holiday-ref").fill("UI-H-2027/2")
  await admin.page.getByTestId("holiday-save").click()
  await noteOrError(admin.page)
  await approver.page.reload()
  const hol = approver.page.locator('[data-testid^="holiday-approve-"]').first()
  await hol.waitFor({ timeout: 20000 })
  await hol.click()
  await noteOrError(approver.page)
  ok("a weekly holiday approved by a second person")

  // 5. a stay from today, four trainees, two rooms, one arrives
  await admin.page.reload()
  await admin.page.getByTestId("team-stay-UI-MEDICS").click()
  await admin.page.getByTestId("stay-contract").selectOption(fname)
  await admin.page.getByTestId("stay-in").fill(D.in)
  await admin.page.getByTestId("stay-out").fill(D.out)
  await admin.page.getByTestId("stay-save").click()
  await admin.page.getByTestId("members-paste").waitFor({ timeout: 20000 })
  await admin.page.getByTestId("members-paste").fill([
    "UI Medic One, 29903030000001, M001",
    "UI Medic Two, 29903030000002, M002",
    "UI Medic Three, 29903030000003, M003",
    "UI Medic Four, 29903030000004, M004",
    "UI Medic One again, 29903030000001, M001",
    ", 29903030000009, M009",
  ].join("\n"))
  await admin.page.getByTestId("members-import").click()
  await admin.page.getByTestId("teams-note").filter({ hasText: /4 added, 1 duplicates, 1 with missing/ }).waitFor({ timeout: 20000 })
  ok("trainees added: 4 added, 1 duplicate and 1 with a gap reported")
  for (const room of ["211", "211", "212", "212"]) {
    const sel = admin.page.locator('[data-testid^="assign-"]').first()
    await sel.waitFor({ timeout: 20000 })
    const before = await admin.page.locator('[data-testid^="assign-"]').count()
    await sel.selectOption({ label: room })
    await admin.page.waitForFunction((n) => document.querySelectorAll('[data-testid^="assign-"]').length < n, before, { timeout: 20000 })
  }
  await admin.page.getByTestId("room-212").waitFor()
  ok("two trainees in each of two rooms")
  const arrive = admin.page.locator('[data-testid^="arrive-"]').first()
  await arrive.click()
  await admin.page.locator('[data-testid^="leave-"]').first().waitFor({ timeout: 20000 })
  ok("one trainee arrived, the others still expected")
  await shot(admin.page, "t3-rooming-board")

  // 6. the same screen in Arabic, on the required example
  const ar = await as(ADMIN, "ar")
  await ar.page.getByTestId("stay-UI-SIGNALS").click()
  await ar.page.getByTestId("stay-billing").waitFor({ timeout: 30000 })
  await ar.page.getByTestId("room-210").waitFor()
  await shot(ar.page, "t4-arabic-example")
  await ar.page.getByTestId("stay-UI-MEDICS").click()
  await ar.page.getByTestId("room-212").waitFor({ timeout: 30000 })
  await shot(ar.page, "t5-arabic-rooming")
  console.log("UI E2E PASSED " + steps.length + " steps")
} catch (e) {
  console.log("UI E2E FAILED", e.message)
  for (const [i, pg] of pages.entries()) await shot(pg, `fail-${i}`).catch(() => {})
  process.exitCode = 1
} finally {
  await browser.close()
}

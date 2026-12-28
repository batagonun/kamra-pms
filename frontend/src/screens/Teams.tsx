/** Teams and groups: the teams (training, sports, tours, camps, delegations,
 *  conferences), their contracts and contractual holidays, and each team's
 *  stay at this hotel: its trainees (one guest profile each), the rooming
 *  board (several trainees to a room, each arriving and leaving on their own
 *  date), and what the contract comes to with the nights a holiday exempts. */

import { useCallback, useEffect, useState } from "react"
import { Users } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { useT } from "../lib/i18n"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card"

const inputCls =
  "w-full rounded-lg border border-zinc-300 bg-white px-3 py-1.5 text-sm " +
  "focus:outline-2 focus:outline-offset-1 focus:outline-brand-600"
const cell = "border-b border-zinc-200 px-2 py-1.5 text-start align-top"

const TEAM_TYPES = [
  "Training team", "Sports team", "Tour group", "Camp", "Official delegation", "Conference",
  "Other contract group",
] as const
const BASES = ["Per person per night", "Per person per day", "Per room per night", "Lump sum"] as const
const SCOPES = ["Accommodation only", "Full package"] as const
const NIGHT_RULES = ["Night starting on the holiday", "Night ending on the holiday"] as const
const NO_SHOW_RULES = ["Not billed", "Billed as listed"] as const
const EARLY_FEES = ["None", "One Night", "All Nights"] as const
const DAY_RULES = [
  "Every day present, arrival and departure days both", "Every day present, arrival day only",
] as const
const LUMP_RULES = [
  "Fixed deduction per exempt night", "Fixed deduction per exempt person-night", "No deduction",
] as const
const HOLIDAY_KINDS = ["Weekly", "Official", "Team", "Exceptional"] as const

interface Stay {
  name: string
  property: string
  check_in_date: string
  check_out_date: string
  status: string
  group_contract: string | null
}
interface Team {
  name: string
  team_code: string
  team_name: string
  team_type: string
  status: "Active" | "Disabled"
  contract_party: string
  party_name: string
  affiliated_body: string | null
  category: string
  program: string | null
  leader_name: string | null
  leader_phone: string | null
  planned_members: number
  stays: Stay[]
}
interface Holiday {
  name: string
  kind: string
  team: string | null
  weekdays: string | null
  date_from: string
  date_to: string
  reason: string | null
  decision_ref: string
  status: string
}
interface Contract {
  name: string
  property: string
  contract_party: string
  category: string
  status: string
  valid_from: string
  valid_to: string
  pricing_basis: string
  exemption_scope: string | null
  night_rule: string | null
  lump_sum_amount: number
  decision_ref: string | null
  rates: { room_type: string | null; accommodation_rate: number; meal_rate: number }[]
  missing: string[]
  holidays: Holiday[]
}
interface Member {
  name: string
  full_name: string
  status: string
  arrival_date: string
  departure_date: string
}
interface RoomRow {
  reservation: string
  room: string
  room_number: string
  room_type: string
  status: string
  capacity: number
  members: Member[]
}
interface Board {
  rooms: RoomRow[]
  unroomed: Member[]
  free_rooms: { name: string; room_number: string; room_type: string }[]
  business_date?: string
}
interface Billing {
  pricing_basis: string
  exemption_scope: string
  members: number
  member_nights: number
  billed_member_nights: number
  exempt_member_nights: number
  room_nights: number
  exempt_room_nights: number
  reference_minor: number
  exempt_minor: number
  due_minor: number
  posted_minor: number
  net_posted_minor: number
  adjustments_minor: number
  late_exempt_minor: number
  late_exempt_nights: string[]
  exempt_dates: string[]
}
interface MealsDue {
  date: string
  teams: { group_booking: string; team_name: string; meal_plan: string | null; meals: string[];
           persons_listed: number; persons_in_house: number; billing: "Billed" | "Exempt"; unknown_split: boolean }[]
  totals: Record<"B" | "L" | "D", { billed: number; exempt: number }>
}
interface Lists {
  arriving: Member[]
  in_house: Member[]
  departing: Member[]
}

const money = (minor: number) =>
  (minor / 100).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 2 })

type Pending = { kind: "team-off" | "team-on"; team: string } | null

export default function Teams() {
  const { t } = useT()
  const property = getCurrentProperty()
  const [teams, setTeams] = useState<Team[]>([])
  const [contracts, setContracts] = useState<Contract[]>([])
  const [parties, setParties] = useState<{ name: string; company_name: string }[]>([])
  const [cats, setCats] = useState<{ code: string; category_name: string }[]>([])
  const [roomTypes, setRoomTypes] = useState<{ name: string; room_type_name: string }[]>([])
  const [stay, setStay] = useState<string | null>(null)
  const [board, setBoard] = useState<Board | null>(null)
  const [billing, setBilling] = useState<Billing | null>(null)
  const [lists, setLists] = useState<Lists | null>(null)
  const [meals, setMeals] = useState<MealsDue | null>(null)
  const [teamForm, setTeamForm] = useState<Record<string, string> | null>(null)
  const [contractForm, setContractForm] = useState<Record<string, string> | null>(null)
  const [holidayForm, setHolidayForm] = useState<Record<string, string> | null>(null)
  const [stayForm, setStayForm] = useState<Record<string, string> | null>(null)
  const [paste, setPaste] = useState("")
  const [pending, setPending] = useState<Pending>(null)
  const [reason, setReason] = useState("")
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    call<Team[]>("kamra.teams.teams").then(setTeams).catch((e) => setErr(serverError(e)))
    call<Contract[]>("kamra.teams.contracts", { property }).then(setContracts).catch(() => setContracts([]))
    if (property) call<MealsDue>("kamra.teams.meals_due", { property }).then(setMeals).catch(() => setMeals(null))
  }, [property])

  const loadStay = useCallback((name: string) => {
    call<Board>("kamra.teams.rooming", { group_booking: name }).then(setBoard).catch((e) => setErr(serverError(e)))
    call<Billing>("kamra.teams.contract_billing", { group_booking: name }).then(setBilling).catch(() => setBilling(null))
    call<Lists>("kamra.teams.team_lists", { group_booking: name }).then(setLists).catch(() => setLists(null))
  }, [])

  useEffect(() => {
    load()
    call<{ name: string; company_name: string }[]>("frappe.client.get_list", {
      doctype: "Corporate Account", fields: ["name", "company_name"], limit_page_length: 500,
    }).then(setParties).catch(() => setParties([]))
    call<{ code: string; category_name: string }[]>("frappe.client.get_list", {
      doctype: "Entitlement Category", filters: { kind: "Contract", status: "Approved" },
      fields: ["code", "category_name"], limit_page_length: 100,
    }).then(setCats).catch(() => setCats([]))
    if (property) {
      call<{ name: string; room_type_name: string }[]>("frappe.client.get_list", {
        doctype: "Room Type", filters: { property }, fields: ["name", "room_type_name"], limit_page_length: 200,
      }).then(setRoomTypes).catch(() => setRoomTypes([]))
    }
  }, [load, property])

  useEffect(() => {
    if (stay) loadStay(stay)
  }, [stay, loadStay])

  async function run(fn: () => Promise<unknown>, done: string | (() => string)) {
    setBusy(true)
    setErr(null)
    setNote(null)
    try {
      await fn()
      setNote(typeof done === "function" ? done() : done)
      load()
      if (stay) loadStay(stay)
    } catch (e) {
      setErr(serverError(e))
    } finally {
      setBusy(false)
    }
  }

  const setF = (set: typeof setTeamForm, k: string) => (e: { target: { value: string } }) =>
    set((f) => (f ? { ...f, [k]: e.target.value } : f))

  async function saveTeam() {
    if (!teamForm) return
    await run(async () => {
      await call("kamra.teams.save_team", { data: JSON.stringify({ ...teamForm, planned_members: Number(teamForm.planned_members || 0) }) })
      setTeamForm(null)
    }, t("Team saved."))
  }

  async function saveContract() {
    if (!contractForm) return
    const f = contractForm
    const payload = {
      property, contract_party: f.contract_party, category: f.category, valid_from: f.valid_from,
      valid_to: f.valid_to, decision_ref: f.decision_ref, pricing_basis: f.pricing_basis,
      day_rule: f.day_rule || null, exemption_scope: f.exemption_scope || null, night_rule: f.night_rule || null,
      lump_sum_amount: Number(f.lump_sum_amount || 0), lump_sum_holiday_rule: f.lump_sum_holiday_rule || null,
      lump_sum_deduction: Number(f.lump_sum_deduction || 0),
      no_show_rule: f.no_show_rule || null, early_departure_fee: f.early_departure_fee || "None",
      rates: f.pricing_basis === "Lump sum" ? [] : [{
        room_type: f.room_type || null, accommodation_rate: Number(f.accommodation_rate || 0),
        meal_rate: Number(f.meal_rate || 0),
      }],
    }
    await run(async () => {
      await call("kamra.teams.save_contract", { data: JSON.stringify(payload) })
      setContractForm(null)
    }, t("Contract prepared. A second person approves it."))
  }

  async function saveHoliday() {
    if (!holidayForm) return
    await run(async () => {
      await call("kamra.teams.save_holiday", { data: JSON.stringify(holidayForm) })
      setHolidayForm(null)
    }, t("Holiday added. A second person approves it."))
  }

  async function openStay() {
    if (!stayForm) return
    await run(async () => {
      const name = await call<string>("kamra.teams.open_team_stay", {
        team: stayForm.team, property, group_contract: stayForm.group_contract,
        check_in_date: stayForm.check_in_date, check_out_date: stayForm.check_out_date,
      })
      setStayForm(null)
      setStay(name)
    }, t("Stay opened."))
  }

  async function importRows() {
    if (!stay || !paste.trim()) return
    const team = teams.find((x) => x.stays.some((s) => s.name === stay))?.name
    const rows = paste.trim().split("\n").map((line) => {
      const [full_name, id_number, employee_no, arrival_date, departure_date] = line.split(/\t|,/).map((x) => x.trim())
      return { full_name, id_type: "National ID", id_number, employee_no, arrival_date: arrival_date || null,
        departure_date: departure_date || null }
    })
    let msg = ""
    await run(async () => {
      const out = await call<{ added: string[]; duplicates: unknown[]; missing: unknown[] }>(
        "kamra.teams.import_members", { team, group_booking: stay, rows: JSON.stringify(rows) })
      setPaste("")
      msg = t("{0} added, {1} duplicates, {2} with missing data.")
        .replace("{0}", String(out.added.length)).replace("{1}", String(out.duplicates.length))
        .replace("{2}", String(out.missing.length))
    }, () => msg)
  }

  async function sheet(file: File) {
    if (!stay) return
    const team = teams.find((x) => x.stays.some((s) => s.name === stay))?.name
    const buf = new Uint8Array(await file.arrayBuffer())
    let bin = ""
    buf.forEach((b) => (bin += String.fromCharCode(b)))
    let msg = ""
    await run(async () => {
      const out = await call<{ added: string[]; duplicates: unknown[]; missing: unknown[] }>(
        "kamra.teams.import_members_sheet", { team, group_booking: stay, content: btoa(bin) })
      msg = t("{0} added, {1} duplicates, {2} with missing data.")
        .replace("{0}", String(out.added.length)).replace("{1}", String(out.duplicates.length))
        .replace("{2}", String(out.missing.length))
    }, () => msg)
  }

  async function confirmPending() {
    if (!pending) return
    const p = pending
    await run(async () => {
      await call("kamra.teams.set_team_status", {
        team: p.team, status: p.kind === "team-off" ? "Disabled" : "Active", reason: reason.trim(),
      })
      setPending(null)
      setReason("")
    }, t("Done."))
  }

  // the hotel's business date, not the browser's calendar: the night audit decides the day
  const today = board?.business_date || new Date().toISOString().slice(0, 10)
  const stays = teams.flatMap((x) => x.stays.map((s) => ({ ...s, team: x })))
    .filter((s) => !property || s.property === property)
  const current = stays.find((s) => s.name === stay)

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-4 sm:p-6" data-testid="teams-screen">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-zinc-900">
            <Users className="size-5 text-zinc-500" aria-hidden />
            {t("Teams and groups")}
          </h1>
          <p className="mt-1 max-w-3xl text-sm text-zinc-600">
            {t("A team is priced by its contract. A contractual holiday keeps the room occupied and is not billed.")}
          </p>
        </div>
        <div className="flex gap-2">
          <Button onClick={() => setTeamForm({ team_type: "Training team", category: cats[0]?.code || "" })}
            data-testid="team-add">{t("New team")}</Button>
          <Button variant="outline" data-testid="contract-add" onClick={() => setContractForm({
            pricing_basis: "Per person per night", category: cats[0]?.code || "",
          })}>{t("New contract")}</Button>
        </div>
      </div>

      {err && <p className="rounded-lg border border-zinc-400 bg-zinc-100 p-2 text-sm" data-testid="teams-error">{err}</p>}
      {note && <p className="rounded-lg border border-zinc-300 bg-zinc-50 p-2 text-sm" data-testid="teams-note">{note}</p>}

      {teamForm && (
        <Card data-testid="team-form">
          <CardHeader><CardTitle>{teamForm.name ? t("Edit team") : t("New team")}</CardTitle></CardHeader>
          <CardContent className="grid gap-3 sm:grid-cols-3">
            {!teamForm.name && (
              <label className="text-sm">{t("Team code")}
                <input className={inputCls} data-testid="team-code" value={teamForm.team_code || ""} onChange={setF(setTeamForm, "team_code")} /></label>
            )}
            <label className="text-sm">{t("Team name")}
              <input className={inputCls} data-testid="team-name" value={teamForm.team_name || ""} onChange={setF(setTeamForm, "team_name")} /></label>
            <label className="text-sm">{t("Kind of team")}
              <select className={inputCls} data-testid="team-type" value={teamForm.team_type} onChange={setF(setTeamForm, "team_type")}>
                {TEAM_TYPES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
            <label className="text-sm">{t("Contracting party")}
              <select className={inputCls} data-testid="team-party" value={teamForm.contract_party || ""} onChange={setF(setTeamForm, "contract_party")}>
                <option value="">-</option>
                {parties.map((p) => <option key={p.name} value={p.name}>{p.company_name}</option>)}</select></label>
            <label className="text-sm">{t("Price category (contract)")}
              <select className={inputCls} data-testid="team-category" value={teamForm.category} onChange={setF(setTeamForm, "category")}>
                {cats.map((c) => <option key={c.code} value={c.code}>{c.code} · {c.category_name}</option>)}</select></label>
            <label className="text-sm">{t("Body the team belongs to")}
              <input className={inputCls} value={teamForm.affiliated_body || ""} onChange={setF(setTeamForm, "affiliated_body")} /></label>
            <label className="text-sm">{t("Programme or activity")}
              <input className={inputCls} data-testid="team-program" value={teamForm.program || ""} onChange={setF(setTeamForm, "program")} /></label>
            <label className="text-sm">{t("Leader")}
              <input className={inputCls} data-testid="team-leader" value={teamForm.leader_name || ""} onChange={setF(setTeamForm, "leader_name")} /></label>
            <label className="text-sm">{t("Leader's phone")}
              <input className={inputCls} value={teamForm.leader_phone || ""} onChange={setF(setTeamForm, "leader_phone")} /></label>
            <label className="text-sm">{t("Planned members")}
              <input className={inputCls} data-testid="team-planned" type="number" value={teamForm.planned_members || ""} onChange={setF(setTeamForm, "planned_members")} /></label>
            <div className="flex gap-2 sm:col-span-3">
              <Button onClick={saveTeam} disabled={busy} data-testid="team-save">{t("Save")}</Button>
              <Button variant="ghost" onClick={() => setTeamForm(null)}>{t("Cancel")}</Button>
            </div>
          </CardContent>
        </Card>
      )}

      {pending && (
        <Card data-testid="team-reason">
          <CardContent className="flex flex-wrap items-end gap-2 pt-4">
            <label className="flex-1 text-sm">{t("Reason")}
              <input className={inputCls} data-testid="team-reason-input" value={reason} onChange={(e) => setReason(e.target.value)} /></label>
            <Button onClick={confirmPending} disabled={busy || reason.trim().length < 3} data-testid="team-reason-confirm">{t("Confirm")}</Button>
            <Button variant="ghost" onClick={() => setPending(null)}>{t("Cancel")}</Button>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader><CardTitle>{t("Teams")}</CardTitle></CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full border-collapse text-sm" data-testid="teams-table">
            <thead className="bg-zinc-100"><tr>
              {[t("Code"), t("Team"), t("Kind"), t("Contracting party"), t("Category"), t("Planned"), t("Status"), ""].map((h, i) =>
                <th key={i} className={cell}>{h}</th>)}</tr></thead>
            <tbody>
              {teams.map((x) => (
                <tr key={x.name} data-testid={`team-row-${x.team_code}`}>
                  <td className={cell}>{x.team_code}</td>
                  <td className={cell}>{x.team_name}<div className="text-xs text-zinc-500">{x.program}</div></td>
                  <td className={cell}>{t(x.team_type)}</td>
                  <td className={cell}>{x.party_name}</td>
                  <td className={cell}>{x.category}</td>
                  <td className={cell}>{x.planned_members}</td>
                  <td className={cell} data-testid={`team-status-${x.team_code}`}>{t(x.status)}</td>
                  <td className={cell}>
                    <div className="flex flex-wrap gap-1">
                      {x.status === "Active" ? (
                        <>
                          <Button variant="outline" data-testid={`team-stay-${x.team_code}`}
                            onClick={() => setStayForm({ team: x.name })}>{t("New stay")}</Button>
                          <Button variant="ghost" data-testid={`team-off-${x.team_code}`}
                            onClick={() => setPending({ kind: "team-off", team: x.name })}>{t("Disable")}</Button>
                        </>
                      ) : (
                        <Button variant="ghost" data-testid={`team-on-${x.team_code}`}
                          onClick={() => setPending({ kind: "team-on", team: x.name })}>{t("Enable")}</Button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      {stayForm && (
        <Card data-testid="stay-form">
          <CardHeader><CardTitle>{t("New stay")}</CardTitle></CardHeader>
          <CardContent className="grid gap-3 sm:grid-cols-4">
            <label className="text-sm">{t("Contract")}
              <select className={inputCls} data-testid="stay-contract" value={stayForm.group_contract || ""} onChange={setF(setStayForm, "group_contract")}>
                <option value="">-</option>
                {contracts.filter((c) => c.status === "Approved").map((c) =>
                  <option key={c.name} value={c.name}>{c.name} · {t(c.pricing_basis)}</option>)}</select></label>
            <label className="text-sm">{t("Arrival")}
              <input type="date" className={inputCls} data-testid="stay-in" value={stayForm.check_in_date || ""} onChange={setF(setStayForm, "check_in_date")} /></label>
            <label className="text-sm">{t("Departure")}
              <input type="date" className={inputCls} data-testid="stay-out" value={stayForm.check_out_date || ""} onChange={setF(setStayForm, "check_out_date")} /></label>
            <div className="flex items-end gap-2">
              <Button onClick={openStay} disabled={busy} data-testid="stay-save">{t("Open the stay")}</Button>
              <Button variant="ghost" onClick={() => setStayForm(null)}>{t("Cancel")}</Button>
            </div>
          </CardContent>
        </Card>
      )}

      {contractForm && (
        <Card data-testid="contract-form">
          <CardHeader><CardTitle>{t("New contract")}</CardTitle></CardHeader>
          <CardContent className="grid gap-3 sm:grid-cols-3">
            <label className="text-sm">{t("Contracting party")}
              <select className={inputCls} data-testid="contract-party" value={contractForm.contract_party || ""} onChange={setF(setContractForm, "contract_party")}>
                <option value="">-</option>
                {parties.map((p) => <option key={p.name} value={p.name}>{p.company_name}</option>)}</select></label>
            <label className="text-sm">{t("Price category (contract)")}
              <select className={inputCls} data-testid="contract-category" value={contractForm.category} onChange={setF(setContractForm, "category")}>
                {cats.map((c) => <option key={c.code} value={c.code}>{c.code} · {c.category_name}</option>)}</select></label>
            <label className="text-sm">{t("Decision or contract reference")}
              <input className={inputCls} data-testid="contract-ref" value={contractForm.decision_ref || ""} onChange={setF(setContractForm, "decision_ref")} /></label>
            <label className="text-sm">{t("Valid from")}
              <input type="date" className={inputCls} data-testid="contract-from" value={contractForm.valid_from || ""} onChange={setF(setContractForm, "valid_from")} /></label>
            <label className="text-sm">{t("Valid to")}
              <input type="date" className={inputCls} data-testid="contract-to" value={contractForm.valid_to || ""} onChange={setF(setContractForm, "valid_to")} /></label>
            <label className="text-sm">{t("Pricing basis")}
              <select className={inputCls} data-testid="contract-basis" value={contractForm.pricing_basis} onChange={setF(setContractForm, "pricing_basis")}>
                {BASES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
            {contractForm.pricing_basis === "Lump sum" ? (
              <>
                <label className="text-sm">{t("Lump sum for the period")}
                  <input className={inputCls} type="number" value={contractForm.lump_sum_amount || ""} onChange={setF(setContractForm, "lump_sum_amount")} /></label>
                <label className="text-sm">{t("How holidays come off the lump sum")}
                  <select className={inputCls} value={contractForm.lump_sum_holiday_rule || ""} onChange={setF(setContractForm, "lump_sum_holiday_rule")}>
                    <option value="">{t("Not set yet")}</option>
                    {LUMP_RULES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
                <label className="text-sm">{t("Deduction per exempt night or person-night")}
                  <input className={inputCls} type="number" value={contractForm.lump_sum_deduction || ""} onChange={setF(setContractForm, "lump_sum_deduction")} /></label>
              </>
            ) : (
              <>
                <label className="text-sm">{t("Room type")}
                  <select className={inputCls} data-testid="contract-room-type" value={contractForm.room_type || ""} onChange={setF(setContractForm, "room_type")}>
                    <option value="">{t("Every room type")}</option>
                    {roomTypes.map((r) => <option key={r.name} value={r.name}>{r.room_type_name}</option>)}</select></label>
                <label className="text-sm">{t("Accommodation price")}
                  <input className={inputCls} type="number" data-testid="contract-acc" value={contractForm.accommodation_rate || ""} onChange={setF(setContractForm, "accommodation_rate")} /></label>
                <label className="text-sm">{t("Meals price")}
                  <input className={inputCls} type="number" data-testid="contract-meal" value={contractForm.meal_rate || ""} onChange={setF(setContractForm, "meal_rate")} /></label>
              </>
            )}
            {contractForm.pricing_basis === "Per person per day" && (
              <label className="text-sm">{t("Days counted (per day)")}
                <select className={inputCls} value={contractForm.day_rule || ""} onChange={setF(setContractForm, "day_rule")}>
                  <option value="">{t("Not set yet")}</option>
                  {DAY_RULES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
            )}
            <label className="text-sm">{t("What a holiday exempts")}
              <select className={inputCls} data-testid="contract-scope" value={contractForm.exemption_scope || ""} onChange={setF(setContractForm, "exemption_scope")}>
                <option value="">{t("Not set yet")}</option>
                {SCOPES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
            <label className="text-sm">{t("Which night a holiday exempts")}
              <select className={inputCls} data-testid="contract-night" value={contractForm.night_rule || ""} onChange={setF(setContractForm, "night_rule")}>
                <option value="">{t("Not set yet")}</option>
                {NIGHT_RULES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
            {contractForm.pricing_basis !== "Lump sum" && (
              <label className="text-sm">{t("A listed room or person that does not arrive")}
                <select className={inputCls} data-testid="contract-no-show" value={contractForm.no_show_rule || ""} onChange={setF(setContractForm, "no_show_rule")}>
                  <option value="">{t("Not set yet")}</option>
                  {NO_SHOW_RULES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
            )}
            <label className="text-sm">{t("Fee when a room leaves early")}
              <select className={inputCls} data-testid="contract-early" value={contractForm.early_departure_fee || "None"} onChange={setF(setContractForm, "early_departure_fee")}>
                {EARLY_FEES.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
            <div className="flex gap-2 sm:col-span-3">
              <Button onClick={saveContract} disabled={busy} data-testid="contract-save">{t("Save")}</Button>
              <Button variant="ghost" onClick={() => setContractForm(null)}>{t("Cancel")}</Button>
            </div>
          </CardContent>
        </Card>
      )}

      {meals && (
        <Card data-testid="meals-due">
          <CardHeader><CardTitle>{t("Team meals for the kitchen")} · {meals.date}</CardTitle></CardHeader>
          <CardContent className="space-y-2">
            <p className="text-xs text-zinc-600">{t("Counts only. Exempt meals are served and not billed.")}</p>
            <table className="w-full text-sm">
              <thead><tr>
                <th className={cell}>{t("Team")}</th><th className={cell}>{t("Meal plan")}</th>
                <th className={cell}>{t("Meals")}</th><th className={cell}>{t("Persons listed")}</th>
                <th className={cell}>{t("In house")}</th><th className={cell}>{t("Billing")}</th>
              </tr></thead>
              <tbody>
                {meals.teams.map((m) => (
                  <tr key={m.group_booking}>
                    <td className={cell}>{m.team_name}</td><td className={cell}>{m.meal_plan || "-"}</td>
                    <td className={cell}>{m.meals.map((x) => t(`meal ${x}`)).join("، ") || (m.unknown_split ? t("Not split") : "-")}</td>
                    <td className={cell}>{m.persons_listed}</td><td className={cell}>{m.persons_in_house}</td>
                    <td className={cell}>{t(m.billing)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="grid gap-2 sm:grid-cols-3" data-testid="meals-totals">
              {(["B", "L", "D"] as const).map((k) => (
                <div key={k} className="rounded-lg border border-zinc-300 p-2 text-sm">
                  <div className="font-semibold">{t(`meal ${k}`)}</div>
                  <div>{t("Billed")}: {meals.totals[k].billed} · {t("Exempt")}: {meals.totals[k].exempt}</div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader><CardTitle>{t("Contracts and contractual holidays")}</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          {contracts.map((c) => (
            <div key={c.name} className="rounded-lg border border-zinc-300 p-3" data-testid={`contract-${c.name}`}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-sm">
                  <span className="font-semibold">{c.name}</span> · {t(c.pricing_basis)} · {c.category} ·{" "}
                  <span data-testid={`contract-status-${c.name}`}>{t(c.status)}</span>
                  <div className="text-xs text-zinc-600">
                    {c.valid_from} → {c.valid_to} · {t("What a holiday exempts")}: {c.exemption_scope ? t(c.exemption_scope) : t("Not set yet")}
                    {" "}· {c.rates.map((r) => `${r.accommodation_rate} + ${r.meal_rate}`).join(" / ")}
                    {c.pricing_basis === "Lump sum" ? ` · ${c.lump_sum_amount}` : ""}
                  </div>
                  {c.missing.length > 0 && (
                    <div className="mt-1 text-xs" data-testid={`contract-missing-${c.name}`}>
                      {t("The contract does not say")}: {c.missing.join("؛ ")}
                    </div>
                  )}
                </div>
                <div className="flex gap-1">
                  {c.status === "Draft" && (
                    <Button variant="outline" data-testid={`contract-approve-${c.name}`}
                      onClick={() => run(() => call("kamra.teams.approve_contract", { name: c.name }), t("Contract approved."))}>
                      {t("Approve")}</Button>
                  )}
                  <Button variant="ghost" data-testid={`holiday-add-${c.name}`}
                    onClick={() => setHolidayForm({ group_contract: c.name, kind: "Weekly", weekdays: "Friday" })}>
                    {t("Add a holiday")}</Button>
                </div>
              </div>
              {c.holidays.length > 0 && (
                <table className="mt-2 w-full border-collapse text-xs">
                  <thead className="bg-zinc-100"><tr>
                    {[t("Kind"), t("Days"), t("From"), t("To"), t("Reason"), t("Decision"), t("Status"), ""].map((h, i) =>
                      <th key={i} className={cell}>{h}</th>)}</tr></thead>
                  <tbody>
                    {c.holidays.map((h) => (
                      <tr key={h.name} data-testid="holiday-row">
                        <td className={cell}>{t(h.kind)}</td>
                        <td className={cell}>{h.weekdays}</td>
                        <td className={cell}>{h.date_from}</td>
                        <td className={cell}>{h.date_to}</td>
                        <td className={cell}>{h.reason}</td>
                        <td className={cell}>{h.decision_ref}</td>
                        <td className={cell}>{t(h.status)}</td>
                        <td className={cell}>{h.status === "Draft" && (
                          <Button variant="ghost" data-testid={`holiday-approve-${h.name}`}
                            onClick={() => run(() => call("kamra.teams.approve_holiday", { name: h.name }), t("Holiday approved."))}>
                            {t("Approve")}</Button>)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          ))}
          {holidayForm && (
            <div className="grid gap-2 rounded-lg border border-zinc-400 p-3 sm:grid-cols-4" data-testid="holiday-form">
              <label className="text-sm">{t("Kind of holiday")}
                <select className={inputCls} data-testid="holiday-kind" value={holidayForm.kind} onChange={setF(setHolidayForm, "kind")}>
                  {HOLIDAY_KINDS.map((x) => <option key={x} value={x}>{t(x)}</option>)}</select></label>
              {holidayForm.kind === "Weekly" && (
                <label className="text-sm">{t("Weekdays (weekly)")}
                  <input className={inputCls} data-testid="holiday-days" value={holidayForm.weekdays || ""} onChange={setF(setHolidayForm, "weekdays")} /></label>
              )}
              {holidayForm.kind === "Team" && (
                <label className="text-sm">{t("Team")}
                  <select className={inputCls} value={holidayForm.team || ""} onChange={setF(setHolidayForm, "team")}>
                    <option value="">-</option>
                    {teams.map((x) => <option key={x.name} value={x.name}>{x.team_name}</option>)}</select></label>
              )}
              <label className="text-sm">{t("Exemption starts")}
                <input type="date" className={inputCls} data-testid="holiday-from" value={holidayForm.date_from || ""} onChange={setF(setHolidayForm, "date_from")} /></label>
              <label className="text-sm">{t("Exemption ends")}
                <input type="date" className={inputCls} data-testid="holiday-to" value={holidayForm.date_to || ""} onChange={setF(setHolidayForm, "date_to")} /></label>
              <label className="text-sm">{t("Reason")}
                <input className={inputCls} value={holidayForm.reason || ""} onChange={setF(setHolidayForm, "reason")} /></label>
              <label className="text-sm">{t("Approval decision")}
                <input className={inputCls} data-testid="holiday-ref" value={holidayForm.decision_ref || ""} onChange={setF(setHolidayForm, "decision_ref")} /></label>
              <div className="flex items-end gap-2">
                <Button onClick={saveHoliday} disabled={busy} data-testid="holiday-save">{t("Save")}</Button>
                <Button variant="ghost" onClick={() => setHolidayForm(null)}>{t("Cancel")}</Button>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>{t("Team stays at this hotel")}</CardTitle></CardHeader>
        <CardContent className="flex flex-wrap gap-2">
          {stays.map((s) => (
            <Button key={s.name} variant={s.name === stay ? "primary" : "outline"} data-testid={`stay-${s.team.team_code}`}
              onClick={() => setStay(s.name)}>
              {s.team.team_name} · {s.check_in_date} → {s.check_out_date}
            </Button>
          ))}
        </CardContent>
      </Card>

      {current && (
        <>
          {billing && (
            <Card data-testid="stay-billing">
              <CardHeader><CardTitle>{t("What the contract comes to")} · {current.team.team_name}</CardTitle></CardHeader>
              <CardContent>
                <div className="grid gap-2 sm:grid-cols-4">
                  {[
                    [t("Trainees"), billing.members],
                    [t("Person-nights"), billing.member_nights],
                    [t("Billed person-nights"), billing.billed_member_nights],
                    [t("Exempt person-nights"), billing.exempt_member_nights],
                    [t("Room nights"), billing.room_nights],
                    [t("Exempt room nights (still occupied)"), billing.exempt_room_nights],
                    [t("Contract value before exemptions"), money(billing.reference_minor)],
                    [t("Exempt value"), money(billing.exempt_minor)],
                    [t("Due"), money(billing.due_minor)],
                    [t("On the bill so far"), money(billing.posted_minor)],
                    [t("Approved settlements"), money(billing.adjustments_minor)],
                    [t("Billed before a holiday was approved, not settled yet"), money(billing.late_exempt_minor)],
                  ].map(([k, v]) => (
                    <div key={String(k)} className="rounded-lg border border-zinc-300 p-2">
                      <div className="text-xs text-zinc-600">{k}</div>
                      <div className="text-lg font-semibold" data-testid={`billing-${String(k)}`}>{v}</div>
                    </div>
                  ))}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <Button variant="outline" disabled={busy || billing.due_minor === billing.posted_minor}
                    data-testid="billing-post-balance"
                    onClick={() => run(() => call("kamra.teams.post_contract_balance", { group_booking: stay }),
                      t("The contract balance is on the team's bill."))}>
                    {t("Post the contract balance")}</Button>
                  <span className="text-xs text-zinc-600">
                    {t("For a lump sum or a per-day price: what the room nights did not post, once.")}</span>
                  {billing.late_exempt_minor > 0 && (
                    <Button variant="outline" disabled={busy} data-testid="billing-request-settlement"
                      onClick={() => run(() => call("kamra.teams.request_contract_adjustment", {
                        group_booking: stay,
                        reason: t("Holiday approved after the nights were billed") + ": " + billing.late_exempt_nights.join("، "),
                      }), t("The settlement waits for an approver other than you."))}>
                      {t("Ask for the settlement")}</Button>
                  )}
                </div>
                <p className="mt-2 text-xs text-zinc-600" data-testid="billing-exempt-dates">
                  {t("Exempt nights")}: {billing.exempt_dates.join("، ") || "-"}
                </p>
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader><CardTitle>{t("Trainees")}</CardTitle></CardHeader>
            <CardContent className="space-y-2">
              <p className="text-xs text-zinc-600">{t("One trainee a line: full name, ID number, employee number, arrival, departure.")}</p>
              <textarea className={inputCls + " h-24 font-mono"} data-testid="members-paste" value={paste} onChange={(e) => setPaste(e.target.value)} />
              <div className="flex flex-wrap items-center gap-2">
                <Button onClick={importRows} disabled={busy || !paste.trim()} data-testid="members-import">{t("Add the trainees")}</Button>
                <Button variant="ghost" data-testid="members-template" onClick={async () => {
                  try {
                    const f = await call<{ filename: string; content: string }>("kamra.teams.member_template")
                    const a = document.createElement("a")
                    a.href = "data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64," + f.content
                    a.download = f.filename
                    a.click()
                  } catch (e) {
                    setErr(serverError(e))
                  }
                }}>{t("Download the sheet")}</Button>
                <label className="text-sm">{t("Or import the sheet")}
                  <input type="file" accept=".xlsx" className="ms-2 text-sm" onChange={(e) => e.target.files?.[0] && sheet(e.target.files[0])} /></label>
              </div>
            </CardContent>
          </Card>

          {board && (
            <Card data-testid="rooming-board">
              <CardHeader><CardTitle>{t("Rooming")}</CardTitle></CardHeader>
              <CardContent className="space-y-3">
                {board.unroomed.length > 0 && (
                  <div className="rounded-lg border border-zinc-300 bg-zinc-50 p-2">
                    <div className="mb-1 text-sm font-semibold">{t("Without a room")}</div>
                    {board.unroomed.map((m) => (
                      <div key={m.name} className="flex flex-wrap items-center gap-2 py-0.5 text-sm" data-testid="unroomed-member">
                        <span className="min-w-48">{m.full_name}</span>
                        <span className="text-xs text-zinc-600">{m.arrival_date} → {m.departure_date}</span>
                        <select className="rounded border border-zinc-300 px-1 text-sm" data-testid={`assign-${m.name}`}
                          defaultValue="" onChange={(e) => e.target.value && run(() => call("kamra.teams.assign_room",
                            { member: m.name, room: e.target.value }), t("Room given."))}>
                          <option value="">{t("Put in room")}</option>
                          {[...board.rooms.map((r) => ({ name: r.room, room_number: r.room_number })), ...board.free_rooms]
                            .map((r) => <option key={r.name} value={r.name}>{r.room_number}</option>)}
                        </select>
                      </div>
                    ))}
                  </div>
                )}
                <div className="grid gap-2 sm:grid-cols-3">
                  {board.rooms.map((r) => (
                    <div key={r.reservation} className="rounded-lg border border-zinc-400 p-2" data-testid={`room-${r.room_number}`}>
                      <div className="flex justify-between text-sm font-semibold">
                        <span>{t("Room")} {r.room_number}</span>
                        <span className="text-xs font-normal">{r.members.length}/{r.capacity} · {t(r.status)}</span>
                      </div>
                      {r.members.map((m) => (
                        <div key={m.name} className="mt-1 flex flex-wrap items-center gap-1 text-sm" data-testid="room-member">
                          <span className="flex-1">{m.full_name}</span>
                          <span className="text-xs text-zinc-600">{t(m.status)}</span>
                          {m.status === "Expected" && m.arrival_date <= today && (
                            <Button variant="ghost" data-testid={`arrive-${m.name}`}
                              onClick={() => run(() => call("kamra.teams.check_in_member", { member: m.name }), t("Arrived."))}>
                              {t("Arrives")}</Button>)}
                          {m.status === "In House" && (
                            <Button variant="ghost" data-testid={`leave-${m.name}`}
                              onClick={() => run(() => call("kamra.teams.check_out_member", { member: m.name }), t("Left."))}>
                              {t("Leaves")}</Button>)}
                          <select className="rounded border border-zinc-300 px-1 text-xs" defaultValue=""
                            onChange={(e) => e.target.value && run(() => call("kamra.teams.move_member",
                              { member: m.name, room: e.target.value }), t("Moved."))}>
                            <option value="">{t("Move to")}</option>
                            {[...board.rooms.map((x) => ({ name: x.room, room_number: x.room_number })), ...board.free_rooms]
                              .filter((x) => x.name !== r.room)
                              .map((x) => <option key={x.name} value={x.name}>{x.room_number}</option>)}
                          </select>
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
                {lists && (
                  <p className="text-xs text-zinc-600" data-testid="stay-lists">
                    {t("Today")}: {t("arriving")} {lists.arriving.length} · {t("in house")} {lists.in_house.length} ·{" "}
                    {t("leaving")} {lists.departing.length}
                  </p>
                )}
              </CardContent>
            </Card>
          )}
        </>
      )}
    </div>
  )
}

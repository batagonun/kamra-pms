/*  Housekeeping reports over a date range, from kamra.hk_reports:
    productivity (credits against quota, area minutes against standard,
    inspections), coverage (sections with and without someone, day by
    day) and deep cleaning (each room's last deep clean, overdue first). */

import { useCallback, useEffect, useState } from "react"
import { Link } from "react-router-dom"
import { ArrowLeft, Printer, RefreshCw } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { cn } from "../lib/utils"
import { useT } from "../lib/i18n"

type Tab = "productivity" | "coverage" | "deep"
type Num = number | null

interface ProdRow {
  staff: string; full_name: string; grade: string | null; days: number; room_days: number
  rooms_cleaned: number; checkout: number; stayover: number; deep: number
  planned_credits: number; done_credits: number; quota_credits: number; quota_pct: Num; plan_pct: Num
  area_tasks: number; area_done: number; area_not_done: number; standard_minutes: number; actual_minutes: number
  time_pct: Num; inspected: number; passed: number; pass_rate: Num
}
interface Prod { rows: ProdRow[]; totals: Record<string, Num> }
interface CovDay {
  work_date: string; sections: number; covered: number; coverage_pct: Num; uncovered: string[]; staff: number
  changes: number; printed: number; entered: number; cleans_done: number; area_tasks: number; area_done: number
}
interface Cov { days: CovDay[]; totals: Record<string, Num> }
interface DeepRoom {
  room: string; room_number: string; room_type: string | null; section_code: string | null
  last_deep_clean: string | null; days_since: Num; done_in_range: number; overdue: boolean; due_in: Num
}
interface DeepArea { work_date: string; area_name: string; task_name: string; status: string; standard_minutes: number; actual_minutes: number; condition: string | null }
interface Deep { cycle_days: number; rooms: DeepRoom[]; area_tasks: DeepArea[]; totals: Record<string, number> }

const cell = "border border-black px-2 py-1"
const num = cn(cell, "text-center tabular-nums")
const head = "border border-black bg-zinc-200 px-2 py-1 text-xs font-semibold print:bg-zinc-200"
const pct = (v: Num) => (v == null ? "—" : `${v}%`)
const iso = (d: Date) => d.toISOString().slice(0, 10)

export default function HkReports() {
  const { t } = useT()
  const [tab, setTab] = useState<Tab>("productivity")
  const [to, setTo] = useState(() => iso(new Date()))
  const [from, setFrom] = useState(() => iso(new Date(Date.now() - 6 * 864e5)))
  const [prod, setProd] = useState<Prod | null>(null)
  const [cov, setCov] = useState<Cov | null>(null)
  const [deep, setDeep] = useState<Deep | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    const args = { property: getCurrentProperty(), from_date: from, to_date: to }
    const fn = { productivity: "productivity", coverage: "coverage", deep: "deep_cleaning" }[tab]
    call<Prod & Cov & Deep>(`kamra.hk_reports.${fn}`, args)
      .then((x) => {
        setError(null)
        if (tab === "productivity") setProd(x)
        else if (tab === "coverage") setCov(x)
        else setDeep(x)
      })
      .catch((e) => setError(serverError(e)))
  }, [tab, from, to])
  useEffect(load, [load])

  const tabs: [Tab, string][] = [["productivity", t("Productivity")], ["coverage", t("Coverage")], ["deep", t("Deep cleaning")]]

  return (
    <div className="space-y-4 p-4 md:p-6 print:p-0">
      <div className="flex flex-wrap items-center gap-2 print:hidden">
        <Link to="/hk-daily" className="inline-flex items-center gap-1 text-sm text-zinc-500 hover:text-zinc-800">
          <ArrowLeft className="size-4 rtl:rotate-180" aria-hidden />{t("Daily assignment")}
        </Link>
        <div className="ms-auto flex flex-wrap items-center gap-2">
          <label className="text-sm">{t("From")}</label>
          <input type="date" value={from} onChange={(e) => e.target.value && setFrom(e.target.value)}
            className="rounded border border-zinc-300 px-2 py-1 text-sm" />
          <label className="text-sm">{t("To")}</label>
          <input type="date" value={to} onChange={(e) => e.target.value && setTo(e.target.value)}
            className="rounded border border-zinc-300 px-2 py-1 text-sm" />
          <Button variant="outline" onClick={load}><RefreshCw className="size-4" />{t("Refresh")}</Button>
          <Button variant="outline" onClick={() => window.print()}><Printer className="size-4" />{t("Print")}</Button>
        </div>
      </div>
      <div>
        <h1 className="text-xl font-semibold">{t("Housekeeping reports")}</h1>
        <p className="text-sm text-zinc-500">
          {t("From {a} to {b}", { a: from, b: to })} · {t("Rooms are measured in credits, public areas in minutes.")}
        </p>
      </div>
      <div className="flex gap-0 print:hidden" role="tablist">
        {tabs.map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            className={cn("border border-black px-3 py-1 text-sm -ms-px first:ms-0", tab === k ? "bg-zinc-200 font-semibold" : "bg-white")}>
            {l}
          </button>
        ))}
      </div>
      {error && <p className="border border-black bg-zinc-100 p-2 text-sm">{error}</p>}
      {tab === "productivity" && prod && <Productivity d={prod} />}
      {tab === "coverage" && cov && <Coverage d={cov} />}
      {tab === "deep" && deep && <DeepCleaning d={deep} />}
    </div>
  )
}

function Totals({ cards }: { cards: [string, string | number][] }) {
  return (
    <table className="border-collapse text-sm">
      <thead><tr>{cards.map(([l]) => <th key={l} className={head}>{l}</th>)}</tr></thead>
      <tbody><tr>{cards.map(([l, v]) => <td key={l} className={cn(num, "font-semibold")}>{v}</td>)}</tr></tbody>
    </table>
  )
}

function Productivity({ d }: { d: Prod }) {
  const { t } = useT()
  const s = d.totals
  return (
    <div className="space-y-4">
      <Totals cards={[
        [t("Rooms cleaned"), s.rooms_cleaned ?? 0], [t("Credits done"), s.done_credits ?? 0],
        [t("Of quota"), pct(s.quota_pct)], [t("Area tasks done"), `${s.area_done ?? 0} / ${s.area_tasks ?? 0}`],
        [t("Actual against standard time"), pct(s.time_pct)], [t("Inspection pass rate"), pct(s.pass_rate)],
      ]} />
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr>
              <th rowSpan={2} className={head}>{t("Attendant")}</th>
              <th rowSpan={2} className={head}>{t("Grade")}</th>
              <th rowSpan={2} className={head}>{t("Days")}</th>
              <th colSpan={7} className={head}>{t("Rooms (credits)")}</th>
              <th colSpan={4} className={head}>{t("Public areas (minutes)")}</th>
              <th colSpan={2} className={head}>{t("Inspections")}</th>
            </tr>
            <tr>
              <th className={head}>{t("Rooms")}</th><th className={head}>{t("Checkout")}</th>
              <th className={head}>{t("Stayover")}</th><th className={head}>{t("Deep clean")}</th>
              <th className={head}>{t("Done / planned")}</th><th className={head}>{t("Quota")}</th>
              <th className={head}>{t("Of quota")}</th>
              <th className={head}>{t("Done / due")}</th><th className={head}>{t("Std min")}</th>
              <th className={head}>{t("Actual min")}</th><th className={head}>{t("Actual / std")}</th>
              <th className={head}>{t("Inspected")}</th><th className={head}>{t("Passed")}</th>
            </tr>
          </thead>
          <tbody>
            {d.rows.length === 0 && (
              <tr><td colSpan={16} className={cn(cell, "py-6 text-center text-zinc-500")}>{t("No housekeeping work in these dates.")}</td></tr>
            )}
            {d.rows.map((r) => (
              <tr key={r.staff} className={cn(r.quota_pct != null && r.quota_pct < 80 && "bg-zinc-100")}>
                <td className={cn(cell, "font-semibold")}><bdi>{r.full_name}</bdi></td>
                <td className={cell}>{r.grade ?? "—"}</td>
                <td className={num}>{r.days}</td>
                <td className={num}>{r.rooms_cleaned || ""}</td>
                <td className={num}>{r.checkout || ""}</td>
                <td className={num}>{r.stayover || ""}</td>
                <td className={num}>{r.deep || ""}</td>
                <td className={num}>{r.room_days ? `${r.done_credits} / ${r.planned_credits}` : ""}</td>
                <td className={num}>{r.quota_credits || ""}</td>
                <td className={cn(num, "font-semibold")}>{r.room_days ? pct(r.quota_pct) : ""}</td>
                <td className={num}>{r.area_tasks ? `${r.area_done} / ${r.area_tasks}` : ""}</td>
                <td className={num}>{r.standard_minutes || ""}</td>
                <td className={num}>{r.actual_minutes || ""}</td>
                <td className={cn(num, "font-semibold")}>{r.standard_minutes ? pct(r.time_pct) : ""}</td>
                <td className={num}>{r.inspected || ""}</td>
                <td className={num}>{r.inspected ? pct(r.pass_rate) : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-zinc-500">{t("Shaded rows finished under 80% of their credit quota. Over 100% actual against standard time means the areas took longer than planned.")}</p>
    </div>
  )
}

function Coverage({ d }: { d: Cov }) {
  const { t } = useT()
  const s = d.totals
  return (
    <div className="space-y-4">
      <Totals cards={[
        [t("Days"), s.days ?? 0], [t("Average coverage"), pct(s.coverage_pct)],
        [t("Days with gaps"), s.days_with_gaps ?? 0], [t("Average people on duty"), s.avg_staff ?? 0],
        [t("Changes to the plan"), s.changes ?? 0], [t("Rooms cleaned"), s.cleans_done ?? 0],
      ]} />
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr>
              <th className={head}>{t("Date")}</th><th className={head}>{t("Sections")}</th>
              <th className={head}>{t("Covered")}</th><th className={head}>{t("Coverage")}</th>
              <th className={head}>{t("Not covered")}</th><th className={head}>{t("On duty")}</th>
              <th className={head}>{t("Changes")}</th><th className={head}>{t("Sheets printed")}</th>
              <th className={head}>{t("Sheets entered")}</th><th className={head}>{t("Rooms cleaned")}</th>
              <th className={head}>{t("Area tasks done")}</th>
            </tr>
          </thead>
          <tbody>
            {d.days.map((x) => (
              <tr key={x.work_date} className={cn(x.uncovered.length > 0 && "bg-zinc-100")}>
                <td className={cn(cell, "tabular-nums")} dir="ltr">{x.work_date}</td>
                <td className={num}>{x.sections}</td>
                <td className={num}>{x.covered}</td>
                <td className={cn(num, "font-semibold")}>{pct(x.coverage_pct)}</td>
                <td className={cell}><bdi>{x.uncovered.join("، ") || "—"}</bdi></td>
                <td className={num}>{x.staff}</td>
                <td className={num}>{x.changes || ""}</td>
                <td className={num}>{x.printed || ""}</td>
                <td className={num}>{x.entered || ""}</td>
                <td className={num}>{x.cleans_done || ""}</td>
                <td className={num}>{x.area_tasks ? `${x.area_done} / ${x.area_tasks}` : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function DeepCleaning({ d }: { d: Deep }) {
  const { t } = useT()
  const s = d.totals
  return (
    <div className="space-y-4">
      <Totals cards={[
        [t("Rooms"), s.rooms], [t("Overdue"), s.overdue], [t("Never deep cleaned"), s.never],
        [t("Deep cleans in these dates"), s.done_in_range], [t("Cycle (days)"), d.cycle_days],
        [t("Area deep cleans done"), `${s.area_done} / ${s.area_tasks}`],
      ]} />
      <h2 className="text-base font-semibold">{t("Rooms")}</h2>
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr>
              <th className={head}>{t("Room")}</th><th className={head}>{t("Type")}</th>
              <th className={head}>{t("Section")}</th><th className={head}>{t("Last deep clean")}</th>
              <th className={head}>{t("Days since")}</th><th className={head}>{t("Due in (days)")}</th>
              <th className={head}>{t("In these dates")}</th><th className={head}>{t("Status")}</th>
            </tr>
          </thead>
          <tbody>
            {d.rooms.map((r) => (
              <tr key={r.room} className={cn(r.overdue && "bg-zinc-200 font-semibold")}>
                <td className={cell}><bdi>{r.room_number}</bdi></td>
                <td className={cell}><bdi>{r.room_type ?? ""}</bdi></td>
                <td className={cell}><bdi>{r.section_code ?? "—"}</bdi></td>
                <td className={cn(cell, "tabular-nums")} dir="ltr">{r.last_deep_clean ?? "—"}</td>
                <td className={num}>{r.days_since ?? "—"}</td>
                <td className={num}>{r.due_in != null && r.due_in >= 0 ? r.due_in : ""}</td>
                <td className={num}>{r.done_in_range || ""}</td>
                <td className={cell}>{r.last_deep_clean == null ? t("Never deep cleaned") : r.overdue ? t("Overdue") : t("On cycle")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h2 className="text-base font-semibold">{t("Public areas")}</h2>
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr>
            <th className={head}>{t("Date")}</th><th className={head}>{t("Area")}</th><th className={head}>{t("Task")}</th>
            <th className={head}>{t("Status")}</th><th className={head}>{t("Std min")}</th>
            <th className={head}>{t("Actual min")}</th><th className={head}>{t("Area condition")}</th>
          </tr>
        </thead>
        <tbody>
          {d.area_tasks.length === 0 && (
            <tr><td colSpan={7} className={cn(cell, "py-4 text-center text-zinc-500")}>{t("No deep-clean area tasks in these dates.")}</td></tr>
          )}
          {d.area_tasks.map((a, i) => (
            <tr key={i} className={cn(a.status === "Not done" && "bg-zinc-200 font-semibold")}>
              <td className={cn(cell, "tabular-nums")} dir="ltr">{a.work_date}</td>
              <td className={cell}><bdi>{a.area_name}</bdi></td>
              <td className={cell}>{a.task_name}</td>
              <td className={cell}>{t(a.status)}</td>
              <td className={num}>{a.standard_minutes || ""}</td>
              <td className={num}>{a.actual_minutes || ""}</td>
              <td className={cell}>{a.condition ? t(a.condition) : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

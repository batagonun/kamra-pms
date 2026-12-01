/*  Area tasks of a day: every public area and outlet with what is due
    there today and what is done, from kamra.hk_areas.area_board. The
    supervisor can make the day's tasks by hand if the morning job is off. */

import { useCallback, useEffect, useState } from "react"
import { Link } from "react-router-dom"
import { ArrowLeft, CalendarCog, ListPlus, RefreshCw } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { cn } from "../lib/utils"
import { useT } from "../lib/i18n"
import { useAuth } from "../lib/auth"

const MAKE_ROLES = ["Executive Housekeeper", "Housekeeping Supervisor", "Hotel Admin", "System Manager", "Administrator"]

interface Task {
  name: string
  task_name: string
  frequency: string
  shift_name: string | null
  standard_minutes: number
  deep_clean: number
  staff_name: string | null
  status: string
  actual_minutes: number
  condition: string | null
  service_ticket: string | null
  area_sheet: string | null
}
interface Board {
  work_date: string
  areas: { area: string; area_name: string; section_code: string | null; tasks: Task[] }[]
  totals: Record<string, number>
}

const cell = "border border-black px-2 py-1"
const head = "border border-black bg-zinc-200 px-2 py-1 text-xs font-semibold"

export default function HkAreaTasks() {
  const { t } = useT()
  const { roles } = useAuth()
  const canMake = (roles ?? []).some((r: string) => MAKE_ROLES.includes(r))
  const [day, setDay] = useState(() => new Date().toISOString().slice(0, 10))
  const [b, setB] = useState<Board | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const load = useCallback(() => {
    call<Board>("kamra.hk_areas.area_board", { property: getCurrentProperty(), work_date: day })
      .then((x) => { setB(x); setError(null) })
      .catch((e) => setError(serverError(e)))
  }, [day])
  useEffect(load, [load])

  const tot = b?.totals ?? {}
  const cards: [string, string | number][] = [
    [t("Tasks"), tot.tasks ?? 0], [t("Done"), tot.done ?? 0], [t("Not done"), tot.not_done ?? 0],
    [t("Open"), tot.open ?? 0], [t("Standard time"), `${tot.planned_minutes ?? 0} ${t("min")}`],
    [t("Actual time"), `${tot.actual_minutes ?? 0} ${t("min")}`],
  ]

  return (
    <div className="space-y-4 p-4 md:p-6">
      <div className="flex flex-wrap items-center gap-2">
        <Link to="/hk-daily" className="inline-flex items-center gap-1 text-sm text-zinc-500 hover:text-zinc-800">
          <ArrowLeft className="size-4 rtl:rotate-180" aria-hidden />{t("Daily assignment")}
        </Link>
        <div className="ms-auto flex flex-wrap items-center gap-2">
          <input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)}
            className="rounded border border-zinc-300 px-2 py-1 text-sm" />
          <Button variant="outline" onClick={load}><RefreshCw className="size-4" />{t("Refresh")}</Button>
          <Link to="/hk-area-schedules"><Button variant="outline"><CalendarCog className="size-4" />{t("Area cleaning schedules")}</Button></Link>
          {canMake && (
            <Button variant="outline" onClick={() =>
              call<{ tasks: string[]; skipped: number }>("kamra.hk_areas.generate_area_tasks", { property: getCurrentProperty(), work_date: day })
                .then((r) => { setNotice(t("Area tasks: {c} made, {s} already there.", { c: String(r.tasks.length), s: String(r.skipped) })); load() })
                .catch((e) => setError(serverError(e)))}>
              <ListPlus className="size-4" />{t("Make the day's area tasks")}
            </Button>
          )}
        </div>
      </div>
      <div>
        <h1 className="text-xl font-semibold">{t("Public area tasks")}</h1>
        <p className="text-sm text-zinc-500">{t("What is due in each public area and outlet today, from its cleaning schedule, and what the area sheets say was done.")}</p>
      </div>
      {error && <p className="border border-black bg-zinc-100 p-2 text-sm">{error}</p>}
      {notice && <p className="border border-zinc-400 bg-zinc-50 p-2 text-sm">{notice}</p>}
      <table className="border-collapse text-sm">
        <thead><tr>{cards.map(([l]) => <th key={l} className={head}>{l}</th>)}</tr></thead>
        <tbody><tr>{cards.map(([l, v]) => <td key={l} className={cn(cell, "text-center font-semibold tabular-nums")}>{v}</td>)}</tr></tbody>
      </table>
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr>
            <th className={head}>{t("Area")}</th>
            <th className={head}>{t("Section")}</th>
            <th className={head}>{t("Task")}</th>
            <th className={head}>{t("Frequency")}</th>
            <th className={head}>{t("Shift")}</th>
            <th className={head}>{t("Attendant")}</th>
            <th className={head}>{t("Std min")}</th>
            <th className={head}>{t("Status")}</th>
            <th className={head}>{t("Actual min")}</th>
            <th className={head}>{t("Area condition")}</th>
          </tr>
        </thead>
        <tbody>
          {b && b.areas.length === 0 && (
            <tr><td colSpan={10} className={cn(cell, "py-6 text-center text-zinc-500")}>
              {t("No area tasks for this day. Add each area's cleaning schedule, then make the day's tasks.")}
            </td></tr>
          )}
          {b?.areas.map((a) => a.tasks.map((x, i) => (
            <tr key={x.name} className={cn(x.status === "Not done" && "bg-zinc-200 font-semibold")}>
              {i === 0 && <td rowSpan={a.tasks.length} className={cn(cell, "align-top font-semibold")}><bdi>{a.area_name}</bdi></td>}
              {i === 0 && <td rowSpan={a.tasks.length} className={cn(cell, "align-top text-center")}><bdi>{a.section_code ?? "—"}</bdi></td>}
              <td className={cell}>{x.task_name}{x.deep_clean ? <span className="ms-1 border border-black px-1 text-[10px]">{t("Deep clean")}</span> : null}</td>
              <td className={cell}>{t(x.frequency)}</td>
              <td className={cell}>{x.shift_name ?? "—"}</td>
              <td className={cell}>{x.staff_name ?? "—"}</td>
              <td className={cn(cell, "text-center tabular-nums")}>{x.standard_minutes || ""}</td>
              <td className={cell}>
                {x.area_sheet ? <Link className="underline" to={`/hk-area-sheet/${x.area_sheet}`}>{t(x.status)}</Link> : t(x.status)}
              </td>
              <td className={cn(cell, "text-center tabular-nums")}>{x.actual_minutes || ""}</td>
              <td className={cell}>{x.condition ? t(x.condition) : ""}{x.service_ticket ? <span dir="ltr"> · {x.service_ticket}</span> : ""}</td>
            </tr>
          )))}
        </tbody>
      </table>
    </div>
  )
}

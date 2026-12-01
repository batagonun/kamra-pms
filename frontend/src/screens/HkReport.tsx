/*  The Housekeeper's Report: every room of a day's section sheets against
    the front office, discrepancies first (Skip / Sleeper / Sleep-out),
    with the totals the front office and the night audit compare.
    Data from kamra.hk_sheet.housekeeper_report. */

import { useCallback, useEffect, useState } from "react"
import { Link } from "react-router-dom"
import { ArrowLeft, Printer, RefreshCw } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { cn } from "../lib/utils"
import { useT } from "../lib/i18n"

interface Row {
  room: string
  room_number: string
  section_code: string
  staff_name: string | null
  morning_code: string
  fo_occupancy: string
  movement: string | null
  observed_occupancy: string | null
  evening_status: string | null
  dnd: number
  service_refused: number
  discrepancy: string | null
  notes: string | null
  sheet: string
  sheet_status: string
}
interface Report {
  work_date: string
  rows: Row[]
  totals: Record<string, number>
  sheets: { name: string; section_code: string; staff_name: string | null; status: string; version: number }[]
  pending: string[]
}

const cell = "border border-black px-2 py-1"
const head = "border border-black bg-zinc-200 px-2 py-1 text-xs font-semibold"

export default function HkReport() {
  const { t } = useT()
  const [day, setDay] = useState(() => new Date().toISOString().slice(0, 10))
  const [r, setR] = useState<Report | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(() => {
    call<Report>("kamra.hk_sheet.housekeeper_report", { property: getCurrentProperty(), work_date: day })
      .then((x) => { setR(x); setError(null) })
      .catch((e) => setError(serverError(e)))
  }, [day])
  useEffect(load, [load])

  const totals: [string, string][] = [
    ["VC", "VC"], ["VD", "VD"], ["OC", "OC"], ["OD", "OD"], ["OOO", "OOO"],
    ["DND", "DND"], ["refused", t("Service refused")],
    ["Skip", t("Skip (discrepancy)")], ["Sleeper", t("Sleeper (discrepancy)")], ["Sleep-out", t("Sleep-out (discrepancy)")],
  ]

  return (
    <div className="space-y-4 p-4 md:p-6 print:p-0">
      <div className="flex flex-wrap items-center gap-2 print:hidden">
        <Link to="/hk-daily" className="inline-flex items-center gap-1 text-sm text-zinc-500 hover:text-zinc-800">
          <ArrowLeft className="size-4 rtl:rotate-180" aria-hidden />{t("Daily assignment")}
        </Link>
        <div className="ms-auto flex flex-wrap items-center gap-2">
          <input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)}
            className="rounded border border-zinc-300 px-2 py-1 text-sm" />
          <Button variant="outline" onClick={load}><RefreshCw className="size-4" />{t("Refresh")}</Button>
          <Button variant="outline" onClick={() => window.print()}><Printer className="size-4" />{t("Print")}</Button>
        </div>
      </div>
      <div>
        <h1 className="text-xl font-semibold">{t("Housekeeper's report")}</h1>
        <p className="text-sm text-zinc-500 print:hidden">
          {t("What the section sheets found, room by room, against the front office. Discrepancies come first.")}
        </p>
        <p className="text-sm" dir="ltr">{day}</p>
      </div>
      {error && <p className="border border-black bg-zinc-100 p-2 text-sm">{error}</p>}
      {r && (
        <>
          {r.pending.length > 0 && (
            <p className="border border-zinc-500 bg-zinc-100 p-2 text-sm">
              {t("Sheets not entered yet: {s}", { s: "" })}
              {r.pending.map((s, i) => <span key={s}>{i ? "، " : ""}<bdi>{s}</bdi></span>)}
            </p>
          )}
          <table className="border-collapse text-sm">
            <thead><tr>{totals.map(([k, l]) => <th key={k} className={head}>{l}</th>)}</tr></thead>
            <tbody><tr>{totals.map(([k]) => <td key={k} className={cn(cell, "text-center tabular-nums font-semibold")}>{r.totals[k] ?? 0}</td>)}</tr></tbody>
          </table>
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr>
                <th className={head}>{t("Room")}</th>
                <th className={head}>{t("Section")}</th>
                <th className={head}>{t("Room attendant")}</th>
                <th className={head}>{t("Morning")}</th>
                <th className={head}>{t("Front office")}</th>
                <th className={head}>{t("Found in room")}</th>
                <th className={head}>{t("Evening")}</th>
                <th className={head}>DND</th>
                <th className={head}>{t("Discrepancy")}</th>
                <th className={head}>{t("Notes")}</th>
              </tr>
            </thead>
            <tbody>
              {r.rows.length === 0 && (
                <tr><td colSpan={10} className={cn(cell, "py-6 text-center text-zinc-500")}>{t("No section sheets for this day.")}</td></tr>
              )}
              {r.rows.map((x) => (
                <tr key={x.sheet + x.room} className={cn(x.discrepancy && "bg-zinc-200 font-semibold")}>
                  <td className={cn(cell, "text-center")} dir="ltr">{x.room_number}</td>
                  <td className={cn(cell, "text-center")}><Link to={`/hk-sheet/${x.sheet}`} className="underline print:no-underline"><bdi>{x.section_code}</bdi></Link></td>
                  <td className={cell}>{x.staff_name ?? "—"}</td>
                  <td className={cn(cell, "text-center")} dir="ltr">{x.morning_code}</td>
                  <td className={cell}>{t(x.fo_occupancy)}{x.movement ? <span dir="ltr"> · {x.movement}</span> : ""}</td>
                  <td className={cell}>{x.observed_occupancy ? t(x.observed_occupancy) : x.sheet_status === "Entered" ? "—" : t("Not entered")}</td>
                  <td className={cell}>{x.evening_status ? t(x.evening_status) : "—"}</td>
                  <td className={cn(cell, "text-center")}>{x.dnd ? "✓" : ""}</td>
                  <td className={cell}>{x.discrepancy ? t(`${x.discrepancy} (discrepancy)`) : ""}</td>
                  <td className={cell}>{x.notes ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  )
}

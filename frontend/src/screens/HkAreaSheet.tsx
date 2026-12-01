/*  The area sheet: printed in the morning for the person on an areas
    section (lobby, restrooms, outlets...), returned in the evening and
    entered here. One sheet (/hk-area-sheet/:name) or every area sheet of
    a day (/hk-area-sheets/:date). Data from kamra.hk_areas; React escapes
    every value. Entering closes the day's area tasks; "Maintenance
    needed" opens a maintenance ticket. */

import { useCallback, useEffect, useState } from "react"
import { Link, useParams } from "react-router-dom"
import { ArrowLeft, Check, Inbox, Printer } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { Badge } from "../components/ui/badge"
import { cn } from "../lib/utils"
import { useT } from "../lib/i18n"
import { useAuth } from "../lib/auth"

const ENTRY_ROLES = ["Executive Housekeeper", "Housekeeping Supervisor", "Hotel Admin", "System Manager", "Administrator"]
const RESULTS = ["Done", "Not done", "Skipped"] as const
const CONDITIONS = ["Good", "Needs attention", "Maintenance needed"] as const

interface Line {
  area_task: string
  area: string
  area_name: string
  task_name: string
  frequency: string
  standard_minutes: number
  deep_clean: number
  instructions: string | null
  result: string | null
  actual_minutes: number
  condition: string | null
  notes: string | null
}
interface AreaSheet {
  name: string
  property_name: string
  work_date: string
  section_code: string
  section_name: string | null
  supervisor_name: string | null
  staff_name: string | null
  employee_code: string | null
  shift_name: string | null
  version: number
  status: "Printed" | "Received" | "Entered" | "Superseded"
  key_issued: number
  key_returned: number
  is_latest: boolean
  planned_minutes: number
  qr: string
  lines: Line[]
}

const cell = "border border-black px-1.5 py-1"
const head = "border border-black bg-zinc-200 px-1.5 py-1 text-[11px] font-semibold print:bg-zinc-200"

function Box({ on, label }: { on?: boolean; label?: string }) {
  return (
    <span className="inline-flex items-center gap-0.5 whitespace-nowrap">
      <span className={cn("inline-block size-3 border border-black align-middle", on && "bg-black")} />
      {label && <span className="text-[10px]">{label}</span>}
    </span>
  )
}

function SheetView({ s, edit, draft, setDraft }: {
  s: AreaSheet
  edit: boolean
  draft: Record<string, Partial<Line>>
  setDraft: (f: (d: Record<string, Partial<Line>>) => Record<string, Partial<Line>>) => void
}) {
  const { t } = useT()
  const val = (l: Line, k: keyof Line) => (draft[l.area_task]?.[k] ?? l[k]) as string | number | null
  const put = (id: string, k: keyof Line, v: unknown) => setDraft((d) => ({ ...d, [id]: { ...d[id], [k]: v } }))
  const areas = new Set(s.lines.map((l) => l.area)).size

  return (
    <section className="sheet mx-auto mb-6 max-w-[210mm] bg-white p-5 text-[12px] text-black shadow-sm print:mb-0 print:max-w-none print:p-0 print:shadow-none">
      <div className="mb-2 flex items-start justify-between gap-4 border-b-2 border-black pb-2">
        <div className="space-y-0.5">
          <div className="text-[11px]">{s.property_name}</div>
          <h1 className="text-lg font-bold">{t("Area sheet")} · <bdi>{s.section_code}</bdi>
            {s.section_name && <span className="font-normal"> · <bdi>{s.section_name}</bdi></span>}</h1>
          <div className="flex flex-wrap gap-x-4">
            <span>{t("Date")}: <b dir="ltr">{s.work_date}</b></span>
            {s.shift_name && <span>{t("Shift")}: <b>{s.shift_name}</b></span>}
            <span>{t("Public area attendant")}: <b>{s.staff_name ?? "—"}</b>{s.employee_code ? ` (${s.employee_code})` : ""}</span>
            {s.supervisor_name && <span>{t("Supervisor")}: <b>{s.supervisor_name}</b></span>}
          </div>
          <div className="flex flex-wrap gap-x-4 text-[11px]">
            <span>{t("Version {n}", { n: s.version })}</span>
            <span>{t("Areas: {n}", { n: areas })}</span>
            <span>{t("Tasks: {n}", { n: s.lines.length })}</span>
            <span>{t("Standard time: {m} min", { m: s.planned_minutes })}</span>
          </div>
        </div>
        <img src={s.qr} alt="" className="size-20 shrink-0" />
      </div>

      <table className="w-full border-collapse">
        <thead>
          <tr>
            <th className={head}>{t("Area")}</th>
            <th className={head}>{t("Task")}</th>
            <th className={head}>{t("Frequency")}</th>
            <th className={head}>{t("Std min")}</th>
            <th className={head}>{t("Result")}</th>
            <th className={head}>{t("Actual min")}</th>
            <th className={head}>{t("Area condition")}</th>
            <th className={cn(head, "w-[24%]")}>{t("Notes, lost and found, maintenance")}</th>
          </tr>
        </thead>
        <tbody>
          {s.lines.map((l, i) => {
            const res = val(l, "result") as string | null
            const cond = val(l, "condition") as string | null
            const first = i === 0 || s.lines[i - 1].area !== l.area
            return (
              <tr key={l.area_task} className="break-inside-avoid">
                <td className={cn(cell, first ? "font-bold" : "text-zinc-500")}>{first ? <bdi>{l.area_name}</bdi> : ""}</td>
                <td className={cell}>
                  <div>{l.task_name}{l.deep_clean ? <span className="ms-1 border border-black px-1 text-[10px]">{t("Deep clean")}</span> : null}</div>
                  {l.instructions && <div className="text-[10px] text-zinc-700">{l.instructions}</div>}
                </td>
                <td className={cn(cell, "text-center text-[11px]")}>{t(l.frequency)}</td>
                <td className={cn(cell, "text-center tabular-nums")}>{l.standard_minutes || ""}</td>
                <td className={cell}>
                  {edit ? (
                    <select className="w-full border border-zinc-400 bg-white text-[12px] print:hidden" value={res ?? ""}
                      onChange={(e) => put(l.area_task, "result", e.target.value || null)}>
                      <option value="">—</option>
                      {RESULTS.map((f) => <option key={f} value={f}>{t(f)}</option>)}
                    </select>
                  ) : null}
                  <span className={cn("flex flex-col gap-0.5", edit && "hidden print:flex")}>
                    {RESULTS.map((f) => <Box key={f} on={res === f} label={t(f)} />)}
                  </span>
                </td>
                <td className={cn(cell, "text-center")}>
                  {edit ? (
                    <input type="number" min={0} className="w-16 border border-zinc-400 px-1 text-[12px] print:hidden"
                      value={(val(l, "actual_minutes") as number) || ""}
                      onChange={(e) => put(l.area_task, "actual_minutes", Number(e.target.value) || 0)} />
                  ) : null}
                  <span className={cn("tabular-nums", edit && "hidden print:inline")}>{(val(l, "actual_minutes") as number) || ""}</span>
                </td>
                <td className={cell}>
                  {edit ? (
                    <select className="w-full border border-zinc-400 bg-white text-[12px] print:hidden" value={cond ?? ""}
                      onChange={(e) => put(l.area_task, "condition", e.target.value || null)}>
                      <option value="">—</option>
                      {CONDITIONS.map((f) => <option key={f} value={f}>{t(f)}</option>)}
                    </select>
                  ) : null}
                  <span className={cn("flex flex-col gap-0.5", edit && "hidden print:flex")}>
                    {CONDITIONS.map((f) => <Box key={f} on={cond === f} label={t(f)} />)}
                  </span>
                </td>
                <td className={cell}>
                  {edit ? (
                    <input className="w-full border border-zinc-400 px-1 text-[12px] print:hidden" value={(val(l, "notes") as string) ?? ""}
                      onChange={(e) => put(l.area_task, "notes", e.target.value)} />
                  ) : null}
                  <span className={cn("block min-h-5", edit && "hidden print:block")}>{(val(l, "notes") as string) ?? ""}</span>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>

      <footer className="mt-3 grid grid-cols-2 gap-x-6 gap-y-3 text-[11px]">
        <div className="space-y-1">
          <div className="flex items-center gap-2"><Box on={!!s.key_issued} /> {t("Store key and chemicals handed over")} ____ : ____</div>
          <div className="flex items-center gap-2"><Box on={!!s.key_returned} /> {t("Store key returned")} ____ : ____</div>
        </div>
        <div className="space-y-3">
          <div>{t("Attendant's signature")}: ______________________</div>
          <div>{t("Supervisor's signature")}: ______________________</div>
        </div>
        <p className="col-span-2 border-t border-black pt-1 text-[10px]">
          {t("Mark one result for every task. Write the minutes it took. Tick Maintenance needed for anything broken or unsafe; a maintenance ticket opens when the sheet is entered.")}
        </p>
      </footer>
    </section>
  )
}

export default function HkAreaSheet() {
  const { t } = useT()
  const { roles } = useAuth()
  const { name, date } = useParams()
  const canEnter = (roles ?? []).some((r: string) => ENTRY_ROLES.includes(r))
  const [sheets, setSheets] = useState<AreaSheet[] | null>(null)
  const [draft, setDraft] = useState<Record<string, Partial<Line>>>({})
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    const p = name
      ? call<AreaSheet>("kamra.hk_areas.get_area_sheet", { sheet: name }).then((s) => [s])
      : call<AreaSheet[]>("kamra.hk_areas.area_sheets_for_day", { property: getCurrentProperty(), work_date: date })
    p.then((s) => { setSheets(s); setError(null) }).catch((e) => setError(serverError(e)))
  }, [name, date])
  useEffect(load, [load])

  async function run(method: string, params: Record<string, unknown>, done: (r: Record<string, unknown>) => string) {
    setBusy(true)
    try {
      const r = await call<Record<string, unknown>>(method, params)
      setNotice(done(r))
      setDraft({})
      load()
    } catch (e) {
      setError(serverError(e))
    } finally {
      setBusy(false)
    }
  }

  if (error && !sheets) return <p className="py-10 text-center text-sm text-zinc-700">{error}</p>
  if (!sheets) return <p className="py-10 text-center text-zinc-400">{t("Loading…")}</p>
  const one = sheets.length === 1 && name ? sheets[0] : null
  const editable = !!one && canEnter && one.is_latest && (one.status === "Printed" || one.status === "Received")

  return (
    <div className="p-4 print:p-0">
      <style>{`@media print { @page { size: A4; margin: 10mm } .sheet { page-break-after: always } .sheet:last-child { page-break-after: auto } }`}</style>
      <div className="mx-auto mb-4 flex max-w-[210mm] flex-wrap items-center gap-2 print:hidden">
        <Link to="/hk-daily" className="inline-flex items-center gap-1 text-sm text-zinc-500 hover:text-zinc-800">
          <ArrowLeft className="size-4 rtl:rotate-180" aria-hidden />{t("Daily assignment")}
        </Link>
        {one && <Badge tone={one.status === "Entered" ? "green" : "zinc"}>{t(one.status)}</Badge>}
        {one && !one.is_latest && <span className="text-sm">{t("A newer version of this sheet was printed.")}</span>}
        <div className="ms-auto flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => window.print()}>
            <Printer className="size-4" aria-hidden />{sheets.length > 1 ? t("Print {n} sheets", { n: sheets.length }) : t("Print")}
          </Button>
          {one && canEnter && one.status === "Printed" && (
            <Button variant="outline" disabled={busy}
              onClick={() => run("kamra.hk_areas.receive_area_sheet", { sheet: one.name, key_returned: 1 }, () => t("Sheet received, key returned."))}>
              <Inbox className="size-4" aria-hidden />{t("Received, key returned")}
            </Button>
          )}
          {editable && (
            <Button disabled={busy}
              onClick={() => run("kamra.hk_areas.enter_area_sheet", {
                sheet: one.name,
                lines: one.lines.map((l) => ({ ...l, ...draft[l.area_task], area_task: l.area_task })),
              }, (r) => {
                const tk = (r.tickets as string[]) ?? []
                return t("Entered: {d} done, {n} not done, {s} skipped, {m} minutes.",
                  { d: String(r.done), n: String(r.not_done), s: String(r.skipped), m: String(r.minutes) }) +
                  (tk.length ? " " + t("Maintenance tickets opened: {n}.", { n: String(tk.length) }) : "")
              })}>
              <Check className="size-4" aria-hidden />{t("Enter the returned sheet")}
            </Button>
          )}
        </div>
      </div>
      {error && <p className="mx-auto mb-3 max-w-[210mm] border border-black bg-zinc-100 p-2 text-sm print:hidden">{error}</p>}
      {notice && <p className="mx-auto mb-3 max-w-[210mm] border border-zinc-400 bg-zinc-50 p-2 text-sm print:hidden">{notice}</p>}
      {editable && (
        <p className="mx-auto mb-3 max-w-[210mm] text-xs text-zinc-500 print:hidden">
          {t("Copy what the attendant marked. A task left without a result stays open.")}
        </p>
      )}
      {sheets.length === 0 && <p className="py-10 text-center text-sm text-zinc-500">{t("No area sheets printed for this day yet.")}</p>}
      {sheets.map((s) => (
        <SheetView key={s.name} s={s} edit={editable} draft={draft} setDraft={setDraft} />
      ))}
    </div>
  )
}

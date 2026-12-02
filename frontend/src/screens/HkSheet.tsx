/*  The section sheet: printed in the morning for one attendant's section,
    returned in the evening and entered here. The same page prints one
    sheet (/hk-sheet/:name) or every sheet of a day (/hk-sheets/:date).
    Printed values come from kamra.hk_sheet; React escapes every value.
    Occupancy is never written from here: what the attendant found is
    compared with the front office, and differences open a case. */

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
const FOUND = ["Occupied", "Occupied, bed not used", "Vacant"] as const
const FOUND_SHORT: Record<string, string> = { Occupied: "OCC", "Occupied, bed not used": "S/O", Vacant: "VAC" }
const EVENING = ["Clean", "Dirty", "Inspected", "Out of Order"] as const

interface Line {
  room: string
  room_number: string
  room_type: string
  morning_code: string
  fo_occupancy: string
  movement: string | null
  pax: number
  vip: number
  observed_occupancy: string | null
  evening_status: string | null
  dnd: number
  service_refused: number
  discrepancy: string | null
  notes: string | null
}
export interface Sheet {
  name: string
  property_name: string
  work_date: string
  section_code: string
  section_name: string | null
  group_name: string | null
  supervisor_name: string | null
  staff_name: string | null
  employee_code: string | null
  shift_name: string | null
  version: number
  status: "Printed" | "Received" | "Entered" | "Superseded"
  printed_on: string
  key_issued: number
  key_returned: number
  is_latest: boolean
  qr: string
  lines: Line[]
  remarks: string | null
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

/** One A4 sheet. `edit` turns the evening columns into inputs (screen only). */
function SheetView({ s, edit, draft, setDraft }: {
  s: Sheet
  edit: boolean
  draft: Record<string, Partial<Line>>
  setDraft: (f: (d: Record<string, Partial<Line>>) => Record<string, Partial<Line>>) => void
}) {
  const { t } = useT()
  const val = (l: Line, k: keyof Line) => (draft[l.room]?.[k] ?? l[k]) as string | number | null
  const put = (room: string, k: keyof Line, v: unknown) =>
    setDraft((d) => ({ ...d, [room]: { ...d[room], [k]: v } }))
  const counts = s.lines.reduce<Record<string, number>>((m, l) => ({ ...m, [l.morning_code]: (m[l.morning_code] ?? 0) + 1 }), {})

  return (
    <section className="sheet mx-auto mb-6 max-w-[210mm] bg-white p-5 text-[12px] text-black shadow-sm print:mb-0 print:max-w-none print:p-0 print:shadow-none">
      <div className="mb-2 flex items-start justify-between gap-4 border-b-2 border-black pb-2">
        <div className="space-y-0.5">
          <div className="text-[11px]">{s.property_name}</div>
          <h1 className="text-lg font-bold">{t("Section sheet")} · <bdi>{s.section_code}</bdi>
            {s.section_name && <span className="font-normal"> · <bdi>{s.section_name}</bdi></span>}</h1>
          <div className="flex flex-wrap gap-x-4">
            <span>{t("Date")}: <b dir="ltr">{s.work_date}</b></span>
            {s.shift_name && <span>{t("Shift")}: <b>{s.shift_name}</b></span>}
            <span>{t("Room attendant")}: <b>{s.staff_name ?? "—"}</b>{s.employee_code ? ` (${s.employee_code})` : ""}</span>
            {s.supervisor_name && <span>{t("Supervisor")}: <b>{s.supervisor_name}</b></span>}
          </div>
          <div className="flex flex-wrap gap-x-4 text-[11px]">
            <span>{t("Version {n}", { n: s.version })}</span>
            <span>{t("Rooms: {n}", { n: s.lines.length })}</span>
            {Object.entries(counts).map(([k, v]) => <span key={k} dir="ltr">{k} {v}</span>)}
          </div>
        </div>
        <img src={s.qr} alt="" className="size-20 shrink-0" />
      </div>

      <table className="w-full border-collapse">
        <thead>
          <tr>
            <th className={head}>{t("Room")}</th>
            <th className={head}>{t("Type")}</th>
            <th className={head}>{t("Morning")}</th>
            <th className={head}>{t("Today")}</th>
            <th className={head}>{t("Pax")}</th>
            <th className={head}>{t("Found in room")} <span className="font-normal" dir="ltr">OCC · S/O · VAC</span></th>
            <th className={head}>{t("Evening")}</th>
            <th className={head}>DND</th>
            <th className={head}>{t("Refused")}</th>
            <th className={cn(head, "w-[28%]")}>{t("Notes, lost and found, maintenance")}</th>
          </tr>
        </thead>
        <tbody>
          {s.lines.map((l) => {
            const found = val(l, "observed_occupancy") as string | null
            const eve = val(l, "evening_status") as string | null
            return (
              <tr key={l.room} className="break-inside-avoid">
                <td className={cn(cell, "text-center font-bold")} dir="ltr">{l.room_number}{l.vip ? " ★" : ""}</td>
                <td className={cn(cell, "text-center")} dir="ltr">{l.room_type}</td>
                <td className={cn(cell, "text-center font-semibold")} dir="ltr">{l.morning_code}</td>
                <td className={cn(cell, "text-center")} dir="ltr">{l.movement ?? ""}</td>
                <td className={cn(cell, "text-center")}>{l.pax || ""}</td>
                <td className={cell}>
                  {edit ? (
                    <select className="w-full border border-zinc-400 bg-white text-[12px] print:hidden" value={found ?? ""}
                      onChange={(e) => put(l.room, "observed_occupancy", e.target.value || null)}>
                      <option value="">—</option>
                      {FOUND.map((f) => <option key={f} value={f}>{t(f)}</option>)}
                    </select>
                  ) : null}
                  <span className={cn("flex justify-around gap-1", edit && "hidden print:flex")} dir="ltr">
                    {FOUND.map((f) => <Box key={f} on={found === f} label={FOUND_SHORT[f]} />)}
                  </span>
                  {l.discrepancy && <div className="text-[10px] font-bold">⚠ {t(`${l.discrepancy} (discrepancy)`)}</div>}
                </td>
                <td className={cell}>
                  {edit ? (
                    <select className="w-full border border-zinc-400 bg-white text-[12px] print:hidden" value={eve ?? ""}
                      onChange={(e) => put(l.room, "evening_status", e.target.value || null)}>
                      <option value="">—</option>
                      {EVENING.map((f) => <option key={f} value={f}>{t(f)}</option>)}
                    </select>
                  ) : null}
                  <span className={cn("flex justify-around gap-1", edit && "hidden print:flex")} dir="ltr">
                    <Box on={eve === "Clean" || eve === "Inspected"} label="C" />
                    <Box on={eve === "Dirty"} label="D" />
                  </span>
                </td>
                <td className={cn(cell, "text-center")}>
                  {edit ? <input type="checkbox" className="print:hidden" checked={!!val(l, "dnd")}
                    onChange={(e) => put(l.room, "dnd", e.target.checked ? 1 : 0)} /> : null}
                  <span className={cn(edit && "hidden print:inline")}><Box on={!!val(l, "dnd")} /></span>
                </td>
                <td className={cn(cell, "text-center")}>
                  {edit ? <input type="checkbox" className="print:hidden" checked={!!val(l, "service_refused")}
                    onChange={(e) => put(l.room, "service_refused", e.target.checked ? 1 : 0)} /> : null}
                  <span className={cn(edit && "hidden print:inline")}><Box on={!!val(l, "service_refused")} /></span>
                </td>
                <td className={cell}>
                  {edit ? (
                    <input className="w-full border border-zinc-400 px-1 text-[12px] print:hidden" value={(val(l, "notes") as string) ?? ""}
                      onChange={(e) => put(l.room, "notes", e.target.value)} />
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
          <div className="flex items-center gap-2"><Box on={!!s.key_issued} /> {t("Section key handed over")} ____ : ____</div>
          <div className="flex items-center gap-2"><Box on={!!s.key_returned} /> {t("Section key returned")} ____ : ____</div>
        </div>
        <div className="space-y-3">
          <div>{t("Room attendant's signature")}: ______________________</div>
          <div>{t("Supervisor's signature")}: ______________________</div>
        </div>
        <p className="col-span-2 border-t border-black pt-1 text-[10px]" dir="auto">
          {t("Morning: VC vacant clean · VD vacant dirty · OC occupied clean · OD occupied dirty · OOO out of order. Today: ARR arrival · DEP departure · SO stayover · DU day use. Found: OCC occupied · S/O luggage in, bed not used · VAC vacant.")}
        </p>
      </footer>
    </section>
  )
}

export default function HkSheet() {
  const { t } = useT()
  const { roles } = useAuth()
  const { name, date } = useParams()
  const canEnter = (roles ?? []).some((r: string) => ENTRY_ROLES.includes(r))
  const [sheets, setSheets] = useState<Sheet[] | null>(null)
  const [draft, setDraft] = useState<Record<string, Partial<Line>>>({})
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    const p = name
      ? call<Sheet>("kamra.hk_sheet.get_sheet", { sheet: name }).then((s) => [s])
      : call<Sheet[]>("kamra.hk_sheet.sheets_for_day", { property: getCurrentProperty(), work_date: date })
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
              onClick={() => run("kamra.hk_sheet.receive_sheet", { sheet: one.name, key_returned: 1 }, () => t("Sheet received, key returned."))}>
              <Inbox className="size-4" aria-hidden />{t("Received, key returned")}
            </Button>
          )}
          {editable && (
            <Button disabled={busy}
              onClick={() => run("kamra.hk_sheet.enter_sheet", {
                sheet: one.name,
                lines: one.lines.map((l) => ({ ...l, ...draft[l.room], room: l.room })),
              }, (r) => {
                const d = (r.discrepancies as string[]) ?? []
                return t("Entered: {n} room statuses changed.", { n: String(r.statuses_changed) }) +
                  (d.length ? " " + t("Discrepancies: {rooms}.", { rooms: d.join(", ") }) : "")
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
          {t("Copy what the attendant marked. Room statuses change when you enter the sheet; occupancy stays the front office's, and a difference opens a room status case.")}
        </p>
      )}
      {sheets.length === 0 && <p className="py-10 text-center text-sm text-zinc-500">{t("No sheets printed for this day yet.")}</p>}
      {sheets.map((s) => (
        <SheetView key={s.name} s={s} edit={editable} draft={draft} setDraft={setDraft} />
      ))}
    </div>
  )
}

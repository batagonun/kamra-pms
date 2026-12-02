/*  Daily housekeeping assignment: one day's board for the Executive
    Housekeeper. Filled from the approved plan (the evening before, or
    with the button), then changed for the day with a reason. A change
    survives regeneration until it is reset to the plan.
    kamra.hk_assignment holds the rules. */

import { Fragment, useCallback, useEffect, useMemo, useState } from "react"
import { Link, useNavigate } from "react-router-dom"
import { BedDouble, CalendarRange, MapPinned, ChevronLeft, ChevronRight, ClipboardList, FileText, Printer, RefreshCw, RotateCcw, Wand2, BarChart3 } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { Badge } from "../components/ui/badge"
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card"
import { cn } from "../lib/utils"
import { useT } from "../lib/i18n"
import { useAuth } from "../lib/auth"

const EDITORS = ["Executive Housekeeper", "Hotel Admin", "System Manager", "Administrator"]

interface Person { name: string; full_name: string; grade_name: string | null }
interface Row {
  name: string
  kind: "section" | "group"
  section: string | null
  supervision_group: string | null
  shift: string | null
  staff: string | null
  source: "Plan" | "Daily change"
  reason: string | null
  section_code: string | null
  section_name: string | null
  section_type: string | null
  rooms: number
  areas: number
  group_name: string | null
  person: Person | null
  planned_person: Person | null
  sheet_status: string
  sheet: string | null
  sheet_version: number | null
  planned_credits?: number
  done_credits?: number
  quota?: number
  over_quota?: boolean
  planned_minutes?: number
  done_minutes?: number
}
interface Board {
  work_date: string
  weekday: string
  plan: { name: string; plan_name: string } | null
  rows: Row[]
  uncovered_sections: { name: string; section_code: string; section_name: string | null; rooms: number }[]
  off: (Person & { day_off: string | null })[]
  free: Person[]
  shifts: { name: string; shift_name: string }[]
  counts: Record<string, number>
  credits?: { planned: number; default_quota: number; staff_needed: number; over_quota: number }
}
interface StaffOpt { name: string; full_name: string; grade_name: string | null; level: number | null }

const shiftDay = (s: string, n: number) => {
  const d = new Date(s + "T00:00:00Z")
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}

export default function HkDaily() {
  const { t } = useT()
  const { roles } = useAuth()
  const canEdit = (roles ?? []).some((r: string) => EDITORS.includes(r))
  const canPrint = canEdit || (roles ?? []).includes("Housekeeping Supervisor")
  const navigate = useNavigate()
  const [day, setDay] = useState(() => new Date().toISOString().slice(0, 10))
  const [board, setBoard] = useState<Board | null>(null)
  const [staff, setStaff] = useState<StaffOpt[]>([])
  const [pending, setPending] = useState<{ row: Row; staff: string; reason: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    call<Board>("kamra.hk_assignment.get_daily_board", { property: getCurrentProperty(), work_date: day })
      .then((b) => {
        setBoard(b)
        setError(null)
      })
      .catch((e) => setError(serverError(e)))
  }, [day])
  useEffect(load, [load])
  useEffect(() => {
    if (!canEdit) return
    call<{ staff: StaffOpt[] }>("kamra.hk_assignment.get_plan_editor", { property: getCurrentProperty() })
      .then((d) => setStaff(d.staff))
      .catch(() => {})
  }, [canEdit])

  async function run(method: string, params: Record<string, unknown>, done?: (r: Record<string, unknown>) => string) {
    setBusy(true)
    setNotice(null)
    try {
      const r = await call<Record<string, unknown>>(method, params)
      if (done) setNotice(done(r))
      setPending(null)
      load()
    } catch (e) {
      setError(serverError(e))
    } finally {
      setBusy(false)
    }
  }

  const shiftName = useMemo(
    () => Object.fromEntries((board?.shifts ?? []).map((s) => [s.name, s.shift_name])),
    [board],
  )
  const byShift = useMemo(() => {
    const m = new Map<string, Row[]>()
    for (const r of board?.rows ?? []) m.set(r.shift ?? "", [...(m.get(r.shift ?? "") ?? []), r])
    return [...m.entries()]
  }, [board])

  const where = (r: Row) =>
    r.kind === "group" ? r.group_name : `${r.section_code}${r.section_name ? " · " + r.section_name : ""}`

  return (
    <div className="space-y-4 p-4 md:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">{t("Daily assignment")}</h1>
          <p className="text-sm text-zinc-500">
            {t("Who works each section today. Filled from the approved plan; change a section for the day with a reason.")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="ghost" onClick={() => setDay(shiftDay(day, -1))} aria-label={t("Previous day")}>
            <ChevronRight className="size-4 rtl:hidden" /><ChevronLeft className="hidden size-4 rtl:block" />
          </Button>
          <input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)}
            className="rounded border border-zinc-300 px-2 py-1 text-sm" />
          <Button variant="ghost" onClick={() => setDay(shiftDay(day, 1))} aria-label={t("Next day")}>
            <ChevronLeft className="size-4 rtl:hidden" /><ChevronRight className="hidden size-4 rtl:block" />
          </Button>
          <Button variant="outline" onClick={load}>
            <RefreshCw className="size-4" /> {t("Refresh")}
          </Button>
          <Link to="/hk-plans">
            <Button variant="outline">
              <CalendarRange className="size-4" /> {t("Assignment plans")}
            </Button>
          </Link>
          <Link to="/hk-area-tasks">
            <Button variant="outline">
              <MapPinned className="size-4" /> {t("Public area tasks")}
            </Button>
          </Link>
          <Link to="/hk-reports">
            <Button variant="outline">
              <BarChart3 className="size-4" /> {t("Housekeeping reports")}
            </Button>
          </Link>
          <Link to={`/hk-area-sheets/${day}`}>
            <Button variant="outline">
              <Printer className="size-4" /> {t("Area sheets")}
            </Button>
          </Link>
          <Link to="/hk-report">
            <Button variant="outline">
              <ClipboardList className="size-4" /> {t("Housekeeper's report")}
            </Button>
          </Link>
          {canPrint && (board?.rows.length ?? 0) > 0 && (
            <Button variant="outline" disabled={busy}
              onClick={async () => {
                setBusy(true)
                try {
                  const res = await call<{ sheets: string[]; area_sheets: string[] }>("kamra.hk_sheet.issue_all", { property: getCurrentProperty(), work_date: day })
                  // rooms sheets first; the area sheets have their own print page
                  navigate(res.sheets.length || !res.area_sheets.length ? `/hk-sheets/${day}` : `/hk-area-sheets/${day}`)
                } catch (e) { setError(serverError(e)) } finally { setBusy(false) }
              }}>
              <Printer className="size-4" /> {t("Print all sheets")}
            </Button>
          )}
          {canPrint && (
            <Button variant="outline" disabled={busy}
              onClick={() => run("kamra.hk_tasks.generate_stayovers", { property: getCurrentProperty(), work_date: day },
                (r) => t("Stayover cleans: {c} made, {s} rooms left out (leaving today or already open).",
                  { c: String((r.tasks as string[]).length), s: String(r.skipped) }))}>
              <BedDouble className="size-4" /> {t("Make stayover cleans")}
            </Button>
          )}
          {canEdit && (
            <Button disabled={busy || !board?.plan}
              onClick={() => run("kamra.hk_assignment.generate_daily", { property: getCurrentProperty(), work_date: day },
                (r) => t("From the plan: {c} added, {u} updated, {k} daily changes kept.",
                  { c: String(r.created), u: String(r.updated), k: String(r.kept) }))}>
              <Wand2 className="size-4" /> {t("Fill from the plan")}
            </Button>
          )}
        </div>
      </div>

      {error && <div className="rounded border border-zinc-500 bg-zinc-100 p-2 text-sm text-zinc-900">{error}</div>}
      {notice && <div className="rounded border border-zinc-300 bg-zinc-50 p-2 text-sm">{notice}</div>}

      {board && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
            {[
              [t(board.weekday), board.work_date],
              [t("Plan"), board.plan?.plan_name ?? t("No approved plan")],
              [t("On duty"), board.counts.on_duty],
              [t("Without staff"), board.counts.gaps + board.uncovered_sections.length],
              [t("Daily changes"), board.counts.changes],
              [t("Credits / attendants needed"), board.credits
                ? `${board.credits.planned} / ${board.credits.staff_needed}`
                : "—"],
            ].map(([k, v]) => (
              <div key={String(k)} className="rounded-lg border border-zinc-300 bg-white p-3">
                <div className="text-xs text-zinc-500">{k}</div>
                <div className="truncate text-lg font-semibold" dir="auto">{v}</div>
              </div>
            ))}
          </div>

          <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_18rem]">
            <div className="space-y-4">
              {board.rows.length === 0 && (
                <Card>
                  <CardContent className="p-6 text-sm text-zinc-500">
                    {board.plan
                      ? t("Nothing filled for this day yet. Use “Fill from the plan”.")
                      : t("No approved plan covers this day. Make one under Assignment plans.")}
                  </CardContent>
                </Card>
              )}
              {byShift.map(([shift, rows]) => (
                <Card key={shift}>
                  <CardHeader className="border-b border-zinc-200 py-2">
                    <CardTitle className="text-base">{shiftName[shift] ?? (shift || t("Any shift"))}</CardTitle>
                  </CardHeader>
                  <CardContent className="overflow-x-auto p-0">
                    <table className="w-full border-collapse text-sm">
                      <thead>
                        <tr className="bg-zinc-200 text-xs text-zinc-700">
                          <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Section / group")}</th>
                          <th className="border border-zinc-900 px-2 py-1.5">{t("Load")}</th>
                          <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Staff")}</th>
                          <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("In the plan")}</th>
                          <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Source")}</th>
                          <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Section sheet")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((r) => (
                          <Fragment key={r.name}>
                            <tr className={cn(r.kind === "group" && "bg-zinc-100", !r.staff && "bg-zinc-50")}>
                              <td className="border border-zinc-900 px-2 py-1 font-medium">
                                {r.kind === "group" && <span className="me-1 text-xs text-zinc-500">{t("Supervisor")} ·</span>}
                                <bdi>{where(r)}</bdi>
                              </td>
                              <td className="border border-zinc-900 px-2 py-1 text-center tabular-nums">
                                {r.kind === "group" ? "—" : r.section_type === "Areas"
                                  ? t("{n} areas", { n: r.areas }) : t("{n} rooms", { n: r.rooms })}
                                {r.quota !== undefined && (
                                  <div className={cn("text-xs", r.over_quota ? "font-bold underline" : "text-zinc-600")}
                                    title={t("Credits: planned / quota, done")}>
                                    <div dir="ltr">{r.planned_credits} / {r.quota}</div>
                                    <div>{t("done {n}", { n: String(r.done_credits ?? 0) })}</div>
                                    {r.over_quota && <div>{t("Over quota")}</div>}
                                  </div>
                                )}
                                {r.planned_minutes !== undefined && (
                                  <div className="text-xs text-zinc-600" title={t("Standard minutes of the day's area tasks: planned, done")}>
                                    <div>{t("{m} min", { m: r.planned_minutes })}</div>
                                    <div>{t("done {n}", { n: String(r.done_minutes ?? 0) })}</div>
                                  </div>
                                )}
                              </td>
                              <td className="min-w-48 border border-zinc-900 px-1 py-1">
                                {canEdit ? (
                                  <select
                                    className={cn("w-full rounded border bg-white px-1.5 py-1 text-sm",
                                      r.staff ? "border-zinc-300" : "border-zinc-900 font-semibold")}
                                    value={pending?.row.name === r.name ? pending.staff : r.staff ?? ""}
                                    onChange={(e) => setPending({ row: r, staff: e.target.value, reason: "" })}
                                  >
                                    <option value="">{t("— nobody —")}</option>
                                    {staff
                                      .filter((s) => r.kind !== "group" || (s.level ?? 99) <= 3)
                                      .map((s) => (
                                        <option key={s.name} value={s.name}>{s.full_name}</option>
                                      ))}
                                  </select>
                                ) : (
                                  <span className={cn(!r.person && "font-semibold")}>
                                    {r.person?.full_name ?? t("— nobody —")}
                                  </span>
                                )}
                              </td>
                              <td className="border border-zinc-900 px-2 py-1 text-zinc-600">{r.planned_person?.full_name ?? "—"}</td>
                              <td className="border border-zinc-900 px-2 py-1">
                                <div className="flex items-center gap-1.5">
                                  <Badge tone={r.source === "Plan" ? "zinc" : "amber"} title={r.reason ?? ""}>{t(r.source)}</Badge>
                                  {r.source === "Daily change" && r.reason && (
                                    <span className="text-xs text-zinc-600" title={r.reason}>{r.reason}</span>
                                  )}
                                  {canEdit && r.source === "Daily change" && (
                                    <button className="ms-auto text-zinc-500 hover:text-zinc-900" title={t("Back to the plan")}
                                      onClick={() => run("kamra.hk_assignment.reset_to_plan", { name: r.name })}>
                                      <RotateCcw className="size-3.5" />
                                    </button>
                                  )}
                                </div>
                              </td>
                              <td className="border border-zinc-900 px-2 py-1 text-xs">
                                <div className="flex items-center gap-2">
                                  <span>{t(r.sheet_status)}</span>
                                  {r.sheet ? (
                                    <Link to={r.section_type === "Areas" ? `/hk-area-sheet/${r.sheet}` : `/hk-sheet/${r.sheet}`} className="ms-auto inline-flex items-center gap-1 underline">
                                      <FileText className="size-3.5" />{t("Open sheet")}{r.sheet_version && r.sheet_version > 1 ? ` (v${r.sheet_version})` : ""}
                                    </Link>
                                  ) : canPrint && r.kind === "section" && (
                                    <button className="ms-auto inline-flex items-center gap-1 underline" disabled={busy}
                                      onClick={async () => {
                                        setBusy(true)
                                        const areas = r.section_type === "Areas"
                                        try {
                                          const res = await call<{ name: string }>(areas ? "kamra.hk_areas.issue_area_sheet" : "kamra.hk_sheet.issue_sheet",
                                            { daily_assignment: r.name, key_issued: 1 })
                                          navigate(areas ? `/hk-area-sheet/${res.name}` : `/hk-sheet/${res.name}`)
                                        } catch (e) { setError(serverError(e)) } finally { setBusy(false) }
                                      }}>
                                      <Printer className="size-3.5" />{t("Print")}
                                    </button>
                                  )}
                                </div>
                              </td>
                            </tr>
                            {pending?.row.name === r.name && (
                              <tr className="bg-zinc-100">
                                <td colSpan={6} className="border border-zinc-900 px-2 py-2">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="text-sm">{t("Reason for the change")}</span>
                                    <input autoFocus value={pending.reason}
                                      onChange={(e) => setPending({ ...pending, reason: e.target.value })}
                                      placeholder={t("e.g. sick leave, busy floor, training")}
                                      className="min-w-64 flex-1 rounded border border-zinc-300 px-2 py-1 text-sm" />
                                    <Button disabled={busy || !pending.reason.trim()}
                                      onClick={() => run("kamra.hk_assignment.set_assignment", {
                                        property: getCurrentProperty(), work_date: day, staff: pending.staff || null,
                                        reason: pending.reason, section: r.section, supervision_group: r.supervision_group,
                                        shift: r.shift,
                                      }, (res) => res.freed ? t("Saved. {s} now has nobody.", { s: String(res.freed) }) : t("Saved."))}>
                                      {t("Save")}
                                    </Button>
                                    <Button variant="ghost" onClick={() => setPending(null)}>{t("Cancel")}</Button>
                                  </div>
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        ))}
                      </tbody>
                    </table>
                  </CardContent>
                </Card>
              ))}
            </div>

            <div className="space-y-4">
              {board.uncovered_sections.length > 0 && (
                <Card>
                  <CardHeader className="py-2"><CardTitle className="text-sm">{t("Sections not in the plan")}</CardTitle></CardHeader>
                  <CardContent className="space-y-1 p-3 text-sm">
                    {board.uncovered_sections.map((s) => (
                      <div key={s.name} className="flex justify-between">
                        <bdi>{s.section_code}</bdi>
                        <span className="text-zinc-500">{t("{n} rooms", { n: s.rooms })}</span>
                      </div>
                    ))}
                  </CardContent>
                </Card>
              )}
              <Card>
                <CardHeader className="py-2"><CardTitle className="text-sm">{t("Free today ({n})", { n: board.free.length })}</CardTitle></CardHeader>
                <CardContent className="space-y-1 p-3 text-sm">
                  {board.free.length === 0 && <span className="text-zinc-500">—</span>}
                  {board.free.map((s) => (
                    <div key={s.name} className="flex justify-between gap-2">
                      <span>{s.full_name}</span>
                      <span className="truncate text-xs text-zinc-500">{s.grade_name}</span>
                    </div>
                  ))}
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="py-2"><CardTitle className="text-sm">{t("Off today ({n})", { n: board.off.length })}</CardTitle></CardHeader>
                <CardContent className="space-y-1 p-3 text-sm">
                  {board.off.length === 0 && <span className="text-zinc-500">—</span>}
                  {board.off.map((s) => (
                    <div key={s.name} className="flex justify-between gap-2">
                      <span>{s.full_name}</span>
                      <span className="text-xs text-zinc-500">{s.day_off ? t(s.day_off) : ""}</span>
                    </div>
                  ))}
                </CardContent>
              </Card>
            </div>
          </div>
        </>
      )}
    </div>
  )
}

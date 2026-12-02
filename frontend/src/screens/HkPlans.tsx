/*  Housekeeping assignment plans: the Executive Housekeeper puts each
    person on a section (and each supervisor on a group) for a week or a
    month, with the days they work and a substitute for their days off.
    Only an approved plan is used to fill the daily board.
    kamra.hk_assignment holds the rules. */

import { useCallback, useEffect, useMemo, useState } from "react"
import { Link } from "react-router-dom"
import { CalendarDays, CheckCircle2, Copy, Plus, Save, Square } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { Badge } from "../components/ui/badge"
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card"
import { cn } from "../lib/utils"
import { useT } from "../lib/i18n"
import { useAuth } from "../lib/auth"

const DAYS = ["sat", "sun", "mon", "tue", "wed", "thu", "fri"] as const
const DAY_LABEL: Record<string, string> = {
  sat: "Sat", sun: "Sun", mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri",
}
const DAY_OF: Record<string, string> = {
  Saturday: "sat", Sunday: "sun", Monday: "mon", Tuesday: "tue",
  Wednesday: "wed", Thursday: "thu", Friday: "fri",
}
const EDITORS = ["Executive Housekeeper", "Hotel Admin", "System Manager", "Administrator"]

interface PlanRow {
  name: string
  plan_name: string
  period_type: string
  from_date: string
  to_date: string
  status: "Draft" | "Approved" | "Ended"
}
interface Line {
  key: string
  section?: string | null
  supervision_group?: string | null
  staff?: string | null
  substitute?: string | null
  shift?: string | null
  [day: string]: unknown
}
interface Editor {
  plans: PlanRow[]
  plan: (PlanRow & { lines: Line[]; notes?: string }) | null
  sections: { name: string; section_code: string; section_name: string | null; section_type: string; default_shift: string | null }[]
  groups: { name: string; group_name: string; group_type: string; supervisor: string | null }[]
  staff: { name: string; full_name: string; grade_name: string | null; level: number | null; day_off: string | null; usual_shift: string | null }[]
  shifts: { name: string; shift_name: string }[]
}

const iso = (d: Date) => d.toISOString().slice(0, 10)
function nextSaturday() {
  const d = new Date()
  d.setDate(d.getDate() + ((6 - d.getDay() + 7) % 7 || 7))
  return iso(d)
}
function addDays(s: string, n: number) {
  const d = new Date(s + "T00:00:00Z")
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}
let seq = 0
const newKey = () => `l${++seq}`

export default function HkPlans() {
  const { t } = useT()
  const { roles } = useAuth()
  const canEdit = (roles ?? []).some((r: string) => EDITORS.includes(r))
  const [data, setData] = useState<Editor | null>(null)
  const [current, setCurrent] = useState<string | null>(null)
  const [head, setHead] = useState({ plan_name: "", period_type: "Weekly", from_date: nextSaturday(), to_date: addDays(nextSaturday(), 6), notes: "" })
  const [lines, setLines] = useState<Line[]>([])
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback((plan: string | null) => {
    call<Editor>("kamra.hk_assignment.get_plan_editor", { property: getCurrentProperty(), plan })
      .then((d) => {
        setData(d)
        setError(null)
        const shift0 = d.shifts[0]?.name ?? null
        const byKey = new Map<string, Line[]>()
        for (const l of d.plan?.lines ?? []) {
          const k = l.section || `g:${l.supervision_group}`
          byKey.set(k, [...(byKey.get(k) ?? []), { ...l, key: newKey() }])
        }
        const blank = (extra: Partial<Line>): Line => ({
          key: newKey(), staff: null, substitute: null, shift: shift0,
          ...Object.fromEntries(DAYS.map((x) => [x, 1])), ...extra,
        })
        const rows: Line[] = []
        for (const g of d.groups) rows.push(...(byKey.get(`g:${g.name}`) ?? [blank({ supervision_group: g.name })]))
        for (const s of d.sections)
          rows.push(...(byKey.get(s.name) ?? [blank({ section: s.name, shift: s.default_shift || shift0 })]))
        setLines(rows)
        if (d.plan)
          setHead({ plan_name: d.plan.plan_name, period_type: d.plan.period_type, from_date: d.plan.from_date,
                    to_date: d.plan.to_date, notes: d.plan.notes ?? "" })
        else
          setHead((h) => ({ ...h, plan_name: t("Week from {date}", { date: h.from_date }) }))
      })
      .catch((e) => setError(serverError(e)))
  }, [t])
  useEffect(() => load(current), [load, current])

  const staffById = useMemo(() => new Map((data?.staff ?? []).map((s) => [s.name, s])), [data])
  const status = data?.plan?.status ?? "Draft"
  const locked = !canEdit || status === "Ended"

  async function run(method: string, params: Record<string, unknown>, msg: string) {
    setBusy(true)
    setNotice(null)
    try {
      const r = await call<{ name: string }>(method, params)
      setNotice(t(msg))
      setError(null)
      if (r?.name && r.name !== current) setCurrent(r.name)
      else load(current)
    } catch (e) {
      setError(serverError(e))
    } finally {
      setBusy(false)
    }
  }
  const save = () =>
    run("kamra.hk_assignment.save_plan", {
      property: getCurrentProperty(), name: current, ...head,
      lines: lines.map(({ key: _k, ...l }) => l),
    }, "Plan saved.")

  function patch(key: string, values: Partial<Line>) {
    setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...values } : l)))
  }
  function addShift(l: Line) {
    const used = new Set(lines.filter((x) => x.section === l.section && x.supervision_group === l.supervision_group).map((x) => x.shift))
    const next = data?.shifts.find((s) => !used.has(s.name))
    if (!next) return
    setLines((ls) => {
      const i = ls.findIndex((x) => x.key === l.key)
      const row: Line = { ...l, key: newKey(), staff: null, substitute: null, shift: next.name }
      return [...ls.slice(0, i + 1), row, ...ls.slice(i + 1)]
    })
  }

  if (!data) return <div className="p-6 text-sm text-zinc-500">{error ?? t("Loading...")}</div>

  const label = (l: Line) => {
    if (l.supervision_group) return data.groups.find((g) => g.name === l.supervision_group)?.group_name ?? l.supervision_group
    const s = data.sections.find((x) => x.name === l.section)
    return s ? `${s.section_code}${s.section_name ? " · " + s.section_name : ""}` : l.section
  }
  const people = (group: boolean) => data.staff.filter((s) => !group || (s.level ?? 99) <= 3)
  const staffSelect = (l: Line, field: "staff" | "substitute") => (
    <select
      disabled={locked}
      className="w-full rounded border border-zinc-300 bg-white px-1.5 py-1 text-sm"
      value={(l[field] as string) ?? ""}
      onChange={(e) => patch(l.key, { [field]: e.target.value || null })}
    >
      <option value="">{field === "staff" ? t("— nobody —") : t("— none —")}</option>
      {people(!!l.supervision_group).map((s) => (
        <option key={s.name} value={s.name}>
          {s.full_name}
        </option>
      ))}
    </select>
  )

  return (
    <div className="space-y-4 p-4 md:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">{t("Assignment plans")}</h1>
          <p className="text-sm text-zinc-500">
            {t("Who works which section and which supervisor leads which group, for a week or a month. The approved plan fills the daily board.")}
          </p>
        </div>
        <div className="flex gap-2">
          <Link to="/hk-daily">
            <Button variant="outline">
              <CalendarDays className="size-4" /> {t("Daily assignment")}
            </Button>
          </Link>
          {canEdit && (
            <Button variant="outline" onClick={() => setCurrent(null)}>
              <Plus className="size-4" /> {t("New plan")}
            </Button>
          )}
        </div>
      </div>

      {error && <div className="rounded border border-zinc-500 bg-zinc-100 p-2 text-sm text-zinc-900">{error}</div>}
      {notice && <div className="rounded border border-zinc-300 bg-zinc-50 p-2 text-sm">{notice}</div>}

      <div className="space-y-4">
        <Card>
          <CardHeader className="py-2">
            <CardTitle className="text-sm">{t("Plans")}</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2 p-2">
            {data.plans.length === 0 && <p className="p-2 text-sm text-zinc-500">{t("No plans yet.")}</p>}
            {data.plans.map((p) => (
              <button
                key={p.name}
                onClick={() => setCurrent(p.name)}
                className={cn(
                  "w-60 rounded border px-2 py-1.5 text-start text-sm",
                  p.name === current ? "border-zinc-900 bg-zinc-100" : "border-zinc-200 hover:bg-zinc-50",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium">{p.plan_name}</span>
                  <Badge tone={p.status === "Approved" ? "green" : "zinc"}>{t(p.status)}</Badge>
                </div>
                <div className="text-xs text-zinc-500" dir="ltr">
                  {p.from_date} → {p.to_date}
                </div>
              </button>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row flex-wrap items-end gap-3 border-b border-zinc-200 py-3">
            <label className="text-xs text-zinc-500">
              {t("Plan")}
              <input disabled={locked} value={head.plan_name} onChange={(e) => setHead({ ...head, plan_name: e.target.value })}
                className="mt-0.5 block w-56 rounded border border-zinc-300 px-2 py-1 text-sm text-zinc-900" />
            </label>
            <label className="text-xs text-zinc-500">
              {t("Period")}
              <select disabled={locked} value={head.period_type}
                onChange={(e) => {
                  const pt = e.target.value
                  setHead({ ...head, period_type: pt, to_date: addDays(head.from_date, pt === "Weekly" ? 6 : 29) })
                }}
                className="mt-0.5 block rounded border border-zinc-300 bg-white px-2 py-1 text-sm text-zinc-900">
                <option value="Weekly">{t("Weekly")}</option>
                <option value="Monthly">{t("Monthly")}</option>
              </select>
            </label>
            <label className="text-xs text-zinc-500">
              {t("From")}
              <input type="date" disabled={locked} value={head.from_date}
                onChange={(e) => setHead({ ...head, from_date: e.target.value,
                  to_date: addDays(e.target.value, head.period_type === "Weekly" ? 6 : 29) })}
                className="mt-0.5 block rounded border border-zinc-300 px-2 py-1 text-sm text-zinc-900" />
            </label>
            <label className="text-xs text-zinc-500">
              {t("To")}
              <input type="date" disabled={locked} value={head.to_date}
                onChange={(e) => setHead({ ...head, to_date: e.target.value })}
                className="mt-0.5 block rounded border border-zinc-300 px-2 py-1 text-sm text-zinc-900" />
            </label>
            <Badge tone={status === "Approved" ? "green" : "zinc"} className="mb-1">{t(status)}</Badge>
            <div className="ms-auto flex flex-wrap gap-2">
              {canEdit && status !== "Ended" && (
                <Button disabled={busy} onClick={save}>
                  <Save className="size-4" /> {t("Save")}
                </Button>
              )}
              {canEdit && current && status === "Draft" && (
                <Button variant="outline" disabled={busy}
                  onClick={() => run("kamra.hk_assignment.approve_plan", { plan: current }, "Plan approved.")}>
                  <CheckCircle2 className="size-4" /> {t("Approve")}
                </Button>
              )}
              {canEdit && current && status === "Approved" && (
                <Button variant="outline" disabled={busy}
                  onClick={() => run("kamra.hk_assignment.end_plan", { plan: current }, "Plan ended.")}>
                  <Square className="size-4" /> {t("End plan")}
                </Button>
              )}
              {canEdit && current && (
                <Button variant="ghost" disabled={busy}
                  onClick={() => run("kamra.hk_assignment.copy_plan",
                    { plan: current, from_date: addDays(head.to_date, 1) }, "Copied as a new draft.")}>
                  <Copy className="size-4" /> {t("Copy to the next period")}
                </Button>
              )}
            </div>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr className="bg-zinc-200 text-xs text-zinc-700">
                  <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Section / group")}</th>
                  <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Staff")}</th>
                  <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Shift")}</th>
                  {DAYS.map((d) => (
                    <th key={d} className="border border-zinc-900 px-1 py-1.5">{t(DAY_LABEL[d])}</th>
                  ))}
                  <th className="border border-zinc-900 px-2 py-1.5 text-start">{t("Substitute on days off")}</th>
                  <th className="border border-zinc-900 px-1 py-1.5" />
                </tr>
              </thead>
              <tbody>
                {lines.map((l) => {
                  const off = DAY_OF[staffById.get(l.staff ?? "")?.day_off ?? ""]
                  return (
                    <tr key={l.key} className={l.supervision_group ? "bg-zinc-100" : ""}>
                      <td className="whitespace-nowrap border border-zinc-900 px-2 py-1 font-medium">
                        {l.supervision_group && <span className="me-1 text-xs text-zinc-500">{t("Supervisor")} ·</span>}
                        <bdi>{label(l)}</bdi>
                      </td>
                      <td className="min-w-40 border border-zinc-900 px-1 py-1">{staffSelect(l, "staff")}</td>
                      <td className="border border-zinc-900 px-1 py-1">
                        <select disabled={locked} value={l.shift ?? ""}
                          onChange={(e) => patch(l.key, { shift: e.target.value || null })}
                          className="rounded border border-zinc-300 bg-white px-1.5 py-1 text-sm">
                          {data.shifts.map((s) => (
                            <option key={s.name} value={s.name}>{s.shift_name}</option>
                          ))}
                        </select>
                      </td>
                      {DAYS.map((d) => {
                        const on = Number(l[d] ?? 1) === 1 && off !== d
                        return (
                          <td key={d} className="border border-zinc-900 p-0 text-center">
                            <button
                              disabled={locked || off === d}
                              title={off === d ? t("Weekly day off") : ""}
                              onClick={() => patch(l.key, { [d]: Number(l[d] ?? 1) === 1 ? 0 : 1 })}
                              className={cn("h-8 w-full text-xs",
                                on ? "bg-zinc-800 text-white" : "bg-white text-zinc-400",
                                off === d && "bg-zinc-300 text-zinc-600")}
                            >
                              {off === d ? t("Rest day") : on ? "✓" : "—"}
                            </button>
                          </td>
                        )
                      })}
                      <td className="min-w-40 border border-zinc-900 px-1 py-1">{staffSelect(l, "substitute")}</td>
                      <td className="border border-zinc-900 px-1 py-1 text-center">
                        {!locked && (
                          <button className="text-xs text-zinc-600 underline" onClick={() => addShift(l)}
                            title={t("Add another shift for this section")}>
                            {t("+ shift")}
                          </button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            <p className="p-3 text-xs text-zinc-500">
              {t("A person's weekly day off is never scheduled; the substitute covers it. Rows with nobody are not saved.")}
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}

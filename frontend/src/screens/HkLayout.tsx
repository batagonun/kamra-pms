/*  Housekeeping layout: the Executive Housekeeper's map of the property -
    floors and their rooms sections, the public areas and outlets, the
    supervision groups - built in Settings and shown in the Housekeeping
    module. kamra.hk_layout holds the rules; edits of single records go
    through the configured screens linked at the top. */

import { useCallback, useEffect, useMemo, useState } from "react"
import { Link } from "react-router-dom"
import { Layers, MapPinned, RefreshCw, Sparkles, Users } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card"
import { cn } from "../lib/utils"
import { sortFloors, type FloorOrder } from "../lib/floors"
import { useT } from "../lib/i18n"
import { useAuth } from "../lib/auth"

interface LayoutRoom {
  name: string
  room_number: string
  room_type: string
  floor: string | null
  housekeeping_status: string
  occupancy_status: string
}
interface LayoutArea {
  name: string
  area_name: string
  area_category: string
  floor_name: string | null
  section: string | null
  linked_doctype: string | null
  linked_name: string | null
  disabled: number
}
interface LayoutSection {
  name: string
  section_code: string
  section_name: string | null
  section_type: "Rooms" | "Areas"
  floor_name: string | null
  floors: string[]
  supervision_group: string | null
  disabled: number
  rooms: LayoutRoom[]
  areas: LayoutArea[]
}
interface LayoutGroup {
  name: string
  group_name: string
  group_type: string
  supervisor_name: string | null
}
interface Layout {
  floors: FloorOrder[]
  sections: LayoutSection[]
  groups: LayoutGroup[]
  areas: LayoutArea[]
  unassigned_rooms: LayoutRoom[]
  counts: Record<string, number>
}

/** VC / VD / OC / OD, the codes every housekeeper reads. */
export function roomCode(r: Pick<LayoutRoom, "housekeeping_status" | "occupancy_status">) {
  if (r.housekeeping_status === "Out of Order") return "OOO"
  const occ = r.occupancy_status === "Occupied" ? "O" : "V"
  return occ + (r.housekeeping_status === "Dirty" ? "D" : "C")
}
const codeTone: Record<string, string> = {
  VC: "bg-white text-zinc-800 border-zinc-300",
  VD: "bg-zinc-300 text-zinc-900 border-zinc-400",
  OC: "bg-zinc-100 text-zinc-800 border-zinc-300",
  OD: "bg-zinc-200 text-zinc-900 border-zinc-400",
  OOO: "bg-zinc-900 text-white border-zinc-900",
}

const EDITORS = ["Executive Housekeeper", "Hotel Admin", "System Manager", "Administrator"]

export default function HkLayout() {
  const { t } = useT()
  const { roles } = useAuth()
  const canEdit = (roles ?? []).some((r: string) => EDITORS.includes(r))
  const [data, setData] = useState<Layout | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [target, setTarget] = useState("")
  const [size, setSize] = useState(14)

  const load = useCallback(() => {
    call<Layout>("kamra.hk_layout.get_layout", { property: getCurrentProperty() })
      .then((d) => {
        setData(d)
        setError(null)
      })
      .catch((e) => setError(serverError(e)))
  }, [])
  useEffect(load, [load])

  async function run(method: string, params: Record<string, unknown>) {
    setBusy(true)
    try {
      await call(method, params)
      setPicked(new Set())
      load()
    } catch (e) {
      setError(serverError(e))
    } finally {
      setBusy(false)
    }
  }

  const floors = useMemo(
    () => (data ? sortFloors(data.floors.map((f) => f.name), data.floors) : []),
    [data],
  )
  const roomSections = (data?.sections ?? []).filter((s) => s.section_type === "Rooms")
  const areaSections = (data?.sections ?? []).filter((s) => s.section_type === "Areas")
  const groupName = (g: string | null) =>
    data?.groups.find((x) => x.name === g)?.group_name ?? t("No group")
  const looseAreas = (data?.areas ?? []).filter((a) => !a.section)

  function toggle(room: string) {
    if (!canEdit) return
    setPicked((p) => {
      const n = new Set(p)
      if (n.has(room)) n.delete(room)
      else n.add(room)
      return n
    })
  }

  const chip = (r: LayoutRoom) => {
    const code = roomCode(r)
    return (
      <button
        key={r.name}
        type="button"
        onClick={() => toggle(r.name)}
        title={`${r.room_number} · ${r.room_type} · ${code}`}
        className={cn(
          "rounded border px-1.5 py-0.5 font-mono text-[11px] leading-4",
          codeTone[code],
          picked.has(r.name) && "ring-2 ring-brand-600 ring-offset-1",
          canEdit ? "cursor-pointer" : "cursor-default",
        )}
        dir="ltr"
      >
        {r.room_number} {code}
      </button>
    )
  }

  if (error && !data) return <div className="p-6 text-sm text-rose-700">{error}</div>
  if (!data) return <div className="p-6 text-sm text-zinc-500">{t("Loading...")}</div>

  const c = data.counts
  const needsDefaults = canEdit && (c.grades === 0 || c.shifts === 0)

  return (
    <div className="space-y-4 p-4 md:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">{t("Housekeeping layout")}</h1>
          <p className="text-sm text-zinc-500">
            {t("The housekeeping map of the property: floors, sections, public areas and outlets, and who supervises them.")}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={load} disabled={busy}>
            <RefreshCw className="size-4" /> {t("Refresh")}
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap gap-2 text-sm">
        {[
          ["/hk-sections", "Sections", c.sections],
          ["/hk-areas", "Public areas and outlets", c.areas],
          ["/hk-area-schedules", "Area cleaning schedules", null],
          ["/hk-groups", "Supervision groups", c.groups],
          ["/hk-staff", "Housekeeping staff", c.staff],
          ["/hk-grades", "Housekeeping grades", c.grades],
          ["/hk-shifts", "Housekeeping shifts", c.shifts],
          ["/hk-buildings", "Buildings", null],
        ].map(([to, label, n]) => (
          <Link
            key={to as string}
            to={to as string}
            className="rounded-lg border border-zinc-300 bg-white px-3 py-1.5 hover:bg-zinc-50"
          >
            {t(label as string)}
            {n !== null && <span className="ms-1.5 text-zinc-500">({n as number})</span>}
          </Link>
        ))}
      </div>

      {needsDefaults && (
        <Card>
          <CardContent className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
            <span>{t("Start with the standard housekeeping grades (Executive Housekeeper to Room Attendant) and the three shifts. You can change them after.")}</span>
            <Button
             
              disabled={busy}
              onClick={() => run("kamra.hk_layout.ensure_defaults", { property: getCurrentProperty() })}
            >
              <Sparkles className="size-4" /> {t("Create standard grades and shifts")}
            </Button>
          </CardContent>
        </Card>
      )}

      {error && <div className="rounded border border-rose-300 bg-rose-50 p-2 text-sm text-rose-800">{error}</div>}

      <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
        {[
          ["Rooms", c.rooms],
          ["Rooms without a section", c.unassigned],
          ["Sections", c.sections],
          ["Active staff", c.staff],
        ].map(([label, n]) => (
          <div key={label as string} className="rounded-lg border border-zinc-300 bg-white p-3">
            <div className="text-zinc-500">{t(label as string)}</div>
            <div className="text-lg font-semibold">{n as number}</div>
          </div>
        ))}
      </div>

      {canEdit && picked.size > 0 && (
        <div className="sticky top-0 z-10 flex flex-wrap items-center gap-2 rounded-lg border border-zinc-400 bg-zinc-50 p-2 text-sm">
          <span>{t("{n} rooms selected", { n: picked.size })}</span>
          <select
            className="rounded border border-zinc-300 bg-white px-2 py-1"
            value={target}
            onChange={(e) => setTarget(e.target.value)}
          >
            <option value="">{t("Move to section...")}</option>
            {roomSections.map((s) => (
              <option key={s.name} value={s.name}>
                {s.section_code}
              </option>
            ))}
          </select>
          <Button
           
            disabled={!target || busy}
            onClick={() => run("kamra.hk_layout.assign_rooms", { section: target, rooms: [...picked] })}
          >
            {t("Move")}
          </Button>
          <Button
           
            variant="outline"
            disabled={busy}
            onClick={() => run("kamra.hk_layout.unassign_rooms", { rooms: [...picked] })}
          >
            {t("Take out of section")}
          </Button>
          <Button variant="ghost" onClick={() => setPicked(new Set())}>
            {t("Clear")}
          </Button>
        </div>
      )}

      {floors.map((floor) => {
        const secs = roomSections.filter(
          (s) => s.floors.includes(floor) || (!s.floors.length && s.floor_name === floor),
        )
        const loose = data.unassigned_rooms.filter((r) => r.floor === floor)
        if (!secs.length && !loose.length) return null
        return (
          <Card key={floor}>
            <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 border-b border-zinc-200 py-2">
              <CardTitle className="flex items-center gap-2 text-base">
                <Layers className="size-4" /> {t("Floor {floor}", { floor })}
              </CardTitle>
              {canEdit && loose.length > 0 && (
                <div className="flex items-center gap-2 text-sm">
                  <span className="text-zinc-500">{t("Rooms per section")}</span>
                  <input
                    type="number"
                    min={4}
                    max={40}
                    value={size}
                    onChange={(e) => setSize(Number(e.target.value) || 14)}
                    className="w-16 rounded border border-zinc-300 px-2 py-0.5"
                  />
                  <Button
                   
                    variant="outline"
                    disabled={busy}
                    onClick={() =>
                      run("kamra.hk_layout.create_floor_sections", {
                        property: getCurrentProperty(),
                        floor,
                        rooms_per_section: size,
                      })
                    }
                  >
                    {t("Make sections from the free rooms")}
                  </Button>
                </div>
              )}
            </CardHeader>
            <CardContent className="grid gap-2 py-3 sm:grid-cols-2 lg:grid-cols-3">
              {secs.map((s) => (
                <div key={s.name} className={cn("rounded-lg border border-zinc-400 p-2", !!s.disabled && "opacity-50")}>
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="font-semibold" dir="ltr">{s.section_code}</span>
                    <span className="text-xs text-zinc-500">
                      {t("{n} rooms", { n: s.rooms.length })} · {groupName(s.supervision_group)}
                    </span>
                  </div>
                  {s.floors.length > 1 && (
                    <div className="text-xs text-zinc-500">{t("Floors {floors}", { floors: s.floors.join(", ") })}</div>
                  )}
                  <div className="mt-1.5 flex flex-wrap gap-1">{s.rooms.map(chip)}</div>
                </div>
              ))}
              {loose.length > 0 && (
                <div className="rounded-lg border border-dashed border-zinc-400 p-2">
                  <div className="text-sm font-medium">{t("Rooms without a section")}</div>
                  <div className="mt-1.5 flex flex-wrap gap-1">{loose.map(chip)}</div>
                </div>
              )}
            </CardContent>
          </Card>
        )
      })}

      <Card>
        <CardHeader className="border-b border-zinc-200 py-2">
          <CardTitle className="flex items-center gap-2 text-base">
            <MapPinned className="size-4" /> {t("Public areas and outlets")}
          </CardTitle>
        </CardHeader>
        <CardContent className="grid gap-2 py-3 sm:grid-cols-2 lg:grid-cols-3">
          {areaSections.map((s) => (
            <div key={s.name} className={cn("rounded-lg border border-zinc-400 p-2", !!s.disabled && "opacity-50")}>
              <div className="flex items-baseline justify-between gap-2">
                <span className="font-semibold">{s.section_code}{s.section_name ? ` · ${s.section_name}` : ""}</span>
                <span className="text-xs text-zinc-500">{groupName(s.supervision_group)}</span>
              </div>
              <ul className="mt-1 space-y-0.5 text-sm">
                {s.areas.map((a) => (
                  <li key={a.name} className={cn(!!a.disabled && "line-through opacity-60")}>
                    {a.area_name} <span className="text-xs text-zinc-500">· {t(a.area_category)}</span>
                  </li>
                ))}
                {!s.areas.length && <li className="text-xs text-zinc-500">{t("No areas yet")}</li>}
              </ul>
            </div>
          ))}
          {looseAreas.length > 0 && (
            <div className="rounded-lg border border-dashed border-zinc-400 p-2">
              <div className="text-sm font-medium">{t("Areas without a section")}</div>
              <ul className="mt-1 space-y-0.5 text-sm">
                {looseAreas.map((a) => (
                  <li key={a.name}>
                    {a.area_name} <span className="text-xs text-zinc-500">· {t(a.area_category)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {!areaSections.length && !looseAreas.length && (
            <p className="text-sm text-zinc-500">
              {t("Add the lobby, public restrooms, restaurants, halls and other places housekeeping cleans in Public areas and outlets.")}
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b border-zinc-200 py-2">
          <CardTitle className="flex items-center gap-2 text-base">
            <Users className="size-4" /> {t("Supervision groups")}
          </CardTitle>
        </CardHeader>
        <CardContent className="py-3">
          {data.groups.length ? (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-start text-zinc-500">
                  <th className="py-1 text-start font-medium">{t("Group")}</th>
                  <th className="py-1 text-start font-medium">{t("Type")}</th>
                  <th className="py-1 text-start font-medium">{t("Supervisor")}</th>
                  <th className="py-1 text-start font-medium">{t("Sections")}</th>
                </tr>
              </thead>
              <tbody>
                {data.groups.map((g) => {
                  const secs = data.sections.filter((s) => s.supervision_group === g.name)
                  return (
                    <tr key={g.name} className="border-t border-zinc-200">
                      <td className="py-1">{g.group_name}</td>
                      <td className="py-1">{t(g.group_type)}</td>
                      <td className="py-1">{g.supervisor_name ?? "—"}</td>
                      <td className="py-1" dir="ltr">{secs.map((s) => s.section_code).join(", ") || "—"}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          ) : (
            <p className="text-sm text-zinc-500">{t("No supervision groups yet.")}</p>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

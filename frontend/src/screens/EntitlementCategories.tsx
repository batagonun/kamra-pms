/** Guest categories: the one list every part of KAMRA reads. Add a category
 *  (it starts proposed), approve it (a second person, or WAFY where WAFY
 *  approves the prices), edit it, link it to hotels, rate plans and contract
 *  parties, disable it at one hotel or at all of them and enable it again,
 *  and see who did what. A category once used is disabled, never deleted. */

import { useCallback, useEffect, useState } from "react"
import { Tags } from "lucide-react"
import { call, getCurrentProperty } from "../lib/api"
import { useT } from "../lib/i18n"
import { serverError } from "../lib/resource"
import { Button } from "../components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card"

const inputCls =
  "w-full rounded-lg border border-zinc-300 bg-white px-3 py-1.5 text-sm " +
  "focus:outline-2 focus:outline-offset-1 focus:outline-brand-600"

const KINDS = ["Entitlement", "Contract", "Historic"] as const
const RULES = ["Base", "Derived", "Independent", "Contract", "None"] as const

interface HotelRow {
  property: string
  status: "Active" | "Disabled"
  reason: string | null
  changed_by: string | null
  changed_on: string
}

interface Category {
  name: string
  code: string
  category_name: string
  abbr: string | null
  kind: (typeof KINDS)[number]
  pricing_rule: (typeof RULES)[number]
  derived_from: string | null
  default_discount_bp: number
  status: "Approved" | "Proposed" | "Disabled"
  source: "Local" | "WAFY"
  eligibility: string | null
  requires_proof: 0 | 1
  allows_package_meal_discount: 0 | 1
  allows_extras_discount: 0 | 1
  sort_order: number
  notes: string | null
  proposed_by: string | null
  approved_by: string | null
  status_reason: string | null
  in_use: boolean
  properties: HotelRow[]
  rate_plans: string[]
  contract_parties: string[]
  sells_here?: boolean
  why_not?: string
}

interface ListResponse {
  categories: Category[]
  central: boolean
  can_manage: boolean
  can_approve: boolean
}

interface HistoryRow {
  action_type: string
  actor: string
  property: string | null
  rationale: string | null
  executed_at: string
}

type Draft = {
  isNew: boolean
  code: string
  category_name: string
  abbr: string
  kind: Category["kind"]
  pricing_rule: Category["pricing_rule"]
  derived_from: string
  discount_pct: string
  eligibility: string
  requires_proof: boolean
  allows_package_meal_discount: boolean
  allows_extras_discount: boolean
  rate_plans: string[]
  contract_parties: string[]
  notes: string
}

const blank = (): Draft => ({
  isNew: true,
  code: "",
  category_name: "",
  abbr: "",
  kind: "Entitlement",
  pricing_rule: "Independent",
  derived_from: "",
  discount_pct: "0",
  eligibility: "",
  requires_proof: false,
  allows_package_meal_discount: false,
  allows_extras_discount: false,
  rate_plans: [],
  contract_parties: [],
  notes: "",
})

const fromCategory = (c: Category): Draft => ({
  isNew: false,
  code: c.code,
  category_name: c.category_name,
  abbr: c.abbr || "",
  kind: c.kind,
  pricing_rule: c.pricing_rule,
  derived_from: c.derived_from || "",
  discount_pct: String((c.default_discount_bp || 0) / 100),
  eligibility: c.eligibility || "",
  requires_proof: !!c.requires_proof,
  allows_package_meal_discount: !!c.allows_package_meal_discount,
  allows_extras_discount: !!c.allows_extras_discount,
  rate_plans: c.rate_plans,
  contract_parties: c.contract_parties,
  notes: c.notes || "",
})

/** An action that needs a reason before it runs. */
type Pending =
  | { kind: "disable"; code: string }
  | { kind: "enable"; code: string }
  | { kind: "hotel-off"; code: string }

export default function EntitlementCategories() {
  const { t } = useT()
  const property = getCurrentProperty()
  const [data, setData] = useState<ListResponse | null>(null)
  const [plans, setPlans] = useState<{ name: string; rate_plan_name: string }[]>([])
  const [parties, setParties] = useState<{ name: string; company_name: string }[]>([])
  const [form, setForm] = useState<Draft | null>(null)
  const [pending, setPending] = useState<Pending | null>(null)
  const [reason, setReason] = useState("")
  const [history, setHistory] = useState<{ code: string; rows: HistoryRow[] } | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    call<ListResponse>("kamra.entitlement_categories.categories", { property: property || null })
      .then((r) => {
        setData(r)
        setErr(null)
      })
      .catch((e) => setErr(serverError(e)))
  }, [property])

  useEffect(() => {
    load()
    if (property) {
      call<{ name: string; rate_plan_name: string }[]>("frappe.client.get_list", {
        doctype: "Rate Plan",
        filters: { property },
        fields: ["name", "rate_plan_name"],
        limit_page_length: 500,
      })
        .then(setPlans)
        .catch(() => setPlans([]))
    }
    call<{ name: string; company_name: string }[]>("frappe.client.get_list", {
      doctype: "Corporate Account",
      fields: ["name", "company_name"],
      limit_page_length: 500,
    })
      .then(setParties)
      .catch(() => setParties([]))
  }, [load, property])

  async function run(fn: () => Promise<unknown>, done: string) {
    setBusy(true)
    setErr(null)
    setNote(null)
    try {
      await fn()
      setNote(done)
      load()
      if (history) showHistory(history.code)
    } catch (e) {
      setErr(serverError(e))
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    if (!form) return
    const derived = form.pricing_rule === "Derived"
    const payload = {
      new: form.isNew ? 1 : 0,
      code: form.code.trim().toUpperCase(),
      category_name: form.category_name.trim(),
      abbr: form.abbr.trim() || null,
      kind: form.kind,
      pricing_rule: form.pricing_rule,
      derived_from: derived ? form.derived_from || null : null,
      default_discount_bp: derived ? Math.round(Number(form.discount_pct || 0) * 100) : 0,
      eligibility: form.eligibility.trim() || null,
      requires_proof: form.requires_proof ? 1 : 0,
      allows_package_meal_discount: form.allows_package_meal_discount ? 1 : 0,
      allows_extras_discount: form.allows_extras_discount ? 1 : 0,
      rate_plans: form.rate_plans,
      contract_parties: form.kind === "Contract" ? form.contract_parties : [],
      notes: form.notes.trim() || null,
    }
    await run(async () => {
      await call("kamra.entitlement_categories.save_category", { data: JSON.stringify(payload) })
      setForm(null)
    }, form.isNew ? t("Category proposed. A second person approves it.") : t("Category saved."))
  }

  async function confirmPending() {
    if (!pending) return
    const p = pending
    const why = reason.trim()
    await run(async () => {
      if (p.kind === "disable") {
        await call("kamra.entitlement_categories.disable_category", { code: p.code, reason: why })
      } else if (p.kind === "enable") {
        await call("kamra.entitlement_categories.enable_category", { code: p.code, reason: why })
      } else {
        await call("kamra.entitlement_categories.set_hotel_status", {
          code: p.code,
          property,
          status: "Disabled",
          reason: why,
        })
      }
      setPending(null)
      setReason("")
    }, t("Done."))
  }

  function showHistory(code: string) {
    call<HistoryRow[]>("kamra.entitlement_categories.category_history", { code })
      .then((rows) => setHistory({ code, rows }))
      .catch((e) => setErr(serverError(e)))
  }

  const cats = data?.categories || []
  const here = (c: Category) => c.properties.find((r) => r.property === property)

  const statusText = (s: Category["status"]) =>
    s === "Approved" ? t("Approved") : s === "Proposed" ? t("Proposed") : t("Disabled")

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-4 sm:p-6" data-testid="categories-screen">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-zinc-900">
            <Tags className="size-5 text-zinc-500" aria-hidden />
            {t("Guest categories")}
          </h1>
          <p className="mt-1 max-w-3xl text-sm text-zinc-500">
            {t(
              "The one list of guest categories that bookings, the front desk, bills, the night audit, reports and WAFY read. A new category starts proposed until a second person approves it. A category once used is disabled, never deleted.",
            )}
          </p>
          {data?.central && (
            <p className="mt-2 max-w-3xl rounded-lg border border-zinc-300 bg-zinc-50 px-3 py-2 text-sm text-zinc-700">
              {t(
                "WAFY approves the prices and the categories. A category proposed here arrives approved with WAFY's next catalogue. Here you can disable or enable a category at this hotel.",
              )}
            </p>
          )}
        </div>
        {data?.can_manage && !form && (
          <Button data-testid="category-add" onClick={() => setForm(blank())}>
            {t("Add category")}
          </Button>
        )}
      </div>

      {err && (
        <p role="alert" data-testid="category-error" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-800">
          {err}
        </p>
      )}
      {note && (
        <p data-testid="category-note" className="rounded-lg bg-zinc-100 px-3 py-2 text-sm text-zinc-800">
          {note}
        </p>
      )}

      {form && (
        <Card data-testid="category-form">
          <CardHeader>
            <CardTitle>{form.isNew ? t("New category") : t("Edit category {code}", { code: form.code })}</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-3 sm:grid-cols-2">
            <label className="text-sm">
              {t("Code")}
              <input
                data-testid="category-code"
                className={inputCls}
                value={form.code}
                disabled={!form.isNew}
                onChange={(e) => setForm({ ...form, code: e.target.value.toUpperCase() })}
              />
            </label>
            <label className="text-sm">
              {t("Name")}
              <input
                data-testid="category-name"
                className={inputCls}
                value={form.category_name}
                onChange={(e) => setForm({ ...form, category_name: e.target.value })}
              />
            </label>
            <label className="text-sm">
              {t("Short name")}
              <input className={inputCls} value={form.abbr} onChange={(e) => setForm({ ...form, abbr: e.target.value })} />
            </label>
            <label className="text-sm">
              {t("Kind")}
              <select
                data-testid="category-kind"
                className={inputCls}
                value={form.kind}
                onChange={(e) => setForm({ ...form, kind: e.target.value as Draft["kind"] })}
              >
                {KINDS.map((k) => (
                  <option key={k} value={k}>
                    {k === "Entitlement" ? t("Entitlement") : k === "Contract" ? t("Contract") : t("Historic")}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-sm">
              {t("Pricing rule")}
              <select
                data-testid="category-rule"
                className={inputCls}
                value={form.pricing_rule}
                onChange={(e) => setForm({ ...form, pricing_rule: e.target.value as Draft["pricing_rule"] })}
              >
                {RULES.map((r) => (
                  <option key={r} value={r}>
                    {r === "Base"
                      ? t("Base prices of the hotel")
                      : r === "Derived"
                        ? t("A discount on another category")
                        : r === "Independent"
                          ? t("Its own prices")
                          : r === "Contract"
                            ? t("Prices of its contract")
                            : t("No prices of its own")}
                  </option>
                ))}
              </select>
            </label>
            {form.pricing_rule === "Derived" && (
              <>
                <label className="text-sm">
                  {t("Derived from")}
                  <select
                    data-testid="category-derived-from"
                    className={inputCls}
                    value={form.derived_from}
                    onChange={(e) => setForm({ ...form, derived_from: e.target.value })}
                  >
                    <option value="">-</option>
                    {cats
                      .filter((c) => c.code !== form.code)
                      .map((c) => (
                        <option key={c.code} value={c.code}>
                          {c.code} · {c.category_name}
                        </option>
                      ))}
                  </select>
                </label>
                <label className="text-sm">
                  {t("Discount %")}
                  <input
                    data-testid="category-discount"
                    className={inputCls}
                    inputMode="decimal"
                    value={form.discount_pct}
                    onChange={(e) => setForm({ ...form, discount_pct: e.target.value })}
                  />
                </label>
              </>
            )}
            <label className="text-sm sm:col-span-2">
              {t("Eligibility conditions")}
              <textarea
                data-testid="category-eligibility"
                className={inputCls}
                rows={2}
                value={form.eligibility}
                onChange={(e) => setForm({ ...form, eligibility: e.target.value })}
              />
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={form.requires_proof}
                onChange={(e) => setForm({ ...form, requires_proof: e.target.checked })}
              />
              {t("Proof is checked at the desk")}
            </label>
            {form.pricing_rule === "Derived" && (
              <div className="space-y-1 text-sm">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={form.allows_package_meal_discount}
                    onChange={(e) => setForm({ ...form, allows_package_meal_discount: e.target.checked })}
                  />
                  {t("Its discount may extend to the package meals")}
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={form.allows_extras_discount}
                    onChange={(e) => setForm({ ...form, allows_extras_discount: e.target.checked })}
                  />
                  {t("Its discount may extend to the extra bed and child")}
                </label>
              </div>
            )}
            <fieldset className="text-sm sm:col-span-2">
              <legend className="mb-1">{t("Rate plans (none ticked: any plan of the hotel)")}</legend>
              <div className="flex flex-wrap gap-3">
                {plans.map((p) => (
                  <label key={p.name} className="flex items-center gap-1">
                    <input
                      type="checkbox"
                      checked={form.rate_plans.includes(p.name)}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          rate_plans: e.target.checked
                            ? [...form.rate_plans, p.name]
                            : form.rate_plans.filter((x) => x !== p.name),
                        })
                      }
                    />
                    {p.rate_plan_name}
                  </label>
                ))}
              </div>
            </fieldset>
            {form.kind === "Contract" && (
              <fieldset className="text-sm sm:col-span-2">
                <legend className="mb-1">{t("Contract parties (none ticked: any party)")}</legend>
                <div className="flex flex-wrap gap-3">
                  {parties.map((p) => (
                    <label key={p.name} className="flex items-center gap-1">
                      <input
                        type="checkbox"
                        checked={form.contract_parties.includes(p.name)}
                        onChange={(e) =>
                          setForm({
                            ...form,
                            contract_parties: e.target.checked
                              ? [...form.contract_parties, p.name]
                              : form.contract_parties.filter((x) => x !== p.name),
                          })
                        }
                      />
                      {p.company_name}
                    </label>
                  ))}
                </div>
              </fieldset>
            )}
            <div className="flex gap-2 sm:col-span-2">
              <Button data-testid="category-save" disabled={busy} onClick={save}>
                {form.isNew ? t("Propose") : t("Save")}
              </Button>
              <Button variant="outline" onClick={() => setForm(null)}>
                {t("Cancel")}
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {pending && (
        <Card data-testid="category-reason">
          <CardContent className="space-y-2 pt-4">
            <p className="text-sm">
              {pending.kind === "disable"
                ? t("Why is {code} disabled at every hotel?", { code: pending.code })
                : pending.kind === "enable"
                  ? t("Why is {code} enabled again?", { code: pending.code })
                  : t("Why is {code} disabled at this hotel?", { code: pending.code })}
            </p>
            <input
              data-testid="category-reason-input"
              className={inputCls}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
            <div className="flex gap-2">
              <Button data-testid="category-reason-confirm" disabled={busy} onClick={confirmPending}>
                {t("Confirm")}
              </Button>
              <Button variant="outline" onClick={() => setPending(null)}>
                {t("Cancel")}
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      <div className="overflow-x-auto rounded-lg border border-zinc-300">
        <table className="w-full text-sm" data-testid="category-table">
          <thead className="bg-zinc-100 text-start">
            <tr>
              <th className="px-3 py-2 text-start">{t("Code")}</th>
              <th className="px-3 py-2 text-start">{t("Name")}</th>
              <th className="px-3 py-2 text-start">{t("Kind")}</th>
              <th className="px-3 py-2 text-start">{t("Pricing rule")}</th>
              <th className="px-3 py-2 text-start">{t("Status")}</th>
              <th className="px-3 py-2 text-start">{t("At this hotel")}</th>
              <th className="px-3 py-2 text-start">{t("Actions")}</th>
            </tr>
          </thead>
          <tbody>
            {cats.map((c) => {
              const row = here(c)
              const local = c.source !== "WAFY"
              return (
                <tr key={c.code} data-testid={`category-row-${c.code}`} className="border-t border-zinc-200 align-top">
                  <td className="px-3 py-2 font-mono">{c.code}</td>
                  <td className="px-3 py-2">
                    {c.category_name}
                    {c.eligibility && <div className="text-xs text-zinc-500">{c.eligibility}</div>}
                  </td>
                  <td className="px-3 py-2">{c.kind}</td>
                  <td className="px-3 py-2">
                    {c.pricing_rule}
                    {c.pricing_rule === "Derived" &&
                      ` · ${c.derived_from} −${(c.default_discount_bp || 0) / 100}%`}
                  </td>
                  <td className="px-3 py-2" data-testid={`category-status-${c.code}`}>
                    {statusText(c.status)}
                    {c.source === "WAFY" && <span className="ms-1 text-xs text-zinc-500">({t("from WAFY")})</span>}
                    {c.in_use && <div className="text-xs text-zinc-500">{t("In use")}</div>}
                  </td>
                  <td className="px-3 py-2" data-testid={`category-here-${c.code}`}>
                    {c.sells_here ? t("Sold here") : c.why_not || t("Not sold here")}
                  </td>
                  <td className="space-x-1 space-y-1 px-3 py-2 rtl:space-x-reverse">
                    {data?.can_manage && (local || !data.central) && (
                      <Button variant="outline" onClick={() => setForm(fromCategory(c))}>
                        {t("Edit")}
                      </Button>
                    )}
                    {data?.can_approve && c.status === "Proposed" && !data.central && (
                      <Button
                       
                        data-testid={`category-approve-${c.code}`}
                        disabled={busy}
                        onClick={() =>
                          run(
                            () => call("kamra.entitlement_categories.approve_category", { code: c.code }),
                            t("Category approved."),
                          )
                        }
                      >
                        {t("Approve")}
                      </Button>
                    )}
                    {data?.can_manage && local && c.status !== "Disabled" && (
                      <Button
                       
                        variant="outline"
                        data-testid={`category-disable-${c.code}`}
                        onClick={() => setPending({ kind: "disable", code: c.code })}
                      >
                        {t("Disable")}
                      </Button>
                    )}
                    {data?.can_manage && local && c.status === "Disabled" && (
                      <Button
                       
                        variant="outline"
                        data-testid={`category-enable-${c.code}`}
                        onClick={() => setPending({ kind: "enable", code: c.code })}
                      >
                        {t("Enable again")}
                      </Button>
                    )}
                    {data?.can_manage && property && row?.status !== "Disabled" && (
                      <Button
                       
                        variant="outline"
                        data-testid={`category-hotel-off-${c.code}`}
                        onClick={() => setPending({ kind: "hotel-off", code: c.code })}
                      >
                        {t("Disable at this hotel")}
                      </Button>
                    )}
                    {data?.can_manage && property && row?.status === "Disabled" && (
                      <Button
                       
                        variant="outline"
                        data-testid={`category-hotel-on-${c.code}`}
                        disabled={busy}
                        onClick={() =>
                          run(
                            () =>
                              call("kamra.entitlement_categories.set_hotel_status", {
                                code: c.code,
                                property,
                                status: "Active",
                              }),
                            t("Done."),
                          )
                        }
                      >
                        {t("Enable at this hotel")}
                      </Button>
                    )}
                    {data?.can_manage && !c.in_use && local && (
                      <Button
                       
                        variant="outline"
                        data-testid={`category-delete-${c.code}`}
                        disabled={busy}
                        onClick={() =>
                          run(
                            () => call("kamra.entitlement_categories.delete_category", { code: c.code }),
                            t("Category removed."),
                          )
                        }
                      >
                        {t("Delete")}
                      </Button>
                    )}
                    <Button
                     
                      variant="ghost"
                      data-testid={`category-history-${c.code}`}
                      onClick={() => showHistory(c.code)}
                    >
                      {t("History")}
                    </Button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {history && (
        <Card data-testid="category-history">
          <CardHeader>
            <CardTitle>{t("History of {code}", { code: history.code })}</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="space-y-1 text-sm">
              {history.rows.map((h, i) => (
                <li key={i} data-testid="category-history-row">
                  <span className="font-mono text-xs text-zinc-500">{h.executed_at.slice(0, 16)}</span>{" "}
                  {h.action_type.replace("entitlement_category_", "")} · {h.actor}
                  {h.property ? ` · ${h.property}` : ""}
                  {h.rationale ? ` · ${h.rationale}` : ""}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  )
}

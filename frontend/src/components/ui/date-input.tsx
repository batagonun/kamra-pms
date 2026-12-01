import { forwardRef, useRef, useState, type InputHTMLAttributes, type Ref } from "react"
import { CalendarDays } from "lucide-react"
import { t, uiDateLocale, useUILanguage } from "../../lib/i18n"

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, "type">

/** Width utilities that size the field; they move to the wrapper so the
 *  field keeps its place in the layout. */
const SIZING = /^(?:[a-z0-9]+:)*(?:w-|min-w-|max-w-|flex-1$|flex-none$|grow$|shrink-0$|basis-|col-span-|self-)/

/** "1 December 2026" in the interface language, Latin digits. */
export function fmtInputDate(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
  if (!m) return iso
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  return d.toLocaleDateString(uiDateLocale("en-GB"), { day: "numeric", month: "long", year: "numeric" })
}

/**
 * A date field. In Arabic, Chrome draws its own half-translated template
 * ("يوم/شهر/yyyy") in the wrong order, so the field shows the date - or
 * "يوم/شهر/سنة" - itself, and a click opens the calendar. Other languages
 * keep the browser's field as it is.
 */
export const DateInput = forwardRef(function DateInput(
  { className = "", style, onClick, onChange, placeholder, ...rest }: Props,
  ref: Ref<HTMLInputElement>,
) {
  const lang = useUILanguage()
  const inner = useRef<HTMLInputElement | null>(null)
  const [typed, setTyped] = useState(String(rest.defaultValue ?? ""))

  const setRef = (el: HTMLInputElement | null) => {
    inner.current = el
    if (typeof ref === "function") ref(el)
    else if (ref) ref.current = el
  }

  if (lang !== "ar") {
    return (
      <input
        ref={setRef}
        type="date"
        className={className}
        style={style}
        onClick={onClick}
        onChange={onChange}
        placeholder={placeholder}
        {...rest}
      />
    )
  }

  const tokens = className.split(/\s+/).filter(Boolean)
  const sizing = tokens.filter((c) => SIZING.test(c))
  const rest_ = tokens.filter((c) => !SIZING.test(c))
  const block = sizing.some((c) => /(?:^|:)(?:w-full|flex-1|grow|basis-)/.test(c)) || rest_.includes("block")
  const value = rest.value !== undefined ? String(rest.value ?? "") : typed
  const shown = value ? fmtInputDate(value) : placeholder || t("dd/mm/yyyy")

  return (
    <span className={`relative ${block ? "flex" : "inline-flex"} ${sizing.join(" ")}`}>
      <input
        ref={setRef}
        type="date"
        lang="ar"
        className={`${rest_.join(" ")} w-full kamra-date-ar${sizing.length ? "" : " min-w-40"}`}
        style={{ ...style, color: "transparent", caretColor: "transparent" }}
        onClick={(e) => {
          try {
            e.currentTarget.showPicker?.()
          } catch {
            // older browsers: the field still opens from its calendar icon
          }
          onClick?.(e)
        }}
        onChange={(e) => {
          setTyped(e.target.value)
          onChange?.(e)
        }}
        {...rest}
      />
      <span
        aria-hidden
        className={
          "pointer-events-none absolute inset-0 flex items-center justify-between gap-2 px-2.5 text-sm " +
          (rest.disabled ? "opacity-60" : "")
        }
      >
        <span className={"truncate " + (value ? "text-zinc-900 dark:text-zinc-100" : "text-zinc-400")}>{shown}</span>
        <CalendarDays className="size-4 shrink-0 text-zinc-500" />
      </span>
    </span>
  )
})

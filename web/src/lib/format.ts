const dateTime = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
})
const dateOnly = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" })
const integer = new Intl.NumberFormat("en-US")

export const fmtInt = (n: number | null | undefined) => (n === null || n === undefined ? "—" : integer.format(n))

export const fmtDateTime = (iso: string | null | undefined) => (iso ? dateTime.format(new Date(iso)) : "—")

/** Business dates (YYYY-MM-DD) are calendar dates: format them in UTC so they never shift a day. */
export const fmtDate = (d: string | null | undefined) => (d ? dateOnly.format(new Date(`${d.slice(0, 10)}T00:00:00Z`)) : "—")

/** Money arrives as a decimal string; format without converting the amount through floating point maths. */
export function fmtMoney(amount: string | null | undefined, currency = "USD") {
  if (amount === null || amount === undefined) return "—"
  const [whole, frac = ""] = amount.split(".")
  const negative = whole.startsWith("-")
  const digits = negative ? whole.slice(1) : whole
  const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",")
  const cents = (frac + "00").slice(0, Math.max(2, frac.replace(/0+$/, "").length))
  const symbol = currency === "USD" ? "$" : `${currency} `
  return `${negative ? "-" : ""}${symbol}${grouped}.${cents}`
}

export function fmtDuration(ms: number | null | undefined) {
  if (ms === null || ms === undefined) return "—"
  if (ms < 1000) return `${ms} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`
}

export function fmtAgo(iso: string | null | undefined, now = Date.now()) {
  if (!iso) return "never"
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000))
  if (s < 60) return `${s}s ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86_400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86_400)}d ago`
}

export const humanize = (code: string) =>
  code
    .toLowerCase()
    .split("_")
    .map((w, i) => (i === 0 ? w.charAt(0).toUpperCase() + w.slice(1) : w))
    .join(" ")

export const shortId = (id: string | null | undefined) => (id ? id.replace(/^user:/, "").slice(0, 8) : "—")

export function fmtUntil(iso: string, now = Date.now()) {
  const s = Math.round((new Date(iso).getTime() - now) / 1000)
  if (s <= 0) return "expired"
  if (s < 3600) return `in ${Math.ceil(s / 60)}m`
  if (s < 86_400) return `in ${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
  return `in ${Math.floor(s / 86_400)}d`
}

// Text form of values. backend/bihive/format.py follows the same rules and both are tested
// against shared/format-cases.json, so exports match the screen.
import type { Column } from "./types";

const SYMBOLS: Record<string, string> = { USD: "$", EUR: "€", GBP: "£", INR: "₹", MXN: "MX$", BRL: "R$", CAD: "CA$", AUD: "A$" };
export const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
const formats = new Map<number, Intl.NumberFormat>();

function fixed(value: number, digits: number): string {
  let format = formats.get(digits);
  if (!format) {
    // Python rounds exact halves to the even digit.
    format = new Intl.NumberFormat("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits, roundingMode: "halfEven" } as Intl.NumberFormatOptions);
    formats.set(digits, format);
  }
  return format.format(value);
}

export function formatValue(value: unknown, unit = "", currency = "USD"): string {
  if (value === null || value === undefined) return "No value";
  if (typeof value !== "number") return String(value);
  const size = Math.abs(value);
  if (unit === "percent") return `${fixed(value * 100, size > 0 && size < 0.01 ? 2 : 1).replaceAll(",", "")}%`;
  if (unit === "currency") {
    const lead = (value < 0 ? "-" : "") + (SYMBOLS[currency] ?? `${currency} `);
    if (size >= 1e9) return `${lead}${fixed(size / 1e9, 2).replaceAll(",", "")}B`;
    if (size >= 1e6) return `${lead}${fixed(size / 1e6, 2)}M`;
    return lead + fixed(size, 0);
  }
  if (unit === "hours") return `${fixed(value, 1)} h`;
  if (unit === "days") return `${fixed(value, 1)} days`;
  if (unit === "ratio") return fixed(value, size < 0.1 ? 4 : 2);
  return fixed(value, size >= 100 || Number.isInteger(value) ? 0 : 2);
}

export function formatDate(value: string | null | undefined, grain?: string | null): string {
  if (!value) return "No date";
  const parts = /^(\d{4})-(\d\d)-(\d\d)/.exec(value);
  if (!parts) return value;
  const [year, month, day] = [Number(parts[1]), Number(parts[2]) - 1, Number(parts[3])];
  if (grain === "month") return `${MONTHS[month]} ${year}`;
  if (grain === "quarter") return `${MONTHS[month]} to ${MONTHS[(month + 2) % 12]} ${year}`;
  if (grain === "year") return month === 0 ? String(year) : `Year from ${MONTHS[month]} ${year}`;
  return `${day} ${MONTHS[month]} ${year}`;
}

export function formatCell(value: unknown, column: Column, currency = "USD"): string {
  if (value === null || value === undefined) return column.role === "measure" ? "No value" : "Not set";
  if (column.type === "date" || column.type === "datetime") return formatDate(String(value), column.grain);
  return column.role === "measure" ? formatValue(value, column.unit ?? "", currency) : String(value);
}

/** Difference between two values: points for percentages, otherwise a share. */
export function formatChange(now: number, before: number, unit: string): string {
  if (unit === "percent") {
    const points = Math.abs((now - before) * 100);
    return `${fixed(points, points < 0.1 ? 2 : 1)} pt`;
  }
  return before === 0 ? "New" : `${fixed(Math.abs((now - before) / before) * 100, 1)}%`;
}

export const UNIT_NAMES: Record<string, string> = {
  percent: "Percent", number: "Number", currency: "Currency", hours: "Hours", days: "Days", ratio: "Ratio",
};

const time = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });

export function when(value: string | null | undefined): string {
  if (!value) return "Never";
  const date = new Date(value);
  const today = new Date();
  const days = Math.round((new Date(today.toDateString()).getTime() - new Date(date.toDateString()).getTime()) / 86400000);
  if (days === 0) return `Today, ${time.format(date)}`;
  if (days === 1) return `Yesterday, ${time.format(date)}`;
  return `${date.getDate()} ${MONTHS[date.getMonth()]} ${date.getFullYear()}, ${time.format(date)}`;
}

export function fileSize(bytes: number): string {
  return bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} KB`;
}

export function periodText(period?: { last?: number | null; unit?: string; start?: string | null; end?: string | null } | null): string {
  if (!period) return "All dates";
  if (period.start && period.end) return `${formatDate(period.start)} to ${formatDate(period.end)}`;
  return period.last === 1 ? `This ${period.unit}` : `Last ${period.last} ${period.unit}s`;
}

export function initials(name: string): string {
  return name.split(/\s+/).map((part) => part[0] ?? "").slice(0, 2).join("").toUpperCase();
}

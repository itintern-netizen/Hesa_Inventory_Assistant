// All calls go to same-origin /api/*, which next.config.ts forwards to FastAPI.

export class SignedOut extends Error {}

export async function api<T>(path: string, init?: { method?: string; body?: unknown }): Promise<{ ok: boolean; status: number; data: T }> {
  const res = await fetch(path, {
    method: init?.method ?? (init?.body === undefined ? "GET" : "POST"),
    credentials: "same-origin",
    cache: "no-store",
    headers: init?.body === undefined ? undefined : { "Content-Type": "application/json" },
    body: init?.body === undefined ? undefined : JSON.stringify(init.body),
  });
  let data: T;
  try {
    data = (await res.json()) as T;
  } catch {
    data = { message: "The server could not be reached. Is the FastAPI app running?" } as T;
  }
  return { ok: res.ok, status: res.status, data };
}

const IST: Intl.DateTimeFormatOptions = { timeZone: "Asia/Kolkata" };

export function money(x: string | number | null | undefined): string {
  if (x === null || x === undefined || x === "") return "";
  return "Rs " + Number(x).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export function qty(x: string | number | null | undefined): string {
  if (x === null || x === undefined || x === "") return "";
  return Number(x).toLocaleString("en-IN", { maximumFractionDigits: 3 });
}

export function plural(unit: string, n: string | number): string {
  if (Number(n) === 1 || unit.endsWith("s")) return unit;
  return unit.endsWith("x") ? unit + "es" : unit + "s";
}

export function timeIST(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleTimeString("en-IN", { ...IST, hour: "2-digit", minute: "2-digit", hour12: false }) + " IST";
}

export function dateTimeIST(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  return (
    d.toLocaleDateString("en-IN", { ...IST, day: "2-digit", month: "short" }) +
    " " +
    d.toLocaleTimeString("en-IN", { ...IST, hour: "2-digit", minute: "2-digit", hour12: false }) +
    " IST"
  );
}

export const UNIT_NAMES: Record<string, string> = {
  bx: "box", bag: "bag", "gunny bag": "gunny bag", pcs: "piece", pk: "pack", jar: "jar", bucket: "bucket", kg: "kg", unit: "unit",
};

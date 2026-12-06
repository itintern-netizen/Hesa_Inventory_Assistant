// Head office "Pilot": shapes from FastAPI /api/head-office/pilot (migration 022). Every figure comes from
// real call records and real orders (TEST officers excluded); "no data" where there is none.

export type PilotMetric = { key: string; label: string; value: string };

export type PilotCall = {
  call_id: number;
  officer: string;
  home_warehouse: string;
  language: string;
  started: string;
  duration: string;
  ended: string;
  reconnects: number;
  turns: number;
  median_reply: string;
  slowest_reply: string;
  products: string;
  orders: string;
  input_level: string;
  noise_level: string;
  noisy_mode: string;
  asked_again: number | string;
  interruptions: number | string;
  review_result: ReviewResult | null;
  review_noise: ReviewNoise | null;
  review_text: string;
};

export type PilotReport = { from: string; to: string; metrics: PilotMetric[]; calls: PilotCall[] };

export type ReviewResult = "correct" | "wrong_product" | "wrong_quantity" | "not_understood";
export type ReviewNoise = "quiet" | "noisy";

export const RESULTS: { value: ReviewResult; label: string }[] = [
  { value: "correct", label: "Correct" },
  { value: "wrong_product", label: "Wrong product" },
  { value: "wrong_quantity", label: "Wrong quantity" },
  { value: "not_understood", label: "Not understood" },
];

export const NOISE: { value: ReviewNoise; label: string }[] = [
  { value: "quiet", label: "Quiet" },
  { value: "noisy", label: "Noisy" },
];

/** YYYY-MM-DD in India time, `days` before today. */
export function istDate(daysAgo = 0): string {
  const d = new Date(Date.now() + 330 * 60_000 - daysAgo * 86_400_000);
  return d.toISOString().slice(0, 10);
}

export function rangeQuery(from: string, to: string): string {
  return `?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`;
}

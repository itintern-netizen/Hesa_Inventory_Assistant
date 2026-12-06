"use client";
// Small shared pieces. Square-ish corners (no pills), brand yellow for the main action.
import type { ButtonHTMLAttributes, ReactNode } from "react";

type Variant = "primary" | "secondary" | "quiet" | "danger";

export function Button({ variant = "primary", className = "", ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  const base =
    "inline-flex min-h-11 shrink-0 items-center justify-center whitespace-nowrap rounded-md px-4 text-sm font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-45";
  const look: Record<Variant, string> = {
    primary: "bg-hesa text-charcoal hover:bg-hesa-dark",
    secondary: "border border-charcoal bg-white text-charcoal hover:bg-neutral-100",
    quiet: "text-charcoal underline underline-offset-4 hover:text-black min-h-9 px-1",
    danger: "border border-red-700 bg-white text-red-700 hover:bg-red-50",
  };
  return <button type="button" {...rest} className={`${base} ${look[variant]} ${className}`} />;
}

export function Panel({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <section className={`rounded-md border border-line bg-white ${className}`}>{children}</section>;
}

const STATUS_LOOK: Record<string, string> = {
  pending_approval: "bg-hesa-soft text-charcoal border-hesa",
  ready_for_delivery: "bg-sky-50 text-sky-900 border-sky-300",
  dispatched: "bg-indigo-50 text-indigo-900 border-indigo-300",
  delivered: "bg-emerald-50 text-emerald-900 border-emerald-300",
  cancelled: "bg-neutral-100 text-neutral-700 border-neutral-300",
  rejected: "bg-red-50 text-red-800 border-red-300",
  expired: "bg-neutral-100 text-neutral-700 border-neutral-300",
  // stock transfers
  suggested: "bg-hesa-soft text-charcoal border-hesa",
  approved: "bg-sky-50 text-sky-900 border-sky-300",
  received: "bg-emerald-50 text-emerald-900 border-emerald-300",
};

export function StatusBadge({ status, text }: { status: string; text: string }) {
  const label = status === "expired" ? "expired" : text;
  return (
    <span className={`inline-block rounded-sm border px-2 py-0.5 text-xs font-semibold ${STATUS_LOOK[status] ?? "border-line"}`}>
      {label}
    </span>
  );
}

export function Note({ children, tone = "plain" }: { children: ReactNode; tone?: "plain" | "warn" | "error" }) {
  const look = {
    plain: "text-ink-muted",
    warn: "border-l-4 border-hesa bg-hesa-soft px-3 py-2 text-charcoal",
    error: "border-l-4 border-red-700 bg-red-50 px-3 py-2 text-red-900",
  }[tone];
  return <p className={`text-sm ${look}`}>{children}</p>;
}

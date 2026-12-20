"use client";

import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";
import type { ReactNode } from "react";

import { ApiError } from "@/lib/api";

export const inputClass =
  "w-full rounded-xl border border-slate-800 bg-slate-900/80 px-3 py-2 text-sm text-slate-200 outline-none transition placeholder:text-slate-600 focus:border-cyan-500/60 focus:ring-2 focus:ring-cyan-500/10 disabled:cursor-not-allowed disabled:opacity-50";

export const labelClass =
  "mb-1.5 block text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-500";

export const primaryButtonClass =
  "inline-flex items-center justify-center gap-1.5 rounded-lg bg-cyan-400 px-3 py-2 text-xs font-semibold text-slate-950 transition hover:bg-cyan-300 disabled:cursor-not-allowed disabled:opacity-50";

export const secondaryButtonClass =
  "inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-300 transition hover:border-slate-600 hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-50";

export const dangerButtonClass =
  "inline-flex items-center justify-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs font-medium text-rose-200 transition hover:bg-rose-500/20 disabled:cursor-not-allowed disabled:opacity-50";

export function messageFromError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Unexpected request failure";
}

export function Field({
  label,
  hint,
  children,
  className = "",
}: {
  label: string;
  hint?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={className}>
      <span className={labelClass}>{label}</span>
      {children}
      {hint ? (
        <span className="mt-1 block text-[10px] leading-4 text-slate-600">
          {hint}
        </span>
      ) : null}
    </label>
  );
}

export function InfoTip({ text }: { text: string }) {
  return (
    <span
      className="group relative inline-flex"
      onClick={(event) => event.preventDefault()}
      title={text}
    >
      <Info
        tabIndex={0}
        aria-label={text}
        className="h-3.5 w-3.5 shrink-0 text-slate-500 outline-none transition hover:text-slate-300 focus:text-slate-300"
      />
      <span className="pointer-events-none absolute bottom-full left-1/2 z-30 mb-1.5 w-56 -translate-x-1/2 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-2 text-[10px] font-normal normal-case leading-4 tracking-normal text-slate-300 opacity-0 shadow-xl transition group-hover:opacity-100 group-focus-within:opacity-100">
        {text}
      </span>
    </span>
  );
}

export function Banner({
  tone,
  message,
  onDismiss,
}: {
  tone: "error" | "success";
  message: string;
  onDismiss: () => void;
}) {
  const classes =
    tone === "error"
      ? "border-rose-500/30 bg-rose-500/[0.08] text-rose-200"
      : "border-emerald-500/30 bg-emerald-500/[0.08] text-emerald-200";
  const Icon = tone === "error" ? AlertCircle : CheckCircle2;
  return (
    <div
      className={`flex items-start gap-2.5 rounded-xl border px-4 py-3 text-xs leading-5 ${classes}`}
      role="status"
    >
      <Icon className="mt-0.5 h-4 w-4 shrink-0" />
      <p className="min-w-0 flex-1">{message}</p>
      <button
        type="button"
        onClick={onDismiss}
        className="shrink-0 rounded-md p-0.5 opacity-60 transition hover:opacity-100"
        aria-label="Dismiss"
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

export function LoadingCard({ label }: { label: string }) {
  return (
    <div className="rounded-2xl border border-slate-800/80 bg-slate-950/50 p-8 text-center text-sm text-slate-500">
      {label}
    </div>
  );
}

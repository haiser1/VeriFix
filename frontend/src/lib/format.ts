export const ACTIVE_STATUSES = new Set([
  "queued",
  "triaging",
  "reproducing",
  "patching",
  "verifying",
  "paused",
]);

export const TERMINAL_STATUSES = new Set([
  "awaiting_approval",
  "resolved",
  "escalated",
  "failed",
  "interrupted",
]);

export function statusLabel(status: string): string {
  return status
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function statusClasses(status: string): string {
  switch (status) {
    case "resolved":
    case "ready":
    case "ok":
    case "active":
      return "border-emerald-400/30 bg-emerald-400/10 text-emerald-300";
    case "awaiting_approval":
    case "paused":
      return "border-amber-400/30 bg-amber-400/10 text-amber-300";
    case "escalated":
    case "failed":
    case "error":
      return "border-rose-400/30 bg-rose-400/10 text-rose-300";
    case "interrupted":
    case "inactive":
      return "border-slate-400/30 bg-slate-400/10 text-slate-300";
    case "queued":
    case "pending":
      return "border-sky-400/30 bg-sky-400/10 text-sky-300";
    case "triaging":
    case "reproducing":
    case "patching":
    case "verifying":
    case "building":
      return "border-cyan-400/30 bg-cyan-400/10 text-cyan-300";
    default:
      return "border-slate-500/30 bg-slate-500/10 text-slate-300";
  }
}

export function nodeLabel(node: string): string {
  switch (node) {
    case "reproducer":
      return "Reproduce";
    case "patcher":
      return "Patch";
    case "verifier":
      return "Verify";
    case "open_pr":
      return "Open PR";
    case "hitl":
      return "Human review";
    case "orchestrator":
      return "Orchestrator";
    default:
      return node.charAt(0).toUpperCase() + node.slice(1);
  }
}

export function shortId(value: string | null | undefined, length = 8): string {
  if (!value) {
    return "—";
  }
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

export function relativeTime(value: string): string {
  const timestamp = new Date(value).getTime();
  if (Number.isNaN(timestamp)) {
    return value;
  }
  const seconds = Math.round((timestamp - Date.now()) / 1000);
  const formatter = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  if (Math.abs(seconds) < 60) {
    return formatter.format(seconds, "second");
  }
  const minutes = Math.round(seconds / 60);
  if (Math.abs(minutes) < 60) {
    return formatter.format(minutes, "minute");
  }
  const hours = Math.round(minutes / 60);
  if (Math.abs(hours) < 48) {
    return formatter.format(hours, "hour");
  }
  return formatter.format(Math.round(hours / 24), "day");
}

export function clockTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatDuration(milliseconds: number | null): string {
  if (milliseconds === null) {
    return "—";
  }
  if (milliseconds < 1000) {
    return `${milliseconds} ms`;
  }
  return `${(milliseconds / 1000).toFixed(1)} s`;
}

export function formatJson(value: Record<string, unknown>): string {
  const cleaned = { ...value };
  delete cleaned.patch_diff;
  if (typeof cleaned.stdout === "string" && cleaned.stdout.length > 1800) {
    cleaned.stdout = `${cleaned.stdout.slice(0, 1800)}…`;
  }
  if (typeof cleaned.stderr === "string" && cleaned.stderr.length > 1800) {
    cleaned.stderr = `${cleaned.stderr.slice(0, 1800)}…`;
  }
  return JSON.stringify(cleaned, null, 2);
}

export function safeNumber(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

export function safeString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

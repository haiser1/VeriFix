"use client";

import { FlaskConical } from "lucide-react";
import Link from "next/link";

/**
 * Demo Mode badge plus the read-only notice shown in front of the
 * integration/settings forms a demo workspace must not be able to change.
 */
export function DemoModeBadge({ className = "" }: { className?: string }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-lg border border-cyan-400/30 bg-cyan-400/10 px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-cyan-200 ${className}`}
      title="Demo Workspace: seeded data, local pull request previews, no external integrations"
    >
      <FlaskConical className="h-3 w-3" />
      Demo Mode
    </span>
  );
}

export function DemoModeNotice({ action = "configure integrations or keys" }: { action?: string }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-cyan-500/25 bg-cyan-500/[0.06] px-4 py-3 text-xs leading-5 text-cyan-100/80">
      <DemoModeBadge />
      <p className="min-w-0 flex-1">
        This is a read-only Demo Workspace. Create a real workspace to {action}.
      </p>
      <Link
        href="/onboarding"
        className="shrink-0 rounded-lg border border-cyan-400/40 bg-cyan-400/10 px-2.5 py-1.5 font-medium text-cyan-100 transition hover:bg-cyan-400/20"
      >
        Create a real workspace
      </Link>
    </div>
  );
}

"use client";

import { LogOut, Users } from "lucide-react";
import { useEffect, useState } from "react";

import { verifixApi } from "@/lib/api";
import type { WorkspaceSummary } from "@/lib/types";

/**
 * Switches the active workspace. The active tenant lives in the signed
 * session token, so switching reissues the cookie and reloads the page.
 */
export function WorkspaceSwitcher() {
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    verifixApi
      .me()
      .then((session) => {
        if (cancelled) return;
        setWorkspaces(session.workspaces);
        setActiveId(session.active_workspace_id);
      })
      .catch(() => {
        // Single-tenant installs have no session; the switcher stays hidden.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (workspaces.length === 0) {
    return null;
  }

  const activate = async (workspaceId: string) => {
    if (workspaceId === activeId) return;
    setBusy(true);
    try {
      await verifixApi.activateWorkspace(workspaceId);
      window.location.reload();
    } finally {
      setBusy(false);
    }
  };

  const signOut = async () => {
    setBusy(true);
    try {
      await verifixApi.logout();
      window.location.assign("/login");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex items-center gap-2">
      <span className="hidden items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[10px] uppercase tracking-wider text-slate-500 sm:inline-flex">
        <Users className="h-3 w-3" />
        Workspace
      </span>
      <select
        aria-label="Active workspace"
        disabled={busy}
        value={activeId ?? ""}
        onChange={(event) => void activate(event.target.value)}
        className="rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px] text-slate-300 transition hover:border-cyan-500/40 disabled:opacity-60"
      >
        {workspaces.map((workspace) => (
          <option key={workspace.id} value={workspace.id}>
            {workspace.name}
          </option>
        ))}
      </select>
      <button
        type="button"
        onClick={() => void signOut()}
        disabled={busy}
        aria-label="Sign out"
        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px] text-slate-400 transition hover:border-slate-700 hover:text-slate-200 disabled:opacity-60"
      >
        <LogOut className="h-3 w-3" />
        Sign out
      </button>
    </div>
  );
}

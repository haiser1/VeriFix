"use client";

import { FolderGit2, Loader2 } from "lucide-react";
import Link from "next/link";

import { ProjectSwitcher } from "@/components/ProjectSwitcher";
import { GITHUB_LOGIN_URL, useAuthState } from "./auth";

interface AuthCtaProps {
  className?: string;
}

/**
 * The landing page's main call to action. Signed out it starts the GitHub
 * OAuth flow, signed in it opens the project list.
 */
export function AuthCta({ className }: AuthCtaProps) {
  const auth = useAuthState();

  if (auth === "checking") {
    return (
      <span
        className={`inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-900/70 px-5 py-3 text-sm font-medium text-slate-400 ${className ?? ""}`}
      >
        <Loader2 className="h-4 w-4 animate-spin" />
        Checking session…
      </span>
    );
  }

  if (auth === "signed-in") {
    return <ProjectSwitcher triggerClassName={className ?? ""} />;
  }

  if (auth === "needs-workspace") {
    return (
      <Link
        href="/onboarding"
        className={`inline-flex items-center gap-2 rounded-xl border border-cyan-400/40 bg-cyan-400/10 px-5 py-3 text-sm font-medium text-cyan-100 transition hover:bg-cyan-400/20 ${className ?? ""}`}
      >
        <FolderGit2 className="h-4 w-4" />
        Continue setup
      </Link>
    );
  }

  return (
    <a
      href={GITHUB_LOGIN_URL}
      className={`inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-900 px-5 py-3 text-sm font-medium text-slate-100 transition hover:border-slate-600 hover:bg-slate-800 ${className ?? ""}`}
    >
      <svg viewBox="0 0 16 16" aria-hidden className="h-4 w-4" fill="currentColor">
        <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82a7.6 7.6 0 0 1 2-.27c.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z" />
      </svg>
      Continue with GitHub
    </a>
  );
}

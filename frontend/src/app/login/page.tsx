"use client";

import { Loader2 } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { VeriFixMark } from "@/components/VeriFixMark";
import { API_BASE, verifixApi } from "@/lib/api";
import type { SessionUser } from "@/lib/types";

function LoginPanel() {
  const params = useSearchParams();
  const requestedNext = params.get("next");
  const [checking, setChecking] = useState(true);
  const [session, setSession] = useState<SessionUser | null>(null);

  useEffect(() => {
    let cancelled = false;
    verifixApi
      .me()
      .then((current) => {
        if (!cancelled) setSession(current);
      })
      .catch(() => {
        if (!cancelled) setSession(null);
      })
      .finally(() => {
        if (!cancelled) setChecking(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const signedIn = session !== null;
  const destination =
    requestedNext ??
    (session && session.workspaces.length > 0 && session.has_projects
      ? "/projects"
      : "/onboarding");
  const destinationLabel =
    destination === "/onboarding"
      ? "Continue workspace setup"
      : destination === "/projects"
        ? "Continue to projects"
        : "Continue to the command center";

  return (
    <main className="flex min-h-screen items-center justify-center bg-[#060a11] px-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-800/80 bg-slate-950/60 p-8 text-center">
        <span className="relative mx-auto inline-flex h-12 w-12 items-center justify-center rounded-2xl border border-cyan-400/30 bg-gradient-to-br from-cyan-400/20 to-emerald-400/5 text-cyan-100">
          <VeriFixMark className="h-8 w-8" />
        </span>
        <h1 className="mt-5 text-xl font-semibold text-slate-100">
          Sign in to VeriFix
        </h1>
        <p className="mt-2 text-sm leading-6 text-slate-500">
          VeriFix scopes every incident, integration, and sandbox to your
          workspace. Sign in with GitHub to create or open your workspace.
        </p>

        {checking ? (
          <p className="mt-6 inline-flex items-center gap-2 text-xs text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin text-cyan-300" />
            Checking the existing session…
          </p>
        ) : signedIn ? (
          <a
            href={destination}
            className="mt-6 inline-flex w-full items-center justify-center rounded-xl border border-cyan-500/40 bg-cyan-500/10 px-4 py-2.5 text-sm font-medium text-cyan-200 transition hover:bg-cyan-500/20"
          >
            {destinationLabel}
          </a>
        ) : (
          <a
            href={`${API_BASE}/api/v1/auth/github/login`}
            className="mt-6 inline-flex w-full items-center justify-center gap-2 rounded-xl border border-slate-700 bg-slate-900 px-4 py-2.5 text-sm font-medium text-slate-100 transition hover:border-slate-600 hover:bg-slate-800"
          >
            <svg
              viewBox="0 0 16 16"
              aria-hidden
              className="h-4 w-4"
              fill="currentColor"
            >
              <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82a7.6 7.6 0 0 1 2-.27c.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z" />
            </svg>
            Continue with GitHub
          </a>
        )}

        <p className="mt-4 text-[11px] leading-5 text-slate-600">
          A self-hosted install without GitHub OAuth keeps working in
          single-tenant mode: open the project list directly.
        </p>
      </div>
    </main>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={null}>
      <LoginPanel />
    </Suspense>
  );
}

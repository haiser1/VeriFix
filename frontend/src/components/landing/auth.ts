"use client";

import { useEffect, useState } from "react";

import { API_BASE } from "@/lib/api";

/**
 * Public base URL for browser-side calls. `NEXT_PUBLIC_API_URL` wins when
 * present, otherwise the frontend falls back to the shared API base.
 */
export const PUBLIC_API_BASE = (
  process.env.NEXT_PUBLIC_API_URL ?? API_BASE
).replace(/\/$/, "");

export const GITHUB_LOGIN_URL = `${PUBLIC_API_BASE}/api/v1/auth/github/login`;

export type AuthState =
  | "checking"
  | "signed-in"
  | "needs-workspace"
  | "signed-out";

/**
 * Silent session check for the public landing page. It never redirects: a
 * 401 simply means the visitor still has to sign in with GitHub.
 */
export function useAuthState(): AuthState {
  const [state, setState] = useState<AuthState>("checking");

  useEffect(() => {
    let cancelled = false;
    fetch(`${PUBLIC_API_BASE}/api/v1/auth/me`, {
      credentials: "include",
      cache: "no-store",
    })
      .then(async (response) => {
        if (!response.ok) {
          if (!cancelled) setState("signed-out");
          return;
        }
        const session = (await response.json()) as {
          workspaces?: unknown[];
          has_projects?: boolean;
        };
        const ready =
          Array.isArray(session.workspaces) &&
          session.workspaces.length > 0 &&
          session.has_projects === true;
        if (!cancelled) setState(ready ? "signed-in" : "needs-workspace");
      })
      .catch(() => {
        if (!cancelled) setState("signed-out");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return state;
}

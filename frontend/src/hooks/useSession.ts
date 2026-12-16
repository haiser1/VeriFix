"use client";

import { useCallback, useEffect, useState } from "react";

import { verifixApi } from "@/lib/api";
import type { SessionUser } from "@/lib/types";

interface SessionState {
  user: SessionUser | null;
  loading: boolean;
  switchWorkspace: (workspaceId: string) => Promise<void>;
  signOut: () => Promise<void>;
}

/**
 * Reads the signed-in user and the active workspace from the session cookie.
 * The active workspace lives in the signed token, so switching reissues the
 * cookie and the caller reloads the data that belongs to the new tenant.
 */
export function useSession(): SessionState {
  const [user, setUser] = useState<SessionUser | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    verifixApi
      .me()
      .then((session) => {
        if (!cancelled) setUser(session);
      })
      .catch(() => {
        if (!cancelled) setUser(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const switchWorkspace = useCallback(async (workspaceId: string) => {
    await verifixApi.activateWorkspace(workspaceId);
    window.location.reload();
  }, []);

  const signOut = useCallback(async () => {
    await verifixApi.logout();
    window.location.assign("/login");
  }, []);

  return { user, loading, switchWorkspace, signOut };
}

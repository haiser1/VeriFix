"use client";

import { useEffect, useState } from "react";

import { verifixApi } from "@/lib/api";

/**
 * True when the active workspace is the seeded Demo Workspace. Forms that
 * reach outside the workspace (connectors, keys, members) render read-only.
 */
export function useIsDemoWorkspace(): boolean {
  const [isDemo, setIsDemo] = useState(false);

  useEffect(() => {
    let cancelled = false;
    verifixApi
      .me()
      .then((session) => {
        if (!cancelled) setIsDemo(session.active_workspace?.is_demo === true);
      })
      .catch(() => {
        // No session (single-tenant install): nothing is a demo workspace.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return isDemo;
}

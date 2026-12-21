"use client";

import { useEffect, useState } from "react";

import { verifixApi } from "@/lib/api";

/**
 * Backend capability flag for outbound notification integrations. Defaults to
 * hidden until /auth/me explicitly reports true, so disabled UI never flashes.
 */
export function useNotificationsEnabled(): boolean {
  const [enabled, setEnabled] = useState(false);

  useEffect(() => {
    let cancelled = false;
    verifixApi
      .me()
      .then((session) => {
        if (!cancelled) setEnabled(session.notifications_enabled === true);
      })
      .catch(() => {
        // No session: keep outbound notifications hidden.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return enabled;
}

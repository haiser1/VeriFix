"use client";

import { useEffect, useRef, useState } from "react";

import { traceStreamUrl } from "@/lib/api";
import type { RemediationRun, StreamState, TraceEvent } from "@/lib/types";

interface StreamOptions {
  incidentId: string | null;
  runId: string | null;
  enabled: boolean;
  lastEventId?: string | null;
  restartKey?: number;
  onEvent: (event: TraceEvent) => void;
  onStatus: (run: RemediationRun) => void;
  onDone?: () => void;
}

export function useIncidentStream({
  incidentId,
  runId,
  enabled,
  lastEventId,
  restartKey,
  onEvent,
  onStatus,
  onDone,
}: StreamOptions): StreamState {
  const [state, setState] = useState<StreamState>("idle");
  const handlers = useRef({ onEvent, onStatus, onDone });

  useEffect(() => {
    handlers.current = { onEvent, onStatus, onDone };
  }, [onEvent, onStatus, onDone]);

  useEffect(() => {
    if (!enabled || !incidentId || !runId) {
      setState("idle");
      return;
    }

    let source: EventSource | null = null;
    let disposed = false;

    const connect = () => {
      source = new EventSource(
        traceStreamUrl(incidentId, runId, lastEventId),
        { withCredentials: true },
      );
      setState("connecting");

      source.onopen = () => {
        if (!disposed) {
          setState("connected");
        }
      };

      source.addEventListener("trace", (message) => {
        if (disposed) {
          return;
        }
        try {
          const event = JSON.parse(
            (message as MessageEvent<string>).data,
          ) as TraceEvent;
          handlers.current.onEvent(event);
        } catch {
          // Ignore malformed frames and keep the stream alive.
        }
      });

      source.addEventListener("status", (message) => {
        if (disposed) {
          return;
        }
        try {
          const run = JSON.parse(
            (message as MessageEvent<string>).data,
          ) as RemediationRun;
          handlers.current.onStatus(run);
        } catch {
          // Ignore malformed frames and keep the stream alive.
        }
      });

      source.addEventListener("done", () => {
        if (disposed) {
          return;
        }
        setState("done");
        handlers.current.onDone?.();
        source?.close();
      });

      source.onerror = () => {
        if (disposed) {
          return;
        }
        if (source?.readyState === EventSource.CLOSED) {
          setState("error");
        } else {
          setState("reconnecting");
        }
      };
    };

    connect();

    return () => {
      disposed = true;
      source?.close();
    };
  }, [enabled, incidentId, runId, lastEventId, restartKey]);

  return state;
}

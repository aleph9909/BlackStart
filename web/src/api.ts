import { useEffect, useState } from "react";

export type Signal = {
  value: number | boolean | string | null;
  quality: string;
  unit: string;
  simulation_time_s: number;
  timing: string;
};
export type Alarm = {
  identity: string;
  active: boolean;
  condition: boolean;
  pending_s?: number;
};
export type Snapshot = {
  run_id?: string;
  connection: "live" | "stale" | "unavailable";
  age_s: number | null;
  observed_at?: string;
  simulation_time_s?: number;
  signals: Record<string, Signal>;
  alarms?: Alarm[];
  request_revision?: number;
  sequence?: Record<string, unknown>;
};
export type Row = Record<string, number | string | boolean | null>;
export type Job = {
  id: string;
  kind: string;
  status: string;
  phase: string;
  created_at: string;
  progress?: number;
  outcome?: string;
  error?: string;
  files?: string[];
  trace?: Row[];
  traces?: Record<string, Row[]>;
  label?: string;
  experiment_run_id?: string;
  investigation_id?: string;
  checkpoint_id?: string;
  assertions?: unknown[];
  summary?: unknown;
  report?: Record<string, unknown> | null;
  evidence?: { evidence_id: string; kind: string; data: unknown }[];
};

export async function api<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api/${path}`, {
    signal,
    ...(body && {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-BlackStart-UI": "1" },
      body: JSON.stringify(body),
    }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const issues = error.issues?.map((issue: { field: string; message: string }) =>
      `${issue.field.split(".").at(-1)}: ${issue.message}`).join(" ");
    throw new Error(issues || error.detail || `Request failed (${response.status}).`);
  }
  return response.json();
}

export function useResource<T>(path: string | null, refreshMs = 0, finished?: (data: T) => boolean) {
  const [state, setState] = useState<{ path: string; data?: T; error?: string }>();
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      let completed = false;
      try {
        const data = await api<T>(path, undefined, controller.signal);
        if (!controller.signal.aborted) setState({ path, data });
        completed = finished?.(data) ?? false;
      } catch (error) {
        if (!controller.signal.aborted) setState({ path, error: String(error) });
      } finally {
        if (refreshMs && !completed && !controller.signal.aborted) timer = setTimeout(load, refreshMs);
      }
    };
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, refreshMs, finished]);
  return state?.path === path ? state : undefined;
}

export function useLive() {
  const [snapshot, setSnapshot] = useState<Snapshot>({
    connection: "unavailable", age_s: null, signals: {},
  });
  const [transport, setTransport] = useState(false);
  useEffect(() => {
    const stream = new EventSource("/api/live/stream");
    let watchdog: ReturnType<typeof setTimeout>;
    stream.onmessage = (event) => {
      try {
        setSnapshot(JSON.parse(event.data));
        setTransport(true);
        clearTimeout(watchdog);
        watchdog = setTimeout(() => setTransport(false), 4000);
      } catch {
        setTransport(false);
      }
    };
    stream.onerror = () => setTransport(false);
    return () => {
      stream.close();
      clearTimeout(watchdog);
    };
  }, []);
  return { snapshot, transport, live: transport && snapshot.connection === "live" };
}

export const numeric = (v: unknown, decimals = 1) =>
  typeof v === "number" ? v.toFixed(decimals) : String(v ?? "—");

export function signalText(signal?: Signal) {
  if (signal?.quality !== "GOOD" || signal.value === null) return "—";
  return typeof signal.value === "boolean" ? (signal.value ? "Yes" : "No") : numeric(signal.value);
}

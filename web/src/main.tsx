import { useEffect, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { numeric, signalText, useLive, useResource, type Snapshot } from "./api";
import { Controls, Overview, State } from "./plant";
import { Historian } from "./trends";
import { DigitalTwin, FaultLab, Investigator } from "./laboratory";
import "./style.css";

const NAV = [
  ["overview", "Plant Overview", "M3 4h7v6H3z M14 4h7v6h-7z M3 14h7v6H3z M14 14h7v6h-7z"],
  ["controls", "Controls & Safety", "M6 3v18 M12 3v18 M18 3v18 M3 8h6 M9 16h6 M15 10h6"],
  ["historian", "Process Historian", "M3 4v16h18 M6 15l4-5 4 3 6-7"],
  ["faults", "Fault Laboratory", "M9 3h6 M10 3v6l-5 8q-1 3 2 3h10q3 0 2-3l-5-8V3 M8 15h8"],
  ["twin", "Digital Twin", "M12 3l8 4.5v9L12 21l-8-4.5v-9z M4 7.5l8 4.5 8-4.5 M12 12v9"],
  ["investigator", "AI Investigator", "M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0z M14.5 14.5l6 6 M7 10h6 M10 7v6"],
  ["operations", "Operations & Approvals", "M8 4H5v17h14V4h-3 M8 3h8v5H8z M8 14l3 3 5-5"],
  ["health", "System Health", "M3 12h4l3-7 4 14 3-7h4"],
] as const;
type Page = typeof NAV[number][0];
type Config = { ai_available: boolean; grafana_port: number; history_available: boolean };

function Icon({ path }: { path: string }) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" className="icon"><path d={path} /></svg>;
}
function Mark() {
  return <svg aria-hidden="true" viewBox="0 0 36 36" className="mark">
    <rect x="1" y="1" width="34" height="34" rx="6" />
    <path d="M20 7 10 20h8l-2 9 10-13h-8z" />
  </svg>;
}

function pageFromUrl(): Page {
  const hash = location.hash.slice(1);
  return NAV.find(([id]) => id === hash)?.[0] ?? "overview";
}

function StatusBar({ snapshot, live, transport }: { snapshot: Snapshot; live: boolean; transport: boolean }) {
  const values = snapshot.signals;
  const pump = live ? signalText(values["pump.p101.state"]) : "UNKNOWN";
  const chiller = live ? signalText(values["chiller.ch01.state"]) : "UNKNOWN";
  const plantState = pump === chiller ? chiller
    : chiller === "FAULTED" || pump === "FAULTED" ? "FAULTED"
    : chiller === "STOPPING" || pump === "STOPPING" ? "STOPPING"
    : values["request.run"]?.value === true && (pump === "STARTING" || pump === "RUNNING")
      ? "STARTING"
      : pump === "RUNNING" && chiller === "OFF" ? "PUMP ONLY" : "UNKNOWN";
  const active = snapshot.alarms?.filter((alarm) => alarm.active) ?? [];
  return <div className="statusbar">
    <div><span>Plant state</span><State value={plantState} /></div>
    <div><span>Simulation clock</span><strong className="mono">{snapshot.simulation_time_s === undefined ? "—" : `T+${numeric(snapshot.simulation_time_s, 0)} s`}</strong></div>
    <div><span>Owner feed</span><State value={live ? "Live" : !transport ? "Disconnected" : snapshot.connection === "stale" ? "Stale" : "Unavailable"} /></div>
    <div><span>Active alarms</span>
      <strong className={live && active.some((a) => ["CHILLER_TRIPPED", "LOSS_OF_FLOW"].includes(a.identity)) ? "critical" : live && active.length ? "amber" : "mono"}>
        {live && snapshot.alarms ? String(active.length).padStart(2, "0") : "—"}</strong></div>
    <div><span>Control mode</span><strong className="mono">{live ? signalText(values["control.chws.mode"]) : "UNKNOWN"}</strong></div>
  </div>;
}

type OperationsData = {
  available: boolean; export_mtime?: string; mode?: { mode: string; epoch: number };
  proposals: { id: string; status: string; proposal: unknown; policy: unknown }[];
  audit: { sequence: number; utc: string; action_id: string | null; event: string; details: unknown }[];
};
function Operations() {
  const [before, setBefore] = useState<number>();
  const resource = useResource<OperationsData>(`operations?limit=25${before ? "&before=" + before : ""}`, 4000);
  const data = resource?.data;
  return <>
    <section className="panel"><div className="panel-head"><div><h2>Proposal and authorization records</h2>
      <p>Phase 10 owner export · Browser access is read-only</p></div></div>
      <div className="panel-body">
        {resource?.error && <p role="alert" className="amber">{resource.error}</p>}
        {data?.available ? <>
          <p>Exported authorization mode <code>{data.mode?.mode}</code> · Epoch {data.mode?.epoch}</p>
          <p className="muted">Snapshot updated {data.export_mtime ? new Date(data.export_mtime).toLocaleString() : "—"}. This is the Phase 10 owner’s separate simulation.</p>
          {data.proposals.length === 0 && <p className="empty">The owner export contains no proposals.</p>}
          {data.proposals.map((action) => <details key={action.id}><summary>{action.status} · {action.id}</summary>
            <pre>{JSON.stringify({ proposal: action.proposal, policy: action.policy }, null, 2)}</pre></details>)}
        </> : <p className="empty">{resource ? "No Phase 10 audit snapshot is mounted. Approvals take place in the trusted local operator CLI." : "Reading owner export…"}</p>}
      </div>
    </section>
    {data?.available && <section className="panel">
      <div className="panel-head"><h2>Audit history</h2><div className="legend">
        {before && <button onClick={() => setBefore(undefined)}>Latest</button>}
        {data.audit.length === 25 && <button onClick={() => setBefore(data.audit.at(-1)?.sequence)}>Older events</button>}
      </div></div>
      <div className="panel-body">{data.audit.map((item) => <details key={item.sequence}>
        <summary>#{item.sequence} · {item.event} · {item.utc}</summary><pre>{JSON.stringify(item, null, 2)}</pre>
      </details>)}</div>
    </section>}
  </>;
}

type Metric = { metric: string; value: number | null; protocol: string | null; sampled_at: string };
type Health = { sources: Metric[] | null; pipeline: Metric[] | null };
function SystemHealth({ grafana }: { grafana: string }) {
  const resource = useResource<Health>("health", 3000);
  return <>
    {([
      ["Industrial acquisition", resource?.data?.sources],
      ["Historian and MQTT pipeline", resource?.data?.pipeline],
    ] as const).map(([title, rows]) => <section className="panel" key={title}>
      <div className="panel-head"><h2>{title}</h2><a className="button" href={grafana} target="_blank" rel="noreferrer">Open Grafana ↗</a></div>
      {rows?.length ? <div className="table-scroll"><table>
        <thead><tr><th>Metric</th><th>Source</th><th>Value</th><th>Sampled UTC</th></tr></thead>
        <tbody>{rows.map((row) => <tr key={row.metric + row.protocol}>
          <th scope="row">{row.metric.replace(/^blackstart_/, "").replaceAll("_", " ")}</th>
          <td>{row.protocol ?? "Telemetry service"}</td>
          <td className="mono">{row.metric.endsWith("_up") && row.value !== null
            ? <State value={Date.now() - Date.parse(row.sampled_at) > 8000 ? "Stale" : row.value === 1 ? "Healthy" : "Disconnected"} /> : numeric(row.value, 2)}</td>
          <td className="mono">{row.sampled_at}</td>
        </tr>)}</tbody>
      </table></div> : <p className="empty">{resource ? "No recent Prometheus samples. Check the telemetry service and scrape target." : "Reading service metrics…"}</p>}
    </section>)}
  </>;
}

function App() {
  const [page, setPage] = useState(pageFromUrl);
  const { snapshot, transport, live } = useLive();
  const config = useResource<Config>("config");
  const grafana = `${location.protocol}//${location.hostname}:${config?.data?.grafana_port ?? 3000}`;
  useEffect(() => {
    const change = () => setPage(pageFromUrl());
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  const title = NAV.find(([id]) => id === page)?.[1];
  const view: Record<Page, ReactNode> = {
    overview: <Overview snapshot={snapshot} live={live} grafana={grafana} />,
    controls: <Controls snapshot={snapshot} live={live} grafana={grafana} />,
    historian: <Historian grafana={grafana} />,
    faults: <FaultLab />,
    twin: <DigitalTwin />,
    investigator: <Investigator enabled={config?.data?.ai_available ?? false} />,
    operations: <Operations />,
    health: <SystemHealth grafana={grafana} />,
  };
  return <div className="layout">
    <aside className="sidebar">
      <a href="#overview" className="brand"><Mark /><div><strong>BLACKSTART</strong><span>SIMULATED PLANT</span></div></a>
      <nav aria-label="Operator sections">
        {NAV.map(([id, label, path]) => <a key={id} href={`#${id}`} aria-current={id === page ? "page" : undefined}>
          <Icon path={path} /> <span>{label}</span>
        </a>)}
      </nav>
      <div className="sidebar-bottom"><a href={grafana} target="_blank" rel="noreferrer">
        <Icon path="M13 4h7v7 M20 4l-9 9 M10 5H4v15h15v-6" /> Grafana dashboards
      </a></div>
    </aside>
    <main id="workspace">
      <header className="heading"><div><div className="workspace-label">OPERATOR WORKSTATION</div><h1>{title}</h1></div>
        <div className="owner"><span>PRIMARY SIMULATION</span><code>{snapshot.run_id?.slice(0, 8) ?? "Awaiting owner"}</code></div>
      </header>
      <StatusBar snapshot={snapshot} live={live} transport={transport} />
      {!live && snapshot.observed_at && <p className="notice amber" role="status">
        Live owner feed interrupted. Last complete scan {new Date(snapshot.observed_at).toLocaleTimeString()}.
      </p>}
      <div className="content">{view[page]}</div>
    </main>
  </div>;
}

createRoot(document.getElementById("root")!).render(<App />);

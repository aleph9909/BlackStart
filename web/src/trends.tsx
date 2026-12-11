import { useState } from "react";
import { numeric, useResource, type Row } from "./api";

type Point = { x: number; y: number | null; run?: string };
type Line = { name: string; points: Point[]; tone: string };

export function Chart({ series, unit, clock, bounds }: {
  series: Line[]; unit: string; clock: "utc" | "simulation"; bounds?: [number, number];
}) {
  const points = series.flatMap((line) => line.points);
  const valid = points.flatMap((point) => point.y === null ? [] : [point.y]);
  if (!valid.length) return <p className="empty">No good numeric samples in this window.</p>;
  const [from, until] = bounds ?? [Math.min(...points.map((p) => p.x)), Math.max(...points.map((p) => p.x))];
  const low = Math.min(...valid);
  const high = Math.max(...valid);
  const margin = (high - low) * .12 || Math.max(0.25, Math.abs(high) * .01);
  const min = low - margin;
  const max = high + margin;
  const x = (v: number) => 62 + (v - from) / Math.max(until - from, 1) * 872;
  const y = (v: number) => 186 - (v - min) / (max - min) * 165;
  const tick = (index: number) => {
    const t = from + (until - from) * index / 4;
    return clock === "utc" ? new Date(t).toISOString().slice(11, 19) : numeric(t, 0);
  };
  return <div className="chart">
    <div className="legend">{series.map((line) => <span className={line.tone} key={line.name}>● {line.name}</span>)}</div>
    <svg viewBox="0 0 970 230" role="img" aria-label={`Trend in ${unit}, ${clock === "utc" ? "observed UTC" : "simulation seconds"}`}>
      {[0, 1, 2, 3, 4].map((i) => {
        const level = min + (max - min) * i / 4;
        return <g key={i}>
          <line x1="62" x2="934" y1={y(level)} y2={y(level)} className="chart-grid" />
          <text x="55" y={y(level) + 4} textAnchor="end">{numeric(level, 2)}</text>
          <text x={62 + i * 218} y="211" textAnchor="middle">{tick(i)}</text>
        </g>;
      })}
      {series.map((line) => {
        const d = line.points.map((p, i) => {
          if (p.y === null) return "";
          const before = line.points[i - 1];
          return `${before?.y != null && before.run === p.run ? "L" : "M"}${x(p.x)} ${y(p.y)}`;
        }).join(" ");
        return <g key={line.name} className={line.tone}>
          <path d={d} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />
          {line.points.filter((p, i) => p.y !== null && (!i || line.points[i - 1].y === null))
            .map((p) => <circle key={p.x} cx={x(p.x)} cy={y(p.y!)} r="3" fill="currentColor" />)}
        </g>;
      })}
    </svg>
    <div className="chart-caption mono">{unit} · {clock === "utc" ? "Observed UTC" : "Simulation seconds"}</div>
  </div>;
}

const TAGS: Record<string, string> = {
  "plant.chws.temperature": "CHW supply temperature",
  "plant.chwr.temperature": "CHW return temperature",
  "plant.heat_load": "Building thermal load",
  "pump.p101.flow": "P-101 circulation flow",
  "pump.p101.differential_pressure": "P-101 differential pressure",
  "pump.p101.command": "P-101 applied speed",
  "pump.p101.state": "P-101 operating state",
  "chiller.ch01.actual_cooling": "CH-01 applied cooling",
  "chiller.ch01.command": "CH-01 capacity command",
  "chiller.ch01.leaving_temperature": "CH-01 leaving temperature",
  "chiller.ch01.state": "CH-01 operating state",
  "control.chws.applied_setpoint": "CHWS applied setpoint",
  "control.chws.output": "CHWS PID output",
  "alarm.chiller_tripped": "CHILLER_TRIPPED",
  "alarm.loss_of_flow": "LOSS_OF_FLOW",
  "alarm.chws_high": "CHWS_HIGH",
  "alarm.chws_low": "CHWS_LOW",
};
const MODBUS = new Set(["pump.p101.flow", "pump.p101.differential_pressure", "pump.p101.command", "pump.p101.state"]);
type Observation = {
  event_id: string; observed_timestamp: string; value: number | boolean | string | null;
  engineering_unit: string; quality: string; simulation_time_s: number | null;
  source_run_id: string | null;
};
type History = { window: { start: string; end: string }; observations: Observation[] };

export function Historian({ grafana, initial = "plant.chws.temperature", embedded = false }: {
  grafana: string; initial?: string; embedded?: boolean;
}) {
  const [tag, setTag] = useState(initial);
  const [minutes, setMinutes] = useState("5");
  const [protocol, setProtocol] = useState("OPC_UA");
  const [run, setRun] = useState("");
  const [filter, setFilter] = useState("");
  const result = useResource<History>(
    `history?tag=${encodeURIComponent(tag)}&minutes=${minutes}&protocol=${protocol}${filter ? "&source_run_id=" + encodeURIComponent(filter) : ""}`, 5000);
  const rows = result?.data?.observations ?? [];
  const unit = rows.find((row) => row.engineering_unit !== "1")?.engineering_unit ?? "State";
  const bucketMs = Number(minutes) * 60000 / 240;
  const points: Point[] = [];
  for (const row of rows) {
    const time = Date.parse(row.observed_timestamp);
    const previous = points.at(-1);
    if (previous && time - previous.x > Math.max(bucketMs * 2, protocol === "MODBUS_TCP" ? 3000 : 4000)) {
      points.push({ x: time - 1, y: null });
    }
    points.push({
      x: time,
      y: row.quality === "GOOD" && typeof row.value !== "string" && row.value !== null ? Number(row.value) : null,
      run: row.source_run_id ?? undefined,
    });
  }
  const entries = initial.startsWith("alarm.") ? Object.entries(TAGS).filter(([id]) => id.startsWith("alarm.")) : Object.entries(TAGS);
  return <section className={embedded ? "embedded-history" : "panel"}>
    <div className="panel-head"><div><h2>{embedded ? "Observed trend" : "Telemetry history"}</h2>
      <p>PostgreSQL · Last observation per wall-time bucket</p></div>
      <a className="button" href={grafana} target="_blank" rel="noreferrer">Open Grafana ↗</a>
    </div>
    <div className="panel-body">
      <div className="fields">
        <label>Signal<select value={tag} onChange={(e) => { setTag(e.target.value); setProtocol("OPC_UA"); }}>
          {entries.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></label>
        <label>Observed window<select value={minutes} onChange={(e) => setMinutes(e.target.value)}>
          <option value="5">Last 5 minutes</option><option value="15">Last 15 minutes</option>
          <option value="60">Last 60 minutes</option>
        </select></label>
        <label>Source<select value={protocol} onChange={(e) => setProtocol(e.target.value)}>
          <option value="OPC_UA">OPC UA</option>{MODBUS.has(tag) && <option value="MODBUS_TCP">Modbus TCP</option>}
        </select></label>
        <form className="inline-form" onSubmit={(e) => { e.preventDefault(); setFilter(run.trim()); }}>
          <label>Acquisition run UUID<input value={run} onChange={(e) => setRun(e.target.value)} placeholder="All runs" maxLength={36} /></label>
          <button type="submit">Filter</button>
        </form>
      </div>
      {!result && <p className="empty">Reading historian…</p>}
      {result?.error && <p className="empty amber" role="status">{result.error}</p>}
      {result?.data && <Chart series={[{ name: TAGS[tag], points, tone: "cyan" }]} unit={unit}
        clock="utc" bounds={[Date.parse(result.data.window.start), Date.parse(result.data.window.end)]} />}
    </div>
    {!!rows.length && <div className="table-scroll"><table>
      <thead><tr><th>Observed time (UTC)</th><th>Value</th><th>Quality</th><th>Simulation time</th><th>Acquisition run</th></tr></thead>
      <tbody>{rows.slice(-12).reverse().map((row) => <tr key={row.event_id}>
        <td className="mono">{row.observed_timestamp}</td><td>{numeric(row.value)} {row.engineering_unit === "1" ? "" : row.engineering_unit}</td>
        <td className={row.quality === "GOOD" ? "good" : "amber"}>{row.quality}</td>
        <td className="mono">{row.simulation_time_s === null ? "—" : `${row.simulation_time_s} s`}</td>
        <td className="mono" title={row.source_run_id ?? "Legacy acquisition"}>{row.source_run_id?.slice(0, 8) ?? "Legacy"}</td>
      </tr>)}</tbody>
    </table></div>}
  </section>;
}

const SIM_SIGNALS = [
  ["chws_c", "Supply temperature", "°C"], ["chwr_c", "Return temperature", "°C"],
  ["flow_kg_s", "Circulation flow", "kg/s"], ["cooling_kw", "Applied cooling", "kW"],
  ["demand_kw", "Cooling demand", "kW"],
];

export function SimTraces({ traces }: { traces: Record<string, Row[]> }) {
  const [metric, setMetric] = useState("chws_c");
  const available = SIM_SIGNALS.filter(([key]) => Object.values(traces).some((rows) => rows.some((r) => key in r)));
  if (!available.length) return null;
  const [selected, , unit] = available.find(([key]) => key === metric) ?? available[0];
  const series = Object.entries(traces).map(([name, rows], i) => ({
    name, tone: i === 0 ? "cyan" : "amber",
    points: rows.map((row) => ({ x: Number(row.time_s), y: typeof row[selected] === "number" ? row[selected] : null })),
  }));
  return <>
    <label>Trace<select aria-label="Trace" value={selected} onChange={(e) => setMetric(e.target.value)}>
      {available.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select></label>
    <Chart series={series} unit={unit} clock="simulation" />
    <details><summary>Equipment and alarm transitions</summary>
      <div className="table-scroll"><table>
        <thead><tr><th>Branch</th><th>Simulation time</th><th>P-101</th><th>CH-01</th><th>Alarms</th></tr></thead>
        <tbody>{Object.entries(traces).flatMap(([name, rows]) => rows.map((row, i) => {
          if (i && ["pump_state", "chiller_state", "alarms"].every((key) => row[key] === rows[i - 1][key])) return null;
          return <tr key={name + row.time_s}><td>{name}</td><td>{row.time_s} s</td>
            <td>{row.pump_state}</td><td className={row.chiller_state === "FAULTED" ? "critical" : ""}>{row.chiller_state}</td>
            <td>{row.alarms || "None"}</td></tr>;
        }))}</tbody>
      </table></div>
    </details>
  </>;
}

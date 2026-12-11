import { useState } from "react";
import { numeric, signalText, type Snapshot } from "./api";
import { Historian } from "./trends";

const SUPPLY = "plant.chws.temperature";
const RETURN = "plant.chwr.temperature";
const FLOW = "pump.p101.flow";
const PLANT_VALUES = [
  [SUPPLY, "CHW supply", "cyan"],
  [RETURN, "CHW return", "amber"],
  ["plant.chw.delta_temperature", "Loop ΔT", ""],
  ["control.chws.applied_setpoint", "Applied setpoint", ""],
  [FLOW, "Circulation flow", "cyan"],
  ["pump.p101.command", "P-101 applied speed", ""],
  ["pump.p101.differential_pressure", "P-101 differential pressure", ""],
  ["chiller.ch01.actual_cooling", "CH-01 applied cooling", ""],
  ["plant.heat_load", "Building thermal load", "amber"],
];

export function State({ value }: { value: string }) {
  const tone = ["RUNNING", "Live", "Healthy", "Available", "PASS", "validated"].includes(value)
    ? "good" : ["FAULTED", "FAIL"].includes(value) ? "critical"
    : ["STARTING", "STOPPING", "Stale", "Disconnected"].includes(value) ? "amber" : "muted";
  return <span className={`state ${tone}`}><i />{value}</span>;
}

export function SignalTable({ rows, snapshot, live }: {
  rows: string[][]; snapshot: Snapshot; live: boolean;
}) {
  return <div className="table-scroll"><table>
    <thead><tr><th>Signal</th><th>Value</th><th>Quality</th><th>Simulation time</th></tr></thead>
    <tbody>{rows.map(([id, title]) => {
      const s = snapshot.signals[id];
      return <tr key={id}><th title={id} scope="row">{title}</th>
        <td className="mono">{signalText(s)} {s?.unit !== "1" ? s?.unit : ""}</td>
        <td className={live && s?.quality === "GOOD" ? "good" : "amber"}>
          {s ? (live ? s.quality : `STALE · ${s.quality}`) : "UNAVAILABLE"}
        </td>
        <td className="mono" title={s?.timing}>{s ? `${numeric(s.simulation_time_s)} s` : "—"}</td>
      </tr>;
    })}</tbody>
  </table></div>;
}

const details = {
  building: { title: "Building thermal load", rows: [["plant.heat_load", "External load"]], trend: "plant.heat_load" },
  pump: { title: "P-101 · Circulation pump", rows: [
    ["pump.p101.state", "Sequence state"], ["pump.p101.owner", "Command owner"],
    ["pump.p101.command", "Applied speed"], [FLOW, "Mass flow"],
    ["pump.p101.differential_pressure", "Differential pressure"],
  ], trend: FLOW },
  chiller: { title: "CH-01 · Chiller evaporator", rows: [
    ["chiller.ch01.state", "Sequence state"], ["chiller.ch01.owner", "Command owner"],
    ["chiller.ch01.command", "Final capacity command"], ["chiller.ch01.requested_cooling", "Demand"],
    ["chiller.ch01.actual_cooling", "Heat removed"], ["chiller.ch01.leaving_temperature", "Leaving temperature"],
    ["alarm.chiller_tripped", "Chiller trip alarm"], ["alarm.loss_of_flow", "Loss of flow alarm"],
  ], trend: "chiller.ch01.actual_cooling" },
  return: { title: "CHWR · Return inventory", rows: [[RETURN, "Mixed return temperature"]], trend: RETURN },
  supply: { title: "CHWS · Supply inventory", rows: [
    [SUPPLY, "Mixed supply temperature"], ["control.chws.applied_setpoint", "Applied setpoint"],
    ["alarm.chws_high", "Supply high alarm"], ["alarm.chws_low", "Supply low alarm"],
  ], trend: SUPPLY },
};
type Equipment = keyof typeof details;

function Schematic({ snapshot, live, selected, select }: {
  snapshot: Snapshot; live: boolean; selected: Equipment; select: (key: Equipment) => void;
}) {
  const signals = snapshot.signals;
  const flow = signals[FLOW]?.value;
  const knownFlow = live && signals[FLOW]?.quality === "GOOD" && typeof flow === "number";
  const moving = knownFlow && flow > 0;
  const value = (tag: string) => {
    const s = signals[tag];
    return `${signalText(s)}${s?.quality === "GOOD" ? " " + s.unit : ""}`;
  };
  const target = (key: Equipment) => ({
    role: "button", tabIndex: 0, "aria-label": details[key].title,
    "aria-pressed": selected === key, className: `equipment ${selected === key ? "selected" : ""}`,
    onClick: () => select(key),
    onKeyDown: (event: React.KeyboardEvent<SVGGElement>) => {
      if (["Enter", " "].includes(event.key)) { event.preventDefault(); select(key); }
    },
  });
  const pump = live ? signalText(signals["pump.p101.state"]) : "UNKNOWN";
  const chiller = live ? signalText(signals["chiller.ch01.state"]) : "UNKNOWN";
  return <div className="schematic-scroll"><svg className={moving ? "schematic moving" : "schematic"}
    viewBox="0 0 920 374" aria-label="Closed-loop chilled-water process schematic">
    <defs>
      <pattern id="grid" width="20" height="20" patternUnits="userSpaceOnUse">
        <circle cx="1" cy="1" r=".85" fill="#33434e" />
      </pattern>
      <marker id="return-arrow" markerWidth="7" markerHeight="7" refX="4" refY="3.5" orient="auto">
        <path d="M0 0 L6 3.5 L0 7z" fill="#dca25f" />
      </marker>
      <marker id="supply-arrow" markerWidth="7" markerHeight="7" refX="4" refY="3.5" orient="auto">
        <path d="M0 0 L6 3.5 L0 7z" fill="#54c5e5" />
      </marker>
    </defs>
    <rect width="920" height="374" fill="url(#grid)" opacity=".65" />
    <text x="27" y="31" className="diagram-caption amber">CHWR / WARM RETURN</text>
    <text x="27" y="351" className="diagram-caption cyan">CHWS / CHILLED SUPPLY</text>
    <path className="pipe return" d="M177 157 H235 V105 H793 V155" />
    <path className="pipe supply" d="M793 235 V294 H235 V221 H177" />
    {moving && <>
      <path className="flow return" d="M177 157 H235 V105 H793 V155" />
      <path className="flow supply" d="M793 235 V294 H235 V221 H177" />
    </>}
    <path className="direction return" d="M253 105 H282 M459 105 H495 M638 105 H683" />
    <path className="direction supply" d="M691 294 H653 M423 294 H379 M274 294 H251" />
    <g {...target("building")}>
      <rect x="27" y="132" width="150" height="115" rx="4" />
      <path className="equipment-icon amber" d="M45 172 H58 L63 162 L71 186 L77 172 H94" />
      <text x="45" y="204" className="diagram-name">Building load</text>
      <text x="45" y="225" className="diagram-value amber">{value("plant.heat_load")}</text>
    </g>
    <g {...target("return")}>
      <rect x="294" y="67" width="151" height="75" rx="4" />
      <text x="312" y="93" className="diagram-caption">RETURN INVENTORY</text>
      <text x="312" y="121" className="diagram-value amber">{value(RETURN)}</text>
    </g>
    <g {...target("pump")}>
      <rect x="504" y="60" width="123" height="90" rx="4" />
      <circle className={`equipment-icon ${pump === "RUNNING" ? "good" : ""}`} cx="528" cy="85" r="10" />
      <path className="equipment-icon" d="M525 80 L532 85 L525 90z" />
      <text x="546" y="89" className="diagram-name">P-101</text>
      <text x="520" y="117" className="diagram-value">{value(FLOW)}</text>
      <text x="520" y="136" className={`diagram-caption ${pump === "RUNNING" ? "good" : ""}`}>{pump}</text>
    </g>
    <g {...target("chiller")}>
      <rect x="716" y="155" width="174" height="80" rx="4" />
      <path className="equipment-icon cyan" d="M737 170 V193 M727 176 L747 187 M727 187 L747 176" />
      <text x="756" y="184" className="diagram-name">CH-01 · Evaporator</text>
      <text x="731" y="211" className="diagram-value cyan">{value("chiller.ch01.actual_cooling")}</text>
      <text x="875" y="212" textAnchor="end" className={`diagram-caption ${chiller === "FAULTED" ? "critical" : chiller === "RUNNING" ? "good" : ""}`}>
        {chiller}
      </text>
    </g>
    <g {...target("supply")}>
      <rect x="438" y="258" width="170" height="74" rx="4" />
      <text x="455" y="284" className="diagram-caption">SUPPLY INVENTORY</text>
      <text x="455" y="311" className="diagram-value cyan">{value(SUPPLY)}</text>
    </g>
    <text x="890" y="351" textAnchor="end" className="diagram-caption">
      {moving ? "CIRCULATING" : knownFlow && flow === 0 ? "ZERO FLOW" : "FLOW UNKNOWN"}
    </text>
  </svg></div>;
}

export function Overview({ snapshot, live, grafana }: { snapshot: Snapshot; live: boolean; grafana: string }) {
  const [selected, select] = useState<Equipment>("chiller");
  const [trend, showTrend] = useState(false);
  const equipment = details[selected];
  return <>
    <div className="metric-grid">{PLANT_VALUES.map(([id, title, color]) => {
      const signal = snapshot.signals[id];
      return <article className="metric" key={id}>
        <div className="metric-label">{title}</div>
        <div className={`metric-value ${color}`}>{signalText(signal)} <small>{signal?.unit}</small></div>
        <div className="signal-meta" title={signal ? `${signal.timing} · t=${signal.simulation_time_s} s` : ""}>
          <span className={signal?.quality === "GOOD" && live ? "good" : "amber"}>
            {signal ? live ? signal.quality : "STALE" : "UNKNOWN"}
          </span>
          <span>{live && snapshot.age_s !== null ? `${Math.max(0, snapshot.age_s).toFixed(1)} s ago` : "—"}</span>
        </div>
      </article>;
    })}</div>
    <section className="panel diagram">
      <div className="panel-head"><div><h2>Chilled-water process</h2><p>Primary simulation · P-101 / CH-01</p></div>
        <div className="legend"><span className="cyan">● Supply</span><span className="amber">● Return</span></div>
      </div>
      <Schematic snapshot={snapshot} live={live} selected={selected}
        select={(key) => { select(key); showTrend(false); }} />
    </section>
    <section className="panel"><div className="panel-head"><h2>{equipment.title}</h2>
      <button onClick={() => showTrend(!trend)}>{trend ? "Hide trend" : "View trend"}</button></div>
      <SignalTable rows={equipment.rows} snapshot={snapshot} live={live} />
      {trend && <Historian key={equipment.trend} initial={equipment.trend} grafana={grafana} embedded />}
    </section>
  </>;
}

const INTENT = [
  ["request.run", "Accepted RUN intent"], ["request.mode", "Accepted mode"],
  ["control.chws.setpoint", "Accepted setpoint"], ["request.reset", "Pending RESET pulse"],
  ["pump.p101.manual_request", "Stored manual pump intent"], ["chiller.ch01.manual_request", "Stored manual chiller intent"],
];
const PID = [
  ["control.chws.mode", "Applied mode"], ["control.chws.applied_setpoint", "Applied setpoint"],
  ["control.chws.process_variable", "PID process variable"], ["control.chws.error", "PID error"],
  ["control.chws.p_term", "Proportional term"], ["control.chws.i_term", "Integral term"],
  ["control.chws.d_term", "Derivative term"], ["control.chws.output", "PID output"],
];
const COMMANDS = [...details.pump.rows, ...details.chiller.rows.slice(0, 6),
  ["pump.p101.run_requested", "Sequence pump request"], ["chiller.ch01.run_requested", "Sequence chiller request"]];
const SAFETY = [
  ["permissive.chiller.pump_running", "Pump running proof"],
  ["permissive.chiller.minimum_flow", "Minimum flow proof"],
  ["permissive.chiller.no_hard_trip", "No hard trip"],
  ["interlock.chiller.loss_of_flow", "Loss-of-flow interlock"],
  ["interlock.chiller.pump_unavailable", "Pump unavailable interlock"],
  ["alarm.chiller_tripped", "CHILLER_TRIPPED"], ["alarm.loss_of_flow", "LOSS_OF_FLOW"],
  ["alarm.chws_high", "CHWS_HIGH"], ["alarm.chws_low", "CHWS_LOW"],
];

export function Controls({ snapshot, live, grafana }: { snapshot: Snapshot; live: boolean; grafana: string }) {
  return <>
    {[
      ["Accepted intent", INTENT], ["Applied controller state", PID],
      ["Sequencing, final commands and observations", COMMANDS], ["Permissives, interlocks and alarms", SAFETY],
    ].map(([title, rows]) => <section className="panel" key={String(title)}>
      <div className="panel-head"><h2>{String(title)}</h2></div>
      <SignalTable rows={rows as string[][]} snapshot={snapshot} live={live} />
    </section>)}
    <section className="panel"><div className="panel-head"><h2>Alarm history</h2></div>
      <Historian initial="alarm.chiller_tripped" grafana={grafana} embedded />
    </section>
  </>;
}

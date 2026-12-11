import { useState, type FormEvent, type ReactNode } from "react";
import { api, useResource, type Job } from "./api";
import { State } from "./plant";
import { SimTraces } from "./trends";

function JSONDetails({ title, data }: { title: string; data: unknown }) {
  return <details><summary>{title}</summary><pre>{JSON.stringify(data, null, 2)}</pre></details>;
}

const completedRun = (job: Job) => job.status !== "running";

function useJob(kind: string, endpoint: string) {
  const [id, select] = useState("");
  const [error, setError] = useState("");
  const [starting, setStarting] = useState(false);
  const run = async (body: object) => {
    setStarting(true);
    setError("");
    try {
      const result = await api<{ id: string }>(endpoint, body);
      select(result.id);
    } catch (error) {
      setError(String(error));
    } finally {
      setStarting(false);
    }
  };
  const job = useResource<Job>(id ? `jobs/${id}` : null, 1100, completedRun);
  const runs = useResource<Pick<Job, "id" | "status" | "created_at">[]>(`jobs?kind=${kind}`, 4000);
  return { id, select, run, error: error || job?.error, job: job?.data, starting, runs: runs?.data };
}

function RunPanel({ run, children }: { run: ReturnType<typeof useJob>; children?: ReactNode }) {
  const { job, error, id, runs, select } = run;
  return <section className="panel">
    <div className="panel-head"><h2>Run evidence</h2>
      <label className="inline-label">Recent runs
        <select aria-label="Recent runs" value={id} onChange={(e) => select(e.target.value)}>
          <option value="">Select a run</option>
          {id && !runs?.some((entry) => entry.id === id) && <option value={id}>{id.slice(0, 8)}</option>}
          {runs?.map((entry) => <option key={entry.id} value={entry.id}>
            {new Date(entry.created_at).toLocaleString()} · {entry.status}
          </option>)}
        </select>
      </label>
    </div>
    <div className="panel-body">
      {error && <p className="notice amber" role="alert">{error}</p>}
      {!job && !id && <p className="empty">Run an experiment or select previous evidence.</p>}
      {!job && !!id && <p className="empty">Loading run…</p>}
      {job && <>
        <div className="run-status" role="status"><State value={job.outcome ?? job.status} /><span>{job.phase}</span>
          <code>{job.id.slice(0, 8)}</code></div>
        {job.status === "running" && (
          <progress aria-label={job.phase} {...(job.progress !== undefined && { value: job.progress, max: 100 })} />
        )}
        {job.error && <p role="status" className="amber">{job.error}</p>}
        {children}
        {!!job.files?.length && <div className="file-grid">
          {job.files.map((name) => <a key={name} className="button"
            href={`/api/jobs/${job.id}/files/${name}`}>{name} ↓</a>)}
        </div>}
      </>}
    </div>
  </section>;
}
const titleCase = (id: string) => id.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());

type Scenario = {
  id: string; steps: number; infrastructure: string; available: boolean;
  definition: { faults: { id: string; type: string; target: string; start: number; end?: number }[];
    checks: { check: string; fault?: string }[] };
};
const SCENARIO_DESCRIPTIONS: Record<string, string> = {
  baseline_normal: "Start the pump and chiller and observe normal operation under the fixed baseline load.",
  hydraulic_restriction_trip: "Raise modeled loop resistance until circulation proof is lost. Observe the same-scan chiller trip, latch and supervised recovery.",
  hydraulic_restriction_moderate: "Increase loop resistance and compare the resulting mass flow and differential head.",
  chiller_capacity_derate: "Reduce available evaporator capacity and observe the supply temperature response and cooling shortfall.",
  high_thermal_load: "Apply a larger building load and observe the thermal response within the chiller capacity limits.",
  modbus_disconnect_recover: "Interrupt only the experiment’s Modbus listener. OPC UA remains a separate acquisition source.",
  opcua_disconnect_recover: "Interrupt only the experiment’s OPC UA listener and observe resubscription after recovery.",
};

export function FaultLab() {
  const scenarios = useResource<Scenario[]>("scenarios");
  const [selected, select] = useState("hydraulic_restriction_trip");
  const [seed, changeSeed] = useState("42");
  const run = useJob("fault", "faults");
  const scenario = scenarios?.data?.find((item) => item.id === selected);
  const submit = (event: FormEvent) => { event.preventDefault(); void run.run({ scenario: selected, seed: Number(seed) }); };
  return <>
    <section className="panel"><div className="panel-head"><div><h2>Scenario definition</h2>
      <p>Detached fault-lab instance · Independent controls, physical state and evidence</p></div></div>
      <form className="panel-body" onSubmit={submit}>
        <div className="fields">
          <label>Scenario<select value={selected} onChange={(e) => select(e.target.value)}>
            {scenarios?.data?.map((item) => <option key={item.id} value={item.id}>{titleCase(item.id)}</option>)}
          </select></label>
          <label>Random seed<input type="number" value={seed} min={0} max={4294967295} required
            onChange={(e) => changeSeed(e.target.value)} /></label>
          <button className="primary" disabled={!scenario?.available || run.starting || run.job?.status === "running"}>Run scenario</button>
        </div>
        {scenarios?.error && <p role="alert" className="amber">{scenarios.error}</p>}
        {scenario && <>
          <p>{SCENARIO_DESCRIPTIONS[scenario.id] ?? "Run the built-in fault schedule and compare observed responses with its engineering assertions."}</p>
          {!scenario.available && <p className="notice amber">This scenario requires disposable native {scenario.infrastructure} services. See the deployment runbook.</p>}
          <p className="muted">{scenario.steps} scans · {scenario.infrastructure === "none" ? "Local model" : scenario.infrastructure + " lab"}</p>
          <div className="definition"><div><h3>Scheduled changes</h3>
            <ul>{scenario.definition.faults.map((f) => <li key={f.id}>{titleCase(f.type.toLowerCase())} · {f.target} · {f.start}{f.end ? `–${f.end}` : ""} s</li>)}</ul></div>
            <div><h3>Expected checks</h3>
              <ul>{scenario.definition.checks.map((check, index) => <li key={index}>{titleCase(check.check)}</li>)}</ul></div></div>
          <JSONDetails title="Exact input and timing parameters" data={scenario.definition} />
        </>}
      </form>
    </section>
    <RunPanel run={run}>
      {run.job?.experiment_run_id && <p className="mono muted">Isolated experiment {run.job.experiment_run_id}</p>}
      {run.job?.trace && <SimTraces traces={{ Experiment: run.job.trace }} />}
      {run.job?.assertions && <JSONDetails title="Engineering checks and evidence" data={run.job.assertions} />}
    </RunPanel>
  </>;
}

type Checkpoint = {
  id: string; origin: string;
  checkpoint: { fingerprint: string; source_revision: string | null;
    scan: { time_s: number; simulation: { dt_s: number } } };
};
const INTERVENTIONS = {
  setpoint_c: { name: "CHWS setpoint (°C)", value: 8, min: 4, max: 20 },
  resistance_factor: { name: "Hydraulic resistance multiplier", value: 1.3, min: 1, max: 10000 },
  capacity_factor: { name: "Chiller remaining capacity fraction", value: .65, min: .001, max: 1 },
};

export function DigitalTwin() {
  const registry = useResource<Checkpoint[]>("checkpoints");
  const [id, select] = useState("");
  const [kind, setKind] = useState<keyof typeof INTERVENTIONS>("setpoint_c");
  const [value, setValue] = useState("8");
  const [horizon, setHorizon] = useState("120");
  const run = useJob("twin", "twins");
  const selected = registry?.data?.find((item) => item.id === id) ?? registry?.data?.[0];
  const limits = INTERVENTIONS[kind];
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (selected) void run.run({ checkpoint_id: selected.id, kind, value: Number(value), horizon_s: Number(horizon) });
  };
  return <>
    <section className="panel"><div className="panel-head"><div><h2>Counterfactual comparison</h2>
      <p>Detached model · Both trajectories begin from the same checkpoint</p></div></div>
      <form className="panel-body" onSubmit={submit}>
        <div className="fields">
          <label>Authorized checkpoint<select value={selected?.id ?? ""} onChange={(e) => select(e.target.value)}>
            {registry?.data?.map((item) => <option key={item.id} value={item.id}>
              {item.origin} · {item.checkpoint.scan.time_s} s · {item.id.slice(0, 8)}</option>)}
          </select></label>
          <label>Intervention<select aria-label="Intervention" value={kind} onChange={(e) => {
            const next = e.target.value as keyof typeof INTERVENTIONS; setKind(next); setValue(String(INTERVENTIONS[next].value));
          }}>
            {Object.entries(INTERVENTIONS).map(([key, entry]) => <option key={key} value={key}>{entry.name}</option>)}
          </select></label>
          <label>{limits.name}<input type="number" min={limits.min} max={limits.max} step="any" value={value}
            onChange={(e) => setValue(e.target.value)} required /></label>
          <label>Horizon (s)<input type="number" min="1" max="300" step="any" value={horizon}
            onChange={(e) => setHorizon(e.target.value)} required /></label>
        </div>
        {registry?.error && <p role="alert" className="amber">{registry.error}</p>}
        {selected ? <>
          <p className="muted">Model revision {selected.checkpoint.source_revision?.slice(0, 12) ?? "unavailable"} ·
            timestep {selected.checkpoint.scan.simulation.dt_s} s · fingerprint <code>{selected.checkpoint.fingerprint.slice(0, 12)}</code></p>
          <JSONDetails title="Inspect captured state and provenance" data={selected.checkpoint} />
        </> : <p className="notice amber">Waiting for an approved checkpoint.</p>}
        <p>Interventions begin at the capture boundary. Physical disturbances remain active for the selected horizon. The model keeps the captured plant and controller configuration.</p>
        <button className="primary" disabled={!selected || run.starting || run.job?.status === "running"}>Compare trajectories</button>
      </form>
    </section>
    <RunPanel run={run}>
      {run.job?.label && <p className="notice cyan">{run.job.label}</p>}
      {run.job?.traces && <SimTraces traces={run.job.traces} />}
      {run.job?.summary != null && <JSONDetails title="Engineering summary and differences from baseline" data={run.job.summary} />}
    </RunPanel>
  </>;
}

const PROMPTS = [
  "Why did CH-01 trip?",
  "Is the chilled-water loop operating normally?",
  "What caused the increase in supply temperature?",
  "What happens if hydraulic resistance increases by 30%?",
];

function ReportValue({ value }: { value: unknown }): ReactNode {
  if (value == null || value === "") return <span className="muted">—</span>;
  if (Array.isArray(value)) return <ul>{value.map((item, i) =>
    <li key={i}><ReportValue value={item} /></li>)}</ul>;
  if (typeof value === "object") return <dl className="report-fields">{Object.entries(value).map(([key, item]) =>
    <div key={key}><dt>{titleCase(key)}</dt><dd><ReportValue value={item} /></dd></div>)}</dl>;
  return String(value);
}

export function Investigator({ enabled }: { enabled: boolean }) {
  const [question, setQuestion] = useState("");
  const [window, setWindow] = useState(15);
  const [identity, setIdentity] = useState("");
  const run = useJob("investigation", "investigations");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run.run({ question, minutes: window, ...(identity.trim() && { source_run_id: identity.trim() }) });
  };
  return <>
    <section className="panel"><div className="panel-head"><div><h2>Engineering investigation</h2>
      <p>Read-only · Historian evidence, engineering references and authorized detached forecasts</p></div>
      <State value={enabled ? "Available" : "Unconfigured"} /></div>
      <form className="panel-body" onSubmit={submit}>
        {!enabled && <p className="notice amber">Set a server-side OpenAI API key to enable investigations.</p>}
        <label>Question<textarea value={question} maxLength={2000} rows={3} required
          onChange={(e) => setQuestion(e.target.value)} placeholder="What behavior should the investigator explain?" /></label>
        <div className="prompt-list">{PROMPTS.map((text) =>
          <button type="button" key={text} onClick={() => setQuestion(text)}>{text}</button>)}</div>
        <div className="fields">
          <label>Observed window<select value={window} onChange={(e) => setWindow(Number(e.target.value))}>
            {[5, 15, 60].map((minutes) => <option key={minutes} value={minutes}>Last {minutes} minutes</option>)}
          </select></label>
          <label>Acquisition run UUID<input value={identity} maxLength={36} placeholder="All runs"
            onChange={(e) => setIdentity(e.target.value)} /></label>
          <button className="primary" disabled={!enabled || run.starting || run.job?.status === "running"}>Investigate</button>
        </div>
      </form>
    </section>
    <RunPanel run={run}>
      {run.job?.investigation_id && <p className="mono muted">Investigation {run.job.investigation_id}</p>}
      {run.job?.report && <div className="report"><ReportValue value={run.job.report} /></div>}
      {run.job?.evidence?.map((entry) =>
        <JSONDetails key={entry.evidence_id} title={`${entry.evidence_id} · ${titleCase(entry.kind)}`} data={entry.data} />)}
    </RunPanel>
  </>;
}

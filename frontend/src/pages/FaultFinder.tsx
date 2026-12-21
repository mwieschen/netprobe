import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  api, ApiError, FaultConfig, FaultProbe, FaultRole, FaultRun, FaultRunSummary, FaultStatus, FaultSuspect, FaultTarget,
  RemoteProbe, Report, ReportProfile,
} from "../api";
import { useAuth } from "../auth";
import { ErrorBox, Modal } from "../components/common";
import { fmtDateTime, fmtNum } from "../util";

const ROLES: { value: FaultRole; label: string; hint: string }[] = [
  { value: "switch", label: "Switch", hint: "Verwaltungsadresse, z. B. 192.168.1.2" },
  { value: "lan", label: "Gerät im LAN (Kabel)", hint: "z. B. Server, NAS, Drucker, Telefon" },
  { value: "wlan", label: "Gerät im WLAN", hint: "z. B. Notebook oder Access Point" },
  { value: "vpn", label: "Ziel hinter dem VPN", hint: "interne Adresse am anderen Standort" },
  { value: "vpn_peer", label: "VPN-Gegenstelle", hint: "öffentliche Adresse des anderen Standorts" },
  { value: "service", label: "Dienst / Server", hint: "z. B. Telefonanlage oder Cloud-Server" },
];

const DURATIONS = [
  { value: 30, label: "30 Sekunden (schnell)" },
  { value: 60, label: "1 Minute (Standard)" },
  { value: 300, label: "5 Minuten (gründlich)" },
  { value: 900, label: "15 Minuten (sporadische Fehler)" },
];

const HISTORY = [
  { value: 0, label: "nicht einbeziehen" },
  { value: 24, label: "letzte 24 Stunden" },
  { value: 72, label: "letzte 3 Tage" },
  { value: 168, label: "letzte 7 Tage" },
  { value: 720, label: "letzte 30 Tage" },
];

const DEFAULTS: FaultConfig = {
  targets: [], interface: "", duration_s: 60, speedtest: true, expected_down: null, expected_up: null, history_hours: 24,
  probe_ids: null, throughput: true,
};

const STATUS: Record<FaultStatus, string> = {
  ok: "in Ordnung", warn: "auffällig", fail: "gestört", info: "Folge", nodata: "nicht geprüft",
};
const BADGE = { ok: "ok", warn: "warn", fail: "err", info: "dim" } as const;
const LEVELS = [
  { cls: "ok", label: "in Ordnung" }, { cls: "warn", label: "auffällig" },
  { cls: "err", label: "gestört" }, { cls: "err", label: "keine Antwort" },
];
const SEVERITY = {
  ok: { cls: "ok", label: "in Ordnung" }, warning: { cls: "warn", label: "auffällig" }, critical: { cls: "err", label: "kritisch" },
};

function levelBadge(level: FaultRunSummary["level"]) {
  return level ? <span className={`badge ${BADGE[level]}`}>{level === "ok" ? "ohne Befund" : STATUS[level]}</span> : null;
}

export default function FaultFinderPage() {
  const { isAdmin } = useAuth();
  const [cfg, setCfg] = useState<FaultConfig>(DEFAULTS);
  const [runs, setRuns] = useState<FaultRunSummary[]>([]);
  const [runId, setRunId] = useState<number | null>(null);
  const [run, setRun] = useState<FaultRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  const loadRuns = () =>
    api.get<FaultRunSummary[]>("/api/faultfinder/runs?limit=30").then((rows) => {
      setRuns(rows);
      return rows;
    });

  useEffect(() => {
    api.get<Partial<FaultConfig>>("/api/faultfinder/config").then((c) => setCfg({ ...DEFAULTS, ...c })).catch(() => {});
    loadRuns().then((rows) => rows.length && setRunId(rows[0].id)).catch((e: ApiError) => setError(e.detail));
  }, []);

  // Ausgewählten Lauf laden und, solange er läuft, den Fortschritt abfragen.
  useEffect(() => {
    if (runId === null) return;
    let timer: number | undefined;
    let stop = false;
    let wasRunning = false;
    async function poll() {
      try {
        const r = await api.get<FaultRun>(`/api/faultfinder/runs/${runId}`);
        if (stop) return;
        setRun(r);
        if (r.status === "running") {
          wasRunning = true;
          timer = window.setTimeout(poll, 1500);
        } else if (wasRunning) {
          loadRuns().catch(() => {});
        }
      } catch (e) {
        if (stop) return;
        // Kurze Aussetzer dürfen eine laufende Messung nicht aus der Anzeige werfen.
        if (wasRunning) timer = window.setTimeout(poll, 3000);
        else setError((e as ApiError).detail ?? "Lauf konnte nicht geladen werden");
      }
    }
    void poll();
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
  }, [runId]);

  const running = run?.status === "running" || starting;

  async function start() {
    setError(null);
    setStarting(true);
    try {
      const targets = cfg.targets.filter((t) => t.host.trim()).map((t) => ({ ...t, host: t.host.trim() }));
      const r = await api.post<FaultRunSummary>("/api/faultfinder/runs", { ...cfg, targets });
      setRun({ ...r, results: null });
      setRunId(r.id);
      loadRuns().catch(() => {});
    } catch (e) {
      const detail = (e as ApiError).detail as unknown;
      setError(typeof detail === "string" ? detail : "Bitte die Eingaben prüfen (Adresse, Port).");
    } finally {
      setStarting(false);
    }
  }

  async function remove(id: number) {
    if (!confirm("Diese Fehlersuche löschen?")) return;
    try {
      await api.del(`/api/faultfinder/runs/${id}`);
      const rows = await loadRuns();
      if (id === runId) {
        setRun(null);
        setRunId(rows[0]?.id ?? null);
      }
    } catch (e) {
      setError((e as ApiError).detail);
    }
  }

  return (
    <div>
      <div className="topbar">
        <div>
          <h1>Fehlersuche</h1>
          <div className="muted">
            Misst den ganzen Weg gleichzeitig – Messanschluss, Switche, Router, Internet, DNS, VPN – und nennt den
            Abschnitt, in dem der Fehler wahrscheinlich liegt.
          </div>
        </div>
        {isAdmin && (
          <button className="primary" onClick={start} disabled={running}>
            {running ? "Messung läuft…" : "Fehlersuche starten"}
          </button>
        )}
      </div>
      <ErrorBox error={error} />

      {run?.status === "running" && (
        <div className="card" style={{ marginBottom: 16 }}>
          <strong>{run.phase || "Start"}</strong>
          <div className="ff-progress"><div style={{ width: `${run.progress}%` }} /></div>
        </div>
      )}
      {run?.status === "error" && <ErrorBox error={`Messung vom ${fmtDateTime(run.ts)} fehlgeschlagen: ${run.error}`} />}
      {run?.results && <Result key={run.id} run={run} results={run.results} isAdmin={isAdmin} />}

      {isAdmin && <Setup cfg={cfg} onChange={setCfg} open={!run?.results} key={run?.results ? "done" : "new"} />}

      {runs.length > 0 && (
        <div className="card" style={{ marginTop: 16 }}>
          <h2>Bisherige Läufe</h2>
          <div className="table-scroll">
            <table>
              <thead><tr><th>Zeitpunkt</th><th>Ergebnis</th><th /><th /></tr></thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id} style={{ background: r.id === runId ? "var(--bg)" : undefined }}>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtDateTime(r.ts)}</td>
                    <td>{r.status === "running" ? "läuft…" : r.status === "error" ? `Fehler: ${r.error}` : r.headline}</td>
                    <td>{levelBadge(r.level)}</td>
                    <td>
                      <div className="row" style={{ justifyContent: "flex-end", flexWrap: "nowrap" }}>
                        <button onClick={() => setRunId(r.id)}>Anzeigen</button>
                        {isAdmin && r.status !== "running" && (
                          <button className="danger" onClick={() => remove(r.id)}>Löschen</button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

function Setup({ cfg, onChange, open }: { cfg: FaultConfig; onChange: (c: FaultConfig) => void; open: boolean }) {
  const set = (patch: Partial<FaultConfig>) => onChange({ ...cfg, ...patch });
  const setTarget = (i: number, patch: Partial<FaultTarget>) =>
    set({ targets: cfg.targets.map((t, j) => (j === i ? { ...t, ...patch } : t)) });
  const add = (role: FaultRole) => set({ targets: [...cfg.targets, { role, name: "", host: "", port: null, community: "" }] });
  const num = (v: string) => (v === "" ? null : Number(v));

  return (
    <details className="card" open={open} style={{ marginTop: 16 }}>
      <summary style={{ cursor: "pointer", fontWeight: 600 }}>Messung einrichten</summary>
      <p className="muted">
        Router, Provider, Internet und DNS werden automatisch erkannt. Je mehr eigene Ziele angegeben sind, desto genauer
        wird die Eingrenzung – mindestens ein Switch oder Gerät im LAN ist empfehlenswert.
      </p>
      <ProbeSelect cfg={cfg} set={set} />
      {cfg.targets.map((t, i) => {
        const role = ROLES.find((r) => r.value === t.role);
        return (
          <div className="ff-target" key={i}>
            <select aria-label="Art" value={t.role} onChange={(e) => setTarget(i, { role: e.target.value as FaultRole })}>
              {ROLES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
            <input aria-label="Name" placeholder="Name" value={t.name} onChange={(e) => setTarget(i, { name: e.target.value })} />
            <input
              aria-label="Adresse" placeholder={role?.hint} value={t.host}
              onChange={(e) => setTarget(i, { host: e.target.value })}
            />
            <input
              aria-label="TCP-Port" type="number" min={1} max={65535} placeholder="TCP-Port" value={t.port ?? ""}
              onChange={(e) => setTarget(i, { port: num(e.target.value) })}
            />
            {t.role === "switch" ? (
              <input
                aria-label="SNMP-Community" type="password" autoComplete="off" placeholder="SNMP-Community"
                title="Optional, nur lesend (SNMPv2c). Wird nicht gespeichert und muss vor jeder Messung eingegeben werden."
                value={t.community ?? ""} onChange={(e) => setTarget(i, { community: e.target.value })}
              />
            ) : <span />}
            <button aria-label="Ziel entfernen" onClick={() => set({ targets: cfg.targets.filter((_, j) => j !== i) })}>✕</button>
          </div>
        );
      })}
      {cfg.targets.some((t) => t.role === "switch") && (
        <p className="muted" style={{ fontSize: 12 }}>
          Mit SNMP-Community (v2c, nur lesend) werden die Fehlerzähler jedes Switchports vor und nach der Messung verglichen.
          Die Community wird nicht gespeichert.
        </p>
      )}
      <div className="row" style={{ marginBottom: 16 }}>
        {cfg.targets.length < 20 && ROLES.map((r) => (
          <button key={r.value} className="rb-chip" onClick={() => add(r.value)}>+ {r.label}</button>
        ))}
      </div>
      <div className="grid cols-3">
        <div className="field">
          <label htmlFor="ff-dur">Messdauer</label>
          <select id="ff-dur" value={cfg.duration_s} onChange={(e) => set({ duration_s: Number(e.target.value) })}>
            {DURATIONS.map((d) => <option key={d.value} value={d.value}>{d.label}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="ff-hist">Gespeicherte Tests einbeziehen</label>
          <select id="ff-hist" value={cfg.history_hours} onChange={(e) => set({ history_hours: Number(e.target.value) })}>
            {HISTORY.map((h) => <option key={h.value} value={h.value}>{h.label}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor="ff-if">Schnittstelle</label>
          <input id="ff-if" placeholder="automatisch" value={cfg.interface} onChange={(e) => set({ interface: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="ff-down">Vereinbarter Download (Mbit/s)</label>
          <input id="ff-down" type="number" min={1} value={cfg.expected_down ?? ""} onChange={(e) => set({ expected_down: num(e.target.value) })} />
        </div>
        <div className="field">
          <label htmlFor="ff-up">Vereinbarter Upload (Mbit/s)</label>
          <input id="ff-up" type="number" min={1} value={cfg.expected_up ?? ""} onChange={(e) => set({ expected_up: num(e.target.value) })} />
        </div>
        <label className="chk">
          <input type="checkbox" checked={cfg.speedtest} onChange={(e) => set({ speedtest: e.target.checked })} />
          Speedtest unter Last (belegt die Leitung etwa 30 Sekunden)
        </label>
      </div>
    </details>
  );
}

/** Mitmessende Probes; ohne eigene Auswahl alle, die gerade verbunden sind. */
function ProbeSelect({ cfg, set }: { cfg: FaultConfig; set: (patch: Partial<FaultConfig>) => void }) {
  const [probes, setProbes] = useState<RemoteProbe[]>([]);
  useEffect(() => {
    const load = () =>
      api.get<RemoteProbe[]>("/api/remote-probes").then((r) => setProbes(r.filter((p) => p.status === "active"))).catch(() => {});
    void load();
    const timer = window.setInterval(load, 10000);
    return () => window.clearInterval(timer);
  }, []);

  if (probes.length === 0) {
    return (
      <p className="muted">
        Mit einem zweiten netprobe an einem anderen Switch oder Standort lässt sich der Fehler einer Strecke zuordnen:{" "}
        <Link to="/probes">Probe hinzufügen</Link>
      </p>
    );
  }
  const chosen = cfg.probe_ids ?? probes.filter((p) => p.online).map((p) => p.id);
  const toggle = (id: number, on: boolean) => set({ probe_ids: on ? [...chosen, id] : chosen.filter((x) => x !== id) });
  return (
    <div style={{ marginBottom: 16 }}>
      <div className="muted" style={{ marginBottom: 6 }}>Diese Probes messen mit</div>
      <div className="row">
        {probes.map((p) => (
          <label key={p.id} className="chk">
            <input type="checkbox" checked={chosen.includes(p.id)} onChange={(e) => toggle(p.id, e.target.checked)} />
            {p.name} <span className={`badge ${p.online ? "ok" : "err"}`}>{p.online ? "verbunden" : "nicht verbunden"}</span>
          </label>
        ))}
      </div>
      <label className="chk" style={{ marginTop: 8 }}>
        <input type="checkbox" checked={cfg.throughput} onChange={(e) => set({ throughput: e.target.checked })} />
        Durchsatz zwischen den Geräten messen (belegt LAN bzw. VPN je Probe etwa 20 Sekunden)
      </label>
    </div>
  );
}

function Probes({ probes }: { probes: FaultProbe[] }) {
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <h2>Weitere Messpunkte</h2>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Von</th><th>Nach</th><th className="num">Verlust</th><th className="num">Latenz ø</th>
              <th className="num">max</th><th className="num">Jitter</th>
            </tr>
          </thead>
          <tbody>
            {probes.map((p) => [
              <tr key={p.id} style={{ background: "var(--bg)" }}>
                <td colSpan={6}>
                  <strong>{p.name}</strong> <span className="muted">
                    {[
                      p.location,
                      p.error && `nicht ausgewertet: ${p.error}`,
                      p.throughput?.to_master != null &&
                        `Durchsatz ${fmtNum(p.throughput.to_master, 0, "Mbit/s")} zum Messgerät, ${fmtNum(p.throughput.from_master, 0, "Mbit/s")} zurück`,
                      p.speed && `Internet dort ${fmtNum(p.speed.down, 0)}/${fmtNum(p.speed.up, 0, "Mbit/s")}`,
                    ].filter(Boolean).join(" · ")}
                  </span>
                </td>
              </tr>,
              ...(p.targets ?? []).map((t) => (
                <tr key={`${p.id}-${t.key}`}>
                  <td className="muted">{p.name}</td>
                  <td>{t.name}<div className="muted" style={{ fontSize: 12 }}>{t.host}</div></td>
                  <td className="num">{fmtNum(t.idle.loss_pct, 1, "%")}</td>
                  <td className="num">{fmtNum(t.idle.avg, 1, "ms")}</td>
                  <td className="num">{fmtNum(t.idle.max, 1, "ms")}</td>
                  <td className="num">{fmtNum(t.idle.jitter, 1, "ms")}</td>
                </tr>
              )),
            ])}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Result({ run, results, isAdmin }: { run: FaultRun; results: NonNullable<FaultRun["results"]>; isAdmin: boolean }) {
  const [showReport, setShowReport] = useState(false);
  const [report, setReport] = useState<Report | null>(null);
  const [monitor, setMonitor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { data, verdict } = results;
  const suspects = verdict.suspects.filter((s) => s.level !== "info");
  const labels = Object.fromEntries(verdict.segments.map((s) => [s.key, s.label]));
  const byId = new Map(verdict.targets.map((t) => [t.id, t]));
  const history = data.history.items ?? [];

  async function startMonitor() {
    setError(null);
    try {
      const r = await api.post<{ started: number; already_running: number }>(`/api/faultfinder/runs/${run.id}/monitor`);
      setMonitor(
        `Dauerüberwachung läuft: ${r.started} Dauerping${r.started === 1 ? "" : "s"} gestartet` +
        (r.already_running ? `, ${r.already_running} liefen bereits` : "") +
        ". Später die Fehlersuche erneut starten – die gesammelten Werte fließen dann ein.",
      );
    } catch (e) {
      setError((e as ApiError).detail);
    }
  }

  return (
    <>
      <div className={`card ff-verdict ${verdict.level}`}>
        <h2>{verdict.headline}</h2>
        <div className="muted">Messung vom {fmtDateTime(run.ts)}</div>
        {isAdmin && (
          <div className="row" style={{ marginTop: 12 }}>
            <button className="primary" onClick={() => setShowReport(true)}>Bericht erstellen</button>
            <button onClick={startMonitor} disabled={!!monitor}>Dauerüberwachung starten</button>
            {report && (
              <>
                <a href={report.html_url} target="_blank" rel="noreferrer">Bericht {report.report_no} öffnen</a>
                {report.pdf_url && <a href={report.pdf_url}>PDF herunterladen</a>}
              </>
            )}
          </div>
        )}
        {monitor && <div className="info-box" style={{ margin: "12px 0 0" }}>{monitor}</div>}
      </div>
      <ErrorBox error={error} />

      <div className="ff-chain">
        {verdict.segments.map((s) => (
          <div key={s.key} className={`ff-seg ${s.status}`}>
            <strong>{s.label}</strong>
            <span>{STATUS[s.status]}</span>
            {s.status !== "nodata" && <p>{s.text}</p>}
          </div>
        ))}
      </div>

      {suspects.map((s, i) => <Suspect key={s.cause} s={s} rank={i + 1} />)}

      <div className="card" style={{ marginBottom: 16 }}>
        <h2>Messwerte</h2>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Ziel</th><th className="num">Verlust</th><th className="num">Latenz ø</th><th className="num">max</th>
                <th className="num">Jitter</th><th className="num">ø unter Last</th><th>Weiteres</th><th>Befund</th>
              </tr>
            </thead>
            <tbody>
              {data.targets.map((t) => {
                const v = byId.get(t.id);
                const lv = v && v.level !== null ? LEVELS[v.level] : null;
                return (
                  <tr key={t.id}>
                    <td>{t.name}<div className="muted" style={{ fontSize: 12 }}>{t.host}</div></td>
                    <td className="num">{fmtNum(t.idle?.loss_pct, 1, "%")}</td>
                    <td className="num">{fmtNum(t.idle?.avg, 1, "ms")}</td>
                    <td className="num">{fmtNum(t.idle?.max, 1, "ms")}</td>
                    <td className="num">{fmtNum(t.idle?.jitter, 1, "ms")}</td>
                    <td className="num">{fmtNum(t.load?.avg, 1, "ms")}</td>
                    <td>
                      {[
                        t.tcp && `Port ${t.port}: ${t.tcp.ok}/${t.tcp.ok + t.tcp.failed}`,
                        t.mtu?.ok && `MTU ${t.mtu.path_mtu}`,
                      ].filter(Boolean).join(", ")}
                    </td>
                    <td>
                      <span className={`badge ${v?.blocked ? "dim" : lv?.cls ?? "dim"}`}>
                        {v?.blocked ? "Ping gesperrt" : lv?.label ?? "nicht gemessen"}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {data.speed && (
          <p className="muted">Speedtest: Download {fmtNum(data.speed.down, 1, "Mbit/s")}, Upload {fmtNum(data.speed.up, 1, "Mbit/s")}</p>
        )}
      </div>

      {!!data.probes?.length && <Probes probes={data.probes} />}

      {history.length > 0 && (
        <details className="card" style={{ marginBottom: 16 }}>
          <summary style={{ cursor: "pointer", fontWeight: 600 }}>Einbezogene gespeicherte Tests ({history.length})</summary>
          <div className="table-scroll">
            <table>
              <thead><tr><th>Abschnitt</th><th>Test</th><th>Kernwerte</th><th className="num">Ausfälle</th><th>Bewertung</th></tr></thead>
              <tbody>
                {history.map((h, i) => (
                  <tr key={i}>
                    <td>{labels[h.segment]}</td>
                    <td>{h.type_label}: {h.name}<div className="muted" style={{ fontSize: 12 }}>{h.detail}</div></td>
                    <td>{h.text}</td>
                    <td className="num">{h.outages || "–"}</td>
                    <td><span className={`badge ${SEVERITY[h.severity].cls}`}>{SEVERITY[h.severity].label}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      <div className="grid cols-2">
        {verdict.cleared.length > 0 && (
          <div className="card">
            <h2>Geprüft und unauffällig</h2>
            <ul className="ff-list">{verdict.cleared.map((c, i) => <li key={i}><strong>{labels[c.segment]}:</strong> {c.text}</li>)}</ul>
          </div>
        )}
        {verdict.notes.length + verdict.gaps.length > 0 && (
          <div className="card">
            <h2>Hinweise und Grenzen der Messung</h2>
            <ul className="ff-list">
              {verdict.notes.map((n, i) => <li key={`n${i}`}><strong>{labels[n.segment]}:</strong> {n.text}</li>)}
              {verdict.gaps.map((g, i) => <li key={`g${i}`}>{g}</li>)}
            </ul>
          </div>
        )}
      </div>

      {showReport && (
        <ReportModal
          runId={run.id}
          onClose={() => setShowReport(false)}
          onCreated={(r) => { setReport(r); setShowReport(false); }}
        />
      )}
    </>
  );
}

function Suspect({ s, rank }: { s: FaultSuspect; rank: number }) {
  const now = s.evidence.filter((e) => e.when === "now");
  const past = s.evidence.filter((e) => e.when === "history");
  return (
    <div className={`card ff-verdict ${s.level}`} style={{ marginBottom: 12 }}>
      <div className="row">
        <strong style={{ fontSize: 16 }}>{rank}. {s.title}</strong>
        <span className={`badge ${BADGE[s.level]}`}>{s.confidence}</span>
      </div>
      <div className="grid cols-2" style={{ marginTop: 10 }}>
        <div>
          {now.length > 0 && <><div className="muted">Belege aus der aktuellen Messung</div><ul className="ff-list">{now.map((e, i) => <li key={i}>{e.text}</li>)}</ul></>}
          {past.length > 0 && <><div className="muted">Belege aus dem Verlauf</div><ul className="ff-list">{past.map((e, i) => <li key={i}>{e.text}</li>)}</ul></>}
        </div>
        <div>
          <div className="muted">Empfohlene Schritte</div>
          <ul className="ff-list">{s.actions.map((a, i) => <li key={i}>{a}</li>)}</ul>
        </div>
      </div>
    </div>
  );
}

function ReportModal({ runId, onClose, onCreated }: { runId: number; onClose: () => void; onCreated: (r: Report) => void }) {
  const [form, setForm] = useState({ customer: "", location: "", reference: "", tester: "", conclusion: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.get<ReportProfile>("/api/reports/custom/profile")
      .then((p) => setForm((f) => ({ ...f, tester: f.tester || p.tester }))).catch(() => {});
  }, []);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      onCreated(await api.post<Report>(`/api/faultfinder/runs/${runId}/report`, form));
    } catch (e) {
      setError((e as ApiError).detail);
      setBusy(false);
    }
  }

  const field = (key: "customer" | "location" | "reference" | "tester", label: string) => (
    <div className="field">
      <label htmlFor={`ffr-${key}`}>{label}</label>
      <input id={`ffr-${key}`} maxLength={200} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
    </div>
  );

  return (
    <Modal title="Bericht erstellen" onClose={onClose}>
      <ErrorBox error={error} />
      {field("customer", "Kunde")}
      {field("location", "Standort")}
      {field("reference", "Auftrag / Referenz")}
      {field("tester", "Prüfer")}
      <div className="field">
        <label htmlFor="ffr-conclusion">Eigene Einschätzung (optional, steht oben im Bericht)</label>
        <textarea id="ffr-conclusion" rows={4} value={form.conclusion} onChange={(e) => setForm({ ...form, conclusion: e.target.value })} />
      </div>
      <p className="muted" style={{ fontSize: 12 }}>Der Briefkopf wird unter „Berichte → Neuer Bericht“ hinterlegt.</p>
      <button className="primary" onClick={create} disabled={busy}>{busy ? "Wird erstellt…" : "Bericht erstellen"}</button>
    </Modal>
  );
}

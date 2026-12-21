// Kundenberichte: frei zusammenstellen (je Test Kennzahlen/Diagramme/Tabellen),
// Überlagerungsdiagramme, Live-Vorschau (Entwurf), Erzeugen mit Prüfsumme und Kontrolle.
import { useEffect, useMemo, useState } from "react";
import {
  api,
  ApiError,
  CustomReportBlock,
  CustomReportConfig,
  CustomReportOverlay,
  CustomReportPreview,
  Report,
  ReportCatalog,
  ReportProfile,
  ReportProfileSpec,
  ReportSourceItem,
  ReportTypeSpec,
  ReportVerify,
} from "../api";
import { useAuth } from "../auth";
import { ErrorBox, Modal } from "../components/common";

// Muss zu backend/app/services/report_charts.PALETTE passen (Farbe je Quelle).
const PALETTE = ["#1f5fbf", "#d1495b", "#2a9d5c", "#e08a1e", "#7b4fc9", "#1597a8", "#c2408f", "#5b6676", "#8aa61c", "#a0522d"];

const UNIT_LABEL: Record<string, string> = {
  ms: "Zeit (ms) – Latenz, Jitter, Antwortzeiten",
  "%": "Prozent – Paketverlust, Retransmissions",
  "Mbit/s": "Durchsatz (Mbit/s)",
  Byte: "Größe (Byte) – MTU",
  Anzahl: "Anzahl",
};

const VERDICT_BADGE: Record<string, string> = { ok: "ok", warn: "warn", fail: "err" };

type View = { mode: "list" } | { mode: "builder" };

const pad = (n: number) => String(n).padStart(2, "0");
function toLocalInput(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function fromLocalInput(v: string): string {
  return new Date(v).toISOString();
}
function fmtDate(iso: string | null): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" });
}
const keyOf = (type: string, id: string) => `${type}:${id}`;
const fmtCount = (n: number) => n.toLocaleString("de-DE");

function emptyConfig(profile: ReportProfile | null): CustomReportConfig {
  const end = new Date();
  end.setSeconds(0, 0);
  const start = new Date(end.getTime() - 7 * 86400_000);
  return {
    title: "Prüfbericht Netzwerkqualität",
    customer: "",
    location: "",
    reference: "",
    tester: profile?.tester ?? "",
    conclusion: "",
    notes: "",
    start: start.toISOString(),
    end: end.toISOString(),
    blocks: [],
    overlays: [],
    show_summary: true,
    show_findings: true,
    show_method: true,
    show_signature: true,
  };
}

export default function ReportsPage() {
  const { isAdmin } = useAuth();
  const [view, setView] = useState<View>({ mode: "list" });
  const [reports, setReports] = useState<Report[]>([]);
  const [profile, setProfile] = useState<ReportProfile | null>(null);
  const [config, setConfig] = useState<CustomReportConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [verify, setVerify] = useState<{ report: Report; result: ReportVerify | null; error: string | null } | null>(null);

  function loadList() {
    api.get<Report[]>("/api/reports?limit=200").then(setReports).catch((e: ApiError) => setError(e.detail));
  }
  useEffect(() => {
    loadList();
    api.get<ReportProfile>("/api/reports/custom/profile").then(setProfile).catch(() => undefined);
  }, []);

  function startNew() {
    setConfig(emptyConfig(profile));
    setView({ mode: "builder" });
  }
  function startFrom(r: Report) {
    if (!r.config) return;
    // Zeitraum übernehmen; der Prüfer kann ihn im Baukasten auf "heute" verschieben.
    setConfig({ ...emptyConfig(profile), ...r.config });
    setView({ mode: "builder" });
  }

  async function runVerify(r: Report) {
    setVerify({ report: r, result: null, error: null });
    try {
      setVerify({ report: r, result: await api.get<ReportVerify>(`/api/reports/${r.id}/verify`), error: null });
    } catch (e) {
      setVerify({ report: r, result: null, error: (e as ApiError).detail });
    }
  }

  async function remove(r: Report) {
    if (!confirm(`Bericht ${r.report_no ?? "#" + r.id} endgültig löschen?`)) return;
    try {
      await api.del(`/api/reports/${r.id}`);
      loadList();
    } catch (e) {
      setError((e as ApiError).detail);
    }
  }

  if (view.mode === "builder" && config) {
    return (
      <Builder
        initial={config}
        profile={profile}
        onProfile={setProfile}
        onCancel={() => setView({ mode: "list" })}
        onCreated={(r) => {
          loadList();
          setView({ mode: "list" });
          void runVerify(r);
        }}
      />
    );
  }

  return (
    <div>
      <div className="topbar">
        <div>
          <h1>Berichte</h1>
          <div className="muted">Kundenberichte mit frei wählbaren Messdaten, Vergleichsdiagrammen und Prüfsumme.</div>
        </div>
        {isAdmin && <button className="primary" onClick={startNew}>Neuer Bericht</button>}
      </div>
      <ErrorBox error={error} />
      <div className="card">
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Bericht-Nr.</th><th>Titel / Kunde</th><th>Berichtszeitraum</th><th>Ergebnis</th><th>Erstellt</th><th />
              </tr>
            </thead>
            <tbody>
              {reports.length === 0 && (
                <tr><td colSpan={6} className="muted">Noch keine Berichte.{isAdmin && " Mit „Neuer Bericht“ starten."}</td></tr>
              )}
              {reports.map((r) => (
                <tr key={r.id}>
                  <td style={{ whiteSpace: "nowrap" }}>
                    <strong>{r.report_no ?? `#${r.id}`}</strong>
                    {r.kind !== "custom" && <div className="muted" style={{ fontSize: 12 }}>{r.kind === "fault" ? "Fehlersuche" : "Capture-Report"}</div>}
                  </td>
                  <td>
                    {r.title}
                    <div className="muted" style={{ fontSize: 12 }}>{[r.customer, r.location].filter(Boolean).join(" · ") || "–"}</div>
                  </td>
                  <td style={{ whiteSpace: "nowrap" }}>
                    {r.period_start ? <>{fmtDate(r.period_start)}<br />{fmtDate(r.period_end)}</> : "–"}
                  </td>
                  <td>
                    {r.verdict ? <span className={`badge ${VERDICT_BADGE[r.verdict.level]}`}>{r.verdict.text}</span> : <span className="muted">–</span>}
                  </td>
                  <td style={{ whiteSpace: "nowrap" }}>{fmtDate(r.ts)}</td>
                  <td>
                    <div className="row" style={{ justifyContent: "flex-end", flexWrap: "nowrap" }}>
                      <a className="badge dim" href={r.html_url} target="_blank" rel="noreferrer">Öffnen</a>
                      {r.pdf_url && <a className="badge dim" href={r.pdf_url}>PDF</a>}
                      {r.sha256 && <button onClick={() => runVerify(r)}>Kontrolle</button>}
                      {isAdmin && r.config && <button onClick={() => startFrom(r)} title="Auswahl als Vorlage für einen neuen Bericht übernehmen">Als Vorlage</button>}
                      {isAdmin && <button className="danger" onClick={() => remove(r)}>Löschen</button>}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      {reports.some((r) => r.error) && (
        <p className="muted" style={{ fontSize: 12 }}>
          Hinweis: Ohne installiertes WeasyPrint werden Berichte nur als HTML erzeugt – „Öffnen“ und im Browser
          „Drucken → Als PDF speichern“ liefert dasselbe Layout.
        </p>
      )}
      {verify && <VerifyModal {...verify} onClose={() => setVerify(null)} />}
    </div>
  );
}

function VerifyModal({ report, result, error, onClose }: { report: Report; result: ReportVerify | null; error: string | null; onClose: () => void }) {
  return (
    <Modal title={`Kontrolle ${report.report_no ?? "#" + report.id}`} onClose={onClose}>
      <ErrorBox error={error} />
      {!result && !error && <p className="muted">Prüfsummen werden nachgerechnet…</p>}
      {result && (
        <>
          <div className={result.ok ? "info-box" : "error-box"} style={{ fontWeight: 600 }}>
            {result.ok ? "Bericht unverändert – Messdaten und Berichtsdatei stimmen mit den Prüfsummen überein." : "Abweichung festgestellt – der Bericht wurde nach der Erstellung verändert."}
          </div>
          <table>
            <tbody>
              <tr>
                <td>Messdaten</td>
                <td><span className={`badge ${result.data_ok ? "ok" : "err"}`}>{result.data_ok ? "unverändert" : "verändert"}</span></td>
              </tr>
              <tr>
                <td>HTML-Datei</td>
                <td><span className={`badge ${result.html_ok ? "ok" : "err"}`}>{result.html_ok ? "unverändert" : result.computed_html_sha256 ? "verändert" : "fehlt"}</span></td>
              </tr>
              <tr><td>PDF</td><td>{result.pdf_present ? "vorhanden" : "nicht erzeugt"}</td></tr>
            </tbody>
          </table>
          <div className="field" style={{ marginTop: 12 }}>
            <label>Prüfsumme im Bericht (SHA-256)</label>
            <div className="codeblock">{result.sha256}</div>
          </div>
          {!result.data_ok && (
            <div className="field">
              <label>Nachgerechnet</label>
              <div className="codeblock">{result.computed_sha256}</div>
            </div>
          )}
          <p className="muted" style={{ fontSize: 12 }}>
            Vergleichen Sie die Prüfsumme mit der im vorgelegten Bericht (Fußzeile). Stimmen beide überein, entspricht
            der Bericht den bei der Erstellung gespeicherten Messdaten.
          </p>
        </>
      )}
    </Modal>
  );
}

// --------------------------------------------------------------------------- //
// Baukasten
// --------------------------------------------------------------------------- //

function Builder({ initial, profile, onProfile, onCancel, onCreated }: {
  initial: CustomReportConfig;
  profile: ReportProfile | null;
  onProfile: (p: ReportProfile) => void;
  onCancel: () => void;
  onCreated: (r: Report) => void;
}) {
  const [cfg, setCfg] = useState<CustomReportConfig>(initial);
  const [catalog, setCatalog] = useState<ReportCatalog | null>(null);
  const [preview, setPreview] = useState<CustomReportPreview | null>(null);
  const [previewCfg, setPreviewCfg] = useState<string>("");
  const [busy, setBusy] = useState<"" | "preview" | "create">("");
  const [error, setError] = useState<string | null>(null);
  const [openType, setOpenType] = useState<string | null>(null);
  const [showProfile, setShowProfile] = useState(false);

  const set = (patch: Partial<CustomReportConfig>) => setCfg((c) => ({ ...c, ...patch }));
  const specs = useMemo(() => Object.fromEntries((catalog?.types ?? []).map((t) => [t.type, t])) as Record<string, ReportTypeSpec>, [catalog]);
  const items = useMemo(() => {
    const m: Record<string, ReportSourceItem> = {};
    for (const s of catalog?.sources ?? []) for (const i of s.items) m[keyOf(s.type, i.id)] = i;
    return m;
  }, [catalog]);

  // Katalog (Quellen + Anzahl Messwerte) für den gewählten Zeitraum laden.
  useEffect(() => {
    const t = setTimeout(() => {
      api
        .get<ReportCatalog>(`/api/reports/custom/catalog?start=${encodeURIComponent(cfg.start)}&end=${encodeURIComponent(cfg.end)}`)
        .then(setCatalog)
        .catch((e: ApiError) => setError(e.detail));
    }, 300);
    return () => clearTimeout(t);
  }, [cfg.start, cfg.end]);

  // Farbreihenfolge wie im Backend: erst Vergleichsdiagramme, dann Einzeltests.
  const colors = useMemo(() => {
    const order: string[] = [];
    for (const o of cfg.overlays) for (const s of o.series) { const k = keyOf(s.type, s.id); if (!order.includes(k)) order.push(k); }
    for (const b of cfg.blocks) { const k = keyOf(b.type, b.id); if (!order.includes(k)) order.push(k); }
    return Object.fromEntries(order.map((k, i) => [k, PALETTE[i % PALETTE.length]]));
  }, [cfg.overlays, cfg.blocks]);

  const stale = preview !== null && previewCfg !== JSON.stringify(cfg);

  function nameOf(type: string, id: string): string {
    return items[keyOf(type, id)]?.name ?? id;
  }

  function toggleBlock(type: string, item: ReportSourceItem) {
    const exists = cfg.blocks.some((b) => b.type === type && b.id === item.id);
    if (exists) {
      set({ blocks: cfg.blocks.filter((b) => !(b.type === type && b.id === item.id)) });
      return;
    }
    const spec = specs[type];
    const block: CustomReportBlock = {
      type,
      id: item.id,
      fields: spec.fields.filter((f) => f.default).map((f) => f.key),
      charts: [...spec.default_charts],
      table: false,
      outages: true,
      findings: true,
      hops: true,
      comment: "",
      params: {},
    };
    set({ blocks: [...cfg.blocks, block] });
  }

  function updateBlock(i: number, patch: Partial<CustomReportBlock>) {
    set({ blocks: cfg.blocks.map((b, j) => (j === i ? { ...b, ...patch } : b)) });
  }
  function moveBlock(i: number, d: -1 | 1) {
    const j = i + d;
    if (j < 0 || j >= cfg.blocks.length) return;
    const next = [...cfg.blocks];
    [next[i], next[j]] = [next[j], next[i]];
    set({ blocks: next });
  }

  function setPeriod(preset: string) {
    const now = new Date();
    now.setSeconds(0, 0);
    let start: Date;
    let end = now;
    if (preset === "lastmonth") {
      start = new Date(now.getFullYear(), now.getMonth() - 1, 1);
      end = new Date(now.getFullYear(), now.getMonth(), 1);
    } else if (preset === "thismonth") {
      start = new Date(now.getFullYear(), now.getMonth(), 1);
    } else if (preset === "yesterday") {
      start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
      end = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    } else {
      const h = { "24h": 24, "7d": 168, "30d": 720 }[preset] ?? 168;
      start = new Date(now.getTime() - h * 3600_000);
    }
    set({ start: start.toISOString(), end: end.toISOString() });
  }

  async function runPreview() {
    setBusy("preview");
    setError(null);
    try {
      const snap = JSON.stringify(cfg);
      setPreview(await api.post<CustomReportPreview>("/api/reports/custom/preview", cfg));
      setPreviewCfg(snap);
    } catch (e) {
      setError((e as ApiError).detail);
    } finally {
      setBusy("");
    }
  }

  async function create() {
    setBusy("create");
    setError(null);
    try {
      onCreated(await api.post<Report>("/api/reports/custom", cfg));
    } catch (e) {
      setError((e as ApiError).detail);
    } finally {
      setBusy("");
    }
  }

  const nothing = cfg.blocks.length === 0 && cfg.overlays.length === 0;

  return (
    <div>
      <div className="topbar">
        <div>
          <h1>Neuer Bericht</h1>
          <div className="muted">Auswahl links, Vorschau rechts. Der Bericht wird erst mit „Bericht erstellen“ nummeriert und mit Prüfsumme gespeichert.</div>
        </div>
        <div className="row">
          <button onClick={onCancel}>Abbrechen</button>
          <button onClick={runPreview} disabled={!!busy || nothing}>{busy === "preview" ? "Vorschau wird erstellt…" : "Vorschau aktualisieren"}</button>
          <button className="primary" onClick={create} disabled={!!busy || nothing}>{busy === "create" ? "Bericht wird erstellt…" : "Bericht erstellen"}</button>
        </div>
      </div>
      <ErrorBox error={error} />

      <div className="rb-layout">
        <div className="rb-config">
          {/* 1. Bericht */}
          <div className="card rb-section">
            <h2>1 · Bericht</h2>
            <div className="field"><label>Titel</label><input value={cfg.title} onChange={(e) => set({ title: e.target.value })} /></div>
            <div className="rb-2">
              <div className="field"><label>Kunde</label><input value={cfg.customer} onChange={(e) => set({ customer: e.target.value })} placeholder="Firma des Kunden" /></div>
              <div className="field"><label>Standort</label><input value={cfg.location} onChange={(e) => set({ location: e.target.value })} placeholder="z. B. Zentrale Musterstadt" /></div>
              <div className="field"><label>Auftrag / Referenz</label><input value={cfg.reference} onChange={(e) => set({ reference: e.target.value })} placeholder="Ticket- oder Auftragsnummer" /></div>
              <div className="field"><label>Prüfer</label><input value={cfg.tester} onChange={(e) => set({ tester: e.target.value })} placeholder={profile?.tester || "Name"} /></div>
            </div>
            <div className="field" style={{ marginBottom: 6 }}>
              <label>Berichtszeitraum</label>
              <div className="rb-period">
                <input type="datetime-local" value={toLocalInput(new Date(cfg.start))} onChange={(e) => e.target.value && set({ start: fromLocalInput(e.target.value) })} />
                <span className="muted">bis</span>
                <input type="datetime-local" value={toLocalInput(new Date(cfg.end))} onChange={(e) => e.target.value && set({ end: fromLocalInput(e.target.value) })} />
              </div>
            </div>
            <div className="row" style={{ gap: 6 }}>
              {[["24h", "24 Stunden"], ["yesterday", "Gestern"], ["7d", "7 Tage"], ["30d", "30 Tage"], ["thismonth", "Dieser Monat"], ["lastmonth", "Letzter Monat"]].map(([k, l]) => (
                <button key={k} className="rb-chip" onClick={() => setPeriod(k)}>{l}</button>
              ))}
            </div>
          </div>

          {/* 2. Tests */}
          <div className="card rb-section">
            <h2>2 · Tests und Daten</h2>
            <p className="muted rb-hint">Messobjekte auswählen; je Test legen Sie unten fest, welche Kennzahlen, Diagramme und Tabellen im Bericht erscheinen.</p>
            {!catalog && <p className="muted">Lädt…</p>}
            {catalog?.sources.map((s) => {
              const selected = cfg.blocks.filter((b) => b.type === s.type).length;
              const withData = s.items.filter((i) => i.count > 0).length;
              const open = openType === s.type;
              return (
                <div key={s.type} className="rb-type">
                  <button className="rb-type-head" onClick={() => setOpenType(open ? null : s.type)}>
                    <span>{open ? "▾" : "▸"} {s.label}</span>
                    <span className="muted">
                      {selected > 0 && <span className="badge ok" style={{ marginRight: 6 }}>{selected} gewählt</span>}
                      {s.items.length === 0 ? "keine Objekte" : `${withData} von ${s.items.length} mit Daten`}
                    </span>
                  </button>
                  {open && (
                    <div className="rb-items">
                      {s.items.length === 0 && <div className="muted">Für diese Testart gibt es keine Messobjekte.</div>}
                      {s.items.map((i) => {
                        const on = cfg.blocks.some((b) => b.type === s.type && b.id === i.id);
                        return (
                          <label key={i.id} className={`rb-item ${i.count === 0 ? "rb-empty" : ""}`}>
                            <input type="checkbox" checked={on} onChange={() => toggleBlock(s.type, i)} />
                            <span className="rb-item-name">{i.name}<span className="muted"> · {i.detail}</span></span>
                            <span className={`badge ${i.count ? "dim" : "warn"}`}>{i.count ? `${fmtCount(i.count)} Messwerte` : "keine Daten im Zeitraum"}</span>
                          </label>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {cfg.blocks.length > 0 && (
            <div className="card rb-section">
              <h2>3 · Inhalt je Test</h2>
              {cfg.blocks.map((b, i) => (
                <BlockEditor
                  key={keyOf(b.type, b.id)}
                  block={b}
                  spec={specs[b.type]}
                  name={nameOf(b.type, b.id)}
                  detail={items[keyOf(b.type, b.id)]?.detail ?? ""}
                  profiles={catalog?.profiles ?? []}
                  color={colors[keyOf(b.type, b.id)]}
                  first={i === 0}
                  last={i === cfg.blocks.length - 1}
                  onChange={(p) => updateBlock(i, p)}
                  onMove={(d) => moveBlock(i, d)}
                  onRemove={() => set({ blocks: cfg.blocks.filter((_, j) => j !== i) })}
                />
              ))}
            </div>
          )}

          {/* 4. Überlagerung */}
          <div className="card rb-section">
            <h2>4 · Vergleichsdiagramme (Überlagerung)</h2>
            <p className="muted rb-hint">
              Mehrere Messreihen gleicher Einheit in einem Diagramm, jede in eigener Farbe – darunter auf Wunsch jede Reihe noch einmal einzeln.
            </p>
            {cfg.overlays.map((o, i) => (
              <OverlayEditor
                key={i}
                overlay={o}
                catalog={catalog}
                colors={colors}
                onChange={(p) => set({ overlays: cfg.overlays.map((x, j) => (j === i ? { ...x, ...p } : x)) })}
                onRemove={() => set({ overlays: cfg.overlays.filter((_, j) => j !== i) })}
              />
            ))}
            <button onClick={() => set({ overlays: [...cfg.overlays, { title: "", individual: true, series: [] }] })}>
              + Vergleichsdiagramm hinzufügen
            </button>
          </div>

          {/* 5. Texte */}
          <div className="card rb-section">
            <h2>5 · Ergebnis, Anmerkungen und Aufbau</h2>
            <div className="field">
              <label>Ergebnis und Empfehlung (erscheint oben im Bericht)</label>
              <textarea rows={5} value={cfg.conclusion} onChange={(e) => set({ conclusion: e.target.value })} placeholder="Zusammenfassung für den Kunden, z. B. Ursache und empfohlene Maßnahmen. Leerzeile = neuer Absatz." />
            </div>
            <div className="field">
              <label>Anmerkungen (erscheint am Ende)</label>
              <textarea rows={3} value={cfg.notes} onChange={(e) => set({ notes: e.target.value })} />
            </div>
            <div className="rb-checks">
              {([
                ["show_summary", "Übersichtstabelle"],
                ["show_findings", "Automatische Bewertung"],
                ["show_method", "Messverfahren und Datenbasis"],
                ["show_signature", "Unterschriftsfelder"],
              ] as const).map(([k, l]) => (
                <label key={k} className="chk"><input type="checkbox" checked={cfg[k]} onChange={(e) => set({ [k]: e.target.checked } as Partial<CustomReportConfig>)} /> {l}</label>
              ))}
            </div>
          </div>

          <div className="card rb-section">
            <button className="rb-type-head" onClick={() => setShowProfile(!showProfile)}>
              <span>{showProfile ? "▾" : "▸"} Briefkopf (für alle Berichte)</span>
              <span className="muted">{profile?.company || "nicht hinterlegt"}</span>
            </button>
            {showProfile && <ProfileEditor profile={profile} onSaved={onProfile} />}
          </div>
        </div>

        <div className="rb-preview">
          <div className="rb-preview-bar">
            {preview ? (
              <>
                <span className={`badge ${VERDICT_BADGE[preview.verdict.level]}`}>{preview.verdict.text}</span>
                {stale && <span className="badge warn">Auswahl geändert – Vorschau aktualisieren</span>}
              </>
            ) : (
              <span className="muted">Noch keine Vorschau. Tests auswählen und „Vorschau aktualisieren“ klicken.</span>
            )}
          </div>
          {preview ? (
            <iframe className="rb-frame" title="Berichtsvorschau" srcDoc={preview.html} sandbox="allow-same-origin" />
          ) : (
            <div className="rb-frame rb-frame-empty">
              <div>
                <strong>Vorschau</strong>
                <p className="muted">Hier erscheint der Bericht genau so, wie er gedruckt bzw. als PDF erzeugt wird – mit dem Wasserzeichen „Entwurf“.</p>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// Wie report_spec.auto_profile(): Ziel im eigenen Netz → LAN, sonst Internet/WAN.
function autoProfile(detail: string): string {
  for (const raw of detail.replace(/,/g, " ").split(/\s+/)) {
    let t = raw.replace(/^[[(]+|[\])]+$/g, "");
    if (/^\d+\.\d+\.\d+\.\d+:\d+$/.test(t)) t = t.split(":")[0];
    if (/^\d+\.\d+\.\d+\.\d+$/.test(t)) {
      return /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.)/.test(t) ? "lan" : "wan";
    }
    if (/^[0-9a-f:]+$/i.test(t) && t.includes(":")) return /^(fe80:|f[cd][0-9a-f]{2}:)/i.test(t) ? "lan" : "wan";
  }
  return "wan";
}

const PROFILE_FIELDS: { key: string; label: string }[] = [
  { key: "latency_warn_ms", label: "Latenz ø auffällig ab (ms)" },
  { key: "latency_crit_ms", label: "Latenz ø kritisch ab (ms)" },
  { key: "jitter_warn_ms", label: "Jitter ø auffällig ab (ms)" },
  { key: "loss_warn_pct", label: "Verlust auffällig ab (%)" },
  { key: "loss_crit_pct", label: "Verlust kritisch ab (%)" },
];

function profileSummary(p: ReportProfileSpec | undefined): string {
  if (!p) return "";
  if (p.latency_warn_ms === undefined) return p.key === "wan" ? "zentrale Schwellen aus der Konfiguration" : "";
  const n = (v: number | undefined) => (v ?? 0).toLocaleString("de-DE");
  return `Latenz ø > ${n(p.latency_warn_ms)} ms (kritisch > ${n(p.latency_crit_ms)} ms), Jitter > ${n(p.jitter_warn_ms)} ms, Verlust > ${n(p.loss_warn_pct)} % (kritisch ab ${n(p.loss_crit_pct)} %)`;
}

function BlockEditor({ block, spec, name, detail, profiles, color, first, last, onChange, onMove, onRemove }: {
  block: CustomReportBlock;
  spec: ReportTypeSpec | undefined;
  name: string;
  detail: string;
  profiles: ReportProfileSpec[];
  color: string | undefined;
  first: boolean;
  last: boolean;
  onChange: (p: Partial<CustomReportBlock>) => void;
  onMove: (d: -1 | 1) => void;
  onRemove: () => void;
}) {
  const [open, setOpen] = useState(true);
  if (!spec) return null;
  const toggle = (list: string[], v: string) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  const outageTypes = ["ping", "wan", "voip", "health", "wachtl"];
  return (
    <div className="rb-block">
      <div className="rb-block-head">
        <button className="rb-link" onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}</button>
        <span className="rb-sw" style={{ background: color }} />
        <strong>{spec.label}: {name}</strong>
        <span className="spacer" />
        <button className="rb-icon" disabled={first} onClick={() => onMove(-1)} title="nach oben">↑</button>
        <button className="rb-icon" disabled={last} onClick={() => onMove(1)} title="nach unten">↓</button>
        <button className="rb-icon danger" onClick={onRemove} title="entfernen">✕</button>
      </div>
      {open && (
        <div className="rb-block-body">
          <div className="rb-sub">Kennzahlen</div>
          <div className="rb-checks">
            {spec.fields.map((f) => (
              <label key={f.key} className="chk">
                <input type="checkbox" checked={block.fields.includes(f.key)} onChange={() => onChange({ fields: toggle(block.fields, f.key) })} /> {f.label}
              </label>
            ))}
          </div>
          {spec.metrics.length > 0 && (
            <>
              <div className="rb-sub">Diagramme</div>
              <div className="rb-checks">
                {spec.metrics.map((m) => (
                  <label key={m.key} className="chk">
                    <input type="checkbox" checked={block.charts.includes(m.key)} onChange={() => onChange({ charts: toggle(block.charts, m.key) })} /> {m.label} <span className="muted">({m.unit})</span>
                  </label>
                ))}
              </div>
            </>
          )}
          <div className="rb-sub">Weitere Inhalte</div>
          <div className="rb-checks">
            {outageTypes.includes(block.type) && (
              <label className="chk"><input type="checkbox" checked={block.outages} onChange={(e) => onChange({ outages: e.target.checked })} /> Ausfallliste</label>
            )}
            <label className="chk"><input type="checkbox" checked={block.table} onChange={(e) => onChange({ table: e.target.checked })} /> Messwert-Tabelle (Einzelwerte bzw. Verlauf je Stunde/Tag)</label>
            {block.type === "traceroute" && (
              <label className="chk"><input type="checkbox" checked={block.hops} onChange={(e) => onChange({ hops: e.target.checked })} /> Hop-Tabelle des letzten Durchlaufs (Kennzahl „Pfad“ muss gewählt sein)</label>
            )}
            <label className="chk"><input type="checkbox" checked={block.findings} onChange={(e) => onChange({ findings: e.target.checked })} /> in die Bewertung einbeziehen</label>
          </div>
          {spec.profiles && profiles.length > 0 && (() => {
            const chosen = typeof block.params.profile === "string" ? block.params.profile : "";
            const auto = autoProfile(detail);
            const eff = chosen || auto;
            const setParam = (k: string, v: number | string | null) => onChange({ params: { ...block.params, [k]: v } });
            return (
              <div style={{ marginTop: 8 }}>
                <div className="field" style={{ marginBottom: 4 }}>
                  <label>Bewertungsprofil (Latenz, Jitter, Verlust)</label>
                  <select value={chosen} onChange={(e) => setParam("profile", e.target.value || null)}>
                    <option value="">Automatisch – {profiles.find((p) => p.key === auto)?.label ?? auto}</option>
                    {profiles.map((p) => (
                      <option key={p.key} value={p.key}>{p.label}</option>
                    ))}
                  </select>
                </div>
                {eff !== "custom" && <div className="muted" style={{ fontSize: 12 }}>{profileSummary(profiles.find((p) => p.key === eff))}</div>}
                {eff === "custom" && (
                  <div className="rb-2">
                    {PROFILE_FIELDS.map((f) => (
                      <div key={f.key} className="field">
                        <label>{f.label}</label>
                        <input
                          type="number"
                          min={0}
                          step="any"
                          value={block.params[`custom_${f.key}`] ?? ""}
                          onChange={(e) => setParam(`custom_${f.key}`, e.target.value === "" ? null : Number(e.target.value))}
                          placeholder="zentraler Wert"
                        />
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })()}
          {spec.params.length > 0 && (
            <div className="rb-2" style={{ marginTop: 8 }}>
              {spec.params.map((p) => (
                <div key={p.key} className="field">
                  <label>{p.label}</label>
                  <input
                    type="number"
                    min={0}
                    value={block.params[p.key] ?? ""}
                    onChange={(e) => onChange({ params: { ...block.params, [p.key]: e.target.value === "" ? null : Number(e.target.value) } })}
                    placeholder="optional"
                  />
                </div>
              ))}
            </div>
          )}
          <div className="field" style={{ marginTop: 6, marginBottom: 0 }}>
            <label>Anmerkung des Prüfers zu diesem Test (optional)</label>
            <textarea rows={2} value={block.comment} onChange={(e) => onChange({ comment: e.target.value })} />
          </div>
        </div>
      )}
    </div>
  );
}

function OverlayEditor({ overlay, catalog, colors, onChange, onRemove }: {
  overlay: CustomReportOverlay;
  catalog: ReportCatalog | null;
  colors: Record<string, string>;
  onChange: (p: Partial<CustomReportOverlay>) => void;
  onRemove: () => void;
}) {
  const specs = Object.fromEntries((catalog?.types ?? []).map((t) => [t.type, t]));
  const unitOf = (type: string, metric: string) => specs[type]?.metrics.find((m) => m.key === metric)?.unit;
  const units = Array.from(new Set((catalog?.types ?? []).flatMap((t) => t.metrics.map((m) => m.unit))));
  const currentUnit = overlay.series.length ? unitOf(overlay.series[0].type, overlay.series[0].metric) : undefined;
  const [unit, setUnit] = useState<string>(currentUnit ?? "ms");
  const activeUnit = currentUnit ?? unit;

  const candidates = (catalog?.sources ?? []).flatMap((s) =>
    (specs[s.type]?.metrics ?? [])
      .filter((m) => m.unit === activeUnit)
      .flatMap((m) => s.items.filter((i) => i.count > 0).map((i) => ({ type: s.type, typeLabel: s.label, item: i, metric: m }))),
  );
  const isOn = (type: string, id: string, metric: string) => overlay.series.some((x) => x.type === type && x.id === id && x.metric === metric);
  function toggle(type: string, id: string, metric: string) {
    if (isOn(type, id, metric)) onChange({ series: overlay.series.filter((x) => !(x.type === type && x.id === id && x.metric === metric)) });
    else if (overlay.series.length < 10) onChange({ series: [...overlay.series, { type, id, metric }] });
  }

  return (
    <div className="rb-block">
      <div className="rb-block-head">
        <input style={{ flex: 1 }} value={overlay.title} onChange={(e) => onChange({ title: e.target.value })} placeholder="Titel (leer = automatisch, z. B. „Latenz im Vergleich“)" />
        <button className="rb-icon danger" onClick={onRemove} title="entfernen">✕</button>
      </div>
      <div className="rb-block-body">
        <div className="row" style={{ marginBottom: 8 }}>
          <label className="muted" style={{ fontSize: 12 }}>Einheit</label>
          <select
            value={activeUnit}
            disabled={overlay.series.length > 0}
            title={overlay.series.length > 0 ? "Festgelegt durch die gewählten Reihen – zum Wechseln alle Reihen abwählen." : undefined}
            onChange={(e) => setUnit(e.target.value)}
          >
            {units.map((u) => <option key={u} value={u}>{UNIT_LABEL[u] ?? u}</option>)}
          </select>
          <span className="muted" style={{ fontSize: 12 }}>{overlay.series.length}/10 Reihen</span>
        </div>
        {candidates.length === 0 && <div className="muted">Keine Messreihen mit dieser Einheit und Daten im Zeitraum.</div>}
        <div className="rb-items">
          {candidates.map((c) => {
            const on = isOn(c.type, c.item.id, c.metric.key);
            const col = colors[keyOf(c.type, c.item.id)];
            return (
              <label key={`${c.type}:${c.item.id}:${c.metric.key}`} className="rb-item">
                <input type="checkbox" checked={on} onChange={() => toggle(c.type, c.item.id, c.metric.key)} />
                <span className="rb-sw" style={{ background: on ? col : "transparent", borderColor: col ?? "var(--border)" }} />
                <span className="rb-item-name">{c.item.name}<span className="muted"> · {c.typeLabel} · {c.metric.label}</span></span>
              </label>
            );
          })}
        </div>
        <label className="chk" style={{ marginTop: 6 }}>
          <input type="checkbox" checked={overlay.individual} onChange={(e) => onChange({ individual: e.target.checked })} /> darunter jede Reihe einzeln darstellen
        </label>
      </div>
    </div>
  );
}

function ProfileEditor({ profile, onSaved }: { profile: ReportProfile | null; onSaved: (p: ReportProfile) => void }) {
  const [p, setP] = useState<ReportProfile>(profile ?? { company: "", company_address: "", tester: "", footer_note: "" });
  const [msg, setMsg] = useState<string | null>(null);
  async function save() {
    try {
      const out = await api.put<ReportProfile>("/api/reports/custom/profile", p);
      onSaved(out);
      setMsg("Gespeichert.");
    } catch (e) {
      setMsg((e as ApiError).detail);
    }
  }
  return (
    <div style={{ marginTop: 10 }}>
      <div className="rb-2">
        <div className="field"><label>Firma (Ihr Unternehmen)</label><input value={p.company} onChange={(e) => setP({ ...p, company: e.target.value })} /></div>
        <div className="field"><label>Anschrift / Kontakt</label><input value={p.company_address} onChange={(e) => setP({ ...p, company_address: e.target.value })} /></div>
        <div className="field"><label>Standard-Prüfer</label><input value={p.tester} onChange={(e) => setP({ ...p, tester: e.target.value })} /></div>
        <div className="field"><label>Zusatz in der Fußzeile</label><input value={p.footer_note} onChange={(e) => setP({ ...p, footer_note: e.target.value })} /></div>
      </div>
      <div className="row"><button onClick={save}>Briefkopf speichern</button>{msg && <span className="muted">{msg}</span>}</div>
    </div>
  );
}

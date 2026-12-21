import { useEffect, useState } from "react";
import { api, ApiError, ProbeLink, RemoteProbe, RemoteProbeCode } from "../api";
import { useAuth } from "../auth";
import { DeviceMatrix } from "../components/Devices";
import { ErrorBox, Modal } from "../components/common";
import { fmtDateTime } from "../util";

type Kind = RemoteProbe["kind"];

const SETTINGS_STATE: Record<NonNullable<RemoteProbe["settings_state"]>, [string, string]> = {
  current: ["ok", "übernommen"],
  pending: ["dim", "wird übertragen"],
  unsupported: ["err", "Update der Probe nötig"],
};

const KINDS: Record<Kind, string> = { lan: "gleiches Netz", remote: "anderer Standort / VPN" };

function detail(e: unknown, fallback: string): string {
  const d = (e as ApiError).detail as unknown;
  return typeof d === "string" ? d : fallback;
}

export default function ProbesPage() {
  const { isAdmin } = useAuth();
  const [probes, setProbes] = useState<RemoteProbe[]>([]);
  const [link, setLink] = useState<ProbeLink | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<RemoteProbe | "new" | null>(null);
  const [renew, setRenew] = useState<RemoteProbe | null>(null);

  const load = () =>
    Promise.all([api.get<RemoteProbe[]>("/api/remote-probes"), api.get<ProbeLink>("/api/remote-probes/link")])
      .then(([p, l]) => { setProbes(p); setLink(l); });

  useEffect(() => {
    load().catch((e) => setError(detail(e, "Probes konnten nicht geladen werden")));
    const timer = window.setInterval(() => load().catch(() => {}), 5000);
    return () => window.clearInterval(timer);
  }, []);

  async function remove(p: RemoteProbe) {
    if (!confirm(`Probe „${p.name}“ entfernen? Ihre Ziele bleiben mit Verlauf abgeschaltet erhalten, ihre Speedtests und Retransmission-Tests werden gelöscht.`)) return;
    try {
      await api.del(`/api/remote-probes/${p.id}`);
      await load();
    } catch (e) {
      setError(detail(e, "Entfernen fehlgeschlagen"));
    }
  }

  return (
    <div>
      <div className="topbar">
        <div>
          <h1>Probes</h1>
          <div className="muted">
            Weitere netprobe-Geräte als Messpunkte: an einem anderen Switch, in einer anderen Etage oder am VPN-Standort.
            Eingestellt wird alles hier am Master; die Probes übernehmen ihre Ziele automatisch und liefern die Werte hierher.
          </div>
        </div>
        {isAdmin && <button className="primary" onClick={() => setEdit("new")}>Probe hinzufügen</button>}
      </div>
      <ErrorBox error={error} />

      <div className="card" style={{ marginBottom: 16 }}>
        <h2>Probes dieses Masters</h2>
        {probes.length === 0 ? <p className="muted">Noch keine Probe angelegt.</p> : (
          <div className="table-scroll">
            <table>
              <thead><tr><th>Name</th><th>Lage</th><th>Status</th><th>Einstellungen</th><th>Gerät</th><th>Zuletzt gesehen</th><th /></tr></thead>
              <tbody>
                {probes.map((p) => (
                  <tr key={p.id}>
                    <td><strong>{p.name}</strong><div className="muted" style={{ fontSize: 12 }}>{p.location}</div></td>
                    <td>{KINDS[p.kind]}</td>
                    <td>
                      <span className={`badge ${p.online ? "ok" : p.status === "pending" ? "dim" : "err"}`}>
                        {p.online ? "verbunden" : p.status === "pending" ? "wartet auf Kopplung" : "nicht verbunden"}
                      </span>
                    </td>
                    <td>
                      {p.settings_state
                        ? <span className={`badge ${SETTINGS_STATE[p.settings_state][0]}`}>{SETTINGS_STATE[p.settings_state][1]}</span>
                        : "–"}
                    </td>
                    <td>{p.hostname}<div className="muted" style={{ fontSize: 12 }}>{[p.last_ip, p.version].filter(Boolean).join(" · ")}</div></td>
                    <td>{p.last_seen ? fmtDateTime(p.last_seen) : "–"}</td>
                    <td>
                      {isAdmin && (
                        <div className="row" style={{ justifyContent: "flex-end", flexWrap: "nowrap" }}>
                          <button onClick={() => setEdit(p)}>Bearbeiten</button>
                          <button onClick={() => setRenew(p)}>Neuer Code</button>
                          <button className="danger" onClick={() => remove(p)}>Entfernen</button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {probes.length > 0 && <DeviceMatrix probes={probes} isAdmin={isAdmin} />}

      {link && <ThisDevice link={link} isAdmin={isAdmin} onChange={load} />}

      {edit && <ProbeModal probe={edit === "new" ? null : edit} onClose={() => setEdit(null)} onChange={load} />}
      {renew && <CodeModal probe={renew} onClose={() => setRenew(null)} onChange={load} />}
    </div>
  );
}

/** Dieses Gerät selbst als Probe an einen anderen Master hängen. */
function ThisDevice({ link, isAdmin, onChange }: { link: ProbeLink; isAdmin: boolean; onChange: () => Promise<void> }) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setCode("");
      await onChange();
    } catch (e) {
      setError(detail(e, "Der Kopplungscode ist ungültig."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <h2>Dieses Gerät</h2>
      <ErrorBox error={error} />
      {link.linked ? (
        <>
          <p>
            Arbeitet als Probe <strong>„{link.name}“</strong> für den Master <strong>{link.master}</strong>.{" "}
            <span className={`badge ${link.connected ? "ok" : "err"}`}>
              {link.connected ? (link.busy ? "misst gerade" : "verbunden") : "nicht verbunden"}
            </span>
          </p>
          {link.managed && <p className="muted">Einstellungen, Scheduler und Ziele gibt der Master vor. Nach dem Trennen gelten wieder die eigenen Einstellungen; die Ziele des Masters bleiben abgeschaltet hier.</p>}
          {link.error && <p className="muted">{link.error}</p>}
          {isAdmin && (
            <button
              className="danger" disabled={busy}
              onClick={() => confirm("Verbindung zum Master trennen?") && run(() => api.del("/api/remote-probes/link"))}
            >
              Verbindung trennen
            </button>
          )}
        </>
      ) : (
        <>
          <p className="muted">
            Dieses Gerät ist eigenständig (Master). Soll es für einen anderen netprobe mitmessen, dort eine Probe anlegen und
            den Kopplungscode hier einfügen.
          </p>
          {isAdmin && (
            <>
              <div className="field">
                <label htmlFor="pr-code">Kopplungscode</label>
                <textarea id="pr-code" rows={3} placeholder="NP1-…" value={code} onChange={(e) => setCode(e.target.value)} />
              </div>
              <button
                className="primary" disabled={busy || !code.trim()}
                onClick={() => run(() => api.post("/api/remote-probes/link", { code }))}
              >
                {busy ? "Verbinde…" : "Als Probe koppeln"}
              </button>
            </>
          )}
        </>
      )}
    </div>
  );
}

function AddressField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div className="field">
      <label htmlFor="pr-addr">Adresse dieses Masters, wie die Probe ihn erreicht</label>
      <input id="pr-addr" value={value} onChange={(e) => onChange(e.target.value)} />
      <div className="muted" style={{ fontSize: 12 }}>
        IP-Adresse oder Name, ohne http://. Bei einer Probe hinter dem VPN die interne Adresse – dann läuft auch die Messung
        durch den Tunnel. Benötigt TCP 443 und für den Durchsatz TCP 5201 zum Master.
      </div>
    </div>
  );
}

const ownAddress = () => (["localhost", "127.0.0.1"].includes(window.location.hostname) ? "" : window.location.hostname);

function ProbeModal({ probe, onClose, onChange }: { probe: RemoteProbe | null; onClose: () => void; onChange: () => Promise<void> }) {
  const [form, setForm] = useState({ name: probe?.name ?? "", location: probe?.location ?? "", kind: probe?.kind ?? ("lan" as Kind) });
  const [address, setAddress] = useState(ownAddress);
  const [made, setMade] = useState<RemoteProbeCode | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setError(null);
    try {
      if (probe) {
        await api.put(`/api/remote-probes/${probe.id}`, form);
        await onChange();
        onClose();
      } else {
        setMade(await api.post<RemoteProbeCode>("/api/remote-probes", { ...form, address }));
        await onChange();
      }
    } catch (e) {
      setError(detail(e, "Bitte Name und Adresse prüfen."));
    }
  }

  if (made) return <Modal title={`Probe „${made.probe.name}“ koppeln`} onClose={onClose}><Code made={made} /></Modal>;
  return (
    <Modal title={probe ? "Probe bearbeiten" : "Probe hinzufügen"} onClose={onClose}>
      <ErrorBox error={error} />
      <div className="field">
        <label htmlFor="pr-name">Name</label>
        <input id="pr-name" maxLength={100} placeholder="z. B. Lager oder Filiale Kassel" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </div>
      <div className="field">
        <label htmlFor="pr-loc">Standort / Anschluss</label>
        <input id="pr-loc" maxLength={200} placeholder="z. B. 1. OG, Switch 3, Port 12" value={form.location} onChange={(e) => setForm({ ...form, location: e.target.value })} />
      </div>
      <div className="field">
        <label htmlFor="pr-kind">Lage</label>
        <select id="pr-kind" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as Kind })}>
          <option value="lan">Im gleichen Netz wie der Master (anderer Switch, andere Etage)</option>
          <option value="remote">An einem anderen Standort (über VPN)</option>
        </select>
      </div>
      {!probe && <AddressField value={address} onChange={setAddress} />}
      <button className="primary" onClick={save} disabled={!form.name.trim() || (!probe && !address.trim())}>
        {probe ? "Speichern" : "Kopplungscode erzeugen"}
      </button>
    </Modal>
  );
}

function CodeModal({ probe, onClose, onChange }: { probe: RemoteProbe; onClose: () => void; onChange: () => Promise<void> }) {
  const [address, setAddress] = useState(ownAddress);
  const [made, setMade] = useState<RemoteProbeCode | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function create() {
    setError(null);
    try {
      setMade(await api.post<RemoteProbeCode>(`/api/remote-probes/${probe.id}/code`, { address }));
      await onChange();
    } catch (e) {
      setError(detail(e, "Bitte die Adresse prüfen."));
    }
  }

  return (
    <Modal title={`Probe „${probe.name}“ neu koppeln`} onClose={onClose}>
      <ErrorBox error={error} />
      {made ? <Code made={made} /> : (
        <>
          <AddressField value={address} onChange={setAddress} />
          <button className="primary" onClick={create} disabled={!address.trim()}>Kopplungscode erzeugen</button>
        </>
      )}
    </Modal>
  );
}

function Code({ made }: { made: RemoteProbeCode }) {
  return (
    <>
      <p>
        Der Code gilt einmal und bis {made.probe.code_expires ? fmtDateTime(made.probe.code_expires) : "–"}. Er wird nur jetzt
        angezeigt.
      </p>
      <div className="field">
        <label htmlFor="pr-out">Kopplungscode – auf dem zweiten Gerät unter „Probes › Dieses Gerät“ einfügen</label>
        <textarea id="pr-out" rows={4} readOnly value={made.code} onFocus={(e) => e.target.select()} />
      </div>
      <div className="field">
        <label htmlFor="pr-cmd">Oder dort direkt bei der Installation</label>
        <textarea
          id="pr-cmd" rows={5} readOnly onFocus={(e) => e.target.select()}
          value={`sudo bash install.sh --probe='${made.code}'`}
        />
      </div>
    </>
  );
}

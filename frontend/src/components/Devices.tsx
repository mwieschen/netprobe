import { useEffect, useState } from "react";
import { api, ApiError, DeviceMatrixRow, RemoteProbe } from "../api";
import { ErrorBox } from "./common";

/** Messendes Gerät in der Oberfläche: 0 = dieses Gerät, sonst Probe-ID. */
export const THIS_DEVICE = 0;

interface Measured {
  device_id: number | null;
  master_id?: number | null;
}

export function useDevices(): RemoteProbe[] {
  const [probes, setProbes] = useState<RemoteProbe[]>([]);
  useEffect(() => {
    api.get<RemoteProbe[]>("/api/remote-probes").then(setProbes).catch(() => {});
  }, []);
  return probes;
}

export function deviceName(probes: RemoteProbe[], id: number | null): string {
  if (!id) return "Dieses Gerät";
  return probes.find((p) => p.id === id)?.name ?? "Probe";
}

/** Name mit Gerät, z. B. „Google · Lager“. */
export function withDevice(probes: RemoteProbe[], name: string, id: number | null): string {
  return id ? `${name} · ${deviceName(probes, id)}` : name;
}

export function DeviceCell({ row, probes }: { row: Measured; probes: RemoteProbe[] }) {
  if (row.master_id) return <span className="badge dim">vom Master vorgegeben</span>;
  return <>{deviceName(probes, row.device_id)}</>;
}

export type DeviceChoice = number | "all";

export const matchesDevice = (choice: DeviceChoice, row: Measured) =>
  choice === "all" || (row.device_id ?? THIS_DEVICE) === choice;

/** Nach einem Filterwechsel ein Ziel des gewählten Geräts anzeigen statt eines ausgeblendeten. */
export function useVisibleSelection(
  choice: DeviceChoice,
  rows: (Measured & { id: number })[],
  selected: number | null,
  select: (id: number | null) => void,
) {
  useEffect(() => {
    const visible = rows.filter((r) => matchesDevice(choice, r));
    if (rows.length && !visible.some((r) => r.id === selected)) select(visible[0]?.id ?? null);
  }, [choice]);
}

/** Auswahl des angezeigten Geräts; ohne Probes unsichtbar. */
export function DeviceSelect({ probes, value, onChange, all = true }: {
  probes: RemoteProbe[];
  value: DeviceChoice;
  onChange: (v: DeviceChoice) => void;
  all?: boolean;
}) {
  if (!probes.length) return null;
  return (
    <select
      aria-label="Gerät"
      value={value}
      onChange={(e) => onChange(e.target.value === "all" ? "all" : +e.target.value)}
    >
      {all && <option value="all">Alle Geräte</option>}
      <option value={THIS_DEVICE}>Dieses Gerät</option>
      {probes.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
    </select>
  );
}

/** Beim Anlegen eines Ziels: auf welchen Geräten es gemessen wird. */
export function DevicePicker({ value, onChange }: { value: number[]; onChange: (v: number[]) => void }) {
  const probes = useDevices();
  if (!probes.length) return null;
  const devices = [{ id: THIS_DEVICE, name: "Dieses Gerät" }, ...probes];
  const toggle = (id: number) => onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id]);
  return (
    <div className="field">
      <label>Messen auf</label>
      <div className="row" style={{ flexWrap: "wrap" }}>
        {devices.map((d) => (
          <label key={d.id}>
            <input type="checkbox" checked={value.includes(d.id)} onChange={() => toggle(d.id)} /> {d.name}
          </label>
        ))}
        {value.length < devices.length && (
          <button type="button" onClick={() => onChange(devices.map((d) => d.id))}>Alle</button>
        )}
      </div>
      {!value.length && <div className="muted" style={{ fontSize: 12 }}>Bitte mindestens ein Gerät auswählen.</div>}
    </div>
  );
}

const KIND_LABEL: Record<DeviceMatrixRow["kind"], string> = {
  speedtest: "Speedtest",
  retransmission: "Retransmissions",
  ping: "Dauerping",
  wan: "WAN-Test",
  voip: "VoIP / 3CX",
  traceroute: "Traceroute",
  health: "System Health",
};

function interval(s: number): string {
  if (s <= 0) return "aus";
  if (s % 3600 === 0) return `${s / 3600} h`;
  return s % 60 === 0 ? `${s / 60} min` : `${s} s`;
}

/** Eine Konfiguration für alle Geräte: je Ziel anhaken, wer es misst. */
export function DeviceMatrix({ probes, isAdmin }: { probes: RemoteProbe[]; isAdmin: boolean }) {
  const [rows, setRows] = useState<DeviceMatrixRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ids = probes.map((p) => p.id).join();

  useEffect(() => {
    api.get<DeviceMatrixRow[]>("/api/remote-probes/matrix").then(setRows).catch(() => {});
  }, [ids]);

  const devices = [{ id: THIS_DEVICE, name: "Dieses Gerät" }, ...probes];

  async function assign(row: DeviceMatrixRow, device: number, enabled: boolean) {
    setBusy(true);
    setError(null);
    try {
      const id = Object.values(row.devices).find((d) => d.id !== null)?.id ?? null;
      setRows(await api.put<DeviceMatrixRow[]>("/api/remote-probes/matrix", { kind: row.kind, id, device, enabled }));
    } catch (e) {
      setError((e as ApiError).detail);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <h2>Was misst welches Gerät?</h2>
      <p className="muted">
        Haken setzen genügt: Die Probe übernimmt das Ziel und liefert ihre Werte hierher. Zu sehen sind sie auf der Seite
        des jeweiligen Tests, im Dashboard und in den Berichten. Neue Ziele werden auf der Seite des Tests angelegt. Beim
        Abschalten bleiben die bisherigen Werte erhalten.
      </p>
      <ErrorBox error={error} />
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Test</th><th>Ziel</th><th className="num">Intervall</th>
              {devices.map((d) => <th key={d.id} style={{ textAlign: "center" }}>{d.name}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.kind}:${Object.values(r.devices)[0]?.id ?? ""}`}>
                <td>{KIND_LABEL[r.kind]}</td>
                <td>
                  {r.target ? r.name : <span className="muted">je Gerät</span>}
                  {r.target && r.target !== r.name && <div className="muted" style={{ fontSize: 12 }}>{r.target}</div>}
                </td>
                <td className="num">{interval(r.interval_s)}</td>
                {devices.map((d) => (
                  <td key={d.id} style={{ textAlign: "center" }}>
                    <input
                      type="checkbox"
                      aria-label={`${KIND_LABEL[r.kind]} ${r.target ? r.name : ""} auf ${d.name}`}
                      disabled={!isAdmin || busy}
                      checked={r.devices[d.id]?.enabled ?? false}
                      onChange={(e) => assign(r, d.id, e.target.checked)}
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

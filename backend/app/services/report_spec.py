"""Kundenbericht: Katalog der Testarten, Kennzahlen, Ausfälle und Bewertung.

Rein (keine DB, keine Einstellungen) – die Datensammlung liegt in
``customer_report.py``, das Rendering in ``customer_report_html.py``.

Begriffe:

* **Quelle** – ein konkretes Messobjekt, z. B. Dauerping-Job #3 oder WAN-Ziel #2
  (Schlüssel ``"<typ>:<id>"``).
* **Datensatz** (``Record``) – eine Messung bzw. ein Zeit-Eimer einer Quelle:
  ``{"t": unix_s, "w": gewicht, "ok": bool|None, "lost": int|None,
  "v": {metrik: [avg, min, max]}, "note": str}``. Bei paketbasierten Quellen
  (Dauerping, Wachtl) ist ``w`` die Paketzahl und ``lost`` die Zahl verlorener Pakete,
  sonst ist ``w = 1`` und ``ok`` das Ergebnis der Messung.
* **Kennzahlen** (``stats``) – aus den Datensätzen berechnet. Metrik-Kennzahlen heißen
  ``"<metrik>.avg|min|max|p95|sum|last"``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: str  # Achsenbeschriftung: "ms", "%", "Mbit/s", "Byte"
    kind: str  # Formatierung: ms | pct | mbps | byte | num
    band: bool = False  # Min/Max-Band im Einzeldiagramm zeichnen


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # int | ms | pct | mbps | byte | num | dur | text
    default: bool = True


@dataclass(frozen=True)
class TypeSpec:
    key: str
    label: str
    packet_based: bool  # Verlust aus Paketzählern statt ok/Fehler je Messung
    metrics: tuple[Metric, ...]
    fields: tuple[Field, ...]
    default_charts: tuple[str, ...]
    params: tuple[Field, ...] = field(default_factory=tuple)

    def metric(self, key: str) -> Metric | None:
        return next((m for m in self.metrics if m.key == key), None)


def _ms(key: str, label: str, band: bool = False) -> Metric:
    return Metric(key, label, "ms", "ms", band)


def _pct(key: str, label: str) -> Metric:
    # Verlust immer mit Min/Max-Band: ein kurzer Totalausfall darf beim Verdichten
    # nicht zu einem scheinbaren Teilverlust "weggemittelt" werden.
    return Metric(key, label, "%", "pct", band=key in ("loss", "lost"))


_COUNT_PKT = Field("count", "Gesendete Pakete", "int")
_COUNT = Field("count", "Messungen", "int")
_AVAIL = Field("availability", "Verfügbarkeit", "pct")
_OUTAGES = Field("outages", "Ausfälle", "int")
_OUTAGE_S = Field("outage_s", "Ausfallzeit gesamt", "dur")

TYPES: dict[str, TypeSpec] = {
    "ping": TypeSpec(
        "ping",
        "Dauerping",
        True,
        (_ms("rtt", "Latenz", band=True), _pct("loss", "Paketverlust")),
        (
            _COUNT_PKT,
            Field("loss_pct", "Paketverlust", "pct"),
            Field("rtt.min", "Latenz min", "ms"),
            Field("rtt.avg", "Latenz ø", "ms"),
            Field("rtt.p95", "Latenz 95 %-Perzentil", "ms", False),
            Field("rtt.max", "Latenz max", "ms"),
            _OUTAGES,
            _OUTAGE_S,
        ),
        ("rtt", "loss"),
    ),
    "wan": TypeSpec(
        "wan",
        "WAN-Qualität",
        False,
        (_ms("rtt", "Latenz", band=True), _ms("jitter", "Jitter"), _pct("loss", "Paketverlust")),
        (
            _COUNT,
            _AVAIL,
            Field("loss.avg", "Paketverlust ø", "pct"),
            Field("loss.max", "Paketverlust max", "pct"),
            Field("rtt.avg", "Latenz ø", "ms"),
            Field("rtt.p95", "Latenz 95 %-Perzentil", "ms", False),
            Field("rtt.max", "Latenz max", "ms"),
            Field("jitter.avg", "Jitter ø", "ms"),
            Field("jitter.max", "Jitter max", "ms", False),
            _OUTAGES,
            _OUTAGE_S,
        ),
        ("rtt", "loss"),
    ),
    "speedtest": TypeSpec(
        "speedtest",
        "Speedtest",
        False,
        (
            Metric("down", "Download", "Mbit/s", "mbps"),
            Metric("up", "Upload", "Mbit/s", "mbps"),
            _ms("ping", "Latenz"),
            _ms("jitter", "Jitter"),
        ),
        (
            _COUNT,
            Field("availability", "Erfolgreiche Messungen", "pct"),
            Field("down.avg", "Download ø", "mbps"),
            Field("down.min", "Download min", "mbps"),
            Field("down.max", "Download max", "mbps", False),
            Field("up.avg", "Upload ø", "mbps"),
            Field("up.min", "Upload min", "mbps"),
            Field("up.max", "Upload max", "mbps", False),
            Field("ping.avg", "Latenz ø", "ms"),
            Field("jitter.avg", "Jitter ø", "ms"),
            Field("down_share", "Download ø in % der vereinbarten Rate", "pct"),
            Field("up_share", "Upload ø in % der vereinbarten Rate", "pct"),
            Field("below_90", "Messungen unter 90 % der vereinbarten Rate", "int"),
        ),
        ("down", "up"),
        (
            Field("expected_down", "Vereinbarter Download (Mbit/s)", "mbps"),
            Field("expected_up", "Vereinbarter Upload (Mbit/s)", "mbps"),
        ),
    ),
    "iperf": TypeSpec(
        "iperf",
        "iperf3-Durchsatz",
        False,
        (
            Metric("sent", "Durchsatz gesendet", "Mbit/s", "mbps"),
            Metric("recv", "Durchsatz empfangen", "Mbit/s", "mbps"),
            _ms("jitter", "Jitter (UDP)"),
            _pct("lost", "Verlust (UDP)"),
            Metric("retrans", "TCP-Retransmissions", "Anzahl", "num"),
        ),
        (
            _COUNT,
            Field("availability", "Erfolgreiche Messungen", "pct"),
            Field("sent.avg", "Gesendet ø", "mbps"),
            Field("recv.avg", "Empfangen ø", "mbps"),
            Field("recv.min", "Empfangen min", "mbps", False),
            Field("jitter.avg", "Jitter ø (UDP)", "ms"),
            Field("lost.avg", "Verlust ø (UDP)", "pct"),
            Field("retrans.sum", "TCP-Retransmissions gesamt", "int"),
        ),
        ("recv",),
    ),
    "voip": TypeSpec(
        "voip",
        "VoIP / 3CX",
        False,
        (
            _ms("sip", "SIP-Antwortzeit"),
            _ms("tls", "TLS-Handshake"),
            _ms("rtt", "Latenz (ICMP)"),
            _pct("loss", "Paketverlust"),
        ),
        (
            _COUNT,
            _AVAIL,
            Field("sip.avg", "SIP-Antwortzeit ø", "ms"),
            Field("sip.max", "SIP-Antwortzeit max", "ms"),
            Field("tls.avg", "TLS-Handshake ø", "ms"),
            Field("rtt.avg", "Latenz ø", "ms"),
            Field("loss.avg", "Paketverlust ø", "pct"),
            Field("registration", "Registrierung", "text", False),
            Field("cert_expiry", "TLS-Zertifikat gültig bis", "text", False),
            _OUTAGES,
            _OUTAGE_S,
        ),
        ("sip", "rtt"),
    ),
    "health": TypeSpec(
        "health",
        "Dienst-Prüfung",
        False,
        (_ms("resp", "Antwortzeit"),),
        (
            _COUNT,
            _AVAIL,
            Field("resp.avg", "Antwortzeit ø", "ms"),
            Field("resp.p95", "Antwortzeit 95 %-Perzentil", "ms", False),
            Field("resp.max", "Antwortzeit max", "ms"),
            Field("last_status", "Letzter Status", "text", False),
            _OUTAGES,
            _OUTAGE_S,
        ),
        ("resp",),
    ),
    "wachtl": TypeSpec(
        "wachtl",
        "Client-Messung (Wachtl)",
        True,
        (_ms("rtt", "Latenz", band=True), _pct("loss", "Paketverlust"), _ms("jitter", "Jitter")),
        (
            _COUNT_PKT,
            Field("loss_pct", "Paketverlust", "pct"),
            Field("rtt.min", "Latenz min", "ms", False),
            Field("rtt.avg", "Latenz ø", "ms"),
            Field("rtt.p95", "Latenz 95 %-Perzentil", "ms", False),
            Field("rtt.max", "Latenz max", "ms"),
            Field("jitter.avg", "Jitter ø", "ms"),
            _OUTAGES,
            _OUTAGE_S,
        ),
        ("rtt", "loss"),
    ),
    "traceroute": TypeSpec(
        "traceroute",
        "Traceroute",
        False,
        (_ms("lat", "Latenz zum Ziel"), _pct("loss", "Verlust zum Ziel")),
        (
            Field("count", "Durchläufe", "int"),
            Field("availability", "Ziel erreicht", "pct"),
            Field("lat.avg", "Latenz ø", "ms"),
            Field("loss.avg", "Verlust ø", "pct"),
            Field("path_changes", "Pfadwechsel", "int"),
            Field("hops", "Pfad (letzter Durchlauf)", "text"),
        ),
        ("lat",),
    ),
    "mtu": TypeSpec(
        "mtu",
        "Pfad-MTU",
        False,
        (Metric("mtu", "Pfad-MTU", "Byte", "byte"),),
        (
            Field("count", "Tests", "int"),
            Field("availability", "Erfolgreiche Tests", "pct"),
            Field("mtu.last", "Pfad-MTU (zuletzt)", "byte"),
            Field("mtu.min", "Pfad-MTU min", "byte"),
        ),
        (),
    ),
    "retransmission": TypeSpec(
        "retransmission",
        "TCP-Retransmissions",
        False,
        (_pct("rate", "Retransmission-Rate"), Metric("retrans", "Retransmissions", "Anzahl", "num")),
        (
            Field("count", "Tests", "int"),
            Field("rate.avg", "Rate ø", "pct"),
            Field("rate.max", "Rate max", "pct"),
            Field("retrans.sum", "Retransmissions gesamt", "int"),
            Field("classification", "Einordnung (zuletzt)", "text"),
        ),
        ("rate",),
    ),
}

SEVERITY_ORDER = {"critical": 3, "warning": 2, "info": 1, "ok": 0}
SEVERITY_LABEL = {"critical": "Kritisch", "warning": "Auffällig", "info": "Hinweis", "ok": "In Ordnung"}


# --------------------------------------------------------------------------- #
# Bewertungsprofile (Latenz/Jitter/Verlust je Netzabschnitt)
# --------------------------------------------------------------------------- #

PROFILE_TYPES = ("ping", "wan", "wachtl", "voip")
"""Testarten, deren Latenz/Jitter/Verlust nach Profil bewertet werden."""

PROFILES: dict[str, dict] = {
    # Hin- und Rückweg (ICMP). Im LAN ist die Laufzeit praktisch null – fast das ganze
    # Laufzeit-Budget für Sprache (ITU-T G.114) entfällt auf Internet und Anlage.
    "lan": {
        "label": "LAN (Kabel)",
        "latency_warn_ms": 10.0,
        "latency_crit_ms": 30.0,
        "jitter_warn_ms": 5.0,
        "loss_warn_pct": 0.1,
        "loss_crit_pct": 1.0,
    },
    "wlan": {
        "label": "WLAN",
        "latency_warn_ms": 30.0,
        "latency_crit_ms": 80.0,
        "jitter_warn_ms": 15.0,
        "loss_warn_pct": 0.5,
        "loss_crit_pct": 2.0,
    },
    "wan": {"label": "Internet / WAN"},  # zentrale Schwellen aus der Konfiguration
    "custom": {"label": "Eigene Werte"},
}
PROFILE_KEYS = ("latency_warn_ms", "latency_crit_ms", "jitter_warn_ms", "loss_warn_pct", "loss_crit_pct")
PROFILE_PARAM_KEYS = ("profile", *(f"custom_{k}" for k in PROFILE_KEYS))


def _lan_nets() -> tuple:
    import ipaddress

    # Bewusst feste Liste (wie im Baukasten): ipaddress.is_private zählt auch
    # Dokumentations-/Testnetze (z. B. 203.0.113.0/24) dazu.
    return tuple(
        ipaddress.ip_network(n)
        for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")
    )


_LAN_NETS = _lan_nets()


def auto_profile(host: str | None) -> str:
    """Ziel im eigenen Netz (private/Link-local-Adresse) → LAN, sonst Internet/WAN.

    ``host`` darf ein beschreibender Text sein („Standort A · Ziel 192.168.1.20“); die
    erste darin gefundene IP-Adresse entscheidet. Hostnamen gelten als Internet/WAN.
    """
    import ipaddress

    for raw in (host or "").replace(",", " ").split():
        token = raw.strip("[]()")
        if token.count(":") == 1 and "." in token:  # IPv4 mit Port
            token = token.split(":")[0]
        try:
            ip = ipaddress.ip_address(token)
        except ValueError:
            continue
        return "lan" if any(ip in net for net in _LAN_NETS if ip.version == net.version) else "wan"
    return "wan"


def profile_thresholds(base: dict, type_key: str, params: dict, host: str | None) -> tuple[str, dict]:
    """Wirksame Schwellen einer Quelle: zentrale Werte, überlagert vom Bewertungsprofil."""
    th = dict(base)
    th["loss_crit_pct"] = max(5.0, base["loss_warn_pct"] * 5)
    th["latency_crit_ms"] = None
    if type_key not in PROFILE_TYPES:
        return "", th
    key = str(params.get("profile") or "") or auto_profile(host)
    if key not in PROFILES:
        key = "wan"
    if key == "custom":
        for k in PROFILE_KEYS:
            v = params.get(f"custom_{k}")
            if v not in (None, ""):
                th[k] = float(v)
    else:
        th.update({k: v for k, v in PROFILES[key].items() if k in PROFILE_KEYS})
    return key, th


def profile_text(key: str, th: dict) -> str:
    """Kurzbeschreibung für den Bericht, z. B. „LAN (Kabel): Latenz ø > 10 ms …“."""
    lat = f"Latenz ø > {fmt('ms', th['latency_warn_ms'])}"
    if th.get("latency_crit_ms"):
        lat += f" (kritisch > {fmt('ms', th['latency_crit_ms'])})"
    return (
        f"{PROFILES[key]['label']}: {lat}, Jitter ø > {fmt('ms', th['jitter_warn_ms'])}, "
        f"Verlust > {fmt('pct', th['loss_warn_pct'])} (kritisch ab {fmt('pct', th['loss_crit_pct'])})"
    )


def catalog() -> list[dict]:
    """Für die Oberfläche: Testarten mit Metriken, Kennzahlen und Parametern."""
    return [
        {
            "type": t.key,
            "label": t.label,
            "metrics": [{"key": m.key, "label": m.label, "unit": m.unit} for m in t.metrics],
            "fields": [{"key": f.key, "label": f.label, "default": f.default} for f in t.fields],
            "default_charts": list(t.default_charts),
            "params": [{"key": p.key, "label": p.label} for p in t.params],
            "profiles": t.key in PROFILE_TYPES,
        }
        for t in TYPES.values()
    ]


def profiles_catalog() -> list[dict]:
    """Für die Oberfläche: Profile mit ihren Schwellen (``wan``/``custom`` ohne feste Werte)."""
    return [
        {"key": k, "label": v["label"], **{x: v[x] for x in PROFILE_KEYS if x in v}}
        for k, v in PROFILES.items()
    ]


# --------------------------------------------------------------------------- #
# Formatierung (deutsch)
# --------------------------------------------------------------------------- #


def de(v: float | int | None, digits: int = 1) -> str:
    if v is None:
        return "–"
    if isinstance(v, int) and not isinstance(v, bool):
        return f"{v:,}".replace(",", ".")
    s = f"{v:,.{digits}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def fmt_duration(sec: float | int | None) -> str:
    if sec is None:
        return "–"
    s = int(round(sec))
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min {s} s" if s else f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} d {h} h" if h else f"{d} d"


def fmt(kind: str, v) -> str:
    if v is None or v == "":
        return "–"
    if kind == "text":
        return str(v)
    if kind == "int":
        return de(int(v))
    if kind == "ms":
        return f"{de(float(v), 2 if abs(v) < 10 else 1)} ms"
    if kind == "pct":
        x = float(v)
        return f"{de(x, 3 if 0 < x < 0.1 else 2 if x < 10 else 1)} %"
    if kind == "mbps":
        return f"{de(float(v), 1)} Mbit/s"
    if kind == "byte":
        return f"{de(int(v))} Byte"
    if kind == "dur":
        return fmt_duration(v)
    if kind == "num":
        return de(float(v), 0) if float(v).is_integer() else de(float(v), 2)
    return de(float(v), 2)


def local(t: float | None, with_seconds: bool = False) -> str:
    if t is None:
        return "–"
    return datetime.fromtimestamp(t, TZ).strftime("%d.%m.%Y %H:%M:%S" if with_seconds else "%d.%m.%Y %H:%M")


# --------------------------------------------------------------------------- #
# Kennzahlen
# --------------------------------------------------------------------------- #


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    vs = sorted(values)
    k = (len(vs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return vs[lo]
    return vs[lo] + (vs[hi] - vs[lo]) * (k - lo)


def compute_stats(spec: TypeSpec, records: list[dict]) -> dict:
    """Allgemeine Kennzahlen je Quelle (ohne typ-spezifische Extras)."""
    recs = sorted(records, key=lambda r: r["t"])
    stats: dict = {"first": recs[0]["t"] if recs else None, "last": recs[-1]["t"] if recs else None}
    total = sum(int(r.get("w") or 0) for r in recs)
    stats["count"] = total
    if spec.packet_based:
        lost = sum(int(r.get("lost") or 0) for r in recs)
        stats["lost"] = lost
        stats["loss_pct"] = round(lost / total * 100, 3) if total else None
        stats["availability"] = round(100 - stats["loss_pct"], 3) if total else None
    else:
        judged = [r for r in recs if r.get("ok") is not None]
        ok = sum(1 for r in judged if r["ok"])
        stats["ok"] = ok
        stats["availability"] = round(ok / len(judged) * 100, 3) if judged else None
    for m in spec.metrics:
        vals = [
            (r["v"][m.key], int(r.get("w") or 1))
            for r in recs
            if r["v"].get(m.key) and r["v"][m.key][0] is not None
        ]
        if not vals:
            continue
        wsum = sum(w for _, w in vals)
        avg = sum(v[0] * w for v, w in vals) / wsum if wsum else None
        mins = [v[1] for v, _ in vals if v[1] is not None]
        maxs = [v[2] for v, _ in vals if v[2] is not None]
        stats[f"{m.key}.avg"] = round(avg, 4) if avg is not None else None
        stats[f"{m.key}.min"] = min(mins) if mins else None
        stats[f"{m.key}.max"] = max(maxs) if maxs else None
        stats[f"{m.key}.p95"] = _percentile([v[0] for v, _ in vals], 0.95)
        stats[f"{m.key}.sum"] = sum(v[0] for v, _ in vals)
        stats[f"{m.key}.last"] = vals[-1][0][0]
        stats[f"{m.key}.n"] = len(vals)
    return stats


def detect_outages(spec: TypeSpec, records: list[dict]) -> list[dict]:
    """Zusammenhängende Ausfälle.

    Paketbasiert: Eimer, in denen *alle* Pakete verloren gingen. Sonst: aufeinander
    folgende fehlgeschlagene Messungen. Ende = Zeitpunkt der nächsten guten Messung
    (bzw. letzte schlechte + typischer Messabstand, wenn der Zeitraum im Ausfall endet).
    """
    recs = sorted(records, key=lambda r: r["t"])
    if len(recs) < 1:
        return []
    diffs = [b["t"] - a["t"] for a, b in zip(recs, recs[1:], strict=False) if b["t"] > a["t"]]
    step = sorted(diffs)[len(diffs) // 2] if diffs else 60.0

    def bad(r: dict) -> bool | None:
        if spec.packet_based:
            w = int(r.get("w") or 0)
            return None if w == 0 else int(r.get("lost") or 0) >= w
        return None if r.get("ok") is None else not r["ok"]

    out: list[dict] = []
    cur: dict | None = None
    for r in recs:
        b = bad(r)
        if b is None:
            continue
        if b:
            if cur is None:
                cur = {"from": r["t"], "last": r["t"], "n": 1, "note": r.get("note") or ""}
            else:
                cur["last"] = r["t"]
                cur["n"] += 1
        elif cur is not None:
            cur["until"] = r["t"]
            out.append(cur)
            cur = None
    if cur is not None:
        cur["until"] = None
        out.append(cur)
    for o in out:
        end = o["until"] if o["until"] is not None else o["last"] + step
        o["duration_s"] = max(step if spec.packet_based else 0.0, end - o["from"])
    return out


def period_seconds(span_s: float) -> int:
    """Zeilenraster für die Verlaufstabelle: höchstens ~60 Zeilen."""
    for p in (3600, 3 * 3600, 6 * 3600, 86400, 7 * 86400, 30 * 86400):
        if span_s / p <= 62:
            return p
    return 30 * 86400


def _period_start(t: float, p: int) -> float:
    d = datetime.fromtimestamp(t, TZ)
    if p >= 86400:
        d = d.replace(hour=0, minute=0, second=0, microsecond=0)
        if p == 7 * 86400:
            d = d - timedelta(days=d.weekday())
        elif p == 30 * 86400:
            d = d.replace(day=1)
        return d.timestamp()
    d = d.replace(minute=0, second=0, microsecond=0)
    hours = p // 3600
    return d.replace(hour=d.hour - d.hour % hours).timestamp()


def period_label(t: float, p: int) -> str:
    d = datetime.fromtimestamp(t, TZ)
    if p >= 30 * 86400:
        return d.strftime("%m/%Y")
    if p >= 7 * 86400:
        return f"KW {d.isocalendar()[1]:02d} ({d.strftime('%d.%m.%Y')})"
    if p >= 86400:
        return (
            d.strftime("%a %d.%m.%Y")
            .replace("Mon", "Mo")
            .replace("Tue", "Di")
            .replace("Wed", "Mi")
            .replace("Thu", "Do")
            .replace("Fri", "Fr")
            .replace("Sat", "Sa")
            .replace("Sun", "So")
        )
    end = datetime.fromtimestamp(t + p, TZ)
    return f"{d.strftime('%d.%m.%Y %H:%M')}–{end.strftime('%H:%M')}"


def build_table(
    spec: TypeSpec,
    records: list[dict],
    t0: float,
    t1: float,
    max_rows: int = 150,
    minimums: dict[str, float] | None = None,
) -> dict:
    """Messwert-Tabelle: Einzelmessungen, bei vielen Werten Verlauf je Stunde/Tag.

    ``minimums`` (Metrik → Mindestwert) markiert Einzelmessungen darunter gelb, z. B.
    Speedtests unter 90 % der vereinbarten Rate.

    Rückgabe: ``{"mode": "single"|"period", "period_s", "columns": [...], "num_from": int,
    "rows": [{"cells": [...], "level": "ok|warn|fail|"}]}`` – alle Zellen bereits formatiert.
    """
    recs = sorted(records, key=lambda r: r["t"])
    metrics = list(spec.metrics)
    single = not spec.packet_based and len(recs) <= max_rows
    if single:
        cols = ["Zeitpunkt", "Ergebnis", *[f"{m.label}" for m in metrics], "Hinweis"]
        rows = []
        for r in recs:
            cells = [
                local(r["t"], True),
                "OK" if r.get("ok") else ("Fehler" if r.get("ok") is False else "–"),
            ]
            for m in metrics:
                v = r["v"].get(m.key)
                cells.append(fmt(m.kind, v[0]) if v and v[0] is not None else "–")
            cells.append(r.get("note") or "")
            lvl = "ok" if r.get("ok") else "fail" if r.get("ok") is False else ""
            if (
                lvl == "ok"
                and minimums
                and any(
                    r["v"].get(k) and r["v"][k][0] is not None and r["v"][k][0] < lim
                    for k, lim in minimums.items()
                )
            ):
                lvl = "warn"
            rows.append({"cells": cells, "level": lvl})
        return {"mode": "single", "period_s": 0, "columns": cols, "num_from": 2, "rows": rows}

    p = period_seconds(max(1.0, t1 - t0))
    groups: dict[float, list[dict]] = {}
    for r in recs:
        groups.setdefault(_period_start(r["t"], p), []).append(r)
    quality = "Paketverlust" if spec.packet_based else "Verfügbarkeit"
    cols = ["Zeitraum", "Pakete" if spec.packet_based else "Messungen", quality]
    for m in metrics:
        cols.append(f"{m.label} ø")
        if m.band:
            cols.append(f"{m.label} max")
    cols.append("Ausfälle")
    rows = []
    for start in sorted(groups):
        g = groups[start]
        st = compute_stats(spec, g)
        q = st.get("loss_pct") if spec.packet_based else st.get("availability")
        cells = [period_label(start, p), de(int(st["count"])), fmt("pct", q)]
        for m in metrics:
            cells.append(fmt(m.kind, st.get(f"{m.key}.avg")))
            if m.band:
                cells.append(fmt(m.kind, st.get(f"{m.key}.max")))
        n_out = len(detect_outages(spec, g))
        cells.append(de(n_out) if n_out else "–")
        if spec.packet_based:
            lvl = "" if q is None else "fail" if q >= 5 else "warn" if q > 1 or n_out else "ok"
        else:
            lvl = "" if q is None else "fail" if q < 95 else "warn" if q < 100 else "ok"
        rows.append({"cells": cells, "level": lvl})
    return {"mode": "period", "period_s": p, "columns": cols, "num_from": 1, "rows": rows}


# --------------------------------------------------------------------------- #
# Bewertung
# --------------------------------------------------------------------------- #


def _f(sev: str, title: str, detail: str = "") -> dict:
    return {"severity": sev, "title": title, "detail": detail}


def evaluate(
    type_key: str, name: str, stats: dict, outages: list[dict], th: dict, params: dict
) -> list[dict]:
    """Befunde je Quelle anhand der zentralen Schwellwerte (``th``)."""
    spec = TYPES[type_key]
    out: list[dict] = []
    if not stats.get("count"):
        return [_f("info", f"{name}: keine Messwerte im Berichtszeitraum")]

    loss_warn = th["loss_warn_pct"]
    loss_crit = th.get("loss_crit_pct") or max(5.0, loss_warn * 5)

    def loss_check(v: float | None, what: str) -> None:
        if v is None:
            return
        if v >= loss_crit:
            out.append(
                _f(
                    "critical",
                    f"{name}: hoher Paketverlust ({fmt('pct', v)})",
                    f"{what} liegt deutlich über der Schwelle von {fmt('pct', loss_warn)}.",
                )
            )
        elif v > loss_warn:
            out.append(
                _f(
                    "warning",
                    f"{name}: erhöhter Paketverlust ({fmt('pct', v)})",
                    f"{what} liegt über der Schwelle von {fmt('pct', loss_warn)}.",
                )
            )

    def failed_text() -> str:
        failed = stats["count"] - stats.get("ok", 0)
        return f"{de(failed)} von {de(stats['count'])} Messungen fehlgeschlagen."

    def avail_check() -> None:
        a = stats.get("availability")
        if a is None or spec.packet_based:
            return
        if a < 95:
            out.append(
                _f(
                    "critical",
                    f"{name}: Verfügbarkeit nur {fmt('pct', a)}",
                    failed_text(),
                )
            )
        elif a < 100:
            out.append(
                _f(
                    "warning",
                    f"{name}: Verfügbarkeit {fmt('pct', a)}",
                    failed_text(),
                )
            )

    def latency_check(key: str, what: str) -> None:
        v = stats.get(key)
        crit = th.get("latency_crit_ms")
        if v is not None and crit and v > crit:
            out.append(
                _f(
                    "critical",
                    f"{name}: sehr hohe {what} ({fmt('ms', v)})",
                    f"Mittelwert über der kritischen Schwelle von {fmt('ms', crit)}.",
                )
            )
        elif v is not None and v > th["latency_warn_ms"]:
            out.append(
                _f(
                    "warning",
                    f"{name}: hohe {what} ({fmt('ms', v)})",
                    f"Mittelwert über der Schwelle von {fmt('ms', th['latency_warn_ms'])}.",
                )
            )

    def jitter_check(key: str) -> None:
        v = stats.get(key)
        if v is not None and v > th["jitter_warn_ms"]:
            out.append(
                _f(
                    "warning",
                    f"{name}: erhöhter Jitter ({fmt('ms', v)})",
                    f"Schwelle {fmt('ms', th['jitter_warn_ms'])} – für Sprache/Video relevant.",
                )
            )

    def outage_check() -> None:
        if outages:
            total = sum(o["duration_s"] for o in outages)
            longest = max(outages, key=lambda o: o["duration_s"])
            out.append(
                _f(
                    "critical" if total >= 600 else "warning",
                    f"{name}: {len(outages)} {'Ausfall' if len(outages) == 1 else 'Ausfälle'}, "
                    f"zusammen {fmt_duration(total)}",
                    f"Längster Ausfall {fmt_duration(longest['duration_s'])} ab {local(longest['from'])}.",
                )
            )

    if type_key in ("ping", "wachtl"):
        loss_check(stats.get("loss_pct"), "Der Paketverlust über den Zeitraum")
        latency_check("rtt.avg", "Latenz")
        jitter_check("jitter.avg")
        outage_check()
    elif type_key == "wan":
        avail_check()
        loss_check(stats.get("loss.avg"), "Der mittlere Paketverlust")
        latency_check("rtt.avg", "Latenz")
        jitter_check("jitter.avg")
        outage_check()
    elif type_key == "speedtest":
        avail_check()
        for key, label in (("down", "Download"), ("up", "Upload")):
            share = stats.get(f"{key}_share")
            if share is None:
                continue
            exp = params.get(f"expected_{key}")
            if share < 50:
                out.append(
                    _f(
                        "critical",
                        f"{label} im Mittel nur {fmt('pct', share)} der vereinbarten Rate",
                        f"ø {fmt('mbps', stats.get(f'{key}.avg'))} bei vereinbarten {fmt('mbps', exp)}.",
                    )
                )
            elif share < 90:
                out.append(
                    _f(
                        "warning",
                        f"{label} im Mittel {fmt('pct', share)} der vereinbarten Rate",
                        f"ø {fmt('mbps', stats.get(f'{key}.avg'))} bei vereinbarten {fmt('mbps', exp)}.",
                    )
                )
        if stats.get("below_90"):
            out.append(_f("info", f"{de(stats['below_90'])} Messungen unter 90 % der vereinbarten Rate"))
        jitter_check("jitter.avg")
    elif type_key == "iperf":
        avail_check()
        lost = stats.get("lost.avg")
        if lost is not None and lost > th["udp_loss_warn_pct"]:
            out.append(
                _f(
                    "warning",
                    f"{name}: UDP-Verlust {fmt('pct', lost)}",
                    f"Schwelle {fmt('pct', th['udp_loss_warn_pct'])}.",
                )
            )
        rt = stats.get("retrans.max")
        if rt is not None and rt > th["tcp_retrans_warn"]:
            out.append(
                _f(
                    "warning",
                    f"{name}: bis zu {de(int(rt))} TCP-Retransmissions je Test",
                    f"Schwelle {de(int(th['tcp_retrans_warn']))}.",
                )
            )
        jitter_check("jitter.avg")
    elif type_key in ("voip", "health"):
        avail_check()
        if type_key == "voip":
            loss_check(stats.get("loss.avg"), "Der mittlere Paketverlust")
            latency_check("rtt.avg", "Latenz zur Anlage")
            jitter_check("jitter.avg")
            days = stats.get("cert_days")
            if days is not None and days < 30:
                out.append(
                    _f(
                        "critical" if days < 7 else "warning",
                        f"{name}: TLS-Zertifikat läuft in {int(days)} Tagen ab",
                        stats.get("cert_expiry") or "",
                    )
                )
        outage_check()
    elif type_key == "traceroute":
        avail_check()
        if stats.get("path_changes"):
            out.append(
                _f(
                    "info",
                    f"{name}: {de(stats['path_changes'])} Pfadwechsel im Zeitraum",
                    "Wechselnde Routen sind im Internet üblich, können aber Latenzsprünge erklären.",
                )
            )
        latency_check("lat.avg", "Latenz")
    elif type_key == "mtu":
        v = stats.get("mtu.min")
        if v is not None and v < th["mtu_info_below"]:
            out.append(
                _f(
                    "warning",
                    f"{name}: Pfad-MTU {fmt('byte', v)}",
                    "Kleiner als 1500 Byte – Fragmentierung oder PMTUD-Probleme möglich (z. B. VPN, PPPoE).",
                )
            )
    elif type_key == "retransmission":
        v = stats.get("rate.max")
        if v is not None and v >= th["retrans_alert_pct"]:
            out.append(
                _f(
                    "critical",
                    f"Retransmission-Rate bis {fmt('pct', v)}",
                    f"Alarmschwelle {fmt('pct', th['retrans_alert_pct'])}.",
                )
            )
        elif v is not None and v >= th["retrans_warn_pct"]:
            out.append(
                _f(
                    "warning",
                    f"Retransmission-Rate bis {fmt('pct', v)}",
                    f"Warnschwelle {fmt('pct', th['retrans_warn_pct'])}.",
                )
            )

    if not out:
        out.append(_f("ok", f"{name}: unauffällig"))
    return out


def overall(findings: list[dict], has_data: bool) -> dict:
    if not has_data:
        return {"level": "warn", "text": "Keine Messdaten im Berichtszeitraum"}
    worst = max((SEVERITY_ORDER[f["severity"]] for f in findings), default=0)
    crit = sum(1 for f in findings if f["severity"] == "critical")
    warn = sum(1 for f in findings if f["severity"] == "warning")
    if worst >= 3:
        return {
            "level": "fail",
            "text": f"Kritische Auffälligkeiten festgestellt ({crit} kritisch, {warn} auffällig)",
        }
    if worst == 2:
        return {
            "level": "warn",
            "text": f"Messung mit Auffälligkeiten ({warn} Befund{'' if warn == 1 else 'e'})",
        }
    return {"level": "ok", "text": "Alle Messungen im Berichtszeitraum unauffällig"}


def threshold_for(type_key: str, metric: str, th: dict, params: dict) -> tuple[float | None, str]:
    """Bezugslinie im Diagramm (Schwelle bzw. vereinbarte Rate)."""
    if metric in ("rtt", "lat", "ping"):
        return th["latency_warn_ms"], f"Schwelle {fmt('ms', th['latency_warn_ms'])}"
    if metric in ("loss", "lost"):
        lim = th["udp_loss_warn_pct"] if metric == "lost" else th["loss_warn_pct"]
        return lim, f"Schwelle {fmt('pct', lim)}"
    if metric == "jitter":
        return th["jitter_warn_ms"], f"Schwelle {fmt('ms', th['jitter_warn_ms'])}"
    if metric == "rate":
        return th["retrans_warn_pct"], f"Warnschwelle {fmt('pct', th['retrans_warn_pct'])}"
    if type_key == "speedtest" and metric in ("down", "up"):
        exp = params.get(f"expected_{metric}")
        if exp:
            return float(exp), f"vereinbart {fmt('mbps', exp)}"
    return None, ""

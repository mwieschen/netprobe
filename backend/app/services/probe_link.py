"""Verbindung Probe → Master: Kopplungscode, Auftrags-/Ergebnisformate und HTTPS mit Schlüsselprüfung.

Der Master hat meist ein selbstsigniertes Zertifikat. Statt einer CA prüft die Probe den im
Kopplungscode enthaltenen SPKI-Pin (derselbe wie bei Wachtl). Er wird **vor** dem ersten
gesendeten Byte verglichen, das Token geht also nie an eine fremde Gegenstelle.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import http.client
import ipaddress
import json
import re
import ssl
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.services.proc import validate_network_target
from app.services.wachtl_ingest import spki_pin_from_pem

API = "/api/remote/v1"
CODE_PREFIX = "NP1-"
MAX_RESPONSE = 4 * 1024 * 1024
_PIN_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")


class LinkError(RuntimeError):
    """Master nicht erreichbar, falscher Schlüssel oder Anfrage abgelehnt (``status``)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- #
# Aufträge und Ergebnisse (Probe prüft Aufträge, Master prüft Ergebnisse)
# --------------------------------------------------------------------------- #

Text200 = Annotated[str, Field(max_length=200)]
Num = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
Count = Annotated[int, Field(ge=0, le=10**15)]


class MeasureTarget(BaseModel):
    key: Annotated[str, Field(pattern=r"^[a-z]+(:\d{1,9})?$")]
    host: Annotated[str, Field(min_length=1, max_length=255)]
    port: Annotated[int, Field(ge=1, le=65535)] | None = None

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        return validate_network_target(v)


class MeasureJob(BaseModel):
    targets: list[MeasureTarget] = Field(default_factory=list, max_length=60)
    seconds: int = Field(ge=5, le=900)


class ThroughputJob(BaseModel):
    """Die Gegenstelle ist immer der eigene Master – ein Ziel kann der Auftrag nicht vorgeben."""

    port: int = Field(ge=1, le=65535)
    seconds: int = Field(default=8, ge=3, le=30)
    parallel: int = Field(default=1, ge=1, le=8)


class SpeedtestJob(BaseModel):
    pass


class RunJob(BaseModel):
    """„Jetzt testen“ für ein vom Master vorgegebenes Ziel (``id``) oder einen Speedtest."""

    kind: Literal["wan", "voip", "traceroute", "health", "speedtest"]
    id: Annotated[int, Field(ge=1)] | None = None


class RunResult(BaseModel):
    ok: bool = True


class OwnResult(BaseModel):
    iface: Text200 = ""
    speed_mbps: Count | None = None
    duplex: Literal["half", "full"] | None = None
    addresses: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=20)
    gateway: Annotated[str, Field(max_length=64)] | None = None
    errors_total: Count | None = None
    errors_delta: Count | None = None
    carrier_delta: Count | None = None

    @field_validator("addresses")
    @classmethod
    def _addresses(cls, v: list[str]) -> list[str]:
        return [str(ipaddress.ip_interface(a)) for a in v]


class TcpResult(BaseModel):
    ok: Count
    failed: Count
    avg_ms: Num | None = None
    error: Text200 | None = None


class TargetResult(BaseModel):
    key: Annotated[str, Field(max_length=20)]
    host: Annotated[str, Field(max_length=255)]
    series: list[Num | None] = Field(default_factory=list, max_length=5000)
    error: Text200 | None = None
    tcp: TcpResult | None = None


class DnsResult(BaseModel):
    server: Annotated[str, Field(max_length=64)]
    public: bool
    n: Count
    failed: Count
    avg_ms: Num | None = None


class DuplicateIp(BaseModel):
    ip: Annotated[str, Field(max_length=64)]
    macs: list[Annotated[str, Field(max_length=32)]] = Field(max_length=20)


class Neighbor(BaseModel):
    name: Text200
    port: Text200


class Layer2Result(BaseModel):
    error: Text200 | None = None
    broadcast_pps: Num | None = None
    stp_changes: Count = 0
    duplicate_ips: list[DuplicateIp] = Field(default_factory=list, max_length=20)
    neighbor: Neighbor | None = None


class MeasureResult(BaseModel):
    own: OwnResult
    targets: list[TargetResult] = Field(max_length=65)
    dns: list[DnsResult] = Field(default_factory=list, max_length=10)
    l2: Layer2Result
    warnings: list[Text200] = Field(default_factory=list, max_length=10)


class ThroughputResult(BaseModel):
    to_master: Num | None = None
    from_master: Num | None = None
    retransmits: Count | None = None
    error: Text200 | None = None


class SpeedtestJobResult(BaseModel):
    ok: bool
    down: Num | None = None
    up: Num | None = None
    ping: Num | None = None
    server: Text200 | None = None
    error: Text200 | None = None


JOBS: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
    "measure": (MeasureJob, MeasureResult),
    "throughput": (ThroughputJob, ThroughputResult),
    "speedtest": (SpeedtestJob, SpeedtestJobResult),
    "run": (RunJob, RunResult),
}


def validation_text(exc: ValidationError) -> str:
    """Kurzform ohne die (evtl. großen) Eingabewerte."""
    err = exc.errors(include_input=False, include_url=False)[0]
    return f"{'.'.join(str(x) for x in err['loc'][:4])}: {err['msg']}"[:200]


# --------------------------------------------------------------------------- #
# Kopplungscode
# --------------------------------------------------------------------------- #


def split_address(address: str) -> tuple[str, int]:
    """``host[:port]`` (``https://`` erlaubt) → (Host, Port); Standard 443. Kein IPv6."""
    address = re.sub(r"^https://", "", address.strip(), flags=re.I).rstrip("/")
    host, sep, port = address.partition(":")
    if not host or (sep and not (port.isascii() and port.isdigit() and 0 < int(port) < 65536)):
        raise ValueError(
            f"Ungültige Adresse des Masters: {address!r} (erwartet: Name oder IP, optional :Port)"
        )
    return validate_network_target(host), int(port) if sep else 443


def make_code(address: str, pin: str, token: str) -> str:
    raw = json.dumps({"a": address, "p": pin, "t": token}, separators=(",", ":")).encode()
    return CODE_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def parse_code(code: str) -> dict:
    """→ ``{"address", "pin", "token"}``; wirft ``ValueError`` bei unbrauchbarem Code."""
    code = "".join(code.split())
    bad = ValueError("Der Kopplungscode ist ungültig oder unvollständig kopiert.")
    if not code.startswith(CODE_PREFIX) or len(code) > 2000:
        raise bad
    body = code[len(CODE_PREFIX) :]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        out = {"address": str(data["a"]), "pin": str(data["p"]), "token": str(data["t"])}
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise bad from exc
    split_address(out["address"])
    if not _PIN_RE.match(out["pin"]) or not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", out["token"]):
        raise bad
    return out


# --------------------------------------------------------------------------- #
# HTTPS mit Pin
# --------------------------------------------------------------------------- #


def request(
    address: str, pin: str, path: str, body: dict, token: str | None = None, timeout: float = 15
) -> dict:
    """``POST`` an den Master; wirft ``LinkError`` (mit HTTP-Status, falls der Master geantwortet hat)."""
    host, port = split_address(address)
    # Kein CA-Vergleich: die Identität sichert der Pin, der gleich nach dem Handshake geprüft wird.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    try:
        conn.connect()
        der = conn.sock.getpeercert(binary_form=True)
        actual = spki_pin_from_pem(ssl.DER_cert_to_PEM_cert(der)) if der else ""
        if not hmac.compare_digest(actual, pin):
            raise LinkError(
                f"{host} weist sich mit einem anderen Schlüssel aus als im Kopplungscode – falsche Adresse, "
                "TLS-Inspection in der Firewall oder neu installierter Master."
            )
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request("POST", API + path, json.dumps(body).encode(), headers)
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise LinkError(f"Master {host} nicht erreichbar: {exc}") from exc
    finally:
        conn.close()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if resp.status >= 400:
        detail = data.get("detail")
        text = detail if isinstance(detail, str) else f"HTTP {resp.status}"
        raise LinkError(f"Master hat abgelehnt: {text[:200]}", resp.status)
    return data

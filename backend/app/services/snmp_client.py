"""Minimaler SNMPv2c-Leser (nur Standardbibliothek) für die Portzähler von Switches.

Ausschließlich lesend (GETBULK). Die Community wird nur für die Abfrage benutzt und
weder gespeichert noch geloggt. SNMPv2c überträgt sie im Klartext – deshalb am Switch
eine reine Lese-Community verwenden.
"""

from __future__ import annotations

import secrets
import socket
import time

TIMEOUT_S = 2.0
RETRIES = 1
MAX_ROWS = 1024

_IF = "1.3.6.1.2.1.2.2.1"
_IFX = "1.3.6.1.2.1.31.1.1.1"
_DOT3 = "1.3.6.1.2.1.10.7.2.1"
_COLUMNS = {
    "descr": f"{_IF}.2",
    "type": f"{_IF}.3",
    "oper": f"{_IF}.8",
    "in_discards": f"{_IF}.13",
    "in_errors": f"{_IF}.14",
    "out_discards": f"{_IF}.19",
    "out_errors": f"{_IF}.20",
    "name": f"{_IFX}.1",
    "speed": f"{_IFX}.15",
    "alias": f"{_IFX}.18",
    "duplex": f"{_DOT3}.19",
}
_ETHERNET = 6


class SnmpError(RuntimeError):
    pass


# --- BER ----------------------------------------------------------------------


def _tlv(tag: int, body: bytes) -> bytes:
    n = len(body)
    if n < 0x80:
        return bytes((tag, n)) + body
    size = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes((tag, 0x80 | len(size))) + size + body


def _int(v: int) -> bytes:
    return _tlv(0x02, v.to_bytes(v.bit_length() // 8 + 1, "big", signed=True))


def _oid(oid: str) -> bytes:
    parts = [int(x) for x in oid.split(".")]
    body = bytearray([parts[0] * 40 + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        while p := p >> 7:
            chunk.append(0x80 | (p & 0x7F))
        body += bytes(reversed(chunk))
    return _tlv(0x06, bytes(body))


def _read(data: bytes, pos: int) -> tuple[int, bytes, int]:
    """Ein TLV ab ``pos`` → (Tag, Inhalt, nächste Position)."""
    try:
        tag, n = data[pos], data[pos + 1]
        pos += 2
        if n & 0x80:
            cnt = n & 0x7F
            n = int.from_bytes(data[pos : pos + cnt], "big")
            pos += cnt
    except IndexError:
        raise SnmpError("Antwort unvollständig") from None
    if pos + n > len(data):
        raise SnmpError("Antwort unvollständig")
    return tag, data[pos : pos + n], pos + n


def _decode_oid(body: bytes) -> str:
    if not body:
        return ""
    parts = [min(body[0] // 40, 2)]
    parts.append(body[0] - parts[0] * 40)
    cur = 0
    for b in body[1:]:
        cur = cur << 7 | (b & 0x7F)
        if not b & 0x80:
            parts.append(cur)
            cur = 0
    return ".".join(map(str, parts))


def _value(tag: int, body: bytes):
    if tag == 0x02:
        return int.from_bytes(body, "big", signed=True)
    if tag in (0x41, 0x42, 0x43, 0x46):  # Counter32, Gauge32, TimeTicks, Counter64
        return int.from_bytes(body, "big")
    if tag == 0x04:
        return body.decode("utf-8", "replace").strip("\x00 ")
    if tag == 0x06:
        return _decode_oid(body)
    return None  # noSuchObject, endOfMibView …


def build_getbulk(community: str, request_id: int, oid: str, repetitions: int = 20) -> bytes:
    varbinds = _tlv(0x30, _tlv(0x30, _oid(oid) + _tlv(0x05, b"")))
    pdu = _tlv(0xA5, _int(request_id) + _int(0) + _int(repetitions) + varbinds)
    return _tlv(0x30, _int(1) + _tlv(0x04, community.encode("latin-1", "replace")) + pdu)


def parse_response(data: bytes) -> tuple[int, list[tuple[str, object]]]:
    """→ (request_id, [(OID, Wert), …])."""
    _t, msg, _ = _read(data, 0)
    _t, _ver, pos = _read(msg, 0)
    _t, _com, pos = _read(msg, pos)
    tag, pdu, _ = _read(msg, pos)
    if tag != 0xA2:
        raise SnmpError("unerwartete Antwort")
    _t, rid, pos = _read(pdu, 0)
    _t, err, pos = _read(pdu, pos)
    _t, _idx, pos = _read(pdu, pos)
    if int.from_bytes(err, "big"):
        raise SnmpError(f"Switch meldet SNMP-Fehler {int.from_bytes(err, 'big')}")
    _t, binds, _ = _read(pdu, pos)
    out: list[tuple[str, object]] = []
    pos = 0
    while pos < len(binds):
        _t, vb, pos = _read(binds, pos)
        _t, oid, p = _read(vb, 0)
        vtag, val, _ = _read(vb, p)
        out.append((_decode_oid(oid), _value(vtag, val)))
    return int.from_bytes(rid, "big", signed=True), out


# --- Abfrage --------------------------------------------------------------------


def _request(sock: socket.socket, community: str, oid: str) -> list[tuple[str, object]]:
    rid = secrets.randbelow(2**31 - 1)
    packet = build_getbulk(community, rid, oid)
    for _ in range(RETRIES + 1):
        sock.send(packet)
        deadline = time.monotonic() + TIMEOUT_S
        while (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                data = sock.recv(65535)
            except TimeoutError:
                break
            got, binds = parse_response(data)
            if got == rid:
                return binds
    raise SnmpError("keine Antwort (SNMP aus, falsche Community oder Zugriff gesperrt)")


def _walk(sock: socket.socket, community: str, base: str) -> dict[int, object]:
    """Eine Tabellenspalte → {Index: Wert}."""
    out: dict[int, object] = {}
    oid, prefix = base, base + "."
    while len(out) < MAX_ROWS:
        binds = _request(sock, community, oid)
        before = len(out)
        for name, val in binds:
            if not name.startswith(prefix):
                return out
            suffix = name[len(prefix) :]
            if suffix.isdigit() and val is not None:
                out[int(suffix)] = val
            oid = name
        if len(out) == before:  # leer oder Schleife im Agent
            return out
    return out


def read_ports(host: str, community: str, port: int = 161) -> dict[int, dict]:
    """Ethernet-Ports eines Switches: ``{ifIndex: {name, alias, up, speed_mbps, duplex, errors, …}}``."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((host, port))
            cols = {k: _walk(sock, community, oid) for k, oid in _COLUMNS.items()}
    except OSError as exc:
        raise SnmpError(f"nicht erreichbar ({exc})") from None

    def num(col: str, idx: int) -> int:
        v = cols[col].get(idx)
        return v if isinstance(v, int) else 0

    return {
        idx: {
            "name": str(cols["name"].get(idx) or cols["descr"].get(idx) or idx)[:60],
            "alias": str(cols["alias"].get(idx) or "")[:60],
            "up": num("oper", idx) == 1,
            "speed_mbps": num("speed", idx) or None,
            "duplex": {2: "half", 3: "full"}.get(num("duplex", idx)),
            "errors": num("in_errors", idx) + num("out_errors", idx),
            "discards": num("in_discards", idx) + num("out_discards", idx),
        }
        for idx, typ in cols["type"].items()
        if typ == _ETHERNET
    }


def compare_ports(before: dict[int, dict], after: dict[int, dict]) -> list[dict]:
    """Zählerdifferenz zwischen zwei Abfragen (ein Zählerüberlauf/Neustart zählt als 0)."""
    out = []
    for idx, a in sorted(after.items()):
        b = before.get(idx) or a
        out.append(
            {
                **{k: a[k] for k in ("name", "alias", "up", "speed_mbps", "duplex")},
                "errors_total": a["errors"],
                "discards_total": a["discards"],
                "errors_delta": max(0, a["errors"] - b["errors"]),
                "discards_delta": max(0, a["discards"] - b["discards"]),
            }
        )
    return out

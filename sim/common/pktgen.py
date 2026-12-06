"""Packet generator / parser for the OpenNIC_LB testbenches.

Plain Python (no cocotb dependency), shared by the per-module testbenches
and the end-to-end testbench.

Frames are `bytes` in wire order, starting at the destination MAC, with no
FCS (assumed stripped by the CMAC), padded to the 60-byte Ethernet minimum.

    build_frame(proto="tcp")                         # valid IPv4/TCP
    build_frame(proto="udp", vlan=100, payload_len=200)
    build_frame(proto="tcp", ihl=6)                  # IP options
    build_frame(proto="udp", ip_csum=0xDEAD)         # forced bad checksum

Every header field has a sane default. Fields used to build malformed
packets (ethertype, ip_version, ihl, total_len, checksums) default to None,
meaning "compute the correct value".
"""

import ipaddress
import random
import struct
from dataclasses import dataclass
from typing import Optional, Union

ETH_MIN_LEN = 60            # minimum frame without FCS

#https://en.wikipedia.org/wiki/EtherType#Values
ETHERTYPE_IPV4 = 0x0800
ETHERTYPE_VLAN = 0x8100
ETHERTYPE_IPV6 = 0x86DD
ETHERTYPE_ARP = 0x0806

#https://en.wikipedia.org/wiki/List_of_IP_protocol_numbers
PROTO_ICMP = 1
PROTO_TCP = 6
PROTO_UDP = 17

_PROTO_NAMES = {"tcp": PROTO_TCP, "udp": PROTO_UDP, "icmp": PROTO_ICMP}

DEFAULT_DST_MAC = bytes.fromhex("02000000000b")
DEFAULT_SRC_MAC = bytes.fromhex("02000000000a")

IpAddr = Union[str, int]


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def ip_to_int(ip: IpAddr) -> int:
    return ip if isinstance(ip, int) else int(ipaddress.IPv4Address(ip))


def int_to_ip(ip: int) -> str:
    return str(ipaddress.IPv4Address(ip))


def _mac(mac: Union[str, bytes]) -> bytes:
    if isinstance(mac, bytes):
        assert len(mac) == 6
        return mac
    return bytes.fromhex(mac.replace(":", "").replace("-", ""))


def ones_sum16(data: bytes, init: int = 0) -> int:
    """16-bit one's-complement sum (big-endian words, odd length zero-padded)."""
    if len(data) % 2:
        data += b"\x00"
    s = init
    for (w,) in struct.iter_unpack("!H", data):
        s += w
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return s


def checksum16(data: bytes) -> int:
    """Internet checksum (RFC 1071)."""
    return ~ones_sum16(data) & 0xFFFF


def _pseudo_header(src_ip: int, dst_ip: int, proto: int, l4_len: int) -> bytes:
    return struct.pack("!IIBBH", src_ip, dst_ip, 0, proto, l4_len)


def make_payload(length: int, seed: int = 0) -> bytes:
    """Deterministic pseudo-random payload."""
    return random.Random(seed).randbytes(length)


# ----------------------------------------------------------------------
# Builder
# ----------------------------------------------------------------------
def build_frame(
    proto: Union[str, int] = "tcp",
    *,
    # L2
    dst_mac: Union[str, bytes] = DEFAULT_DST_MAC,
    src_mac: Union[str, bytes] = DEFAULT_SRC_MAC,
    vlan: Optional[int] = None,          # VLAN ID -> adds 802.1Q tag
    vlan_pcp: int = 0,
    ethertype: Optional[int] = None,     # override (inner ethertype if VLAN)
    # L3
    src_ip: IpAddr = "10.0.0.1",
    dst_ip: IpAddr = "10.0.0.100",
    ip_version: int = 4,
    ihl: int = 5,                        # >5 adds NOP option bytes
    tos: int = 0,
    ip_id: int = 0,
    df: bool = True,
    mf: bool = False,
    frag_offset: int = 0,                # in 8-byte units
    ttl: int = 64,
    total_len: Optional[int] = None,     # override IPv4 total length
    ip_csum: Optional[int] = None,       # override IPv4 header checksum
    # L4
    sport: int = 12345,
    dport: int = 80,
    tcp_seq: int = 0,
    tcp_ack: int = 0,
    tcp_flags: int = 0x18,               # PSH|ACK
    tcp_window: int = 65535,
    l4_csum: Optional[int] = None,       # override TCP/UDP checksum
    # Payload
    payload: Optional[bytes] = None,
    payload_len: int = 0,                # used when payload is None
    payload_seed: int = 0,
    pad: bool = True,                    # pad to ETH_MIN_LEN
) -> bytes:
    """Build an Ethernet / [802.1Q] / IPv4 / TCP|UDP|other frame."""
    proto_num = _PROTO_NAMES[proto.lower()] if isinstance(proto, str) else proto
    src_ip_i = ip_to_int(src_ip)
    dst_ip_i = ip_to_int(dst_ip)
    if payload is None:
        payload = make_payload(payload_len, payload_seed)

    # --- L4 ---
    if proto_num == PROTO_TCP:
        tcp_hdr_len = 20
        l4_hdr = struct.pack("!HHIIBBHHH", sport, dport, tcp_seq, tcp_ack,
                             (tcp_hdr_len // 4) << 4, tcp_flags, tcp_window,
                             0, 0)
        csum_off = 16
    elif proto_num == PROTO_UDP:
        l4_hdr = struct.pack("!HHHH", sport, dport, 8 + len(payload), 0)
        csum_off = 6
    else:
        l4_hdr = b""
        csum_off = None

    l4 = bytearray(l4_hdr + payload)
    if csum_off is not None:
        if l4_csum is None:
            c = checksum16(_pseudo_header(src_ip_i, dst_ip_i, proto_num, len(l4)) + l4)
            if proto_num == PROTO_UDP and c == 0:
                c = 0xFFFF       # UDP: 0 means "no checksum"
        else:
            c = l4_csum
        struct.pack_into("!H", l4, csum_off, c)

    # --- L3 ---
    opt_len = max(ihl - 5, 0) * 4
    options = b"\x01" * opt_len           # NOPs
    ip_hdr_len = 20 + opt_len
    if total_len is None:
        total_len = ip_hdr_len + len(l4)
    flags_frag = (int(df) << 14) | (int(mf) << 13) | (frag_offset & 0x1FFF)

    ip_hdr = bytearray(struct.pack(
        "!BBHHHBBHII",
        ((ip_version & 0xF) << 4) | (ihl & 0xF), tos, total_len,
        ip_id, flags_frag, ttl, proto_num, 0, src_ip_i, dst_ip_i,
    ) + options)
    struct.pack_into("!H", ip_hdr, 10,
                     checksum16(bytes(ip_hdr)) if ip_csum is None else ip_csum)

    # --- L2 ---
    if ethertype is None:
        ethertype = ETHERTYPE_IPV4
    eth = _mac(dst_mac) + _mac(src_mac)
    if vlan is not None:
        eth += struct.pack("!HH", ETHERTYPE_VLAN, ((vlan_pcp & 7) << 13) | (vlan & 0xFFF))
    eth += struct.pack("!H", ethertype)

    frame = eth + bytes(ip_hdr) + bytes(l4)
    if pad and len(frame) < ETH_MIN_LEN:
        frame += b"\x00" * (ETH_MIN_LEN - len(frame))
    return frame


# ----------------------------------------------------------------------
# Parser (reference / output checking)
# ----------------------------------------------------------------------
@dataclass
class ParsedFrame:
    vlan: Optional[int] = None           # VLAN ID if tagged
    ethertype: Optional[int] = None      # inner ethertype
    # IPv4 (None if not IPv4 or truncated)
    ip_version: Optional[int] = None
    ihl: Optional[int] = None
    total_len: Optional[int] = None
    df: Optional[bool] = None
    mf: Optional[bool] = None
    frag_offset: Optional[int] = None
    ttl: Optional[int] = None
    protocol: Optional[int] = None
    ip_csum: Optional[int] = None
    src_ip: Optional[int] = None
    dst_ip: Optional[int] = None
    ip_csum_ok: Optional[bool] = None
    # L4 (None if not TCP/UDP, fragmented, or truncated)
    sport: Optional[int] = None
    dport: Optional[int] = None
    l4_csum: Optional[int] = None
    l4_csum_ok: Optional[bool] = None
    payload: Optional[bytes] = None

    @property
    def is_frag(self) -> bool:
        return bool(self.mf) or bool(self.frag_offset)


def parse_frame(frame: bytes) -> ParsedFrame:
    """Decode a frame as far as possible. Never raises on malformed input;
    fields that can't be decoded are left as None."""
    p = ParsedFrame()
    if len(frame) < 14:
        return p
    off = 12
    (et,) = struct.unpack_from("!H", frame, off)
    if et == ETHERTYPE_VLAN:
        if len(frame) < 18:
            return p
        (tci,) = struct.unpack_from("!H", frame, 14)
        p.vlan = tci & 0xFFF
        (et,) = struct.unpack_from("!H", frame, 16)
        off = 16
    p.ethertype = et
    ip_off = off + 2
    if et != ETHERTYPE_IPV4 or len(frame) < ip_off + 20:
        return p

    (vihl, _tos, p.total_len, _id, ff, p.ttl, p.protocol, p.ip_csum,
     p.src_ip, p.dst_ip) = struct.unpack_from("!BBHHHBBHII", frame, ip_off)
    p.ip_version = vihl >> 4
    p.ihl = vihl & 0xF
    p.df = bool(ff & 0x4000)
    p.mf = bool(ff & 0x2000)
    p.frag_offset = ff & 0x1FFF

    ip_hdr_len = p.ihl * 4
    if p.ihl < 5 or len(frame) < ip_off + ip_hdr_len:
        return p
    p.ip_csum_ok = checksum16(frame[ip_off:ip_off + ip_hdr_len]) == 0

    if p.protocol not in (PROTO_TCP, PROTO_UDP) or p.is_frag:
        return p
    l4_off = ip_off + ip_hdr_len
    l4_end = min(ip_off + p.total_len, len(frame))   # strip Ethernet padding
    l4 = frame[l4_off:l4_end]
    hdr_len = 20 if p.protocol == PROTO_TCP else 8
    if len(l4) < hdr_len:
        return p

    p.sport, p.dport = struct.unpack_from("!HH", l4, 0)
    p.l4_csum = struct.unpack_from("!H", l4, 16 if p.protocol == PROTO_TCP else 6)[0]
    if p.protocol == PROTO_TCP:
        hdr_len = max((l4[12] >> 4) * 4, 20)
    p.payload = bytes(l4[hdr_len:])
    if p.protocol == PROTO_UDP and p.l4_csum == 0:
        p.l4_csum_ok = True                         # checksum not used
    else:
        p.l4_csum_ok = ones_sum16(_pseudo_header(p.src_ip, p.dst_ip, p.protocol, len(l4)) + l4) == 0xFFFF
    return p


# ----------------------------------------------------------------------
# Self-check:  python3 sim/common/pktgen.py
# ----------------------------------------------------------------------
if __name__ == "__main__":
    # Known-answer: IPv4 header example from RFC 1071 / Wikipedia -> 0xB861
    hdr = bytes.fromhex("450000730000400040110000c0a80001c0a800c7")
    assert checksum16(hdr) == 0xB861, hex(checksum16(hdr))

    for proto in ("tcp", "udp"):
        for vlan in (None, 42):
            for n in (0, 1, 100, 1458):
                f = build_frame(proto, vlan=vlan, payload_len=n, payload_seed=n,
                                src_ip="192.168.0.1", sport=1111, dport=2222)
                p = parse_frame(f)
                assert len(f) >= ETH_MIN_LEN
                assert p.vlan == vlan and p.ip_csum_ok and p.l4_csum_ok, (proto, vlan, n, p)
                assert p.src_ip == 0xC0A80001 and (p.sport, p.dport) == (1111, 2222)
                assert p.payload == make_payload(n, n)

    assert not parse_frame(build_frame("tcp", ip_csum=0xDEAD)).ip_csum_ok
    assert not parse_frame(build_frame("udp", l4_csum=0x1234)).l4_csum_ok
    assert parse_frame(build_frame("udp", ihl=7)).ihl == 7
    assert parse_frame(build_frame("udp", ihl=7)).l4_csum_ok
    assert parse_frame(build_frame("tcp", mf=True)).is_frag
    assert parse_frame(build_frame(ethertype=ETHERTYPE_IPV6)).ip_version is None
    print("pktgen self-check OK")

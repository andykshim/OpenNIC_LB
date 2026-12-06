"""Reference model pieces shared by the stage testbenches (lookup onward).

Written from the spec (architecture.md §5), not from the RTL: zlib for the
CRC, Python % for the reduction.
"""

import struct
import zlib

import pktgen

TABLE_SIZE = 65537


def tuple_crc(src_ip: int, dst_ip: int, src_port: int, dst_port: int, proto: int) -> int:
    return zlib.crc32(struct.pack("!IIHHB", src_ip, dst_ip, src_port, dst_port, proto))


def table_idx(frame: bytes) -> int:
    """Maglev table index for a frame. Every frame gets one, LB or not: the
    5-tuple is read from the fixed (VLAN-adjusted) offsets."""
    ip_off = 18 if frame[12:14] == b"\x81\x00" else 14
    proto = frame[ip_off + 9]
    src_ip, dst_ip = struct.unpack_from("!II", frame, ip_off + 12)
    src_port, dst_port = struct.unpack_from("!HH", frame, ip_off + 20)
    return tuple_crc(src_ip, dst_ip, src_port, dst_port, proto) % TABLE_SIZE


def solve_tuple(target_crc: int, src_port: int, dst_port: int, proto: int) -> tuple:
    """(src_ip, dst_ip) whose 5-tuple has CRC == target_crc.

    CRC is affine over GF(2), so treat the 64 IP bits as unknowns and solve
    by Gaussian elimination. (Same method as sim/hash/test_hash.py.)
    """
    base = tuple_crc(0, 0, src_port, dst_port, proto)
    pivots = {}
    for i in range(64):
        bits = 1 << i
        delta = tuple_crc(bits >> 32, bits & 0xFFFFFFFF, src_port, dst_port, proto) ^ base
        while delta:
            top = delta.bit_length() - 1
            if top not in pivots:
                pivots[top] = (delta, bits)
                break
            delta ^= pivots[top][0]
            bits ^= pivots[top][1]

    want, sol = target_crc ^ base, 0
    while want:
        delta, bits = pivots[want.bit_length() - 1]
        want ^= delta
        sol ^= bits

    src_ip, dst_ip = sol >> 32, sol & 0xFFFFFFFF
    assert tuple_crc(src_ip, dst_ip, src_port, dst_port, proto) == target_crc
    return src_ip, dst_ip


# ----------------------------------------------------------------------
# Frame-level rewrite model (moved from sim/rewrite/test_rewrite.py)
# ----------------------------------------------------------------------
def ip_offset(frame: bytes) -> int:
    return 18 if frame[12:14] == b"\x81\x00" else 14


def is_tcp(frame: bytes) -> bool:
    return frame[ip_offset(frame) + 9] == pktgen.PROTO_TCP


def csum_offsets(frame: bytes) -> tuple:
    """(IP checksum offset, L4 checksum offset). Assumes IHL=5."""
    ip_off = ip_offset(frame)
    l4_off = ip_off + 20
    return ip_off + 10, l4_off + (16 if is_tcp(frame) else 6)


def is_lb(frame: bytes) -> bool:
    """Spec-level LB check: IPv4, IHL=5, not a fragment, TCP/UDP, and long
    enough to hold the L4 checksum."""
    ip_off = ip_offset(frame)
    if frame[ip_off - 2:ip_off] != b"\x08\x00" or len(frame) < ip_off + 20:
        return False
    vihl, proto = frame[ip_off], frame[ip_off + 9]
    (ff,) = struct.unpack_from("!H", frame, ip_off + 6)
    if vihl != 0x45 or ff & 0x3FFF or proto not in (pktgen.PROTO_TCP, pktgen.PROTO_UDP):
        return False
    return len(frame) >= csum_offsets(frame)[1] + 2


def expected_frame(frame: bytes, mac: int, ip: int) -> bytes:
    """Frame with the new dst MAC and dst IP. Checksums are left as they were;
    _check masks them and verifies them separately."""
    out = bytearray(frame)
    out[0:6] = mac.to_bytes(6, "big")
    ip_off = ip_offset(frame)
    out[ip_off + 16:ip_off + 20] = ip.to_bytes(4, "big")
    return bytes(out)


def mask_csums(frame: bytes) -> bytes:
    out = bytearray(frame)
    for off in csum_offsets(frame):
        out[off:off + 2] = b"\x00\x00"
    return bytes(out)


def get16(frame: bytes, off: int) -> int:
    return struct.unpack_from("!H", frame, off)[0]

"""cocotb testbench for rtl/parser.sv.

Layout:
  - Reference model : expected_meta(frame)
  - Checker         : check_frame(out, frame, tuser_err)
  - ParserTB        : clock, reset, cocotbext-axi source/sink, metadata
                      monitor, background AXI-S stability checker
  - Tests           : (added one at a time at the bottom of this file)

Byte order: tdata is little-endian by lane, byte 0 of the frame = tdata[7:0].
Frames are handled as Python `bytes` in wire order everywhere in the TB.
"""

import logging
import struct
from dataclasses import dataclass, field

import cocotb
from cocotb.clock import Clock
from cocotb.queue import Queue
from cocotb.triggers import ReadOnly, RisingEdge
from cocotbext.axi import AxiStreamFrame, AxiStreamSink, AxiStreamSource

import pktgen   # sim/common, on PYTHONPATH via Makefile
from onic_axis import OnicAxisBus, err_on_last_beat

CLK_PERIOD_NS = 3.1      # ~322 MHz
BEAT_BYTES = 64          # 512-bit datapath

# Parsed-metadata output ports, sampled on the first beat of each output frame
META_SIGNALS = (
    "is_lb_packet", "is_vlan",
    "src_ip", "dst_ip", "src_port", "dst_port", "protocol",
    "old_dst_ip", "old_ip_checksum", "old_l4_checksum",
)


@dataclass
class OutFrame:
    """One frame as observed on m_axis."""
    data: bytes = b""
    tuser_err: bool = False                           # err seen on any beat
    meta: dict = field(default_factory=dict)          # META_SIGNALS @ first beat
    parsed_valid: list = field(default_factory=list)  # per beat, for alignment checks


# ======================================================================
# Reference model
# ======================================================================
# Written from the parser's spec (header comment of parser.sv), not from its
# implementation:
#   is_vlan      : outer ethertype == 0x8100 (any packet)
#   is_lb_packet : IPv4 ethertype, version 4, IHL 5, not a fragment
#                  (MF clear, offset 0; DF/reserved ignored), TCP or UDP,
#                  and the frame is long enough to hold the L4 checksum
#   other fields : only defined when is_lb_packet = 1. For non-LB packets the
#                  parser latches whatever is at the fixed offsets; downstream
#                  must not use them, so they are not checked.
# The parser reads fixed offsets and ignores IPv4 total_length, so L4 fields
# are read straight from the frame at ip_off + 20.

def expected_meta(frame: bytes) -> dict:
    """Expected parser outputs for one frame (subset of META_SIGNALS)."""
    p = pktgen.parse_frame(frame)
    is_vlan = p.vlan is not None
    exp = {"is_vlan": int(is_vlan), "is_lb_packet": 0}

    ip_off = 18 if is_vlan else 14
    l4_off = ip_off + 20
    # l4_min = L4 bytes needed through the end of the checksum field
    if p.protocol == pktgen.PROTO_TCP:
        csum_off, l4_min = l4_off + 16, 18
    elif p.protocol == pktgen.PROTO_UDP:
        csum_off, l4_min = l4_off + 6, 8
    else:
        return exp

    is_lb = (p.ethertype == pktgen.ETHERTYPE_IPV4
             and p.ip_version == 4
             and p.ihl == 5
             and not p.is_frag
             and len(frame) >= l4_off + l4_min)
    if not is_lb:
        return exp

    sport, dport = struct.unpack_from("!HH", frame, l4_off)
    (l4_csum,) = struct.unpack_from("!H", frame, csum_off)
    exp.update(
        is_lb_packet=1,
        src_ip=p.src_ip, dst_ip=p.dst_ip,
        src_port=sport, dst_port=dport,
        protocol=p.protocol,
        old_dst_ip=p.dst_ip,
        old_ip_checksum=p.ip_csum,
        old_l4_checksum=l4_csum,
    )
    return exp


# ======================================================================
# Checker
# ======================================================================
def check_frame(out: "OutFrame", frame: bytes, tuser_err: bool = False, name: str = ""):
    """Check one output frame against the input frame + reference model.
    Collects all mismatches into one assertion message."""
    errs = []
    tag = f"[{name}] " if name else ""

    if out.data != frame:
        diff = next((i for i, (a, b) in enumerate(zip(out.data, frame)) if a != b),
                    min(len(out.data), len(frame)))
        errs.append(f"data mismatch: len out={len(out.data)} in={len(frame)}, "
                    f"first diff at byte {diff}")

    if out.tuser_err != tuser_err:
        errs.append(f"tuser_err: got {int(out.tuser_err)}, expected {int(tuser_err)}")

    n_beats = -(-len(frame) // BEAT_BYTES)
    exp_pv = [True] + [False] * (n_beats - 1)
    if out.parsed_valid != exp_pv:
        errs.append(f"parsed_valid per beat: got {[int(v) for v in out.parsed_valid]}, "
                    f"expected {[int(v) for v in exp_pv]}")

    for sig, exp in expected_meta(frame).items():
        got = out.meta.get(sig)
        if got != exp:
            errs.append(f"{sig}: got 0x{got:x}, expected 0x{exp:x}")

    if errs:   # explicit raise: avoids pytest-style rewrite dumping the list again
        raise AssertionError(tag + "\n  ".join(["frame check failed:"] + errs))


class ParserTB:
    def __init__(self, dut):
        self.dut = dut
        self.log = dut._log

        Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start()

        self.source = AxiStreamSource(OnicAxisBus.from_prefix(dut, "s_axis"),
                                      dut.clk, dut.rst)
        self.sink = AxiStreamSink(OnicAxisBus.from_prefix(dut, "m_axis"),
                                  dut.clk, dut.rst)
        # Per-frame INFO logs from the library are noisy; raise to DEBUG via
        # tb.set_axis_log_level(logging.INFO) when needed.
        self.set_axis_log_level(logging.WARNING)

        self._meta_q = Queue()   # (meta, parsed_valid list) per output frame
        cocotb.start_soon(self._meta_monitor())
        cocotb.start_soon(self._stall_checker())

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------
    async def reset(self, cycles: int = 5):
        self.dut.rst.value = 1
        for _ in range(cycles):
            await RisingEdge(self.dut.clk)
        self.dut.rst.value = 0
        await RisingEdge(self.dut.clk)

    def set_idle_generator(self, gen=None):
        """Insert idle cycles on s_axis (gen yields True = no tvalid)."""
        self.source.set_pause_generator(gen)

    def set_backpressure_generator(self, gen=None):
        """Deassert m_axis_tready (gen yields True = not ready)."""
        self.sink.set_pause_generator(gen)

    def set_axis_log_level(self, level):
        self.source.log.setLevel(level)
        self.sink.log.setLevel(level)

    # ------------------------------------------------------------------
    # Public API for tests
    # ------------------------------------------------------------------
    async def send(self, frame: bytes, tuser_err: bool = False):
        """Queue a frame for transmission. tuser_err goes on the last beat."""
        tuser = err_on_last_beat(len(frame)) if tuser_err else 0
        await self.source.send(AxiStreamFrame(bytes(frame), tuser=tuser))

    async def recv(self) -> OutFrame:
        """Wait for the next complete frame on m_axis."""
        f = await self.sink.recv()
        meta, pv = await self._meta_q.get()
        tuser = f.tuser if isinstance(f.tuser, list) else [f.tuser or 0]
        return OutFrame(data=bytes(f.tdata), tuser_err=any(tuser),
                        meta=meta, parsed_valid=pv)

    async def wait_cycles(self, n: int):
        for _ in range(n):
            await RisingEdge(self.dut.clk)

    async def run_frames(self, frames, errs=None, names=None):
        """Send all frames, then receive and check each one in order.
        frames: list of bytes; errs: per-frame tuser_err (default all False);
        names: per-frame labels for failure messages.
        Returns the list of OutFrames (for extra test-specific asserts)."""
        errs = errs or [False] * len(frames)
        names = names or [f"frame {i}" for i in range(len(frames))]
        for f, e in zip(frames, errs):
            await self.send(f, tuser_err=e)
        outs = []
        for f, e, n in zip(frames, errs, names):
            out = await self.recv()
            check_frame(out, f, e, n)
            outs.append(out)
        return outs

    # ------------------------------------------------------------------
    # Sideband monitor: parsed_valid + metadata, aligned to m_axis beats
    # ------------------------------------------------------------------
    async def _meta_monitor(self):
        dut = self.dut
        meta, pv = None, []
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            # Values here are what will transfer on the *next* edge
            if dut.rst.value or not (dut.m_axis_tvalid.value and dut.m_axis_tready.value):
                continue
            if not pv:
                meta = {s: int(getattr(dut, s).value) for s in META_SIGNALS}
            pv.append(bool(dut.parsed_valid.value))
            if dut.m_axis_tlast.value:
                self._meta_q.put_nowait((meta, pv))
                meta, pv = None, []

    # ------------------------------------------------------------------
    # Background checker: m_axis must hold steady while stalled
    # ------------------------------------------------------------------
    # AXI-S rule: once tvalid is high it stays high, with tdata/tkeep/tlast/
    # tuser unchanged, until tready. parser.sv also promises parsed_valid and
    # the metadata are held with the stalled beat. Runs in every test; an
    # assertion here fails the running test.
    _STABLE_SIGNALS = ("m_axis_tvalid", "m_axis_tdata", "m_axis_tkeep",
                       "m_axis_tlast", "m_axis_tuser_err", "parsed_valid") + META_SIGNALS

    async def _stall_checker(self):
        dut = self.dut
        held = None    # snapshot of the beat that was stalled last cycle
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            if dut.rst.value:
                held = None
                continue
            if held is not None:
                changed = [s for s in self._STABLE_SIGNALS
                           if getattr(dut, s).value != held[s]]
                assert not changed, f"m_axis changed while stalled: {changed}"
            stalled = dut.m_axis_tvalid.value and not dut.m_axis_tready.value
            held = ({s: getattr(dut, s).value for s in self._STABLE_SIGNALS}
                    if stalled else None)


# ======================================================================
# Tests
# ======================================================================
# Every output frame goes through check_frame (bytes unchanged, tuser_err,
# parsed_valid on first beat only, fields == expected_meta), and the stall
# checker runs in the background of every test.
#
#   1. test_accept          valid frames            -> is_lb = 1
#   2. test_reject          one thing wrong each    -> is_lb = 0
#   3. test_beats_and_flow  (TODO) multi-beat, fake headers in later beats,
#                           back-to-back, backpressure, tuser_err, reset
#   4. test_random          (TODO) random mix of the case tables below with
#                           random idle + backpressure + tuser_err
#
# Case tables are module-level functions so test_random can reuse them.
# IPs/ports use all-distinct bytes so byte-swap / off-by-one-byte errors
# can't pass by coincidence.

B = pktgen.build_frame
FLOW = dict(src_ip="1.2.3.4", dst_ip="5.6.7.8", sport=0x1234, dport=0x5678)
VLANS = (None, 0x123)    # every offset-dependent case runs with and without VLAN


def ip_off(vlan) -> int:
    return 14 if vlan is None else 18


def min_len(proto: str, vlan) -> int:
    """Shortest frame the parser accepts: through the end of the L4 checksum."""
    return ip_off(vlan) + 20 + (18 if proto == "tcp" else 8)


def set_bits(frame: bytes, idx: int, mask: int) -> bytes:
    """OR `mask` into byte `idx` (no checksum fix-up; the parser doesn't check)."""
    f = bytearray(frame)
    f[idx] |= mask
    return bytes(f)


def accept_cases() -> dict:
    """{name: frame} that must give is_lb_packet = 1."""
    c = {}
    for p in ("tcp", "udp"):
        for v in VLANS:
            t = f"{p} vlan={v}"
            c[t] = B(p, vlan=v, **FLOW)
            # Parser doesn't verify checksums; old_*_checksum = the bad values
            c[f"{t} bad csums"] = B(p, vlan=v, ip_csum=0xDEAD, l4_csum=0xBEEF, **FLOW)
            # DF and the reserved flag bit say nothing about fragmentation
            c[f"{t} df=0"] = B(p, vlan=v, df=False, **FLOW)
            c[f"{t} reserved bit"] = set_bits(B(p, vlan=v, **FLOW), ip_off(v) + 6, 0x80)
            # Exactly long enough (unpadded, cut right after the L4 checksum)
            c[f"{t} min len {min_len(p, v)}"] = B(p, vlan=v, pad=False, **FLOW)[:min_len(p, v)]
    return c


def reject_cases() -> dict:
    """{name: frame} that must give is_lb_packet = 0. Each changes ONE thing
    from a valid frame, so a pass shows that specific check rejected it."""
    c = {}
    # Non-IPv4 ethertype (rest of the frame is a valid IPv4/TCP header)
    for v in VLANS:
        c[f"ipv6 vlan={v}"] = B("tcp", vlan=v, ethertype=pktgen.ETHERTYPE_IPV6, **FLOW)
        c[f"arp vlan={v}"] = B("tcp", vlan=v, ethertype=pktgen.ETHERTYPE_ARP, **FLOW)

    # QinQ: second tag in front of a valid VLAN frame. Parser handles one tag,
    # so the inner ethertype it sees is 0x8100. With an 0x88a8 outer tag
    # is_vlan = 0 (checked via expected_meta).
    tagged = B("tcp", vlan=0x123, **FLOW)
    c["qinq 8100"] = tagged[:12] + bytes.fromhex("81000005") + tagged[12:]
    c["qinq 88a8"] = tagged[:12] + bytes.fromhex("88a80005") + tagged[12:]

    for v in VLANS:
        # Ethertype 0x0800 but IP version != 4 (first IP byte 0x65, 0x05)
        for ver in (6, 0):
            c[f"version {ver} vlan={v}"] = B("tcp", ip_version=ver, vlan=v, **FLOW)
        # IHL != 5: options (6, 15) and malformed (4, 0)
        for ihl in (6, 15, 4, 0):
            c[f"ihl {ihl} vlan={v}"] = B("udp", ihl=ihl, vlan=v, **FLOW)
        # Not TCP/UDP: ICMP, GRE, and neighbours of 6 / 17 (off-by-one compare)
        for p in (pktgen.PROTO_ICMP, 0, 5, 7, 16, 18, 47, 255):
            c[f"proto {p} vlan={v}"] = B(p, vlan=v, payload_len=20, **FLOW)
        # Fragments: first (MF), last (offset), middle (both)
        c[f"frag first vlan={v}"] = B("udp", vlan=v, mf=True, **FLOW)
        c[f"frag last vlan={v}"] = B("udp", vlan=v, frag_offset=100, **FLOW)
        c[f"frag middle vlan={v}"] = B("udp", vlan=v, mf=True, frag_offset=100, **FLOW)
        # One byte too short to hold the L4 checksum
        for p in ("tcp", "udp"):
            n = min_len(p, v) - 1
            c[f"{p} short {n} vlan={v}"] = B(p, vlan=v, pad=False, **FLOW)[:n]
    return c


@cocotb.test()
async def test_accept(dut):
    tb = ParserTB(dut)
    await tb.reset()
    cases = accept_cases()
    outs = await tb.run_frames(list(cases.values()), names=list(cases))
    for name, out in zip(cases, outs):
        assert out.meta["is_lb_packet"] == 1, f"[{name}] expected is_lb_packet = 1"

    # Independent check of the reference model: first case (TCP, no VLAN)
    # spelled out by hand, so a bug in expected_meta() can't hide an RTL bug.
    frame, m = cases["tcp vlan=None"], outs[0].meta
    assert m["is_vlan"] == 0
    assert m["src_ip"] == 0x01020304
    assert m["dst_ip"] == 0x05060708
    assert m["src_port"] == 0x1234
    assert m["dst_port"] == 0x5678
    assert m["protocol"] == 6
    assert m["old_dst_ip"] == 0x05060708
    assert m["old_ip_checksum"] == int.from_bytes(frame[24:26], "big")   # IP csum @ 24-25
    assert m["old_l4_checksum"] == int.from_bytes(frame[50:52], "big")   # TCP csum @ 50-51


@cocotb.test()
async def test_reject(dut):
    tb = ParserTB(dut)
    await tb.reset()
    cases = reject_cases()
    outs = await tb.run_frames(list(cases.values()), names=list(cases))
    for name, out in zip(cases, outs):
        assert out.meta["is_lb_packet"] == 0, f"[{name}] expected is_lb_packet = 0"

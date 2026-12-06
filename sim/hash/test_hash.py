"""cocotb testbench for rtl/hash.sv.

The DUT is tb_top.sv (real parser -> hash), so every test sends whole frames.
parser.sv has its own bench in sim/parser; this one checks what hash adds.

Layout:
  - Reference model : tuple_crc(...), expected_meta(frame)
  - Tuple solver    : solve_tuple(crc), for hitting exact CRC values
  - HashTB          : clock, reset, cocotbext-axi source/sink, per-beat
                      metadata monitor, background stall checker
  - Tests           : at the bottom of this file

Byte order: tdata is little-endian by lane, byte 0 of the frame = tdata[7:0].
Frames are handled as Python `bytes` in wire order everywhere in the TB.
"""

import logging
import random
import struct
import zlib
from dataclasses import dataclass

import cocotb
from cocotb.clock import Clock
from cocotb.queue import Queue
from cocotb.triggers import ReadOnly, RisingEdge
from cocotbext.axi import AxiStreamFrame, AxiStreamSink, AxiStreamSource

import pktgen   # sim/common, on PYTHONPATH via Makefile
from onic_axis import OnicAxisBus, err_on_last_beat, random_pause

CLK_PERIOD_NS = 3.1      # ~322 MHz
BEAT_BYTES = 64          # 512-bit datapath
TABLE_SIZE = 65537

# m_meta fields (flattened by tb_top.sv), sampled on every output beat
META_SIGNALS = (
    "is_lb_packet", "is_vlan", "protocol",
    "old_dst_ip", "old_ip_checksum", "old_l4_checksum", "table_idx",
)


@dataclass
class Beat:
    """One beat as observed on m_axis."""
    parsed_valid: bool
    meta: dict


# ======================================================================
# Reference model
# ======================================================================
# Written from the spec, not from hash.sv: zlib for the CRC and Python's % for
# the reduction, so neither shares the RTL's bit loop or its lo - hi trick.
#
# Every packet gets an index, including non-LB packets, so the 5-tuple is read
# from the fixed offsets whatever the frame holds. Test frames must be long
# enough to cover those offsets.
#
# is_lb_packet and old_l4_checksum are not modeled: they are parser outputs
# that sim/parser already checks. Here they only have to stay stable.

def tuple_crc(src_ip: int, dst_ip: int, src_port: int, dst_port: int, proto: int) -> int:
    return zlib.crc32(struct.pack("!IIHHB", src_ip, dst_ip, src_port, dst_port, proto))


def expected_meta(frame: bytes) -> dict:
    """Expected m_meta fields for one frame (subset of META_SIGNALS)."""
    is_vlan = frame[12:14] == b"\x81\x00"
    ip_off = 18 if is_vlan else 14
    l4_off = ip_off + 20

    proto = frame[ip_off + 9]
    (ip_csum,) = struct.unpack_from("!H", frame, ip_off + 10)
    src_ip, dst_ip = struct.unpack_from("!II", frame, ip_off + 12)
    src_port, dst_port = struct.unpack_from("!HH", frame, l4_off)

    return {
        "is_vlan": int(is_vlan),
        "protocol": proto,
        "old_dst_ip": dst_ip,
        "old_ip_checksum": ip_csum,
        "table_idx": tuple_crc(src_ip, dst_ip, src_port, dst_port, proto) % TABLE_SIZE,
    }


# ======================================================================
# Tuple solver
# ======================================================================
def solve_tuple(target: int, src_port: int, dst_port: int, proto: int) -> tuple:
    """Find (src_ip, dst_ip) whose 5-tuple has CRC == target.

    Random tuples almost never land on the mod edge cases (one CRC in 2^32
    each). CRC is affine over GF(2): crc(a ^ b) ^ crc(0) = (crc(a) ^ crc(0)) ^
    (crc(b) ^ crc(0)). So treat the 64 IP bits as unknowns and solve by
    Gaussian elimination, keyed on each CRC delta's top bit.
    """
    base = tuple_crc(0, 0, src_port, dst_port, proto)

    pivots = {}    # top bit of CRC delta -> (CRC delta, IP bits that produce it)
    for i in range(64):
        ip_bits = 1 << i
        delta = tuple_crc(ip_bits >> 32, ip_bits & 0xFFFFFFFF,
                          src_port, dst_port, proto) ^ base
        while delta:
            top = delta.bit_length() - 1
            if top not in pivots:
                pivots[top] = (delta, ip_bits)
                break
            delta ^= pivots[top][0]
            ip_bits ^= pivots[top][1]

    want = target ^ base
    solution = 0
    while want:
        delta, ip_bits = pivots[want.bit_length() - 1]
        want ^= delta
        solution ^= ip_bits

    src_ip, dst_ip = solution >> 32, solution & 0xFFFFFFFF
    assert tuple_crc(src_ip, dst_ip, src_port, dst_port, proto) == target
    return src_ip, dst_ip


# ======================================================================
# Testbench
# ======================================================================
class HashTB:
    def __init__(self, dut):
        self.dut = dut

        Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start()

        self.source = AxiStreamSource(OnicAxisBus.from_prefix(dut, "s_axis"),
                                      dut.clk, dut.rst)
        self.sink = AxiStreamSink(OnicAxisBus.from_prefix(dut, "m_axis"),
                                  dut.clk, dut.rst)
        self.source.log.setLevel(logging.WARNING)
        self.sink.log.setLevel(logging.WARNING)

        self._beat_q = Queue()      # list of Beat per output frame
        self.cycle = 0
        self.first_beat_cycle = None
        self.last_beat_cycle = None
        self.stall_cycles = 0

        cocotb.start_soon(self._beat_monitor())
        cocotb.start_soon(self._stall_checker())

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

    async def send(self, frame: bytes, tuser_err: bool = False):
        """Queue a frame for transmission. tuser_err goes on the last beat."""
        tuser = err_on_last_beat(len(frame)) if tuser_err else 0
        await self.source.send(AxiStreamFrame(bytes(frame), tuser=tuser))

    async def run_frames(self, frames, errs=None):
        """Send all frames, then receive and check each one in order.
        Returns the list of Beat lists (for extra test-specific asserts)."""
        errs = errs or [False] * len(frames)
        for frame, err in zip(frames, errs):
            await self.send(frame, tuser_err=err)

        results = []
        for i, (frame, err) in enumerate(zip(frames, errs)):
            out = await self.sink.recv()
            beats = await self._beat_q.get()
            self._check_frame(out, beats, frame, err, f"frame {i}")
            results.append(beats)
        return results

    def _check_frame(self, out, beats, frame, tuser_err, name):
        """Collects all mismatches into one assertion message."""
        errs = []

        if bytes(out.tdata) != bytes(frame):
            errs.append(f"data mismatch: len out={len(out.tdata)} in={len(frame)}")

        tuser = out.tuser if isinstance(out.tuser, list) else [out.tuser or 0]
        if any(tuser) != tuser_err:
            errs.append(f"tuser_err: got {int(any(tuser))}, expected {int(tuser_err)}")

        n_beats = -(-len(frame) // BEAT_BYTES)
        exp_pv = [True] + [False] * (n_beats - 1)
        got_pv = [b.parsed_valid for b in beats]
        if got_pv != exp_pv:
            errs.append(f"parsed_valid per beat: got {got_pv}, expected {exp_pv}")

        # Metadata is held for the whole packet, so check every beat
        exp = expected_meta(frame)
        for n, beat in enumerate(beats):
            if beat.meta != beats[0].meta:
                errs.append(f"metadata moved on beat {n}")
            for sig, val in exp.items():
                if beat.meta[sig] != val:
                    errs.append(f"beat {n} {sig}: got 0x{beat.meta[sig]:x}, expected 0x{val:x}")

        if errs:
            raise AssertionError(f"[{name}] " + "\n  ".join(["frame check failed:"] + errs))

    # ------------------------------------------------------------------
    # Sideband monitor: metadata on every m_axis beat
    # ------------------------------------------------------------------
    async def _beat_monitor(self):
        dut = self.dut
        beats = []
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            self.cycle += 1
            # Values here are what will transfer on the *next* edge
            if dut.rst.value or not (dut.m_axis_tvalid.value and dut.m_axis_tready.value):
                continue
            if self.first_beat_cycle is None:
                self.first_beat_cycle = self.cycle
            self.last_beat_cycle = self.cycle

            beats.append(Beat(bool(dut.parsed_valid.value),
                              {s: int(getattr(dut, s).value) for s in META_SIGNALS}))
            if dut.m_axis_tlast.value:
                self._beat_q.put_nowait(beats)
                beats = []

    # ------------------------------------------------------------------
    # Background checker: m_axis and m_meta must hold steady while stalled
    # ------------------------------------------------------------------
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
            if stalled:
                self.stall_cycles += 1
            held = ({s: getattr(dut, s).value for s in self._STABLE_SIGNALS}
                    if stalled else None)


# ======================================================================
# Tests
# ======================================================================
# Every output frame goes through _check_frame (bytes unchanged, tuser_err,
# parsed_valid on first beat only, fields == expected_meta on every beat), and
# the stall checker runs in the background of every test.
#
#   1. test_known_vector    one frame, tuple bytes written out by hand
#   2. test_mod_corners     CRCs forced onto the mod 65537 edge cases
#   3. test_random          random frames, idle + backpressure + tuser_err
#   4. test_line_rate       one-beat frames back to back, one per cycle

B = pktgen.build_frame
PORTS = dict(sport=0x1234, dport=0x5678)


def random_frame(rng: random.Random) -> bytes:
    """Random flow. Two in five are non-LB, which must still get an index."""
    kwargs = dict(
        src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
        sport=rng.getrandbits(16), dport=rng.getrandbits(16),
        vlan=rng.choice([None, None, 0x123]),
        payload_len=rng.choice([20, 30, 100, 200, 1400]),
    )
    kind = rng.randrange(5)
    if kind == 0:
        kwargs["mf"] = True              # fragment
    elif kind == 1:
        kwargs["ethertype"] = 0x0806     # not IPv4
    return B(rng.choice(["tcp", "udp"]), **kwargs)


@cocotb.test()
async def test_known_vector(dut):
    """Tuple bytes spelled out, so a wrong field order in the model can't hide."""
    tb = HashTB(dut)
    await tb.reset()

    frame = B("udp", src_ip="1.2.3.4", dst_ip="5.6.7.8", payload_len=30, **PORTS)
    (beats,) = await tb.run_frames([frame])

    crc = zlib.crc32(bytes([1, 2, 3, 4, 5, 6, 7, 8, 0x12, 0x34, 0x56, 0x78, 17]))
    assert beats[0].meta["table_idx"] == crc % TABLE_SIZE


@cocotb.test()
async def test_mod_corners(dut):
    """Each edge of lo - hi, with the expected index written out by hand."""
    tb = HashTB(dut)
    await tb.reset()

    cases = {            # crc: index
        0x00000000: 0,       # lo == hi == 0
        0xFFFFFFFF: 0,       # lo == hi, both maximum
        0x12341234: 0,       # lo == hi
        0x00010001: 0,       # 65537 itself
        0x00010002: 1,       # smallest non-zero with hi != 0
        0xFFFF0000: 2,       # most negative lo - hi: smallest wrapped index
        0x0000FFFF: 65535,   # largest lo - hi with no wrap
        0x00010000: 65536,   # lo - hi = -1: largest index, needs bit 16
        0x00020001: 65536,   # lo - hi = -1 again, with hi > 1
    }

    frames = []
    for crc, index in cases.items():
        assert crc % TABLE_SIZE == index
        src_ip, dst_ip = solve_tuple(crc, PORTS["sport"], PORTS["dport"], pktgen.PROTO_TCP)
        frames.append(B("tcp", src_ip=src_ip, dst_ip=dst_ip, payload_len=20, **PORTS))

    results = await tb.run_frames(frames)
    for beats, index in zip(results, cases.values()):
        assert beats[0].meta["table_idx"] == index


@cocotb.test()
async def test_random(dut):
    """Mixed traffic with idle cycles on s_axis and stalls on m_axis."""
    tb = HashTB(dut)
    await tb.reset()
    rng = random.Random(1)

    tb.set_idle_generator(random_pause(0.3, seed=1))
    tb.set_backpressure_generator(random_pause(0.5, seed=2))

    frames = [random_frame(rng) for _ in range(400)]
    await tb.run_frames(frames, [rng.random() < 0.2 for _ in frames])

    assert tb.stall_cycles > 100, "backpressure never exercised the stall checker"


@cocotb.test()
async def test_line_rate(dut):
    """One-beat frames back to back must come out one per cycle."""
    tb = HashTB(dut)
    await tb.reset()
    rng = random.Random(3)

    frames = [B("tcp", src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32), payload_len=6)
              for _ in range(200)]
    assert all(len(f) <= BEAT_BYTES for f in frames)

    await tb.run_frames(frames)

    cycles = tb.last_beat_cycle - tb.first_beat_cycle + 1
    assert cycles == len(frames), f"{len(frames)} frames took {cycles} cycles"

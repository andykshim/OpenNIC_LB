"""cocotb testbench for rtl/lookup.sv (MVP).

The DUT is tb_top.sv (parser -> hash -> lookup), so every test sends whole
frames and the real hash computes table_idx. sim/parser and sim/hash check
those stages. This bench checks what lookup adds: backend_idx, be_valid,
new_dst_mac and new_dst_ip, with the beat passing through unchanged.

Layout:
  - Reference model : expected_idx(frame), plus Python copies of both tables
  - LookupTB        : clk + cfg_clk, table writers, AXI-S source/sink,
                      per-beat metadata monitor, background stall checker
  - Tests           : at the bottom of this file

tuple_crc, solve_tuple and random_frame are copied from sim/hash/test_hash.py.
Move them to sim/common if a third bench needs them.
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

CLK_PERIOD_NS = 3.1      # ~322 MHz datapath
CFG_PERIOD_NS = 8.0      # 125 MHz, like AXI-Lite; unrelated to clk on purpose
BEAT_BYTES = 64
TABLE_SIZE = 65537
N_BACKENDS = 256

# m_meta fields (flattened by tb_top.sv), sampled on every output beat
META_SIGNALS = ("table_idx", "backend_idx", "be_valid", "new_dst_mac", "new_dst_ip")


@dataclass
class Beat:
    """One beat as observed on m_axis."""
    parsed_valid: bool
    meta: dict


# ======================================================================
# Reference model
# ======================================================================
def tuple_crc(src_ip: int, dst_ip: int, src_port: int, dst_port: int, proto: int) -> int:
    return zlib.crc32(struct.pack("!IIHHB", src_ip, dst_ip, src_port, dst_port, proto))


def expected_idx(frame: bytes) -> int:
    """Table index hash should give this frame (fixed offsets, any frame)."""
    ip_off = 18 if frame[12:14] == b"\x81\x00" else 14
    proto = frame[ip_off + 9]
    src_ip, dst_ip = struct.unpack_from("!II", frame, ip_off + 12)
    src_port, dst_port = struct.unpack_from("!HH", frame, ip_off + 20)
    return tuple_crc(src_ip, dst_ip, src_port, dst_port, proto) % TABLE_SIZE


def solve_tuple(target: int, src_port: int, dst_port: int, proto: int) -> tuple:
    """Find (src_ip, dst_ip) whose 5-tuple has CRC == target.
    See sim/hash/test_hash.py for how this works."""
    base = tuple_crc(0, 0, src_port, dst_port, proto)

    pivots = {}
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
class LookupTB:
    def __init__(self, dut):
        self.dut = dut

        Clock(dut.clk, CLK_PERIOD_NS, unit="ns").start()
        Clock(dut.cfg_clk, CFG_PERIOD_NS, unit="ns").start()

        self.source = AxiStreamSource(OnicAxisBus.from_prefix(dut, "s_axis"),
                                      dut.clk, dut.rst)
        self.sink = AxiStreamSink(OnicAxisBus.from_prefix(dut, "m_axis"),
                                  dut.clk, dut.rst)
        self.source.log.setLevel(logging.WARNING)
        self.sink.log.setLevel(logging.WARNING)

        for sig in ("tbl_wr_en", "tbl_wr_addr", "tbl_wr_data", "be_wr_en",
                    "be_wr_addr", "be_wr_valid", "be_wr_mac", "be_wr_ip"):
            getattr(dut, sig).value = 0

        # Python copies of the tables. The RTL starts both at zero, so an
        # unwritten entry means backend 0, and an unwritten backend is all zero.
        self.tbl = {}          # table_idx  -> backend_idx
        self.be = {}           # backend_idx -> (valid, mac, ip)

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
        self.source.set_pause_generator(gen)

    def set_backpressure_generator(self, gen=None):
        self.sink.set_pause_generator(gen)

    # ------------------------------------------------------------------
    # Table writes (cfg_clk domain)
    # ------------------------------------------------------------------
    async def write_table(self, idx: int, backend: int):
        dut = self.dut
        await RisingEdge(dut.cfg_clk)
        dut.tbl_wr_addr.value = idx
        dut.tbl_wr_data.value = backend
        dut.tbl_wr_en.value = 1
        await RisingEdge(dut.cfg_clk)
        dut.tbl_wr_en.value = 0
        self.tbl[idx] = backend

    async def write_backend(self, backend: int, valid: bool, mac: bytes, ip: int):
        """mac is 6 bytes in wire order; ip is an int."""
        dut = self.dut
        mac_int = int.from_bytes(mac, "big")     # [47:40] = first byte
        await RisingEdge(dut.cfg_clk)
        dut.be_wr_addr.value = backend
        dut.be_wr_valid.value = int(valid)
        dut.be_wr_mac.value = mac_int
        dut.be_wr_ip.value = ip
        dut.be_wr_en.value = 1
        await RisingEdge(dut.cfg_clk)
        dut.be_wr_en.value = 0
        self.be[backend] = (int(valid), mac_int, ip)

    async def settle(self):
        """Let the last cfg write land before traffic reads the tables."""
        for _ in range(4):
            await RisingEdge(self.dut.clk)

    def expected_meta(self, frame: bytes) -> dict:
        idx = expected_idx(frame)
        backend = self.tbl.get(idx, 0)
        valid, mac, ip = self.be.get(backend, (0, 0, 0))
        return {"table_idx": idx, "backend_idx": backend, "be_valid": valid,
                "new_dst_mac": mac, "new_dst_ip": ip}

    # ------------------------------------------------------------------
    # Send and check
    # ------------------------------------------------------------------
    async def run_frames(self, frames, errs=None):
        """Send all frames, then receive and check each one in order.
        Expected values come from the table models as they are now."""
        errs = errs or [False] * len(frames)
        for frame, err in zip(frames, errs):
            tuser = err_on_last_beat(len(frame)) if err else 0
            await self.source.send(AxiStreamFrame(bytes(frame), tuser=tuser))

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

        # The index is held for the whole packet, so every beat gets the
        # same lookup result
        exp = self.expected_meta(frame)
        for n, beat in enumerate(beats):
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
        held = None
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
# parsed_valid on first beat only, lookup fields == table models on every
# beat), and the stall checker runs in the background of every test.
#
#   1. test_basic           directed frames, one invalid backend, one unmapped
#   2. test_table_update    indices 0/1000/65535/65536, then reprogram
#   3. test_random_stalls   random frames, idle + backpressure + tuser_err
#   4. test_line_rate       one-beat frames back to back, one per cycle

B = pktgen.build_frame
PORTS = dict(sport=0x1234, dport=0x5678)


def mac(n: int) -> bytes:
    """Distinct, recognizable MAC per backend: 02:00:00:00:00:nn."""
    return bytes([0x02, 0x00, 0x00, 0x00, (n >> 8) & 0xFF, n & 0xFF])


def ip(n: int) -> int:
    """Backend IP 10.1.x.y."""
    return 0x0A010000 | (n & 0xFFFF)


def random_frame(rng: random.Random) -> bytes:
    """Random flow. Two in five are non-LB, which still get a lookup."""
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


def frame_at(idx: int, proto: str = "tcp", **kwargs) -> bytes:
    """A frame whose 5-tuple hashes to table index idx."""
    proto_num = pktgen.PROTO_TCP if proto == "tcp" else pktgen.PROTO_UDP
    src_ip, dst_ip = solve_tuple(idx, PORTS["sport"], PORTS["dport"], proto_num)
    frame = B(proto, src_ip=src_ip, dst_ip=dst_ip, payload_len=20, **PORTS, **kwargs)
    assert expected_idx(frame) == idx
    return frame


@cocotb.test()
async def test_basic(dut):
    """A few hand-picked frames: valid backends, an invalid one, an unmapped
    index (backend 0, never written), a non-LB frame and a multi-beat frame."""
    tb = LookupTB(dut)
    await tb.reset()

    await tb.write_backend(1, True, mac(1), ip(1))
    await tb.write_backend(2, False, mac(2), ip(2))    # inactive
    await tb.write_backend(3, True, mac(3), ip(3))

    frames = [
        B("tcp", src_ip="1.2.3.4", dst_ip="5.6.7.8", payload_len=20, **PORTS),
        B("udp", src_ip="9.9.9.9", dst_ip="5.6.7.8", payload_len=30, **PORTS),
        B("tcp", src_ip="1.1.1.1", dst_ip="5.6.7.8", payload_len=200, vlan=0x10, **PORTS),
        B("tcp", src_ip="2.2.2.2", dst_ip="5.6.7.8", payload_len=20,
          ethertype=0x0806, **PORTS),                  # non-LB, still looked up
        B("tcp", src_ip="3.3.3.3", dst_ip="5.6.7.8", payload_len=20, **PORTS),  # unmapped
    ]
    for frame, backend in zip(frames, [1, 2, 3, 3]):
        await tb.write_table(expected_idx(frame), backend)
    await tb.settle()

    results = await tb.run_frames(frames)

    # Spot-check the model itself on the first frame
    assert results[0][0].meta["new_dst_mac"] == int.from_bytes(mac(1), "big")
    assert results[1][0].meta["be_valid"] == 0
    assert results[4][0].meta["backend_idx"] == 0


@cocotb.test()
async def test_table_update(dut):
    """Index edges, then reprogramming. Entry 0 and entry 65536 hold different
    backends, so a broken bit-16 select or a write to 65536 that aliases onto
    entry 0 shows up."""
    tb = LookupTB(dut)
    await tb.reset()

    for n in range(1, 9):
        await tb.write_backend(n, True, mac(n), ip(n))

    idxs = [0, 1000, 65535, 65536]
    frames = [frame_at(i) for i in idxs]

    for i, backend in zip(idxs, [1, 2, 3, 4]):
        await tb.write_table(i, backend)
    await tb.settle()
    await tb.run_frames(frames)

    # Repoint 1000 and 65536; 0 and 65535 must not change
    await tb.write_table(1000, 5)
    await tb.write_table(65536, 6)
    await tb.settle()
    results = await tb.run_frames(frames)
    assert [r[0].meta["backend_idx"] for r in results] == [1, 5, 3, 6]

    # Take backend 6 out of service: the 65536 flow goes invalid, others stay
    await tb.write_backend(6, False, mac(6), ip(6))
    await tb.settle()
    results = await tb.run_frames(frames)
    assert [r[0].meta["be_valid"] for r in results] == [1, 1, 1, 0]


@cocotb.test()
async def test_random_stalls(dut):
    """300 random frames over 256 backends, with idle cycles on s_axis and
    stalls on m_axis."""
    tb = LookupTB(dut)
    await tb.reset()
    rng = random.Random(1)

    for n in range(N_BACKENDS):
        await tb.write_backend(n, rng.random() > 0.1, mac(n), rng.getrandbits(32))

    frames = [random_frame(rng) for _ in range(300)]
    # Only write the entries these frames hit; the rest stay backend 0
    for idx in {expected_idx(f) for f in frames}:
        await tb.write_table(idx, rng.randrange(N_BACKENDS))
    await tb.settle()

    tb.set_idle_generator(random_pause(0.3, seed=1))
    tb.set_backpressure_generator(random_pause(0.5, seed=2))
    await tb.run_frames(frames, [rng.random() < 0.2 for _ in frames])

    assert tb.stall_cycles > 100, "backpressure never exercised the stall checker"


@cocotb.test()
async def test_line_rate(dut):
    """One-beat frames back to back must come out one per cycle."""
    tb = LookupTB(dut)
    await tb.reset()
    rng = random.Random(3)

    for n in range(4):
        await tb.write_backend(n, True, mac(n), ip(n))

    frames = [B("tcp", src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32), payload_len=6)
              for _ in range(200)]
    assert all(len(f) <= BEAT_BYTES for f in frames)
    for idx in {expected_idx(f) for f in frames}:
        await tb.write_table(idx, rng.randrange(4))
    await tb.settle()

    await tb.run_frames(frames)

    cycles = tb.last_beat_cycle - tb.first_beat_cycle + 1
    assert cycles == len(frames), f"{len(frames)} frames took {cycles} cycles"

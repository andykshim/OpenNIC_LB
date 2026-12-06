"""cocotb testbench for rtl/lb_pipeline.sv (MVP).

The stage benches already cover parsing, hashing, lookup and rewrite in
detail. This one checks what the top level adds:

  - frames come out right end to end (same frame check as sim/rewrite)
  - latency is 7 cycles, throughput one beat per cycle
  - no corruption under random idle + backpressure
  - counters: PKT / LB / BYPASS / NO_BACKEND / ERR, and cnt_clr
  - enable = 0 passes everything through; a toggle never splits a packet

Tables are written through the raw lookup write ports (no AXI-Lite slave yet).
"""

import logging
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge
from cocotbext.axi import AxiStreamFrame, AxiStreamSink, AxiStreamSource

import pktgen
from lb_model import expected_frame, is_lb, mask_csums, table_idx
from onic_axis import OnicAxisBus, err_on_last_beat, random_pause

CLK_PERIOD_NS = 3.1
CFG_PERIOD_NS = 8.0
BEAT_BYTES = 64
LATENCY = 7          # parser 1 + hash 1 + lookup 3 + rewrite 2
B = pktgen.build_frame

COUNTERS = ("pkt", "lb", "bypass", "no_backend", "err")


class PipelineTB:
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
                    "be_wr_addr", "be_wr_valid", "be_wr_mac", "be_wr_ip", "cnt_clr"):
            getattr(dut, sig).value = 0
        dut.enable.value = 1

        self.tbl = {}          # table_idx  -> backend_idx
        self.be = {}           # backend_idx -> (valid, mac, ip)
        self.exp_cnt = dict.fromkeys(COUNTERS, 0)

        # Handshake cycle log: (cycle, is_first_beat) for s and m sides
        self.cycle = 0
        self.s_first = []      # cycles of input first-beat handshakes
        self.m_first = []      # cycles of output first-beat handshakes
        self.m_beats = []      # cycles of every output beat
        cocotb.start_soon(self._monitor())

    async def reset(self, cycles: int = 5):
        self.dut.rst.value = 1
        for _ in range(cycles):
            await RisingEdge(self.dut.clk)
        self.dut.rst.value = 0
        await RisingEdge(self.dut.clk)

    # ------------------------------------------------------------------
    # Tables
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

    async def write_backend(self, backend: int, valid: bool, mac: int, ip: int):
        dut = self.dut
        await RisingEdge(dut.cfg_clk)
        dut.be_wr_addr.value = backend
        dut.be_wr_valid.value = int(valid)
        dut.be_wr_mac.value = mac
        dut.be_wr_ip.value = ip
        dut.be_wr_en.value = 1
        await RisingEdge(dut.cfg_clk)
        dut.be_wr_en.value = 0
        self.be[backend] = (bool(valid), mac, ip)

    async def settle(self, cycles: int = 4):
        for _ in range(cycles):
            await RisingEdge(self.dut.clk)

    def backend_for(self, frame: bytes) -> tuple:
        return self.be.get(self.tbl.get(table_idx(frame), 0), (False, 0, 0))

    # ------------------------------------------------------------------
    # Model
    # ------------------------------------------------------------------
    def classify(self, frame: bytes, enabled: bool = True) -> str:
        if not (enabled and is_lb(frame)):
            return "bypass"
        return "lb" if self.backend_for(frame)[0] else "no_backend"

    def expected(self, frame: bytes, cls: str) -> bytes:
        if cls != "lb":
            return frame
        _, mac, ip = self.backend_for(frame)
        return expected_frame(frame, mac, ip)

    def check_frame(self, out: bytes, frame: bytes, cls: str, name: str):
        exp = self.expected(frame, cls)
        assert len(out) == len(frame), f"[{name}] length {len(out)} != {len(frame)}"
        if cls != "lb":
            assert out == frame, f"[{name}] {cls} frame modified"
            return
        assert mask_csums(out) == mask_csums(exp), f"[{name}] rewritten bytes wrong"
        p = pktgen.parse_frame(out)
        assert p.ip_csum_ok and p.l4_csum_ok, f"[{name}] bad checksum after rewrite"

    def count(self, cls: str, err: bool):
        if err:
            self.exp_cnt["err"] += 1
        else:
            self.exp_cnt["pkt"] += 1
            self.exp_cnt[cls] += 1

    def read_counters(self) -> dict:
        return {c: int(getattr(self.dut, f"cnt_{c}").value) for c in COUNTERS}

    async def check_counters(self):
        await self.settle(2)
        got = self.read_counters()
        assert got == self.exp_cnt, f"counters: got {got}, expected {self.exp_cnt}"

    # ------------------------------------------------------------------
    # Traffic
    # ------------------------------------------------------------------
    async def run_frames(self, frames, errs=None, enabled=True):
        """Send all frames, receive and check each in order, update the
        expected counters. Tables and enable must not change while this runs."""
        errs = errs or [False] * len(frames)
        for frame, err in zip(frames, errs):
            tuser = err_on_last_beat(len(frame)) if err else 0
            await self.source.send(AxiStreamFrame(bytes(frame), tuser=tuser))

        outs = []
        for i, (frame, err) in enumerate(zip(frames, errs)):
            out = await self.sink.recv()
            tuser = out.tuser if isinstance(out.tuser, list) else [out.tuser or 0]
            assert any(tuser) == err, f"[frame {i}] tuser_err {any(tuser)} != {err}"
            cls = self.classify(frame, enabled)
            self.check_frame(bytes(out.tdata), frame, cls, f"frame {i}")
            self.count(cls, err)
            outs.append(bytes(out.tdata))
        return outs

    async def _monitor(self):
        dut = self.dut
        s_in_pkt = m_in_pkt = False
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            self.cycle += 1
            if dut.rst.value:
                s_in_pkt = m_in_pkt = False
                continue
            if dut.s_axis_tvalid.value and dut.s_axis_tready.value:
                if not s_in_pkt:
                    self.s_first.append(self.cycle)
                s_in_pkt = not dut.s_axis_tlast.value
            if dut.m_axis_tvalid.value and dut.m_axis_tready.value:
                self.m_beats.append(self.cycle)
                if not m_in_pkt:
                    self.m_first.append(self.cycle)
                m_in_pkt = not dut.m_axis_tlast.value


# ======================================================================
# Tests
# ======================================================================
#   1. test_basic          hand-picked mix, every counter class, cnt_clr
#   2. test_line_rate      back to back, no stalls: 7-cycle latency,
#                          one beat per cycle
#   3. test_backpressure   300 random frames, random idle + stalls
#   4. test_enable         enable = 0 bypasses; toggling mid-traffic never
#                          splits a packet

def be_mac(n: int) -> int:
    return 0x020000000000 | n


def be_ip(n: int) -> int:
    return 0x0A010000 | n


def random_frame(rng: random.Random) -> bytes:
    """About 1 in 5 non-LB. Sizes span 1 to 24 beats."""
    proto = rng.choice(["tcp", "udp"])
    vlan = rng.choice([None, None, rng.randrange(1, 4095)])
    hdr = (54 if proto == "tcp" else 42) + (4 if vlan is not None else 0)
    total = rng.choice([60, 64, 65, 128, 129, 1514, rng.randint(60, 1514)])
    kw = dict(src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
              sport=rng.getrandbits(16), dport=rng.getrandbits(16),
              vlan=vlan, payload_len=max(0, total - hdr),
              payload_seed=rng.getrandbits(32))
    if rng.randrange(5) == 0:
        kw.update(rng.choice([{"mf": True}, {"ihl": 6},
                              {"ethertype": pktgen.ETHERTYPE_ARP}]))
    return B(proto, **kw)


async def setup_random_tables(tb: PipelineTB, rng: random.Random, frames, n_be=16):
    """n_be backends, ~25% inactive, every frame's index mapped."""
    for n in range(n_be):
        await tb.write_backend(n, n < 2 or rng.random() > 0.25,
                               rng.getrandbits(48), rng.getrandbits(32))
    for idx in {table_idx(f) for f in frames}:
        await tb.write_table(idx, rng.randrange(n_be))
    await tb.settle()


@cocotb.test()
async def test_basic(dut):
    tb = PipelineTB(dut)
    await tb.reset()

    await tb.write_backend(1, True, be_mac(1), be_ip(1))
    await tb.write_backend(2, False, be_mac(2), be_ip(2))      # inactive

    cases = [
        # (frame, backend, tuser_err)
        (B("tcp", src_ip=0xC0A80001, payload_len=20), 1, False),             # lb
        (B("udp", src_ip=0xC0A80002, payload_len=300, vlan=7), 1, False),    # lb, multi-beat
        (B("tcp", src_ip=0xC0A80003, payload_len=20), 2, False),             # no_backend
        (B("tcp", src_ip=0xC0A80004, payload_len=200), 2, False),            # no_backend, multi
        (B("tcp", src_ip=0xC0A80005, ethertype=pktgen.ETHERTYPE_ARP), 1, False),  # bypass
        (B("udp", src_ip=0xC0A80006, payload_len=20, mf=True), 1, False),    # bypass (frag)
        (B("tcp", src_ip=0xC0A80007, payload_len=100), 1, True),             # err, lb
        (B("udp", src_ip=0xC0A80008, payload_len=20), 1, True),              # err, 1 beat
        (B("tcp", src_ip=0xC0A80009, payload_len=20), 0, False),             # unmapped BE 0
    ]
    frames = [c[0] for c in cases]
    for frame, backend, _ in cases:
        await tb.write_table(table_idx(frame), backend)
    await tb.settle()

    await tb.run_frames(frames, [c[2] for c in cases])
    await tb.check_counters()
    assert all(tb.exp_cnt[c] > 0 for c in COUNTERS), tb.exp_cnt

    # cnt_clr zeros everything, counting resumes after
    dut.cnt_clr.value = 1
    await RisingEdge(dut.clk)
    dut.cnt_clr.value = 0
    tb.exp_cnt = dict.fromkeys(COUNTERS, 0)
    await tb.check_counters()

    await tb.run_frames(frames[:2])
    await tb.check_counters()


@cocotb.test()
async def test_line_rate(dut):
    tb = PipelineTB(dut)
    await tb.reset()
    rng = random.Random(1)

    # Mostly one-beat frames, some multi-beat, back to back
    frames = [B("tcp", src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
                payload_len=rng.choice([6, 6, 6, 100, 1400]))
              for _ in range(200)]
    await setup_random_tables(tb, rng, frames, n_be=4)

    await tb.run_frames(frames)
    await tb.check_counters()

    n_beats = sum(-(-len(f) // BEAT_BYTES) for f in frames)
    span = tb.m_beats[-1] - tb.m_beats[0] + 1
    assert len(tb.m_beats) == n_beats
    assert span == n_beats, f"{n_beats} beats took {span} cycles (bubbles)"

    lat = {m - s for s, m in zip(tb.s_first, tb.m_first)}
    assert lat == {LATENCY}, f"latency {lat}, expected {{{LATENCY}}}"
    dut._log.info(f"{len(frames)} frames, {n_beats} beats in {span} cycles, "
                  f"latency {LATENCY} cycles = {LATENCY * CLK_PERIOD_NS:.1f} ns")


@cocotb.test()
async def test_backpressure(dut):
    tb = PipelineTB(dut)
    await tb.reset()
    seed = 7
    rng = random.Random(seed)
    dut._log.info(f"seed = {seed}")

    frames = [random_frame(rng) for _ in range(300)]
    errs = [rng.random() < 0.1 for _ in frames]
    await setup_random_tables(tb, rng, frames)

    tb.source.set_pause_generator(random_pause(0.2, seed=seed + 1))
    tb.sink.set_pause_generator(random_pause(0.3, seed=seed + 2))
    await tb.run_frames(frames, errs)
    await tb.check_counters()
    dut._log.info(f"counters: {tb.read_counters()}")
    assert all(tb.exp_cnt[c] > 0 for c in COUNTERS), f"coverage hole: {tb.exp_cnt}"


@cocotb.test()
async def test_enable(dut):
    tb = PipelineTB(dut)
    await tb.reset()
    rng = random.Random(11)

    frames = [B(rng.choice(["tcp", "udp"]), src_ip=rng.getrandbits(32),
                payload_len=rng.choice([20, 300, 1400])) for _ in range(60)]
    await tb.write_backend(0, True, be_mac(9), be_ip(9))     # every index -> BE 0
    await tb.settle()

    # Disabled: everything passes through as BYPASS
    dut.enable.value = 0
    await tb.run_frames(frames[:20], enabled=False)
    await tb.check_counters()
    assert tb.exp_cnt["lb"] == 0 and tb.exp_cnt["bypass"] == 20

    # Toggle enable every few cycles while long frames stream with stalls.
    # Each frame must come out either fully rewritten or untouched, and the
    # counters must agree with what was seen.
    async def toggler():
        while True:
            for _ in range(rng.randint(1, 15)):
                await RisingEdge(dut.clk)
            dut.enable.value = 1 - int(dut.enable.value)

    tb.sink.set_pause_generator(random_pause(0.3, seed=12))
    task = cocotb.start_soon(toggler())
    for frame in frames[20:]:
        await tb.source.send(AxiStreamFrame(frame))
    seen = {"lb": 0, "bypass": 0}
    for i, frame in enumerate(frames[20:]):
        out = bytes((await tb.sink.recv()).tdata)
        cls = "bypass" if out == frame else "lb"
        tb.check_frame(out, frame, cls, f"toggle frame {i}")
        seen[cls] += 1
        tb.count(cls, False)
    task.cancel()
    dut.enable.value = 1

    dut._log.info(f"toggle phase: {seen}")
    assert seen["lb"] and seen["bypass"], f"toggle phase hit only one class: {seen}"
    await tb.check_counters()

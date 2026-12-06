"""cocotb testbench for rtl/rewrite.sv (MVP).

The DUT is tb_top.sv (parser -> hash -> lookup -> rewrite), so tests send
whole frames and write the real Maglev/backend tables. Upstream stages have
their own benches; this one checks what rewrite adds:

  - dst MAC and dst IP replaced on LB frames with an active backend
  - IP and TCP/UDP checksums still valid (recomputed from scratch here,
    not with the RFC 1624 formula the RTL uses)
  - UDP: checksum 0 stays 0, a result of 0 is sent as 0xFFFF
  - every other byte, tkeep and tuser_err unchanged
  - m_rewritten high on the first beat of rewritten frames only

Header offsets below come from the spec (Ethernet/802.1Q/IPv4 with IHL=5),
not from the RTL, so an offset bug in rewrite.sv shows up as a byte mismatch.
"""

import logging
import random
import struct

import cocotb
from cocotb.clock import Clock
from cocotb.queue import Queue
from cocotb.triggers import ReadOnly, RisingEdge
from cocotbext.axi import AxiStreamFrame, AxiStreamSink, AxiStreamSource

import pktgen
from lb_model import csum_offsets, expected_frame, get16, ip_offset, is_lb, is_tcp, mask_csums, table_idx
from onic_axis import OnicAxisBus, err_on_last_beat, random_pause

CLK_PERIOD_NS = 3.1
CFG_PERIOD_NS = 8.0
BEAT_BYTES = 64
B = pktgen.build_frame


# ======================================================================
# Reference model
# ======================================================================
def craft_l4_zero(proto: str, new_ip: int, seed: int = 0, **kw) -> bytes:
    """A valid frame whose L4 checksum, after dst IP -> new_ip, computes to
    exactly 0. Done by choosing the first payload word so the ones'-complement
    sum of the rewritten pseudo-header + segment is 0xFFFF."""
    payload = bytearray(pktgen.make_payload(20, seed))
    payload[0:2] = b"\x00\x00"
    frame = B(proto, payload=bytes(payload), **kw)

    out = bytearray(expected_frame(frame, 0, new_ip))
    ip_off = ip_offset(out)
    total_len = get16(out, ip_off + 2)
    l4 = bytearray(out[ip_off + 20:ip_off + total_len])
    l4_csum = csum_offsets(out)[1] - (ip_off + 20)
    l4[l4_csum:l4_csum + 2] = b"\x00\x00"
    src_ip, proto_num = struct.unpack_from("!I", out, ip_off + 12)[0], out[ip_off + 9]
    pseudo = struct.pack("!IIBBH", src_ip, new_ip, 0, proto_num, len(l4))

    payload[0:2] = (~pktgen.ones_sum16(pseudo + bytes(l4)) & 0xFFFF).to_bytes(2, "big")
    return B(proto, payload=bytes(payload), **kw)


# ======================================================================
# Testbench
# ======================================================================
class RewriteTB:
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

        # Python copies of the tables (RTL starts both at zero)
        self.tbl = {}          # table_idx  -> backend_idx
        self.be = {}           # backend_idx -> (valid, mac, ip)

        self._rw_q = Queue()           # list of m_rewritten per output frame
        self.stalled_rw_cycles = 0     # rewritten first beat held by backpressure

        cocotb.start_soon(self._rewritten_monitor())

    async def reset(self, cycles: int = 5):
        self.dut.rst.value = 1
        for _ in range(cycles):
            await RisingEdge(self.dut.clk)
        self.dut.rst.value = 0
        await RisingEdge(self.dut.clk)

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

    async def map_frame(self, frame: bytes, backend: int):
        await self.write_table(table_idx(frame), backend)

    async def settle(self):
        """Let the last cfg write land before traffic reads the tables."""
        for _ in range(4):
            await RisingEdge(self.dut.clk)

    def backend_for(self, frame: bytes) -> tuple:
        return self.be.get(self.tbl.get(table_idx(frame), 0), (False, 0, 0))

    # ------------------------------------------------------------------
    # Send and check
    # ------------------------------------------------------------------
    async def run_frames(self, frames, errs=None):
        """Send all frames, then receive and check each in order. Returns the
        output frames as bytes. Tables must not change while this runs."""
        errs = errs or [False] * len(frames)
        for frame, err in zip(frames, errs):
            tuser = err_on_last_beat(len(frame)) if err else 0
            await self.source.send(AxiStreamFrame(bytes(frame), tuser=tuser))

        outs = []
        for i, (frame, err) in enumerate(zip(frames, errs)):
            out = await self.sink.recv()
            rw = await self._rw_q.get()
            tuser = out.tuser if isinstance(out.tuser, list) else [out.tuser or 0]
            self._check(bytes(out.tdata), any(tuser), rw, frame, err, f"frame {i}")
            outs.append(bytes(out.tdata))
        return outs

    def _check(self, out, tuser, rw, frame, tuser_err, name):
        """Collects all mismatches into one assertion message."""
        errs = []
        valid, mac, ip = self.backend_for(frame)
        do_rw = is_lb(frame) and valid

        if tuser != tuser_err:
            errs.append(f"tuser_err: got {int(tuser)}, expected {int(tuser_err)}")

        n_beats = -(-len(frame) // BEAT_BYTES)
        exp_rw = [do_rw] + [False] * (n_beats - 1)
        if rw != exp_rw:
            errs.append(f"m_rewritten per beat: got {rw}, expected {exp_rw}")

        if len(out) != len(frame):
            errs.append(f"length: got {len(out)}, expected {len(frame)}")
        elif not do_rw:
            if out != frame:
                diff = [i for i in range(len(frame)) if out[i] != frame[i]]
                errs.append(f"passthrough modified at bytes {diff[:16]}")
        else:
            exp = expected_frame(frame, mac, ip)
            if mask_csums(out) != mask_csums(exp):
                diff = [i for i in range(len(exp)) if mask_csums(out)[i] != mask_csums(exp)[i]]
                errs.append(f"bytes differ (checksums masked) at {diff[:16]}")
            p = pktgen.parse_frame(out)
            if not p.ip_csum_ok:
                errs.append(f"bad IP checksum 0x{p.ip_csum:04x}")
            if not p.l4_csum_ok:
                errs.append(f"bad L4 checksum 0x{p.l4_csum:04x}")
            l4_off = csum_offsets(frame)[1]
            if not is_tcp(frame):
                old, new = get16(frame, l4_off), get16(out, l4_off)
                if old == 0 and new != 0:
                    errs.append(f"UDP checksum 0 (disabled) became 0x{new:04x}")
                if old != 0 and new == 0:
                    errs.append("UDP checksum became 0 (must be sent as 0xFFFF)")

        if errs:
            raise AssertionError(f"[{name}] " + "\n  ".join(["frame check failed:"] + errs))

    # ------------------------------------------------------------------
    # Sideband monitor: m_rewritten on every m_axis beat
    # ------------------------------------------------------------------
    async def _rewritten_monitor(self):
        dut = self.dut
        beats = []
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            if dut.rst.value or not dut.m_axis_tvalid.value:
                continue
            if not dut.m_axis_tready.value:
                if dut.m_rewritten.value:
                    self.stalled_rw_cycles += 1
                continue
            beats.append(bool(dut.m_rewritten.value))
            if dut.m_axis_tlast.value:
                self._rw_q.put_nowait(beats)
                beats = []


# ======================================================================
# Tests
# ======================================================================
# Every output frame goes through _check.
#
#   1. test_basic            TCP/UDP x VLAN, beat-boundary sizes, passthrough
#                            cases, tuser_err, backend disabled at runtime
#   2. test_checksum_edges   delta = 0, carry-heavy IPs, UDP 0, crafted
#                            L4 results of 0 (UDP -> 0xFFFF, TCP stays 0)
#   3. test_random           300 random frames with idle + backpressure

def be_mac(n: int) -> int:
    """02:00:00:00:00:nn"""
    return 0x020000000000 | (n & 0xFFFF)


def be_ip(n: int) -> int:
    """10.1.0.n"""
    return 0x0A010000 | (n & 0xFFFF)


def src(n: int) -> int:
    """Distinct source IP per directed frame, so table indices don't collide."""
    return 0xC0A80000 | n


def assert_unique_idx(frames):
    idxs = [table_idx(f) for f in frames]
    assert len(set(idxs)) == len(idxs), "two directed frames share a table index"


@cocotb.test()
async def test_basic(dut):
    tb = RewriteTB(dut)
    await tb.reset()

    await tb.write_backend(1, True, be_mac(1), be_ip(1))
    await tb.write_backend(2, False, be_mac(2), be_ip(2))   # inactive
    await tb.write_backend(3, True, be_mac(3), be_ip(3))    # disabled later

    # TCP header ends at 54, so payload 10 -> 64 B (one beat), 11 -> 65 B
    cases = [
        # (frame, backend, tuser_err)
        (B("tcp", src_ip=src(1), payload_len=20), 1, False),
        (B("udp", src_ip=src(2), payload_len=20), 1, False),
        (B("tcp", src_ip=src(3), payload_len=20, vlan=0x10), 1, False),
        (B("udp", src_ip=src(4), payload_len=20, vlan=0x10), 1, False),
        (B("tcp", src_ip=src(5), payload_len=300), 1, False),               # multi-beat
        (B("udp", src_ip=src(6), payload_len=200, vlan=0x20), 1, False),    # multi-beat
        (B("udp", src_ip=src(7)), 1, False),                                # 60 B, cksum @40
        (B("tcp", src_ip=src(8), vlan=0x30), 1, False),                     # 60 B, cksum @54
        (B("tcp", src_ip=src(9), payload_len=10), 1, False),                # 64 B
        (B("tcp", src_ip=src(10), payload_len=11), 1, False),               # 65 B
        (B("tcp", src_ip=src(11), payload_len=20,                           # non-LB right
           ethertype=pktgen.ETHERTYPE_ARP), 1, False),                      # after an LB frame
        (B("udp", src_ip=src(12), payload_len=100), 1, True),               # LB + tuser_err
        (B("tcp", src_ip=src(13), payload_len=20), 2, False),               # inactive BE
        (B("udp", src_ip=src(14), payload_len=20, ihl=6), 1, False),        # IP options
        (B("tcp", src_ip=src(15), payload_len=20), 3, False),
    ]
    frames = [c[0] for c in cases]
    assert_unique_idx(frames)
    assert len(frames[8]) == 64 and len(frames[9]) == 65
    for frame, backend, _ in cases:
        await tb.map_frame(frame, backend)
    await tb.settle()

    await tb.run_frames(frames, [c[2] for c in cases])

    # Take backend 3 out of service: the same frame must now pass through
    await tb.write_backend(3, False, be_mac(3), be_ip(3))
    await tb.settle()
    outs = await tb.run_frames([frames[-1]])
    assert outs[0] == frames[-1]


@cocotb.test()
async def test_checksum_edges(dut):
    tb = RewriteTB(dut)
    await tb.reset()

    same_ip = pktgen.ip_to_int("10.0.0.100")         # build_frame's default dst
    await tb.write_backend(1, True, be_mac(1), same_ip)
    await tb.write_backend(2, True, be_mac(2), 0xFFFFFFFE)
    await tb.write_backend(3, True, be_mac(3), 0x00000001)

    cases = [
        # delta = 0: checksums must come out unchanged
        (B("tcp", src_ip=src(1), payload_len=20), 1),
        (B("udp", src_ip=src(2), payload_len=20), 1),
        # carry-heavy: 0.0.0.1 <-> 255.255.255.254
        (B("tcp", src_ip=src(3), dst_ip=0x00000001, payload_len=20), 2),
        (B("udp", src_ip=src(4), dst_ip=0x00000001, payload_len=20, vlan=5), 2),
        (B("tcp", src_ip=src(5), dst_ip=0xFFFFFFFE, payload_len=20, vlan=5), 3),
        (B("udp", src_ip=src(6), dst_ip=0xFFFFFFFE, payload_len=20), 3),
        # UDP checksum disabled
        (B("udp", src_ip=src(7), payload_len=20, l4_csum=0), 2),
        (B("udp", src_ip=src(8), payload_len=20, l4_csum=0, vlan=5), 3),
        # L4 result computes to 0
        (craft_l4_zero("udp", 0xFFFFFFFE, seed=1, src_ip=src(9)), 2),
        (craft_l4_zero("udp", 0x00000001, seed=2, src_ip=src(10), vlan=5), 3),
        (craft_l4_zero("tcp", 0xFFFFFFFE, seed=3, src_ip=src(11)), 2),
    ]
    frames = [c[0] for c in cases]
    assert_unique_idx(frames)
    for frame, backend in cases:
        await tb.map_frame(frame, backend)
    await tb.settle()

    outs = await tb.run_frames(frames)

    for i in (0, 1):
        assert all(get16(outs[i], o) == get16(frames[i], o) for o in csum_offsets(frames[i])), \
            f"frame {i}: delta = 0 changed a checksum"
    for i in (6, 7):
        assert get16(outs[i], csum_offsets(frames[i])[1]) == 0x0000
    for i in (8, 9):
        assert get16(outs[i], csum_offsets(frames[i])[1]) == 0xFFFF, f"frame {i}"
    assert get16(outs[10], csum_offsets(frames[10])[1]) == 0x0000, "TCP 0 must stay 0"


def random_frame(rng: random.Random) -> tuple:
    """(frame, category). About 1 in 5 is non-LB."""
    proto = rng.choice(["tcp", "udp"])
    vlan = rng.choice([None, None, rng.randrange(1, 4095)])
    hdr = (54 if proto == "tcp" else 42) + (4 if vlan is not None else 0)
    total = rng.choice([60, 64, 65, 128, 129, 300, 600, 1514, rng.randint(60, 1514)])
    kw = dict(src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
              sport=rng.getrandbits(16), dport=rng.getrandbits(16),
              vlan=vlan, payload_len=max(0, total - hdr),
              payload_seed=rng.getrandbits(32))
    cat = f"{'vlan_' if vlan is not None else ''}{proto}"

    kind = rng.randrange(5)
    if kind == 0:
        kw.update(rng.choice([{"mf": True}, {"ihl": 6},
                              {"ethertype": pktgen.ETHERTYPE_ARP}]))
        cat = "non_lb"
    elif proto == "udp" and rng.random() < 0.15:
        kw["l4_csum"] = 0
        cat = "udp_zero"
    return B(proto, **kw), cat


@cocotb.test()
async def test_random(dut):
    tb = RewriteTB(dut)
    await tb.reset()
    seed = 5
    rng = random.Random(seed)
    dut._log.info(f"test_random seed = {seed}")

    # 16 backends, ~25% inactive; 0.0.0.0 and 255.255.255.255 always present
    await tb.write_backend(0, True, rng.getrandbits(48), 0x00000000)
    await tb.write_backend(1, True, rng.getrandbits(48), 0xFFFFFFFF)
    for n in range(2, 16):
        await tb.write_backend(n, rng.random() > 0.25, rng.getrandbits(48), rng.getrandbits(32))

    gen = [random_frame(rng) for _ in range(300)]
    frames = [g[0] for g in gen]
    # All writes happen before traffic; on an index collision the last write
    # wins and the model checks against that
    for idx in {table_idx(f) for f in frames}:
        await tb.write_table(idx, rng.randrange(16))
    await tb.settle()

    tb.source.set_pause_generator(random_pause(0.2, seed=seed + 1))
    tb.sink.set_pause_generator(random_pause(0.3, seed=seed + 2))
    errs = [rng.random() < 0.1 for _ in frames]
    await tb.run_frames(frames, errs)

    # Coverage sanity: a bad seed or weighting must not pass vacuously
    rewritten = [is_lb(f) and tb.backend_for(f)[0] for f in frames]
    cov = {
        "rewritten": sum(rewritten),
        "passthrough": len(frames) - sum(rewritten),
        "vlan_udp rewritten": sum(r and c == "vlan_udp" for r, (_, c) in zip(rewritten, gen)),
        "udp_zero rewritten": sum(r and c == "udp_zero" for r, (_, c) in zip(rewritten, gen)),
        "stalled rewritten first-beat cycles": tb.stalled_rw_cycles,
    }
    dut._log.info(f"coverage: {cov}")
    assert all(v > 0 for v in cov.values()), f"coverage hole: {cov}"

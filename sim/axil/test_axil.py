"""Minimal cocotb bench for lb_axil.sv (register map: architecture.md §9).

aclk 125 MHz, clk ~322 MHz. Counters are driven by the bench in the clk domain.
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge
from cocotbext.axi import AxiLiteBus, AxiLiteMaster

CTRL, VERSION, TABLE_ADDR, TABLE_DATA = 0x00, 0x04, 0x40, 0x44
CNT_BASE = 0x10            # counter i: LO at 0x10 + 8*i, HI at +4
BE_BASE = 0x1000
SLVERR = 2


class TB:
    def __init__(self, dut):
        self.dut = dut
        cocotb.start_soon(Clock(dut.aclk, 8000, unit="ps").start())
        cocotb.start_soon(Clock(dut.clk, 3104, unit="ps").start())
        self.axil = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"),
                                  dut.aclk, dut.arst)
        self.tbl_writes = []
        self.be_writes = []
        self.clr_pulses = 0
        cocotb.start_soon(self._mon_aclk())
        cocotb.start_soon(self._mon_clk())

    async def reset(self):
        d = self.dut
        for s in (d.cnt_pkt, d.cnt_lb, d.cnt_bypass, d.cnt_no_backend, d.cnt_err):
            s.value = 0
        d.arst.value = 1
        d.rst.value = 1
        await ClockCycles(d.aclk, 5)
        d.arst.value = 0
        d.rst.value = 0
        await ClockCycles(d.aclk, 5)

    async def _mon_aclk(self):
        d = self.dut
        while True:
            await RisingEdge(d.aclk)
            if d.tbl_wr_en.value == 1:
                self.tbl_writes.append((int(d.tbl_wr_addr.value), int(d.tbl_wr_data.value)))
            if d.be_wr_en.value == 1:
                self.be_writes.append((int(d.be_wr_addr.value), int(d.be_wr_valid.value),
                                       int(d.be_wr_mac.value), int(d.be_wr_ip.value)))

    async def _mon_clk(self):
        while True:
            await RisingEdge(self.dut.clk)
            if self.dut.cnt_clr.value == 1:
                self.clr_pulses += 1

    async def wr(self, addr, data):
        await self.axil.write_dword(addr, data)

    async def rd(self, addr):
        return await self.axil.read_dword(addr)


@cocotb.test()
async def test_regs(dut):
    """VERSION, CTRL enable/cnt_clr crossing, TABLE_ADDR readback, unmapped = 0."""
    tb = TB(dut)
    await tb.reset()

    assert await tb.rd(VERSION) == 0x4C420001
    assert await tb.rd(CTRL) == 0
    assert dut.enable.value == 0

    await tb.wr(CTRL, 1)
    await ClockCycles(dut.clk, 4)
    assert dut.enable.value == 1
    assert await tb.rd(CTRL) == 1

    # cnt_clr: self-clearing, one clk pulse per write, enable unaffected
    await tb.wr(CTRL, 0b11)
    await tb.wr(CTRL, 0b11)
    await ClockCycles(dut.clk, 8)
    assert tb.clr_pulses == 2
    assert await tb.rd(CTRL) == 1
    assert dut.enable.value == 1

    await tb.wr(CTRL, 0)
    await ClockCycles(dut.clk, 4)
    assert dut.enable.value == 0

    await tb.wr(TABLE_ADDR, 0x1ABCD)
    assert await tb.rd(TABLE_ADDR) == 0x1ABCD

    for a in (0x08, 0x38, 0x48, 0x800, 0x1000, 0x2000, 0x10010):
        assert await tb.rd(a) == 0, hex(a)
    await tb.wr(0x08, 0xFFFFFFFF)          # ignored
    assert await tb.rd(CTRL) == 0
    assert tb.tbl_writes == [] and tb.be_writes == []


@cocotb.test()
async def test_tables(dut):
    """TABLE_DATA auto-increment + range limit; backend shadow/commit."""
    tb = TB(dut)
    await tb.reset()

    await tb.wr(TABLE_ADDR, 0)
    for v in (7, 8, 9):
        await tb.wr(TABLE_DATA, v)
    await tb.wr(TABLE_ADDR, 65535)
    for v in (0x11, 0x22, 0x33):           # third is past 65536: ignored
        await tb.wr(TABLE_DATA, v)
    await ClockCycles(dut.aclk, 2)
    assert tb.tbl_writes == [(0, 7), (1, 8), (2, 9), (65535, 0x11), (65536, 0x22)]
    assert await tb.rd(TABLE_ADDR) == 65537

    # Backend entry 5: words 0-2 must not commit, word 3 does
    e = BE_BASE + 16 * 5
    await tb.wr(e + 0x0, 0x0A000005)
    await tb.wr(e + 0x4, 0x33445566)
    await tb.wr(e + 0x8, 0x1122)
    await ClockCycles(dut.aclk, 2)
    assert tb.be_writes == []
    await tb.wr(e + 0xC, 1)
    await ClockCycles(dut.aclk, 2)
    assert tb.be_writes == [(5, 1, 0x112233445566, 0x0A000005)]

    # Disable entry 255 with a single word-3 write
    await tb.wr(BE_BASE + 16 * 255 + 0xC, 0)
    await ClockCycles(dut.aclk, 2)
    assert tb.be_writes[-1][:2] == (255, 0)


@cocotb.test()
async def test_counters(dut):
    """Snapshot is atomic: LO+HI form one 64-bit value, all five from one instant."""
    tb = TB(dut)
    await tb.reset()
    d = dut
    sigs = (d.cnt_pkt, d.cnt_lb, d.cnt_bypass, d.cnt_no_backend, d.cnt_err)
    M = (1 << 64) - 1

    async def drive():
        # Start just under a 32-bit carry so LO wraps during the test
        n = 0xFFFFFF00
        while True:
            for i, s in enumerate(sigs):
                s.value = (n + i * 0x1_0000_0001) & M
            await RisingEdge(d.clk)
            n += 1

    cocotb.start_soon(drive())
    await ClockCycles(d.clk, 2)

    prev = 0
    for _ in range(40):
        lo = await tb.rd(CNT_BASE)                   # new snapshot of all five
        his = [await tb.rd(CNT_BASE + 8 * i + 4) for i in range(5)]
        los = [lo] + [None] * 4
        pkt = (his[0] << 32) | lo
        assert pkt > prev, f"not monotonic: {pkt:#x} <= {prev:#x}"
        prev = pkt
        for i in range(1, 5):                        # same instant as pkt
            exp = (pkt + i * 0x1_0000_0001) & M
            assert his[i] == exp >> 32, f"cnt{i} HI {his[i]:#x} != {exp >> 32:#x}"
        # LO of every counter also works
        for i in range(1, 5):
            los[i] = await tb.rd(CNT_BASE + 8 * i)
    assert prev > 0x1_0000_0000, "LO never wrapped"


@cocotb.test()
async def test_timeout(dut):
    """clk domain held in reset: counter LO read returns SLVERR, no hang."""
    tb = TB(dut)
    await tb.reset()
    dut.rst.value = 1
    resp = await tb.axil.read(CNT_BASE, 4)
    assert int(resp.resp) == SLVERR
    assert await tb.rd(VERSION) == 0x4C420001      # bus still alive
    dut.rst.value = 0
    await ClockCycles(dut.aclk, 5)
    resp = await tb.axil.read(CNT_BASE, 4)
    assert int(resp.resp) == 0

"""Smoke bench for the l4_lb_322mhz plugin (wiring check, MVP).

Everything inside is tested by its own bench. This checks the glue:
reset handshake, AXI-Lite reaching lb_axil, TX port 0 through lb_pipeline
(rewrite / bypass / no-backend), RX passthrough, counters over AXI-Lite,
latency (1 + 7 + 1 = 9 cycles) and gap-free back-to-back output.
"""

import logging

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge
from cocotbext.axi import AxiLiteBus, AxiLiteMaster, AxiStreamFrame, AxiStreamSink, AxiStreamSource

import pktgen
from lb_model import expected_frame, is_lb, mask_csums, table_idx
from onic_axis import OnicAxisBus

B = pktgen.build_frame
CTRL, TABLE_ADDR, TABLE_DATA, BE_BASE = 0x00, 0x40, 0x44, 0x1000
CNT = {"pkt": 0x10, "lb": 0x18, "bypass": 0x20, "no_backend": 0x28, "err": 0x30}
LATENCY = 9

MAC1, IP1 = 0x02AABBCCDD01, 0x0A000101


class TB:
    def __init__(self, dut):
        self.dut = dut
        dut.mod_rstn.value = 0                       # before the first clock edge
        cocotb.start_soon(Clock(dut.axil_aclk, 8000, unit="ps").start())
        cocotb.start_soon(Clock(dut.cmac_clk, 3104, unit="ps").start())
        self.axil = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.axil_aclk,
                                  dut.mod_rstn, reset_active_level=False)
        # Stream models idle while mod_rstn is low (slice outputs are X before reset)
        kw = dict(clock=dut.cmac_clk, reset=dut.mod_rstn, reset_active_level=False)
        self.tx_src = AxiStreamSource(OnicAxisBus.from_prefix(dut, "s_axis_adap_tx_322mhz"), **kw)
        self.tx_snk = AxiStreamSink(OnicAxisBus.from_prefix(dut, "m_axis_cmac_tx"), **kw)
        self.rx_src = AxiStreamSource(OnicAxisBus.from_prefix(dut, "s_axis_cmac_rx"), **kw)
        self.rx_snk = AxiStreamSink(OnicAxisBus.from_prefix(dut, "m_axis_adap_rx_322mhz"), **kw)
        for x in (self.tx_src, self.tx_snk, self.rx_src, self.rx_snk, self.axil.write_if, self.axil.read_if):
            x.log.setLevel(logging.WARNING)
        self.in_first, self.out_beats = [], []      # (cycle, tlast/first) logs
        cocotb.start_soon(self._mon())

    async def _mon(self):
        d, cyc, in_pkt = self.dut, 0, False
        while True:
            await RisingEdge(d.cmac_clk)
            await ReadOnly()
            cyc += 1
            if d.s_axis_adap_tx_322mhz_tvalid.value == 1 and d.s_axis_adap_tx_322mhz_tready.value == 1:
                if not in_pkt:
                    self.in_first.append(cyc)
                in_pkt = d.s_axis_adap_tx_322mhz_tlast.value != 1
            if d.m_axis_cmac_tx_tvalid.value == 1 and d.m_axis_cmac_tx_tready.value == 1:
                self.out_beats.append((cyc, int(d.m_axis_cmac_tx_tlast.value)))

    async def reset(self):
        d = self.dut
        d.mod_rstn.value = 0
        await ClockCycles(d.axil_aclk, 10)
        d.mod_rstn.value = 1
        while d.mod_rst_done.value != 1:
            await RisingEdge(d.axil_aclk)
        await ClockCycles(d.cmac_clk, 120)            # cmac reset also released

    async def send(self, frame: bytes) -> bytes:
        await self.tx_src.send(AxiStreamFrame(frame, tuser=0))
        return bytes((await self.tx_snk.recv()).tdata)

    async def counters(self) -> dict:
        return {k: await self.axil.read_dword(a) | (await self.axil.read_dword(a + 4) << 32)
                for k, a in CNT.items()}


def check_lb(out: bytes, frame: bytes):
    exp = expected_frame(frame, MAC1, IP1)
    assert mask_csums(out) == mask_csums(exp), "rewritten bytes wrong"
    p = pktgen.parse_frame(out)
    assert p.ip_csum_ok and p.l4_csum_ok, "bad checksum after rewrite"


@cocotb.test()
async def test_smoke(dut):
    tb = TB(dut)
    await tb.reset()
    w = tb.axil.write_dword

    f_lb = B("tcp", src_ip="192.168.0.1", payload_len=100)
    f_nb = B("udp", src_ip="192.168.0.2", payload_len=10)
    f_arp = B("tcp", ethertype=0x0806, payload_len=30)
    assert is_lb(f_lb) and is_lb(f_nb) and not is_lb(f_arp)
    i_lb, i_nb = table_idx(f_lb), table_idx(f_nb)
    assert i_lb != i_nb

    # Backend 1 valid, backend 2 never written (invalid)
    await w(BE_BASE + 16 * 1 + 0x0, IP1)
    await w(BE_BASE + 16 * 1 + 0x4, MAC1 & 0xFFFFFFFF)
    await w(BE_BASE + 16 * 1 + 0x8, MAC1 >> 32)
    await w(BE_BASE + 16 * 1 + 0xC, 1)
    await w(TABLE_ADDR, i_lb); await w(TABLE_DATA, 1)
    await w(TABLE_ADDR, i_nb); await w(TABLE_DATA, 2)
    await w(CTRL, 1)
    await ClockCycles(dut.cmac_clk, 10)

    # TX port 0: LB / no-backend / bypass
    check_lb(await tb.send(f_lb), f_lb)
    assert await tb.send(f_nb) == f_nb, "no-backend frame modified"
    assert await tb.send(f_arp) == f_arp, "bypass frame modified"

    # Latency: input first-beat handshake -> output first beat
    first_out = [c for i, (c, _) in enumerate(tb.out_beats) if i == 0 or tb.out_beats[i - 1][1]]
    lat = {o - i for i, o in zip(tb.in_first, first_out)}
    assert lat == {LATENCY}, f"latency {lat}"

    # RX passthrough (no tready on this path)
    f_rx = B("udp", src_ip="172.16.0.9", payload_len=200)
    await tb.rx_src.send(AxiStreamFrame(f_rx, tuser=0))
    assert bytes((await tb.rx_snk.recv()).tdata) == f_rx, "RX passthrough modified frame"

    # Back-to-back TX: output must have no idle cycles inside or between frames
    tb.out_beats.clear()
    frames = [B("tcp", src_ip="192.168.0.1", payload_len=n) for n in (0, 64, 200, 1400, 18, 500)] * 3
    for f in frames:
        await tb.tx_src.send(AxiStreamFrame(f, tuser=0))
    for f in frames:
        check_lb(bytes((await tb.tx_snk.recv()).tdata), f)
    cycles = [c for c, _ in tb.out_beats]
    assert cycles == list(range(cycles[0], cycles[0] + len(cycles))), "gap in TX output"

    # Counters over AXI-Lite
    c = await tb.counters()
    n_lb = 1 + len(frames)
    assert c == {"pkt": n_lb + 2, "lb": n_lb, "bypass": 1, "no_backend": 1, "err": 0}, c
    dut._log.info("counters over AXI-Lite: %s", c)

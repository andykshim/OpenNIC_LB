"""cocotbext-axi glue for OpenNIC-style AXI-Stream ports.

OpenNIC names its 1-bit error sideband `<prefix>_tuser_err` instead of
`<prefix>_tuser`, so cocotbext-axi's prefix matching won't find it. This
bus class maps the library's `tuser` attribute onto `tuser_err`.

    src = AxiStreamSource(OnicAxisBus.from_prefix(dut, "s_axis"), dut.clk, dut.rst)
"""

import itertools
import random

from cocotbext.axi import AxiStreamBus


class OnicAxisBus(AxiStreamBus):
    _signals = {"tdata": "tdata"}
    _optional_signals = {
        "tvalid": "tvalid",
        "tready": "tready",
        "tlast": "tlast",
        "tkeep": "tkeep",
        "tuser": "tuser_err",
    }


def err_on_last_beat(frame_len: int) -> list:
    """Per-byte tuser list that sets tuser_err on the last beat only.
    (cocotbext-axi drives each beat's tuser from its last byte.)"""
    return [0] * (frame_len - 1) + [1]


# ----------------------------------------------------------------------
# Pause generators (for set_pause_generator): yield True = pause this cycle
# ----------------------------------------------------------------------
def random_pause(prob: float, seed: int = 0):
    """Pause each cycle with probability `prob`."""
    rng = random.Random(seed)
    while True:
        yield rng.random() < prob


def pattern_pause(pattern):
    """Repeat a fixed pause pattern, e.g. [0, 0, 1] = ready 2 of 3 cycles."""
    return itertools.cycle(bool(p) for p in pattern)

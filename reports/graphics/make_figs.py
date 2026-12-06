"""Report figures from sim CSVs (results/sim/). Run: python3 make_figs.py

fig_throughput.pdf : headroom over 100G line rate vs frame size
                     (line = bus-capacity formula, markers = RTL sim)
fig_pipeline.pdf   : pipeline diagram, one row per beat of one mixed burst
                     (no bubbles, 9-cycle latency, 1 B tail beat)
"""
import csv
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1] / "results" / "sim"

INK, INK2, GRID = "#191919", "#666666", "#d9d9d9"
S1, S2 = "#257de0", "#f47230"                      # categorical slots 1, 2
F_CMAC, FCS, OVH = 322.265625e6, 4, 20

plt.rcParams.update({
    "font.family": "serif", "font.size": 8, "axes.labelsize": 8,
    "xtick.labelsize": 7, "ytick.labelsize": 7, "legend.fontsize": 7,
    "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2,
    "ytick.color": INK2, "text.color": INK, "pdf.fonttype": 42,
})


def rows(name):
    with open(SIM / name) as fh:
        return list(csv.DictReader(fh))


def headroom(L):
    beats = math.ceil((L - FCS) / 64)
    return (F_CMAC / beats) / (100e9 / ((L + OVH) * 8))


def fig_throughput():
    sim = [r for r in rows("throughput.csv") if r["frame_B"] != "65"]   # 65 overlaps 64
    Ls = list(range(64, 1519))
    fig, ax = plt.subplots(figsize=(3.5, 2.1))
    ax.axhline(1.0, color=INK2, lw=1, ls=(0, (4, 3)), zorder=1)
    ax.text(1500, 1.04, "100G line rate", ha="right", va="bottom", fontsize=7, color=INK2)
    ax.plot(Ls, [headroom(L) for L in Ls], color=S1, lw=1.2, zorder=2,
            label="Theoretical Bus Capacity")
    ax.plot([int(r["frame_B"]) for r in sim], [float(r["headroom"]) for r in sim],
            ls="none", marker="o", ms=3, mfc="orange", mec="#b34d12", mew=1, zorder=3,
            label="Measured")
    ax.annotate("worst-case frame size: 69 B\n(1.15× line rate)", xy=(69, 1.15),
                xytext=(90, 0.45), fontsize=7, color=INK,
                arrowprops=dict(arrowstyle="-", color=INK2, lw=0.8))
    ax.set_xscale("log")
    ticks = [64, 128, 256, 512, 1024, 1518]
    ax.set_xticks(ticks, [str(t) for t in ticks])
    ax.minorticks_off()
    ax.set_xlim(58, 1650)
    ax.set_ylim(0, 2.5)
    ax.set_xlabel("Ethernet frame size incl. FCS (bytes, log scale)")
    ax.set_ylabel("Throughput / 100G line rate")
    ax.grid(axis="y", color=GRID, lw=0.6)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.legend(loc="upper right", frameon=False, bbox_to_anchor=(1.0, 1.02))
    fig.tight_layout(pad=0.3)
    save(fig, "fig_throughput")


STAGES = ["in", "P", "H", "L1", "L2", "L3", "R1", "R2", "out"]   # in/out = register slices
PKT_COLORS = ["#257de0", "#f47230", "#00b894", "#6a4ce2"]     # categorical slots 1, 2, 3, 7


def fig_pipeline():
    """Pipeline (space-time) diagram: one row per beat, x = cycle, one box per stage.

    Partial (tail) beats are drawn pale: a 1 B beat still occupies every stage.
    """
    r = [x for x in rows("beatlane.csv") if x["side"] == "in"]
    for x in r:
        for k in ("cycle", "pkt", "frame_B", "tlast", "bytes"):
            x[k] = int(x[k])
    lat, n = len(STAGES), len(r)
    gap0 = 0.9                                    # extra space under row 0 for the latency arrow
    ys = [0.0] + [-(i + gap0) for i in range(1, n)]
    fig, ax = plt.subplots(figsize=(3.5, 2.6))
    g = 0.08
    for x, y in zip(r, ys):
        col = PKT_COLORS[x["pkt"] % len(PKT_COLORS)]
        frac = x["bytes"] / 64
        for k in range(lat):
            cx = x["cycle"] + k
            ax.add_patch(Rectangle((cx + g, y - 0.4), 1 - 2 * g, 0.8, fc=col, ec="none",
                                   alpha=1.0 if frac > 0.5 else 0.3, zorder=2))
        if x is r[0] or r[r.index(x) - 1]["pkt"] != x["pkt"]:
            ax.text(-3.4, y, f'{x["frame_B"]} B pkt', ha="right", va="center", fontsize=6.5, color=INK)
        ax.text(-0.4, y, f'{x["bytes"]} B', ha="right", va="center", fontsize=6, color=INK2)
    # stage header over row 0, flanked by host / CMAC
    yh = 0.75
    for k, name in enumerate(STAGES):
        ax.text(r[0]["cycle"] + k + 0.5, yh, name, ha="center", va="bottom", fontsize=5.5, color=INK2)
    ax.text(-0.4, yh + 0.12, "from host \u2192", ha="right", va="bottom", fontsize=6, color=INK)
    ax.text(r[0]["cycle"] + lat + 0.2, yh + 0.12, "\u2192 to CMAC", ha="left", va="bottom", fontsize=6, color=INK)
    # latency arrow directly under row 0
    ya = -0.5 - gap0 / 2 + 0.05
    ax.annotate("", xy=(r[0]["cycle"] + lat, ya), xytext=(r[0]["cycle"], ya),
                arrowprops=dict(arrowstyle="<->", color=INK, lw=0.8, shrinkA=0, shrinkB=0))
    ax.text(r[0]["cycle"] + lat + 0.3, ya, f"{lat} cycles = {lat / F_CMAC * 1e9:.1f} ns",
            ha="left", va="center", fontsize=6.5, color=INK)
    ax.text(-8.9, (ys[0] + ys[-1]) / 2, "beats, in arrival order", rotation=90,
            ha="center", va="center", fontsize=6.5, color=INK2)
    ax.annotate("", xy=(-8.2, ys[-1] - 0.3), xytext=(-8.2, ys[0] + 0.3),
                arrowprops=dict(arrowstyle="-|>", color=INK2, lw=0.8, shrinkA=0, shrinkB=0))
    last = r[-1]["cycle"] + lat
    ax.set_xlim(-9.4, last + 0.6)
    ax.set_ylim(ys[-1] - 0.9, yh + 0.9)
    ax.set_xticks(range(0, last + 1, 2))
    ax.set_yticks([])
    ax.set_xlabel("Clock cycle (322 MHz)", fontsize=7)
    ax.spines["bottom"].set_bounds(0, last)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    fig.tight_layout(pad=0.3)
    save(fig, "fig_pipeline")

def save(fig, name):
    fig.savefig(HERE / f"{name}.pdf")
    fig.savefig(HERE / f"{name}.png", dpi=200)
    plt.close(fig)
    print("wrote", name)


if __name__ == "__main__":
    fig_throughput()
    fig_pipeline()

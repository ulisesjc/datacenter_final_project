"""Charts for the report/slides from the experiment results.

    python bots/plot_results.py \
        --latency  bots/results/latency-2026-12-04T21-15-19.csv \
        --resources bots/results/capacity-2026-12-04T21-03-44-resources.txt \
        --pending-at 21:12:23 --stopped-at 21:12:39 --cleanup-at 21:14:05 \
        --out docs/figures

Needs matplotlib (pip install matplotlib). Writes PNGs at 200 dpi.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import statistics
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

# Colours: validated categorical slots 1-2 (blue, orange) on a white surface, plus
# neutral inks. Orange is under 3:1 contrast, so every series is also labelled
# directly and drawn with a distinct marker shape.
BLUE, ORANGE = "#257de0", "#f47230"
BLUE_LIGHT = "#84b9f3"          # sequential blue step 250, for a second segment of the same hue
INK, INK2 = "#191919", "#666666"
GRID, AXIS = "#e7e7e7", "#c2c2c2"
SURFACE = "#ffffff"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 10,
    "axes.edgecolor": AXIS,
    "axes.labelcolor": INK2,
    "axes.titlecolor": INK,
    "axes.titlesize": 12,
    "axes.titleweight": "bold",
    "axes.titlelocation": "left",
    "xtick.color": INK2,
    "ytick.color": INK2,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "figure.facecolor": SURFACE,
    "axes.facecolor": SURFACE,
    "savefig.facecolor": SURFACE,
})


def _grid(ax, axis="y"):
    ax.grid(axis=axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _subtitle(ax, text):
    ax.text(0, 1.02, text, transform=ax.transAxes, color=INK2, fontsize=9, va="bottom")


# ---------------------------------------------------------------- latency
def load_latency(path):
    rows = list(csv.DictReader(open(path)))
    out = {"cold": [], "warm": []}
    for r in rows:
        out[r["kind"]].append({k: float(r[k]) for k in ("ready_s", "bot_join_s", "joinable_s")})
    return out


def plot_latency_runs(lat, out_dir, target=120):
    """Every run as a dot, median as a bar-tick, against the 2-minute target."""
    fig, ax = plt.subplots(figsize=(7.2, 4.2))
    groups = [("cold", "New world", BLUE, "o"), ("warm", "Restored from\nCloud Storage", ORANGE, "s")]
    for i, (kind, label, color, marker) in enumerate(groups):
        ys = [r["joinable_s"] for r in lat[kind]]
        # deterministic horizontal jitter so overlapping runs stay visible
        xs = [i + (j - (len(ys) - 1) / 2) * 0.035 for j in range(len(ys))]
        ax.scatter(xs, ys, s=46, color=color, marker=marker, edgecolors=SURFACE, linewidths=1.5, zorder=3)
        med = statistics.median(ys)
        ax.hlines(med, i - 0.28, i + 0.28, color=INK, linewidth=2, zorder=4)
        ax.text(i + 0.31, med, f"median {med:.0f} s", va="center", color=INK, fontsize=9)
        ax.text(i + 0.31, max(ys), f"max {max(ys):.0f} s", va="center", color=INK2, fontsize=9)
    ax.axhline(target, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(1.5, target + 2, f"target: joinable within {target} s", ha="right", va="bottom", color=INK2, fontsize=9)
    ax.set_xticks([0, 1], [g[1] for g in groups])
    ax.tick_params(axis="x", length=0, labelcolor=INK)
    ax.set_xlim(-0.6, 1.75)
    ax.set_ylim(0, target + 20)
    ax.set_ylabel("Seconds from request until a player is in the world")
    _grid(ax)
    ax.set_title("Time to a joinable server (n=10 each)", pad=22)
    _subtitle(ax, "GCP e2-standard-4, Paper 26.1.2. Each dot is one run; the line is the median.")
    fig.tight_layout()
    path = os.path.join(out_dir, "latency_runs.png")
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


def plot_latency_breakdown(lat, out_dir):
    """Median time split into server start (request -> READY) and player connect."""
    fig, ax = plt.subplots(figsize=(7.2, 2.9))
    kinds = [("warm", "Restored from Cloud Storage"), ("cold", "New world")]
    for y, (kind, label) in enumerate(kinds):
        ready = statistics.median(r["ready_s"] for r in lat[kind])
        join = statistics.median(r["bot_join_s"] for r in lat[kind])
        ax.barh(y, ready, height=0.5, color=BLUE, edgecolor=SURFACE, linewidth=2)
        ax.barh(y, join, left=ready, height=0.5, color=BLUE_LIGHT, edgecolor=SURFACE, linewidth=2)
        ax.text(ready / 2, y, f"{ready:.0f} s", ha="center", va="center", color=SURFACE, fontsize=9, fontweight="bold")
        ax.text(ready + join + 1.5, y, f"{join:.0f} s  (total {ready + join:.0f} s)", va="center", color=INK, fontsize=9)
    ax.set_yticks(range(len(kinds)), [k[1] for k in kinds])
    ax.tick_params(axis="y", length=0, labelcolor=INK)
    ax.set_xlim(0, 110)
    ax.set_xlabel("Median seconds")
    _grid(ax, "x")
    # legend: always present for two series
    handles = [Patch(color=BLUE, label="Server start (request → READY)"),
               Patch(color=BLUE_LIGHT, label="Player connects")]
    ax.legend(handles=handles, loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2, frameon=False,
              fontsize=9, labelcolor=INK2, handlelength=1.2)
    ax.set_title("Where the startup time goes", pad=26)
    fig.tight_layout()
    path = os.path.join(out_dir, "latency_breakdown.png")
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# ---------------------------------------------------------------- capacity
SAMPLE_RE = re.compile(r"^=== (\d\d:\d\d:\d\d)")
NODE_RE = re.compile(r"^\S+\.internal\s+(\d+)m\s+\d+%\s+(\d+)Mi")
POD_RE = re.compile(r"^(mc-[0-9a-f]{8})\s+(\d+)m\s+(\d+)Mi")


def load_resources(path):
    samples, cur = [], None
    for line in open(path):
        if m := SAMPLE_RE.match(line):
            cur = {"t": m.group(1), "node_mem": None, "pods": {}}
            samples.append(cur)
        elif cur is not None and (m := NODE_RE.match(line)):
            cur["node_cpu"], cur["node_mem"] = int(m.group(1)), int(m.group(2))
        elif cur is not None and (m := POD_RE.match(line)):
            cur["pods"][m.group(1)] = (int(m.group(2)), int(m.group(3)))
    return [s for s in samples if s["node_mem"] is not None]


def _minutes(t, t0):
    f = "%H:%M:%S"
    return (datetime.strptime(t, f) - datetime.strptime(t0, f)).total_seconds() / 60


def plot_capacity_memory(samples, out_dir, pending_at=None, stopped_at=None, cleanup_at=None, total_gb=15.6):
    t0 = samples[0]["t"]
    if cleanup_at:  # drop the tail where the script deletes its own test servers
        samples = [s for s in samples if _minutes(s["t"], t0) <= _minutes(cleanup_at, t0)]
    xs = [_minutes(s["t"], t0) for s in samples]
    ys = [s["node_mem"] / 1024 for s in samples]
    fig, ax = plt.subplots(figsize=(7.2, 4.2))
    ax.plot(xs, ys, color=BLUE, linewidth=2, zorder=3)
    ax.axhline(total_gb, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(0.1, total_gb + 0.25, f"usable by Kubernetes: {total_gb:.1f} GiB", ha="left", va="bottom", color=INK2, fontsize=9)
    # label each time a new high in running game servers is reached
    most = 0
    for x, y, s in zip(xs, ys, samples):
        n = len(s["pods"])
        if n > most:
            ax.plot(x, y, "o", color=BLUE, markersize=5, markeredgecolor=SURFACE, markeredgewidth=1.5, zorder=4)
            ax.text(x, y + 0.45, str(n), ha="center", va="bottom", color=INK, fontsize=9)
            most = n
    peak = max(ys)
    for at, text in ((pending_at, "8th server requested:\nPENDING (no room)"),
                     (stopped_at, "server 1 stopped:\n8th one starts")):
        if not at:
            continue
        px = _minutes(at, t0)
        ax.axvline(px, color=INK2, linewidth=1, linestyle=(0, (2, 2)))
        ax.text(px - 0.12, 1.0 if at == pending_at else 4.0, text, ha="right", va="bottom", color=INK, fontsize=9,
                bbox=dict(facecolor=SURFACE, edgecolor="none", pad=1.5))
    ax.set_ylim(0, total_gb + 1.5)
    ax.set_xlim(0, xs[-1] + 0.2)
    ax.set_xlabel("Minutes since the experiment started")
    ax.set_ylabel("Memory used on the VM (GiB)")
    _grid(ax)
    ax.set_title(f"Memory fills up as servers start (peak {peak:.1f} GiB)", pad=22)
    _subtitle(ax, "Numbers mark how many game servers were running. Each reserves 2 GiB.")
    fig.tight_layout()
    path = os.path.join(out_dir, "capacity_memory.png")
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


def plot_per_server(samples, out_dir, limit_gb=2.0):
    """Memory of each server at the sample with the most servers running, vs its limit."""
    best = max(samples, key=lambda s: (len(s["pods"]), s["node_mem"]))
    pods = sorted(best["pods"].items(), key=lambda kv: kv[1][1], reverse=True)
    names = [p for p, _ in pods]
    mem = [m / 1024 for _, (_, m) in pods]
    cpu = [c for _, (c, _) in pods]
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    ys = list(range(len(names)))[::-1]
    ax.barh(ys, mem, height=0.6, color=BLUE, edgecolor=SURFACE, linewidth=2, zorder=3)
    for y, m, c in zip(ys, mem, cpu):
        ax.text(m - 0.04, y, f"{m:.2f} GiB", ha="right", va="center", color=SURFACE, fontsize=8.5,
                fontweight="bold", zorder=4)
        note = "  (starting up)" if c > 500 else ""
        ax.text(limit_gb + 0.06, y, f"{c / 1000:.2f} CPU{note}", va="center", color=INK, fontsize=8.5)
    ax.axvline(limit_gb, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(limit_gb - 0.03, -0.75, f"limit {limit_gb:.0f} GiB", ha="right", va="center", color=INK2, fontsize=9)
    ax.set_yticks(ys, names, fontsize=8.5)
    ax.tick_params(axis="y", length=0, labelcolor=INK2)
    ax.set_xlim(0, limit_gb + 0.75)
    ax.set_ylim(-1.1, len(names) - 0.5)
    ax.set_xlabel("Memory used (GiB)")
    _grid(ax, "x")
    ax.set_title("Each server uses most of its 2 GiB, but little CPU once running", pad=22)
    _subtitle(ax, "All 7 servers at the peak sample. CPU is shown to the right of the limit line.")
    fig.tight_layout()
    path = os.path.join(out_dir, "per_server_memory.png")
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--latency", required=True)
    p.add_argument("--resources", required=True)
    p.add_argument("--pending-at", help="HH:MM:SS (UTC) when the overflow server went PENDING")
    p.add_argument("--stopped-at", help="HH:MM:SS (UTC) when a running server was stopped to free room")
    p.add_argument("--cleanup-at", help="HH:MM:SS (UTC) when the script started deleting its servers")
    p.add_argument("--out", default="docs/figures")
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    lat = load_latency(a.latency)
    samples = load_resources(a.resources)
    for path in (plot_latency_runs(lat, a.out), plot_latency_breakdown(lat, a.out),
                 plot_capacity_memory(samples, a.out, a.pending_at, a.stopped_at, a.cleanup_at),
                 plot_per_server(samples, a.out)):
        print(path)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Plot every node's signal from a recording on one time axis.

Each node has its own clock, so just for viewing, samples are shifted onto the Pi's
clock using the typical gap between node time and Pi arrival time. That lines the
nodes up to within a few ms of network delay, which is fine for looking at the data.
The actual sync is done in analyze_pair.py, not here.

Usage:
python3 plot_session.py data/<session> (whole recording)
python3 plot_session.py data/<session> --start 60 --end 90 (zoom to 60-90 s)
Saves session_<channel>[_start-end].png in the session folder.
"""
import argparse
import glob
import os
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


def load_on_pi_clock(path):
    df = pd.read_csv(path)
    t = df["t_esp_us"].to_numpy(np.float64)
    rx = df["t_pi_rx_ns"].to_numpy(np.float64) / 1000.0
    v = df["value"].to_numpy(np.float64)
    # Split where the node restarted (its clock jumps backward) and align each part.
    cuts = np.concatenate([[0], np.where(np.diff(t) < -1e6)[0] + 1, [len(t)]])
    t_pi = np.empty_like(t)
    for a, b in zip(cuts[:-1], cuts[1:]):
        t_pi[a:b] = t[a:b] + np.median(rx[a:b] - t[a:b])
    order = np.argsort(t_pi)
    return t_pi[order], v[order]


def reduce(x, y, bins=4000):
    """Min/max per bin so spikes stay visible when there are too many points to draw."""
    if len(x) <= 2 * bins:
        return x, y
    edges = np.linspace(x[0], x[-1], bins + 1)
    idx = np.clip(np.searchsorted(edges, x, side="right") - 1, 0, bins - 1)
    xs, ys = [], []
    for b in np.unique(idx):
        m = idx == b
        yy = y[m]
        xm = x[m]
        i_lo, i_hi = int(np.argmin(yy)), int(np.argmax(yy))
        for i in sorted((i_lo, i_hi)):
            xs.append(xm[i])
            ys.append(yy[i])
    return np.array(xs), np.array(ys)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--channel", default="light")
    ap.add_argument("--start", type=float, default=None, help="seconds from start")
    ap.add_argument("--end", type=float, default=None, help="seconds from start")
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(args.session, f"node*_{args.channel}.csv")))
    if not files:
        raise SystemExit(f"No node*_{args.channel}.csv files in {args.session}")
    series = {}
    for f in files:
        node = int(re.search(r"node(\d+)_", os.path.basename(f)).group(1))
        series[node] = load_on_pi_clock(f)
    t0 = min(s[0][0] for s in series.values())

    fig, ax = plt.subplots(figsize=(12, 5))
    for node in sorted(series):
        t, v = series[node]
        x = (t - t0) / 1e6
        m = np.ones(len(x), bool)
        if args.start is not None:
            m &= x >= args.start
        if args.end is not None:
            m &= x <= args.end
        xr, yr = reduce(x[m], v[m])
        ax.plot(xr, yr, lw=0.8, label=f"node {node}")
    ax.set_xlabel("Time since recording start (s, Pi clock)")
    ax.set_ylabel("ADC value")
    ax.set_ylim(-50, 4150)
    ax.set_title(f"{os.path.basename(os.path.normpath(args.session))}: {args.channel}")
    ax.legend(loc="upper right")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    suffix = ""
    if args.start is not None or args.end is not None:
        end = f"{args.end:g}" if args.end is not None else "end"
        suffix = f"_{args.start or 0:g}-{end}"
    out = os.path.join(args.session, f"session_{args.channel}{suffix}.png")
    fig.savefig(out, dpi=140)
    print(f"Plot {out}")


if __name__ == "__main__":
    main()

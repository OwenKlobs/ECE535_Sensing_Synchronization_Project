#!/usr/bin/env python3
"""Network delay from a finished recording (deliverable 1). The nodes don't need to be on.

Each data packet is logged with the node's timestamp of its last sample (taken just
before sending) and the Pi's arrival time. The difference between the two is the
one-way delay plus the clock offset, which changes slowly because of drift.
Fitting a line through the fastest packets removes the clock part, so what's left is
each packet's extra delay compared to the fastest ones. That is the delay variation
an arrival-time timestamp would have. probes.py measures round-trip delay instead,
but it needs the nodes running.

Usage: python3 arrival_delay.py data/<session> [--node 1]
(all nodes are analyzed if --node is left out)
Saves arrival_delay_node<N>.png in the session folder.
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


def packets(path):
    df = pd.read_csv(path)
    t = df["t_esp_us"].to_numpy(np.float64)
    cuts = np.concatenate([[0], np.where(np.diff(t) < -1e6)[0] + 1, [len(t)]])
    i = int(np.argmax(np.diff(cuts))) # longest stretch without a node restart
    df = df.iloc[cuts[i]:cuts[i + 1]]
    g = df.groupby("seq").agg(t_last=("t_esp_us", "max"), rx_ns=("t_pi_rx_ns", "first"))
    return g["t_last"].to_numpy(np.float64), g["rx_ns"].to_numpy(np.float64) / 1000.0


def analyze(session, node, channel):
    t, rx = packets(os.path.join(session, f"node{node}_{channel}.csv"))
    d = rx - t # us: delay + clock difference
    x = (t - t[0]) / 1e6 # s on node clock
    # Lower envelope: fastest packet in each 10 s bin, then a line through those.
    bins = np.floor(x / 10).astype(int)
    bx, by = [], []
    for b in np.unique(bins):
        m = bins == b
        j = np.argmin(d[m])
        bx.append(x[m][j])
        by.append(d[m][j])
    slope, icpt = np.polyfit(bx, by, 1)
    extra = (d - (icpt + slope * x)) / 1000.0 # ms beyond the fastest packets
    extra -= np.percentile(extra, 1) # floor at ~0
    p = np.percentile(extra, [50, 95, 99])
    print(f"node {node}: {len(extra)} packets over {x[-1] / 60:.1f} min")
    print(f"  extra one-way delay (ms): median {p[0]:.2f}  p95 {p[1]:.2f}  p99 {p[2]:.2f}  "
          f"max {extra.max():.2f}  std {extra.std():.2f}")
    print(f"  Pi clock vs node clock: {slope:+.2f} ppm (by-product of the fit)")

    fig, ax = plt.subplots(2, 1, figsize=(9, 7))
    ax[0].plot(x, extra, ".", ms=2)
    ax[0].set_xlabel("Time on node clock (s)")
    ax[0].set_ylabel("Extra delay (ms)")
    ax[0].set_title(f"Node {node}: packet delay beyond the fastest packets")
    ax[1].hist(extra, bins=100)
    ax[1].set_xlabel("Extra one-way delay (ms)")
    ax[1].set_ylabel("Packets")
    fig.tight_layout()
    out = os.path.join(session, f"arrival_delay_node{node}.png")
    fig.savefig(out, dpi=140)
    print(f"  Plot {out}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--node", type=int, default=None)
    ap.add_argument("--channel", default="light")
    args = ap.parse_args()
    if args.node is not None:
        nodes = [args.node]
    else:
        files = glob.glob(os.path.join(args.session, f"node*_{args.channel}.csv"))
        nodes = sorted(int(re.search(r"node(\d+)_", os.path.basename(f)).group(1)) for f in files)
    for n in nodes:
        analyze(args.session, n, args.channel)


if __name__ == "__main__":
    main()

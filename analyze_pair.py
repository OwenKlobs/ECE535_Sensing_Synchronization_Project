#!/usr/bin/env python3
"""Estimate the clock offset and drift between two nodes from events they both saw
(deliverable 2). If the session has PPS files, the estimate is also compared to the
PPS ground truth.

Same sensor on both nodes:
python3 analyze_pair.py data/<session> --a 1 --b 2 --cha light --chb light

Different sensors, e.g. light on A and IMU on B:
python3 analyze_pair.py data/<session> --cha light --chb imu --pola rise --polb both
"""
import argparse
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import sync_lib as sl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--a", type=int, default=1)
    ap.add_argument("--b", type=int, default=2)
    ap.add_argument("--cha", default="light")
    ap.add_argument("--chb", default="light")
    ap.add_argument("--pola", default="rise", choices=["rise", "fall", "both"])
    ap.add_argument("--polb", default="rise", choices=["rise", "fall", "both"])
    ap.add_argument("--k", type=float, default=8.0, help="detection threshold (robust stds)")
    ap.add_argument("--min-rise", type=float, default=150, help="smallest light change counted (ADC counts)")
    ap.add_argument("--window-min", type=float, default=10.0, help="rolling window (HAEST: 10)")
    ap.add_argument("--tol-ms", type=float, default=5.0, help="final matching tolerance")
    args = ap.parse_args()

    ta_raw, va = sl.load_channel(args.session, args.a, args.cha)
    tb_raw, vb = sl.load_channel(args.session, args.b, args.chb)
    ev_a, _ = sl.detect_events(ta_raw, va, args.pola, args.k, min_rise=args.min_rise)
    ev_b, _ = sl.detect_events(tb_raw, vb, args.polb, args.k, min_rise=args.min_rise)
    print(f"Detected events: node {args.a} {len(ev_a)}, node {args.b} {len(ev_b)}")

    pairs = sl.match_events(ev_a, ev_b, tol_fine_us=args.tol_ms * 1000, verbose=True)
    print(f"Mutual events kept after matching/filtering: {len(pairs)}")
    if len(pairs) < 3:
        raise SystemExit("Not enough mutual events. Check thresholds or add more flashes.")
    ea, eb = ev_a[pairs[:, 0]], ev_b[pairs[:, 1]]
    est = sl.fit_clock(ea, eb)

    roll = sl.rolling_estimates(ea, eb, args.window_min * 60)
    xs = (ea - ea[0]) / 1e6
    fig, ax = plt.subplots(2, 1, figsize=(9, 7), sharex=True)
    ax[0].plot(xs, (eb - ea) / 1e3, ".", ms=5, label="sensed events")
    ax[0].set_ylabel("t_B - t_A (ms)")
    ax[0].set_title(f"Node {args.a} ({args.cha}) vs node {args.b} ({args.chb})")
    ax[1].axhline(0, color="gray", lw=0.5)
    ax[1].set_xlabel("Time on node A clock (s)")

    have_pps = all(os.path.exists(os.path.join(args.session, f"node{n}_pps.csv"))
                   for n in (args.a, args.b))
    if have_pps:
        gt, pa, pb = sl.ground_truth(*sl.load_pps(args.session, args.a),
                                     *sl.load_pps(args.session, args.b))
        err = est["predict"](ea) - gt["predict"](ea)
        print("\n                 estimate        ground truth (PPS)")
        print(f"drift (ppm)    {est['drift_ppm']:+10.3f}      {gt['drift_ppm']:+10.3f}")
        print(f"offset (us)    {est['predict'](ea[0]):+14.1f}  {gt['predict'](ea[0]):+14.1f}   (at first event)")
        print(f"drift error    {est['drift_ppm'] - gt['drift_ppm']:+.3f} ppm")
        print(f"clock error at events: mean {np.mean(err):+.1f} us, |mean| {np.mean(np.abs(err)):.1f} us, "
              f"std {np.std(err):.1f} us")
        print(f"event fit residual std {est['resid_std_us']:.1f} us,  PPS fit residual std "
              f"{gt['resid_std_us']:.1f} us")
        if roll:
            rerr = np.array([p - gt["predict"](t) for t, p, _, _ in roll])
            print(f"rolling {args.window_min:g}-min window ({len(roll)} estimates): clock error "
                  f"mean {np.mean(rerr):+.1f} us, std {np.std(rerr):.1f} us")
        ax[0].plot((pa - ea[0]) / 1e6, (pb - pa) / 1e3, "-", lw=1, label="PPS ground truth")
        ax[1].plot(xs, err, ".", ms=5)
        ax[1].set_ylabel("Clock error vs PPS (us)")
    else:
        print("\nNo PPS files found, so there is no ground truth to score against.")
        print(f"drift (ppm)    {est['drift_ppm']:+10.3f}")
        print(f"offset (us)    {est['predict'](ea[0]):+14.1f}   (at first event)")
        print(f"event fit residual std {est['resid_std_us']:.1f} us")
        if roll:
            drifts = [d for _, _, d, _ in roll]
            print(f"rolling {args.window_min:g}-min window drift: "
                  f"{min(drifts):+.3f} to {max(drifts):+.3f} ppm over {len(roll)} estimates")
        ax[0].plot(xs, est["predict"](ea) / 1e3, "-", lw=1, label="fitted line")
        ax[1].plot(xs, (eb - ea) - est["predict"](ea), ".", ms=5)
        ax[1].set_ylabel("Residual from fit (us)")
    ax[0].legend()
    fig.tight_layout()
    out = os.path.join(args.session, f"pair_{args.a}{args.cha}_{args.b}{args.chb}.png")
    fig.savefig(out, dpi=140)
    print(f"Plot {out}")


if __name__ == "__main__":
    main()

"""Shared sync functions used on the gateway. A simplified version of the HAEST pipeline.

- detect_events: finds events by thresholding the derivative of the Savitzky-Golay
  smoothed signal (HAEST IV-F)
- match_events: pairs up events seen by both nodes and drops ambiguous ones (HAEST IV-E)
- fit_clock: fits a line through (t_A, t_B - t_A), slope = drift, intercept = offset
- ground_truth: same fit, but using the wired PPS edges

Sign convention: d = t_B - t_A (node B clock minus node A clock).
Drift in ppm = microseconds node B gains on node A per second.
"""
import os

import numpy as np
import pandas as pd
from scipy.signal import find_peaks, savgol_filter
from scipy.stats import theilslopes


# ----- loading -----
def load_channel(session, node, channel):
    df = pd.read_csv(os.path.join(session, f"node{node}_{channel}.csv"))
    df = df.drop_duplicates("t_esp_us").sort_values("t_esp_us")
    return df["t_esp_us"].to_numpy(np.float64), df["value"].to_numpy(np.float64)


def load_pps(session, node):
    df = pd.read_csv(os.path.join(session, f"node{node}_pps.csv")).sort_values("t_esp_us")
    return df["t_esp_us"].to_numpy(np.float64), df["t_pi_rx_ns"].to_numpy(np.float64)


# ----- event detection -----
def detect_events(t_us, v, polarity="rise", k=8.0, min_gap_s=1.0, sg_window=11, sg_order=3,
                  min_rise=150):
    """Return refined event times (node clock, us) and their strengths.

    1. Savitzky-Golay low-pass keeps edge shape while removing noise.
    2. First derivative: the rising edge is more consistent across nodes than the peak.
    3. Peaks above a noise-relative threshold (median + k * robust std).
    4. Keep only edges where the light level actually changes by >= min_rise ADC counts
       (compares 5-25 ms before vs after). Stops flicker being counted when the signal
       is nearly flat and the noise threshold collapses toward zero.
    5. Parabolic interpolation gives sub-sample timing.
    """
    smooth = savgol_filter(v, sg_window, sg_order)
    d = np.gradient(smooth, t_us)
    if polarity == "fall":
        d = -d
    elif polarity == "both":
        d = np.abs(d)
    mad = np.median(np.abs(d - np.median(d))) * 1.4826 + 1e-12
    thr = np.median(d) + k * mad
    fs = 1e6 / np.median(np.diff(t_us))
    idx, props = find_peaks(d, height=thr, distance=max(1, int(min_gap_s * fs)))
    n5, n25 = max(1, int(0.005 * fs)), max(2, int(0.025 * fs))
    keep = []
    for j, i in enumerate(idx):
        if i - n25 < 0 or i + n25 >= len(smooth):
            continue
        step = np.median(smooth[i + n5:i + n25]) - np.median(smooth[i - n25:i - n5])
        if polarity == "fall":
            step = -step
        elif polarity == "both":
            step = abs(step)
        if step >= min_rise:
            keep.append(j)
    idx = idx[keep]
    props = {"peak_heights": props["peak_heights"][keep]}
    # Use the first strong rise, not the strongest one. A light that flickers or a switch
    # that bounces as it turns on makes two or three rises a few ms apart; picking the
    # strongest lets each node choose a different one, which splits the offsets into bands.
    look = max(2, int(0.02 * fs))
    first = []
    for i in idx:
        lo = max(1, i - look)
        j = i
        for k in range(lo, i):
            if d[k] >= d[k - 1] and d[k] >= d[k + 1] and d[k] >= 0.4 * d[i]:
                j = k
                break
        first.append(j)
    idx = np.asarray(first, dtype=int)
    times = []
    for i in idx:
        if 0 < i < len(d) - 1:
            y0, y1, y2 = d[i - 1], d[i], d[i + 1]
            den = y0 - 2 * y1 + y2
            delta = 0.5 * (y0 - y2) / den if den != 0 else 0.0
            delta = float(np.clip(delta, -0.5, 0.5))
            step = (t_us[i + 1] - t_us[i - 1]) / 2
            times.append(t_us[i] + delta * step)
        else:
            times.append(t_us[i])
    return np.array(times), props["peak_heights"]


# ----- matching -----
def coarse_offset(ta, tb, bin_us=20_000):
    """Most common t_B - t_A over all event pairs. True pairs pile up in one bin."""
    diffs = (tb[None, :] - ta[:, None]).ravel()
    bins = np.floor(diffs / bin_us).astype(np.int64)
    vals, counts = np.unique(bins, return_counts=True)
    return (vals[np.argmax(counts)] + 0.5) * bin_us


def _pair(ta, tb, predict, tol_us):
    """Keep a pair only if exactly one B event lies inside the window (ambiguity filter)."""
    pairs, used = [], set()
    for i, a in enumerate(ta):
        c = np.where(np.abs(tb - a - predict(a)) < tol_us)[0]
        if len(c) == 1 and c[0] not in used:
            pairs.append((i, c[0]))
            used.add(c[0])
    return np.array(pairs, dtype=int).reshape(-1, 2)


def match_events(ta, tb, tol_coarse_us=100_000, tol_fine_us=5_000, verbose=False):
    off0 = coarse_offset(ta, tb)
    pairs = _pair(ta, tb, lambda a: off0, tol_coarse_us)
    if verbose:
        print(f"  coarse pass: {len(pairs)} pairs within +/-{tol_coarse_us / 1000:.0f} ms "
              f"of the most common offset")
    if len(pairs) >= 3:
        fit = fit_clock(ta[pairs[:, 0]], tb[pairs[:, 1]])
        if verbose:
            res = np.abs((tb[pairs[:, 1]] - ta[pairs[:, 0]]) - fit["predict"](ta[pairs[:, 0]]))
            print("  how far each coarse pair sits from the fitted line:")
            for lim in (1, 5, 20, 50):
                print(f"    within {lim:>2} ms: {int((res < lim * 1000).sum())}")
        pairs = _pair(ta, tb, fit["predict"], tol_fine_us)
        if verbose:
            print(f"  fine pass: {len(pairs)} pairs within +/-{tol_fine_us / 1000:g} ms")
    return pairs


# ----- clock fit -----
def fit_clock(ta, tb, clip_sigma=3.0, iters=5, floor_us=50.0):
    """Line d = offset + drift * (t_A - t_ref), robust to outliers.

    Starts from a Theil-Sen line (median of pairwise slopes), which a few bad events
    cannot drag away, then refines with least squares, dropping points more than
    clip_sigma robust standard deviations (from the median absolute deviation) off
    the line. floor_us stops it discarding good points when the fit is very tight.
    """
    ta, tb = np.asarray(ta, float), np.asarray(tb, float)
    t_ref = ta[0]
    x = (ta - t_ref) / 1e6 # seconds on A's clock
    d = tb - ta # us
    if len(x) >= 5:
        slope, icpt, _, _ = theilslopes(d, x)
    else:
        slope, icpt = np.polyfit(x, d, 1)
    keep = np.ones(len(x), bool)
    for _ in range(iters):
        res = d - (icpt + slope * x)
        scale = max(1.4826 * np.median(np.abs(res - np.median(res))), floor_us)
        new = np.abs(res - np.median(res)) < clip_sigma * scale
        if new.sum() < 3:
            break
        keep = new
        slope, icpt = np.polyfit(x[keep], d[keep], 1)
    res = d - (icpt + slope * x)

    def predict(t_a):
        return icpt + slope * ((np.asarray(t_a, float) - t_ref) / 1e6)

    return {"drift_ppm": slope, "offset_us": icpt, "t_ref": t_ref, "n": int(keep.sum()),
            "resid_std_us": float(np.std(res[keep])), "keep": keep, "x_s": x, "d_us": d,
            "predict": predict}


# ----- ground truth -----
def ground_truth(pps_a, rx_a, pps_b, rx_b):
    """Pair PPS edges by Pi arrival time (unambiguous, network delay << 0.5 s)."""
    ia, ib = [], []
    j = 0
    for i, r in enumerate(rx_a):
        while j < len(rx_b) - 1 and abs(rx_b[j + 1] - r) < abs(rx_b[j] - r):
            j += 1
        if len(rx_b) and abs(rx_b[j] - r) < 0.5e9:
            ia.append(i)
            ib.append(j)
    ta, tb = pps_a[ia], pps_b[ib]
    return fit_clock(ta, tb, clip_sigma=5.0), ta, tb


def rolling_estimates(ta_ev, tb_ev, window_s=600, step_s=60):
    """HAEST-style estimate over a rolling window, evaluated at each window end."""
    out = []
    if len(ta_ev) < 3:
        return out
    start, stop = ta_ev[0], ta_ev[-1]
    end = start + min(window_s, (stop - start)) * 1e6
    while end <= stop + 1:
        m = (ta_ev > end - window_s * 1e6) & (ta_ev <= end)
        if m.sum() >= 3:
            f = fit_clock(ta_ev[m], tb_ev[m])
            out.append((end, float(f["predict"](end)), f["drift_ppm"], int(m.sum())))
        end += step_s * 1e6
    return out

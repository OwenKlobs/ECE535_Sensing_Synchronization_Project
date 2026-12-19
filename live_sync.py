"""Live time sync on the gateway, used for the demo. Runs the same steps as
analyze_pair.py on the incoming data once per second.

For each new event seen by both nodes it prints:
- the measured clock offset (node B time minus node A time for that event)
- the drift fitted over the last 10 minutes of events (same window as HAEST)
- the prediction error: how far the event's offset was from what a model fitted
  only on earlier events predicted. Small errors mean node B's timestamps can be
  converted to node A's timeline using the model alone.

receiver.py creates one LiveSync, and the web page reads its snapshot from /sync.
"""
import os
import sys
import threading
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "analysis"))
import sync_lib as sl # noqa: E402


class LiveSync:
    def __init__(self, buffer, a=(1, "light"), b=(2, "light"), window_s=600, min_rise=150,
                 detect_s=15):
        self.buf = buffer
        self.a, self.b = a, b
        self.window_s = window_s
        self.min_rise = min_rise
        self.detect_s = detect_s
        self.events = {a: [], b: []}
        self.seen = set()
        self.last_t = {a: None, b: None}
        self.model = None # once trusted, matching follows the fitted line instead of re-guessing
        self.lock = threading.Lock()
        self.snap = {"ready": False, "a": self.label(a), "b": self.label(b)}

    @staticmethod
    def label(key):
        return f"node {key[0]} {key[1]}"

    def _min_rise(self, channel):
        # IMU data is a spike (change in acceleration), not a step, so no step-size check.
        return 0 if channel == "imu" else self.min_rise

    def _reset(self, why):
        print(f"[sync] {why}: starting the sync over")
        self.events = {self.a: [], self.b: []}
        self.seen = set()
        self.model = None

    def _detect(self, key):
        latest = self.buf.latest_t(*key)
        if latest is not None and self.last_t[key] is not None and latest < self.last_t[key] - 1e6:
            self._reset(f"{self.label(key)} clock jumped back (node restarted)")
        self.last_t[key] = latest
        t, v = self.buf.recent(key[0], key[1], self.detect_s)
        if len(t) < 2000:
            return
        found, _ = sl.detect_events(t, v, "rise", 8.0, min_rise=self._min_rise(key[1]))
        lst = self.events[key]
        for e in found:
            if not lst or np.min(np.abs(np.asarray(lst[-50:]) - e)) > 300_000:
                lst.append(float(e))
        lst.sort()

    def step(self):
        self._detect(self.a)
        self._detect(self.b)
        ta = np.asarray(self.events[self.a])
        tb = np.asarray(self.events[self.b])
        if len(ta) < 3 or len(tb) < 3:
            return
        pairs = None
        if self.model is not None:
            # Follow the current model so periodic flashes can't flip the match by one period.
            rough = sl._pair(ta, tb, self.model, 20_000)
            if len(rough) >= 3:
                f = sl.fit_clock(ta[rough[:, 0]], tb[rough[:, 1]])
                pairs = sl._pair(ta, tb, f["predict"], 5_000)
        if pairs is None or len(pairs) < 3:
            pairs = sl.match_events(ta, tb)
        if len(pairs) < 3:
            return
        ea, eb = ta[pairs[:, 0]], tb[pairs[:, 1]]
        order = np.argsort(ea)
        ea, eb = ea[order], eb[order]
        d = eb - ea

        for i in range(len(ea)):
            key = int(round(ea[i] / 1000))
            if key in self.seen:
                continue
            self.seen.add(key)
            prev = (ea < ea[i]) & (ea >= ea[i] - self.window_s * 1e6)
            msg = ""
            if prev.sum() >= 3:
                f = sl.fit_clock(ea[prev], eb[prev])
                err = d[i] - float(f["predict"](ea[i]))
                msg = f"  drift={f['drift_ppm']:+.2f} ppm  prediction error={err:+.0f} us"
            print(f"[sync] event {len(self.seen):3d}  t_A={ea[i] / 1e6:10.4f} s  "
                  f"offset(B-A)={d[i] / 1000:+.3f} ms{msg}")

        recent = ea >= ea[-1] - self.window_s * 1e6
        fit = sl.fit_clock(ea[recent], eb[recent])
        if len(ea) >= 5:
            self.model = fit["predict"]
        last_err = None
        last_event = None
        prev = ea < ea[-1]
        if prev.sum() >= 3:
            # Convert node B's stamp of the newest event using a model fitted on earlier
            # events only, then compare with node A's stamp of the same event.
            f = sl.fit_clock(ea[prev], eb[prev])
            b_conv = eb[-1] - float(f["predict"](ea[-1]))
            last_err = float(b_conv - ea[-1])
            last_event = {"a_s": ea[-1] / 1e6, "b_s": eb[-1] / 1e6, "b_conv_s": b_conv / 1e6,
                          "diff_us": float(b_conv - ea[-1])}

        base = float(d[0])
        x = (ea - ea[0]) / 1e6
        xs = np.array([x[recent][0], x[-1]])
        ys = fit["predict"](ea[0] + xs * 1e6) - base

        with self.lock:
            self.snap = {
                "ready": True, "a": self.label(self.a), "b": self.label(self.b),
                "n": int(len(ea)), "n_window": int(recent.sum()),
                "drift_ppm": float(fit["drift_ppm"]),
                "offset_us": float(fit["predict"](ea[-1])),
                "resid_us": float(fit["resid_std_us"]),
                "last_err_us": last_err,
                "base_us": base,
                "x": x.round(3).tolist(), "y": (d - base).round(1).tolist(),
                "fit_x": xs.round(3).tolist(), "fit_y": ys.round(1).tolist(),
                "last_event": last_event,
            }

    def snapshot(self):
        with self.lock:
            return dict(self.snap)

    def start(self):
        def loop():
            while True:
                try:
                    self.step()
                except Exception as exc: # keep the receiver alive no matter what
                    print(f"[sync] error: {exc}")
                time.sleep(1.0)

        threading.Thread(target=loop, daemon=True).start()
        print(f"[sync] live sync running: {self.label(self.a)} vs {self.label(self.b)}")

"""Gateway monitor web page, served by the Pi to any browser on the same network.

receiver.py feeds samples into LiveBuffer and starts the web server. Open
http://<pi-hostname>.local:8000 on a laptop to see the raw sensor signals and, when
live sync is on, the clock offset at each matched event with the fitted drift line.
Only uses the standard library and a plain <canvas>, so nothing extra to install.
"""
import json
import socket
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np

MAX_SECONDS = 60


class LiveBuffer:
    def __init__(self, rate_hz=1000):
        self.lock = threading.Lock()
        self.maxlen = MAX_SECONDS * rate_hz
        self.series = {} # (node, channel name) -> deque of (t_us, value)
        self.pps = {} # node -> count of PPS edges seen

    def add_samples(self, node, channel, samples):
        key = (node, channel)
        with self.lock:
            d = self.series.get(key)
            if d is None:
                d = self.series[key] = deque(maxlen=self.maxlen)
            elif d and samples and samples[0][0] < d[-1][0] - 1e6:
                d.clear() # node restarted: its clock began again at zero
            d.extend(samples)

    def add_pps(self, node):
        with self.lock:
            self.pps[node] = self.pps.get(node, 0) + 1

    def recent(self, node, channel, seconds):
        """Last `seconds` of one series as numpy arrays (t_us, value), sorted by time."""
        with self.lock:
            d = self.series.get((node, channel))
            data = list(d) if d else []
        if not data:
            return np.array([]), np.array([])
        arr = np.asarray(data, dtype=np.float64)
        arr = arr[arr[:, 0] >= arr[-1, 0] - seconds * 1e6]
        arr = arr[np.argsort(arr[:, 0], kind="stable")]
        return arr[:, 0], arr[:, 1]

    def latest_t(self, node, channel):
        with self.lock:
            d = self.series.get((node, channel))
            return d[-1][0] if d else None

    def snapshot(self, seconds, points=1200):
        """Last `seconds` of each series, reduced to min/max pairs so spikes survive."""
        out = {}
        with self.lock:
            items = [(k, list(d)) for k, d in self.series.items()]
            pps = dict(self.pps)
        for (node, ch), data in sorted(items):
            if not data:
                continue
            t_end = data[-1][0]
            t_start = t_end - seconds * 1e6
            sel = [(t, v) for t, v in data if t >= t_start]
            xs, ys = [], []
            nbins = max(1, points // 2)
            if len(sel) <= points:
                xs = [(t - t_end) / 1e6 for t, _ in sel]
                ys = [v for _, v in sel]
            else:
                width = (seconds * 1e6) / nbins
                bins = {}
                for t, v in sel:
                    b = int((t - t_start) / width)
                    lo, hi = bins.get(b, (v, v))
                    bins[b] = (min(lo, v), max(hi, v))
                for b in sorted(bins):
                    lo, hi = bins[b]
                    x = (t_start + (b + 0.5) * width - t_end) / 1e6
                    xs += [x, x]
                    ys += [lo, hi]
            n = len(sel)
            span = (sel[-1][0] - sel[0][0]) / 1e6 if n > 1 else 0
            out[f"{node}:{ch}"] = {"node": node, "channel": ch, "x": xs, "y": ys,
                                   "last": data[-1][1], "rate": round((n - 1) / span, 1) if span else 0,
                                   "pps": pps.get(node, 0)}
        return out


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Gateway monitor</title>
<style>
body{margin:0;padding:18px 22px;background:#fff;color:#111;font:15px "DejaVu Sans",Arial,sans-serif}
.mono{font-family:"DejaVu Sans Mono",Consolas,monospace}
header{display:flex;justify-content:space-between;align-items:baseline;border-bottom:2px solid #111;padding-bottom:6px;margin-bottom:12px}
h1{font-size:20px;font-weight:bold;margin:0}
#status{font-size:13px;color:#444}
.readouts{display:grid;grid-template-columns:repeat(5,1fr);border:1px solid #999;margin-bottom:14px}
.ro{padding:8px 10px;border-right:1px solid #ccc}
.ro:last-child{border-right:0}
.ro .k{font-size:12px;color:#555}
.ro .v{font-size:22px;margin-top:2px}
.panel{border:1px solid #999;margin-bottom:14px}
.ph{display:flex;justify-content:space-between;align-items:center;background:#f2f2f2;border-bottom:1px solid #999;padding:5px 10px;font-size:13px}
.ph b{font-size:14px}
button{font:13px "DejaVu Sans",Arial,sans-serif;padding:2px 9px;border:1px solid #888;background:#fff;cursor:pointer;margin-left:3px}
button.on{background:#111;color:#fff;border-color:#111}
canvas{display:block;width:100%;height:300px}
.note{font-size:12px;color:#555;padding:4px 10px 6px}
table{border-collapse:collapse;width:100%;font-size:15px}
td{border-top:1px solid #ddd;padding:6px 10px}
td.k{color:#555;width:38%}
</style></head><body>
<header><h1>Time sync via sensing: gateway monitor</h1><div id="status" class="mono">waiting for nodes</div></header>

<div class="readouts">
  <div class="ro"><div class="k">Clock offset, B &minus; A</div><div class="v mono" id="r_off">&mdash;</div></div>
  <div class="ro"><div class="k">Relative drift</div><div class="v mono" id="r_drift">&mdash;</div></div>
  <div class="ro"><div class="k">Matched events</div><div class="v mono" id="r_n">&mdash;</div></div>
  <div class="ro"><div class="k">Last prediction error</div><div class="v mono" id="r_err">&mdash;</div></div>
  <div class="ro"><div class="k">Fit residual (std)</div><div class="v mono" id="r_res">&mdash;</div></div>
</div>

<div class="panel">
  <div class="ph"><b>Sensor signals</b>
    <span>window <button data-s="5">5 s</button><button data-s="10" class="on">10 s</button><button data-s="30">30 s</button><button data-s="60">60 s</button><button id="pause">pause</button></span></div>
  <canvas id="sig"></canvas>
  <div class="note mono" id="legend"></div>
</div>

<div class="panel">
  <div class="ph"><b>Clock offset at each matched event</b><span class="mono" id="pairlabel"></span></div>
  <canvas id="off"></canvas>
  <div class="note" id="offnote">Each dot is one event both nodes saw. The slope of the line is the drift.</div>
</div>

<div class="panel">
  <div class="ph"><b>Newest matched event, converted</b><span>model fitted on earlier events only</span></div>
  <table class="mono">
    <tr><td class="k">Node A stamped it at</td><td id="c_a">&mdash;</td></tr>
    <tr><td class="k">Node B stamped it at</td><td id="c_b">&mdash;</td></tr>
    <tr><td class="k">Node B stamp on node A's clock</td><td id="c_ba">&mdash;</td></tr>
    <tr><td class="k">Difference from node A</td><td id="c_d">&mdash;</td></tr>
  </table>
</div>

<script>
const C = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728"];
let seconds = 10, paused = false, sig = null, sync = null;
document.querySelectorAll("button[data-s]").forEach(b => b.onclick = () => {
  seconds = +b.dataset.s;
  document.querySelectorAll("button[data-s]").forEach(x => x.classList.toggle("on", x === b));
});
document.getElementById("pause").onclick = e => { paused = !paused; e.target.textContent = paused ? "resume" : "pause"; };

function setup(cv) {
  const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  cv.width = W * dpr; cv.height = H * dpr;
  const ctx = cv.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
  return [ctx, W, H];
}
function niceStep(range, target) {
  const raw = range / target, p = Math.pow(10, Math.floor(Math.log10(raw))), m = raw / p;
  return (m < 1.5 ? 1 : m < 3.5 ? 2 : m < 7.5 ? 5 : 10) * p;
}
function axes(ctx, W, H, x0, x1, y0, y1, xlabel, ylabel) {
  const L = 70, R = 14, T = 10, B = 40, pw = W - L - R, ph = H - T - B;
  const X = x => L + (x - x0) / (x1 - x0) * pw, Y = y => T + ph - (y - y0) / (y1 - y0) * ph;
  ctx.font = "12px DejaVu Sans, Arial"; ctx.fillStyle = "#333"; ctx.lineWidth = 1;
  const ys = niceStep(y1 - y0, 5);
  for (let v = Math.ceil(y0 / ys) * ys; v <= y1 + 1e-9; v += ys) {
    ctx.strokeStyle = "#e3e3e3"; ctx.beginPath(); ctx.moveTo(L, Y(v)); ctx.lineTo(L + pw, Y(v)); ctx.stroke();
    ctx.textAlign = "right"; ctx.fillText(+v.toFixed(6), L - 6, Y(v) + 4);
  }
  const xs = niceStep(x1 - x0, 8);
  for (let v = Math.ceil(x0 / xs) * xs; v <= x1 + 1e-9; v += xs) {
    ctx.strokeStyle = "#e3e3e3"; ctx.beginPath(); ctx.moveTo(X(v), T); ctx.lineTo(X(v), T + ph); ctx.stroke();
    ctx.textAlign = "center"; ctx.fillText(+v.toFixed(6), X(v), T + ph + 16);
  }
  ctx.strokeStyle = "#111"; ctx.strokeRect(L, T, pw, ph);
  ctx.textAlign = "center"; ctx.fillText(xlabel, L + pw / 2, H - 6);
  ctx.save(); ctx.translate(14, T + ph / 2); ctx.rotate(-Math.PI / 2); ctx.fillText(ylabel, 0, 0); ctx.restore();
  return [X, Y, L, T, pw, ph];
}
function drawSignals() {
  const [ctx, W, H] = setup(document.getElementById("sig"));
  const keys = sig ? Object.keys(sig) : [];
  let ymax = 4095;
  if (keys.length && keys.every(k => sig[k].channel === "imu")) ymax = Math.max(100, ...keys.map(k => Math.max(...sig[k].y, 0)));
  const [X, Y, L, T, pw, ph] = axes(ctx, W, H, -seconds, 0, 0, ymax, "time before now (s)", "ADC counts");
  ctx.save(); ctx.beginPath(); ctx.rect(L, T, pw, ph); ctx.clip();
  keys.forEach((k, i) => {
    const d = sig[k]; ctx.strokeStyle = C[i % C.length]; ctx.lineWidth = 1; ctx.beginPath();
    let first = true;
    for (let j = 0; j < d.x.length; j++) {
      if (d.x[j] < -seconds) continue;
      const px = X(d.x[j]), py = Y(Math.min(d.y[j], ymax));
      if (first) { ctx.moveTo(px, py); first = false; } else ctx.lineTo(px, py);
    }
    ctx.stroke();
  });
  ctx.restore();
  document.getElementById("legend").innerHTML = keys.map((k, i) => {
    const d = sig[k];
    return `<span style="color:${C[i % C.length]}">&#9632;</span> node ${d.node} ${d.channel}: ${d.last} counts, ${d.rate.toFixed(1)} samples/s, PPS ${d.pps}`;
  }).join("&nbsp;&nbsp;&nbsp;");
  document.getElementById("status").textContent = keys.length ? `${keys.length} stream(s) live` : "waiting for nodes";
}
function drawOffsets() {
  const [ctx, W, H] = setup(document.getElementById("off"));
  if (!sync || !sync.ready) {
    axes(ctx, W, H, 0, 60, -1, 1, "time on node A clock since first matched event (s)", "offset change (ms)");
    ctx.fillStyle = "#555"; ctx.font = "14px DejaVu Sans, Arial"; ctx.textAlign = "center";
    ctx.fillText("waiting for 3 events seen by both nodes", W / 2, H / 2);
    return;
  }
  const xs = sync.x, ys = sync.y.map(v => v / 1000);
  const fy = sync.fit_y.map(v => v / 1000);
  const all = ys.concat(fy);
  let y0 = Math.min(...all), y1 = Math.max(...all), pad = Math.max((y1 - y0) * 0.15, 0.05);
  const x1 = Math.max(xs[xs.length - 1], 10);
  const [X, Y, L, T, pw, ph] = axes(ctx, W, H, 0, x1 * 1.02, y0 - pad, y1 + pad,
    "time on node A clock since first matched event (s)", "offset change (ms)");
  ctx.save(); ctx.beginPath(); ctx.rect(L, T, pw, ph); ctx.clip();
  ctx.strokeStyle = C[1]; ctx.lineWidth = 2; ctx.beginPath();
  ctx.moveTo(X(sync.fit_x[0]), Y(fy[0])); ctx.lineTo(X(sync.fit_x[1]), Y(fy[1])); ctx.stroke();
  ctx.fillStyle = C[0];
  for (let i = 0; i < xs.length; i++) { ctx.beginPath(); ctx.arc(X(xs[i]), Y(ys[i]), 3, 0, 2 * Math.PI); ctx.fill(); }
  ctx.restore();
  document.getElementById("pairlabel").textContent = `${sync.b} minus ${sync.a}, relative to ${(sync.base_us / 1e6).toFixed(6)} s`;
}
function fmtUs(v) { return v === null || v === undefined ? "\\u2014" : (Math.abs(v) >= 1000 ? (v / 1000).toFixed(2) + " ms" : v.toFixed(0) + " us"); }
function readouts() {
  const s = sync && sync.ready ? sync : null;
  document.getElementById("r_off").textContent = s ? (s.offset_us / 1e6).toFixed(6) + " s" : "\\u2014";
  document.getElementById("r_drift").textContent = s ? s.drift_ppm.toFixed(2) + " ppm" : "\\u2014";
  document.getElementById("r_n").textContent = s ? `${s.n}` : "\\u2014";
  document.getElementById("r_err").textContent = s ? fmtUs(s.last_err_us) : "\\u2014";
  document.getElementById("r_res").textContent = s ? fmtUs(s.resid_us) : "\\u2014";
  const c = s && s.last_event;
  document.getElementById("c_a").textContent = c ? c.a_s.toFixed(6) + " s" : "\\u2014";
  document.getElementById("c_b").textContent = c ? c.b_s.toFixed(6) + " s" : "\\u2014";
  document.getElementById("c_ba").textContent = c ? c.b_conv_s.toFixed(6) + " s" : "\\u2014";
  document.getElementById("c_d").textContent = c ? (c.diff_us >= 0 ? "+" : "") + fmtUs(c.diff_us) : "\\u2014";
}
async function tick() {
  if (!paused) {
    try { sig = await (await fetch("/data?s=" + seconds)).json(); } catch (e) {}
    try { sync = await (await fetch("/sync")).json(); } catch (e) {}
  }
  drawSignals(); drawOffsets(); readouts();
  setTimeout(tick, 500);
}
window.onresize = () => { drawSignals(); drawOffsets(); };
tick();
</script></body></html>
"""


def start_server(buffer, port=8000, sync=None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/data":
                s = float(parse_qs(url.query).get("s", ["10"])[0])
                body = json.dumps(buffer.snapshot(min(max(s, 1), MAX_SECONDS))).encode()
                ctype = "application/json"
            elif url.path == "/sync":
                body = json.dumps(sync.snapshot() if sync else {"ready": False}).encode()
                ctype = "application/json"
            elif url.path == "/":
                body, ctype = PAGE.encode(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = socket.gethostname()
    print(f"Live view: open http://{host}.local:{port} in a browser on the same network")
    return server

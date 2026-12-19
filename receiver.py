#!/usr/bin/env python3
"""Receive data and PPS packets from every node and log them to CSV.

The files are saved as:
- data/<session>/node<N>_<channel>.csv with columns t_esp_us,value,seq,t_pi_rx_ns
- data/<session>/node<N>_pps.csv with columns t_esp_us,seq,t_pi_rx_ns

t_pi_rx_ns is when the packet arrived at the Pi (CLOCK_MONOTONIC). It's kept so we
can compare arrival-time stamping with stamping at the sensor later.

While it runs, open http://<pi-hostname>.local:8000 on a laptop for the live graph.
Live sync (for the demo) also runs the offset/drift estimate on the incoming data,
prints each matched event, and fills in the offset panel on the web page.

Usage:
python3 receiver.py [--out data] [--port 5005] [--web 8000] (--web 0 turns it off)
python3 receiver.py --sync 1:light,2:light (default, use 2:imu for the IMU test)
python3 receiver.py --sync off (record only)
Stop with Ctrl+C.
"""
import argparse
import csv
import os
import socket
import time
from collections import defaultdict

import config
import live_sync
import live_view
import packets


class Logger:
    def __init__(self, out_dir):
        self.out_dir = out_dir
        self.files = {}
        self.writers = {}

    def writer(self, name, header):
        if name not in self.writers:
            f = open(os.path.join(self.out_dir, name), "w", newline="")
            w = csv.writer(f)
            w.writerow(header)
            self.files[name], self.writers[name] = f, w
        return self.writers[name]

    def flush(self):
        for f in self.files.values():
            f.flush()

    def close(self):
        for f in self.files.values():
            f.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    ap.add_argument("--port", type=int, default=config.DATA_PORT)
    ap.add_argument("--web", type=int, default=8000, help="live graph port, 0 = off")
    ap.add_argument("--sync", default="1:light,2:light",
                    help="node:channel pair for live sync, or 'off'")
    args = ap.parse_args()

    live = live_view.LiveBuffer(config.SAMPLE_RATE_HZ)
    sync = None
    if args.sync != "off":
        (na, ca), (nb, cb) = [(int(x.split(":")[0]), x.split(":")[1]) for x in args.sync.split(",")]
        sync = live_sync.LiveSync(live, (na, ca), (nb, cb))
        sync.start()
    if args.web:
        live_view.start_server(live, args.web, sync)

    session = os.path.join(args.out, time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(session, exist_ok=True)
    log = Logger(session)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    sock.bind(("0.0.0.0", args.port))
    sock.settimeout(0.5)
    print(f"Listening on UDP {args.port}, logging to {session}")

    last_seq = {} # (node, type, channel) -> seq
    node_ip = {} # node -> IP address it sends from
    lost = defaultdict(int)
    count = defaultdict(int) # samples or edges since last status
    dropped = {}
    t_status = time.monotonic()

    try:
        while True:
            try:
                buf, addr = sock.recvfrom(4096)
            except socket.timeout:
                buf = None
            now_ns = time.monotonic_ns()

            if buf:
                p = packets.parse(buf)
                if p is None:
                    continue
                key = (p["node"], p["type"], p["channel"])
                if key in last_seq and p["seq"] > last_seq[key] + 1:
                    lost[key] += p["seq"] - last_seq[key] - 1
                last_seq[key] = p["seq"]
                if node_ip.get(p["node"]) != addr[0]:
                    node_ip[p["node"]] = addr[0]
                    print(f"  node {p['node']} is at {addr[0]}   "
                          f"(probes: python3 probes.py --node-ip {addr[0]} --plot)")

                if p["type"] == packets.PKT_DATA:
                    ch = packets.CHANNELS.get(p["channel"], f"ch{p['channel']}")
                    w = log.writer(f"node{p['node']}_{ch}.csv",
                                   ["t_esp_us", "value", "seq", "t_pi_rx_ns"])
                    for t_us, v in p["samples"]:
                        w.writerow([t_us, v, p["seq"], now_ns])
                    count[key] += len(p["samples"])
                    dropped[p["node"]] = p["dropped"]
                    live.add_samples(p["node"], ch, p["samples"])
                elif p["type"] == packets.PKT_PPS:
                    w = log.writer(f"node{p['node']}_pps.csv",
                                   ["t_esp_us", "seq", "t_pi_rx_ns"])
                    w.writerow([p["t_us"], p["seq"], now_ns])
                    count[key] += 1
                    live.add_pps(p["node"])

            if time.monotonic() - t_status >= 5.0:
                dt = time.monotonic() - t_status
                for key in sorted(count):
                    node, ptype, ch = key
                    kind = "pps edges" if ptype == packets.PKT_PPS else \
                        packets.CHANNELS.get(ch, ch) + " samples"
                    print(f"  node {node}: {count[key] / dt:7.1f} {kind}/s   "
                          f"lost packets={lost[key]}   node drops={dropped.get(node, 0)}")
                count.clear()
                log.flush()
                t_status = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        log.close()
        print(f"Saved to {session}")


if __name__ == "__main__":
    main()

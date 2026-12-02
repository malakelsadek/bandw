"""bandw: a local dashboard of Wi-Fi usage per device, read from a ZTE F670L router.

Usage: python bandw.py            (asks for the router login)
       python bandw.py --demo     (fake data, no router needed)
"""
import argparse
import datetime as dt
import getpass
import json
import pathlib
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import apps
import demo
from f670l import LoginError, instances, local_ip, login, logout, make_client, read_data, wifi_clients

HERE = pathlib.Path(__file__).parent
POLL, INFO_EVERY, MAX_BACKOFF = 10, 60, 900


def day_of(timestamp):
    return dt.date.fromtimestamp(timestamp)


def range_start(span, now):
    today = day_of(now)
    first = {"today": today, "week": today - dt.timedelta(days=6), "month": today.replace(day=1)}[span]
    return time.mktime(first.timetuple())


def grown(new, old, elapsed):
    if new >= old:
        return new - old
    # shortcut: assumes a 32-bit counter if it went backwards without a reconnect; unverified on this router
    wrapped = new + 2**32 - old
    return wrapped if old < 2**32 and wrapped <= elapsed * 125_000_000 else 0


def usage_since(previous, down, up, link, now):
    """(bytes down, bytes up, bits/s down, bits/s up) since the previous reading of one device."""
    if previous is None:
        return 0, 0, 0, 0  # first sighting: no idea when those bytes were used
    old_down, old_up, old_link, seen = previous
    elapsed = now - seen
    if elapsed <= 0:
        return 0, 0, 0, 0
    long_gap = elapsed > 3600
    if link >= old_link and link >= old_link + elapsed - 30:  # same connection as before
        if long_gap and day_of(seen) != day_of(now):
            return 0, 0, 0, 0  # can't tell which day it belongs to
        new_down, new_up = grown(down, old_down, elapsed), grown(up, old_up, elapsed)
        if elapsed > 3 * POLL:
            return new_down, new_up, 0, 0
        return new_down, new_up, new_down * 8 / elapsed, new_up * 8 / elapsed
    if long_gap and day_of(now - link) != day_of(now):
        return 0, 0, 0, 0
    return down, up, 0, 0  # reconnected: the counters restarted from zero


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS devices(
                mac TEXT PRIMARY KEY, host TEXT, alias TEXT DEFAULT '', ip TEXT, band TEXT, rssi TEXT,
                tx INTEGER, rx INTEGER, link INTEGER, seen REAL, down_bps REAL, up_bps REAL);
            CREATE TABLE IF NOT EXISTS usage(
                hour INTEGER, mac TEXT, down INTEGER, up INTEGER, PRIMARY KEY(hour, mac));
        """)
        self.last_poll, self.status, self.router = 0, "Starting", {}

    def add_usage(self, timestamp, mac, down, up):
        self.db.execute(
            "INSERT INTO usage VALUES(?,?,?,?) ON CONFLICT(hour, mac) "
            "DO UPDATE SET down = down + excluded.down, up = up + excluded.up",
            (int(timestamp // 3600 * 3600), mac, down, up))

    def record(self, clients, now):
        with self.lock, self.db:
            for client in clients:
                mac = client.get("MACAddress", "").lower()
                try:
                    # TX and RX are from the router's side: it transmits what the device downloads.
                    tx, rx, link = (int(client[key]) for key in ("TXBytes", "RXBytes", "LinkTime"))
                except (KeyError, ValueError):
                    continue
                if not mac:
                    continue
                previous = self.db.execute(
                    "SELECT tx, rx, link, seen FROM devices WHERE mac = ?", (mac,)).fetchone()
                down, up, down_bps, up_bps = usage_since(
                    tuple(previous) if previous else None, tx, rx, link, now)
                if down or up:
                    self.add_usage(now, mac, down, up)
                self.db.execute(
                    "INSERT INTO devices(mac, host, ip, band, rssi, tx, rx, link, seen, down_bps, up_bps) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(mac) DO UPDATE SET "
                    "host=excluded.host, ip=excluded.ip, band=excluded.band, rssi=excluded.rssi, "
                    "tx=excluded.tx, rx=excluded.rx, link=excluded.link, seen=excluded.seen, "
                    "down_bps=excluded.down_bps, up_bps=excluded.up_bps",
                    (mac, client.get("HostName", ""), client.get("IPAddress", ""), client.get("BAND", ""),
                     client.get("RSSI", ""), tx, rx, link, now, down_bps, up_bps))
            self.last_poll = now

    def rename(self, mac, alias):
        with self.lock, self.db:
            self.db.execute("UPDATE devices SET alias = ? WHERE mac = ?", (alias.strip()[:40], mac))

    def device(self, mac, span, now):
        """One device: daily totals for 30 days, and the chosen range split by hour of day."""
        today = day_of(now)
        days = {today - dt.timedelta(days=n): [0, 0] for n in range(29, -1, -1)}
        hours = [[0, 0] for _ in range(24)]
        start = range_start(span, now)
        with self.lock:
            rows = self.db.execute(
                "SELECT hour, down, up FROM usage WHERE mac = ? AND hour >= ?",
                (mac, min(start, time.mktime(min(days).timetuple())))).fetchall()
        for row in rows:
            targets = [days.get(day_of(row["hour"]))]
            if row["hour"] >= start:
                targets.append(hours[dt.datetime.fromtimestamp(row["hour"]).hour])
            for target in filter(None, targets):
                target[0] += row["down"]
                target[1] += row["up"]
        return {"days": [{"label": day.isoformat(), "down": v[0], "up": v[1]} for day, v in days.items()],
                "hours": [{"label": f"{h:02d}:00", "down": v[0], "up": v[1]} for h, v in enumerate(hours)]}

    def summary(self, span, now):
        today = day_of(now)
        start = range_start(span, now)
        days = {today - dt.timedelta(days=n): [0, 0] for n in range(29, -1, -1)}
        with self.lock:
            totals = {row["mac"]: row for row in self.db.execute(
                "SELECT mac, SUM(down) down, SUM(up) up FROM usage WHERE hour >= ? GROUP BY mac", (start,))}
            history = self.db.execute(
                "SELECT hour, down, up FROM usage WHERE hour >= ?",
                (time.mktime(min(days).timetuple()),)).fetchall()
            rows = self.db.execute("SELECT * FROM devices").fetchall()
        for row in history:
            day = day_of(row["hour"])
            if day in days:
                days[day][0] += row["down"]
                days[day][1] += row["up"]
        devices = []
        for row in rows:
            used = totals.get(row["mac"])
            online = row["seen"] == self.last_poll and self.status == "ok"
            devices.append({
                "mac": row["mac"], "alias": row["alias"], "host": row["host"], "ip": row["ip"],
                "band": row["band"], "rssi": row["rssi"], "online": online, "seen": row["seen"],
                "down": used["down"] if used else 0, "up": used["up"] if used else 0,
                "down_bps": row["down_bps"] if online else 0, "up_bps": row["up_bps"] if online else 0,
            })
        devices.sort(key=lambda d: (-(d["down"] + d["up"]), not d["online"], d["mac"]))
        return {"status": self.status, "last_poll": self.last_poll, "router": self.router, "devices": devices,
                "days": [{"date": day.isoformat(), "down": v[0], "up": v[1]} for day, v in days.items()]}


def router_info(fetch):
    optical = instances(read_data(fetch, "ponopticalinfo", "optical_info_lua.lua"), "OBJ_PON_OPTICALPARA_ID")
    power = instances(read_data(fetch, "statusMgr", "devmgr_statusmgr_lua.lua"), "OBJ_POWERONTIME_ID")
    info = {}
    if optical:
        info.update(rx_power=optical[0].get("RxPower"), temperature=optical[0].get("Temp"))
    if power:
        info["uptime"] = power[0].get("PowerOnTime")
    return info


def collect(store, connect, disconnect, fetch, stop):
    failures, next_info = 0, 0
    while not stop.is_set():
        wait = POLL
        try:
            if fetch is None:
                fetch = connect()
            store.record(wifi_clients(fetch), time.time())
            store.status, failures = "ok", 0
            if time.time() >= next_info:
                next_info = time.time() + INFO_EVERY
                try:
                    store.router = router_info(fetch)
                except (OSError, ET.ParseError) as error:
                    print(f"Router details unavailable: {error}")
        except (Exception, LoginError) as error:  # keep collecting whatever goes wrong
            # Wait at least a minute before logging in again: avoids lockouts, leaves room to use the admin page.
            failures += 1
            wait = min(60 * 2 ** (failures - 1), MAX_BACKOFF)
            fetch = None
            store.status = f"Not collecting: {error}. Retrying in {wait} s."
            print(store.status)
        stop.wait(wait)
    if fetch:
        try:
            disconnect(fetch)
        except OSError as error:
            print(f"Logout failed: {error}")


def make_server(store, port, app_usage=apps.usage, own_ip=lambda: ""):
    cache, cache_lock = {}, threading.Lock()

    def app_report(span):
        with cache_lock:  # one PowerShell at a time
            expires, report = cache.get(span, (0, None))
            if time.time() >= expires:
                try:
                    report = {"apps": app_usage(range_start(span, time.time()))}
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    report = {"error": str(error)}
                cache[span] = time.time() + 60, report
            return report

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body=b"", kind="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            # Stops other websites reaching this server through a hostname that resolves to 127.0.0.1.
            port_ = self.server.server_address[1]
            return self.headers.get("Host") in (f"127.0.0.1:{port_}", f"localhost:{port_}")

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if not self.local():
                return self.reply(403)
            if path == "/":
                return self.reply(200, (HERE / "dashboard.html").read_bytes(), "text/html")
            if path in ("/api/data", "/api/apps", "/api/device"):
                asked = dict(urllib.parse.parse_qsl(query))
                span = asked.get("range")
                if span not in ("today", "week", "month"):
                    return self.reply(400)
                if path == "/api/apps":
                    report = app_report(span)
                elif path == "/api/device":
                    report = store.device(asked.get("mac", ""), span, time.time())
                else:
                    report, mine = store.summary(span, time.time()), own_ip()
                    for device in report["devices"]:
                        device["this"] = bool(mine) and device["online"] and device["ip"] == mine
                return self.reply(200, json.dumps(report).encode())
            self.reply(404)

        def do_POST(self):
            length = self.headers.get("Content-Length", "")
            length = int(length) if length.isdecimal() else 0
            # Read before any refusal: closing with unread data makes Windows drop the reply.
            body = self.rfile.read(length) if length <= 1000 else b""
            # Requiring JSON means another site's page can't send this without a preflight we never grant.
            if not self.local() or self.headers.get("Content-Type") != "application/json":
                return self.reply(403)
            if self.path != "/api/name":
                return self.reply(404)
            try:
                data = json.loads(body)
                store.rename(str(data["mac"]), str(data["alias"]))
            except (ValueError, KeyError, TypeError):
                return self.reply(400)
            self.reply(204)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False  # on Windows reuse would let two copies share the port

    return Server(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--router", default="192.168.1.1", help="router address")
    parser.add_argument("--port", type=int, default=8765, help="dashboard port")
    parser.add_argument("--demo", action="store_true", help="fake data, no router needed")
    args = parser.parse_args()

    if args.demo:
        store = Store(":memory:")
        demo.seed(store, time.time())
        fetch = demo.fake_router()
        connect, disconnect = (lambda: fetch), (lambda f: None)
    else:
        username = input("Router username [admin]: ").strip() or "admin"
        password = getpass.getpass("Router password (typing stays invisible): ")

        def connect():
            client = make_client(args.router)
            login(client, username, password)
            return client

        disconnect = logout
        fetch = connect()  # fail right away on a wrong password
        store = Store(HERE / "bandw.db")

    if args.demo:
        server = make_server(store, args.port, demo.app_usage, lambda: demo.THIS_IP)
    else:
        server = make_server(store, args.port, own_ip=lambda: local_ip(args.router))
    stop = threading.Event()
    collector = threading.Thread(target=collect, args=(store, connect, disconnect, fetch, stop), daemon=True)
    collector.start()
    print(f"Dashboard: http://127.0.0.1:{args.port}   (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping...")
    finally:
        stop.set()
        collector.join(timeout=40)
        server.server_close()


if __name__ == "__main__":
    main()

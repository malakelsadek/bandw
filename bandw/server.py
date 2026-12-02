"""bandw: a local dashboard of Wi-Fi usage per device, read from a ZTE F670L router.

Usage: python bandw.py            (asks for the router login)
       python bandw.py --demo     (fake data, no router needed)
"""
import argparse
import getpass
import json
import pathlib
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import apps, demo
from .f670l import (DATA, LoginError, Refused, local_ip, login, logout, make_client, paused_devices,
                    router_info, set_paused, wifi_clients)
from .store import POLL, Store, range_start

WEB = pathlib.Path(__file__).with_name("web")
INFO_EVERY, MAX_BACKOFF = 60, 900
PING_HOST = "1.1.1.1"


def latency(host=PING_HOST):
    """Milliseconds to open a connection to a public server, or None if the internet is unreachable."""
    started = time.perf_counter()
    try:
        socket.create_connection((host, 443), timeout=3).close()
    except OSError:
        return None
    return (time.perf_counter() - started) * 1000


def collect(store, connect, disconnect, fetch, stop, ping=None):
    failures, next_info = 0, 0
    while not stop.is_set():
        wait = POLL
        try:
            with store.router_lock:
                if fetch is None:
                    fetch = connect()
                store.record(wifi_clients(fetch), time.time())
                store.status, failures, store.fetch = "ok", 0, fetch
                if time.time() >= next_info:
                    next_info = time.time() + INFO_EVERY
                    try:
                        info = router_info(fetch)
                        if ping:
                            info["latency_ms"] = ping()
                        store.router = info
                        store.paused = paused_devices(fetch)
                    except (OSError, ET.ParseError, Refused) as error:
                        print(f"Router details unavailable: {error}")
        except (Exception, LoginError) as error:  # keep collecting whatever goes wrong
            # Wait at least a minute before logging in again: avoids lockouts, leaves room to use the admin page.
            failures += 1
            wait = min(60 * 2 ** (failures - 1), MAX_BACKOFF)
            fetch = store.fetch = None
            store.status = f"Not collecting: {error}. Retrying in {wait} s."
            print(store.status)
        stop.wait(wait)
    with store.router_lock:
        store.fetch = None
    if fetch:
        try:
            disconnect(fetch)
        except OSError as error:
            print(f"Logout failed: {error}")


def pause_device(store, mac, paused, own_ip):
    """Returns None on success, otherwise why not."""
    device = next((d for d in store.summary("today", time.time())["devices"] if d["mac"] == mac), None)
    if device is None:
        return "Unknown device."
    if paused and (not own_ip or device["ip"] == own_ip):
        return "bandw won't pause the computer it is running on."
    with store.router_lock:
        if store.fetch is None:
            return "Not connected to the router right now."
        try:
            try:
                set_paused(store.fetch, mac, paused)
            finally:
                store.paused = paused_devices(store.fetch)
        except (OSError, ValueError, KeyError, ET.ParseError, Refused) as error:
            return str(error)
    return None


def make_server(store, port, app_usage=apps.usage, own_ip=lambda: ""):
    cache, cache_lock = {}, threading.Lock()
    token = secrets.token_urlsafe(24)  # only the page this server hands out can ask for router changes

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
                page = (WEB / "dashboard.html").read_bytes().replace(b"__TOKEN__", token.encode())
                return self.reply(200, page, "text/html")
            if path == "/icon.svg":
                return self.reply(200, (WEB / "icon.svg").read_bytes(), "image/svg+xml")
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
            if self.path not in ("/api/name", "/api/pause"):
                return self.reply(404)
            if self.path == "/api/pause" and not secrets.compare_digest(
                    self.headers.get("X-Bandw-Token", "").encode(), token.encode()):
                return self.reply(403)
            try:
                data = json.loads(body)
                mac = str(data["mac"])
                if self.path == "/api/name":
                    store.rename(mac, str(data["alias"]))
                    return self.reply(204)
                if not isinstance(data["paused"], bool):
                    raise TypeError
            except (ValueError, KeyError, TypeError):
                return self.reply(400)
            problem = pause_device(store, mac, data["paused"], own_ip())
            self.reply(200, json.dumps({"error": problem}).encode())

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
    parser.add_argument("--no-ping", action="store_true", help=f"don't measure latency to {PING_HOST}")
    args = parser.parse_args()

    store = Store(":memory:" if args.demo else DATA / "bandw.db")
    # Claim the port first, so a second copy stops before it asks for a password or logs in.
    try:
        if args.demo:
            server = make_server(store, args.port, demo.app_usage, lambda: demo.THIS_IP)
        else:
            server = make_server(store, args.port, own_ip=lambda: local_ip(args.router))
    except OSError as error:
        sys.exit(f"Can't use port {args.port}: {error}\n"
                 "Is bandw already running? Stop it with Ctrl+C, or choose another port with --port.")

    if args.demo:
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

    ping = (lambda: 18.0) if args.demo else None if args.no_ping else latency
    stop = threading.Event()
    collector = threading.Thread(target=collect, args=(store, connect, disconnect, fetch, stop, ping), daemon=True)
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


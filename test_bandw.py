"""Run: python -m unittest"""
import json
import pathlib
import ssl
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import apps
import bandw
import demo
from f670l import check_pin, wifi_clients

NOON = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))


def client(tx, link, rx=0, mac="AA:BB"):
    return {"MACAddress": mac, "TXBytes": str(tx), "RXBytes": str(rx), "LinkTime": str(link)}


class Usage(unittest.TestCase):
    def test_cases(self):
        use = bandw.usage_since
        self.assertEqual(use(None, 500, 5, 100, NOON), (0, 0, 0, 0))
        self.assertEqual(use((100, 10, 100, NOON), 1100, 20, 110, NOON + 10), (1000, 10, 800, 8))
        # reconnected: only what the new connection counted
        self.assertEqual(use((5000, 50, 900, NOON), 300, 3, 4, NOON + 10)[:2], (300, 3))
        # 32-bit wrap on the same connection
        self.assertEqual(use((2**32 - 100, 0, 100, NOON), 50, 0, 110, NOON + 10)[:2], (150, 0))
        # went backwards implausibly: ignored
        self.assertEqual(use((1000, 0, 100, NOON), 50, 0, 110, NOON + 10)[:2], (0, 0))
        # bandw was off since another day: not dumped into today
        day = 86400
        self.assertEqual(use((0, 0, 100, NOON), 9000, 0, 100 + day, NOON + day)[:2], (0, 0))
        # off for two hours the same day: counted, but no live speed
        self.assertEqual(use((0, 0, 100, NOON), 9000, 0, 7300, NOON + 7200), (9000, 0, 0, 0))


class StoreAndServer(unittest.TestCase):
    def test_record_and_summary(self):
        store = bandw.Store(":memory:")
        store.record([client(100, 100)], NOON)
        store.record([client(1100, 110, rx=40), {"MACAddress": "bad"}], NOON + 10)
        store.status = "ok"
        data = store.summary("today", NOON + 11)
        self.assertEqual([(d["mac"], d["down"], d["up"], d["online"]) for d in data["devices"]],
                         [("aa:bb", 1000, 40, True)])
        self.assertEqual(data["days"][-1]["down"], 1000)

    def test_demo_pipeline_and_server(self):
        store = bandw.Store(":memory:")
        demo.seed(store, time.time())
        fetch = demo.fake_router()
        store.record(wifi_clients(fetch), time.time())
        store.router = bandw.router_info(fetch)
        self.assertIn("rx_power", store.router)
        server = bandw.make_server(store, 0, demo.app_usage)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def call(path, data=None, headers={}):
            with urllib.request.urlopen(urllib.request.Request(base + path, data, headers), timeout=5) as r:
                return r.read()

        try:
            self.assertIn(b"<title>bandw</title>", call("/"))
            body = json.dumps({"mac": demo.mac(0), "alias": "TV"}).encode()
            call("/api/name", body, {"Content-Type": "application/json"})
            aliases = [d["alias"] for d in json.loads(call("/api/data?range=month"))["devices"]]
            self.assertIn("TV", aliases)
            one = json.loads(call(f"/api/device?mac={demo.mac(0)}&range=week"))
            week = next(d for d in json.loads(call("/api/data?range=week"))["devices"] if d["mac"] == demo.mac(0))
            self.assertEqual((len(one["days"]), len(one["hours"])), (30, 24))
            self.assertEqual(sum(h["down"] for h in one["hours"]), week["down"])
            self.assertEqual(sum(d["down"] for d in one["days"][-7:]), week["down"])
            self.assertEqual(json.loads(call("/api/apps?range=week"))["apps"][0]["name"], "browser")
            for path, data, headers in [("/api/data?range=today", None, {"Host": "evil.example"}),
                                        ("/api/name", body, {"Content-Type": "text/plain"}),
                                        ("/api/data?range=x", None, {}), ("/api/apps?range=x", None, {}), ("/bandw.db", None, {})]:
                with self.assertRaises(urllib.error.HTTPError):
                    call(path, data, headers)
        finally:
            server.shutdown()
            server.server_close()


class Apps(unittest.TestCase):
    def test_tidy(self):
        def row(name, ident, down):
            return {"name": name, "id": ident, "down": down, "up": 0}

        rows = [row("", r"C:\Users\someone\zen.exe", 5), row("Claude_abcdefghij123", "", 3),
                row("", "claude.exe", 4), row("", "", 1), row("idle", "", 0)]
        self.assertEqual([(a["name"], a["down"]) for a in apps.tidy(rows)],
                         [("Claude", 7), ("zen", 5), ("System and unknown", 1)])
        self.assertEqual(apps.tidy(rows, top=1)[-1], {"name": "2 other apps", "down": 6, "up": 0})


class Router(unittest.TestCase):
    def test_pin(self):
        with tempfile.TemporaryDirectory() as folder:
            pin = pathlib.Path(folder, "router.pin")
            check_pin(b"first", pin)
            check_pin(b"first", pin)
            with self.assertRaises(ssl.SSLError):
                check_pin(b"other", pin)

    def test_ended_session_is_an_error(self):
        with self.assertRaises(ConnectionError):
            wifi_clients(lambda query: "<r><IF_ERRORSTR>SessionTimeout</IF_ERRORSTR></r>")


class Collector(unittest.TestCase):
    def test_failure_is_reported_and_backs_off(self):
        waits = []

        class Stop:
            def is_set(self):
                return len(waits) >= 2

            def wait(self, seconds):
                waits.append(seconds)

        def broken():
            raise OSError("no route")

        store = bandw.Store(":memory:")
        bandw.collect(store, broken, None, None, Stop())
        self.assertEqual(waits, [60, 120])
        self.assertIn("no route", store.status)


if __name__ == "__main__":
    unittest.main()

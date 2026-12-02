"""Run: python -m unittest"""
import base64
import json
import pathlib
import re
import ssl
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from bandw import apps, demo, server, store as storage
from bandw.f670l import (Refused, check_pin, filter_state, paused_devices, router_info, rsa_encrypt,
                         set_paused, wifi_clients)

NOON = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))


def client(tx, link, rx=0, mac="AA:BB"):
    return {"MACAddress": mac, "TXBytes": str(tx), "RXBytes": str(rx), "LinkTime": str(link)}


class Usage(unittest.TestCase):
    def test_cases(self):
        use = storage.usage_since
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


class Overview(unittest.TestCase):
    def test_totals_average_and_projection(self):
        def day(ago, down):
            return {"hour": NOON - ago * 86400, "down": down, "up": 0}

        two = storage.overview([day(0, 10), day(1, 30)], NOON)
        self.assertEqual((two["today"]["down"], two["week"]["down"], two["daily_average"]), (10, 40, 20))
        self.assertIsNone(two["projected_month"])
        three = storage.overview([day(0, 10), day(1, 30), day(2, 20)], NOON)
        self.assertEqual(three["projected_month"], 60 + 20 * 15)  # NOON is 15 June, 15 days left
        self.assertEqual(three["busiest"]["bytes"], 30)
        self.assertEqual(storage.overview([], NOON)["recorded_days"], 0)


class StoreAndServer(unittest.TestCase):
    def test_record_and_summary(self):
        store = storage.Store(":memory:")
        store.record([client(100, 100)], NOON)
        store.record([client(1100, 110, rx=40), {"MACAddress": "bad"}], NOON + 10)
        store.status = "ok"
        data = store.summary("today", NOON + 11)
        self.assertEqual([(d["mac"], d["down"], d["up"], d["online"]) for d in data["devices"]],
                         [("aa:bb", 1000, 40, True)])
        self.assertEqual(data["days"][-1]["down"], 1000)

    def test_demo_pipeline_and_server(self):
        store = storage.Store(":memory:")
        demo.seed(store, time.time())
        fetch = demo.fake_router()
        store.record(wifi_clients(fetch), time.time())
        store.router = router_info(fetch)
        self.assertEqual((store.router["cpu"], store.router["wan_status"], len(store.router["ports"])),
                         (11.5, "Connected", 4))
        web = server.make_server(store, 0, demo.app_usage)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{web.server_address[1]}"

        def call(path, data=None, headers={}):
            with urllib.request.urlopen(urllib.request.Request(base + path, data, headers), timeout=5) as r:
                return r.read()

        try:
            self.assertIn(b"<title>bandw</title>", call("/"))
            self.assertIn(b"<svg", call("/icon.svg"))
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
            web.shutdown()
            web.server_close()


class Apps(unittest.TestCase):
    def test_tidy(self):
        def row(name, ident, down):
            return {"name": name, "id": ident, "down": down, "up": 0}

        rows = [row("", r"C:\Users\someone\zen.exe", 5), row("Claude_abcdefghij123", "", 3),
                row("", "claude.exe", 4), row("", "", 1), row("idle", "", 0)]
        self.assertEqual([(a["name"], a["down"]) for a in apps.tidy(rows)],
                         [("Claude", 7), ("zen", 5), ("System and unknown", 1)])
        self.assertEqual(apps.tidy(rows, top=1)[-1], {"name": "2 other apps", "down": 6, "up": 0})


def der(tag, body):
    size = len(body)
    length = bytes([size]) if size < 128 else bytes([0x82]) + size.to_bytes(2, "big")
    return bytes([tag]) + length + body


class Pausing(unittest.TestCase):
    def test_encryption_can_be_reversed(self):
        p, q, e = 2**521 - 1, 2**607 - 1, 65537  # known primes: fine for a test, never for real use
        n = p * q

        def integer(value):
            return der(2, value.to_bytes(value.bit_length() // 8 + 1, "big"))

        key = der(0x30, der(0x30, b"") + der(3, b"\x00" + der(0x30, integer(n) + integer(e))))
        pem = "-----BEGIN PUBLIC KEY-----\\n" + base64.b64encode(key).decode() + "\\n-----END PUBLIC KEY-----"
        secret = int.from_bytes(base64.b64decode(rsa_encrypt(pem, b"hello")), "big")
        block = pow(secret, pow(e, -1, (p - 1) * (q - 1)), n).to_bytes((n.bit_length() + 7) // 8, "big")
        self.assertEqual((block[:2], block.split(b"\x00", 2)[2]), (b"\x00\x02", b"hello"))

    def test_pause_and_unpause(self):
        fetch = demo.fake_router()
        first, second = demo.mac(0), demo.mac(2)
        set_paused(fetch, first, True)
        set_paused(fetch, second, True)
        self.assertEqual(paused_devices(fetch), {first, second})
        set_paused(fetch, first, False)
        self.assertEqual(paused_devices(fetch), {second})
        set_paused(fetch, second, False)
        settings, rules = filter_state(fetch)
        self.assertEqual((settings["MacFilterEnable"], rules), ("0", []))
        with self.assertRaises(Refused):
            set_paused(fetch, "not-a-mac", True)

    def test_refuses_risky_router_states(self):
        for target, rules in (("Permit", ""), ("Discard", "<R><Instance><ParaName>Name</ParaName>"
                                                          "<ParaValue>mine</ParaValue></Instance></R>")):
            posts = []

            def fetch(query="", form=None, headers={}):
                posts.extend([form] if form else [])
                if "filterglobal" in query:
                    return ("<r><IF_ERRORSTR>SUCC</IF_ERRORSTR><OBJ_FWBASE_ID><Instance><ParaName>MacFilterTarget"
                            f"</ParaName><ParaValue>{target}</ParaValue></Instance></OBJ_FWBASE_ID></r>")
                return f"<r><IF_ERRORSTR>SUCC</IF_ERRORSTR>{rules}</r>"

            with self.assertRaises(Refused):
                set_paused(fetch, demo.mac(1), True)
            self.assertEqual(posts, [])

    def test_never_enables_a_rule_that_saved_wrong(self):
        real = demo.fake_router()

        def forgetful(query="", form=None, headers={}):
            if form and "macfilterv3" in query:
                form = form.replace("SrcMacAddr=", "Ignored=") + "&SrcMacAddr="
            return real(query, form, headers)

        with self.assertRaises(Refused):
            set_paused(forgetful, demo.mac(0), True)
        settings, rules = filter_state(real)
        self.assertEqual((settings["MacFilterEnable"], rules), ("0", []))

    def test_server_needs_token_and_protects_own_computer(self):
        store = storage.Store(":memory:")
        store.fetch = demo.fake_router()
        store.record(wifi_clients(store.fetch), time.time())
        web = server.make_server(store, 0, demo.app_usage, lambda: demo.THIS_IP)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{web.server_address[1]}"

        def post(mac, token):
            body = json.dumps({"mac": mac, "paused": True}).encode()
            headers = {"Content-Type": "application/json", "X-Bandw-Token": token}
            with urllib.request.urlopen(urllib.request.Request(base + "/api/pause", body, headers), timeout=5) as r:
                return json.loads(r.read())["error"]

        try:
            with urllib.request.urlopen(base, timeout=5) as r:
                token = re.search(rb'bandw-token" content="([^"]+)"', r.read()).group(1).decode()
            with self.assertRaises(urllib.error.HTTPError):
                post(demo.mac(0), "wrong")
            self.assertIn("running on", post(demo.mac(1), token))
            self.assertIsNone(post(demo.mac(0), token))
            self.assertEqual(store.paused, {demo.mac(0)})
        finally:
            web.shutdown()
            web.server_close()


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


class Startup(unittest.TestCase):
    def test_busy_port_stops_before_asking_for_a_password(self):
        busy = server.make_server(storage.Store(":memory:"), 0)
        try:
            argv = ["bandw", "--demo", "--port", str(busy.server_address[1])]
            with mock.patch("sys.argv", argv), mock.patch("builtins.input", side_effect=AssertionError):
                with self.assertRaisesRegex(SystemExit, "already running"):
                    server.main()
        finally:
            busy.server_close()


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

        store = storage.Store(":memory:")
        server.collect(store, broken, None, None, Stop())
        self.assertEqual(waits, [60, 120])
        self.assertIn("no route", store.status)


if __name__ == "__main__":
    unittest.main()

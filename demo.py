"""Made-up devices and traffic, so bandw can be tried and screenshotted without a router."""
import random
import time
from xml.sax.saxutils import escape

DEVICES = [  # host name, band, typical Mbps downloaded
    ("Living-Room-TV", "5GHz", 6.0), ("work-laptop", "5GHz", 2.5), ("phone-1", "2.4GHz", 1.2),
    ("phone-2", "5GHz", 0.8), ("game-console", "5GHz", 0.5), ("tablet", "2.4GHz", 0.2),
    ("smart-plug", "2.4GHz", 0.001),
]


THIS_IP = "192.168.1.11"  # the "work-laptop" above


def app_usage(start):
    """Made up, so demo screenshots never show what is installed here."""
    hours = max(1, (time.time() - start) / 3600)
    return [{"name": name, "down": int(mb * hours * 1e6), "up": int(mb * hours * 8e4)}
            for name, mb in (("browser", 90), ("video-call", 55), ("cloud-sync", 30), ("game-launcher", 12))]


def mac(index):
    return f"02:00:00:00:00:{index:02x}"


def seed(store, now):
    """Thirty days of hourly history."""
    random.seed(1)
    with store.lock, store.db:
        for hours_ago in range(1, 30 * 24):
            for index, (_, _, mbps) in enumerate(DEVICES):
                down = int(mbps * 450_000_000 * random.random() ** 3)
                store.add_usage(now - hours_ago * 3600, mac(index), down, down // 12)


def xml(objects):
    body = "".join(
        f"<{name}>" + "".join(
            "<Instance>" + "".join(f"<ParaName>{k}</ParaName><ParaValue>{escape(str(v))}</ParaValue>"
                                   for k, v in item.items()) + "</Instance>"
            for item in items) + f"</{name}>"
        for name, items in objects.items())
    return f"<r><IF_ERRORSTR>SUCC</IF_ERRORSTR>{body}</r>"


def fake_router():
    started = last = time.time()
    counters = [[0, 0] for _ in DEVICES]

    def fetch(query="", form=None):
        nonlocal last
        if "wlan_client_stat" in query:
            now = time.time()
            clients = []
            for index, (host, band, mbps) in enumerate(DEVICES):
                down = int(mbps * 125_000 * (now - last) * random.uniform(0.2, 2))
                counters[index][0] += down
                counters[index][1] += down // 12
                clients.append({"HostName": host, "MACAddress": mac(index), "BAND": band, "RSSI": -45 - 4 * index,
                                "IPAddress": f"192.168.1.{10 + index}", "TXBytes": counters[index][0],
                                "RXBytes": counters[index][1], "LinkTime": int(now - started) + 100})
            last = now
            return xml({"OBJ_WLAN_AD_ID": clients})
        if "optical_info" in query:
            return xml({"OBJ_PON_OPTICALPARA_ID": [{"RxPower": -21.4, "Temp": 37.2}]})
        if "statusmgr" in query:
            return xml({"OBJ_POWERONTIME_ID": [{"PowerOnTime": int(time.time() - started) + 93_600}]})
        return ""

    return fetch

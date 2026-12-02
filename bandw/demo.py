"""Made-up devices and traffic, so bandw can be tried and screenshotted without a router."""
import itertools
import random
import time
import urllib.parse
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


PUBLIC_KEY = (  # throwaway key so the demo can accept "signed" changes; its private half was never kept
    "-----BEGIN PUBLIC KEY-----\\n"
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAsqGblFl5z8tYrqYDI8X0"
    "fyehNSUgZfUIz6P1pnEn4vAMWxPVnYpRqbJgt0IyAag6EjsuO+zEN6ZV5MD6w58M"
    "10pYb5LN9jiMcsbw3zSgo0AKv2IHGumxyAezjBfcuuTiv+KHaxs8XWYbrd0H3SoO"
    "mTCTYUsnxHeXxuy9A/TyoE8ChgW+BaUcCM0P1eB6ceJDvAoTUm8rIMohnGAp3Nyp"
    "RQgse+p2QoR/zIgVONDMgGkDYT2sEsL7guVgN5ttL5xHnQrnWeuwfyP8xSroM4Ud"
    "ivLV5rYM00CZYF0Y50l4l+6Xm50Mg8Jj90ct36GSiAlws1yeaFPlLrnx1linvZpK"
    "swIDAQAB\\n-----END PUBLIC KEY-----")


def fake_router():
    started = last = time.time()
    counters = [[0, 0] for _ in DEVICES]

    firewall = {"_InstID": "IGD", "MacFilterEnable": "0", "MacFilterTarget": "Discard",
                "UrlFilterEnable": "0", "UrlFilterTarget": "0"}
    rules, numbers = [], itertools.count(1)

    def fetch(query="", form=None, headers={}):
        nonlocal last
        if not query:
            return f'var pubKey = "{PUBLIC_KEY}"; _sessionTmpToken = "demo";'
        if form and "firewall_" in query:
            sent = dict(urllib.parse.parse_qsl(form, keep_blank_values=True))
            action, ident = sent.pop("IF_ACTION"), sent.pop("_InstID")
            sent.pop("_sessionTOKEN")
            if "filterglobal" in query:
                firewall.update(sent)
            elif action == "Delete":
                rules[:] = [rule for rule in rules if rule["_InstID"] != ident]
            else:
                rules.append({"_InstID": f"rule{next(numbers)}", **sent})
            return xml({})
        if "filterglobal" in query and "menuData" in query:
            return xml({"OBJ_FWBASE_ID": [firewall]})
        if "macfilterv3" in query and "menuData" in query:
            return xml({"OBJ_FWMACFILTER_ID": rules})
        if "wlan_client_stat" in query:
            now = time.time()
            clients = []
            for index, (host, band, mbps) in enumerate(DEVICES):
                blocked = firewall["MacFilterEnable"] == "1" and any(r["SrcMacAddr"] == mac(index) for r in rules)
                down = 0 if blocked else int(mbps * 125_000 * (now - last) * random.uniform(0.2, 2))
                counters[index][0] += down
                counters[index][1] += down // 12
                clients.append({"HostName": host, "MACAddress": mac(index), "BAND": band, "RSSI": -45 - 4 * index,
                                "IPAddress": f"192.168.1.{10 + index}", "TXBytes": counters[index][0],
                                "RXBytes": counters[index][1], "LinkTime": int(now - started) + 3600 * (index + 1),
                                "TxRate": 433_000 >> index // 2, "RxRate": 390_000 >> index // 2})
            last = now
            return xml({"OBJ_WLAN_AD_ID": clients})
        if "optical_info" in query:
            return xml({"OBJ_PON_OPTICALPARA_ID": [{"RxPower": -21.4, "TxPower": 2.4, "Temp": 37.2}]})
        up = int(time.time() - started) + 93_600
        if "statusmgr" in query:
            return xml({"OBJ_POWERONTIME_ID": [{"PowerOnTime": up}],
                        "OBJ_CPUMEMUSAGE_ID": [{"CpuUsage1": 14, "CpuUsage2": 9, "MemUsage": 47}],
                        "OBJ_DEVINFO_ID": [{"ModelName": "F670L", "SoftwareVer": "DEMO-1.0"}]})
        if "wan_internetstatus" in query:
            return xml({"ID_WAN_COMFIG": [{"ConnStatus": "Connected", "UpTime": up - 120}]})
        if "status_lan_info" in query:
            return xml({"OBJ_PON_PORT_BASIC_STATUS_ID": [
                {"Speed": speed, "OutBytes": down, "InBytes": down // 15}
                for speed, down in ((1000, 8_400_000_000), (100, 620_000_000), (10, 0), (10, 0))]})
        if "wlan_wlanstatus" in query:
            return xml({"OBJ_WLANCONFIGDRV_ID": [
                {"TotalBytesSent": 21_700_000_000, "TotalBytesReceived": 2_900_000_000}]})
        return ""

    return fetch

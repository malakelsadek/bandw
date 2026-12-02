"""Talking to a ZTE F670L's admin pages. Standard library only.

Reading uses only GETs. The only POSTs are login, logout, and pausing or unpausing a device.
"""
import base64
import hashlib
import http.client
import http.cookiejar
import ipaddress
import json
import pathlib
import re
import secrets
import socket
import ssl
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

DATA = pathlib.Path(__file__).resolve().parents[1]  # the project folder holds the private files
PIN_FILE = DATA / "router.pin"


class LoginError(SystemExit):
    """Exits with its message if nobody catches it."""


def check_pin(certificate, path):
    """Trust the first certificate seen, then insist on it, so another network's router gets nothing."""
    # shortcut: ZTE may ship one certificate on many units; also check the serial number if that matters
    seen = hashlib.sha256(certificate).hexdigest()
    if not path.exists():
        path.write_text(seen)
    elif path.read_text().strip() != seen:
        raise ssl.SSLError(f"Router certificate changed. If this really is your router, delete {path.name}.")


def make_client(ip):
    # The password must never leave the home network.
    if not ipaddress.ip_address(ip).is_private:
        sys.exit(f"{ip} is not a private address, refusing to send a password there.")
    context = ssl._create_unverified_context()  # self-signed; checked against the pin below instead

    class Pinned(http.client.HTTPSConnection):
        def connect(self):
            super().connect()
            check_pin(self.sock.getpeercert(binary_form=True), PIN_FILE)

    class PinnedHandler(urllib.request.HTTPSHandler):
        def https_open(self, request):
            return self.do_open(Pinned, request, context=context)

    class NoPlainHttp(urllib.request.HTTPHandler):
        def http_open(self, request):
            raise OSError("Refusing an unencrypted connection to the router.")

    opener = urllib.request.build_opener(
        PinnedHandler, NoPlainHttp, urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )

    def fetch(query="", form=None, headers={}):
        # A string form is sent exactly as given, because its signature covers those bytes.
        body = (form if isinstance(form, str) else urllib.parse.urlencode(form)).encode() if form else None
        request = urllib.request.Request(f"https://{ip}/{query}", body, headers)
        with opener.open(request, timeout=15) as response:
            return response.read().decode("utf-8", "replace")

    return fetch


def local_ip(router):
    """This computer's address on the router's network, or "" if there is no route."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((router, 443))  # sends nothing; just picks the local address
        except OSError:
            return ""
        return probe.getsockname()[0]


def password_hash(password, token):
    return hashlib.sha256((password + token).encode()).hexdigest()


def login(fetch, username, password):
    """Same steps as the router's own login page. One attempt only, to avoid a lockout."""
    fetch()
    session = json.loads(fetch("?_type=loginData&_tag=login_entry"))
    token = ET.fromstring(fetch("?_type=loginData&_tag=login_token")).text
    result = json.loads(fetch("?_type=loginData&_tag=login_entry", {
        "action": "login",
        "Username": username,
        "Password": password_hash(password, token),
        "_sessionTOKEN": session["sess_token"],
    }))
    if not result.get("login_need_refresh"):
        message = result.get("loginErrMsg") or result.get("promptMsg") or "no reason given"
        raise LoginError(f"Login failed: {message}\n"
                         "If the router admin page is open in a browser, log out there and retry.")


def session_token(html):
    found = re.search(r'_sessionTmpToken\s*=\s*"([^"]+)"', html)
    return found.group(1).encode().decode("unicode_escape") if found else ""


def logout(fetch):
    token = session_token(fetch())
    fetch("?_type=loginData&_tag=logout_entry", {"IF_LogOff": 1, "_sessionTOKEN": token})


def pairs(instance):
    result, name = {}, None
    for child in instance:
        if child.tag == "ParaName":
            name = child.text
        elif child.tag == "ParaValue" and name:
            result[name], name = child.text or "", None
    return result


def instances(root, name):
    return [pairs(instance) for instance in root.findall(f"{name}/Instance")]


def read_data(fetch, page, data):
    """The router only serves a data file after its page was opened."""
    fetch(f"?_type=menuView&_tag={page}&Menu3Location=0")
    return ET.fromstring(fetch(f"?_type=menuData&_tag={data}"))


def wifi_clients(fetch):
    root = read_data(fetch, "localNetStatus", "wlan_client_stat_lua.lua")
    found = instances(root, "OBJ_WLAN_AD_ID")
    if not found and root.findtext("IF_ERRORSTR") != "SUCC":
        raise ConnectionError("The router session ended.")
    return found


def router_info(fetch):
    """Router health and totals. Each page is optional: one that fails leaves its values out."""
    def section(page, data):
        try:
            return read_data(fetch, page, data)
        except (OSError, ET.ParseError):
            return ET.Element("none")

    def number(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    info = {}
    optical = instances(section("ponopticalinfo", "optical_info_lua.lua"), "OBJ_PON_OPTICALPARA_ID")
    if optical:
        info.update(rx_power=optical[0].get("RxPower"), tx_power=optical[0].get("TxPower"),
                    temperature=optical[0].get("Temp"))

    status = section("statusMgr", "devmgr_statusmgr_lua.lua")
    for item in instances(status, "OBJ_POWERONTIME_ID")[:1]:
        info["uptime"] = item.get("PowerOnTime")
    for item in instances(status, "OBJ_CPUMEMUSAGE_ID")[:1]:
        cores = [n for n in (number(item.get(f"CpuUsage{i}")) for i in range(1, 5)) if n is not None]
        info["cpu"] = sum(cores) / len(cores) if cores else None
        info["memory"] = number(item.get("MemUsage"))
    for item in instances(status, "OBJ_DEVINFO_ID")[:1]:
        info.update(model=item.get("ModelName"), firmware=item.get("SoftwareVer"))

    wan = instances(section("ethWanStatus", "wan_internetstatus_lua.lua&TypeUplink=2&pageType=1"), "ID_WAN_COMFIG")
    if wan:
        main_link = max(wan, key=lambda w: number(w.get("UpTime")) or 0)
        info.update(wan_status=main_link.get("ConnStatus"), wan_uptime=main_link.get("UpTime"))

    # TX/RX are the router's side here too: what it sends is what your devices download.
    ports = instances(section("localNetStatus", "status_lan_info_lua.lua"), "OBJ_PON_PORT_BASIC_STATUS_ID")
    if ports:
        info["ports"] = [{"speed": p.get("Speed"), "down": number(p.get("OutBytes")),
                          "up": number(p.get("InBytes"))} for p in ports]
    radios = instances(section("localNetStatus", "wlan_wlanstatus_lua.lua"), "OBJ_WLANCONFIGDRV_ID")
    if radios:
        info["wifi_down"] = sum(number(r.get("TotalBytesSent")) or 0 for r in radios)
        info["wifi_up"] = sum(number(r.get("TotalBytesReceived")) or 0 for r in radios)
    return info


# ---- pausing a device: a firewall MAC filter rule that drops its routed (internet) traffic

class Refused(Exception):
    """The router's settings are not in a state bandw is willing to change."""


FILTER_PAGE = "filterCriteria"
RULES, SWITCH = "firewall_macfilterv3_lua.lua", "firewall_filterglobal_lua.lua"


def der_read(data, at):
    """(tag, value, position after) of the DER element starting at `at`."""
    tag, length, at = data[at], data[at + 1], at + 2
    if length & 0x80:
        count = length & 0x7F
        length, at = int.from_bytes(data[at:at + count], "big"), at + count
    return tag, data[at:at + length], at + length


def rsa_encrypt(pem, message):
    """PKCS#1 v1.5 encryption with a public key, matching the JavaScript library on the router's page."""
    der = base64.b64decode(re.sub(r"-----[^-]+-----|\\n|\s", "", pem))
    outer = der_read(der, 0)[1]
    bits = der_read(outer, der_read(outer, 0)[2])[1][1:]
    numbers = der_read(bits, 0)[1]
    _, modulus, after = der_read(numbers, 0)
    n, e = int.from_bytes(modulus, "big"), int.from_bytes(der_read(numbers, after)[1], "big")
    size = (n.bit_length() + 7) // 8
    if len(message) > size - 11:
        raise ValueError("message too long for this key")
    padding = bytes(secrets.randbelow(255) + 1 for _ in range(size - 3 - len(message)))
    block = b"\x00\x02" + padding + b"\x00" + message
    return base64.b64encode(pow(int.from_bytes(block, "big"), e, n).to_bytes(size, "big")).decode()


def change(fetch, data, fields):
    """Send one settings change the way the router's own page does."""
    home = fetch()
    key = re.search(r"-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----", home, re.S)
    page = fetch(f"?_type=menuView&_tag={FILTER_PAGE}&Menu3Location=0")
    token = session_token(page) or session_token(home)
    if not key or not token:
        raise Refused("Couldn't find what's needed to sign a change on this firmware.")
    body = urllib.parse.urlencode({**fields, "_sessionTOKEN": token}, quote_via=urllib.parse.quote)
    check = rsa_encrypt(key.group(0), hashlib.sha256(body.encode()).hexdigest().encode())
    reply = ET.fromstring(fetch(f"?_type=menuData&_tag={data}", body, {"Check": check}))
    result = reply.findtext("IF_ERRORSTR")
    if result != "SUCC":
        raise Refused(f"The router refused the change: {result}")


def filter_state(fetch):
    """(the global filter settings, every MAC filter rule)."""
    switch = read_data(fetch, FILTER_PAGE, SWITCH)
    rules = read_data(fetch, FILTER_PAGE, RULES)
    settings = instances(switch, "OBJ_FWBASE_ID")
    if not settings or rules.findtext("IF_ERRORSTR") != "SUCC":
        raise Refused("Couldn't read the router's filter settings.")
    return settings[0], [pairs(item) for item in rules.findall("*/Instance")]


def rule_name(mac):
    return "bandw-" + mac.replace(":", "")[-6:]


def ours(rule, mac=None):
    source = rule.get("SrcMacAddr", "").lower()
    return rule.get("Name") == rule_name(source) and mac in (None, source)


def paused_devices(fetch):
    settings, rules = filter_state(fetch)
    if settings.get("MacFilterEnable") != "1" or settings.get("MacFilterTarget") != "Discard":
        return set()
    return {rule["SrcMacAddr"].lower() for rule in rules if ours(rule)}


def switch_filter(fetch, settings, on):
    fields = {"IF_ACTION": "Apply", "_InstID": settings.get("_InstID", ""), "MacFilterEnable": "1" if on else "0",
              "MacFilterTarget": "Discard"}
    for name in ("UrlFilterEnable", "UrlFilterTarget"):  # same form on the router: keep as they are
        fields[name] = settings.get(name, "")
    change(fetch, SWITCH, fields)
    if filter_state(fetch)[0].get("MacFilterEnable") != fields["MacFilterEnable"]:
        raise Refused("The router didn't apply the filter switch.")


def delete_rules(fetch, rules):
    for rule in rules:
        change(fetch, RULES, {"IF_ACTION": "Delete", "_InstID": rule["_InstID"]})


def set_paused(fetch, mac, paused):
    mac = mac.lower()
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        raise Refused("That isn't a device address.")
    settings, rules = filter_state(fetch)
    if settings.get("MacFilterTarget") != "Discard":
        # In "Permit" mode the list means "only these", and adding to it could cut everyone else off.
        raise Refused("The router's MAC filter is in Permit mode, so bandw won't touch it.")
    enabled = settings.get("MacFilterEnable") == "1"
    mine = [rule for rule in rules if ours(rule, mac)]

    if not paused:
        delete_rules(fetch, mine)
        settings, rules = filter_state(fetch)
        if any(ours(rule, mac) for rule in rules):
            raise Refused("The router kept the rule. Remove it in the router's admin page.")
        if not rules and settings.get("MacFilterEnable") == "1":
            switch_filter(fetch, settings, False)
        return

    if not enabled and any(not ours(rule) for rule in rules):
        raise Refused("You have other filter rules that are switched off. Pausing would switch them on.")
    if not mine:
        # shortcut: field values inferred from the router's form; the read-back below is what proves them
        change(fetch, RULES, {"IF_ACTION": "Apply", "_InstID": "-1", "SrcMacAddr": mac, "DstMacAddr": "",
                              "Protocol": "ALL", "Name": rule_name(mac), "Type": "Route"})
        settings, rules = filter_state(fetch)
        added = [rule for rule in rules if rule.get("Name") == rule_name(mac)]
        if len(added) != 1 or not ours(added[0], mac) or added[0].get("Type") != "Route":
            delete_rules(fetch, [rule for rule in added if "_InstID" in rule])
            raise Refused("The rule didn't save as expected, so it was not switched on. "
                          "Check the router's filter page.")
    if not enabled:
        switch_filter(fetch, settings, True)

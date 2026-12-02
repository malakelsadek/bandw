"""Talking to a ZTE F670L's admin pages. Standard library only.

The only POSTs are login and logout; everything else is a GET.
"""
import hashlib
import http.client
import http.cookiejar
import ipaddress
import json
import pathlib
import re
import socket
import ssl
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

PIN_FILE = pathlib.Path(__file__).with_name("router.pin")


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

    def fetch(query="", form=None):
        body = urllib.parse.urlencode(form).encode() if form else None
        with opener.open(f"https://{ip}/{query}", body, timeout=15) as response:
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


def logout(fetch):
    found = re.search(r'_sessionTmpToken\s*=\s*"([^"]+)"', fetch())
    token = found.group(1).encode().decode("unicode_escape") if found else ""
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

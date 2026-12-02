"""Read-only look at the router's MAC filter pages, to learn what blocking a device would need.

Changes nothing: apart from login and logout, every request is a GET. Writes mac_report.txt.
Usage: python -m tools.mac_filter_check [router_ip]    Self-test: add --selftest
"""
import getpass
import re
import sys
import xml.etree.ElementTree as ET

from bandw.f670l import login, logout, make_client, pairs
from tools.probe import SKIP, data_names, page_tags

WANTED = re.compile(r"macfilter|filterglobal|parentctrl", re.I)
SHOWN = {"ACLPolicy", "WLANViewName", "Enable", "MacFilterEnable", "MacFilterTarget", "Type", "Mode"}
MAC = re.compile(r"(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|\b[0-9a-f]{12}\b", re.I)


def redact(line):
    return MAC.sub("<mac>", line)


def describe_data(xml):
    """Every instance's fields. Only mode-like values are shown."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return ["    (not XML)"]
    lines = [f"    result: {root.findtext('IF_ERRORSTR')}"]
    for obj in root:
        for number, instance in enumerate(obj.findall("Instance")):
            lines.append(f"    {obj.tag} #{number}")
            for name, value in pairs(instance).items():
                safe = name in SHOWN and re.fullmatch(r"[\w.]{0,30}", value) and not MAC.fullmatch(value)
                lines.append(f"        {name} = {value if safe else '<hidden>'}")
    return lines


def describe_page(html):
    """The form's field names and the script lines that send changes."""
    lines = []
    for tag in re.findall(r"<(?:input|select|option)\b[^>]*>", html):
        kept = re.findall(r"""\b(name|id|type)\s*=\s*["']([^"']*)["']""", tag)
        if tag.startswith("<option"):
            kept += re.findall(r"""\b(value)\s*=\s*["']([\w.]{0,30})["']""", tag)
        lines.append(f"    {tag.split()[0][1:]} " + " ".join(f"{k}={v}" for k, v in kept))
    for line in html.splitlines():
        if re.search(r"IF_ACTION|dataPost|_lua\.lua|ACLPolicy|_InstID", line) and "TmpToken" not in line:
            lines.append("    js " + line.strip()[:200])
    return [redact(line) for line in lines]


def inspect(fetch, home, limit=150):
    report = []
    for page in list(dict.fromkeys(["wlanAdvanced", "filterCriteria"] + page_tags(home)))[:limit]:
        if SKIP.search(page):
            continue
        try:
            html = fetch(f"?_type=menuView&_tag={page}&Menu3Location=0")
        except OSError:
            continue
        names = [n.replace("&amp;", "&") for n in dict.fromkeys(data_names(html))]
        if not any(WANTED.search(n) for n in names):
            continue
        report.append(f"\n=== page {page}")
        report += describe_page(html)
        for name in names:
            if SKIP.search(name):
                continue
            report.append(f"  --- data {name}")
            try:
                report += describe_data(fetch(f"?_type=menuData&_tag={name}"))
            except OSError as error:
                report.append(f"    failed: {error}")
    return report


def selftest():
    xml = ("<r><IF_ERRORSTR>SUCC</IF_ERRORSTR><OBJ><Instance>"
           "<ParaName>ACLPolicy</ParaName><ParaValue>Disabled</ParaValue>"
           "<ParaName>MACAddress</ParaName><ParaValue>aa:bb:cc:dd:ee:ff</ParaValue>"
           "<ParaName>Type</ParaName><ParaValue>aabbccddeeff</ParaValue></Instance></OBJ></r>")
    text = "\n".join(describe_data(xml))
    assert "ACLPolicy = Disabled" in text and "aa:bb" not in text and "aabbcc" not in text
    html = ('<input type="text" name="MAC" value="secret-ssid">\n<option value="Ban">\n'
            'x("a_macfilter_lua.lua", "aa:bb:cc:dd:ee:ff")\n_sessionTmpToken="abc"; dataPost()')
    page = "\n".join(describe_page(html))
    assert "name=MAC" in page and "value=Ban" in page and "<mac>" in page
    assert not any(word in page for word in ("secret-ssid", "aa:bb", "abc"))
    calls = []

    def fake(query="", form=None):
        calls.append((query, form))
        return html if "menuView&_tag=wlanAdvanced" in query else xml if "menuData" in query else ""

    assert any("=== page wlanAdvanced" in line for line in inspect(fake, '{"id":"reboot"}'))
    assert all(form is None for _, form in calls) and not any("reboot" in query for query, _ in calls)
    print("selftest ok")


def main():
    if "--selftest" in sys.argv:
        return selftest()
    ip = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
    fetch = make_client(ip)
    username = input("Router username [admin]: ").strip() or "admin"
    login(fetch, username, getpass.getpass("Router password (typing stays invisible): "))
    try:
        print("Logged in. Reading pages, nothing is changed...")
        report = inspect(fetch, fetch())
    finally:
        logout(fetch)
    with open("mac_report.txt", "w", encoding="utf-8") as file:
        file.write("\n".join(report) + "\n")
    print(f"Done. {sum(line.startswith(chr(10) + '===') for line in report)} filter page(s). Saved to mac_report.txt")


if __name__ == "__main__":
    main()

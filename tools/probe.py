"""Read-only probe: lists which data a ZTE F670L exposes on its admin pages.

Only POSTs are login and logout; everything else is a GET. Standard library only.
Usage: python -m tools.probe [router_ip]      Self-test: python -m tools.probe --selftest
"""
import getpass
import re
import sys
import xml.etree.ElementTree as ET

from bandw.f670l import login, logout, make_client

SKIP = re.compile(r"reboot|restart|restore|reset|upgrade|logout|backup|download|diag", re.I)
COUNTER = re.compile(r"byte|octet|packet|pkt|rate|speed|power|temp|volt|current|time", re.I)
SECRET = re.compile(r"pass|key|psk|pin|user", re.I)
NUMBER = re.compile(r"-?\d+(\.\d+)?")


def page_tags(html):
    # Literal values only (not JS variables or hiddenData tags), and never a data file name like x.lua.
    return re.findall(
        r"""(?:(?:\bid["']?\s*:\s*|openLink\(\s*|MenuPage=)["']|menuView&(?:amp;)?_tag=)"""
        r"""([A-Za-z]\w+)(?![\w.])""", html)


def data_names(html):
    return re.findall(r"\w+\.lua(?:&(?:amp;)?\w+=\w+)*", html)


def summarize(xml):
    """{object name: (instance count, {field: sample})}. Values are hidden unless they are plain counters."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return {}
    objects = {}
    for obj in root:
        instances = obj.findall("Instance")
        fields = {}
        for instance in instances:
            texts = [(child.text or "") for child in instance]
            tags = [child.tag for child in instance]
            for i in range(len(tags) - 1):
                if tags[i] == "ParaName" and tags[i + 1] == "ParaValue":
                    name, value = texts[i], texts[i + 1]
                    safe = COUNTER.search(name) and not SECRET.search(name) and NUMBER.fullmatch(value)
                    fields.setdefault(name, value if safe else "<hidden>")
        if fields:
            objects[obj.tag] = (len(instances), fields)
    return objects


def crawl(fetch, home, limit=200):
    seeds = ["localNetStatus", "ethWanStatus", "ponopticalinfo", "statusMgr"]
    queue = list(dict.fromkeys(page_tags(home) + seeds))
    seen_pages, seen_data, report = set(), set(), []
    while queue and len(seen_pages) < limit:
        page = queue.pop(0)
        if page in seen_pages or SKIP.search(page):
            continue
        seen_pages.add(page)
        try:
            html = fetch(f"?_type=menuView&_tag={page}&Menu3Location=0")
        except OSError as error:
            report.append(f"\n[{page}] page failed: {error}")
            continue
        queue += page_tags(html)
        for name in data_names(html):
            name = name.replace("&amp;", "&")
            if name in seen_data or SKIP.search(name):
                continue
            seen_data.add(name)
            try:
                objects = summarize(fetch(f"?_type=menuData&_tag={name}"))
            except OSError as error:
                report.append(f"\n[{page}] {name} failed: {error}")
                continue
            for obj, (count, fields) in objects.items():
                report.append(f"\n[{page}] {name} -> {obj} x{count}")
                report += [f"    {field} = {value}" for field, value in fields.items()]
    unread = {page for page in queue if page not in seen_pages and not SKIP.search(page)}
    if unread:
        report.append(f"\nPage limit reached, {len(unread)} pages not read.")
    return len(seen_pages), len(seen_data), report


def selftest():
    xml = ("<r><OBJ><Instance><ParaName>InBytes</ParaName><ParaValue>42</ParaValue>"
           "<ParaName>MACAddress</ParaName><ParaValue>aa:bb</ParaValue>"
           "<ParaName>KeyPassphraseTime</ParaName><ParaValue>1234</ParaValue></Instance></OBJ></r>")
    assert summarize(xml) == {"OBJ": (1, {"InBytes": "42", "MACAddress": "<hidden>",
                                          "KeyPassphraseTime": "<hidden>"})}
    assert summarize("<html>not xml") == {}
    calls = []

    def fake(query="", form=None):
        calls.append(query)
        if "menuView&_tag=localNetStatus" in query:
            return 'x("/?_type=menuData&_tag=stat_lua.lua"); x("reboot_lua.lua"); openLink(\'rebootPage\')'
        return xml if "menuData" in query else ""

    _, data_count, report = crawl(fake, '{"id":"localNetStatus"}')
    assert data_count == 1 and any("InBytes = 42" in line for line in report)
    assert not any("reboot" in call for call in calls)
    links = ('{"id":"homePage"} id: pageId, openLink(pageurl) openLink(\'arpTable\') MenuPage=\'dns\' '
             '"/?_type=menuView&_tag=sntp&x=1" "/?_type=menuData&_tag=stat_lua.lua" '
             '"/?_type=menuView&_tag=" "/?_type=hiddenData&_tag=sntp_data" {"id":"a_lua.lua"}')
    assert page_tags(links) == ["homePage", "arpTable", "dns", "sntp"]
    assert "1 pages not read" in crawl(fake, '{"id":"aa"} {"id":"bb"}', limit=5)[2][-1]
    print("selftest ok")


def main():
    if "--selftest" in sys.argv:
        return selftest()
    ip = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
    fetch = make_client(ip)
    username = input("Router username [admin]: ").strip() or "admin"
    login(fetch, username, getpass.getpass("Router password (typing stays invisible): "))
    try:
        print("Logged in. Reading pages, this can take a minute...")
        pages, sources, report = crawl(fetch, fetch())
    finally:
        logout(fetch)
    text = f"pages read: {pages}, data sources: {sources}\n" + "\n".join(report) + "\n"
    with open("probe_report.txt", "w", encoding="utf-8") as file:
        file.write(text)
    print(f"Done. Read {pages} pages and {sources} data sources. Report saved to probe_report.txt")


if __name__ == "__main__":
    main()

"""Does the router's per-device Wi-Fi counter follow real traffic? Downloads 10 MB and watches.

Run on the machine being measured, connected to the router by Wi-Fi.
Usage: python counter_test.py [router_ip]      Self-test: python counter_test.py --selftest
"""
import getpass
import socket
import sys
import time
import urllib.request

from f670l import login, logout, make_client, wifi_clients

SIZE = 10_000_000
URL = f"https://speed.cloudflare.com/__down?bytes={SIZE}"
WAIT, STEP = 180, 10


def read_counter(fetch, ip):
    """(bytes the router has sent to this IP, seconds it has been connected)."""
    for client in wifi_clients(fetch):
        if client.get("IPAddress") == ip:
            return int(client["TXBytes"]), int(client["LinkTime"])
    sys.exit(f"The router lists no Wi-Fi device with this machine's address ({ip}).")


def download():
    request = urllib.request.Request(URL, headers={"User-Agent": "bandw"})
    received = 0
    with urllib.request.urlopen(request, timeout=60) as response:
        while chunk := response.read(65536):
            received += len(chunk)
    return received


def watch(read, fetch_file, sleep=time.sleep, clock=time.monotonic):
    start_bytes, start_link = read()
    print(f"Before: {start_bytes / 1e6:.1f} MB (connected {start_link} s)")
    size = fetch_file()
    print(f"Downloaded {size / 1e6:.1f} MB. Watching the router's counter...")
    done = clock()
    while True:
        now_bytes, now_link = read()
        elapsed, grew = clock() - done, now_bytes - start_bytes
        print(f"  +{elapsed:3.0f} s: counter grew {grew / 1e6:.1f} MB (connected {now_link} s)")
        if grew < 0 or now_link < start_link:
            return "INCONCLUSIVE: the device reconnected or the counter restarted. Run again."
        if grew >= 0.9 * size:
            return f"WORKS: the counter included the download after about {elapsed:.0f} s."
        if elapsed >= WAIT:
            return f"DOES NOT FOLLOW: only {grew / 1e6:.1f} MB counted after {WAIT} s."
        sleep(STEP)


def selftest():
    xml = ("<r><OBJ_WLAN_AD_ID><Instance><ParaName>IPAddress</ParaName><ParaValue>10.0.0.2</ParaValue>"
           "<ParaName>HostName</ParaName><ParaValue/><ParaName>TXBytes</ParaName><ParaValue>5</ParaValue>"
           "<ParaName>LinkTime</ParaName><ParaValue>9</ParaValue></Instance></OBJ_WLAN_AD_ID></r>")
    assert read_counter(lambda query: xml, "10.0.0.2") == (5, 9)

    def run(samples):
        readings, ticks = iter(samples), iter(range(0, 10_000, 100))
        return watch(lambda: next(readings), lambda: 100, lambda s: None, lambda: next(ticks))

    assert run([(0, 1), (10, 2), (120, 3)]).startswith("WORKS")
    assert run([(0, 1), (0, 2), (0, 3)]).startswith("DOES NOT FOLLOW")
    assert run([(500, 90), (3, 1)]).startswith("INCONCLUSIVE")
    print("selftest ok")


def main():
    if "--selftest" in sys.argv:
        return selftest()
    router = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
    fetch = make_client(router)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_socket:
        probe_socket.connect((router, 443))  # sends nothing; just picks the local address
        own_ip = probe_socket.getsockname()[0]
    print("This test downloads 10 MB from speed.cloudflare.com.")
    username = input("Router username [admin]: ").strip() or "admin"
    login(fetch, username, getpass.getpass("Router password (typing stays invisible): "))
    try:
        print(watch(lambda: read_counter(fetch, own_ip), download))
    finally:
        logout(fetch)


if __name__ == "__main__":
    main()

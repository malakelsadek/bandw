"""Turning router counters into usage history, stored in SQLite."""
import calendar
import datetime as dt
import sqlite3
import threading
import time

POLL = 10


def day_of(timestamp):
    return dt.date.fromtimestamp(timestamp)


def range_start(span, now):
    today = day_of(now)
    first = {"today": today, "week": today - dt.timedelta(days=6), "month": today.replace(day=1)}[span]
    return time.mktime(first.timetuple())


def buckets(rows, start, today):
    """Totals per day for the last 30 days, and per hour of day from `start` on."""
    days = {today - dt.timedelta(days=n): [0, 0] for n in range(29, -1, -1)}
    hours = [[0, 0] for _ in range(24)]
    for row in rows:
        targets = [days.get(day_of(row["hour"]))]
        if row["hour"] >= start:
            targets.append(hours[dt.datetime.fromtimestamp(row["hour"]).hour])
        for target in filter(None, targets):
            target[0] += row["down"]
            target[1] += row["up"]
    return ([{"date": day.isoformat(), "down": v[0], "up": v[1]} for day, v in days.items()],
            [{"label": f"{h:02d}:00", "down": v[0], "up": v[1]} for h, v in enumerate(hours)])


def overview(rows, now):
    """Network-wide totals, independent of the range being viewed. `rows` is all history."""
    today = day_of(now)
    result = {}
    for span in ("today", "week", "month", "all"):
        start = 0 if span == "all" else range_start(span, now)
        result[span] = {key: sum(r[key] for r in rows if r["hour"] >= start) for key in ("down", "up")}
    per_day = {}
    for row in rows:
        day = day_of(row["hour"])
        per_day[day] = per_day.get(day, 0) + row["down"] + row["up"]
    this_month = [used for day, used in per_day.items() if day >= today.replace(day=1)]
    average = sum(per_day.values()) / len(per_day) if per_day else 0
    result.update(since=min(per_day).isoformat() if per_day else None, recorded_days=len(per_day),
                  daily_average=average, projected_month=None, busiest=None)
    # Fewer than three days says too little about a whole month.
    if len(per_day) >= 3:
        left = calendar.monthrange(today.year, today.month)[1] - today.day
        result["projected_month"] = sum(this_month) + average * left
    if per_day:
        day = max(per_day, key=per_day.get)
        result["busiest"] = {"date": day.isoformat(), "bytes": per_day[day]}
    return result


def grown(new, old, elapsed):
    if new >= old:
        return new - old
    # shortcut: assumes a 32-bit counter if it went backwards without a reconnect; unverified on this router
    wrapped = new + 2**32 - old
    return wrapped if old < 2**32 and wrapped <= elapsed * 125_000_000 else 0


def usage_since(previous, down, up, link, now):
    """(bytes down, bytes up, bits/s down, bits/s up) since the previous reading of one device."""
    if previous is None:
        return 0, 0, 0, 0  # first sighting: no idea when those bytes were used
    old_down, old_up, old_link, seen = previous
    elapsed = now - seen
    if elapsed <= 0:
        return 0, 0, 0, 0
    long_gap = elapsed > 3600
    if link >= old_link and link >= old_link + elapsed - 30:  # same connection as before
        if long_gap and day_of(seen) != day_of(now):
            return 0, 0, 0, 0  # can't tell which day it belongs to
        new_down, new_up = grown(down, old_down, elapsed), grown(up, old_up, elapsed)
        if elapsed > 3 * POLL:
            return new_down, new_up, 0, 0
        return new_down, new_up, new_down * 8 / elapsed, new_up * 8 / elapsed
    if long_gap and day_of(now - link) != day_of(now):
        return 0, 0, 0, 0
    return down, up, 0, 0  # reconnected: the counters restarted from zero


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS devices(
                mac TEXT PRIMARY KEY, host TEXT, alias TEXT DEFAULT '', ip TEXT, band TEXT, rssi TEXT,
                tx INTEGER, rx INTEGER, link INTEGER, seen REAL, down_bps REAL, up_bps REAL);
            CREATE TABLE IF NOT EXISTS usage(
                hour INTEGER, mac TEXT, down INTEGER, up INTEGER, PRIMARY KEY(hour, mac));
        """)
        self.last_poll, self.status, self.router = 0, "Starting", {}
        self.router_lock, self.fetch = threading.Lock(), None  # the one router session, shared
        self.paused = set()
        self.link_rates = {}  # live only: mac -> (to device, from device) in kbit/s

    def add_usage(self, timestamp, mac, down, up):
        self.db.execute(
            "INSERT INTO usage VALUES(?,?,?,?) ON CONFLICT(hour, mac) "
            "DO UPDATE SET down = down + excluded.down, up = up + excluded.up",
            (int(timestamp // 3600 * 3600), mac, down, up))

    def record(self, clients, now):
        with self.lock, self.db:
            for client in clients:
                mac = client.get("MACAddress", "").lower()
                try:
                    # TX and RX are from the router's side: it transmits what the device downloads.
                    tx, rx, link = (int(client[key]) for key in ("TXBytes", "RXBytes", "LinkTime"))
                except (KeyError, ValueError):
                    continue
                if not mac:
                    continue
                previous = self.db.execute(
                    "SELECT tx, rx, link, seen FROM devices WHERE mac = ?", (mac,)).fetchone()
                down, up, down_bps, up_bps = usage_since(
                    tuple(previous) if previous else None, tx, rx, link, now)
                if down or up:
                    self.add_usage(now, mac, down, up)
                self.link_rates[mac] = client.get("TxRate"), client.get("RxRate")
                self.db.execute(
                    "INSERT INTO devices(mac, host, ip, band, rssi, tx, rx, link, seen, down_bps, up_bps) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(mac) DO UPDATE SET "
                    "host=excluded.host, ip=excluded.ip, band=excluded.band, rssi=excluded.rssi, "
                    "tx=excluded.tx, rx=excluded.rx, link=excluded.link, seen=excluded.seen, "
                    "down_bps=excluded.down_bps, up_bps=excluded.up_bps",
                    (mac, client.get("HostName", ""), client.get("IPAddress", ""), client.get("BAND", ""),
                     client.get("RSSI", ""), tx, rx, link, now, down_bps, up_bps))
            self.last_poll = now

    def rename(self, mac, alias):
        with self.lock, self.db:
            self.db.execute("UPDATE devices SET alias = ? WHERE mac = ?", (alias.strip()[:40], mac))

    def device(self, mac, span, now):
        """One device: daily totals for 30 days, and the chosen range split by hour of day."""
        with self.lock:
            rows = self.db.execute("SELECT hour, down, up FROM usage WHERE mac = ?", (mac,)).fetchall()
        days, hours = buckets(rows, range_start(span, now), day_of(now))
        return {"days": days, "hours": hours}

    def summary(self, span, now):
        start = range_start(span, now)
        with self.lock:
            totals = {row["mac"]: row for row in self.db.execute(
                "SELECT mac, SUM(down) down, SUM(up) up FROM usage WHERE hour >= ? GROUP BY mac", (start,))}
            # shortcut: reads all history each time (24 rows a day); summarise old days if that gets slow
            history = self.db.execute(
                "SELECT hour, SUM(down) down, SUM(up) up FROM usage GROUP BY hour").fetchall()
            rows = self.db.execute("SELECT * FROM devices").fetchall()
        days, hours = buckets(history, start, day_of(now))
        devices = []
        for row in rows:
            used = totals.get(row["mac"])
            online = row["seen"] == self.last_poll and self.status == "ok"
            rates = self.link_rates.get(row["mac"], (None, None))
            devices.append({
                "paused": row["mac"] in self.paused, "mac": row["mac"], "alias": row["alias"], "host": row["host"], "ip": row["ip"],
                "rssi": row["rssi"], "online": online, "seen": row["seen"],
                "down": used["down"] if used else 0, "up": used["up"] if used else 0,
                "down_bps": row["down_bps"] if online else 0, "up_bps": row["up_bps"] if online else 0,
                # the router's own count for the current connection, including before bandw started
                "connected": row["link"], "since_down": row["tx"], "since_up": row["rx"],
                "link_down_kbps": rates[0], "link_up_kbps": rates[1],
            })
        devices.sort(key=lambda d: (-(d["down"] + d["up"]), not d["online"], d["mac"]))
        return {"status": self.status, "last_poll": self.last_poll, "router": self.router, "devices": devices,
                "days": days, "hours": hours, "usage": overview(history, now)}

# bandw

A local dashboard showing which Wi-Fi devices use your internet data. Built for the ZTE F670L
router. Needs Python 3.12 and no extra packages.

## Run

```powershell
python bandw.py
```

Enter your router login, then open http://127.0.0.1:8765. Stop with Ctrl+C, which also logs out.

No router? Try it with fake data:

```powershell
python bandw.py --demo
```

Options: `--router 192.168.0.1`, `--port 9000`.

## What it shows

- Download and upload per device: today, last 7 days, this calendar month
- Daily totals for the last 30 days
- Live speed per device, and which devices are online
- Click a device for its daily and hourly history
- Fibre signal and router uptime
- Which apps on the computer running bandw used the most (Windows only)
- Your own names for devices

## Limits

- Wi-Fi devices only. Wired devices aren't counted yet.
- Apps are listed only for this computer, on its current network. bandw can't see apps on other devices.
- Totals include traffic between your own devices.
- Nothing is recorded while bandw isn't running. After a gap, usage from a connection that stayed
  up is counted only if it clearly belongs to today.
- Logging in to the router's admin page may interrupt bandw (or the other way round). It retries
  after a minute or more.

## Privacy and security

- Your password is kept in memory only.
- App names are read from Windows and are not saved by bandw.
- The dashboard listens on `127.0.0.1` only.
- The router's certificate is remembered in `router.pin` on first use, and a different one is refused.
  Routers of the same model may share a certificate, so run bandw only on your home network.
- Usage history is stored in `bandw.db`. It and `router.pin` are ignored by Git.

## Development

```powershell
python -m unittest
```

| File | Purpose |
|---|---|
| `bandw.py` | Collector, storage, local web server |
| `dashboard.html` | The page |
| `f670l.py` | Router login and reading. Add other routers alongside it |
| `apps.py` | Per-app usage from Windows |
| `demo.py` | Fake router, history and apps |
| `probe.py` | Lists what data your router exposes (writes `probe_report.txt`) |
| `counter_test.py` | Checks the per-device counter against a 10 MB download |

## Ideas

Data budget alerts, new device warnings, speed test button, wired port totals.

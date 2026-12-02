<h1><img src="bandw/web/icon.svg" width="44" alt=""> bandw</h1>

[![License: MIT](https://img.shields.io/badge/license-MIT-38d6ff)](LICENSE)

**See what uses your home internet.** bandw is a local dashboard that reads your router and shows how much
data each Wi-Fi device uses, live and over time. It currently supports the **ZTE F670L**.

Python 3.12, no extra packages, nothing sent to any cloud account.

![The bandw dashboard with made-up demo data](docs/images/dashboard.png)

Click a device to see when it uses data:

![Details for one device, with made-up demo data](docs/images/device-details.png)

*Both pictures come from demo mode. Every device, app and number in them is made up.*

## Try it without a router

```powershell
git clone https://github.com/malakelsadek/bandw.git
cd bandw
python bandw.py --demo
```

Then open http://127.0.0.1:8765.

## Run it on your network

```powershell
python bandw.py
```

Enter your router login when asked. Stop with Ctrl+C, which also logs out.

| Option | Meaning |
|---|---|
| `--router 192.168.0.1` | Router address (default `192.168.1.1`) |
| `--port 9000` | Dashboard port (default `8765`) |
| `--no-ping` | Don't measure latency to `1.1.1.1` |
| `--demo` | Made-up data |

## What it shows

- **Data used:** today, 7 days, this month, everything recorded, daily average, month forecast, busiest day
- **Devices:** download, upload, share of the total, live speed, signal, address, and your own names
- **Per device:** last 30 days, hour by hour, Wi-Fi link speed, time connected
- **Network:** daily and hourly traffic charts
- **Router:** internet link, uptime, fibre signal, temperature, CPU, memory, wired ports, Wi-Fi totals
- **Latency** to the internet
- **Pause** a device's internet and unpause it again
- **Apps** on the computer running bandw (Windows only)

## Limits

- Usage history covers Wi-Fi devices. Wired ports show only the router's totals since it restarted.
- Totals include traffic between your own devices.
- Nothing is recorded while bandw isn't running. After a gap, usage from a connection that stayed
  up is counted only if it clearly belongs to today.
- The router counts bytes per device, not apps or websites. App names are available only for the
  computer running bandw, on the network it's connected to.
- Logging in to the router's admin page may interrupt bandw (or the other way round). It retries
  after a minute or more.

## Pausing a device

**pause** adds a MAC filter rule on your router that drops the device's internet traffic; the device stays
on Wi-Fi. **unpause** removes that rule. bandw only adds rules named `bandw-…`, won't pause the computer it
runs on, and refuses if your router's filter is in Permit mode or holds switched-off rules of your own.

This feature is new: try it on a spare device first. You can always delete the rule in the router's admin
page. A device that changes its (randomised) Wi-Fi address gets around it. Only use it on your own network.

## Privacy and security

- Your router password is kept in memory only.
- The dashboard listens on `127.0.0.1` only.
- Once a minute bandw opens a connection to `1.1.1.1` to measure latency, sending no data of yours.
  Turn it off with `--no-ping`.
- App names are read from Windows and are not saved.
- Usage history is stored in `bandw.db`. The router's certificate is remembered in `router.pin`, and a
  different one is refused. Git ignores both. Routers of the same model may share a certificate,
  so run bandw only on your home network.

## Project layout

```
bandw.py          start here
bandw/
  server.py       collector and local web server
  store.py        usage history (SQLite)
  f670l.py        router login and reading
  apps.py         per-app usage from Windows
  demo.py         made-up router, history and apps
  web/            dashboard page and icon
tools/            probe a router, check its counters
tests/            unit tests
docs/images/      screenshots
```

## Future additions

Ideas, not promises. Help with any of them is welcome.

- [ ] Data budget with alerts when you're close to your limit
- [ ] Notification when a new device joins
- [ ] Scheduled pausing, such as at bedtime, and automatic pause at a per-device limit
- [ ] Speed test button, with a warning about the data it uses
- [ ] Start automatically with Windows, with the router password stored encrypted
- [ ] Usage history for wired ports
- [ ] Export history to CSV
- [ ] Website names from a DNS logger such as Pi-hole or AdGuard Home
- [ ] Per-app usage on macOS and Linux
- [ ] Support for more routers
- [ ] Run on an always-on device such as a Raspberry Pi

## Contributing

Support for more routers is very welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE). bandw is not affiliated with ZTE.

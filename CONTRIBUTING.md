# Contributing to bandw

## Run the tests

```powershell
python -m unittest
python -m tools.probe --selftest
python -m tools.counter_test --selftest
```

## Adding a router

1. `python -m tools.probe` lists the data a ZTE F670L-style admin page exposes. It writes
   `probe_report.txt` with values hidden except plain counters.
2. Add a module next to `bandw/f670l.py` that provides `login`, `logout`, `wifi_clients` and `router_info`.
3. `python -m tools.counter_test` checks that per-device counters follow real traffic. It downloads 10 MB.

## Never commit private data

- Don't add `bandw.db`, `router.pin` or `probe_report.txt`.
- Use made-up devices and addresses in tests, issues and pull requests.
- Take screenshots with `python bandw.py --demo` only.

## Style

Standard library only unless a dependency clearly earns its place. Keep changes small and add a test
for new logic.

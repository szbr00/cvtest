# Legacy Lane B (archived)

Lane B ran the deploy suite as a root systemd oneshot on a long-lived host.
It is kept for reference only; the delivery path is the single-container lane
(`lanes/main_lane.py` + `lanes/main_lane_container.sh`) driven by
`.github/workflows/container-nightly.yml`.

| File | Purpose |
| --- | --- |
| `lane-b.sh` | deploy -> suite -> teardown wrapper |
| `lane-b-stop.sh` | best-effort down, wired as the unit's `ExecStopPost` |
| `systemd/curvine-lane-b.{service,timer}` | root oneshot unit and daily timer |
| `lane-b.env.example` | environment template for the unit |

`tools/smoke-stub.sh` still uses `legacy/lane-b.sh` for the no-LTP deploy
smoke, so the script must keep working; only the scheduling path is retired.

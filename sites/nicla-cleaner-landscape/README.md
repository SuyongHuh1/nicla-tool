# Nicla Cleaner mobile UI prototype

Buildless dashboard for an iPhone 18 Pro landscape viewport, with a simulated
planning view and a live v3 monitor.

The planning view demonstrates:

- a robot/roller origin and an approach path to the active target;
- automatic priority hand-off between multiple stool detections;
- a separate multi-lane, overlapping coverage pattern for a wide urine area;
- target-specific turn, travel, and roller actions in a compact side panel.

Urine remains explicitly marked as an untrained candidate. Its coverage route
is a UI/behavior concept, not a validated urine-model output.

## Live v3 monitor

Connect Nicla Vision via USB with the v3 driving stream already running. From
the repository root, install the monitor dependencies and use the camera port
shown by `--list-ports` in place of `COM4`.

```powershell
python -m pip install -r tools/v3_stool_diagnostics/requirements.txt
python tools/v3_stool_diagnostics/viewer.py --list-ports
python tools/v3_stool_diagnostics/viewer.py --port COM4 --attach --web-port 4173
```

Open `http://127.0.0.1:4173/?live=1` on the same PC. The native viewer also opens
and supports video recording with `R`. The browser toolbar switches between the
original picture, the selected target's FOMO cell, and its final ROI box. The
camera image and command come from the same v3 USB packet.
The upper-left overlay shows the requested movement, and the side panel shows
the last 15 seconds of ToF sensor range along the sensor's view.
If USB disconnects, the dashboard shows a waiting state and retries the same
port until the camera reconnects.

For a bench check of the roller, run the same command without `--attach`.
Press `C` in the desktop comparison window and click the height of the roller's
floor-contact mark in the rightmost image. Use `W` and `S` to move the line vertically and `J` and `L` to adjust the angle.
The box view in the browser shows the same line across the camera frame. When pixels reach it the line turns red. This mode
reports the test result without sending movement commands to the UNO.

The UART number is the command Nicla requests from the UNO. `0` requests stop,
`1` left, `2` right, `3` forward, `4` reverse, and `5` signals alignment for
collection. Physical movement and roller state are controlled by the UNO. The
dashboard listens on localhost and exposes read-only telemetry.

The monitor reads the `NVD1` stream from the team's [v3 board program](https://github.com/SuyongHuh1/nicla-tool/blob/feat/edge-mode-ready/board_versions/v3/main.py).
See the [two v3 bench recordings](../../docs/v3-live-demo/README.md) for examples
of the detection overlay and command transitions.

## Local preview

For Rollie Paw's iPhone live view and actual vehicle status, see the
[UNO integration instructions](../../vehicle/rollie_paw_uno/README.md).

```powershell
python -m http.server 4173 --directory dist
```

Then open `http://127.0.0.1:4173` and use a landscape viewport close to
874 x 402 CSS pixels.

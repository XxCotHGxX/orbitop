# Orbitop

A live, slightly abstract system monitor that lives on your desktop: a **KDE Plasma 6 wallpaper**
that shows every CPU thread, your GPU, memory, storage, network and the busiest apps, updating
twice a second. It's also a plain web page at <http://127.0.0.1:47820/>, so any browser can show it.

![Orbitop on a 1080p screen](docs/screenshot.png)

## What's on screen

| Module | What it shows |
| --- | --- |
| **Processor** | A radar of every hardware thread. The outer bars show live load per thread, with slowly falling peak markers. The inner ring is each thread's last 60 s, oldest at the centre. The rim is per-core temperature. Threads are grouped the way the silicon is: SMT siblings touch, Intel P-cores sit on the left and E-cores on the right in their clusters of four, and AMD cores are grouped by CCD. The corners show clock speed, temperature with the hottest core, package power (or context switches when power isn't readable) and load average. |
| **Memory** | 128 cells make up all of RAM. They're coloured by the apps holding it (private memory), then reclaimable cache (amber), then free. Swap and zram (with its compression ratio) sit underneath. |
| **Graphics** | Rings for load, VRAM and board power (as a share of the power limit). Below them sit the readings the card has (temperature, hotspot, clocks, fan, power state, video engines), a 3-minute load and power trace, and VRAM split by app. |
| **Storage** | Each drive's capacity, temperature, and a 3-minute read (green, up) / write (white, down) trace. |
| **Network** | Download (blue, up) and upload (white, down) over 3 minutes, plus every active interface with its address and link speed or Wi-Fi signal. |
| **Processes** | The busiest apps, with processes grouped by name. CPU is shown as a share of the whole machine. |
| **Header** | Temperatures for the CPU, GPU, each drive, RAM, LAN and Wi-Fi, plus CPU and GPU power, the clock and uptime. |

The background is a slow nebula that brightens behind each module as that part of the machine gets
busy. An app keeps the same colour in the memory grid, the VRAM strip and the process list.

<img src="docs/screenshot-portrait.png" alt="Orbitop on a portrait screen" width="300" align="right">

## Works with your hardware

**Graphics cards.** Orbitop reads each GPU through its own driver, and leaves out whatever a card
doesn't report instead of showing a row of dashes.

- **NVIDIA**, on the proprietary or the open kernel modules, current and legacy, through the
  driver's own NVML library. Older cards on the open-source **nouveau** driver show temperature,
  fan and (where the card reports it) power.
- **AMD**: Radeons on **amdgpu** (GCN and newer, APUs included) show load, VRAM and VRAM per app,
  power, clocks, temperatures (edge, hotspot, memory) and fan, as far as each card reports them.
  Older cards on the **radeon** driver show temperature and fan.
- **Intel**: integrated graphics and Arc cards, on **i915** or the newer **xe** driver, show load,
  clock and power (Arc cards; integrated graphics where RAPL is readable, see below).
- **Laptops** with a switchable GPU: while the discrete GPU is asleep, Orbitop shows it as asleep
  and doesn't poll it, so it can stay asleep.
- Other GPUs (Arm SoCs and so on) get whatever the kernel reports for them.

With more than one GPU, the Graphics panel shows the biggest one; you can pick another in the
wallpaper settings.

**Processors**: Intel hybrid (P- and E-cores), AMD (temperatures per CCD), and anything from 2
to hundreds of threads.

**Screens**: 16:9, 16:10, ultrawide, 4K and HiDPI, and portrait monitors, which get their own
stacked layout.

## Install

You need **KDE Plasma 6**, **Python 3.9+**, the **Qt WebEngine** QML module and **plasma5support**
(it ships with Plasma). There's nothing to `pip install`. The Qt WebEngine package is:

| Distro | Package |
| --- | --- |
| Arch, Manjaro, CachyOS, EndeavourOS | `qt6-webengine` |
| Debian, Ubuntu, Kubuntu, KDE neon | `qml6-module-qtwebengine` |
| Fedora | `qt6-qtwebengine` |
| openSUSE | `qt6-webengine-imports` |

Then pick one way to install:

- **From Plasma**: right-click the desktop, open *Configure Desktop and Wallpaper…*, click
  *Get New Plugins…*, search for **Orbitop**, then choose it as the wallpaper type.
- **Arch**: the AUR package isn't up yet. Until it is, build the same package from this repository
  (needs `base-devel`), then choose Orbitop as the wallpaper type:

  ```bash
  git clone https://github.com/XxCotHGxX/orbitop
  cd orbitop/packaging/aur && makepkg -si
  ```

- **From this repository**:

  ```bash
  ./install.sh             # installs the wallpaper and puts it on your top-most screen
  ./install.sh --screen 1  # ...or on Plasma screen 1
  ./install.sh --no-apply  # just install; choose it yourself in the wallpaper settings
  ./install.sh --service   # also keep the dashboard running for browsers (a systemd user service)
  ./uninstall.sh           # puts back the wallpaper you had before and removes everything
  ```

The wallpaper starts its telemetry server by itself, so there's no service to set up. The server
stops on its own about a minute and a half after the last screen stops showing it.

## Settings

Right-click the desktop, choose *Configure Desktop and Wallpaper…*, and pick *Orbitop*:

- **Graphics card**: which GPU the Graphics panel shows.
- **Screenshots**: hide the host name and IP addresses. In a browser, press **P** to toggle it.
- **Top / bottom margin**: room for panels. The installer measures yours.
- **Frame rate cap**: repaints per second (default 30). The graphs and the background update at a
  fraction of it, so lowering it saves power without making it choppy.

In a browser, the same settings are URL parameters:
`http://127.0.0.1:47820/?gpu=1&private=1&fps=30&top=0&bottom=0`.

### CPU power

Package power comes from RAPL energy counters. Most distros let only root read them (since
CVE-2020-8694), so the Power corner shows context switches instead. If you're fine making the
counters readable for every local user, add a udev rule and reboot:

```bash
echo 'SUBSYSTEM=="powercap", KERNEL=="intel-rapl:*", RUN+="/bin/chmod 0444 /sys$devpath/energy_uj"' \
  | sudo tee /etc/udev/rules.d/70-rapl-readable.rules
```

This also gives Intel integrated graphics its power reading. Delete the file to undo it.

## Privacy and security

The server listens on `127.0.0.1` only, refuses requests whose `Host` isn't localhost (a
DNS-rebinding guard), never sends permission for other sites to read its data, and accepts no
commands. Nothing leaves your computer. Process names and addresses are visible on screen, so use
the screenshot setting before sharing a picture.

## Cost

The server uses about 2% of one core. Showing the dashboard at 30 repaints per second costs roughly
a quarter of one core per screen, inside Plasma and its compositor. Lower the frame rate to reduce
that proportionally.

## How it works

```
server/orbitop.py       reads /proc and /sys (and NVIDIA's NVML) every 0.5 s, processes every 2 s;
                        streams JSON over Server-Sent Events and serves web/. Standard library only.
web/                    the dashboard: plain JavaScript, 2D canvas and one WebGL shader, no build step
wallpaper/              the Plasma 6 wallpaper (QML + Qt WebEngine); starts the server when needed
build.sh                assembles the self-contained wallpaper package (dist/orbitop-<version>.tar.gz)
packaging/              AUR PKGBUILD and the optional systemd user service
tests/                  hardware-reader tests against fake sysfs trees for GPUs this machine lacks
tools/fake_hardware.py  runs the server with made-up hardware (AMD desktop, Intel laptop, legacy
                        cards, a VM, a 128-thread workstation, a sleeping laptop GPU)
```

## Development

```bash
python3 server/orbitop.py --port 47821            # run the server; open http://127.0.0.1:47821/
python3 server/orbitop.py --dump                  # print one sample as JSON
python3 -m unittest discover -s tests             # tests
python3 tools/fake_hardware.py amd-desktop        # pretend to be another machine, on port 47822
./build.sh                                        # build the KDE Store package into dist/
```

Edits under `web/` show up by themselves: the server fingerprints those files and the page reloads
when they change. To update an installed wallpaper, re-run `./install.sh`. The running server
notices its files changed and restarts.

## Troubleshooting

- **The wallpaper says "waiting for telemetry"**: the server's log is in
  `$XDG_RUNTIME_DIR/orbitop-47820.log`. Running `python3 server/orbitop.py` in a terminal shows
  errors directly.
- **It names a missing package**: install it, then log out and back in.
- **A page you can't see**: <http://127.0.0.1:47820/api/clients> lists every connected dashboard
  with its frame rate, WebGL renderer and any JavaScript errors.
- **The Graphics panel says no GPU was found**: [open an issue](https://github.com/XxCotHGxX/orbitop/issues)
  with the output of `ls -l /sys/class/drm/*/device/driver`.

## License

MIT, © 2026 Plethora Solutions LLC. The bundled fonts are subsets of Adwaita Sans and JetBrains
Mono, under the SIL Open Font License (see `web/fonts/`).

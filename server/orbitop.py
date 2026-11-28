#!/usr/bin/env python3
"""Orbitop telemetry server.

Samples CPU, GPU, memory, network, storage, sensors and processes straight from /proc and /sys
(plus the NVIDIA driver's own NVML library when it is installed) and streams them to the Orbitop
dashboard as Server-Sent Events. It also serves the dashboard's files, so the dashboard is just
http://127.0.0.1:47820/. Standard library only: there is nothing to pip install.

It binds to localhost only and refuses requests whose Host header is not a localhost name (a
DNS-rebinding guard), because process names and IP addresses are private.

    orbitop.py [--port 47820] [--interval 0.5]
    orbitop.py --managed     # started by the wallpaper: exits when unused or after an upgrade
    orbitop.py --dump        # print one sample as JSON and exit
"""

from __future__ import annotations

import argparse
import collections
import ctypes
import fcntl
import glob
import hashlib
import json
import os
import platform
import re
import signal
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DEFAULT_PORT = 47820
HISTORY_SECONDS = 180
CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")


# ----------------------------------------------------------------------------- helpers

def log(*args):
    print("[orbitop]", *args, file=sys.stderr, flush=True)


def read(path, default=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except (OSError, TypeError, ValueError):
        return default


def read_int(path, default=None):
    try:
        return int(read(path))
    except (TypeError, ValueError):
        return default


def first_existing(*paths):
    return next((p for p in paths if p and os.path.exists(p)), None)


def safe(fn, default=None):
    """Telemetry must never take the sampling loop down."""
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return default


def r1(value):
    return None if value is None else round(value, 1)


def natural(path):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", path)]


def parse_cpulist(text):
    cpus = set()
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                lo, hi = part.split("-", 1)
                cpus.update(range(int(lo), int(hi) + 1))
            else:
                cpus.add(int(part))
        except ValueError:
            continue
    return cpus


def hwmon_dirs(root="/sys"):
    return sorted(glob.glob(f"{root}/class/hwmon/hwmon*"), key=natural)


def parse_size(text):
    """'1234', '12 KiB', '3 MiB' (DRM fdinfo memory values) -> bytes."""
    parts = (text or "").split()
    if not parts:
        return None
    try:
        value = int(parts[0])
    except ValueError:
        return None
    unit = parts[1] if len(parts) > 1 else ""
    return value * {"KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}.get(unit, 1)


class Rate:
    """Turns monotonically increasing counters into per-second rates."""

    def __init__(self):
        self.prev = {}

    def __call__(self, key, value, now):
        prev = self.prev.get(key)
        self.prev[key] = (value, now)
        if value is None or prev is None or prev[0] is None or now <= prev[1] or value < prev[0]:
            return 0.0
        return (value - prev[0]) / (now - prev[1])


class Energy:
    """Average power in watts from a cumulative energy counter in microjoules (RAPL, hwmon)."""

    def __init__(self, path, wrap=None):
        self.path = path
        self.wrap = wrap
        self.prev = None

    def __call__(self, now):
        value = read_int(self.path)
        if value is None:
            return None
        prev, self.prev = self.prev, (value, now)
        if prev is None or now <= prev[1]:
            return None
        delta = value - prev[0]
        if delta < 0:
            if not self.wrap:
                return None
            delta += self.wrap
        return delta / 1e6 / (now - prev[1])


class Busy:
    """Busy percent from an idle-residency counter in milliseconds (Intel RC6 / GT idle)."""

    def __init__(self, path):
        self.path = path
        self.prev = None

    def __call__(self, now):
        value = read_int(self.path) if self.path else None
        if value is None:
            return None
        prev, self.prev = self.prev, (value, now)
        if prev is None or now <= prev[1] or value < prev[0]:
            return None
        idle = (value - prev[0]) / 1000 / (now - prev[1])
        return round(max(0.0, min(100.0, 100 * (1 - idle))))


# ----------------------------------------------------------------------------- CPU

class CPU:
    FIELDS = 8  # user nice system idle iowait irq softirq steal
    SENSORS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal", "soc_thermal")
    ZONES = ("x86_pkg_temp", "cpu-thermal", "cpu_thermal", "soc_thermal", "cpu0-thermal")

    def __init__(self, root="/sys"):
        base = f"{root}/devices/system/cpu"
        ids = sorted(int(m.group(1)) for d in os.listdir(base) if (m := re.fullmatch(r"cpu(\d+)", d)))
        online = parse_cpulist(read(f"{base}/online"))
        if online:
            ids = [i for i in ids if i in online]
        p_cpus = parse_cpulist(read(f"{root}/devices/cpu_core/cpus"))  # Intel hybrid: performance cores
        e_cpus = parse_cpulist(read(f"{root}/devices/cpu_atom/cpus"))  # Intel hybrid: efficiency cores
        hybrid = bool(p_cpus and e_cpus)
        packages = {read_int(f"{base}/cpu{i}/topology/physical_package_id", 0) for i in ids}
        self.ids = ids
        self.threads = []
        self.raw_core = {}
        for i in ids:
            topo = f"{base}/cpu{i}/topology"
            package = read_int(f"{topo}/physical_package_id", 0) or 0
            core = read_int(f"{topo}/core_id", i)
            # Group threads by the silicon they share: Intel hybrid E-cores by their L2 cluster,
            # everything else by last-level cache (an AMD CCX/CCD, or the whole chip).
            if hybrid:
                cluster = read_int(f"{topo}/cluster_id", core)
            else:
                cluster = read_int(f"{base}/cpu{i}/cache/index3/id", package)
            self.raw_core[i] = (package, core)
            self.threads.append({
                "id": i,
                "core": core + package * 100000 if len(packages) > 1 else core,
                "cluster": cluster if cluster is not None else 0,
                "package": package,
                "type": "P" if i in p_cpus else "E" if i in e_cpus else "C",
                "maxMHz": round((read_int(f"{base}/cpu{i}/cpufreq/cpuinfo_max_freq", 0) or 0) / 1000),
            })
        self.freq_paths = [f"{base}/cpu{i}/cpufreq/scaling_cur_freq" for i in ids]
        self.model = self._model(root)
        self.rate = Rate()
        self.prev = self._read_stat()
        self._init_temps(root)
        self._init_rapl(root)

    @staticmethod
    def _model(root):
        text = read("/proc/cpuinfo") or ""
        for key in ("model name", "Model Name", "cpu model", "uarch", "Hardware", "Model"):
            m = re.search(rf"^{key}\s*:\s*(.+)$", text, re.M)
            if m:
                name = m.group(1)
                name = re.sub(r"\((?:R|TM)\)", "", name, flags=re.I)
                name = re.sub(r"\bCPU\b\s*@.*$", "", name)
                name = re.sub(r"\b\d+-Core (?:Processor|CPU)\b", "", name)
                name = re.sub(r"\s+(?:Processor|CPU)$", "", name.strip())
                return " ".join(name.split())
        board = (read(f"{root}/firmware/devicetree/base/model") or "").strip("\x00")
        return board or platform.processor() or platform.machine() or "CPU"

    @staticmethod
    def _read_stat():
        per, misc = {}, {}
        with open("/proc/stat") as f:
            for line in f:
                if line.startswith("cpu"):
                    parts = line.split()
                    key = -1 if parts[0] == "cpu" else int(parts[0][3:])
                    per[key] = [int(x) for x in parts[1:1 + CPU.FIELDS]]
                else:
                    name, _, rest = line.partition(" ")
                    if name in ("ctxt", "procs_running", "procs_blocked"):
                        misc[name] = int(rest.split()[0])
        return per, misc

    def _init_temps(self, root):
        self.pkg_temp_path = None
        self.core_temp_paths = {}  # (package, core_id) -> path (Intel coretemp)
        ccds = []                  # [(n, path)] (AMD k10temp Tccd1..n)
        for hw in hwmon_dirs(root):
            if read(f"{hw}/name") not in self.SENSORS:
                continue
            package = 0
            labels = []
            for label_path in sorted(glob.glob(f"{hw}/temp*_label"), key=natural):
                labels.append((read(label_path) or "", label_path[: -len("_label")] + "_input"))
            for label, path in labels:
                if m := re.fullmatch(r"Package id (\d+)", label):
                    package = int(m.group(1))
            for label, path in labels:
                if label.startswith("Package id") or label in ("Tctl", "Tdie"):
                    if self.pkg_temp_path is None or label == "Tdie":
                        self.pkg_temp_path = path
                elif m := re.fullmatch(r"Core (\d+)", label):
                    self.core_temp_paths[(package, int(m.group(1)))] = path
                elif m := re.fullmatch(r"Tccd(\d+)", label):
                    ccds.append((int(m.group(1)), path))
            if self.pkg_temp_path is None and read_int(f"{hw}/temp1_input") is not None:
                self.pkg_temp_path = f"{hw}/temp1_input"
        if self.pkg_temp_path is None:
            for zone in sorted(glob.glob(f"{root}/class/thermal/thermal_zone*"), key=natural):
                if read(f"{zone}/type") in self.ZONES and read_int(f"{zone}/temp") is not None:
                    self.pkg_temp_path = f"{zone}/temp"
                    break
        # AMD reports one temperature per CCD: give each thread the CCD of the L3 cache it uses.
        self.thread_paths = {}
        for t in self.threads:
            path = self.core_temp_paths.get(self.raw_core[t["id"]])
            if path:
                self.thread_paths[t["id"]] = path
        self.temp_detail = "core" if self.thread_paths else None
        if ccds and not self.thread_paths:
            ccds.sort()
            l3s = sorted({t["cluster"] for t in self.threads})
            for t in self.threads:
                k = min(len(ccds) - 1, l3s.index(t["cluster"]) * len(ccds) // max(1, len(l3s)))
                self.thread_paths[t["id"]] = ccds[k][1]
            self.temp_detail = "ccd"
        if self.temp_detail is None and self.pkg_temp_path:
            self.temp_detail = "package"

    def _init_rapl(self, root):
        """Package power from RAPL energy counters. Most distros let only root read them."""
        self.rapl = []
        for zone in sorted(glob.glob(f"{root}/class/powercap/intel-rapl:*"), key=natural):
            if zone.count(":") != 1 or not (read(f"{zone}/name") or "").startswith("package"):
                continue
            if read_int(f"{zone}/energy_uj") is None:
                continue
            self.rapl.append(Energy(f"{zone}/energy_uj", read_int(f"{zone}/max_energy_range_uj", 2 ** 32)))

    def power(self, now):
        if not self.rapl:
            return None
        values = [meter(now) for meter in self.rapl]
        return None if any(v is None for v in values) else sum(values)

    def temps(self):
        pkg = read_int(self.pkg_temp_path) if self.pkg_temp_path else None
        cache = {}
        per_thread = []
        for t in self.threads:
            path = self.thread_paths.get(t["id"])
            if path is None:
                per_thread.append(None)
                continue
            if path not in cache:
                cache[path] = read_int(path)
            v = cache[path]
            per_thread.append(round(v / 1000, 1) if v is not None else None)
        return (round(pkg / 1000, 1) if pkg is not None else None), per_thread

    def sample(self, now):
        cur, misc = self._read_stat()
        prev, _ = self.prev
        self.prev = (cur, misc)

        def split(key):
            a, b = prev.get(key), cur.get(key)
            if a is None or b is None:
                return 0.0, 0.0, 0.0, 0.0
            d = [max(0, y - x) for x, y in zip(a, b)]
            total = sum(d)
            if total <= 0:
                return 0.0, 0.0, 0.0, 0.0
            idle = d[3] + d[4]
            return ((total - idle) / total * 100, (d[0] + d[1]) / total * 100,
                    (d[2] + d[5] + d[6] + d[7]) / total * 100, d[4] / total * 100)

        usage, user, system, iowait = split(-1)
        freqs = []
        for path in self.freq_paths:
            v = read_int(path)
            freqs.append(round(v / 1000) if v else None)
        pkg, per_thread = self.temps()
        return {
            "usage": round(usage, 1),
            "user": round(user, 1),
            "system": round(system, 1),
            "iowait": round(iowait, 1),
            "threads": [round(split(i)[0], 1) for i in self.ids],
            "mhz": freqs,
            "temp": pkg,
            "threadTemps": per_thread,
            "power": r1(self.power(now)),
            "load": [round(x, 2) for x in os.getloadavg()],
            "ctxt": round(self.rate("ctxt", misc.get("ctxt"), now)),
            "running": misc.get("procs_running"),
            "blocked": misc.get("procs_blocked"),
        }


# ----------------------------------------------------------------------------- memory

def memory():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            key, _, value = line.partition(":")
            parts = value.split()
            if parts:
                info[key] = int(parts[0]) * (1024 if len(parts) > 1 else 1)
    total = info.get("MemTotal", 0)
    available = info.get("MemAvailable", info.get("MemFree", 0))
    free = info.get("MemFree", 0)
    used = max(0, total - available)
    swap_total = info.get("SwapTotal", 0)
    return {
        "total": total,
        "used": used,
        "free": free,
        "available": available,
        "cache": max(0, total - used - free),  # reclaimable page cache etc., so used+cache+free == total
        "shared": info.get("Shmem", 0),
        "dirty": info.get("Dirty", 0),
        "swapTotal": swap_total,
        "swapUsed": max(0, swap_total - info.get("SwapFree", 0)),
    }


def zram():
    devices = []
    for dev in sorted(glob.glob("/sys/block/zram*"), key=natural):
        mm = (read(f"{dev}/mm_stat") or "").split()
        if len(mm) < 3:
            continue
        algo = re.search(r"\[([^\]]+)\]", read(f"{dev}/comp_algorithm") or "")
        devices.append({
            "name": os.path.basename(dev),
            "size": read_int(f"{dev}/disksize", 0),
            "orig": int(mm[0]),
            "compressed": int(mm[1]),
            "used": int(mm[2]),
            "algo": algo.group(1) if algo else None,
        })
    return devices


def pressure():
    out = {}
    for kind in ("cpu", "memory", "io"):
        m = re.search(r"some avg10=([\d.]+)", read(f"/proc/pressure/{kind}") or "")
        out[kind] = float(m.group(1)) if m else None
    return out


def boot_time():
    m = re.search(r"^btime (\d+)", read("/proc/stat") or "", re.M)
    return int(m.group(1)) if m else time.time() - time.monotonic()


# ----------------------------------------------------------------------------- sensors

class Sensors:
    """Temperatures that do not belong to CPU, GPU or a specific disk."""

    KINDS = (("spd5118", "DIMM"), ("jc42", "DIMM"), ("iwlwifi", "Wi-Fi"), ("mt79", "Wi-Fi"), ("mt76", "Wi-Fi"),
             ("ath1", "Wi-Fi"), ("rtw", "Wi-Fi"), ("r8169", "LAN"), ("igc", "LAN"), ("e1000e", "LAN"),
             ("atlantic", "LAN"), ("ixgbe", "LAN"))

    def __init__(self):
        self.items = []
        for hw in hwmon_dirs():
            name = read(f"{hw}/name") or ""
            kind = next((label for prefix, label in self.KINDS if name.startswith(prefix)), None)
            path = f"{hw}/temp1_input"
            if kind and read_int(path) is not None:
                self.items.append({"kind": kind, "path": path, "chip": name})
        totals = collections.Counter(it["kind"] for it in self.items)
        seen = collections.Counter()
        for it in self.items:
            seen[it["kind"]] += 1
            it["label"] = f'{it["kind"]} {seen[it["kind"]]}' if totals[it["kind"]] > 1 else it["kind"]

    @property
    def has_ddr5(self):
        return any(it["chip"] == "spd5118" for it in self.items)

    def sample(self):
        out = []
        for it in self.items:
            v = read_int(it["path"])
            out.append({"label": it["label"], "kind": it["kind"], "temp": r1(v / 1000) if v is not None else None})
        return out


# ----------------------------------------------------------------------------- GPU: NVIDIA (NVML)

class NVML:
    """Just enough of the NVIDIA driver's NVML library, through ctypes. Every entry point is
    looked up by name, so current and legacy drivers both work: a call that a driver (or card)
    lacks simply reports nothing."""

    SUCCESS = 0
    INSUFFICIENT_SIZE = 7
    NOT_AVAILABLE = 0xFFFFFFFFFFFFFFFF

    class Memory(ctypes.Structure):
        _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]

    class Utilization(ctypes.Structure):
        _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

    class ProcV1(ctypes.Structure):  # nvmlProcessInfo_v1_t: the un-suffixed calls of every driver
        _fields_ = [("pid", ctypes.c_uint), ("usedGpuMemory", ctypes.c_ulonglong)]

    class ProcV2(ctypes.Structure):  # nvmlProcessInfo_v2_t: the _v2 and _v3 calls (R470+)
        _fields_ = [("pid", ctypes.c_uint), ("usedGpuMemory", ctypes.c_ulonglong),
                    ("gpuInstanceId", ctypes.c_uint), ("computeInstanceId", ctypes.c_uint)]

    class Pci(ctypes.Structure):  # big enough for every nvmlPciInfo_t; domain/bus/device never moved
        _fields_ = [("busId", ctypes.c_char * 16), ("domain", ctypes.c_uint), ("bus", ctypes.c_uint),
                    ("device", ctypes.c_uint), ("rest", ctypes.c_char * 64)]

    class TemperatureV1(ctypes.Structure):  # nvmlTemperature_v1_t, for drivers that drop the old call
        _fields_ = [("version", ctypes.c_uint), ("sensorType", ctypes.c_int), ("temperature", ctypes.c_int)]

    def __init__(self):
        self.lib = None
        for name in ("libnvidia-ml.so.1", "libnvidia-ml.so"):
            try:
                self.lib = ctypes.CDLL(name)
                break
            except OSError:
                continue
        if self.lib is None:
            raise OSError("libnvidia-ml.so.1 not found (it ships with the NVIDIA driver)")
        self.fns = {}
        rc = self.call(("nvmlInit_v2", "nvmlInit"))
        if rc != self.SUCCESS:
            raise OSError(f"nvmlInit failed (NVML error {rc})")

    def fn(self, names):
        names = names if isinstance(names, tuple) else (names,)
        if names not in self.fns:
            found = None
            for n in names:
                found = getattr(self.lib, n, None)
                if found is not None:
                    found.restype = ctypes.c_int
                    break
            self.fns[names] = found
        return self.fns[names]

    def call(self, names, *args):
        f = self.fn(names)
        if f is None:
            return -1
        try:
            return f(*args)
        except Exception:  # noqa: BLE001
            return -1

    def uint(self, names, *args):
        v = ctypes.c_uint()
        return v.value if self.call(names, *args, ctypes.byref(v)) == self.SUCCESS else None

    def count(self):
        return self.uint(("nvmlDeviceGetCount_v2", "nvmlDeviceGetCount")) or 0

    def handle(self, index):
        h = ctypes.c_void_p()
        rc = self.call(("nvmlDeviceGetHandleByIndex_v2", "nvmlDeviceGetHandleByIndex"), ctypes.c_uint(index), ctypes.byref(h))
        return h if rc == self.SUCCESS else None

    def name(self, h):
        buf = ctypes.create_string_buffer(96)
        if self.call("nvmlDeviceGetName", h, buf, ctypes.c_uint(len(buf))) != self.SUCCESS:
            return None
        return buf.value.decode(errors="replace")

    def pci(self, h):
        p = self.Pci()
        if self.call(("nvmlDeviceGetPciInfo_v3", "nvmlDeviceGetPciInfo_v2", "nvmlDeviceGetPciInfo"), h, ctypes.byref(p)):
            return None
        return f"{p.domain & 0xFFFF:04x}:{p.bus:02x}:{p.device:02x}.0"

    def memory(self, h):
        m = self.Memory()
        return m if self.call("nvmlDeviceGetMemoryInfo", h, ctypes.byref(m)) == self.SUCCESS else None

    def utilization(self, h):
        u = self.Utilization()
        return u if self.call("nvmlDeviceGetUtilizationRates", h, ctypes.byref(u)) == self.SUCCESS else None

    def temperature(self, h):
        v = self.uint("nvmlDeviceGetTemperature", h, ctypes.c_int(0))  # NVML_TEMPERATURE_GPU
        if v is None:
            t = self.TemperatureV1(version=ctypes.sizeof(self.TemperatureV1) | (1 << 24), sensorType=0)
            if self.call("nvmlDeviceGetTemperatureV", h, ctypes.byref(t)) == self.SUCCESS:
                v = t.temperature
        return v

    def codec(self, h, name):
        util, period = ctypes.c_uint(), ctypes.c_uint()
        return util.value if self.call(name, h, ctypes.byref(util), ctypes.byref(period)) == self.SUCCESS else None

    def pstate(self, h):
        v = ctypes.c_int()
        if self.call("nvmlDeviceGetPerformanceState", h, ctypes.byref(v)) != self.SUCCESS:
            return None
        return v.value if 0 <= v.value <= 15 else None

    def processes(self, h):
        """{pid: bytes of VRAM} over compute and graphics contexts."""
        out = {}
        for base in ("nvmlDeviceGetComputeRunningProcesses", "nvmlDeviceGetGraphicsRunningProcesses"):
            for suffix, layout in (("_v3", self.ProcV2), ("_v2", self.ProcV2), ("", self.ProcV1)):
                f = self.fn(base + suffix)
                if f is None:
                    continue
                count = ctypes.c_uint(0)
                rc = self.call(base + suffix, h, ctypes.byref(count), None)
                if rc == self.INSUFFICIENT_SIZE:
                    count = ctypes.c_uint(count.value * 2 + 8)
                    procs = (layout * count.value)()
                    if self.call(base + suffix, h, ctypes.byref(count), procs) == self.SUCCESS:
                        for p in procs[: count.value]:
                            used = 0 if p.usedGpuMemory == self.NOT_AVAILABLE else p.usedGpuMemory
                            out[p.pid] = max(out.get(p.pid, 0), used)
                break  # the newest call this driver has answered; don't ask the older ones too
        return out


class NvidiaGPU:
    """An NVIDIA card through NVML (proprietary and open kernel modules, current and legacy)."""

    def __init__(self, nvml, handle, sys_root="/sys"):
        self.nv = nvml
        self.h = handle
        self.pci = nvml.pci(handle)
        self.pm = f"{sys_root}/bus/pci/devices/{self.pci}/power/runtime_status" if self.pci else None
        self.info = {
            "vendor": "nvidia",
            "driver": "nvidia",
            "name": re.sub(r"^NVIDIA\s+", "", nvml.name(handle) or "NVIDIA GPU"),
            "pci": self.pci,
            "integrated": False,
            "vramTotal": None,
            "powerLimit": None,
            "clockMax": None,
        }
        self.static_done = False
        if not self.asleep():
            self._load_static()

    def _load_static(self):
        nv, h = self.nv, self.h
        self.static_done = True
        mem = nv.memory(h)
        limit = nv.uint(("nvmlDeviceGetEnforcedPowerLimit", "nvmlDeviceGetPowerManagementLimit"), h)
        self.info.update({
            "vramTotal": mem.total if mem else None,
            "powerLimit": r1(limit / 1000) if limit else None,
            "clockMax": nv.uint("nvmlDeviceGetMaxClockInfo", h, ctypes.c_int(0)),
        })

    def asleep(self):
        # A laptop's dGPU in runtime suspend: querying it would wake it up and drain the battery.
        return self.pm is not None and read(self.pm) == "suspended"

    def sample(self, now):
        if self.asleep():
            return {"asleep": True, "vramTotal": self.info["vramTotal"], "powerLimit": self.info["powerLimit"]}
        if not self.static_done:
            self._load_static()
        nv, h = self.nv, self.h
        util = nv.utilization(h)
        mem = nv.memory(h)
        power = nv.uint("nvmlDeviceGetPowerUsage", h)
        return {
            "util": util.gpu if util else None,
            "memUtil": util.memory if util else None,
            "vramUsed": mem.used if mem else None,
            "vramTotal": mem.total if mem else self.info["vramTotal"],
            "temp": nv.temperature(h),
            "power": r1(power / 1000) if power is not None else None,
            "powerLimit": self.info["powerLimit"],
            "clock": nv.uint("nvmlDeviceGetClockInfo", h, ctypes.c_int(0)),   # graphics
            "memClock": nv.uint("nvmlDeviceGetClockInfo", h, ctypes.c_int(2)),  # memory
            "fan": nv.uint("nvmlDeviceGetFanSpeed", h),
            "enc": nv.codec(h, "nvmlDeviceGetEncoderUtilization"),
            "dec": nv.codec(h, "nvmlDeviceGetDecoderUtilization"),
            "pstate": nv.pstate(h),
        }

    def processes(self):
        return {} if self.asleep() else self.nv.processes(self.h)


# ----------------------------------------------------------------------------- GPU: DRM (AMD, Intel, others)

PCI_IDS = ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids", "/usr/share/pci.ids", "/usr/local/share/pci.ids")


def pci_name(vendor, device, subvendor=None, subdevice=None, paths=None):
    """Marketing name from the pci.ids database, e.g. 8086:a780 -> 'UHD Graphics 770'."""
    paths = paths or PCI_IDS
    vendor, device = (vendor or "").lower(), (device or "").lower()
    sub = f"{subvendor} {subdevice}".lower() if subvendor and subdevice else None
    for path in paths:
        try:
            f = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            in_vendor = False
            found = None
            for line in f:
                if not line.strip() or line.startswith("#"):
                    continue
                if not line.startswith("\t"):
                    if in_vendor or line.startswith("C "):
                        break
                    in_vendor = line[:4].lower() == vendor
                elif not in_vendor:
                    continue
                elif line.startswith("\t\t"):
                    if found is not None and sub and line[2:11].lower() == sub:
                        found = line[11:].strip()
                        break
                elif found is not None:
                    break
                elif line[1:5].lower() == device:
                    found = line[5:].strip()
            if found:
                m = re.findall(r"\[([^\]]+)\]", found)
                return m[-1] if m else found
    return None


def dpm_levels(text):
    """amdgpu pp_dpm_sclk / pp_dpm_mclk -> ([MHz, ...], current MHz or None)."""
    levels, current = [], None
    for m in re.finditer(r"^\s*\w+:\s*(\d+)\s*Mhz(\s*\*)?", text or "", re.M | re.I):
        mhz = int(m.group(1))
        levels.append(mhz)
        if m.group(2):
            current = mhz
    return levels, current


def mhz(hz):
    return None if hz is None else round(hz / 1e6)


class DrmGPU:
    """A GPU driven by an open kernel driver, read through sysfs, hwmon and DRM fdinfo. This base
    class covers what every driver shares (name, temperatures, fan, runtime power state); the
    subclasses add what their driver exposes."""

    VENDOR = {"amdgpu": "amd", "radeon": "amd", "nouveau": "nvidia", "nvidia": "nvidia", "i915": "intel", "xe": "intel"}
    VIDEO = {"video", "video-enhance", "vcs", "vecs", "enc", "enc_1", "dec", "dec_1", "jpeg", "vcn", "vpe"}
    COPY = {"copy", "dma", "bcs", "sdma"}
    memory_regions = ("vram", "local0", "local1", "vram0", "vram1")

    def __init__(self, card, driver, sys_root="/sys"):
        self.card = card
        self.driver = driver
        self.sys_root = sys_root
        self.dev = os.path.realpath(f"{card}/device")
        base = os.path.basename(self.dev)
        self.pci = base.lower() if re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", base) else None
        hw = sorted(glob.glob(f"{self.dev}/hwmon/hwmon*"), key=natural)
        self.hw = hw[0] if hw else None
        self.temp_paths = self._temp_paths()
        self.clients = {}
        vid = (read(f"{self.dev}/vendor") or "").replace("0x", "")
        did = (read(f"{self.dev}/device") or "").replace("0x", "")
        name = read(f"{self.dev}/product_name") or pci_name(
            vid, did, (read(f"{self.dev}/subsystem_vendor") or "").replace("0x", ""),
            (read(f"{self.dev}/subsystem_device") or "").replace("0x", ""))
        vendor = self.VENDOR.get(driver, "other")
        name = name or f"{driver} GPU"
        if vendor == "intel" and not name.lower().startswith("intel"):
            name = f"Intel {name}"
        if vendor == "amd" and not re.match(r"(?i)(amd|radeon|ati)\b", name):
            name = f"AMD {name}"
        self.integrated = vendor == "intel" and (self.pci or "").endswith(":00:02.0")
        self.info = {
            "vendor": vendor,
            "driver": driver,
            "name": name,
            "pci": self.pci,
            "integrated": self.integrated,
            "vramTotal": None,
            "powerLimit": None,
            "clockMax": None,
        }
        self.static_done = False
        if not self.asleep():
            self._load_static()

    def _load_static(self):
        self.static_done = True
        self.info.update({k: v for k, v in self.static().items() if v is not None})

    def _temp_paths(self):
        roles = {"edge": "temp", "gpu": "temp", "pkg": "temp", "junction": "hotspot", "hotspot": "hotspot",
                 "mem": "memTemp", "vram": "memTemp"}
        out = {}
        if not self.hw:
            return out
        for path in sorted(glob.glob(f"{self.hw}/temp*_input"), key=natural):
            label = (read(path[: -len("_input")] + "_label") or "").lower()
            role = roles.get(label) or ("temp" if not label and "temp" not in out else None)
            if role and role not in out:
                out[role] = path
        return out

    def static(self):
        return {}

    def asleep(self):
        # A laptop's discrete GPU in runtime suspend: reading it would wake it up and drain the battery.
        return read(f"{self.dev}/power/runtime_status") == "suspended"

    def read(self, now):
        return {}

    def sample(self, now):
        if self.asleep():
            return {"asleep": True, "vramTotal": self.info["vramTotal"], "powerLimit": self.info["powerLimit"]}
        if not self.static_done:
            self._load_static()
        out = {k: None for k in ("util", "memUtil", "vramUsed", "power", "clock", "memClock", "enc", "dec", "video")}
        out["vramTotal"] = self.info["vramTotal"]
        out["powerLimit"] = self.info["powerLimit"]
        for role, path in self.temp_paths.items():
            v = read_int(path)
            out[role] = round(v / 1000) if v is not None else None
        out["fan"], out["fanRpm"] = self.fan()
        out.update({k: v for k, v in self.read(now).items() if v is not None})
        self.merge_clients(out)
        return out

    def fan(self):
        if not self.hw:
            return None, None
        pwm = read_int(f"{self.hw}/pwm1")
        rpm = read_int(f"{self.hw}/fan1_input")
        pct = None
        if pwm is not None:
            pct = round(pwm / 255 * 100)
        elif rpm is not None and (top := read_int(f"{self.hw}/fan1_max")):
            pct = round(min(100.0, rpm / top * 100))
        return pct, rpm

    def merge_clients(self, out):
        """Fill gaps from per-process DRM fdinfo (refreshed every couple of seconds)."""
        busy = self.clients.get("busy") or {}
        if not busy:
            return
        main = [v for k, v in busy.items() if k not in self.VIDEO and k not in self.COPY]
        if out.get("util") is None and main:
            out["util"] = round(min(100.0, max(main)))
        pick = lambda keys: max((busy[k] for k in keys if k in busy), default=None)  # noqa: E731
        enc, dec, video = pick(("enc", "enc_1")), pick(("dec", "dec_1", "jpeg")), pick(("video", "vcs", "video-enhance", "vecs", "vcn"))
        if out.get("enc") is None and enc is not None:
            out["enc"] = round(enc)
        if out.get("dec") is None and dec is not None:
            out["dec"] = round(dec)
        if out.get("video") is None and video is not None:
            out["video"] = round(video)
        regions = self.clients.get("regions") or {}
        if out.get("vramUsed") is None and any(r in regions for r in self.memory_regions):
            out["vramUsed"] = sum(sum(regions[r].values()) for r in self.memory_regions if r in regions)

    def processes(self):
        """{pid: bytes} of GPU memory, from fdinfo. Integrated GPUs count system memory buffers."""
        regions = self.clients.get("regions") or {}
        names = [r for r in self.memory_regions if r in regions]
        if not names and (self.integrated or not self.info["vramTotal"]):
            names = [r for r in regions if r.startswith(("system", "gtt"))]
        out = collections.Counter()
        for r in names:
            out.update(regions[r])
        return dict(out)


class AmdGPU(DrmGPU):
    """amdgpu: every Radeon from GCN 1.0 (2012) to current RDNA, APUs included."""

    memory_regions = ("vram",)

    def static(self):
        cap = read_int(f"{self.hw}/power1_cap") if self.hw else None
        levels, _ = dpm_levels(read(f"{self.dev}/pp_dpm_sclk"))
        return {
            "vramTotal": read_int(f"{self.dev}/mem_info_vram_total"),
            "powerLimit": r1(cap / 1e6) if cap else None,
            "clockMax": max(levels) if levels else None,
        }

    def read(self, now):
        d, h = self.dev, self.hw
        power = None
        if h:
            avg, inp = read_int(f"{h}/power1_average"), read_int(f"{h}/power1_input")
            uw = inp if inp is not None and not avg else avg  # RDNA 3+ report power1_input instead
            power = r1(uw / 1e6) if uw is not None else None
        clock = mhz(read_int(f"{h}/freq1_input")) if h else None
        if clock is None:
            clock = dpm_levels(read(f"{d}/pp_dpm_sclk"))[1]
        mem_clock = mhz(read_int(f"{h}/freq2_input")) if h else None
        if mem_clock is None:
            mem_clock = dpm_levels(read(f"{d}/pp_dpm_mclk"))[1]
        return {
            "util": read_int(f"{d}/gpu_busy_percent"),
            "memUtil": read_int(f"{d}/mem_busy_percent"),
            "vramUsed": read_int(f"{d}/mem_info_vram_used"),
            "vramTotal": read_int(f"{d}/mem_info_vram_total"),
            "power": power,
            "clock": clock,
            "memClock": mem_clock,
        }


class NouveauGPU(DrmGPU):
    """nouveau, the open driver for older NVIDIA cards: temperature, fan and (on some) power."""

    def read(self, now):
        uw = read_int(f"{self.hw}/power1_input") if self.hw else None
        return {"power": r1(uw / 1e6) if uw is not None else None}


class IntelGPU(DrmGPU):
    """i915 (integrated graphics back to the 2000s, Arc A-series) and xe (Arc B-series, Lunar
    Lake and newer). Load is the share of time the GPU is awake (out of RC6 / GT idle), which
    counts every app and the compositor."""

    memory_regions = ("local0", "local1", "vram0", "vram1")
    busy = freq = energy = None

    def static(self):
        d, card = self.dev, self.card
        if self.driver == "xe":
            gt = f"{d}/tile0/gt0"
            self.busy = Busy(first_existing(f"{gt}/gtidle/idle_residency_ms"))
            self.freq = first_existing(f"{gt}/freq0/act_freq", f"{gt}/freq0/cur_freq")
            top = read_int(first_existing(f"{gt}/freq0/rp0_freq", f"{gt}/freq0/max_freq"))
            vram = read_int(first_existing(f"{d}/tile0/physical_vram_size_bytes", f"{d}/tile0/vram/physical_vram_size_bytes"))
        else:
            self.busy = Busy(first_existing(f"{card}/gt/gt0/rc6_residency_ms", f"{card}/power/rc6_residency_ms"))
            self.freq = first_existing(f"{card}/gt_act_freq_mhz", f"{card}/gt/gt0/rps_act_freq_mhz")
            top = read_int(first_existing(f"{card}/gt_RP0_freq_mhz", f"{card}/gt/gt0/rps_RP0_freq_mhz", f"{card}/gt_max_freq_mhz"))
            vram = None
        # Discrete cards have a hwmon energy counter; integrated graphics share the CPU's RAPL
        # "uncore" domain (readable only where RAPL is, see the README).
        self.energy = None
        energy = first_existing(f"{self.hw}/energy1_input", f"{self.hw}/energy2_input") if self.hw else None
        if energy:
            self.energy = Energy(energy)
        elif self.integrated:
            for zone in sorted(glob.glob(f"{self.sys_root}/class/powercap/intel-rapl:*:*"), key=natural):
                if read(f"{zone}/name") == "uncore" and read_int(f"{zone}/energy_uj") is not None:
                    self.energy = Energy(f"{zone}/energy_uj", read_int(f"{zone}/max_energy_range_uj", 2 ** 32))
                    break
        limit = read_int(first_existing(f"{self.hw}/power1_max", f"{self.hw}/power2_max")) if self.hw else None
        return {"vramTotal": vram, "powerLimit": r1(limit / 1e6) if limit else None, "clockMax": top}

    def read(self, now):
        return {
            "util": self.busy(now) if self.busy else None,
            "clock": read_int(self.freq) if self.freq else None,
            "power": r1(self.energy(now)) if self.energy else None,
        }


DRM_DRIVERS = {
    "amdgpu": AmdGPU, "radeon": DrmGPU, "nouveau": NouveauGPU, "i915": IntelGPU, "xe": IntelGPU,
    "nvidia": DrmGPU,  # only when NVML is missing: the name, nothing else
    # Arm and other SoC GPUs: load comes from DRM fdinfo
    "v3d": DrmGPU, "panfrost": DrmGPU, "panthor": DrmGPU, "lima": DrmGPU, "msm": DrmGPU,
    "etnaviv": DrmGPU, "asahi": DrmGPU, "powervr": DrmGPU,
}


class DrmClients:
    """Per-process GPU use from DRM fdinfo (/proc/<pid>/fdinfo), the kernel's standard report for
    AMD, Intel and most open drivers. Only processes you own can be read. File descriptor tables
    are rescanned for new processes, and for everyone every RESCAN scans."""

    RESCAN = 15

    def __init__(self, proc="/proc"):
        self.proc = proc
        self.fds = {}
        self.prev = {}
        self.n = 0

    def scan(self, now, pids):
        full = self.n % self.RESCAN == 0
        self.n += 1
        result = {}
        seen = set()
        current = {}
        for pid, start in pids.items():
            cached = self.fds.get(pid)
            if full or cached is None or cached[0] != start:
                cached = (start, self._drm_fds(pid))
            self.fds[pid] = cached
            for fd in cached[1]:
                kv = self._fdinfo(pid, fd)
                if not kv or "drm-client-id" not in kv:
                    continue
                key = (kv.get("drm-pdev") or kv.get("drm-driver"), kv["drm-client-id"])
                if key in seen:
                    continue
                seen.add(key)
                gpu = result.setdefault(key[0], {"busy": collections.defaultdict(float), "regions": {}, "mem": False})
                self._account(gpu, key, pid, kv, now, current)
        for pid in [p for p in self.fds if p not in pids]:
            del self.fds[pid]
        self.prev = current
        for gpu in result.values():
            gpu["busy"] = {k: min(100.0, v * 100) for k, v in gpu["busy"].items()}
        return result

    def _drm_fds(self, pid):
        base = f"{self.proc}/{pid}/fd"
        try:
            names = os.listdir(base)
        except OSError:
            return []
        out = []
        for fd in names:
            try:
                if os.readlink(f"{base}/{fd}").startswith("/dev/dri/"):
                    out.append(fd)
            except OSError:
                continue
        return out

    def _fdinfo(self, pid, fd):
        text = read(f"{self.proc}/{pid}/fdinfo/{fd}")
        if not text or "drm-driver" not in text:
            return None
        kv = {}
        for line in text.splitlines():
            k, _, v = line.partition(":")
            kv[k.strip()] = v.strip()
        return kv

    def _account(self, gpu, key, pid, kv, now, current):
        engines, capacity, cycles, totals, memory = {}, {}, {}, {}, {}
        for k, v in kv.items():
            if not k.startswith("drm-"):
                continue
            try:
                if k.startswith("drm-engine-capacity-"):
                    capacity[k[20:]] = int(v)
                elif k.startswith("drm-engine-"):
                    engines[k[11:]] = int(v.split()[0])
                elif k.startswith("drm-total-cycles-"):
                    totals[k[17:]] = int(v)
                elif k.startswith("drm-cycles-"):
                    cycles[k[11:]] = int(v)
                else:
                    for prefix, rank in (("drm-resident-", 0), ("drm-total-", 1), ("drm-memory-", 2)):
                        if k.startswith(prefix):
                            region = k[len(prefix):]
                            if region not in memory or rank < memory[region][0]:
                                memory[region] = (rank, parse_size(v))
            except ValueError:
                continue
        current[key] = (engines, cycles, totals, now)
        prev = self.prev.get(key)
        if prev:
            p_engines, p_cycles, p_totals, p_now = prev
            dt_ns = (now - p_now) * 1e9
            for cls, ns in engines.items():
                if cls in p_engines and dt_ns > 0 and ns >= p_engines[cls]:
                    gpu["busy"][cls] += (ns - p_engines[cls]) / dt_ns / max(1, capacity.get(cls, 1))
            for cls, c in cycles.items():
                total, p_total = totals.get(cls), p_totals.get(cls)
                if cls in p_cycles and total is not None and p_total is not None and total > p_total and c >= p_cycles[cls]:
                    gpu["busy"][cls] += (c - p_cycles[cls]) / (total - p_total) / max(1, capacity.get(cls, 1))
        for region, (_, size) in memory.items():
            if size:
                per_pid = gpu["regions"].setdefault(region, {})
                per_pid[pid] = per_pid.get(pid, 0) + size
                gpu["mem"] = True


class GPUs:
    """Every GPU in the machine, best first: discrete cards by VRAM, then integrated graphics."""

    def __init__(self, sys_root="/sys", proc_root="/proc", use_nvml=True):
        self.devices = []
        nvidia_pci = set()
        cards = [c for c in sorted(glob.glob(f"{sys_root}/class/drm/card*"), key=natural)
                 if re.fullmatch(r"card\d+", os.path.basename(c))]
        nvidia_cards = [c for c in cards if os.path.basename(os.path.realpath(f"{c}/device/driver")) == "nvidia"]
        if use_nvml and nvidia_cards:
            try:
                nvml = NVML()
                for i in range(nvml.count()):
                    h = nvml.handle(i)
                    if h is not None:
                        gpu = NvidiaGPU(nvml, h, sys_root)
                        self.devices.append(gpu)
                        nvidia_pci.add(gpu.pci)
            except OSError as exc:
                log("NVIDIA GPU found but NVML is unavailable:", exc)
        for card in cards:
            driver = os.path.basename(os.path.realpath(f"{card}/device/driver"))
            cls = DRM_DRIVERS.get(driver)
            if cls is None or (driver == "nvidia" and nvidia_pci):
                continue
            gpu = safe(lambda: cls(card, driver, sys_root))
            if gpu is not None and gpu.pci not in nvidia_pci:
                self.devices.append(gpu)
        self.devices.sort(key=lambda g: (g.info["integrated"], g.info["driver"] == "nvidia" and isinstance(g, DrmGPU),
                                         -(g.info["vramTotal"] or 0)))
        for i, gpu in enumerate(self.devices):
            gpu.info["index"] = i
        drm = [g for g in self.devices if isinstance(g, DrmGPU)]
        self.clients = DrmClients(proc_root) if drm else None

    def info(self):
        return [dict(g.info) for g in self.devices]

    def sample(self, now):
        return [safe(lambda: g.sample(now), {}) or {} for g in self.devices]

    def scan_clients(self, now, pids):
        if not self.clients:
            return
        stats = self.clients.scan(now, pids)
        for gpu in self.devices:
            if isinstance(gpu, DrmGPU):
                gpu.clients = stats.get(gpu.pci) or stats.get(gpu.driver) or {}

    def processes(self):
        return {g.info["index"]: safe(g.processes, {}) or {} for g in self.devices}


# ----------------------------------------------------------------------------- network

SIOCGIFCONF = 0x8912


def ipv4_addresses():
    """{interface: [address, ...]} for every IPv4 address, via SIOCGIFCONF."""
    out = collections.defaultdict(list)
    size = 40 if struct.calcsize("P") == 8 else 32  # sizeof(struct ifreq)
    buf = ctypes.create_string_buffer(size * 256)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        res = fcntl.ioctl(s.fileno(), SIOCGIFCONF, struct.pack("iP", len(buf), ctypes.addressof(buf)))
    length = struct.unpack("iP", res)[0]
    raw = buf.raw[:length]
    for i in range(0, length - size + 1, size):
        name = raw[i:i + 16].split(b"\0", 1)[0].decode(errors="replace").split(":")[0]
        out[name].append(socket.inet_ntoa(raw[i + 20:i + 24]))
    return out


def ipv6_addresses():
    """{interface: [address, ...]} for stable global IPv6 addresses."""
    out = collections.defaultdict(list)
    for line in (read("/proc/net/if_inet6") or "").splitlines():
        p = line.split()
        if len(p) >= 6 and p[3] == "00" and not int(p[4], 16) & 0x69:  # global; not temporary/tentative/deprecated
            out[p[5]].append(socket.inet_ntop(socket.AF_INET6, bytes.fromhex(p[0])))
    return out


class Network:
    SKIP = ("lo", "docker", "br-", "veth", "virbr", "vnet", "tap", "vmnet", "cni", "flannel",
            "kube", "podman", "lxc", "lxd", "dummy", "sit", "ip6tnl", "gre", "ifb")
    VPN = ("tailscale", "wg", "tun", "zt", "nordlynx", "proton", "mullvad", "tailnet", "ppp")

    def __init__(self):
        self.rate = Rate()
        self.ifaces = []
        self.scanned = 0.0
        self.scan()

    @staticmethod
    def kind(name):
        base = f"/sys/class/net/{name}"
        if os.path.exists(f"{base}/wireless") or os.path.exists(f"{base}/phy80211"):
            return "wifi"
        if name.startswith(Network.VPN) or read_int(f"{base}/type") in (65534, 512):
            return "vpn"
        if os.path.exists(f"{base}/device"):
            return "ethernet"
        if os.path.exists(f"{base}/bonding") or name.startswith(("bond", "team")):
            return "ethernet"
        return "virtual"

    def scan(self):
        found = []
        for name in sorted(os.listdir("/sys/class/net")):
            if name.startswith(self.SKIP):
                continue
            kind = self.kind(name)
            state = read(f"/sys/class/net/{name}/operstate") or "unknown"
            if kind == "virtual":
                continue
            if kind == "vpn" and state not in ("up", "unknown"):
                continue
            if kind in ("ethernet", "wifi") and state != "up":
                continue
            found.append({"name": name, "kind": kind})
        order = {"ethernet": 0, "wifi": 1, "vpn": 2}
        self.ifaces = sorted(found, key=lambda i: (order.get(i["kind"], 9), i["name"]))
        self.scanned = time.monotonic()

    @staticmethod
    def counters():
        out = {}
        for line in (read("/proc/net/dev") or "").splitlines()[2:]:
            name, _, rest = line.partition(":")
            parts = rest.split()
            if len(parts) >= 9:
                out[name.strip()] = (int(parts[0]), int(parts[8]))
        return out

    def sample(self, now):
        if now - self.scanned > 10:
            self.scan()
        counters = safe(self.counters, {}) or {}
        out, rx_total, tx_total = [], 0.0, 0.0
        for iface in self.ifaces:
            c = counters.get(iface["name"])
            rx = self.rate((iface["name"], "rx"), c[0] if c else None, now)
            tx = self.rate((iface["name"], "tx"), c[1] if c else None, now)
            out.append({"name": iface["name"], "kind": iface["kind"], "rx": round(rx), "tx": round(tx)})
            if iface["kind"] != "vpn":  # VPN traffic also crosses a physical link; don't count it twice
                rx_total += rx
                tx_total += tx
        return {"rx": round(rx_total), "tx": round(tx_total), "ifaces": out}

    def slow(self):
        v4 = safe(ipv4_addresses, {}) or {}
        v6 = safe(ipv6_addresses, {}) or {}
        wireless = {}
        for line in (read("/proc/net/wireless") or "").splitlines()[2:]:
            parts = line.split()
            if len(parts) >= 4:
                wireless[parts[0].rstrip(":")] = safe(lambda: float(parts[3].rstrip(".")))
        ifaces = []
        for iface in self.ifaces:
            name = iface["name"]
            speed = read_int(f"/sys/class/net/{name}/speed")
            ifaces.append({
                "name": name,
                "kind": iface["kind"],
                "speed": speed if speed and speed > 0 else None,
                "ipv4": v4.get(name, []),
                "ipv6": v6.get(name, [])[:1],
                "signal": wireless.get(name),
            })
        established = 0
        for path in ("/proc/net/tcp", "/proc/net/tcp6"):
            for line in (read(path) or "").splitlines()[1:]:
                parts = line.split()
                if len(parts) > 3 and parts[3] == "01":
                    established += 1
        return {"ifaces": ifaces, "tcp": established}


# ----------------------------------------------------------------------------- storage

def disk_of(devname):
    """Physical disk behind a block device (partition, or a dm/LUKS/LVM/RAID mapping)."""
    for _ in range(8):
        path = os.path.realpath(f"/sys/class/block/{devname}")
        if not os.path.exists(path):
            return None
        if os.path.exists(f"{path}/partition"):
            return os.path.basename(os.path.dirname(path))
        slaves = sorted(safe(lambda: os.listdir(f"{path}/slaves"), []) or [])
        if not slaves:
            return os.path.basename(path)
        devname = slaves[0]
    return None


def unescape_mount(text):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


class Disks:
    SKIP = ("loop", "ram", "zram", "dm-", "sr", "fd", "nbd", "md", "mtdblock", "zd")

    def __init__(self):
        self.rate = Rate()
        self.busy = Rate()
        self.disks = []
        hwmon_by_device = {}
        for hw in hwmon_dirs():
            if read_int(f"{hw}/temp1_input") is not None and os.path.exists(f"{hw}/device"):
                hwmon_by_device[os.path.realpath(f"{hw}/device")] = f"{hw}/temp1_input"
        for name in sorted(os.listdir("/sys/block"), key=natural):
            if name.startswith(self.SKIP) or re.fullmatch(r"mmcblk\d+(boot\d+|rpmb)", name):
                continue
            base = f"/sys/block/{name}"
            size = (read_int(f"{base}/size", 0) or 0) * 512
            if size <= 0:
                continue
            model = read(f"{base}/device/model") or read(f"{base}/device/name") or name
            self.disks.append({
                "name": name,
                "model": " ".join(model.split()),
                "size": size,
                "rotational": read(f"{base}/queue/rotational") == "1",
                "removable": read(f"{base}/removable") == "1",
                "tempPath": hwmon_by_device.get(os.path.realpath(f"{base}/device")),
            })

    def info(self):
        return [{k: v for k, v in d.items() if k != "tempPath"} for d in self.disks]

    @staticmethod
    def counters():
        out = {}
        for line in (read("/proc/diskstats") or "").splitlines():
            p = line.split()
            if len(p) >= 13:
                out[p[2]] = (int(p[5]) * 512, int(p[9]) * 512, int(p[12]))  # sectors are always 512 B here
        return out

    def sample(self, now):
        counters = safe(self.counters, {}) or {}
        out = []
        for d in self.disks:
            c = counters.get(d["name"])
            temp = read_int(d["tempPath"]) if d["tempPath"] else None
            busy_ms = self.busy(d["name"], c[2] if c else None, now)
            out.append({
                "name": d["name"],
                "read": round(self.rate((d["name"], "r"), c[0] if c else None, now)),
                "write": round(self.rate((d["name"], "w"), c[1] if c else None, now)),
                "busy": round(min(100.0, busy_ms / 10), 1),  # ms of I/O per second -> percent
                "temp": r1(temp / 1000) if temp is not None else None,
            })
        return out

    def mounts(self):
        best = {}  # device -> shortest mountpoint (btrfs subvolumes share one device)
        for line in (read("/proc/self/mounts") or "").splitlines():
            parts = line.split()
            if len(parts) < 3 or not parts[0].startswith("/dev/"):
                continue
            device, mp, fstype = parts[0], unescape_mount(parts[1]), parts[2]
            if device not in best or len(mp) < len(best[device][0]):
                best[device] = (mp, fstype)
        result = collections.defaultdict(list)
        for device, (mp, fstype) in best.items():
            disk = disk_of(os.path.basename(os.path.realpath(device)))
            st = safe(lambda: os.statvfs(mp))
            if disk and st and st.f_blocks:
                result[disk].append({"path": mp, "fs": fstype, "total": st.f_blocks * st.f_frsize,
                                     "used": (st.f_blocks - st.f_bfree) * st.f_frsize})
        for disk in result:
            result[disk].sort(key=lambda m: -m["total"])
        return dict(result)


# ----------------------------------------------------------------------------- processes

INTERPRETER = re.compile(r"^(python[\d.]*|pypy[\d.]*|node|nodejs|bun|deno|ruby[\d.]*|perl[\d.]*|php[\d.]*"
                         r"|java|lua[\d.]*|Rscript|julia|dotnet|mono|sh|bash|dash|zsh|fish)$")


def script_name(cmdline):
    args = cmdline[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-m" and i + 1 < len(args):
            return args[i + 1]
        if arg in ("-c", "-e", "--eval"):
            return None
        if arg.startswith("-"):
            i += 1
            continue
        return os.path.basename(arg.rstrip("/")) or None
    return None


class Processes:
    """Per-application totals: processes grouped by (resolved) name, straight from /proc."""

    def __init__(self, proc="/proc"):
        self.proc = proc
        self.ncpu = os.cpu_count() or 1
        self.prev = {}
        self.names = {}
        self.pid_names = {}
        self.starts = {}

    def _stat(self, pid):
        with open(f"{self.proc}/{pid}/stat", "rb") as f:
            data = f.read()
        comm = data[data.index(b"(") + 1:data.rindex(b")")].decode(errors="replace")
        fields = data[data.rindex(b")") + 2:].split()
        # fields[0] is field 3 (state): ppid=4, utime=14, stime=15, num_threads=20, starttime=22
        return comm, int(fields[1]), int(fields[11]) + int(fields[12]), int(fields[17]), int(fields[19])

    def _memory(self, pid):
        parts = (read(f"{self.proc}/{pid}/statm") or "").split()
        if len(parts) < 3:
            return 0
        # Private memory: resident minus file-backed/shared pages, so an mmap'd index (e.g. baloo)
        # or shared GPU buffers don't masquerade as app memory.
        return max(0, int(parts[1]) - int(parts[2])) * PAGE_SIZE

    def _cmdline(self, pid):
        try:
            with open(f"{self.proc}/{pid}/cmdline", "rb") as f:
                data = f.read().decode(errors="replace")
        except OSError:
            return []
        # Arguments are NUL-separated, but programs that rewrite their title (Chromium and
        # everything built on it) leave one space-separated string instead.
        sep = "\0" if data.endswith("\0") else " "
        args = data.rstrip(sep).split(sep)
        if sep == "\0" and len(args) == 1 and " " in args[0]:
            args = args[0].split(" ")
        return [a for a in args if a]

    def _name(self, pid, key, comm, ppid):
        name = self.names.get(key)
        if name is None:
            if pid == 2 or ppid == 2:
                name = "kernel"
            else:
                name = comm
                cmd = self._cmdline(pid) if len(comm) >= 15 or INTERPRETER.match(comm) else []
                if len(comm) >= 15 and cmd:  # comm is cut at 15 characters
                    base = os.path.basename(cmd[0])
                    if base.startswith(comm):
                        name = base
                if INTERPRETER.match(name) and cmd:
                    name = script_name(cmd) or name
            self.names[key] = name
        return name

    def sample(self, now):
        groups, seen, helpers = {}, set(), []
        total = threads = 0
        pid_names, starts = {}, {}
        for entry in os.listdir(self.proc):
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                comm, ppid, ticks, nthreads, start = self._stat(pid)
                mem = self._memory(pid)
            except (OSError, ValueError, IndexError):
                continue
            key = (pid, start)
            seen.add(key)
            starts[pid] = start
            cpu_seconds = ticks / CLK_TCK
            prev = self.prev.get(key)
            self.prev[key] = (cpu_seconds, now)
            pct = 0.0
            if prev and now > prev[1]:
                pct = max(0.0, (cpu_seconds - prev[0]) / (now - prev[1]) / self.ncpu * 100)
            name = self._name(pid, key, comm, ppid)
            total += 1
            threads += nthreads
            item = (name, pct, mem, nthreads, ppid)
            if name == "chrome_crashpad":  # Electron/Chrome crash handlers: credit them to their app
                helpers.append(item)
            else:
                pid_names[pid] = name
                self._add(groups, *item[:4])
        for name, pct, mem, nthreads, ppid in helpers:
            self._add(groups, pid_names.get(ppid, name), pct, mem, nthreads)
        for key in [k for k in self.prev if k not in seen]:
            self.prev.pop(key, None)
            self.names.pop(key, None)
        self.pid_names = pid_names
        self.starts = starts
        everything = list(groups.values())
        by_cpu = sorted(everything, key=lambda g: (-g["cpu"], -g["mem"]))[:16]
        by_mem = sorted(everything, key=lambda g: -g["mem"])[:12]
        chosen = {g["name"]: g for g in by_cpu + by_mem}
        return {
            "groups": [{**g, "cpu": round(g["cpu"], 2)} for g in chosen.values()],
            "total": total,
            "threads": threads,
        }

    @staticmethod
    def _add(groups, name, pct, mem, nthreads):
        g = groups.get(name)
        if g is None:
            g = groups[name] = {"name": name, "count": 0, "cpu": 0.0, "mem": 0, "threads": 0}
        g["count"] += 1
        g["cpu"] += pct
        g["mem"] += mem
        g["threads"] += nthreads

    def name_of(self, pid):
        name = self.pid_names.get(pid)
        if name is None:
            name = (read(f"{self.proc}/{pid}/comm") or "").strip() or f"pid {pid}"
        return name


def web_build():
    """Fingerprint of the dashboard files; the page reloads itself when it changes."""
    parts = []
    for path in sorted(WEB_DIR.rglob("*")):
        if path.is_file():
            st = path.stat()
            parts.append(f"{path.relative_to(WEB_DIR)}:{st.st_mtime_ns}:{st.st_size}")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:10]


# ----------------------------------------------------------------------------- collector + hub

class Hub:
    """Latest samples, a short replay buffer, and history for newly connected clients."""

    MAX_REPORTS = 32

    def __init__(self, history_len):
        self.cond = threading.Condition()
        self.seq = 0
        self.recent = collections.deque(maxlen=64)
        self.history = collections.deque(maxlen=history_len)
        self.slow = {}
        self.info = {}
        self.clients = 0
        self.reports = {}

    def publish(self, sample):
        slow = sample.pop("slow", None)
        fast = json.dumps(sample, separators=(",", ":"))
        payload = fast
        if slow:
            sample["slow"] = slow
            payload = json.dumps(sample, separators=(",", ":"))
        with self.cond:
            if slow:
                self.slow.update(slow)
            self.seq += 1
            self.recent.append((self.seq, payload))
            self.history.append(fast)
            self.cond.notify_all()

    def hello(self):
        with self.cond:
            body = ('{"info":' + json.dumps(self.info, separators=(",", ":"))
                    + ',"slow":' + json.dumps(self.slow, separators=(",", ":"))
                    + ',"history":[' + ",".join(self.history) + "]}")
            return self.seq, body

    def wait(self, after, timeout):
        with self.cond:
            if self.seq == after:
                self.cond.wait(timeout)
            return [(s, p) for s, p in self.recent if s > after]

    def snapshot(self):
        with self.cond:
            latest = self.recent[-1][1] if self.recent else "null"
            return '{"sample":' + latest + ',"slow":' + json.dumps(self.slow) + "}"

    def joined(self, delta):
        with self.cond:
            self.clients += delta

    def report(self, key, data):
        with self.cond:
            now = time.time()
            data["receivedAt"] = now
            self.reports[key] = data
            live = sorted(((v["receivedAt"], k) for k, v in self.reports.items() if v["receivedAt"] > now - 120), reverse=True)
            self.reports = {k: self.reports[k] for _, k in live[: self.MAX_REPORTS]}

    def client_reports(self):
        with self.cond:
            return {"connected": self.clients, "reports": list(self.reports.values())}


class Collector(threading.Thread):
    def __init__(self, hub, interval):
        super().__init__(daemon=True, name="collector")
        self.hub = hub
        self.interval = interval
        self.cpu = CPU()
        self.gpu = GPUs()
        self.net = Network()
        self.disks = Disks()
        self.sensors = Sensors()
        self.procs = Processes()
        self.slow_every = max(1, round(2.0 / interval))
        hub.info = self.info()

    def info(self):
        os_release = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', read("/etc/os-release") or "", re.M))
        threads = self.cpu.threads
        return {
            "version": VERSION,
            "host": socket.gethostname(),
            "os": os_release.get("PRETTY_NAME") or platform.system(),
            "kernel": platform.release(),
            "bootTime": boot_time(),
            "interval": self.interval,
            "historySeconds": HISTORY_SECONDS,
            "cpu": {
                "model": self.cpu.model,
                "threads": threads,
                "cores": len({(t["package"], t["core"]) for t in threads}),
                "packages": len({t["package"] for t in threads}),
                "hasPower": bool(self.cpu.rapl),
                "tempDetail": self.cpu.temp_detail,
            },
            "memory": {"total": memory()["total"], "type": "DDR5" if self.sensors.has_ddr5 else None},
            "gpus": self.gpu.info(),
            "disks": self.disks.info(),
        }

    def sample(self, tick):
        now = time.monotonic()
        sample = {
            "t": round(time.time(), 3),
            "cpu": safe(lambda: self.cpu.sample(now), {}),
            "psi": safe(pressure, {}),
            "mem": safe(memory, {}),
            "zram": safe(zram, []),
            "gpu": safe(lambda: self.gpu.sample(now), []),
            "net": safe(lambda: self.net.sample(now), {}),
            "disk": safe(lambda: self.disks.sample(now), []),
            "sensors": safe(self.sensors.sample, []),
        }
        if tick % self.slow_every == 0:
            slow = {
                "net": safe(self.net.slow, {}),
                "mounts": safe(self.disks.mounts, {}),
                "build": safe(web_build, ""),
            }
            if self.hub.clients > 0 or tick == 0:
                slow["procs"] = safe(lambda: self.procs.sample(now), {})
                safe(lambda: self.gpu.scan_clients(now, self.procs.starts))
                slow["gpuProcs"] = safe(self.gpu_processes, {})
            sample["slow"] = slow
        return sample

    def gpu_processes(self):
        out = {}
        for idx, per_pid in self.gpu.processes().items():
            groups = {}
            for pid, vram in per_pid.items():
                if not vram:
                    continue
                name = self.procs.name_of(pid)
                g = groups.setdefault(name, {"name": name, "vram": 0, "count": 0})
                g["vram"] += vram
                g["count"] += 1
            out[str(idx)] = sorted(groups.values(), key=lambda g: -g["vram"])[:12]
        return out

    def run(self):
        tick = 0
        deadline = time.monotonic()
        while True:
            try:
                self.hub.publish(self.sample(tick))
            except Exception as exc:  # noqa: BLE001
                log("sample failed:", repr(exc))
            tick += 1
            deadline += self.interval
            delay = deadline - time.monotonic()
            if delay < 0:
                deadline = time.monotonic()
                delay = 0
            time.sleep(delay)


class Watchdog(threading.Thread):
    """--managed: the wallpaper started this server, so stop once no dashboard has been connected
    for a while, and when this file is replaced by an upgrade (the wallpaper starts the new one)."""

    def __init__(self, hub, stop, idle):
        super().__init__(daemon=True, name="watchdog")
        self.hub = hub
        self.stop = stop
        self.idle = idle
        self.stamp = self._stamp()

    @staticmethod
    def _stamp():
        try:
            st = os.stat(__file__)
            return st.st_ino, st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def run(self):
        idle_since = time.monotonic()
        while True:
            time.sleep(2)
            if self.hub.clients > 0:
                idle_since = time.monotonic()
            elif time.monotonic() - idle_since > self.idle:
                log(f"no dashboard connected for {self.idle:g}s; exiting")
                break
            if self._stamp() != self.stamp:
                log("server files changed (upgrade); exiting so the new version can start")
                break
        self.stop()


# ----------------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = f"Orbitop/{VERSION}"
    protocol_version = "HTTP/1.1"
    MIME = {
        ".html": "text/html; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".json": "application/json",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
        ".txt": "text/plain; charset=utf-8",
        ".ico": "image/x-icon",
    }

    def log_message(self, fmt, *args):
        pass

    def _allowed(self):
        if (self.headers.get("Host") or "").lower() in self.server.allowed_hosts:
            return True
        self._send(403, b"forbidden\n", "text/plain; charset=utf-8")
        return False

    def _send(self, code, body, ctype, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, text):
        self._send(200, text.encode(), "application/json")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._allowed():
            return
        path = unquote(self.path.split("?", 1)[0])
        hub = self.server.hub
        if path == "/api/stream":
            return self._stream()
        if path == "/api/info":
            return self._json(json.dumps(hub.info))
        if path == "/api/snapshot":
            return self._json(hub.snapshot())
        if path == "/api/clients":
            return self._json(json.dumps(hub.client_reports(), indent=1))
        return self._static(path)

    def do_POST(self):
        if not self._allowed():
            return
        if self.path.split("?", 1)[0] != "/api/client":
            return self._send(404, b"not found\n", "text/plain; charset=utf-8")
        # JSON only: a cross-site page can't send that without a CORS preflight, which we never grant.
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self._send(415, b"json only\n", "text/plain; charset=utf-8")
        length = min(int(self.headers.get("Content-Length") or 0), 16384)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self._send(400, b"bad json\n", "text/plain; charset=utf-8")
        self.server.hub.report(str(data.get("id") or self.client_address), data)
        self._send(204, b"", "text/plain")

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        target = (WEB_DIR / path.lstrip("/")).resolve()
        if not target.is_relative_to(WEB_DIR) or not target.is_file():
            return self._send(404, b"not found\n", "text/plain; charset=utf-8")
        self._send(200, target.read_bytes(), self.MIME.get(target.suffix, "application/octet-stream"), "no-cache")

    def _stream(self):
        hub = self.server.hub
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.close_connection = True
        hub.joined(+1)
        try:
            seq, hello = hub.hello()
            self.wfile.write(b"retry: 2000\nevent: hello\ndata: " + hello.encode() + b"\n\n")
            self.wfile.flush()
            while True:
                items = hub.wait(seq, 15.0)
                if not items:
                    self.wfile.write(b": keepalive\n\n")
                for seq, payload in items:
                    self.wfile.write(b"data: " + payload.encode() + b"\n\n")
                self.wfile.flush()
        except OSError:  # client went away
            pass
        finally:
            hub.joined(-1)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    parser = argparse.ArgumentParser(description="Orbitop telemetry server")
    parser.add_argument("--port", type=int, default=int(os.environ.get("ORBITOP_PORT", DEFAULT_PORT)))
    parser.add_argument("--interval", type=float, default=0.5, help="seconds between samples (default 0.5)")
    parser.add_argument("--managed", action="store_true",
                        help="started by the wallpaper: exit when no dashboard is connected or after an upgrade")
    parser.add_argument("--idle-exit", type=float, default=90.0, help="seconds without a dashboard before --managed exits")
    parser.add_argument("--dump", action="store_true", help="print one sample as JSON and exit")
    args = parser.parse_args()
    interval = min(5.0, max(0.25, args.interval))

    hub = Hub(history_len=int(HISTORY_SECONDS / interval))
    if not args.dump:
        try:
            server = Server(("127.0.0.1", args.port), Handler)
        except OSError as exc:
            # Under --managed this is normal: another screen's wallpaper started the server first.
            log(f"cannot listen on 127.0.0.1:{args.port}: {exc}")
            sys.exit(0 if args.managed else 1)

    collector = Collector(hub, interval)
    if args.dump:
        collector.sample(0)
        time.sleep(interval)
        print(json.dumps({"info": hub.info, "sample": collector.sample(0)}, indent=1))
        return

    server.hub = hub
    server.allowed_hosts = {f"127.0.0.1:{args.port}", f"localhost:{args.port}"}
    collector.start()
    stop = lambda *_: threading.Thread(target=server.shutdown, daemon=True).start()  # noqa: E731
    signal.signal(signal.SIGTERM, stop)
    pidfile = None
    if args.managed:
        Watchdog(hub, stop, args.idle_exit).start()
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if runtime and os.path.isdir(runtime):
            pidfile = os.path.join(runtime, f"orbitop-{args.port}.pid")
            safe(lambda: Path(pidfile).write_text(f"{os.getpid()}\n"))
    log(f"serving http://127.0.0.1:{args.port}/  (sampling every {interval:g}s{', managed' if args.managed else ''})")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if pidfile:
            safe(lambda: os.remove(pidfile))


if __name__ == "__main__":
    main()

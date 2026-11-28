#!/usr/bin/env python3
"""Run the Orbitop server with made-up hardware, to see how the dashboard copes with machines you
don't have. Live readings from this computer are reshaped to fit each profile, so it all moves.

    tools/fake_hardware.py PROFILE [--port 47822]

Profiles: amd-desktop, intel-laptop, legacy-nouveau, legacy-radeon, vm, threadripper, sleeping-dgpu
"""

import argparse
import importlib.util
import signal
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("orbitop", ROOT / "server" / "orbitop.py")
orbitop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(orbitop)

GiB = 2 ** 30


def hybrid(p_cores, e_cores, p_mhz, e_mhz):
    threads, tid = [], 0
    for c in range(p_cores):
        for _ in range(2):
            threads.append({"id": tid, "core": c * 4, "cluster": c * 8, "package": 0, "type": "P", "maxMHz": p_mhz})
            tid += 1
    for c in range(e_cores):
        threads.append({"id": tid, "core": 64 + c, "cluster": 64 + (c // 4) * 8, "package": 0, "type": "E", "maxMHz": e_mhz})
        tid += 1
    return threads


def uniform(cores, smt, per_ccd, mhz):
    threads = []
    for t in range(smt):
        for c in range(cores):
            threads.append({"id": t * cores + c, "core": c, "cluster": c // per_ccd, "package": 0, "type": "C", "maxMHz": mhz})
    return sorted(threads, key=lambda x: x["id"])


def amd_gpu(g, name="Radeon RX 7900 XTX", vram=24, limit=327.0):
    info = {"vendor": "amd", "driver": "amdgpu", "name": name, "pci": "0000:03:00.0", "integrated": False,
            "vramTotal": vram * GiB, "powerLimit": limit, "clockMax": 2500}
    t = g.get("temp") or 40
    sample = {"util": g.get("util"), "memUtil": min(100, (g.get("memUtil") or 0) * 2), "vramUsed": int((g.get("vramUsed") or 0) * 0.7),
              "vramTotal": vram * GiB, "temp": t + 8, "hotspot": t + 22, "memTemp": t + 14, "power": round((g.get("power") or 0) * 0.55, 1),
              "powerLimit": limit, "clock": max(0, (g.get("clock") or 0) - 150), "memClock": 1249, "fan": g.get("fan"),
              "fanRpm": (g.get("fan") or 0) * 31, "enc": None, "dec": None, "video": None}
    return info, sample


def nvidia_gpu(g, name, vram, limit, index_pci="0000:01:00.0"):
    info = {"vendor": "nvidia", "driver": "nvidia", "name": name, "pci": index_pci, "integrated": False,
            "vramTotal": vram * GiB, "powerLimit": limit, "clockMax": 2520}
    sample = dict(g, vramTotal=vram * GiB, powerLimit=limit, vramUsed=min(vram * GiB, g.get("vramUsed") or 0),
                  power=round(min(limit, (g.get("power") or 0) * limit / 600), 1))
    return info, sample


PROFILES = {
    "amd-desktop": {
        "cpu": ("AMD Ryzen 9 7950X", uniform(16, 2, 8, 5700), False, "ccd"),
        "gpus": lambda real, igpu: [amd_gpu(real)],
    },
    "intel-laptop": {
        "cpu": ("12th Gen Intel Core i7-1260P", hybrid(4, 8, 4700, 3400), False, "core"),
        "gpus": lambda real, igpu: [(
            {"vendor": "intel", "driver": "i915", "name": "Intel Iris Xe Graphics", "pci": "0000:00:02.0", "integrated": True,
             "vramTotal": None, "powerLimit": None, "clockMax": 1400},
            {"util": igpu.get("util"), "clock": igpu.get("clock"), "power": None, "vramTotal": None, "vramUsed": None,
             "video": 4, "temp": None})],
    },
    "legacy-nouveau": {
        "cpu": ("Intel Core i7-4770", uniform(4, 2, 99, 3900), True, "core"),
        "gpus": lambda real, igpu: [(
            {"vendor": "nvidia", "driver": "nouveau", "name": "GeForce GTX 770", "pci": "0000:01:00.0", "integrated": False,
             "vramTotal": None, "powerLimit": None, "clockMax": None},
            {"temp": (real.get("temp") or 40) + 6, "fan": 34, "fanRpm": 1380, "power": round(18 + (real.get("util") or 0) * 1.6, 1)})],
    },
    "legacy-radeon": {
        "cpu": ("AMD FX-8350 Eight-Core", uniform(8, 1, 2, 4000), False, "package"),
        "gpus": lambda real, igpu: [(
            {"vendor": "amd", "driver": "radeon", "name": "Radeon HD 5770", "pci": "0000:01:00.0", "integrated": False,
             "vramTotal": None, "powerLimit": None, "clockMax": None},
            {"temp": (real.get("temp") or 40) + 12})],
    },
    "vm": {
        "cpu": ("QEMU Virtual CPU version 2.5+", uniform(2, 1, 99, 0), False, None),
        "gpus": lambda real, igpu: [],
    },
    "threadripper": {
        "cpu": ("AMD Ryzen Threadripper PRO 7995WX", uniform(64, 2, 8, 5100), True, "ccd"),
        "gpus": lambda real, igpu: [nvidia_gpu(real, "GeForce RTX 4090", 24, 450.0), nvidia_gpu(real, "RTX A6000", 48, 300.0, "0000:41:00.0")],
    },
    "sleeping-dgpu": {
        "cpu": ("AMD Ryzen 7 7840HS w/ Radeon 780M Graphics", uniform(8, 2, 8, 5100), False, "package"),
        "gpus": lambda real, igpu: [
            ({"vendor": "nvidia", "driver": "nvidia", "name": "GeForce RTX 4060 Laptop GPU", "pci": "0000:01:00.0",
              "integrated": False, "vramTotal": 8 * GiB, "powerLimit": 115.0, "clockMax": 2370},
             {"asleep": True, "vramTotal": 8 * GiB, "powerLimit": 115.0}),
            amd_gpu({**real, "power": 15}, "Radeon 780M", 1, None)],
    },
}


class FakeCollector(orbitop.Collector):
    def __init__(self, hub, interval, profile):
        self.profile = profile
        super().__init__(hub, interval)

    def fake_gpus(self, sample=None):
        real = (sample or {}).get("gpu") or self.gpu.sample(0)
        nv = real[0] if real else {}
        igpu = real[1] if len(real) > 1 else {}
        return self.profile["gpus"](nv, igpu)

    def info(self):
        info = super().info()
        model, threads, has_power, detail = self.profile["cpu"]
        info["cpu"] = {"model": model, "threads": threads, "cores": len({t["core"] for t in threads}),
                       "packages": 1, "hasPower": has_power, "tempDetail": detail}
        info["gpus"] = [dict(gi, index=i) for i, (gi, _) in enumerate(self.fake_gpus())]
        return info

    def sample(self, tick):
        s = super().sample(tick)
        model, threads, has_power, detail = self.profile["cpu"]
        cpu = s["cpu"]
        real = cpu.get("threads") or [0]
        n = len(threads)
        cpu["threads"] = [real[i % len(real)] for i in range(n)]
        mhz = cpu.get("mhz") or [None]
        cpu["mhz"] = [None if not t["maxMHz"] else mhz[i % len(mhz)] for i, t in enumerate(threads)]
        if not has_power:
            cpu["power"] = None
        base = cpu.get("temp") or 45
        if detail == "ccd":
            cpu["threadTemps"] = [round(base + 6 - 3 * (t["cluster"] % 3), 1) for t in threads]
        elif detail == "core":
            temps = cpu.get("threadTemps") or [base]
            cpu["threadTemps"] = [temps[i % len(temps)] for i in range(n)]
        else:
            cpu["threadTemps"] = [None] * n
            if detail is None:
                cpu["temp"] = None
        s["gpu"] = [gs for _, gs in self.fake_gpus(s)]
        slow = s.get("slow")
        if slow and "gpuProcs" in slow:
            procs = slow["gpuProcs"].get("0", [])
            slow["gpuProcs"] = {str(i): [dict(p, vram=int(p["vram"] * 0.7)) for p in procs] for i in range(len(s["gpu"]))}
            if self.profile is PROFILES["intel-laptop"]:
                slow["gpuProcs"] = {"0": [dict(p, vram=int(p["vram"] / 8)) for p in procs[:3]]}
        return s


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("profile", choices=sorted(PROFILES))
    parser.add_argument("--port", type=int, default=47822)
    args = parser.parse_args()
    hub = orbitop.Hub(history_len=int(orbitop.HISTORY_SECONDS / 0.5))
    server = orbitop.Server(("127.0.0.1", args.port), orbitop.Handler)
    collector = FakeCollector(hub, 0.5, PROFILES[args.profile])
    server.hub = hub
    server.allowed_hosts = {f"127.0.0.1:{args.port}", f"localhost:{args.port}"}
    collector.start()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    print(f"fake '{args.profile}' on http://127.0.0.1:{args.port}/", file=sys.stderr)
    server.serve_forever(poll_interval=0.5)


if __name__ == "__main__":
    main()

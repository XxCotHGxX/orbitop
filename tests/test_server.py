"""Tests for the telemetry server's hardware readers, run against fake sysfs/procfs trees shaped
like what each kernel driver exposes. They cover GPUs that this machine doesn't have.

    python3 -m unittest discover -s tests
"""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("orbitop", HERE.parent / "server" / "orbitop.py")
orbitop = importlib.util.module_from_spec(spec)
sys.modules["orbitop"] = orbitop
spec.loader.exec_module(orbitop)

PCI_IDS = """\
# a tiny pci.ids
1002  Advanced Micro Devices, Inc. [AMD/ATI]
\t6798  Tahiti XT [Radeon HD 7970/8970 OEM / R9 280X]
\t68b8  Juniper XT [Radeon HD 5770]
\t744c  Navi 31 [Radeon RX 7900 XT/7900 XTX/7900 GRE/7900M]
\t\t1002 0e3b  Radeon RX 7900 XTX
\t\t1da2 e471  Navi 31 [Sapphire Nitro+ RX 7900 XTX]
10de  NVIDIA Corporation
\t1184  GK104 [GeForce GTX 770]
\t2684  AD102 [GeForce RTX 4090]
8086  Intel Corporation
\ta780  Raptor Lake-S GT1 [UHD Graphics 770]
\te20b  Battlemage G21 [Arc B580]
C 00  Unclassified device
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(text))


class Tree:
    """A fake /sys (and /proc) to point the readers at."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sys = self.root / "sys"
        self.proc = self.root / "proc"
        self.n = 0
        ids = self.root / "pci.ids"
        ids.write_text(PCI_IDS)
        orbitop.PCI_IDS = (str(ids),)

    def card(self, driver, pci, ids, dev_files=None, hwmon=None, card_files=None, status="active"):
        n = self.n
        self.n += 1
        dev = self.sys / "devices" / "pci0000:00" / pci
        drv = self.sys / "bus" / "pci" / "drivers" / driver
        drv.mkdir(parents=True, exist_ok=True)
        dev.mkdir(parents=True)
        os.symlink(drv, dev / "driver")
        vendor, device, *sub = ids.split(":")
        for name, value in (("vendor", vendor), ("device", device)):
            write(dev / name, f"0x{value}")
        if sub:
            write(dev / "subsystem_vendor", f"0x{sub[0]}")
            write(dev / "subsystem_device", f"0x{sub[1]}")
        write(dev / "power" / "runtime_status", status)
        for rel, value in (dev_files or {}).items():
            write(dev / rel, value)
        for rel, value in (hwmon or {}).items():
            write(dev / "hwmon" / f"hwmon{n}" / rel, value)
        card = self.sys / "class" / "drm" / f"card{n}"
        card.mkdir(parents=True)
        os.symlink(dev, card / "device")
        for rel, value in (card_files or {}).items():
            write(card / rel, value)
        (self.sys / "class" / "drm" / f"card{n}-DP-1").mkdir()  # a connector, to be ignored
        return card, dev

    def client(self, pid, fd, text, target="/dev/dri/renderD128"):
        fd_dir = self.proc / str(pid) / "fd"
        fd_dir.mkdir(parents=True, exist_ok=True)
        if not (fd_dir / str(fd)).is_symlink():
            os.symlink(target, fd_dir / str(fd))
        write(self.proc / str(pid) / "fdinfo" / str(fd), text)

    def gpus(self):
        return orbitop.GPUs(str(self.sys), str(self.proc), use_nvml=False)

    def close(self):
        self.tmp.cleanup()


class GpuTests(unittest.TestCase):
    def setUp(self):
        self.t = Tree()

    def tearDown(self):
        self.t.close()

    def test_amdgpu_rdna3(self):
        self.t.card("amdgpu", "0000:03:00.0", "1002:744c:1002:0e3b", dev_files={
            "gpu_busy_percent": 37, "mem_busy_percent": 12,
            "mem_info_vram_total": 24 * 2**30, "mem_info_vram_used": 3 * 2**30,
            "pp_dpm_sclk": "0: 500Mhz\n1: 1500Mhz *\n2: 2500Mhz\n",
            "pp_dpm_mclk": "0: 96Mhz\n1: 1249Mhz *\n",
        }, hwmon={
            "name": "amdgpu", "temp1_input": 52000, "temp1_label": "edge", "temp2_input": 61000,
            "temp2_label": "junction", "temp3_input": 58000, "temp3_label": "mem",
            "power1_input": 123000000, "power1_cap": 327000000,  # RDNA 3: no power1_average
            "freq1_input": 2400000000, "freq2_input": 1249000000, "pwm1": 102, "fan1_input": 1200,
        })
        g = self.t.gpus()
        info, s = g.info()[0], g.sample(1.0)[0]
        self.assertEqual(info["name"], "Radeon RX 7900 XTX")
        self.assertEqual((info["vendor"], info["integrated"]), ("amd", False))
        self.assertEqual((info["vramTotal"], info["powerLimit"], info["clockMax"]), (24 * 2**30, 327.0, 2500))
        self.assertEqual((s["util"], s["memUtil"], s["vramUsed"]), (37, 12, 3 * 2**30))
        self.assertEqual((s["temp"], s["hotspot"], s["memTemp"]), (52, 61, 58))
        self.assertEqual((s["power"], s["clock"], s["memClock"], s["fan"], s["fanRpm"]), (123.0, 2400, 1249, 40, 1200))

    def test_amdgpu_legacy_gcn(self):
        _, dev = self.t.card("amdgpu", "0000:01:00.0", "1002:6798", dev_files={
            "mem_info_vram_total": 3 * 2**30, "mem_info_vram_used": 2**30,
            "pp_dpm_sclk": "0: 300Mhz\n1: 925Mhz *\n",  # no freq1_input on old cards
        }, hwmon={"temp1_input": 66000, "power1_average": 45000000, "fan1_input": 2000, "fan1_max": 4000})
        self.t.client(100, 5, "drm-driver:\tamdgpu\ndrm-pdev:\t0000:01:00.0\ndrm-client-id:\t7\n"
                              "drm-engine-gfx:\t1000000000 ns\ndrm-memory-vram:\t1024 KiB\n")
        g = self.t.gpus()
        self.assertEqual(g.info()[0]["name"], "Radeon HD 7970/8970 OEM / R9 280X")
        g.scan_clients(10.0, {100: 1})
        self.t.client(100, 5, "drm-driver:\tamdgpu\ndrm-pdev:\t0000:01:00.0\ndrm-client-id:\t7\n"
                              "drm-engine-gfx:\t1250000000 ns\ndrm-memory-vram:\t2048 KiB\n")
        g.scan_clients(11.0, {100: 1})
        s = g.sample(11.0)[0]
        self.assertEqual(s["util"], 25)  # no gpu_busy_percent: from fdinfo, 0.25 s busy in 1 s
        self.assertEqual((s["temp"], s["power"], s["clock"], s["fan"]), (66, 45.0, 925, 50))
        self.assertEqual(g.processes()[0], {100: 2048 * 1024})

    def test_radeon_legacy_driver(self):
        self.t.card("radeon", "0000:01:00.0", "1002:68b8", hwmon={"temp1_input": 55000})
        g = self.t.gpus()
        info, s = g.info()[0], g.sample(1.0)[0]
        self.assertEqual((info["name"], info["vendor"]), ("Radeon HD 5770", "amd"))
        self.assertEqual(s["temp"], 55)
        self.assertIsNone(s["util"])
        self.assertIsNone(s["power"])

    def test_nouveau(self):
        self.t.card("nouveau", "0000:01:00.0", "10de:1184",
                    hwmon={"temp1_input": 48000, "fan1_input": 1500, "pwm1": 80, "power1_input": 35000000})
        g = self.t.gpus()
        info, s = g.info()[0], g.sample(1.0)[0]
        self.assertEqual((info["name"], info["vendor"]), ("GeForce GTX 770", "nvidia"))
        self.assertEqual((s["temp"], s["fan"], s["fanRpm"], s["power"]), (48, 31, 1500, 35.0))

    def test_i915_integrated(self):
        card, _ = self.t.card("i915", "0000:00:02.0", "8086:a780", card_files={
            "gt/gt0/rc6_residency_ms": 1000, "gt_act_freq_mhz": 1100, "gt_RP0_freq_mhz": 1650,
        })
        write(self.t.sys / "class/powercap/intel-rapl:0:1/name", "uncore")
        write(self.t.sys / "class/powercap/intel-rapl:0:1/energy_uj", 5_000_000)
        g = self.t.gpus()
        info = g.info()[0]
        self.assertEqual((info["name"], info["integrated"], info["clockMax"]), ("Intel UHD Graphics 770", True, 1650))
        first = g.sample(100.0)[0]
        self.assertIsNone(first["util"])  # needs two readings
        write(card / "gt/gt0/rc6_residency_ms", 1000 + 600)  # 600 ms idle in the next second
        write(self.t.sys / "class/powercap/intel-rapl:0:1/energy_uj", 8_000_000)
        s = g.sample(101.0)[0]
        self.assertEqual((s["util"], s["clock"], s["power"]), (40, 1100, 3.0))

    def test_xe_battlemage(self):
        _, dev = self.t.card("xe", "0000:03:00.0", "8086:e20b", dev_files={
            "tile0/gt0/freq0/act_freq": 2850, "tile0/gt0/freq0/rp0_freq": 2850,
            "tile0/physical_vram_size_bytes": 12 * 2**30,
        }, hwmon={"energy1_input": 1_000_000, "power1_max": 190_000_000, "temp2_input": 50000,
                  "temp2_label": "pkg", "temp3_input": 60000, "temp3_label": "vram", "fan1_input": 1800})
        fdinfo = ("drm-driver:\txe\ndrm-pdev:\t0000:03:00.0\ndrm-client-id:\t3\n"
                  "drm-cycles-rcs:\t{c}\ndrm-total-cycles-rcs:\t{t}\ndrm-resident-vram0:\t{m} MiB\n")
        self.t.client(200, 9, fdinfo.format(c=1000, t=10000, m=100))
        g = self.t.gpus()
        info = g.info()[0]
        self.assertEqual((info["name"], info["vramTotal"], info["powerLimit"], info["clockMax"]),
                         ("Intel Arc B580", 12 * 2**30, 190.0, 2850))
        g.scan_clients(50.0, {200: 1})
        g.sample(50.0)
        self.t.client(200, 9, fdinfo.format(c=1600, t=11000, m=300))
        write(dev / "hwmon/hwmon0/energy1_input", 1_000_000 + 95_000_000)
        g.scan_clients(51.0, {200: 1})
        s = g.sample(51.0)[0]
        self.assertEqual(s["util"], 60)  # no gtidle counter here: 600 of 1000 render cycles
        self.assertEqual((s["temp"], s["memTemp"], s["fanRpm"], s["clock"], s["power"]), (50, 60, 1800, 2850, 95.0))
        self.assertEqual(s["vramUsed"], 300 * 2**20)

    def test_sleeping_dgpu_is_not_woken(self):
        _, dev = self.t.card("amdgpu", "0000:03:00.0", "1002:744c", status="suspended", dev_files={
            "mem_info_vram_total": 8 * 2**30, "gpu_busy_percent": 99, "pp_dpm_sclk": "0: 500Mhz\n1: 2200Mhz *\n"})
        g = self.t.gpus()
        self.assertIsNone(g.info()[0]["clockMax"])  # nothing read from it while it sleeps
        s = g.sample(1.0)[0]
        self.assertTrue(s["asleep"])
        self.assertNotIn("util", s)
        write(dev / "power" / "runtime_status", "active")
        s = g.sample(2.0)[0]
        self.assertEqual((s["util"], s["vramTotal"], g.info()[0]["clockMax"]), (99, 8 * 2**30, 2200))

    def test_order_and_skipping(self):
        self.t.card("i915", "0000:00:02.0", "8086:a780")
        self.t.card("simpledrm", "0000:00:01.0", "1234:1111")
        self.t.card("vmwgfx", "0000:00:0f.0", "15ad:0405")
        self.t.card("amdgpu", "0000:03:00.0", "1002:744c", dev_files={"mem_info_vram_total": 20 * 2**30})
        self.t.card("nvidia", "0000:01:00.0", "10de:2684")  # no NVML in this test
        names = [g["name"] for g in self.t.gpus().info()]
        self.assertEqual(names, ["Radeon RX 7900 XT/7900 XTX/7900 GRE/7900M", "GeForce RTX 4090", "Intel UHD Graphics 770"])


class CpuTests(unittest.TestCase):
    def test_amd_ccd_temperatures(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp)
            cpu = sys_root / "devices/system/cpu"
            write(cpu / "online", "0-7")
            for i in range(8):
                write(cpu / f"cpu{i}/topology/core_id", i % 4 + (i // 4) * 8)
                write(cpu / f"cpu{i}/topology/physical_package_id", 0)
                write(cpu / f"cpu{i}/cache/index3/id", i // 4)
            hw = sys_root / "class/hwmon/hwmon3"
            for name, value in {"name": "k10temp", "temp1_label": "Tctl", "temp1_input": 70000,
                                "temp3_label": "Tccd1", "temp3_input": 64000,
                                "temp4_label": "Tccd2", "temp4_input": 58000}.items():
                write(hw / name, value)
            c = orbitop.CPU(str(sys_root))
            pkg, per_thread = c.temps()
            self.assertEqual(pkg, 70.0)
            self.assertEqual(per_thread, [64.0] * 4 + [58.0] * 4)
            self.assertEqual({t["type"] for t in c.threads}, {"C"})
            self.assertEqual([t["cluster"] for t in c.threads], [0, 0, 0, 0, 1, 1, 1, 1])


class ParsingTests(unittest.TestCase):
    def test_sizes_and_dpm(self):
        self.assertEqual(orbitop.parse_size("12 KiB"), 12 * 1024)
        self.assertEqual(orbitop.parse_size("3 MiB"), 3 * 2**20)
        self.assertEqual(orbitop.parse_size("4096"), 4096)
        self.assertEqual(orbitop.dpm_levels("0: 200Mhz\n1: 1800Mhz *\n"), ([200, 1800], 1800))
        self.assertEqual(orbitop.dpm_levels("S: 400Mhz *\n0: 500Mhz\n"), ([400, 500], 400))

    def test_script_names(self):
        self.assertEqual(orbitop.script_name(["python3", "-u", "/opt/app/server.py", "--x"]), "server.py")
        self.assertEqual(orbitop.script_name(["python3", "-m", "http.server"]), "http.server")
        self.assertIsNone(orbitop.script_name(["bash", "-c", "echo hi"]))


if __name__ == "__main__":
    unittest.main()

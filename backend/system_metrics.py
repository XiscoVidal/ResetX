"""Telemetría del sistema.

Un único hilo muestreador recoge todo en segundo plano (contadores PDH nativos,
NVML para GPUs NVIDIA y psutil) y la UI solo lee la última instantánea, así que
ninguna llamada desde JavaScript bloquea ni lanza procesos.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes

import psutil

from backend.utils import get_data_path, get_resource_path

CREATE_NO_WINDOW = 0x08000000
_HW_CACHE_FILE = os.path.join(get_data_path(), "hardware_cache.json")


# ───────────────────────── PDH (contadores de rendimiento) ─────────────────────────

class _PdhValue(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]


class _PdhItem(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _PdhValue)]


class _Pdh:
    FMT_DOUBLE = 0x00000200 | 0x00008000  # PDH_FMT_DOUBLE | PDH_FMT_NOCAP100
    MORE_DATA = 0x800007D2

    def __init__(self):
        self._dll = ctypes.WinDLL("pdh.dll")
        self._dll.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        self._dll.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        self._dll.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        self._dll.PdhGetFormattedCounterValue.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(_PdhValue)]
        self._dll.PdhGetFormattedCounterArrayW.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        for fn in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData",
                   "PdhGetFormattedCounterValue", "PdhGetFormattedCounterArrayW"):
            getattr(self._dll, fn).restype = wintypes.DWORD
        self._query = ctypes.c_void_p()
        if self._dll.PdhOpenQueryW(None, 0, ctypes.byref(self._query)) != 0:
            raise OSError("PdhOpenQuery")
        self._counters: dict[str, ctypes.c_void_p] = {}

    def add(self, key: str, path: str) -> None:
        handle = ctypes.c_void_p()
        if self._dll.PdhAddEnglishCounterW(self._query, path, 0, ctypes.byref(handle)) == 0:
            self._counters[key] = handle

    def collect(self) -> None:
        self._dll.PdhCollectQueryData(self._query)

    def value(self, key: str) -> float | None:
        handle = self._counters.get(key)
        if handle is None:
            return None
        val = _PdhValue()
        if self._dll.PdhGetFormattedCounterValue(handle, self.FMT_DOUBLE, None, ctypes.byref(val)) != 0:
            return None
        return val.doubleValue if val.CStatus in (0, 1) else None

    def array(self, key: str) -> list[tuple[str, float]]:
        handle = self._counters.get(key)
        if handle is None:
            return []
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        status = self._dll.PdhGetFormattedCounterArrayW(handle, self.FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), None)
        if status != self.MORE_DATA or not size.value:
            return []
        buf = (ctypes.c_byte * size.value)()
        if self._dll.PdhGetFormattedCounterArrayW(handle, self.FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), buf) != 0:
            return []
        items = ctypes.cast(buf, ctypes.POINTER(_PdhItem * count.value)).contents
        return [(it.szName, it.FmtValue.doubleValue) for it in items if it.FmtValue.CStatus in (0, 1)]


# ───────────────────────── NVML (GPUs NVIDIA, sin procesos) ─────────────────────────

class _NvUtil(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvMem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _Nvml:
    def __init__(self):
        path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll")
        self._lib = ctypes.WinDLL(path)
        if self._lib.nvmlInit_v2() != 0:
            raise OSError("nvmlInit")
        self._dev = ctypes.c_void_p()
        if self._lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self._dev)) != 0:
            raise OSError("nvmlDeviceGetHandleByIndex")

    def read(self) -> dict:
        out: dict = {}
        util = _NvUtil()
        if self._lib.nvmlDeviceGetUtilizationRates(self._dev, ctypes.byref(util)) == 0:
            out["percent"] = float(util.gpu)
        temp = ctypes.c_uint()
        if self._lib.nvmlDeviceGetTemperature(self._dev, 0, ctypes.byref(temp)) == 0:
            out["temp_c"] = float(temp.value)
        power = ctypes.c_uint()
        if self._lib.nvmlDeviceGetPowerUsage(self._dev, ctypes.byref(power)) == 0:
            out["power_w"] = power.value / 1000.0
        clock = ctypes.c_uint()
        if self._lib.nvmlDeviceGetClockInfo(self._dev, 0, ctypes.byref(clock)) == 0:
            out["clock_mhz"] = clock.value
        mem = _NvMem()
        if self._lib.nvmlDeviceGetMemoryInfo(self._dev, ctypes.byref(mem)) == 0 and mem.total:
            out["vram_used_gb"] = round(mem.used / 1024 ** 3, 1)
            out["vram_total_gb"] = round(mem.total / 1024 ** 3, 1)
        return out


# ───────────────────────── LibreHardwareMonitor (solo con admin) ─────────────────────────

class _Lhm:
    """CPU temp/consumo. Requiere admin (y el driver PawnIO en LHM >= 0.9.5)."""

    def __init__(self):
        import clr  # noqa: F401  (pythonnet)

        dll = os.path.join(get_resource_path(), "backend", "LHM", "LibreHardwareMonitorLib.dll")
        if not os.path.exists(dll):
            raise FileNotFoundError(dll)
        clr.AddReference(dll)
        from LibreHardwareMonitor import Hardware  # type: ignore

        self._pc = Hardware.Computer()
        self._pc.IsCpuEnabled = True
        self._pc.IsGpuEnabled = True
        self._pc.Open()

    def read(self) -> dict:
        out: dict = {}
        for hw in self._pc.Hardware:
            hw.Update()
            kind = str(hw.HardwareType)
            for s in hw.Sensors:
                if s.Value is None:
                    continue
                stype, name, val = str(s.SensorType), str(s.Name), float(s.Value)
                if kind == "Cpu":
                    if stype == "Temperature" and ("Package" in name or "Tctl" in name or "Core" in name) and val > 0:
                        out["cpu_temp_c"] = max(out.get("cpu_temp_c", 0), val)
                    elif stype == "Power" and "Package" in name:
                        out["cpu_power_w"] = val
                elif "Gpu" in kind:
                    if stype == "Temperature" and "Core" in name and val > 0:
                        out["gpu_temp_c"] = max(out.get("gpu_temp_c", 0), val)
                    elif stype == "Power" and "Board" not in name:
                        out["gpu_power_w"] = max(out.get("gpu_power_w", 0), val)
                    elif stype == "Load" and name == "GPU Core":
                        out["gpu_percent"] = val
        return out


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _gb(n: float) -> float:
    return round(n / 1024 ** 3, 1)


# ───────────────────────── Muestreador ─────────────────────────

class SystemMetrics:
    _lock = threading.Lock()
    _snapshot: dict = {}
    _thread: threading.Thread | None = None
    _active = True
    _wake = threading.Event()

    _hardware: dict | None = None
    _hardware_loading = False

    _power_plans_cache = None
    _power_plans_ready = threading.Event()

    # ---------- ciclo de vida ----------

    @classmethod
    def start(cls) -> None:
        if cls._thread is None:
            cls._thread = threading.Thread(target=cls._run, name="metrics", daemon=True)
            cls._thread.start()
        cls.get_hardware_specs()

    @classmethod
    def set_active(cls, active: bool) -> None:
        """Con el dashboard oculto se muestrea cada 5 s y sin procesos/discos."""
        cls._active = bool(active)
        if active:
            cls._wake.set()

    @classmethod
    def snapshot(cls) -> dict:
        with cls._lock:
            return dict(cls._snapshot)

    @classmethod
    def _run(cls) -> None:
        pdh = nvml = lhm = None
        try:
            pdh = _Pdh()
            pdh.add("cpu_perf", r"\Processor Information(_Total)\% Processor Performance")
            pdh.add("cpu_freq", r"\Processor Information(_Total)\Processor Frequency")
            pdh.add("gpu_engine", r"\GPU Engine(*engtype_3D)\Utilization Percentage")
            pdh.add("gpu_mem", r"\GPU Adapter Memory(*)\Dedicated Usage")
            pdh.collect()
        except Exception:
            pdh = None
        try:
            procs_pdh = _Pdh()
            procs_pdh.add("cpu", r"\Process(*)\% Processor Time")
            procs_pdh.add("mem", r"\Process(*)\Working Set - Private")
            procs_pdh.collect()
        except Exception:
            procs_pdh = None
        try:
            nvml = _Nvml()
        except Exception:
            nvml = None
        if _is_admin():
            try:
                lhm = _Lhm()
            except Exception:
                lhm = None

        psutil.cpu_percent(None)
        last_net, last_disk, last_t = psutil.net_io_counters(), psutil.disk_io_counters(), time.monotonic()
        tick = 0
        drives: dict = {}
        procs: list = []

        first = True
        while True:
            cls._wake.wait(0.25 if first else 1.0 if cls._active else 5.0)
            cls._wake.clear()
            first = False
            tick += 1
            try:
                now = time.monotonic()
                dt = max(now - last_t, 0.001)
                net, disk = psutil.net_io_counters(), psutil.disk_io_counters()
                if pdh:
                    pdh.collect()

                cpu = psutil.cpu_percent(None)
                vm = psutil.virtual_memory()
                snap: dict = {
                    "cpu": {"percent": round(cpu, 1)},
                    "ram": {"percent": vm.percent, "used_gb": _gb(vm.total - vm.available), "total_gb": _gb(vm.total)},
                    "net": {
                        "down_mbs": round(max(0, net.bytes_recv - last_net.bytes_recv) / dt / 1024 ** 2, 2),
                        "up_mbs": round(max(0, net.bytes_sent - last_net.bytes_sent) / dt / 1024 ** 2, 2),
                    },
                    "disk_io": {
                        "read_mbs": round(max(0, disk.read_bytes - last_disk.read_bytes) / dt / 1024 ** 2, 1) if disk and last_disk else 0,
                        "write_mbs": round(max(0, disk.write_bytes - last_disk.write_bytes) / dt / 1024 ** 2, 1) if disk and last_disk else 0,
                    },
                    "gpu": {},
                    "uptime_s": int(time.time() - psutil.boot_time()),
                }
                last_net, last_disk, last_t = net, disk, now

                if pdh:
                    perf, freq = pdh.value("cpu_perf"), pdh.value("cpu_freq")
                    if perf and freq:
                        snap["cpu"]["ghz"] = round(freq * perf / 100 / 1000, 2)
                    engines: dict[str, float] = {}
                    for name, val in pdh.array("gpu_engine"):
                        m = re.search(r"luid_(0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)", name or "")
                        if m:
                            engines[m.group(1)] = engines.get(m.group(1), 0.0) + val
                    if engines:
                        snap["gpu"]["percent"] = round(min(100.0, max(engines.values())), 1)
                    used = [v for _, v in pdh.array("gpu_mem")]
                    if used:
                        snap["gpu"]["vram_used_gb"] = _gb(max(used))

                if nvml:
                    try:
                        snap["gpu"].update(nvml.read())
                    except Exception:
                        pass
                if lhm and tick % 2 == 0:
                    try:
                        data = lhm.read()
                        if "cpu_temp_c" in data:
                            snap["cpu"]["temp_c"] = round(data["cpu_temp_c"])
                        if "cpu_power_w" in data:
                            snap["cpu"]["power_w"] = round(data["cpu_power_w"], 1)
                        if not nvml:
                            for k_src, k_dst in (("gpu_temp_c", "temp_c"), ("gpu_power_w", "power_w"), ("gpu_percent", "percent")):
                                if k_src in data:
                                    snap["gpu"][k_dst] = round(data[k_src], 1)
                    except Exception:
                        pass

                if cls._active or not drives:
                    if tick % 5 == 1 or not drives:
                        drives = cls._read_drives()
                    if tick % 3 == 1 and procs_pdh:
                        procs = cls._top_processes(procs_pdh)
                snap["drives"] = drives
                snap["processes"] = procs
                snap["score"] = cls._score(snap)

                with cls._lock:
                    cls._snapshot = snap
            except Exception:
                time.sleep(1)

    # ---------- piezas ----------

    @staticmethod
    def _read_drives() -> list[dict]:
        out = []
        kernel32 = ctypes.windll.kernel32
        mask = kernel32.GetLogicalDrives()
        kinds = {2: "USB", 3: "Local", 4: "Red", 6: "RAM"}
        for i in range(26):
            if not mask & (1 << i):
                continue
            root = f"{chr(65 + i)}:\\"
            dtype = kernel32.GetDriveTypeW(root)
            if dtype not in kinds:
                continue
            try:
                u = psutil.disk_usage(root)
            except Exception:
                continue
            if not u.total:
                continue
            label = ctypes.create_unicode_buffer(261)
            kernel32.GetVolumeInformationW(root, label, 261, None, None, None, None, 0)
            out.append({
                "letter": root[:2], "label": label.value, "kind": kinds[dtype],
                "percent": u.percent, "used_gb": _gb(u.used), "total_gb": _gb(u.total), "free_gb": _gb(u.free),
            })
        return out

    @staticmethod
    def _top_processes(pdh: _Pdh, limit: int = 7) -> list[dict]:
        """Agrupa por ejecutable (chrome#1, chrome#2… → chrome) usando contadores PDH."""
        pdh.collect()
        ncpu = psutil.cpu_count() or 1
        merged: dict[str, dict] = {}
        for name, val in pdh.array("cpu"):
            base = (name or "").split("#")[0]
            if base in ("_Total", "Idle", ""):
                continue
            row = merged.setdefault(base, {"name": base, "cpu": 0.0, "ram_mb": 0.0, "count": 0})
            row["cpu"] += val / ncpu
            row["count"] += 1
        for name, val in pdh.array("mem"):
            row = merged.get((name or "").split("#")[0])
            if row:
                row["ram_mb"] += val / 1024 ** 2
        top = sorted(merged.values(), key=lambda r: (round(r["cpu"], 1), r["ram_mb"]), reverse=True)[:limit]
        for r in top:
            r["cpu"] = round(r["cpu"], 1)
            r["ram_mb"] = round(r["ram_mb"])
        return top

    @staticmethod
    def _score(s: dict) -> int:
        score = 100
        cpu, ram = s["cpu"]["percent"], s["ram"]["percent"]
        score -= 15 if cpu > 85 else 6 if cpu > 60 else 0
        score -= 20 if ram > 90 else 10 if ram > 75 else 0
        sysdrive = os.environ.get("SystemDrive", "C:").upper()
        main = next((d for d in s.get("drives", []) if d["letter"] == sysdrive), None)
        if main:
            score -= 15 if main["percent"] > 92 else 5 if main["percent"] > 85 else 0
        temp = s["cpu"].get("temp_c")
        if temp:
            score -= 15 if temp > 90 else 8 if temp > 80 else 0
        days = s["uptime_s"] / 86400
        score -= 10 if days > 7 else 4 if days > 3 else 0
        return max(0, min(100, score))

    # ---------- hardware (cacheado en disco) ----------

    _HW_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$vram = @{}
Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}' | ForEach-Object {
  $p = Get-ItemProperty $_.PSPath
  $q = $p.'HardwareInformation.qwMemorySize'
  if ($q -and $p.DriverDesc) { $vram[$p.DriverDesc] = [uint64]$q }
}
$gpus = @(Get-CimInstance Win32_VideoController | Where-Object { $_.Name -notmatch 'Basic|Virtual|Parsec|Meta|Remote' } | ForEach-Object {
  [pscustomobject]@{ name = $_.Name; driver = $_.DriverVersion; pnp = $_.PNPDeviceID; vram = $vram[$_.Name]; ram = [uint64]$_.AdapterRAM }
})
$mem = @(Get-CimInstance Win32_PhysicalMemory | ForEach-Object {
  [pscustomobject]@{ cap = [uint64]$_.Capacity; speed = $_.ConfiguredClockSpeed; rated = $_.Speed; type = $_.SMBIOSMemoryType; part = "$($_.PartNumber)".Trim(); maker = $_.Manufacturer }
})
$disks = @(Get-CimInstance -Namespace root/Microsoft/Windows/Storage MSFT_PhysicalDisk | ForEach-Object {
  [pscustomobject]@{ name = $_.FriendlyName; size = [uint64]$_.Size; media = $_.MediaType; bus = $_.BusType }
})
$os = Get-CimInstance Win32_OperatingSystem
$bb = Get-CimInstance Win32_BaseBoard
[pscustomobject]@{
  cpu = [pscustomobject]@{ name = $cpu.Name; cores = $cpu.NumberOfCores; threads = $cpu.NumberOfLogicalProcessors; mhz = $cpu.MaxClockSpeed }
  gpus = $gpus; mem = $mem; disks = $disks
  os = [pscustomobject]@{ caption = $os.Caption; build = $os.BuildNumber }
  board = [pscustomobject]@{ maker = $bb.Manufacturer; product = $bb.Product }
} | ConvertTo-Json -Depth 4 -Compress
"""

    _GPU_BRANDS = {
        "1043": "ASUS", "1462": "MSI", "1458": "Gigabyte", "3842": "EVGA", "1DA2": "Sapphire",
        "148C": "PowerColor", "1682": "XFX", "1849": "ASRock", "19DA": "Zotac", "10B0": "Gainward",
        "1569": "Palit", "196E": "PNY", "7377": "Colorful", "1B4C": "KFA2",
    }
    _MEM_TYPES = {20: "DDR", 21: "DDR2", 24: "DDR3", 26: "DDR4", 29: "LPDDR3", 30: "LPDDR4", 34: "DDR5", 35: "LPDDR5"}

    @staticmethod
    def _short_maker(maker: str | None) -> str | None:
        if not maker:
            return None
        known = {"micro-star": "MSI", "asustek": "ASUS", "gigabyte": "Gigabyte", "asrock": "ASRock",
                 "hewlett": "HP", "dell": "Dell", "lenovo": "Lenovo", "acer": "Acer"}
        low = maker.lower()
        return next((v for k, v in known.items() if k in low), maker.replace("Co., Ltd.", "").replace("Inc.", "").strip(" ,."))

    @classmethod
    def get_hardware_specs(cls) -> dict:
        if cls._hardware is None:
            try:
                with open(_HW_CACHE_FILE, "r", encoding="utf-8") as f:
                    cls._hardware = json.load(f)
                    cls._hardware["cached"] = True
            except Exception:
                cls._hardware = {"loading": True}
        if not cls._hardware_loading and (cls._hardware.get("loading") or cls._hardware.get("cached")):
            cls._hardware_loading = True
            threading.Thread(target=cls._load_hardware, name="hw-specs", daemon=True).start()
        return cls._hardware

    @classmethod
    def _load_hardware(cls) -> None:
        try:
            raw = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", cls._HW_SCRIPT],
                capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=60,
            ).stdout.decode("utf-8", errors="replace").strip()
            data = json.loads(raw)
            specs = cls._format_hardware(data)
            cls._hardware = specs
            try:
                with open(_HW_CACHE_FILE, "w", encoding="utf-8") as f:
                    json.dump(specs, f, ensure_ascii=False)
            except Exception:
                pass
        except Exception:
            if cls._hardware.get("loading"):
                cls._hardware = {"error": True, "cpu": {"name": "No disponible"}, "gpu": {"name": "No disponible"}, "ram": {}}
        finally:
            cls._hardware_loading = False

    @staticmethod
    def _clean_cpu(name: str) -> str:
        name = re.sub(r"\((R|TM)\)", "", name or "", flags=re.I)
        name = re.sub(r"\s*CPU\s*@.*$", "", name)
        name = re.sub(r"\s+\d+-Core Processor", "", name)
        name = re.sub(r"\b\d{1,2}th Gen\s+", "", name)
        name = name.replace("Processor", "")
        return re.sub(r"\s+", " ", name).strip()

    @classmethod
    def _format_hardware(cls, d: dict) -> dict:
        cpu = d.get("cpu") or {}
        gpus = d.get("gpus") or []
        if isinstance(gpus, dict):
            gpus = [gpus]
        gpu = next((g for g in gpus if re.search(r"NVIDIA|AMD|Radeon|Arc", g.get("name") or "", re.I)), gpus[0] if gpus else {})
        gpu_name = (gpu.get("name") or "Desconocida").replace("NVIDIA GeForce ", "").replace("AMD Radeon ", "Radeon ").strip()
        m = re.search(r"SUBSYS_[0-9A-F]{4}([0-9A-F]{4})", gpu.get("pnp") or "", re.I)
        brand = cls._GPU_BRANDS.get(m.group(1).upper(), "") if m else ""
        if brand and not gpu_name.startswith(brand):
            gpu_name = f"{brand} {gpu_name}"
        vram = gpu.get("vram") or gpu.get("ram") or 0

        mem = d.get("mem") or []
        if isinstance(mem, dict):
            mem = [mem]
        total = sum(int(x.get("cap") or 0) for x in mem) or psutil.virtual_memory().total
        speed = max((int(x.get("speed") or 0) for x in mem), default=0)
        rated = max((int(x.get("rated") or 0) for x in mem), default=0)
        mtype = cls._MEM_TYPES.get(int(mem[0].get("type") or 0), "RAM") if mem else "RAM"
        sizes = [round(int(x.get("cap") or 0) / 1024 ** 3) for x in mem]
        layout = f"{len(sizes)}×{sizes[0]} GB" if sizes and len(set(sizes)) == 1 else " + ".join(f"{s} GB" for s in sizes)
        jedec = {"DDR4": 2666, "DDR5": 4800}.get(mtype)
        xmp = bool(jedec and max(speed, rated) > jedec)

        disks = d.get("disks") or []
        if isinstance(disks, dict):
            disks = [disks]
        bus = {17: "NVMe", 11: "SATA", 7: "USB", 8: "RAID", 10: "SAS"}
        media = {3: "HDD", 4: "SSD"}
        disk_list = [{
            "name": (x.get("name") or "Disco").strip(),
            "size_gb": round(int(x.get("size") or 0) / 1000 ** 3),
            "kind": "NVMe" if x.get("bus") == 17 else media.get(x.get("media"), bus.get(x.get("bus"), "Disco")),
        } for x in disks]

        os_info = d.get("os") or {}
        display = ""
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
                display = winreg.QueryValueEx(k, "DisplayVersion")[0]
        except Exception:
            pass
        caption = (os_info.get("caption") or "Windows").replace("Microsoft ", "")
        board = d.get("board") or {}

        return {
            "cpu": {
                "name": cls._clean_cpu(cpu.get("name") or "Desconocido"),
                "cores": cpu.get("cores"), "threads": cpu.get("threads"),
                "base_ghz": round((cpu.get("mhz") or 0) / 1000, 2) or None,
            },
            "gpu": {"name": gpu_name, "vram_gb": round(vram / 1024 ** 3) if vram else None, "driver": gpu.get("driver")},
            "ram": {"total_gb": round(total / 1024 ** 3), "type": mtype, "mhz": speed or rated or None, "layout": layout, "xmp": xmp},
            "disks": disk_list,
            "os": {"name": caption, "version": display, "build": os_info.get("build")},
            "board": " ".join(x for x in (cls._short_maker(board.get("maker")), board.get("product")) if x).strip() or None,
        }

    # ---------- planes de energía ----------

    @classmethod
    def _fetch_power_plans_worker(cls):
        try:
            out = subprocess.run(["powercfg", "/L"], capture_output=True, text=True, encoding="oem",
                                 errors="replace", creationflags=CREATE_NO_WINDOW, timeout=10).stdout
            plans, active = {}, None
            for line in out.splitlines():
                m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s+\((.+?)\)", line, re.I)
                if not m:
                    continue
                guid, name = m.group(1), m.group(2).strip()
                plans[name] = guid
                if line.rstrip().endswith("*"):
                    active = name
            cls._power_plans_cache = (plans, active)
        except Exception:
            cls._power_plans_cache = ({}, None)
        finally:
            cls._power_plans_ready.set()

    @classmethod
    def get_power_plans(cls):
        if cls._power_plans_cache is None:
            cls._power_plans_ready.clear()
            threading.Thread(target=cls._fetch_power_plans_worker, daemon=True).start()
            cls._power_plans_ready.wait(timeout=5.0)
        return cls._power_plans_cache or ({}, None)

    @classmethod
    def set_power_plan(cls, guid: str) -> bool:
        if not guid:
            return False
        r = subprocess.run(["powercfg", "/S", guid], creationflags=CREATE_NO_WINDOW, capture_output=True)
        cls._power_plans_cache = None
        return r.returncode == 0

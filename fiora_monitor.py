import ctypes
import threading
import time

MONITOR_TOOL_NAMES = {"get_system_status"}
MONITOR_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_system_status",
            "description": "Get live PC health stats: battery percentage, charging status, RAM usage, and CPU usage.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _ft_int(ft):
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def _sample_cpu(interval=0.2):
    k32 = ctypes.windll.kernel32
    i1, k1, u1 = _FILETIME(), _FILETIME(), _FILETIME()
    i2, k2, u2 = _FILETIME(), _FILETIME(), _FILETIME()
    if not k32.GetSystemTimes(ctypes.byref(i1), ctypes.byref(k1), ctypes.byref(u1)):
        return None
    time.sleep(interval)
    if not k32.GetSystemTimes(ctypes.byref(i2), ctypes.byref(k2), ctypes.byref(u2)):
        return None
    idle = _ft_int(i2) - _ft_int(i1)
    total = (_ft_int(k2) - _ft_int(k1)) + (_ft_int(u2) - _ft_int(u1))
    if total <= 0:
        return 0.0
    return round(max(0.0, min(100.0, (1.0 - idle / total) * 100.0)), 1)


def get_system_status(sample_cpu_sec=0.15):
    out = {}
    sps = _SYSTEM_POWER_STATUS()
    if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
        pct = sps.BatteryLifePercent & 0xFF
        ac = sps.ACLineStatus & 0xFF
        if pct <= 100:
            out["battery_percent"] = pct
            out["charging"] = (ac == 1)
        else:
            out["battery_percent"] = None
            out["charging"] = True

    ms = _MEMORYSTATUSEX()
    ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
        tot_gb = ms.ullTotalPhys / (1024 ** 3)
        used_gb = (ms.ullTotalPhys - ms.ullAvailPhys) / (1024 ** 3)
        out["ram_percent"] = int(ms.dwMemoryLoad)
        out["ram_used_gb"] = round(used_gb, 1)
        out["ram_total_gb"] = round(tot_gb, 1)

    cpu = _sample_cpu(sample_cpu_sec)
    if cpu is not None:
        out["cpu_percent"] = cpu
    return out


def execute_monitor_tool(fn_name, fn_args):
    if fn_name == "get_system_status":
        return get_system_status()
    return {"error": f"Unknown monitor tool: {fn_name}"}


_MONITOR_STARTED = False
_MONITOR_PAUSED = False


def set_monitor_paused(paused):
    global _MONITOR_PAUSED
    _MONITOR_PAUSED = bool(paused)


def start_pc_monitor(on_alert, should_speak=None):
    """Quietly watches battery (<15% unplugged), RAM (>92%), and sustained CPU (>95%)."""
    global _MONITOR_STARTED
    if _MONITOR_STARTED:
        return
    _MONITOR_STARTED = True

    def _loop():
        low_bat_warned = False
        last_ram_alert = 0.0
        last_cpu_alert = 0.0
        ram_streak = 0
        cpu_streak = 0

        while True:
            time.sleep(20.0)
            try:
                st = get_system_status(sample_cpu_sec=0.25)
                now = time.time()
                can_talk = (not _MONITOR_PAUSED) and (True if should_speak is None else bool(should_speak()))

                pct = st.get("battery_percent")
                charging = st.get("charging", True)
                if pct is not None:
                    if charging or pct > 22:
                        low_bat_warned = False
                    elif not charging and pct <= 15 and not low_bat_warned and can_talk:
                        low_bat_warned = True
                        on_alert(f"Heads up Farex, your battery is down to {pct} percent. Might want to plug in.")

                ram = st.get("ram_percent", 0)
                if ram >= 92:
                    ram_streak += 1
                    if ram_streak >= 2 and (now - last_ram_alert) > 900 and can_talk:
                        last_ram_alert = now
                        on_alert(f"Quick heads up, RAM is at {ram} percent?closing a few unused tabs might stop lag.")
                else:
                    ram_streak = 0

                cpu = st.get("cpu_percent", 0.0)
                if cpu >= 95.0:
                    cpu_streak += 1
                    if cpu_streak >= 3 and (now - last_cpu_alert) > 900 and can_talk:
                        last_cpu_alert = now
                        on_alert("Your CPU has been pegged near 100 percent for a minute straight?something's eating resources.")
                else:
                    cpu_streak = 0
            except Exception:
                pass

    threading.Thread(target=_loop, daemon=True).start()

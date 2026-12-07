"""Motor de optimizaciones de ResetX.

Los tweaks son declarativos: valores de registro y tipos de inicio de servicios
se escriben con ``winreg`` (sin lanzar PowerShell) y antes de cada cambio se
guarda el valor original exacto para que revertir deje el sistema como estaba.
Las acciones puntuales (limpieza, TRIM, DNS…) usan herramientas nativas.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import threading
import winreg
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

import psutil

from backend.utils import get_data_path

STATE_FILE = os.path.join(get_data_path(), "tweak_state.json")
_NO_WINDOW = subprocess.CREATE_NO_WINDOW
_WOW64 = winreg.KEY_WOW64_64KEY
_HIVES = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}
DWORD, SZ = winreg.REG_DWORD, winreg.REG_SZ

CATEGORIES = [
    ("privacy", "Privacidad"),
    ("performance", "Rendimiento"),
    ("gaming", "Gaming"),
    ("interface", "Interfaz"),
    ("network", "Red"),
    ("cleanup", "Limpieza y mantenimiento"),
]


@dataclass
class TweakResult:
    tweak_id: str
    status: str  # ok | error | skipped
    message: str = ""


def reg(path: str, name: str, value, kind: int = DWORD, default=None) -> dict:
    """Valor de registro. ``default`` es el valor de Windows (None = no existe)
    y solo se usa si no hay copia de seguridad (tweaks aplicados por versiones antiguas)."""
    return {"path": path, "name": name, "value": value, "kind": kind, "default": default}


def svc(name: str, start: int, default: int) -> dict:
    """Tipo de inicio de servicio: 2 automático, 3 manual, 4 deshabilitado."""
    return {"name": name, "start": start, "default": default}


_CDM = r"HKCU\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager"
_ADV = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
_GCS = r"HKCU\System\GameConfigStore"
_MM = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile"

TWEAKS: list[dict] = [
    # ── Privacidad ──
    {"id": "telemetry", "cat": "privacy", "label": "Bloquear telemetría",
     "desc": "Desactiva el servicio DiagTrack y fija la telemetría al mínimo por directiva.",
     "reg": [reg(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\DataCollection", "AllowTelemetry", 0)],
     "svc": [svc("DiagTrack", 4, 2), svc("dmwappushservice", 4, 3)]},
    {"id": "telemetry_extra", "cat": "privacy", "label": "Informes de errores off",
     "desc": "Desactiva Windows Error Reporting y el asistente de compatibilidad.",
     "svc": [svc("WerSvc", 4, 3), svc("PcaSvc", 4, 2)]},
    {"id": "ads_off", "cat": "privacy", "label": "Sin anuncios ni apps sugeridas",
     "desc": "ID de publicidad off y bloquea la instalación silenciosa de apps promocionadas.",
     "reg": [reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\AdvertisingInfo", "Enabled", 0, default=1),
             reg(_CDM, "SilentInstalledAppsEnabled", 0, default=1),
             reg(_CDM, "PreInstalledAppsEnabled", 0, default=1),
             reg(_CDM, "OemPreInstalledAppsEnabled", 0, default=1),
             reg(_ADV, "ShowSyncProviderNotifications", 0, default=1)]},
    {"id": "tips_suggestions", "cat": "privacy", "label": "Tips y sugerencias off",
     "desc": "Quita consejos, sugerencias del menú Inicio y la pantalla de bienvenida.",
     "reg": [reg(_CDM, "SubscribedContent-338388Enabled", 0, default=1),
             reg(_CDM, "SubscribedContent-338389Enabled", 0, default=1),
             reg(_CDM, "SubscribedContent-310093Enabled", 0, default=1),
             reg(_CDM, "SoftLandingEnabled", 0, default=1),
             reg(_CDM, "SystemPaneSuggestionsEnabled", 0, default=1)]},
    {"id": "copilot_off", "cat": "privacy", "label": "Desactivar Copilot",
     "desc": "Oculta y desactiva Windows Copilot para este usuario.",
     "reg": [reg(r"HKCU\Software\Policies\Microsoft\Windows\WindowsCopilot", "TurnOffWindowsCopilot", 1),
             reg(_ADV, "ShowCopilotButton", 0, default=1)]},
    {"id": "recall_off", "cat": "privacy", "label": "Desactivar Recall",
     "desc": "Impide que Windows guarde instantáneas de la pantalla (PC Copilot+).",
     "reg": [reg(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsAI", "DisableAIDataAnalysis", 1),
             reg(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsAI", "AllowRecallEnablement", 0)]},
    {"id": "bing_search_off", "cat": "privacy", "label": "Buscador sin Bing",
     "desc": "El buscador de Inicio solo busca en el equipo: más rápido y sin enviar lo que escribes.",
     "reg": [reg(r"HKCU\Software\Policies\Microsoft\Windows\Explorer", "DisableSearchBoxSuggestions", 1),
             reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Search", "BingSearchEnabled", 0)]},
    {"id": "activity_history_off", "cat": "privacy", "label": "Historial de actividad off",
     "desc": "No registra ni sube a Microsoft el historial de apps y documentos.",
     "reg": [reg(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\System", "EnableActivityFeed", 0),
             reg(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\System", "PublishUserActivities", 0),
             reg(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\System", "UploadUserActivities", 0)]},
    {"id": "delivery_opt", "cat": "privacy", "label": "Delivery Optimization off",
     "desc": "Windows Update deja de compartir actualizaciones P2P con otros equipos.",
     "reg": [reg(r"HKLM\SOFTWARE\Policies\Microsoft\Windows\DeliveryOptimization", "DODownloadMode", 0)]},

    # ── Rendimiento ──
    {"id": "power_plan", "cat": "performance", "label": "Plan Máximo rendimiento",
     "desc": "Crea y activa el plan Ultimate Performance (o Alto rendimiento si no existe).",
     "run": "_run_power_plan", "undo": "_undo_power_plan", "check": "_check_power_plan", "admin": False},
    {"id": "core_parking", "cat": "performance", "label": "Core parking off",
     "desc": "Mantiene todos los núcleos activos en el plan actual (enchufado).",
     "run": "_run_core_parking", "undo": "_undo_powercfg", "admin": False},
    {"id": "power_fine", "cat": "performance", "label": "Discos y USB sin suspensión",
     "desc": "Evita que discos y puertos USB se suspendan (enchufado). Útil contra microcortes.",
     "run": "_run_power_fine", "undo": "_undo_powercfg", "admin": False},
    {"id": "power_throttling", "cat": "performance", "label": "Power throttling off",
     "desc": "Windows no limita la CPU de apps en segundo plano. No recomendado en portátiles.",
     "risk": "medium",
     "reg": [reg(r"HKLM\SYSTEM\CurrentControlSet\Control\Power\PowerThrottling", "PowerThrottlingOff", 1)]},
    {"id": "visual_effects", "cat": "performance", "label": "Efectos visuales ligeros",
     "desc": "Sin transparencias ni animaciones de ventana y menús instantáneos.",
     "reg": [reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects", "VisualFXSetting", 3),
             reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "EnableTransparency", 0, default=1),
             reg(r"HKCU\Control Panel\Desktop\WindowMetrics", "MinAnimate", "0", SZ, default="1"),
             reg(r"HKCU\Control Panel\Desktop", "MenuShowDelay", "0", SZ, default="400")]},
    {"id": "background_apps", "cat": "performance", "label": "Apps en segundo plano off",
     "desc": "Las apps de la Store no se ejecutan en segundo plano.",
     "reg": [reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications", "GlobalUserDisabled", 1),
             reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Search", "BackgroundAppGlobalToggle", 0)]},
    {"id": "fast_startup", "cat": "performance", "label": "Inicio de apps sin retraso",
     "desc": "Quita la espera de 10 s que aplica Windows a los programas de inicio.",
     "reg": [reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Serialize", "StartupDelayInMSec", 0),
             reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Serialize", "WaitForIdleState", 0)]},
    {"id": "edge_boost_off", "cat": "performance", "label": "Edge sin precarga",
     "desc": "Edge deja de arrancar con Windows y de quedarse abierto en segundo plano.",
     "reg": [reg(r"HKLM\SOFTWARE\Policies\Microsoft\Edge", "StartupBoostEnabled", 0),
             reg(r"HKLM\SOFTWARE\Policies\Microsoft\Edge", "BackgroundModeEnabled", 0)]},
    {"id": "services", "cat": "performance", "label": "SysMain y Windows Search off",
     "desc": "Menos uso de disco en segundo plano. La búsqueda de archivos será más lenta.",
     "risk": "medium",
     "svc": [svc("SysMain", 4, 2), svc("WSearch", 4, 2)]},
    {"id": "auto_maintenance", "cat": "performance", "label": "Mantenimiento automático off",
     "desc": "Evita tareas de mantenimiento programadas que cargan el equipo.",
     "risk": "medium",
     "reg": [reg(r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Schedule\Maintenance", "MaintenanceDisabled", 1)]},
    {"id": "ntfs_optimize", "cat": "performance", "label": "NTFS sin último acceso",
     "desc": "NTFS deja de escribir la fecha de último acceso en cada lectura.",
     "run": "_run_ntfs", "undo": "_undo_ntfs", "admin": True},
    {"id": "hibernate_off", "cat": "performance", "label": "Desactivar hibernación",
     "desc": "Elimina hiberfil.sys (libera varios GB). Desactiva también el inicio rápido.",
     "run": "_run_hibernate_off", "undo": "_undo_hibernate_off", "check": "_check_hibernate_off", "admin": True},

    # ── Gaming ──
    {"id": "game_mode", "cat": "gaming", "label": "Modo Juego",
     "desc": "Activa el Modo Juego de Windows: prioriza el juego en primer plano.",
     "reg": [reg(r"HKCU\Software\Microsoft\GameBar", "AutoGameModeEnabled", 1),
             reg(r"HKCU\Software\Microsoft\GameBar", "AllowAutoGameMode", 1)]},
    {"id": "gaming", "cat": "gaming", "label": "Game DVR off",
     "desc": "Desactiva la grabación en segundo plano de Xbox Game Bar (cuesta FPS).",
     "reg": [reg(_GCS, "GameDVR_Enabled", 0, default=1),
             reg(r"HKCU\Software\Microsoft\Windows\CurrentVersion\GameDVR", "AppCaptureEnabled", 0, default=1)]},
    {"id": "hags", "cat": "gaming", "label": "Programación GPU por hardware",
     "desc": "Activa HAGS: menos latencia y CPU en juegos (GPU y driver compatibles).",
     "restart": True,
     "reg": [reg(r"HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "HwSchMode", 2)]},
    {"id": "mmcss", "cat": "gaming", "label": "Prioridad multimedia a juegos",
     "desc": "MMCSS da más prioridad de CPU/GPU a los juegos y quita el límite de red.",
     "reg": [reg(_MM, "SystemResponsiveness", 10, default=20),
             reg(_MM, "NetworkThrottlingIndex", 0xFFFFFFFF, default=10),
             reg(_MM + r"\Tasks\Games", "GPU Priority", 8),
             reg(_MM + r"\Tasks\Games", "Priority", 6, default=2),
             reg(_MM + r"\Tasks\Games", "Scheduling Category", "High", SZ, default="Medium"),
             reg(_MM + r"\Tasks\Games", "SFIO Priority", "High", SZ, default="Normal")]},
    {"id": "mouse_precision", "cat": "gaming", "label": "Ratón 1:1 sin aceleración",
     "desc": "Desactiva 'Mejorar precisión del puntero'. Se aplica al instante.",
     "reg": [reg(r"HKCU\Control Panel\Mouse", "MouseSpeed", "0", SZ, default="1"),
             reg(r"HKCU\Control Panel\Mouse", "MouseThreshold1", "0", SZ, default="6"),
             reg(r"HKCU\Control Panel\Mouse", "MouseThreshold2", "0", SZ, default="10")],
     "after": "_apply_mouse"},
    {"id": "fullscreen_opt", "cat": "gaming", "label": "Pantalla completa exclusiva",
     "desc": "Desactiva las optimizaciones de pantalla completa de Windows.",
     "reg": [reg(_GCS, "GameDVR_FSEBehaviorMode", 2),
             reg(_GCS, "GameDVR_FSEBehavior", 2),
             reg(_GCS, "GameDVR_HonorUserFSEBehaviorMode", 1),
             reg(_GCS, "GameDVR_DXGIHonorFSEWindowsCompatible", 1)]},
    {"id": "windowed_opt", "cat": "gaming", "label": "Optimizar juegos en ventana",
     "desc": "Modelo flip para juegos en ventana/sin bordes: menos latencia, VRR y HDR.",
     "reg": [reg(r"HKCU\Software\Microsoft\DirectX\UserGpuPreferences", "DirectXUserGlobalSettings",
                 "SwapEffectUpgradeEnable=1;", SZ)]},
    {"id": "vbs", "cat": "gaming", "label": "Desactivar VBS / HVCI",
     "desc": "Puede subir FPS en CPUs antiguas a cambio de menos seguridad. WSL2 y Hyper-V siguen funcionando.",
     "risk": "high", "restart": True,
     "reg": [reg(r"HKLM\SYSTEM\CurrentControlSet\Control\DeviceGuard", "EnableVirtualizationBasedSecurity", 0),
             reg(r"HKLM\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity", "Enabled", 0)]},

    # ── Interfaz ──
    {"id": "classic_context_menu", "cat": "interface", "label": "Menú contextual clásico",
     "desc": "Recupera el menú del botón derecho completo de Windows 10 (sin 'Mostrar más opciones').",
     "reg": [reg(r"HKCU\Software\Classes\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}\InprocServer32", "", "", SZ)],
     "explorer": True},
    {"id": "file_extensions", "cat": "interface", "label": "Mostrar extensiones",
     "desc": "El Explorador muestra .exe, .pdf, .zip… Evita abrir archivos disfrazados.",
     "reg": [reg(_ADV, "HideFileExt", 0, default=1)], "explorer": True},
    {"id": "hidden_files", "cat": "interface", "label": "Mostrar archivos ocultos",
     "desc": "El Explorador muestra archivos y carpetas ocultos.",
     "reg": [reg(_ADV, "Hidden", 1, default=2)], "explorer": True},
    {"id": "explorer_this_pc", "cat": "interface", "label": "Explorador abre 'Este equipo'",
     "desc": "El Explorador se abre en Este equipo en lugar de Inicio.",
     "reg": [reg(_ADV, "LaunchTo", 1)], "explorer": True},
    {"id": "end_task_taskbar", "cat": "interface", "label": "'Finalizar tarea' en la barra",
     "desc": "Añade Finalizar tarea al clic derecho de la barra de tareas (Windows 11).",
     "reg": [reg(_ADV + r"\TaskbarDeveloperSettings", "TaskbarEndTask", 1)]},
    {"id": "widgets_off", "cat": "interface", "label": "Widgets off",
     "desc": "Desactiva el panel de widgets y noticias de la barra de tareas.",
     "reg": [reg(r"HKLM\SOFTWARE\Policies\Microsoft\Dsh", "AllowNewsAndInterests", 0)], "explorer": True},
    {"id": "sticky_keys_off", "cat": "interface", "label": "Sin teclas especiales",
     "desc": "Pulsar 5 veces Shift ya no abre Teclas especiales (molesto en juegos).",
     "reg": [reg(r"HKCU\Control Panel\Accessibility\StickyKeys", "Flags", "506", SZ, default="510"),
             reg(r"HKCU\Control Panel\Accessibility\ToggleKeys", "Flags", "58", SZ, default="62"),
             reg(r"HKCU\Control Panel\Accessibility\Keyboard Response", "Flags", "122", SZ, default="126")]},

    # ── Red ──
    {"id": "tcp_optimize", "cat": "network", "label": "TCP baja latencia",
     "desc": "Desactiva el algoritmo de Nagle en tus adaptadores: menos ping en juegos online.",
     "reg_fn": "_nagle_ops"},
    {"id": "dns_custom", "cat": "network", "label": "DNS Cloudflare + Google",
     "desc": "Usa 1.1.1.1 y 8.8.8.8 en el adaptador activo. Revertir vuelve al DNS anterior.",
     "run": "_run_dns", "undo": "_undo_dns", "admin": True},
    {"id": "network", "cat": "network", "label": "Reparar red", "kind": "action",
     "desc": "Vacía la caché DNS y reinicia Winsock. Útil si la conexión falla.",
     "run": "_run_network", "admin": True, "restart": True},

    # ── Limpieza y mantenimiento ──
    {"id": "restore_point", "cat": "cleanup", "label": "Punto de restauración", "kind": "action",
     "desc": "Crea un punto de restauración antes de tocar nada. Recomendado.",
     "run": "_run_restore_point", "admin": True},
    {"id": "temp", "cat": "cleanup", "label": "Limpiar temporales", "kind": "action",
     "desc": "Vacía temporales, caché de Windows Update y la papelera. Muestra el espacio liberado.",
     "run": "_run_temp", "admin": False},
    {"id": "standby_ram", "cat": "cleanup", "label": "Liberar RAM en standby", "kind": "action",
     "desc": "Vacía la lista standby de memoria. Útil antes de jugar si notas tirones.",
     "run": "_run_standby", "admin": True},
    {"id": "disk_optimize", "cat": "cleanup", "label": "Optimizar discos", "kind": "action",
     "desc": "TRIM en SSD y desfragmentación en HDD según el tipo de cada unidad.",
     "run": "_run_disk_optimize", "admin": True},
    {"id": "dism_cleanup", "cat": "cleanup", "label": "Limpiar componentes de Windows", "kind": "action",
     "desc": "Elimina versiones antiguas de actualizaciones (WinSxS). Puede tardar varios minutos.",
     "run": "_run_dism", "admin": True},
]

PRESETS = {
    "recommended": {
        "label": "Recomendado",
        "desc": "Seguro para cualquier PC",
        "ids": ["restore_point", "telemetry", "ads_off", "tips_suggestions", "bing_search_off", "copilot_off",
                "delivery_opt", "edge_boost_off", "fast_startup", "game_mode", "gaming", "file_extensions",
                "sticky_keys_off", "temp"],
    },
    "gaming": {
        "label": "Gaming",
        "desc": "Máximos FPS y mínima latencia",
        "ids": ["restore_point", "power_plan", "core_parking", "game_mode", "gaming", "hags", "mmcss",
                "mouse_precision", "fullscreen_opt", "windowed_opt", "background_apps", "tcp_optimize",
                "sticky_keys_off", "standby_ram"],
    },
    "privacy": {
        "label": "Privacidad",
        "desc": "Menos datos enviados a Microsoft",
        "ids": ["restore_point", "telemetry", "telemetry_extra", "ads_off", "tips_suggestions", "copilot_off",
                "recall_off", "bing_search_off", "activity_history_off", "delivery_opt"],
    },
}

_BY_ID = {t["id"]: t for t in TWEAKS}
for _t in TWEAKS:
    _t.setdefault("kind", "toggle")
    _t.setdefault("risk", "safe")
    _t.setdefault("restart", False)
    if "admin" not in _t:
        _t["admin"] = bool(_t.get("svc")) or any(r["path"].startswith("HKLM") for r in _t.get("reg", [])) \
            or bool(_t.get("reg_fn"))
    _t["revertable"] = _t["kind"] != "action" and bool(_t.get("reg") or _t.get("svc") or _t.get("reg_fn") or _t.get("undo"))

TWEAK_ORDER = [t["id"] for t in TWEAKS]
TWEAK_META = {t["id"]: {"label": t["label"], "admin": t["admin"], "revertable": t["revertable"]} for t in TWEAKS}
REVERTABLE = {t["id"] for t in TWEAKS if t["revertable"]}


# ─────────────────────────── registro ───────────────────────────

def _split(path: str):
    hive, sub = path.split("\\", 1)
    return _HIVES[hive], sub


def _reg_read(path: str, name: str):
    h, sub = _split(path)
    try:
        with winreg.OpenKey(h, sub, 0, winreg.KEY_READ | _WOW64) as k:
            value, kind = winreg.QueryValueEx(k, name)
            return True, value, kind
    except OSError:
        return False, None, None


def _key_exists(h, sub: str) -> bool:
    try:
        winreg.OpenKey(h, sub, 0, winreg.KEY_READ | _WOW64).Close()
        return True
    except OSError:
        return False


def _reg_write(path: str, name: str, value, kind: int) -> Optional[str]:
    """Escribe el valor y devuelve la primera clave que hubo que crear (para borrarla al revertir)."""
    h, sub = _split(path)
    created = None
    parts = sub.split("\\")
    for i in range(1, len(parts) + 1):
        partial = "\\".join(parts[:i])
        if not _key_exists(h, partial):
            created = path.split("\\", 1)[0] + "\\" + partial
            break
    with winreg.CreateKeyEx(h, sub, 0, winreg.KEY_SET_VALUE | _WOW64) as k:
        winreg.SetValueEx(k, name, 0, kind, value)
    return created


def _reg_delete_value(path: str, name: str):
    h, sub = _split(path)
    try:
        with winreg.OpenKey(h, sub, 0, winreg.KEY_SET_VALUE | _WOW64) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def _reg_delete_tree(path: str):
    h, sub = _split(path)
    try:
        with winreg.OpenKey(h, sub, 0, winreg.KEY_READ | _WOW64) as k:
            children = []
            i = 0
            while True:
                try:
                    children.append(winreg.EnumKey(k, i))
                    i += 1
                except OSError:
                    break
        for child in children:
            _reg_delete_tree(path + "\\" + child)
        winreg.DeleteKeyEx(h, sub, _WOW64)
    except FileNotFoundError:
        pass


def _svc_path(name: str) -> str:
    return rf"HKLM\SYSTEM\CurrentControlSet\Services\{name}"


def _run(args: list[str], timeout: int = 120) -> tuple[bool, str]:
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="oem", errors="replace",
                           timeout=timeout, creationflags=_NO_WINDOW)
        return r.returncode == 0, ((r.stdout or "") + (r.stderr or "")).strip()
    except Exception as e:
        return False, str(e)


def _powershell(script: str, timeout: int = 120) -> tuple[bool, str]:
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout)


def _broadcast_settings():
    try:
        res = ctypes.c_size_t()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Policy", 0x0002, 1000, ctypes.byref(res))
    except Exception:
        pass


def _dir_size_and_clean(path: str) -> int:
    freed = 0
    try:
        entries = list(os.scandir(path))
    except OSError:
        return 0
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False):
                size = sum(
                    os.path.getsize(os.path.join(root, f))
                    for root, _, files in os.walk(e.path) for f in files
                    if os.path.exists(os.path.join(root, f))
                )
                shutil.rmtree(e.path, ignore_errors=True)
                if not os.path.exists(e.path):
                    freed += size
            else:
                size = e.stat(follow_symlinks=False).st_size
                os.remove(e.path)
                freed += size
        except OSError:
            continue
    return freed


class OptimizationEngine:
    def __init__(
        self,
        callback_log: Optional[Callable] = None,
        on_progress: Optional[Callable] = None,
        on_tweak_status: Optional[Callable] = None,
        on_tweak_result: Optional[Callable] = None,
        on_done: Optional[Callable] = None,
    ):
        self.callback_log = callback_log
        self.on_progress = on_progress
        self.on_tweak_status = on_tweak_status
        self.on_tweak_result = on_tweak_result
        self.on_done = on_done
        self._lock = threading.Lock()

    def log(self, message: str):
        if self.callback_log:
            self.callback_log(message)

    @staticmethod
    def is_admin() -> bool:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    # ── estado persistente ──

    def _load_state(self) -> dict:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_state(self, state: dict):
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, STATE_FILE)

    def _mark_applied(self, tweak_id: str, backup: dict):
        with self._lock:
            state = self._load_state()
            state[tweak_id] = {"applied_at": datetime.now(timezone.utc).isoformat(), "backup": backup, "v": 2}
            self._save_state(state)

    def _mark_reverted(self, tweak_id: str):
        with self._lock:
            state = self._load_state()
            state.pop(tweak_id, None)
            self._save_state(state)

    def _backup(self, tweak_id: str) -> dict:
        entry = self._load_state().get(tweak_id, {})
        return entry.get("backup", {}) if entry.get("v") == 2 else {}

    # ── detección del estado real ──

    def _reg_ops(self, t: dict) -> list[dict]:
        if t.get("reg_fn"):
            return getattr(self, t["reg_fn"])()
        return t.get("reg", [])

    def is_active(self, t: dict, state: dict) -> bool:
        if t["kind"] == "action":
            return False
        if t.get("check"):
            return getattr(self, t["check"])()
        ops, services = self._reg_ops(t), t.get("svc", [])
        if not ops and not services:
            return t["id"] in state
        for op in ops:
            exists, value, _ = _reg_read(op["path"], op["name"])
            if not exists or value != op["value"]:
                return False
        for s in services:
            exists, value, _ = _reg_read(_svc_path(s["name"]), "Start")
            if exists and value != s["start"]:
                return False
        return True

    def get_applied_tweaks(self) -> list[str]:
        state = self._load_state()
        return [t["id"] for t in TWEAKS if self.is_active(t, state)]

    def get_tweaks(self) -> list[dict]:
        state = self._load_state()
        out = []
        for t in TWEAKS:
            out.append({
                "id": t["id"], "label": t["label"], "desc": t["desc"], "cat": t["cat"],
                "kind": t["kind"], "risk": t["risk"], "admin": t["admin"], "restart": t["restart"],
                "revertable": t["revertable"], "applied": self.is_active(t, state),
            })
        return out

    # ── aplicar / revertir ──

    def _status(self, tweak_id: str, status: str):
        if self.on_tweak_status:
            self.on_tweak_status(tweak_id, status)

    def _result(self, result: TweakResult):
        tag = {"ok": "[OK]", "error": "[ERROR]", "skipped": "[WARN]"}.get(result.status, "")
        label = _BY_ID.get(result.tweak_id, {}).get("label", result.tweak_id)
        self.log(f" {tag} {label}" + (f" — {result.message}" if result.message else ""))
        if self.on_tweak_result:
            self.on_tweak_result(result)
        self._status(result.tweak_id, result.status)

    def _apply(self, t: dict) -> TweakResult:
        tid = t["id"]
        self._status(tid, "running")
        if t["admin"] and not self.is_admin():
            return TweakResult(tid, "skipped", "Requiere ejecutar ResetX como administrador")
        try:
            backup: dict = self._backup(tid)
            reg_backup = backup.get("reg") or []
            ops = self._reg_ops(t)
            if not reg_backup:
                for op in ops:
                    exists, value, kind = _reg_read(op["path"], op["name"])
                    reg_backup.append({"path": op["path"], "name": op["name"], "existed": exists,
                                       "value": value, "kind": kind, "created": None})
            written = []
            try:
                for op in ops:
                    created = _reg_write(op["path"], op["name"], op["value"], op["kind"])
                    b = next((b for b in reg_backup if b["path"] == op["path"] and b["name"] == op["name"]), None)
                    if b is not None and b.get("created") is None:
                        b["created"] = created
                    written.append(b)
            except OSError:
                for b in written:
                    if b is None:
                        continue
                    if b["existed"]:
                        _reg_write(b["path"], b["name"], b["value"], b["kind"])
                    else:
                        _reg_delete_value(b["path"], b["name"])
                raise
            svc_backup = backup.get("svc") or {}
            for s in t.get("svc", []):
                exists, value, _ = _reg_read(_svc_path(s["name"]), "Start")
                if not exists:
                    continue
                svc_backup.setdefault(s["name"], value)
                _reg_write(_svc_path(s["name"]), "Start", s["start"], DWORD)
                if s["start"] == 4:
                    _run(["sc.exe", "stop", s["name"]], timeout=20)
            message = ""
            extra = {}
            if t.get("run"):
                ok, message, extra = getattr(self, t["run"])(backup.get("extra") or {})
                if not ok:
                    return TweakResult(tid, "error", message)
            if t.get("after"):
                getattr(self, t["after"])(True)
            if t.get("explorer"):
                _broadcast_settings()
            if t["kind"] != "action":
                self._mark_applied(tid, {"reg": reg_backup, "svc": svc_backup, "extra": extra})
            if t["restart"] and not message:
                message = "Requiere reiniciar"
            elif t.get("explorer") and not message:
                message = "Reinicia el Explorador para verlo"
            return TweakResult(tid, "ok", message)
        except PermissionError:
            return TweakResult(tid, "error", "Windows bloquea este cambio (acceso denegado)")
        except Exception as e:
            return TweakResult(tid, "error", str(e))

    def _revert(self, t: dict) -> TweakResult:
        tid = t["id"]
        self._status(tid, "running")
        if t["admin"] and not self.is_admin():
            return TweakResult(tid, "skipped", "Requiere ejecutar ResetX como administrador")
        try:
            backup = self._backup(tid)
            reg_backup = backup.get("reg")
            if reg_backup:
                created_keys = []
                for b in reg_backup:
                    if b["existed"]:
                        _reg_write(b["path"], b["name"], b["value"], b["kind"])
                    else:
                        _reg_delete_value(b["path"], b["name"])
                    if b.get("created"):
                        created_keys.append(b["created"])
                for key in sorted(set(created_keys), key=len, reverse=True):
                    _reg_delete_tree(key)
            else:
                for op in self._reg_ops(t):
                    if op["default"] is None:
                        _reg_delete_value(op["path"], op["name"])
                    else:
                        _reg_write(op["path"], op["name"], op["default"], op["kind"])
            svc_backup = backup.get("svc") or {}
            for s in t.get("svc", []):
                start = svc_backup.get(s["name"], s["default"])
                if _reg_read(_svc_path(s["name"]), "Start")[0]:
                    _reg_write(_svc_path(s["name"]), "Start", start, DWORD)
                    if start == 2:
                        _run(["sc.exe", "start", s["name"]], timeout=20)
            if t.get("undo"):
                ok, msg = getattr(self, t["undo"])(backup.get("extra") or {}, t)
                if not ok:
                    return TweakResult(tid, "error", msg)
            if t.get("after"):
                getattr(self, t["after"])(False)
            if t.get("explorer"):
                _broadcast_settings()
            self._mark_reverted(tid)
            return TweakResult(tid, "ok", "Revertido")
        except PermissionError:
            return TweakResult(tid, "error", "Acceso denegado al revertir")
        except Exception as e:
            return TweakResult(tid, "error", str(e))

    def _batch(self, ids: list[str], fn, intro: str, outro: str):
        def worker():
            todo = [_BY_ID[i] for i in TWEAK_ORDER if i in ids]
            total, results = len(todo), []
            try:
                self.log(intro)
                for n, t in enumerate(todo):
                    if self.on_progress:
                        self.on_progress(n, total, t["id"], t["label"])
                    r = fn(t)
                    self._result(r)
                    results.append(r)
                ok = sum(1 for r in results if r.status == "ok")
                self.log(f"{'[OK]' if ok == total else '[WARN]'} {outro}: {ok}/{total} correctos.")
                if any(_BY_ID[r.tweak_id]["restart"] for r in results if r.status == "ok"):
                    self.log("    Algunos cambios se aplican tras reiniciar el equipo.")
            except Exception as e:
                self.log(f"[ERROR] Proceso interrumpido: {e}")
            finally:
                if self.on_progress:
                    self.on_progress(total, total, "", "")
                if self.on_done:
                    self.on_done(results)
        threading.Thread(target=worker, daemon=True).start()

    def optimize_all(self, options: dict):
        ids = [k for k, v in options.items() if v and k in _BY_ID]
        self._batch(ids, self._apply, "[+] Aplicando optimizaciones…", "Completado")

    def revert_tweaks(self, tweak_ids: list[str]):
        ids = [i for i in tweak_ids if i in REVERTABLE]
        self._batch(ids, self._revert, "[+] Revirtiendo cambios…", "Reversión completada")

    # ─────────────────────────── handlers ───────────────────────────

    def _nagle_ops(self) -> list[dict]:
        base = r"HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
        h, sub = _split(base)
        ops = []
        try:
            with winreg.OpenKey(h, sub, 0, winreg.KEY_READ | _WOW64) as k:
                i = 0
                while True:
                    try:
                        guid = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    path = base + "\\" + guid
                    has_ip = any(
                        (lambda r: r[0] and r[1] and r[1] not in ("0.0.0.0", ["0.0.0.0"], [""]))(_reg_read(path, n))
                        for n in ("DhcpIPAddress", "IPAddress")
                    )
                    if has_ip:
                        ops.append(reg(path, "TcpAckFrequency", 1))
                        ops.append(reg(path, "TCPNoDelay", 1))
        except OSError:
            pass
        return ops

    @staticmethod
    def _apply_mouse(enable: bool):
        arr = (ctypes.c_int * 3)(*((0, 0, 0) if enable else (6, 10, 1)))
        ctypes.windll.user32.SystemParametersInfoW(0x0004, 0, arr, 0x03)

    @staticmethod
    def _powercfg_get(sub: str, setting: str) -> Optional[tuple[int, int]]:
        ok, out = _run(["powercfg", "/qh", "SCHEME_CURRENT", sub, setting], timeout=15)
        values = re.findall(r":\s*0x([0-9a-fA-F]{8})\s*$", out, re.M)
        if len(values) < 2:
            return None
        return int(values[-2], 16), int(values[-1], 16)

    def _powercfg_set(self, settings: list[tuple[str, str, int]], extra: dict) -> tuple[bool, str, dict]:
        saved = dict(extra.get("powercfg") or {})
        for sub, setting, value in settings:
            key = f"{sub}|{setting}"
            if key not in saved:
                cur = self._powercfg_get(sub, setting)
                if cur:
                    saved[key] = cur[0]
            ok, out = _run(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", sub, setting, str(value)], timeout=15)
            if not ok:
                return False, out[:120] or "powercfg falló", {}
        _run(["powercfg", "/setactive", "SCHEME_CURRENT"], timeout=15)
        return True, "", {"powercfg": saved}

    def _undo_powercfg(self, extra: dict, t: dict) -> tuple[bool, str]:
        defaults = {"SUB_PROCESSOR|CPMINCORES": 10, "SUB_DISK|DISKIDLE": 1200,
                    "2a737441-1930-4402-8d77-b2bebba308a3|48e6b7a6-50f5-4782-a5d4-53bb8f07e226": 1}
        keys = {"core_parking": ["SUB_PROCESSOR|CPMINCORES"],
                "power_fine": ["SUB_DISK|DISKIDLE",
                               "2a737441-1930-4402-8d77-b2bebba308a3|48e6b7a6-50f5-4782-a5d4-53bb8f07e226"]}[t["id"]]
        saved = extra.get("powercfg") or {}
        for key in keys:
            sub, setting = key.split("|")
            _run(["powercfg", "/setacvalueindex", "SCHEME_CURRENT", sub, setting,
                  str(saved.get(key, defaults[key]))], timeout=15)
        _run(["powercfg", "/setactive", "SCHEME_CURRENT"], timeout=15)
        return True, ""

    def _run_core_parking(self, extra):
        return self._powercfg_set([("SUB_PROCESSOR", "CPMINCORES", 100)], extra)

    def _run_power_fine(self, extra):
        return self._powercfg_set([
            ("SUB_DISK", "DISKIDLE", 0),
            ("2a737441-1930-4402-8d77-b2bebba308a3", "48e6b7a6-50f5-4782-a5d4-53bb8f07e226", 0),
        ], extra)

    def _run_power_plan(self, extra):
        guid_re = r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
        _, out = _run(["powercfg", "/getactivescheme"], timeout=15)
        m = re.search(guid_re, out, re.I)
        previous = extra.get("previous") or (m.group(1) if m else "381b4222-f694-41f0-9685-ff5bb260df2e")
        _, plans = _run(["powercfg", "/l"], timeout=15)
        target = None
        for line in plans.splitlines():
            if re.search(r"ultimate|m[aá]ximo rendimiento", line, re.I):
                mm = re.search(guid_re, line, re.I)
                if mm:
                    target = mm.group(1)
                    break
        if not target:
            ok, out = _run(["powercfg", "-duplicatescheme", "e9a42b02-d5df-448d-aa00-03f14749eb61"], timeout=15)
            mm = re.search(guid_re, out, re.I) if ok else None
            target = mm.group(1) if mm else "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
        ok, out = _run(["powercfg", "/setactive", target], timeout=15)
        if not ok:
            return False, out[:120] or "No se pudo activar el plan", {}
        return True, "Plan activado", {"previous": previous}

    @staticmethod
    def _check_power_plan() -> bool:
        _, out = _run(["powercfg", "/getactivescheme"], timeout=10)
        return bool(re.search(r"ultimate|m[aá]ximo rendimiento|e9a42b02-d5df-448d-aa00-03f14749eb61", out, re.I))

    @staticmethod
    def _check_hibernate_off() -> bool:
        exists, value, _ = _reg_read(r"HKLM\SYSTEM\CurrentControlSet\Control\Power", "HibernateEnabled")
        return exists and value == 0

    def _undo_power_plan(self, extra, _t):
        ok, out = _run(["powercfg", "/setactive", extra.get("previous") or "381b4222-f694-41f0-9685-ff5bb260df2e"], 15)
        return ok, out[:120]

    def _run_ntfs(self, extra):
        prev = extra.get("previous")
        if prev is None:
            _, out = _run(["fsutil", "behavior", "query", "disablelastaccess"], 15)
            m = re.search(r"=\s*(\d+)", out)
            prev = int(m.group(1)) if m else 2
        ok, out = _run(["fsutil", "behavior", "set", "disablelastaccess", "1"], 15)
        return ok, "" if ok else out[:120], {"previous": prev}

    def _undo_ntfs(self, extra, _t):
        ok, out = _run(["fsutil", "behavior", "set", "disablelastaccess", str(extra.get("previous", 2))], 15)
        return ok, out[:120]

    def _run_hibernate_off(self, extra):
        hib = os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "hiberfil.sys")
        try:
            size = os.path.getsize(hib)
        except OSError:
            size = 0
        ok, out = _run(["powercfg", "/hibernate", "off"], 15)
        msg = f"{size / 1024 ** 3:.1f} GB liberados" if size else ""
        return ok, msg if ok else out[:120], {}

    def _undo_hibernate_off(self, _extra, _t):
        ok, out = _run(["powercfg", "/hibernate", "on"], 15)
        return ok, out[:120]

    _DNS_SCRIPT = (
        "$r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object RouteMetric | "
        "Select-Object -First 1; if (-not $r) { 'NO_ADAPTER'; exit }; $i = $r.InterfaceIndex; "
        "$c = Get-DnsClientServerAddress -InterfaceIndex $i -AddressFamily IPv4; "
        "$k = 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters\\Interfaces\\' + "
        "(Get-NetAdapter -InterfaceIndex $i).InterfaceGuid; "
        "$static = (Get-ItemProperty $k -Name NameServer -ErrorAction SilentlyContinue).NameServer; "
        "Set-DnsClientServerAddress -InterfaceIndex $i -ServerAddresses @('1.1.1.1','8.8.8.8','1.0.0.1','8.8.4.4'); "
        "Clear-DnsClientCache; 'OK|' + $i + '|' + $static"
    )

    def _run_dns(self, extra):
        ok, out = _powershell(self._DNS_SCRIPT, 60)
        line = next((ln for ln in out.splitlines() if ln.startswith("OK|")), "")
        if not line:
            return False, "No hay adaptador con conexión" if "NO_ADAPTER" in out else (out[:120] or "Error"), {}
        _, idx, static = (line.split("|") + [""])[:3]
        if extra.get("ifIndex"):
            idx, static = extra["ifIndex"], extra.get("static", "")
        return True, "DNS 1.1.1.1 / 8.8.8.8 activos", {"ifIndex": idx, "static": static}

    def _undo_dns(self, extra, _t):
        idx = extra.get("ifIndex")
        if not idx:
            script = ("Get-NetAdapter | Where-Object Status -eq 'Up' | ForEach-Object { "
                      "Set-DnsClientServerAddress -InterfaceIndex $_.ifIndex -ResetServerAddresses }")
        elif extra.get("static"):
            servers = ",".join(f"'{s}'" for s in re.split(r"[,\s]+", extra["static"]) if s)
            script = f"Set-DnsClientServerAddress -InterfaceIndex {int(idx)} -ServerAddresses @({servers})"
        else:
            script = f"Set-DnsClientServerAddress -InterfaceIndex {int(idx)} -ResetServerAddresses"
        ok, out = _powershell(script + "; Clear-DnsClientCache", 60)
        return ok, out[:120]

    def _run_network(self, _extra):
        ok1, _ = _run(["ipconfig", "/flushdns"], 30)
        ok2, _ = _run(["netsh", "winsock", "reset"], 30)
        return ok1 or ok2, "Caché DNS vaciada y Winsock reiniciado", {}

    def _run_restore_point(self, _extra):
        key = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore"
        existed, prev, _ = _reg_read(key, "SystemRestorePointCreationFrequency")
        _reg_write(key, "SystemRestorePointCreationFrequency", 0, DWORD)
        try:
            ok, out = _powershell(
                "Enable-ComputerRestore -Drive \"$env:SystemDrive\\\" -ErrorAction SilentlyContinue; "
                "Checkpoint-Computer -Description 'ResetX' -RestorePointType MODIFY_SETTINGS -ErrorAction Stop; 'OK'",
                300,
            )
        finally:
            if existed:
                _reg_write(key, "SystemRestorePointCreationFrequency", prev, DWORD)
            else:
                _reg_delete_value(key, "SystemRestorePointCreationFrequency")
        if ok and "OK" in out:
            return True, "Punto de restauración creado", {}
        return False, (out.splitlines()[-1][:140] if out else "No se pudo crear (¿Protección del sistema desactivada?)"), {}

    def _run_temp(self, _extra):
        paths = [os.environ.get("TEMP", "")]
        if self.is_admin():
            windir = os.environ.get("WINDIR", r"C:\Windows")
            paths += [os.path.join(windir, "Temp"), os.path.join(windir, "SoftwareDistribution", "Download")]
        freed = sum(_dir_size_and_clean(p) for p in paths if p and os.path.isdir(p))
        try:
            ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x7)
        except Exception:
            pass
        mb = freed / 1024 ** 2
        return True, (f"{mb / 1024:.2f} GB liberados" if mb > 1024 else f"{mb:.0f} MB liberados") + " + papelera vaciada", {}

    def _run_standby(self, _extra):
        before = psutil.virtual_memory().available

        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

        class TOKEN_PRIVILEGES(ctypes.Structure):
            _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Luid", LUID), ("Attributes", wintypes.DWORD)]

        advapi = ctypes.windll.advapi32
        token = wintypes.HANDLE()
        if not advapi.OpenProcessToken(ctypes.windll.kernel32.GetCurrentProcess(), 0x0028, ctypes.byref(token)):
            return False, "No se pudo abrir el token del proceso", {}
        try:
            tp = TOKEN_PRIVILEGES(1, LUID(), 0x2)
            advapi.LookupPrivilegeValueW(None, "SeProfileSingleProcessPrivilege", ctypes.byref(tp.Luid))
            advapi.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None)
        finally:
            ctypes.windll.kernel32.CloseHandle(token)
        command = ctypes.c_int(4)  # MemoryPurgeStandbyList
        status = ctypes.windll.ntdll.NtSetSystemInformation(80, ctypes.byref(command), ctypes.sizeof(command))
        if status != 0:
            return False, f"Windows rechazó la operación (0x{status & 0xFFFFFFFF:08X})", {}
        gained = max(0, psutil.virtual_memory().available - before) / 1024 ** 2
        return True, f"{gained:.0f} MB devueltos a memoria libre", {}

    def _run_disk_optimize(self, _extra):
        ok, out = _run(["defrag", "/C", "/O", "/H"], timeout=3600)
        return ok, "Unidades optimizadas (TRIM/desfragmentación)" if ok else out.splitlines()[-1][:140] if out else "defrag falló", {}

    def _run_dism(self, _extra):
        self.log("    DISM puede tardar varios minutos, no cierres ResetX…")
        ok, out = _run(["dism.exe", "/Online", "/Cleanup-Image", "/StartComponentCleanup", "/NoRestart"], timeout=3600)
        return ok, "Componentes antiguos eliminados" if ok else (out.splitlines()[-1][:140] if out else "DISM falló"), {}

    @staticmethod
    def restart_explorer() -> bool:
        _run(["taskkill", "/f", "/im", "explorer.exe"], 15)
        try:
            subprocess.Popen(["explorer.exe"], creationflags=_NO_WINDOW)
            return True
        except Exception:
            return False

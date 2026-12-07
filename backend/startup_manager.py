"""Programas de inicio: lista y activa/desactiva igual que el Administrador de tareas.

Windows guarda el estado en las claves ``Explorer\\StartupApproved``: el primer
byte del valor indica si está habilitado (par) o deshabilitado (impar), así que
desactivar no borra nada y se puede volver a activar en cualquier momento.
"""
from __future__ import annotations

import os
import struct
import time
import winreg

_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
_HKCU, _HKLM = winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE

# (id de origen, hive del Run, ruta del Run, subclave de StartupApproved, ámbito)
_SOURCES = [
    ("hkcu", _HKCU, _RUN, "Run", "Usuario"),
    ("hklm", _HKLM, _RUN, "Run", "Todos los usuarios"),
    ("hklm32", _HKLM, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", "Run32", "Todos los usuarios"),
]


def _approved_hive(source: str):
    return _HKCU if source in ("hkcu", "folder_user") else _HKLM


def _read_values(hive, path: str, flags: int = 0) -> dict:
    out = {}
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | flags) as k:
            i = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                out[name] = value
                i += 1
    except OSError:
        pass
    return out


def _exe_name(command: str) -> str:
    cmd = (command or "").strip()
    if cmd.startswith('"'):
        path = cmd[1:].split('"', 1)[0]
    else:
        lower = cmd.lower()
        idx = lower.find(".exe")
        path = cmd[: idx + 4] if idx >= 0 else cmd.split(" ")[0]
    return os.path.basename(path)


def list_items() -> list[dict]:
    items = []
    for source, hive, run_path, approved_sub, scope in _SOURCES:
        approved = _read_values(_approved_hive(source), _APPROVED + "\\" + approved_sub)
        flags = winreg.KEY_WOW64_64KEY if source != "hklm32" else 0
        for name, command in _read_values(hive, run_path, flags).items():
            if not name:
                continue
            state = approved.get(name)
            enabled = not (isinstance(state, bytes) and state and state[0] % 2 == 1)
            items.append({"id": f"{source}|{name}", "name": name, "command": str(command),
                          "exe": _exe_name(str(command)), "scope": scope, "enabled": enabled,
                          "admin": source != "hkcu"})

    folders = [
        ("folder_user", os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup"), "Usuario"),
        ("folder_all", os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs\StartUp"), "Todos los usuarios"),
    ]
    for source, folder, scope in folders:
        approved = _read_values(_approved_hive(source), _APPROVED + r"\StartupFolder")
        try:
            entries = [e for e in os.listdir(folder) if e.lower() != "desktop.ini"]
        except OSError:
            continue
        for entry in entries:
            state = approved.get(entry)
            enabled = not (isinstance(state, bytes) and state and state[0] % 2 == 1)
            items.append({"id": f"{source}|{entry}", "name": os.path.splitext(entry)[0], "command": os.path.join(folder, entry),
                          "exe": entry, "scope": scope, "enabled": enabled, "admin": source == "folder_all"})
    items.sort(key=lambda i: i["name"].lower())
    return items


def set_enabled(item_id: str, enabled: bool) -> tuple[bool, str]:
    source, _, name = item_id.partition("|")
    sub = {"hkcu": "Run", "hklm": "Run", "hklm32": "Run32",
           "folder_user": "StartupFolder", "folder_all": "StartupFolder"}.get(source)
    if not sub or not name:
        return False, "Elemento desconocido"
    if enabled:
        data = b"\x02" + b"\x00" * 11
    else:
        filetime = int(time.time() * 10_000_000) + 116444736000000000
        data = b"\x03\x00\x00\x00" + struct.pack("<Q", filetime)
    try:
        with winreg.CreateKeyEx(_approved_hive(source), _APPROVED + "\\" + sub, 0,
                                winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_BINARY, data)
        return True, ""
    except PermissionError:
        return False, "Requiere ejecutar ResetX como administrador"
    except OSError as e:
        return False, str(e)

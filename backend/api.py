"""Puente Python <-> JavaScript para la UI web (pywebview).

Las operaciones largas corren en hilos propios del backend; la UI hace
polling de los objetos de trabajo (job) para pintar progreso.
"""
from __future__ import annotations

import json
import os
import threading
import webbrowser

from backend import startup_manager
from backend.mas_activation import MasActivation
from backend.optimization_engine import CATEGORIES, PRESETS, REVERTABLE, OptimizationEngine
from backend.system_metrics import SystemMetrics
from backend.update_manager import UpdateManager
from backend.utils import get_base_path, request_admin_restart
from backend.winget_manager import WingetManager
from version import __version__


class Api:
    def __init__(self):
        self._window = None
        SystemMetrics.start()
        self._wm = WingetManager()
        self._updater = UpdateManager()

        with open(os.path.join(get_base_path(), "data", "apps_database.json"), "r", encoding="utf-8") as f:
            self._db = json.load(f)
        self._app_lookup = self._build_app_lookup()

        self._tweak_job = self._idle_job()
        self._install_job = self._idle_job()
        self._mas = MasActivation()

        self._engine = OptimizationEngine(
            callback_log=self._on_engine_log,
            on_progress=self._on_engine_progress,
            on_tweak_status=self._on_engine_status,
            on_done=self._on_engine_done,
        )

    # ---------- infra ----------

    @staticmethod
    def _idle_job() -> dict:
        return {
            "running": False, "done": False, "current": 0, "total": 0,
            "label": "", "logs": [], "results": [], "statuses": {},
        }

    def set_window(self, window):
        self._window = window

    def _build_app_lookup(self) -> dict:
        lookup = {}
        for cat in self._db.get("categorias", []):
            for app in cat.get("apps", []):
                lookup[app["id"]] = {
                    "nombre": app["nombre"],
                    "categoria": cat["nombre"],
                    "winget_id": app.get("winget_id", app["id"]),
                    "family": app.get("winget_family"),
                    "source": app.get("source"),
                    "install_silent": app.get("install_silent", True),
                    "hub_unavailable": app.get("hub_unavailable", False),
                    "install_mode": app.get("install_mode", "winget"),
                    "download_url": app.get("download_url"),
                    "download_page": app.get("download_page"),
                    "office_product": app.get("office_product"),
                    "dominio": app.get("dominio"),
                }
        return lookup

    def _download_page(self, meta: dict) -> str | None:
        return meta.get("download_page") or (f"https://{meta['dominio']}" if meta.get("dominio") else None)

    def _app_specs(self, app_ids: list[str]) -> list[dict]:
        specs = []
        for aid in app_ids:
            meta = self._app_lookup.get(aid, {})
            if meta.get("hub_unavailable") and meta.get("install_mode") not in ("direct", "office_c2r"):
                continue
            specs.append({
                "catalog_id": aid,
                "winget_id": meta.get("winget_id", aid),
                "family": meta.get("family"),
                "name": meta.get("nombre", aid),
                "source": meta.get("source"),
                "install_silent": meta.get("install_silent", True),
                "install_mode": meta.get("install_mode", "winget"),
                "download_url": meta.get("download_url"),
                "download_page": self._download_page(meta),
                "office_product": meta.get("office_product"),
            })
        return specs

    def _info(self, aid: str) -> dict:
        meta = self._app_lookup.get(aid, {})
        info = self._wm.get_app_info(meta.get("winget_id", aid), family=meta.get("family"), name=meta.get("nombre"))
        if info.get("status") == "not_installed" and meta.get("winget_id", aid) != aid:
            info = self._wm.get_app_info(aid)
        return info

    def get_version(self):
        return {"version": __version__}

    def open_url(self, url: str):
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            webbrowser.open(url)
            return {"ok": True}
        return {"ok": False}

    # ---------- dashboard ----------

    def set_view(self, name: str):
        SystemMetrics.set_active(name == "dashboard")
        return {"ok": True}

    def get_metrics(self):
        return {"ok": True, **SystemMetrics.snapshot()}

    def get_specs(self):
        try:
            return {"ok": True, "specs": SystemMetrics.get_hardware_specs()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_power_plans(self):
        try:
            plans, active = SystemMetrics.get_power_plans()
            return {"ok": True, "plans": [{"name": n, "guid": g} for n, g in plans.items()],
                    "active": plans.get(active) if active else None}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_power_plan(self, guid):
        try:
            return {"ok": SystemMetrics.set_power_plan(guid)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------- optimizador ----------

    def is_admin(self):
        return {"admin": OptimizationEngine.is_admin()}

    def restart_admin(self):
        def worker():
            try:
                request_admin_restart()
            except SystemExit:
                # Elevación lanzada correctamente: cerrar esta instancia
                if self._window:
                    try:
                        self._window.destroy()
                    except Exception:
                        pass
                os._exit(0)

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    def get_tweaks(self):
        return {
            "tweaks": self._engine.get_tweaks(),
            "categories": [{"id": c, "nombre": n} for c, n in CATEGORIES],
            "presets": [{"id": k, **v} for k, v in PRESETS.items()],
            "isAdmin": OptimizationEngine.is_admin(),
        }

    def _on_engine_log(self, msg):
        self._tweak_job["logs"].append(msg)

    def _on_engine_progress(self, done, total, tweak_id, label):
        self._tweak_job.update({"current": done, "total": total, "label": label or ""})

    def _on_engine_status(self, tweak_id, status):
        self._tweak_job["statuses"][tweak_id] = status

    def _on_engine_done(self, results):
        self._tweak_job["results"] = [
            {"id": r.tweak_id, "status": r.status, "message": r.message} for r in results
        ]
        self._tweak_job["running"] = False
        self._tweak_job["done"] = True

    def start_tweaks(self, tweak_ids):
        if self._tweak_job["running"]:
            return {"ok": False, "error": "Ya hay una operación en curso"}
        self._tweak_job = self._idle_job()
        self._tweak_job["running"] = True
        self._engine.optimize_all({tid: True for tid in tweak_ids})
        return {"ok": True}

    def start_revert(self, tweak_ids):
        if self._tweak_job["running"]:
            return {"ok": False, "error": "Ya hay una operación en curso"}
        self._tweak_job = self._idle_job()
        self._tweak_job["running"] = True
        self._engine.revert_tweaks([t for t in tweak_ids if t in REVERTABLE])
        return {"ok": True}

    def get_tweak_job(self, since: int = 0):
        job = dict(self._tweak_job)
        job["logs"] = job["logs"][since:]
        job["log_total"] = len(self._tweak_job["logs"])
        return job

    def restart_explorer(self):
        return {"ok": OptimizationEngine.restart_explorer()}

    def get_startup_items(self):
        try:
            return {"ok": True, "items": startup_manager.list_items()}
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    def set_startup_item(self, item_id, enabled):
        ok, err = startup_manager.set_enabled(item_id, bool(enabled))
        return {"ok": ok, "error": err}

    # ---------- software hub ----------

    def get_hub(self):
        """Catálogo completo en una sola llamada; los iconos los carga el navegador desde icons/."""
        cats, apps = [], []
        for cat in self._db.get("categorias", []):
            emoji, _, name = cat["nombre"].partition(" ")
            cats.append({"id": cat["id"], "nombre": name or cat["nombre"], "emoji": emoji if name else ""})
            for a in cat["apps"]:
                apps.append({
                    "id": a["id"],
                    "cat": cat["id"],
                    "nombre": a["nombre"],
                    "desc": a["desc"],
                    "size": a.get("size", ""),
                    "unavailable": bool(a.get("hub_unavailable")),
                    "install_mode": a.get("install_mode", "winget"),
                    "download_url": a.get("download_url"),
                    "download_page": self._download_page(a),
                })
        return {"categories": cats, "apps": apps, "wingetAvailable": self._wm.is_available}

    def get_app_statuses(self, app_ids=None):
        if not self._wm.is_loaded:
            return {"statuses": {}, "loaded": False}
        out = {}
        for app_id in app_ids or self._app_lookup.keys():
            info = self._info(app_id)
            status = info.get("status")
            out[app_id] = {
                "installed": status == "installed",
                "update_available": status == "installed" and bool(info.get("available")),
                "version": info.get("version", ""),
                "available_version": info.get("available", "") or "",
            }
        return {"statuses": out, "loaded": True}

    def get_outdated_apps(self):
        if not self._wm.is_loaded:
            return {"apps": [], "count": 0, "loaded": False}
        apps = []
        for aid, meta in self._app_lookup.items():
            if meta.get("hub_unavailable") or meta.get("install_mode") in ("direct", "office_c2r"):
                continue
            info = self._info(aid)
            if info.get("status") == "installed" and info.get("available"):
                apps.append({"id": aid, "nombre": meta["nombre"]})
        return {"apps": apps, "count": len(apps), "loaded": True}

    def refresh_installed(self):
        self._wm.refresh_installed()
        return {"ok": True}

    def _make_install_callbacks(self):
        job = self._install_job

        def on_progress(current, total, app_id):
            job.update({"current": current, "total": total, "label": self._app_lookup.get(app_id, {}).get("nombre", app_id or "")})

        def on_log(line):
            clean = line.strip()
            if clean and "\u2588" not in clean and "\u2591" not in clean:
                job["logs"].append(clean)

        def on_done(results):
            job["results"] = results
            job["running"] = False
            job["done"] = True

        return on_progress, on_log, on_done

    def start_install(self, app_ids):
        if self._install_job["running"]:
            return {"ok": False, "error": "Ya hay una instalación en curso"}
        specs = self._app_specs(app_ids)
        if not specs:
            return {"ok": False, "error": "Ninguna app seleccionada está disponible en winget"}
        self._install_job = self._idle_job()
        self._install_job["running"] = True
        self._install_job["total"] = len(specs)
        on_progress, on_log, on_done = self._make_install_callbacks()
        self._wm.install_apps(specs, on_progress=on_progress, on_log=on_log, on_done=on_done)
        return {"ok": True}

    def start_upgrade(self, app_ids):
        if self._install_job["running"]:
            return {"ok": False, "error": "Ya hay una instalación en curso"}
        self._install_job = self._idle_job()
        self._install_job["running"] = True
        self._install_job["total"] = len(app_ids)
        on_progress, on_log, on_done = self._make_install_callbacks()
        self._wm.upgrade_apps(self._app_specs(app_ids), on_progress=on_progress, on_log=on_log, on_done=on_done)
        return {"ok": True}

    def open_app_download(self, app_id: str):
        """Abre enlace de descarga en el navegador predeterminado."""
        meta = self._app_lookup.get(app_id)
        if not meta:
            return {"ok": False, "error": "App no encontrada"}
        url = self._download_page(meta) or meta.get("download_url")
        if not url:
            return {"ok": False, "error": "Sin enlace de descarga configurado"}
        try:
            webbrowser.open(url)
            return {"ok": True, "url": url}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def start_uninstall(self, app_id):
        if self._install_job["running"]:
            return {"ok": False, "error": "Ya hay una operación en curso"}
        meta = self._app_lookup.get(app_id, {})
        info = self._info(app_id)
        winget_id = info.get("id") or meta.get("winget_id", app_id)
        display_name = meta.get("nombre", app_id)
        self._install_job = self._idle_job()
        self._install_job["running"] = True
        self._install_job["total"] = 1
        self._install_job["label"] = display_name
        job = self._install_job

        def on_log(line):
            clean = line.strip()
            if clean:
                job["logs"].append(clean)

        def on_done(result):
            result["id"] = app_id
            job["results"] = [result]
            job["running"] = False
            job["done"] = True

        self._wm.uninstall_app(winget_id, display_name=display_name, on_log=on_log, on_done=on_done)
        return {"ok": True}

    def get_install_job(self, since: int = 0):
        job = dict(self._install_job)
        job["logs"] = job["logs"][since:]
        job["log_total"] = len(self._install_job["logs"])
        return job

    def cancel_install(self):
        self._wm.cancel_active()
        return {"ok": True}

    # ---------- updates ----------

    def check_update(self):
        result = {}
        event = threading.Event()

        def cb(info):
            result["info"] = info
            event.set()

        self._updater.check_for_update(cb)
        event.wait(timeout=15)
        info = result.get("info")
        if info:
            info["available"] = True
        return {"update": info}

    def start_app_update(self, url):
        def worker():
            self._updater.download_and_install(url)

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    # ---------- massgrave / MAS ----------

    def get_mas_info(self):
        return self._mas.get_info()

    def get_mas_status(self):
        return self._mas.get_activation_status()

    def launch_mas(self, method="online"):
        return self._mas.launch(method)

    def auto_activate_mas(self, use_doh=False):
        return self._mas.auto_activate(use_doh=use_doh)

    def get_mas_job(self):
        return self._mas.get_job()

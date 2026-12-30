"""Cola de producción en segundo plano del servidor + monitor de salud de Gemini Pro y auto-reanudación.

- Permite cerrar o recargar la pestaña del navegador sin interrumpir la generación de imágenes ni el render MP4.
- Persiste el estado de los trabajos en `server_jobs.json` (ignorado por Git).
- Cuando la sesión de Gemini Pro falla por autenticación/cookies, pausa el trabajo conservando todas las imágenes ya generadas
  y lo reanuda automáticamente (incluyendo el renderizado final) en cuanto las cookies se actualizan o Gemini se recupera.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("studio.job_queue")

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_JOBS_FILE = BASE_DIR / "server_jobs.json"

ACTIVE_STATUSES = {"queued", "running_images", "rendering"}
TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def is_gemini_rate_limit_error(msg: str) -> bool:
    """Detecta límites temporales anti-ráfaga / cuota de Gemini Pro Web (1095, 1100, 1060, 1037)."""
    low = str(msg or "").lower()
    if not low:
        return False
    markers = (
        "1095",
        "1100",
        "1060",
        "1037",
        "usage limit",
        "rate limit",
        "temporarily blocked",
    )
    return any(m in low for m in markers)


def is_fatal_gemini_auth_error(msg: str) -> bool:
    """Detecta errores de sesión/cookies expiradas o rechazadas por Google Gemini Pro."""
    low = str(msg or "").lower()
    if not low:
        return False
    # Errores temporales / rate-limit no se consideran fatales de autenticación
    if "1155" in low or "temporary google service issue" in low or is_gemini_rate_limit_error(low):
        return False
    markers = (
        "autenticadas",
        "cookies no están",
        "cookies expir",
        "redireccion",
        "redirigió al login",
        "login",
        "expir",
        "401",
        "403",
        "snlm0e",
        "1psid",
        "rechazó la sesión",
        "sesión de gemini",
        "invalid cookie",
        "unauthenticated",
        "not logged in",
    )
    return any(m in low for m in markers)


class ProductionJobManager:
    """Gestor persistente y thread-safe de trabajos de generación de imágenes + render MP4."""

    def __init__(
        self,
        jobs_file: Optional[Path] = None,
        generate_scene_fn: Optional[Callable[..., dict[str, Any]]] = None,
        render_project_fn: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
        sync_project_fn: Optional[Callable[[str], dict[str, Any]]] = None,
        verify_gemini_fn: Optional[Callable[[], dict[str, Any]]] = None,
        on_gemini_recovered_fn: Optional[Callable[[], None]] = None,
        has_external_paused_fn: Optional[Callable[[], bool]] = None,
        keep_alive_fn: Optional[Callable[[], dict[str, Any]]] = None,
        auto_recapture_fn: Optional[Callable[[], dict[str, Any]]] = None,
        cooldown_seconds: tuple[int, ...] = (5, 8),
        watcher_interval_sec: float = 60.0,
    ) -> None:
        self.jobs_file = Path(jobs_file) if jobs_file else DEFAULT_JOBS_FILE
        self._lock = threading.RLock()
        self._wake_event = threading.Event()
        self._stop_watcher = threading.Event()
        self._watcher_thread: Optional[threading.Thread] = None
        self._job_threads: dict[str, threading.Thread] = {}
        self._cancel_flags: set[str] = set()

        self.generate_scene_fn = generate_scene_fn
        self.render_project_fn = render_project_fn
        self.sync_project_fn = sync_project_fn
        self.verify_gemini_fn = verify_gemini_fn
        self.on_gemini_recovered_fn = on_gemini_recovered_fn
        self.has_external_paused_fn = has_external_paused_fn
        self.keep_alive_fn = keep_alive_fn
        self.auto_recapture_fn = auto_recapture_fn
        self._last_keep_alive_at = 0.0
        self._last_recapture_at = 0.0
        self.cooldown_seconds = cooldown_seconds
        self.watcher_interval_sec = watcher_interval_sec

        self._jobs: dict[str, dict[str, Any]] = {}
        self._gemini_health: dict[str, Any] = {
            "cookies_updated_at": 0.0,
            "last_ok_at": 0.0,
            "last_error": "",
            "last_error_at": 0.0,
            "last_error_fatal": False,
            "last_email": "",
            "consecutive_1155": 0,
            "rate_limit_until": 0.0,
            "rate_limit_strikes": 0,
        }
        self._load_state()

    def configure_callbacks(
        self,
        *,
        generate_scene_fn: Optional[Callable[..., dict[str, Any]]] = None,
        render_project_fn: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
        sync_project_fn: Optional[Callable[[str], dict[str, Any]]] = None,
        verify_gemini_fn: Optional[Callable[[], dict[str, Any]]] = None,
        on_gemini_recovered_fn: Optional[Callable[[], None]] = None,
        has_external_paused_fn: Optional[Callable[[], bool]] = None,
        keep_alive_fn: Optional[Callable[[], dict[str, Any]]] = None,
        auto_recapture_fn: Optional[Callable[[], dict[str, Any]]] = None,
    ) -> None:
        with self._lock:
            if generate_scene_fn is not None:
                self.generate_scene_fn = generate_scene_fn
            if render_project_fn is not None:
                self.render_project_fn = render_project_fn
            if sync_project_fn is not None:
                self.sync_project_fn = sync_project_fn
            if verify_gemini_fn is not None:
                self.verify_gemini_fn = verify_gemini_fn
            if on_gemini_recovered_fn is not None:
                self.on_gemini_recovered_fn = on_gemini_recovered_fn
            if has_external_paused_fn is not None:
                self.has_external_paused_fn = has_external_paused_fn
            if keep_alive_fn is not None:
                self.keep_alive_fn = keep_alive_fn
            if auto_recapture_fn is not None:
                self.auto_recapture_fn = auto_recapture_fn

    def _load_state(self) -> None:
        if not self.jobs_file.exists():
            return
        try:
            raw = json.loads(self.jobs_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                loaded_jobs = raw.get("jobs") or {}
                if isinstance(loaded_jobs, dict):
                    now = time.time()
                    for jid, jdata in loaded_jobs.items():
                        if not isinstance(jdata, dict):
                            continue
                        st = jdata.get("status")
                        if st in ACTIVE_STATUSES:
                            # Tras un reinicio del servidor, dejar en pausa recuperable si faltan imágenes
                            jdata["status"] = "paused_waiting_gemini" if st != "rendering" else "failed"
                            if st == "rendering":
                                jdata["message"] = "Render interrumpido por reinicio del servidor. Puedes relanzarlo en 1 clic."
                                jdata["error"] = "Servidor reiniciado durante el renderizado."
                            else:
                                jdata["message"] = "Trabajo pausado tras reinicio del servidor. Se reanudará automáticamente cuando Gemini esté activo."
                                jdata["retry_after"] = now + 15.0
                            jdata["updated_at"] = now
                        self._jobs[jid] = jdata
                loaded_health = raw.get("gemini_health") or {}
                if isinstance(loaded_health, dict):
                    self._gemini_health.update(loaded_health)
        except Exception as exc:
            logger.warning(f"No se pudo leer {self.jobs_file}: {exc}")

    def _save_state(self) -> None:
        with self._lock:
            # Conservar los 60 trabajos más recientes para no crecer sin límite
            if len(self._jobs) > 60:
                sorted_ids = sorted(
                    self._jobs.keys(),
                    key=lambda k: float(self._jobs[k].get("updated_at") or 0.0),
                    reverse=True,
                )
                keep = set(sorted_ids[:60])
                for jid in list(self._jobs.keys()):
                    if jid not in keep and self._jobs[jid].get("status") in TERMINAL_STATUSES:
                        self._jobs.pop(jid, None)
            payload = {
                "jobs": self._jobs,
                "gemini_health": self._gemini_health,
            }
            try:
                tmp = self.jobs_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self.jobs_file)
            except Exception as exc:
                logger.debug(f"Error guardando {self.jobs_file}: {exc}")

    # ------------------------------------------------------------------
    # Salud de sesión Gemini Pro
    # ------------------------------------------------------------------
    def record_gemini_ok(self, email: str = "") -> None:
        with self._lock:
            self._gemini_health["last_ok_at"] = time.time()
            self._gemini_health["last_error"] = ""
            self._gemini_health["last_error_at"] = 0.0
            self._gemini_health["last_error_fatal"] = False
            self._gemini_health["consecutive_1155"] = 0
            self._gemini_health["rate_limit_until"] = 0.0
            self._gemini_health["rate_limit_strikes"] = 0
            if email:
                self._gemini_health["last_email"] = email
            self._save_state()

    def record_gemini_error(self, error_msg: str, is_fatal: Optional[bool] = None) -> None:
        msg = str(error_msg or "").strip()
        fatal = is_fatal_gemini_auth_error(msg) if is_fatal is None else bool(is_fatal)
        now = time.time()
        with self._lock:
            self._gemini_health["last_error"] = msg[:300]
            self._gemini_health["last_error_at"] = now
            self._gemini_health["last_error_fatal"] = fatal
            if "1155" in msg:
                self._gemini_health["consecutive_1155"] = int(self._gemini_health.get("consecutive_1155") or 0) + 1
            if is_gemini_rate_limit_error(msg):
                strikes = int(self._gemini_health.get("rate_limit_strikes") or 0) + 1
                self._gemini_health["rate_limit_strikes"] = strikes
                cooldown = min(1800, 600 * strikes)
                self._gemini_health["rate_limit_until"] = now + cooldown
            self._save_state()

    def notify_gemini_cookies_updated(self) -> None:
        with self._lock:
            self._gemini_health["cookies_updated_at"] = time.time()
            self._gemini_health["last_error"] = ""
            self._gemini_health["last_error_fatal"] = False
            self._gemini_health["consecutive_1155"] = 0
            self._gemini_health["rate_limit_until"] = 0.0
            self._gemini_health["rate_limit_strikes"] = 0
            self._save_state()
        self._wake_event.set()

    def get_gemini_health(self, image_settings: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        psid = str((image_settings or {}).get("gemini_1psid") or "").strip()
        psidts = str((image_settings or {}).get("gemini_1psidts") or "").strip()
        with self._lock:
            h = dict(self._gemini_health)
            paused_count = sum(1 for j in self._jobs.values() if j.get("status") == "paused_waiting_gemini")
            active_count = sum(1 for j in self._jobs.values() if j.get("status") in ACTIVE_STATUSES)
        try:
            if self.has_external_paused_fn and self.has_external_paused_fn():
                paused_count = max(paused_count, 1)
        except Exception:
            pass

        cookies_updated_at = float(h.get("cookies_updated_at") or 0.0)
        last_ok_at = float(h.get("last_ok_at") or 0.0)
        last_err_at = float(h.get("last_error_at") or 0.0)
        last_err_fatal = bool(h.get("last_error_fatal"))
        consecutive_1155 = int(h.get("consecutive_1155") or 0)
        rate_limit_until = float(h.get("rate_limit_until") or 0.0)
        last_email = str(h.get("last_email") or "")
        last_error = str(h.get("last_error") or "")

        latest_ref = max(cookies_updated_at, last_ok_at)

        if not psid or not psidts:
            status = "down"
            emoji, label = "🔴", "Caída"
            message = "Faltan cookies de Gemini Pro (__Secure-1PSID / 1PSIDTS). Conecta tu sesión arriba."
        elif last_err_fatal and last_err_at >= cookies_updated_at:
            status = "down"
            emoji, label = "🔴", "Caída"
            message = last_error or "Google rechazó la sesión de Gemini Pro. Actualiza tus cookies."
        elif rate_limit_until > now and cookies_updated_at < last_err_at:
            rem_mins = max(1, int((rate_limit_until - now + 59) // 60))
            status = "expiring"
            emoji, label = "🟡", "Enfriando"
            message = (
                f"Límite temporal de Gemini (Error 1095/1100). Enfriamiento automático (~{rem_mins} min restantes) "
                "para evitar reiniciar el bloqueo; se reanudará solo."
            )
        elif consecutive_1155 >= 2:
            status = "expiring"
            emoji, label = "🟡", "Por caducar"
            message = f"Gemini reportó {consecutive_1155} errores temporales 1155 seguidos; el servidor reintentará automáticamente."
        elif latest_ref > 0 and (now - latest_ref) > 45 * 60:
            mins = int((now - latest_ref) // 60)
            status = "expiring"
            emoji, label = "🟡", "Por caducar"
            message = f"Sin actividad verificada hace {mins} min. Pulsa '⚡ Probar' si notas fallos."
        else:
            status = "active"
            emoji, label = "🟢", "Activa"
            message = (
                f"Sesión operativa ({last_email})." if last_email else "Cookies configuradas y listas para generar."
            )

        return {
            "status": status,
            "badge_emoji": emoji,
            "badge_label": label,
            "message": message,
            "email": last_email,
            "has_cookies": bool(psid and psidts),
            "last_ok_at": last_ok_at,
            "cookies_updated_at": cookies_updated_at,
            "last_error": last_error,
            "paused_jobs_count": paused_count,
            "active_jobs_count": active_count,
        }

    # ------------------------------------------------------------------
    # Gestión de trabajos en segundo plano
    # ------------------------------------------------------------------
    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            items = sorted(
                (dict(j) for j in self._jobs.values()),
                key=lambda x: float(x.get("updated_at") or 0.0),
                reverse=True,
            )
            return items[:max(1, limit)]

    def get_active_job_for_project(self, project_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            candidates = [
                dict(j)
                for j in self._jobs.values()
                if j.get("project_id") == project_id and j.get("status") in (ACTIVE_STATUSES | {"paused_waiting_gemini"})
            ]
            if not candidates:
                # Si no hay uno activo/pausado, devolver el más reciente si terminó recientemente (< 5 min)
                recent = [
                    dict(j)
                    for j in self._jobs.values()
                    if j.get("project_id") == project_id
                ]
                recent.sort(key=lambda x: float(x.get("updated_at") or 0.0), reverse=True)
                if recent and (time.time() - float(recent[0].get("updated_at") or 0.0)) < 300:
                    return recent[0]
                return None
            candidates.sort(key=lambda x: float(x.get("updated_at") or 0.0), reverse=True)
            return candidates[0]

    def cancel_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return None
            if j.get("status") in TERMINAL_STATUSES:
                return dict(j)
            self._cancel_flags.add(job_id)
            if j.get("status") in ("queued", "paused_waiting_gemini"):
                j["status"] = "cancelled"
                j["message"] = "Trabajo cancelado por el usuario."
                j["updated_at"] = time.time()
                j["completed_at"] = time.time()
                self._save_state()
            else:
                j["message"] = "Cancelando al finalizar la escena actual..."
                j["updated_at"] = time.time()
            return dict(j)

    def start_production_job(
        self,
        project_id: str,
        *,
        force_all: bool = False,
        auto_render: bool = True,
        render_options: Optional[dict[str, Any]] = None,
        resume_job_id: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._lock:
            # Si ya existe un trabajo activo para este proyecto, reutilizarlo para evitar duplicados
            for existing in self._jobs.values():
                if existing.get("project_id") == project_id and existing.get("status") in ACTIVE_STATUSES:
                    return dict(existing)

            now = time.time()
            if resume_job_id and resume_job_id in self._jobs:
                job = self._jobs[resume_job_id]
                job["status"] = "queued"
                job["force_all"] = False  # Al reanudar siempre respetar las imágenes ya generadas
                job["auto_render"] = bool(auto_render)
                if render_options is not None:
                    job["render_options"] = dict(render_options)
                job["error"] = ""
                job["message"] = "Reanudando automáticamente cola de producción..."
                job["updated_at"] = now
                job_id = resume_job_id
            else:
                job_id = f"job_{int(now)}_{uuid.uuid4().hex[:6]}"
                job = {
                    "job_id": job_id,
                    "project_id": project_id,
                    "status": "queued",
                    "force_all": bool(force_all),
                    "auto_render": bool(auto_render),
                    "render_options": dict(render_options or {}),
                    "progress_pct": 2.0,
                    "message": "Trabajo encolado en el servidor...",
                    "scenes_total": 0,
                    "scenes_done": 0,
                    "pass_num": 1,
                    "error": "",
                    "retry_after": 0.0,
                    "created_at": now,
                    "updated_at": now,
                    "completed_at": 0.0,
                }
                self._jobs[job_id] = job
            self._cancel_flags.discard(job_id)
            self._save_state()

            t = threading.Thread(target=self._run_job, args=(job_id,), daemon=True, name=f"prod-{job_id}")
            self._job_threads[job_id] = t
            t.start()
            return dict(job)

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return
            j.update(fields)
            j["updated_at"] = time.time()
            self._save_state()

    def _run_job(self, job_id: str) -> None:
        job = self.get_job(job_id)
        if not job:
            return
        project_id = job["project_id"]
        force_all = bool(job.get("force_all"))
        auto_render = bool(job.get("auto_render", True))
        render_options = dict(job.get("render_options") or {})

        if not self.sync_project_fn or not self.generate_scene_fn:
            self._update_job(job_id, status="failed", error="Callbacks del servidor no configurados.", message="Error interno de configuración.")
            return

        try:
            meta = self.sync_project_fn(project_id)
            scenes = list(meta.get("scenes") or [])
            total_scenes = len(scenes)
            if total_scenes == 0:
                self._update_job(job_id, status="failed", error="El proyecto no tiene escenas.", message="Sin escenas para generar.", completed_at=time.time())
                return

            done_existing = sum(1 for s in scenes if s.get("image_url"))
            self._update_job(
                job_id,
                status="running_images",
                scenes_total=total_scenes,
                scenes_done=done_existing,
                progress_pct=round(min(82.0, (done_existing / total_scenes) * 80.0), 1),
                message=f"Iniciando producción en servidor ({done_existing}/{total_scenes} imágenes listas)...",
            )

            max_passes = 1 + len(self.cooldown_seconds)
            fatal_auth = False
            rate_limited = False
            consecutive_rate_limits = 0
            last_error_msg = ""

            for pass_num in range(1, max_passes + 1):
                if job_id in self._cancel_flags:
                    self._update_job(job_id, status="cancelled", message="Trabajo cancelado por el usuario.", completed_at=time.time())
                    return

                meta = self.sync_project_fn(project_id)
                scenes = list(meta.get("scenes") or [])
                if pass_num == 1 and force_all:
                    targets = list(scenes)
                    only_missing = False
                else:
                    targets = [s for s in scenes if not s.get("image_url")]
                    only_missing = True

                if not targets:
                    break

                if pass_num > 1:
                    wait_s = int(self.cooldown_seconds[min(pass_num - 2, len(self.cooldown_seconds) - 1)])
                    for rem in range(wait_s, 0, -1):
                        if job_id in self._cancel_flags:
                            self._update_job(job_id, status="cancelled", message="Trabajo cancelado por el usuario.", completed_at=time.time())
                            return
                        self._update_job(
                            job_id,
                            pass_num=pass_num,
                            message=f"⏳ Enfriamiento anti-1155 ({rem}s) antes de reintentar {len(targets)} escena(s) [Ronda {pass_num}/{max_passes}]...",
                        )
                        time.sleep(1.0)

                for idx_in_pass, sc in enumerate(targets, start=1):
                    if job_id in self._cancel_flags:
                        self._update_job(job_id, status="cancelled", message="Trabajo cancelado por el usuario.", completed_at=time.time())
                        return

                    sc_idx = int(sc["index"])
                    ts_lbl = sc.get("timestamp_label") or ""
                    pass_tag = f" [Reintento {pass_num - 1}/{len(self.cooldown_seconds)}]" if pass_num > 1 else ""
                    self._update_job(
                        job_id,
                        pass_num=pass_num,
                        message=f"Generando con Gemini Pro{pass_tag}: escena #{sc_idx} ({idx_in_pass}/{len(targets)}) [{ts_lbl}]...",
                    )
                    try:
                        self.generate_scene_fn(
                            project_id,
                            sc_idx,
                            only_if_missing=only_missing,
                            variation=False,
                        )
                        self.record_gemini_ok()
                        consecutive_rate_limits = 0
                        meta_after = self.sync_project_fn(project_id)
                        done_now = sum(1 for s in (meta_after.get("scenes") or []) if s.get("image_url"))
                        pct = 5.0 + (done_now / float(max(1, total_scenes))) * 77.0
                        self._update_job(
                            job_id,
                            scenes_done=done_now,
                            progress_pct=round(min(82.0, pct), 1),
                        )
                    except Exception as exc:
                        err_txt = str(exc)
                        last_error_msg = err_txt
                        if is_fatal_gemini_auth_error(err_txt):
                            self.record_gemini_error(err_txt, is_fatal=True)
                            fatal_auth = True
                            break
                        self.record_gemini_error(err_txt, is_fatal=False)
                        if is_gemini_rate_limit_error(err_txt):
                            consecutive_rate_limits += 1
                            hard_limit = "1037" in err_txt or "1060" in err_txt or "usage limit" in err_txt.lower()
                            if hard_limit or consecutive_rate_limits >= 2:
                                rate_limited = True
                                break

                if fatal_auth or rate_limited:
                    break

                meta_chk = self.sync_project_fn(project_id)
                missing_now = [s for s in (meta_chk.get("scenes") or []) if not s.get("image_url")]
                if not missing_now:
                    break

            meta_final = self.sync_project_fn(project_id)
            scenes_final = list(meta_final.get("scenes") or [])
            done_final = sum(1 for s in scenes_final if s.get("image_url"))
            missing_final = total_scenes - done_final

            if missing_final > 0:
                if fatal_auth:
                    retry_after_val = 0.0
                    msg = (
                        f"⏸️ Pausado por sesión de Gemini Pro ({done_final}/{total_scenes} imágenes guardadas). "
                        "En cuanto actualices tus cookies arriba, el servidor retomará automáticamente las "
                        f"{missing_final} pendientes y renderizará el video."
                    )
                elif rate_limited:
                    with self._lock:
                        rl_until = float(self._gemini_health.get("rate_limit_until") or 0.0)
                    retry_after_val = max(time.time() + 600.0, rl_until)
                    msg = (
                        f"⏳ Enfriamiento automático por límite temporal de Gemini (Error 1095/1100). "
                        f"Se conservaron {done_final}/{total_scenes} imágenes y se reanudará automáticamente "
                        "al liberarse la ventana (o al cambiar de cuenta/cookies arriba)."
                    )
                else:
                    retry_after_val = time.time() + 90.0
                    msg = (
                        f"⏸️ Pausado temporalmente ({done_final}/{total_scenes} imágenes guardadas). "
                        f"El servidor verificará Gemini y reintentará automáticamente las {missing_final} pendientes."
                    )
                self._update_job(
                    job_id,
                    status="paused_waiting_gemini",
                    scenes_done=done_final,
                    progress_pct=round(min(82.0, 5.0 + (done_final / float(max(1, total_scenes))) * 77.0), 1),
                    error=last_error_msg[:300],
                    message=msg,
                    retry_after=retry_after_val,
                )
                return

            if not auto_render or not self.render_project_fn:
                self._update_job(
                    job_id,
                    status="completed",
                    scenes_done=total_scenes,
                    progress_pct=100.0,
                    error="",
                    message=f"✅ {total_scenes}/{total_scenes} imágenes listas.",
                    completed_at=time.time(),
                )
                return

            if job_id in self._cancel_flags:
                self._update_job(job_id, status="cancelled", message="Render cancelado por el usuario.", completed_at=time.time())
                return

            self._update_job(
                job_id,
                status="rendering",
                scenes_done=total_scenes,
                progress_pct=86.0,
                error="",
                message="🎬 100% de imágenes completas. Renderizando video .MP4 maestro (-14 LUFS + subtítulos + efectos)...",
            )
            self.render_project_fn(project_id, render_options)
            self._update_job(
                job_id,
                status="completed",
                scenes_done=total_scenes,
                progress_pct=100.0,
                error="",
                message="✅ ¡Video .MP4 renderizado y listo para publicar!",
                completed_at=time.time(),
            )
        except Exception as exc:
            logger.exception(f"Error en job {job_id} ({project_id})")
            self._update_job(
                job_id,
                status="failed",
                error=str(exc)[:300],
                message=f"❌ Error en la cola de producción: {str(exc)[:180]}",
                completed_at=time.time(),
            )
        finally:
            with self._lock:
                self._cancel_flags.discard(job_id)

    # ------------------------------------------------------------------
    # Auto-reanudación cuando Gemini Pro se recupera
    # ------------------------------------------------------------------
    def check_and_resume_paused_jobs(self, force_verify: bool = False) -> list[str]:
        """Verifica si Gemini volvió a estar disponible y reanuda trabajos pausados."""
        now = time.time()
        with self._lock:
            rl_until = float(self._gemini_health.get("rate_limit_until") or 0.0)
            paused = [
                dict(j)
                for j in self._jobs.values()
                if j.get("status") == "paused_waiting_gemini"
                and (force_verify or (float(j.get("retry_after") or 0.0) > 0 and now >= float(j.get("retry_after") or 0.0)))
            ]
        if (not force_verify) and rl_until > now:
            return []
        ext_paused = False
        try:
            ext_paused = bool(self.has_external_paused_fn and self.has_external_paused_fn())
        except Exception:
            ext_paused = False

        if not paused and not ext_paused:
            return []

        if self.verify_gemini_fn:
            try:
                vr = self.verify_gemini_fn()
                if not vr or not vr.get("valid"):
                    # Intentar auto-recaptura silenciosa (RotateCookies + headless .gemini_pro_browser) antes de rendirse
                    now_rec = time.time()
                    if self.auto_recapture_fn and (force_verify or (now_rec - self._last_recapture_at) >= 120.0):
                        self._last_recapture_at = now_rec
                        try:
                            rec = self.auto_recapture_fn() or {}
                            if rec.get("ok"):
                                vr2 = self.verify_gemini_fn()
                                if vr2 and vr2.get("valid"):
                                    vr = vr2
                        except Exception as rec_exc:
                            logger.debug(f"Auto-recaptura falló: {rec_exc}")
                if not vr or not vr.get("valid"):
                    if vr and vr.get("message"):
                        self.record_gemini_error(str(vr["message"]), is_fatal=True)
                    return []
                self.record_gemini_ok(email=str(vr.get("email") or ""))
            except Exception as exc:
                self.record_gemini_error(str(exc), is_fatal=True)
                return []

        resumed_ids: list[str] = []
        for pj in paused:
            j = self.start_production_job(
                pj["project_id"],
                force_all=False,
                auto_render=bool(pj.get("auto_render", True)),
                render_options=pj.get("render_options") or {},
                resume_job_id=pj["job_id"],
            )
            resumed_ids.append(j["job_id"])

        if (resumed_ids or ext_paused) and self.on_gemini_recovered_fn:
            try:
                self.on_gemini_recovered_fn()
            except Exception:
                pass
        return resumed_ids

    def start_watcher(self) -> None:
        with self._lock:
            if self._watcher_thread and self._watcher_thread.is_alive():
                return
            self._stop_watcher.clear()
            self._watcher_thread = threading.Thread(target=self._watcher_loop, daemon=True, name="gemini-recovery-watcher")
            self._watcher_thread.start()

    def stop_watcher(self) -> None:
        self._stop_watcher.set()
        self._wake_event.set()

    def _watcher_loop(self) -> None:
        while not self._stop_watcher.is_set():
            triggered = self._wake_event.wait(timeout=self.watcher_interval_sec)
            self._wake_event.clear()
            if self._stop_watcher.is_set():
                break
            try:
                # Keep-alive proactivo cada ~8 min mientras haya trabajos activos para evitar rotación/expiración
                now_ka = time.time()
                with self._lock:
                    has_active = any(j.get("status") in ACTIVE_STATUSES for j in self._jobs.values())
                if has_active and self.keep_alive_fn and (now_ka - self._last_keep_alive_at) >= 480.0:
                    self._last_keep_alive_at = now_ka
                    try:
                        self.keep_alive_fn()
                    except Exception as ka_exc:
                        logger.debug(f"Keep-alive Gemini falló: {ka_exc}")
                self.check_and_resume_paused_jobs(force_verify=triggered)
            except Exception as exc:
                logger.debug(f"Error en watcher de recuperación Gemini: {exc}")

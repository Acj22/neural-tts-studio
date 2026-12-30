"""Cola programada multi-tema (producción secuencial en lote en el servidor).

Permite encolar varios temas para que el servidor genere guion, voz, prompts, imágenes
y video .MP4 uno por uno en segundo plano, persistiendo el progreso en `batch_queue.json`.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("studio.batch_queue")

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BATCH_FILE = BASE_DIR / "batch_queue.json"


class BatchQueueManager:
    def __init__(
        self,
        queue_file: Optional[Path] = None,
        generate_script_fn: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        create_project_fn: Optional[Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]] = None,
        start_job_fn: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
        get_job_fn: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
        publish_drafts_fn: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
        on_gemini_auth_error_fn: Optional[Callable[[str], None]] = None,
        poll_interval_sec: float = 1.5,
    ) -> None:
        self.queue_file = Path(queue_file) if queue_file else DEFAULT_BATCH_FILE
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None

        self.generate_script_fn = generate_script_fn
        self.create_project_fn = create_project_fn
        self.start_job_fn = start_job_fn
        self.get_job_fn = get_job_fn
        self.publish_drafts_fn = publish_drafts_fn
        self.on_gemini_auth_error_fn = on_gemini_auth_error_fn
        self.poll_interval_sec = poll_interval_sec

        self._items: list[dict[str, Any]] = []
        self._running = False
        self._load()

    def configure_callbacks(
        self,
        *,
        generate_script_fn: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        create_project_fn: Optional[Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]] = None,
        start_job_fn: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
        get_job_fn: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
        publish_drafts_fn: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
        on_gemini_auth_error_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        with self._lock:
            if generate_script_fn is not None:
                self.generate_script_fn = generate_script_fn
            if create_project_fn is not None:
                self.create_project_fn = create_project_fn
            if start_job_fn is not None:
                self.start_job_fn = start_job_fn
            if get_job_fn is not None:
                self.get_job_fn = get_job_fn
            if publish_drafts_fn is not None:
                self.publish_drafts_fn = publish_drafts_fn
            if on_gemini_auth_error_fn is not None:
                self.on_gemini_auth_error_fn = on_gemini_auth_error_fn

    def _load(self) -> None:
        if not self.queue_file.exists():
            return
        try:
            data = json.loads(self.queue_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                for it in data["items"]:
                    if isinstance(it, dict) and it.get("status") in ("scripting", "creating_project", "producing", "publishing"):
                        # Tras reinicio, dejar pendiente de reanudación si aún no completó
                        it["status"] = "paused_waiting_gemini" if it.get("project_id") else "pending"
                        it["message"] = "Pausado tras reinicio del servidor."
                self._items = data["items"]
        except Exception as exc:
            logger.warning(f"No se pudo cargar {self.queue_file}: {exc}")

    def _save(self) -> None:
        with self._lock:
            payload = {"items": self._items, "running": self._running}
            try:
                tmp = self.queue_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self.queue_file)
            except Exception as exc:
                logger.debug(f"Error guardando {self.queue_file}: {exc}")

    def add_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = time.time()
        added: list[dict[str, Any]] = []
        with self._lock:
            for raw in items:
                topic = str((raw or {}).get("topic") or "").strip()
                if not topic:
                    continue
                dur_mode = str(raw.get("duration_mode") or "shorts")
                aspect = str(raw.get("aspect_ratio") or ("9:16" if dur_mode in ("shorts", "shorts_58s") else "16:9"))
                entry = {
                    "item_id": f"bq_{int(now)}_{uuid.uuid4().hex[:6]}",
                    "topic": topic[:240],
                    "category": str(raw.get("category") or "datos_mexico"),
                    "duration_mode": dur_mode,
                    "aspect_ratio": aspect,
                    "auto_produce": bool(raw.get("auto_produce", True)),
                    "auto_publish_drafts": bool(raw.get("auto_publish_drafts", True)),
                    "include_tiktok_inbox": bool(raw.get("include_tiktok_inbox", True)),
                    "publish_mode": str(raw.get("publish_mode") or "drafts"),
                    "scheduled_publish_at": str(raw.get("scheduled_publish_at") or ""),
                    "tz_offset_minutes": int(raw.get("tz_offset_minutes") or 0),
                    "voice_config": dict(raw.get("voice_config") or {}),
                    "render_options": dict(raw.get("render_options") or {}),
                    "status": "pending",
                    "message": "En espera...",
                    "project_id": "",
                    "job_id": "",
                    "title": "",
                    "tiktok_caption": "",
                    "publish_summary": {},
                    "error": "",
                    "created_at": now,
                    "updated_at": now,
                }
                self._items.append(entry)
                added.append(dict(entry))
            self._save()
        return added

    def remove_item(self, item_id: str) -> bool:
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if it.get("item_id") != item_id or it.get("status") in ("scripting", "creating_project", "producing", "publishing")]
            changed = len(self._items) != before
            if changed:
                self._save()
            return changed

    def clear_finished(self) -> int:
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if it.get("status") not in ("completed", "failed", "cancelled")]
            removed = before - len(self._items)
            if removed:
                self._save()
            return removed

    def list_state(self) -> dict[str, Any]:
        with self._lock:
            counts = {"pending": 0, "active": 0, "paused": 0, "completed": 0, "failed": 0}
            for it in self._items:
                st = it.get("status")
                if st == "pending":
                    counts["pending"] += 1
                elif st in ("scripting", "creating_project", "producing", "publishing"):
                    counts["active"] += 1
                elif st == "paused_waiting_gemini":
                    counts["paused"] += 1
                elif st == "completed":
                    counts["completed"] += 1
                else:
                    counts["failed"] += 1
            return {
                "running": bool(self._running),
                "counts": counts,
                "items": [dict(it) for it in self._items],
            }

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._running and self._worker_thread and self._worker_thread.is_alive():
                return self.list_state()
            self._stop_event.clear()
            self._running = True
            self._save()
            self._worker_thread = threading.Thread(target=self._run_loop, daemon=True, name="batch-queue-worker")
            self._worker_thread.start()
            return self.list_state()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            self._running = False
            self._save()
            return self.list_state()

    def has_paused_items(self) -> bool:
        with self._lock:
            return any(it.get("status") == "paused_waiting_gemini" for it in self._items)

    def resume_paused(self) -> bool:
        """Llamado automáticamente cuando Gemini Pro se recupera."""
        with self._lock:
            has_paused = any(it.get("status") == "paused_waiting_gemini" for it in self._items)
            if not has_paused:
                return False
            for it in self._items:
                if it.get("status") == "paused_waiting_gemini":
                    it["status"] = "pending"
                    it["message"] = "Gemini recuperado: reanudando..."
                    it["updated_at"] = time.time()
            self._save()
        self.start()
        return True

    def update_item_platform_result(
        self,
        item_id: str,
        platform: str,
        entry: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        """Actualiza el resultado de una plataforma dentro de publish_summary y reconstruye el mensaje de estado."""
        with self._lock:
            target: Optional[dict[str, Any]] = None
            for it in self._items:
                if it.get("item_id") == item_id:
                    target = it
                    break
            if target is None:
                return None

            pub_sum = dict(target.get("publish_summary") or {})
            res_map = dict(pub_sum.get("results") or {})
            res_map[platform] = dict(entry)
            succeeded = sum(1 for r in res_map.values() if isinstance(r, dict) and r.get("ok"))
            failed = sum(1 for r in res_map.values() if isinstance(r, dict) and (not r.get("ok")) and (not r.get("skipped")))
            skipped = sum(1 for r in res_map.values() if isinstance(r, dict) and r.get("skipped"))
            pub_sum["results"] = res_map
            pub_sum["summary"] = {"succeeded": succeeded, "failed": failed, "skipped": skipped}
            target["publish_summary"] = pub_sum

            lbls: list[str] = []
            for p_key, p_tag in (("youtube", "YT"), ("facebook", "FB"), ("tiktok", "TT")):
                p_obj = res_map.get(p_key) or {}
                if p_obj.get("ok"):
                    lbls.append(f"{p_tag} ✓")
                elif not p_obj.get("skipped") and p_obj.get("error"):
                    lbls.append(f"{p_tag} ✗")
            is_sched = target.get("publish_mode") == "schedule_daily" and bool(target.get("scheduled_publish_at"))
            prefix_done = "Programado" if is_sched else "Borradores"
            tail = " · ".join(lbls) if lbls else "Sin plataformas conectadas"
            target["message"] = f"✅ ¡Video listo! {prefix_done}: {tail}"
            target["updated_at"] = time.time()
            self._save()
            return dict(target)

    def _update_item(self, item_id: str, **fields: Any) -> None:
        with self._lock:
            for it in self._items:
                if it.get("item_id") == item_id:
                    it.update(fields)
                    it["updated_at"] = time.time()
                    break
            self._save()

    def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                next_item: Optional[dict[str, Any]] = None
                with self._lock:
                    for it in self._items:
                        if it.get("status") == "pending":
                            next_item = dict(it)
                            break
                if not next_item:
                    break

                item_id = next_item["item_id"]
                try:
                    # Si aún no tiene proyecto, generar guion y crear proyecto
                    project_id = str(next_item.get("project_id") or "")
                    if not project_id:
                        if not self.generate_script_fn or not self.create_project_fn:
                            raise RuntimeError("Callbacks de cola en lote no configurados.")
                        self._update_item(item_id, status="scripting", message=f"Redactando guion para '{next_item['topic'][:45]}'...")
                        try:
                            script_res = self.generate_script_fn(next_item)
                        except Exception as sc_exc:
                            from studio.job_queue import is_fatal_gemini_auth_error
                            sc_err = str(sc_exc)
                            if is_fatal_gemini_auth_error(sc_err):
                                if self.on_gemini_auth_error_fn:
                                    try:
                                        self.on_gemini_auth_error_fn(sc_err)
                                    except Exception:
                                        pass
                                self._update_item(
                                    item_id,
                                    status="paused_waiting_gemini",
                                    error=sc_err[:250],
                                    message="⏸️ Cookies de Gemini caducadas al redactar guion. Actualiza tus cookies arriba y la cola continuará automáticamente.",
                                )
                                self._stop_event.set()
                                break
                            raise
                        if isinstance(script_res, dict) and script_res.get("_gemini_auth_expired"):
                            self._update_item(
                                item_id,
                                status="paused_waiting_gemini",
                                error="Cookies de Gemini Pro expiradas.",
                                message="⏸️ Cookies de Gemini caducadas al redactar guion. Actualiza tus cookies arriba y la cola continuará automáticamente.",
                            )
                            self._stop_event.set()
                            break
                        if self._stop_event.is_set():
                            self._update_item(item_id, status="pending", message="Pausado por el usuario.")
                            break
                        self._update_item(
                            item_id,
                            status="creating_project",
                            title=str(script_res.get("title") or next_item["topic"]),
                            message="Sintetizando voz y creando escenas...",
                        )
                        proj = self.create_project_fn(next_item, script_res)
                        project_id = str(proj.get("project_id") or "")
                        self._update_item(item_id, project_id=project_id, title=str(proj.get("title") or next_item["topic"]))

                    if not next_item.get("auto_produce") or not self.start_job_fn or not self.get_job_fn:
                        self._update_item(item_id, status="completed", message="✅ Proyecto y audio listos (sin auto-render).")
                        continue

                    self._update_item(item_id, status="producing", message="Generando imágenes con Gemini Pro y renderizando MP4...")
                    job = self.start_job_fn(project_id, next_item.get("render_options") or {})
                    job_id = str(job.get("job_id") or "")
                    self._update_item(item_id, job_id=job_id)

                    while not self._stop_event.is_set():
                        cur = self.get_job_fn(job_id)
                        if not cur:
                            self._update_item(item_id, status="failed", error="No se encontró el trabajo del servidor.", message="❌ Trabajo perdido.")
                            break
                        jst = cur.get("status")
                        if jst == "completed":
                            if next_item.get("auto_publish_drafts", True) and self.publish_drafts_fn:
                                is_sched = next_item.get("publish_mode") == "schedule_daily" and bool(next_item.get("scheduled_publish_at"))
                                pub_msg = (
                                    f"📅 Programando ({next_item.get('scheduled_publish_at')}) en YT/FB + TikTok Inbox..."
                                    if is_sched
                                    else "📤 Subiendo borradores (YouTube Privado + Facebook Borrador + TikTok Inbox)..."
                                )
                                self._update_item(
                                    item_id,
                                    status="publishing",
                                    message=pub_msg,
                                )
                                try:
                                    pub_res = self.publish_drafts_fn(project_id, next_item) or {}
                                    res_map = pub_res.get("results") or {}
                                    lbls = []
                                    for p_key, p_tag in (("youtube", "YT"), ("facebook", "FB"), ("tiktok", "TT")):
                                        p_obj = res_map.get(p_key) or {}
                                        if p_obj.get("ok"):
                                            lbls.append(f"{p_tag} ✓")
                                        elif not p_obj.get("skipped") and p_obj.get("error"):
                                            lbls.append(f"{p_tag} ✗")
                                    tt_cap = str(((res_map.get("tiktok") or {}).get("data") or {}).get("caption_used") or "").strip()
                                    tail = " · ".join(lbls) if lbls else "Sin plataformas conectadas"
                                    prefix_done = "Programado" if is_sched else "Borradores"
                                    self._update_item(
                                        item_id,
                                        status="completed",
                                        publish_summary=pub_res,
                                        tiktok_caption=tt_cap,
                                        message=f"✅ ¡Video listo! {prefix_done}: {tail}",
                                    )
                                except Exception as pub_exc:
                                    self._update_item(
                                        item_id,
                                        status="completed",
                                        error=str(pub_exc)[:200],
                                        message=f"✅ Video listo (aviso borradores: {str(pub_exc)[:80]})",
                                    )
                            else:
                                self._update_item(item_id, status="completed", message="✅ ¡Video MP4 listo!")
                            break
                        if jst == "paused_waiting_gemini":
                            self._update_item(
                                item_id,
                                status="paused_waiting_gemini",
                                message="⏸️ Cookies de Gemini caducadas (imágenes guardadas). Actualiza tus cookies arriba y continuará automáticamente.",
                                error=str(cur.get("error") or ""),
                            )
                            self._stop_event.set()
                            break
                        if jst in ("failed", "cancelled"):
                            self._update_item(
                                item_id,
                                status="failed" if jst == "failed" else "cancelled",
                                error=str(cur.get("error") or ""),
                                message=str(cur.get("message") or f"Estado: {jst}"),
                            )
                            break
                        self._update_item(item_id, message=str(cur.get("message") or "Procesando..."))
                        time.sleep(self.poll_interval_sec)

                    if self._stop_event.is_set():
                        break
                except Exception as exc:
                    logger.exception(f"Error procesando item de cola {item_id}")
                    self._update_item(item_id, status="failed", error=str(exc)[:250], message=f"❌ Error: {str(exc)[:140]}")
        finally:
            with self._lock:
                self._running = False
                self._save()

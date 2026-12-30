r"""Suite permanente de pruebas de regresión para HistorIAndo (YouTube Auto-Video Studio).

Cubre de forma determinista y sin llamadas de red reales:
1. Audio mastering y calibración vocal (Sebastián Juvenil, breath sin NaN, room tone)
2. Prompt Maestro de HistorIAndo, evaluación heurística, pulido y extracción Short spin-off
3. Auto Fact-Checker
4. Normalizador fonético (siglo XVI, CDMX, km², km/h, ADN)
5. Audio final: dos pasadas -14 LUFS y helpers de calidad
6. Saliencia 2D Stickman, badges contextuales sincronizados (matched_text) y render de sprites
7. Subtítulos ASS balanceados en 2 líneas (\N)
8. Historial multi-máquina de temas (topic_history.py)
9. Subida inteligente YouTube Short vs Video estándar (mock API)
10. Sanitizador de nombre de archivo con el mejor título (_sanitize_download_filename)
11. ProductionJobManager: cola en servidor, persistencia, pausa ante auth fatal y auto-reanude
12. Indicador de salud de sesión Gemini Pro (Activa 🟢 / Por caducar 🟡 / Caída 🔴)
13. YouTube Analytics insights (con y sin scope de retención)
14. BatchQueueManager: encolado, ejecución secuencial, persistencia y limpieza
15. Facebook Page (Reel 9:16 3 pasos + Video 16:9) y TikTok (Inbox + SELF_ONLY) con mocks
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestAudioMastering(unittest.TestCase):
    def test_breath_and_room_tone_are_finite_and_bounded(self):
        from studio.audio_mastering import generate_studio_room_tone, generate_subtle_human_breath

        breath = generate_subtle_human_breath(24000, duration_sec=0.18)
        self.assertTrue(len(breath) > 100)
        self.assertTrue(np.all(np.isfinite(breath)), "El respiro humano no debe contener NaN ni Inf")
        self.assertLessEqual(float(np.max(np.abs(breath))), 0.25)

        tone = generate_studio_room_tone(2400, sample_rate=24000)
        self.assertEqual(len(tone), 2400)
        self.assertTrue(np.all(np.isfinite(tone)))
        self.assertLessEqual(float(np.max(np.abs(tone))), 0.05)

    def test_voice_and_final_mix_mastering_finite(self):
        from studio.audio_mastering import master_audio_samples, master_final_mix_samples

        sr = 24000
        t = np.linspace(0, 0.5, sr // 2, endpoint=False, dtype=np.float32)
        sine = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        out = master_audio_samples(sine, sr, profile="podcast_natural")
        self.assertTrue(np.all(np.isfinite(out)))
        self.assertLessEqual(float(np.max(np.abs(out))), 1.0)

        mix = master_final_mix_samples(out, sr)
        self.assertTrue(np.all(np.isfinite(mix)))
        self.assertLessEqual(float(np.max(np.abs(mix))), 1.0)


class TestScriptAndFactChecker(unittest.TestCase):
    def test_topic_format_fit_and_heuristics(self):
        from studio.dynamic_topic_service import classify_topic_format_fit
        from studio.youtube_script_searcher import evaluate_script_heuristics, polish_youtube_script

        self.assertIn(classify_topic_format_fit("Historia completa del Imperio Azteca", "historia_mexico"), ("long", "both", "shorts"))
        good_script = (
            "¿Por qué el ajolote puede regenerar partes completas de su cerebro sin dejar cicatriz?\n\n"
            "En los canales de Xochimilco en 1864 científicos europeos observaron algo único: este anfibio "
            "mantiene células juveniles que reaccionan como un interruptor biológico.\n\n"
            "¿Crees que algún día la medicina humana logre replicar ese mecanismo?"
        )
        audit = evaluate_script_heuristics(good_script, duration_mode="shorts")
        self.assertIsInstance(audit, dict)
        self.assertIn("overall_score", audit)

        with patch("studio.youtube_script_searcher._generate_complete_script_package_with_ai", return_value=None):
            polished = polish_youtube_script("Desde el principio de los tiempos el ajolote fue raro. " + good_script, duration_mode="shorts")
        self.assertIsInstance(polished, dict)
        self.assertTrue(polished.get("script"))

    def test_extract_short_spinoff_script_deterministic(self):
        from studio.youtube_script_searcher import extract_short_spinoff_script

        scenes = [
            {"index": 1, "text": "¿Sabías que debajo de la Ciudad de México aún existe un lago subterráneo?"},
            {"index": 2, "text": "En 1521 los mexicas controlaban un sistema hidráulico que protegía Tenochtitlan con diques de más de 16 kilómetros."},
            {"index": 3, "text": "Durante décadas la ciudad creció sobre arcilla volcánica, provocando hundimientos de hasta 40 centímetros por año en zonas históricas."},
            {"index": 4, "text": "En la actualidad ingenieros monitorean esos niveles con satélites para evitar rupturas mayores."},
        ]
        res = extract_short_spinoff_script(
            title="El secreto hidráulico de Tenochtitlan",
            scenes=scenes,
            category="historia_mexico",
            use_ai=False,
        )
        self.assertEqual(res["source_mode"], "extractive")
        self.assertIn("#Shorts", res["title"])
        self.assertTrue(res["word_count"] >= 40)
        self.assertIn("?", res["script"])

    def test_auto_fact_check_script(self):
        from studio.youtube_script_searcher import auto_fact_check_script

        res = auto_fact_check_script(
            "En 1521 cayó Tenochtitlan tras un largo sitio en el lago de Texcoco.",
            wiki_articles=[
                {
                    "title": "Tenochtitlan",
                    "extract": "México-Tenochtitlan fue la capital del Imperio mexica y cayó el 13 de agosto de 1521.",
                    "url": "https://es.wikipedia.org/wiki/Tenochtitlan",
                }
            ],
        )
        self.assertIsInstance(res, dict)


class TestPhoneticsAndSubtitles(unittest.TestCase):
    def test_expand_roman_and_abbreviations_for_speech(self):
        import app as app_mod

        text = "En el siglo XVI en CDMX se midieron 10 km² y 120 km/h sobre el ADN."
        out = app_mod._expand_roman_numerals_for_speech(text)
        self.assertNotIn("XVI", out)
        self.assertIn("dieciséis", out.lower())

    def test_balanced_two_line_ass_formatting(self):
        import video_pipeline

        scenes = [
            {
                "index": 1,
                "text": "Este fenómeno ocurre cuando la luz cambia de velocidad al entrar en el agua",
                "start_sec": 0.0,
                "end_sec": 4.2,
                "duration_sec": 4.2,
            }
        ]
        ass_txt = video_pipeline.generate_ass_subtitles(scenes, width=1080, height=1920, subtitle_style="classic_box")
        self.assertIn("Dialogue:", ass_txt)
        self.assertIn("fenómeno", ass_txt)

    def test_download_filename_sanitizer(self):
        import app as app_mod

        name = app_mod._sanitize_download_filename("¿Por qué México tiene 12 cenotes? #Shorts / test:1", "mp4")
        self.assertTrue(name.endswith(".mp4"))
        for bad in ('/', '\\', ':', '*', '?', '"', '<', '>', '|'):
            self.assertNotIn(bad, name)


class TestBadgesAndVisualQuality(unittest.TestCase):
    def test_context_badge_trigger_and_sprite(self):
        from studio.context_badges import compute_badge_trigger_time, render_badge_sprite

        timings = [
            {"word": "En", "start": 0.0, "end": 0.2},
            {"word": "1521", "start": 0.2, "end": 0.8},
            {"word": "cayó", "start": 0.8, "end": 1.1},
            {"word": "Tenochtitlan", "start": 1.1, "end": 1.9},
        ]
        scene = {
            "duration_sec": 3.0,
            "word_timings": timings,
        }
        trig = compute_badge_trigger_time(
            scene,
            {"label": "UBICACIÓN", "value": "Ciudad de México"},
            matched_text="Tenochtitlan",
        )
        self.assertGreaterEqual(trig, 0.9)
        self.assertLessEqual(trig, 2.0)

        sprite = render_badge_sprite(
            {"kind": "stat", "label": "HUMEDAD", "value": "85%"},
            video_width=1080,
            video_height=1920,
        )
        self.assertGreater(sprite.width, 40)
        self.assertGreater(sprite.height, 20)

    def test_saliency_focal_point_and_mood_lut(self):
        from PIL import Image
        from studio.living_scene_engine import detect_smart_focal_point
        from studio.video_quality_extras import apply_scene_mood_grade, build_scene_mood_luts

        img = Image.new("RGB", (320, 180), (20, 20, 30))
        fx, fy = detect_smart_focal_point(img)
        self.assertTrue(0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0)

        luts = build_scene_mood_luts(is_2d_style=True)
        self.assertIsNotNone(luts)
        graded = apply_scene_mood_grade(Image.new("RGB", (64, 64), (120, 120, 120)), "hook", luts)
        self.assertEqual(graded.size, (64, 64))

    def test_two_pass_loudnorm_filter_builder_mock(self):
        import video_pipeline

        fake_stderr = json.dumps(
            {
                "input_i": "-19.5",
                "input_tp": "-3.2",
                "input_lra": "6.1",
                "input_thresh": "-30.0",
                "target_offset": "0.2",
            }
        )
        fake_res = MagicMock(stderr=f"INFO\n{fake_stderr}\nDONE", returncode=0)
        with patch("video_pipeline.subprocess.run", return_value=fake_res):
            flt = video_pipeline._build_two_pass_loudnorm_filter("ffmpeg", Path("dummy.wav"))
        self.assertIn("loudnorm=", flt)
        self.assertIn("I=-14", flt)


class TestTopicHistory(unittest.TestCase):
    def test_record_cover_and_dismiss(self):
        import studio.topic_history as th

        with tempfile.TemporaryDirectory() as td:
            fake_hist = Path(td) / "history.json"
            fake_proj_dir = Path(td) / "projects"
            fake_proj_dir.mkdir()
            with patch.object(th, "HISTORY_FILE", fake_hist):
                th.record_created_topic("El misterio del ajolote en Xochimilco", format_type="shorts", source="project")
                _, norm_set, fps = th.get_excluded_history_titles_and_fingerprints(fake_proj_dir)
                self.assertTrue(th.is_topic_already_covered("El misterio del ajolote en Xochimilco", norm_set, fps))
                self.assertFalse(th.is_topic_already_covered("Cómo funciona un reactor nuclear de fisión", norm_set, fps))

                th.record_created_topic("Tormenta solar de 1859", format_type="long", source="dismissed")
                _, norm2, fps2 = th.get_excluded_history_titles_and_fingerprints(fake_proj_dir)
                self.assertTrue(th.is_topic_already_covered("Tormenta solar de 1859", norm2, fps2))

                # Detección semántica por raíz (stem) y entidad distintiva + no falso positivo por estado
                th.record_created_topic("De casa de descanso en 1785 a bastión en 1847: así es Chapultepec", format_type="shorts", source="youtube")
                th.record_created_topic("Por qué bostezas con solo leer esta palabra", format_type="shorts", source="youtube")
                th.record_created_topic("Cristales gigantes bajo el desierto de Chihuahua", format_type="shorts", source="youtube")
                th.record_created_topic("Una cascada en la selva de Oaxaca", format_type="shorts", source="youtube")
                _, norm3, fps3 = th.get_excluded_history_titles_and_fingerprints(fake_proj_dir)
                self.assertTrue(th.is_topic_already_covered("El Castillo de Chapultepec: el único castillo monárquico en América", norm3, fps3))
                self.assertTrue(th.is_topic_already_covered("Por qué bostezar es tan contagioso incluso al leer", norm3, fps3))
                self.assertTrue(th.is_topic_already_covered("La Cueva de los Cristales de Naica en Chihuahua", norm3, fps3))
                self.assertFalse(th.is_topic_already_covered("La Guelaguetza tradicional en Oaxaca", norm3, fps3))


class TestYouTubeUploadAndAnalytics(unittest.TestCase):
    def test_upload_short_vs_long_metadata_and_urls(self):
        import studio.youtube_publisher as yp

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "video.mp4"
            mp4.write_bytes(b"\x00" * 1024)
            thumb = Path(td) / "thumb.png"
            thumb.write_bytes(b"\x89PNG" + b"\x00" * 2048)

            captured_bodies = []
            thumb_calls = []

            class FakeRequest:
                def __init__(self, vid_id):
                    self.vid_id = vid_id

                def next_chunk(self):
                    return None, {"id": self.vid_id}

            fake_yt = MagicMock()
            fake_yt.videos.return_value.insert.side_effect = lambda part, body, media_body: (
                captured_bodies.append(body) or FakeRequest(f"vid_{len(captured_bodies)}")
            )
            fake_yt.thumbnails.return_value.set.side_effect = lambda **kw: (
                thumb_calls.append(kw) or MagicMock(execute=lambda: {})
            )

            with (
                patch.object(yp, "_load_valid_credentials", return_value=MagicMock()),
                patch.object(yp, "probe_mp4_video_info", return_value={"width": 1080, "height": 1920, "duration_sec": 55.0, "is_vertical": True, "is_short_eligible": True}),
                patch("googleapiclient.http.MediaFileUpload", return_value=MagicMock()),
                patch("googleapiclient.discovery.build", return_value=fake_yt),
            ):
                res_short = yp.upload_project_video_to_youtube(
                    video_path=mp4,
                    title="Dato increíble de México",
                    description="Texto base\n\n⏱️ Capítulos:\n00:00 Inicio",
                    tags=["Mexico"],
                    thumbnail_path=thumb,
                    is_short=True,
                )
            self.assertTrue(res_short["is_short"])
            self.assertIn("#Shorts", captured_bodies[0]["snippet"]["title"])
            self.assertNotIn("Capítulos", captured_bodies[0]["snippet"]["description"])
            self.assertEqual(res_short["video_url"], "https://www.youtube.com/shorts/vid_1")
            self.assertEqual(len(thumb_calls), 0, "No debe subir miniatura custom en Short 9:16")

            with (
                patch.object(yp, "_load_valid_credentials", return_value=MagicMock()),
                patch.object(yp, "probe_mp4_video_info", return_value={"width": 1920, "height": 1080, "duration_sec": 320.0, "is_vertical": False, "is_short_eligible": False}),
                patch("googleapiclient.http.MediaFileUpload", return_value=MagicMock()),
                patch("googleapiclient.discovery.build", return_value=fake_yt),
            ):
                res_long = yp.upload_project_video_to_youtube(
                    video_path=mp4,
                    title="Historia de México #Shorts",
                    description="Documental #Shorts",
                    tags=["Mexico", "Shorts"],
                    thumbnail_path=thumb,
                    is_short=False,
                )
            self.assertFalse(res_long["is_short"])
            self.assertNotIn("#short", captured_bodies[1]["snippet"]["title"].lower())
            self.assertEqual(res_long["video_url"], "https://www.youtube.com/watch?v=vid_2")
            self.assertEqual(len(thumb_calls), 1, "Debe subir miniatura HD en Video 16:9")

    def test_youtube_analytics_insights(self):
        from studio.youtube_analytics import classify_video_category, compute_channel_insights_from_videos, parse_iso8601_duration

        self.assertEqual(parse_iso8601_duration("PT1M12S"), 72.0)
        self.assertEqual(parse_iso8601_duration("PT1H2M3S"), 3723.0)
        self.assertEqual(classify_video_category("El cerebro humano y el sueño"), "cuerpo_humano")
        self.assertEqual(classify_video_category("El misterio de Tenochtitlan en 1521"), "historia_mexico")

        videos = [
            {"video_id": "v1", "title": "Cenotes de Yucatán en México", "views": 1200, "likes": 120, "duration_sec": 55},
            {"video_id": "v2", "title": "Historia del Imperio Azteca en 1521", "views": 500, "likes": 45, "duration_sec": 340},
        ]
        arows = {"v1": {"average_view_percentage": 68.5, "average_view_duration": 38.0}}
        ins = compute_channel_insights_from_videos(videos, analytics_rows=arows, analytics_scope_active=True)
        self.assertTrue(ins["connected"])
        self.assertEqual(ins["top_category"], "datos_mexico")
        self.assertEqual(ins["shorts_stats"]["avg_retention_pct"], 68.5)
        self.assertTrue(ins["analytics_hint"])

    def test_shorts_58s_mode_and_live_short_status_checker(self):
        from studio.dynamic_topic_service import _resolve_category_and_format
        from studio.youtube_script_searcher import evaluate_script_heuristics
        import studio.youtube_publisher as yp

        self.assertEqual(_resolve_category_and_format("datos_mexico", "shorts_58s"), ("datos_mexico", "shorts"))

        short_58_script = (
            "¿Sabías que tu dedo meñique del pie cambia por completo cómo mantienes el equilibrio al caminar?\n\n"
            "Aunque parece pequeño, forma parte del trípode de apoyo junto con el talón y la base del dedo gordo.\n\n"
            "Cada vez que giras o pisas terreno irregular, recibe carga lateral y envía señales inmediatas al cerebro para corregir tu postura.\n\n"
            "Sin ese apoyo, los tobillos y las rodillas trabajan de más para compensar cada paso en una curva o escalera.\n\n"
            "¿Alguna vez te habías imaginado que un dedo tan pequeño sostuviera tanta estabilidad en tu cuerpo?"
        )
        audit = evaluate_script_heuristics(short_58_script, duration_mode="shorts_58s")
        self.assertFalse(any("180 palabras" in w for w in audit.get("warnings", [])))
        self.assertFalse(any("supera ~165" in w for w in audit.get("warnings", [])))

        vp_src = (ROOT_DIR / "video_pipeline.py").read_text(encoding="utf-8")
        self.assertIn("setsar=1:1", vp_src)
        self.assertIn('"-aspect"', vp_src)

        fake_yt = MagicMock()
        fake_yt.videos.return_value.list.return_value.execute.return_value = {
            "items": [
                {
                    "id": "abc12345678",
                    "status": {"uploadStatus": "processed", "privacyStatus": "public"},
                    "contentDetails": {"duration": "PT55S"},
                    "fileDetails": {"videoStreams": [{"widthPixels": 1080, "heightPixels": 1920}]},
                    "processingDetails": {"processingStatus": "succeeded"},
                }
            ]
        }
        with (
            patch.object(yp, "_load_valid_credentials", return_value=MagicMock()),
            patch("googleapiclient.discovery.build", return_value=fake_yt),
            patch("requests.head", return_value=MagicMock(status_code=200, headers={})),
        ):
            st_ok = yp.check_youtube_video_short_status("abc12345678")
        self.assertTrue(st_ok["classified_as_short"])
        self.assertEqual(st_ok["classification_status"], "short")

        with (
            patch.object(yp, "_load_valid_credentials", return_value=MagicMock()),
            patch("googleapiclient.discovery.build", return_value=fake_yt),
            patch("requests.head", return_value=MagicMock(status_code=303, headers={"Location": "https://www.youtube.com/watch?v=abc12345678"})),
        ):
            st_vid = yp.check_youtube_video_short_status("abc12345678")
        self.assertFalse(st_vid["classified_as_short"])
        self.assertEqual(st_vid["classification_status"], "regular_video")


class TestJobQueueAndGeminiHealth(unittest.TestCase):
    def test_health_transitions_and_pause_auto_resume(self):
        from studio.job_queue import ProductionJobManager, is_fatal_gemini_auth_error

        self.assertTrue(is_fatal_gemini_auth_error("Google rechazó la sesión y redirigió al login"))
        self.assertFalse(is_fatal_gemini_auth_error("Failed to generate contents. Unknown API error code: 1155"))

        with tempfile.TemporaryDirectory() as td:
            jf = Path(td) / "jobs.json"
            state = {
                "scenes": [
                    {"index": 1, "timestamp_label": "0:00-0:05", "image_url": "/existing.png"},
                    {"index": 2, "timestamp_label": "0:05-0:10", "image_url": None},
                ],
                "auth_ok": False,
                "rendered": False,
            }

            def sync_fn(_pid):
                return {"scenes": [dict(s) for s in state["scenes"]]}

            def gen_fn(_pid, sc_idx, only_if_missing=True, variation=False):
                if not state["auth_ok"]:
                    raise RuntimeError("Atención: Las cookies no están autenticadas en Google")
                for s in state["scenes"]:
                    if s["index"] == sc_idx:
                        s["image_url"] = f"/gen_{sc_idx}.png"
                        return s
                raise RuntimeError("Escena no encontrada")

            def render_fn(_pid, _opts):
                state["rendered"] = True
                return {"ok": True}

            mgr = ProductionJobManager(
                jobs_file=jf,
                generate_scene_fn=gen_fn,
                render_project_fn=render_fn,
                sync_project_fn=sync_fn,
                verify_gemini_fn=lambda: {"valid": state["auth_ok"], "email": "test@gmail.com"},
                cooldown_seconds=(0,),
            )

            # Sin cookies -> 🔴 Caída
            h_down = mgr.get_gemini_health({})
            self.assertEqual(h_down["status"], "down")
            self.assertEqual(h_down["badge_emoji"], "🔴")

            # Con cookies y sin errores -> 🟢 Activa
            mgr.notify_gemini_cookies_updated()
            h_ok = mgr.get_gemini_health({"gemini_1psid": "p1", "gemini_1psidts": "t1"})
            self.assertEqual(h_ok["status"], "active")
            self.assertEqual(h_ok["badge_emoji"], "🟢")

            # 2 errores 1155 -> 🟡 Por caducar
            mgr.record_gemini_error("API error 1155")
            mgr.record_gemini_error("API error 1155")
            self.assertEqual(mgr.get_gemini_health({"gemini_1psid": "p1", "gemini_1psidts": "t1"})["status"], "expiring")

            # Iniciar trabajo con sesión caída -> debe pausarse conservando escena 1
            job = mgr.start_production_job("proj_1", force_all=False, auto_render=True)
            for _ in range(40):
                cur = mgr.get_job(job["job_id"])
                if cur and cur["status"] == "paused_waiting_gemini":
                    break
                time.sleep(0.05)
            cur = mgr.get_job(job["job_id"])
            self.assertEqual(cur["status"], "paused_waiting_gemini")
            self.assertFalse(state["rendered"])

            # Recuperar Gemini -> auto-reanude + render automático
            state["auth_ok"] = True
            mgr.notify_gemini_cookies_updated()
            resumed = mgr.check_and_resume_paused_jobs(force_verify=True)
            self.assertIn(job["job_id"], resumed)
            for _ in range(40):
                cur2 = mgr.get_job(job["job_id"])
                if cur2 and cur2["status"] == "completed":
                    break
                time.sleep(0.05)
            self.assertEqual(mgr.get_job(job["job_id"])["status"], "completed")
            self.assertTrue(state["rendered"])
            self.assertEqual(state["scenes"][0]["image_url"], "/existing.png")
            self.assertEqual(state["scenes"][1]["image_url"], "/gen_2.png")


class TestBatchQueueAndSocialPublishers(unittest.TestCase):
    def test_batch_queue_sequential_execution(self):
        from studio.batch_queue import BatchQueueManager

        with tempfile.TemporaryDirectory() as td:
            qf = Path(td) / "batch.json"
            created = []
            bq = BatchQueueManager(
                queue_file=qf,
                generate_script_fn=lambda it: {"best_title": f"Guion: {it['topic']}", "script": "Hola mundo"},
                create_project_fn=lambda it, sr: (created.append(it["topic"]) or {"project_id": f"p_{len(created)}", "title": sr["best_title"]}),
                start_job_fn=lambda pid, _opts: {"job_id": f"j_{pid}"},
                get_job_fn=lambda jid: {"job_id": jid, "status": "completed"},
                poll_interval_sec=0.05,
            )
            bq.add_items([{"topic": "Tema A"}, {"topic": "Tema B"}])
            bq.start()
            for _ in range(40):
                st = bq.list_state()
                if not st["running"] and st["counts"]["completed"] == 2:
                    break
                time.sleep(0.05)
            st = bq.list_state()
            self.assertEqual(st["counts"]["completed"], 2)
            self.assertEqual(created, ["Tema A", "Tema B"])
            self.assertEqual(bq.clear_finished(), 2)

    def test_facebook_and_tiktok_uploads_mocked(self):
        import studio.social_publishers as sp

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "vid.mp4"
            mp4.write_bytes(b"\x00" * 4096)
            fb_cfg = Path(td) / "fb.json"
            tt_cfg = Path(td) / "tt.json"
            tt_tok = Path(td) / "tt_tok.json"

            with (
                patch.object(sp, "FB_CONFIG_FILE", fb_cfg),
                patch.object(sp, "TT_CONFIG_FILE", tt_cfg),
                patch.object(sp, "TT_TOKEN_FILE", tt_tok),
            ):
                sp.save_facebook_config("12345", "fb_tok_abc", verify=False)
                future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

                fake_start = MagicMock(status_code=200, content=b"{}", json=lambda: {"video_id": "reel_99", "upload_url": "https://rupload.facebook.com/reel_99"})
                fake_up = MagicMock(status_code=200, text="ok")
                fake_fin = MagicMock(status_code=200, content=b"{}", json=lambda: {"success": True})

                with (
                    patch.object(sp, "probe_mp4_video_info", return_value={"width": 1080, "height": 1920, "duration_sec": 45.0, "is_vertical": True}),
                    patch.object(sp.requests, "post", side_effect=[fake_start, fake_up, fake_fin]),
                ):
                    fb_res = sp.upload_video_to_facebook(mp4, "Reel test", "desc", publish_at=future_iso)
                self.assertTrue(fb_res["is_reel"])
                self.assertEqual(fb_res["video_id"], "reel_99")
                self.assertTrue(fb_res["scheduled_at"])

                fake_vid = MagicMock(status_code=200, content=b"{}", json=lambda: {"id": "fbvid_77"})
                with (
                    patch.object(sp, "probe_mp4_video_info", return_value={"width": 1920, "height": 1080, "duration_sec": 240.0, "is_vertical": False}),
                    patch.object(sp.requests, "post", return_value=fake_vid),
                ):
                    fb_vid_res = sp.upload_video_to_facebook(mp4, "Video test", "desc")
                self.assertFalse(fb_vid_res["is_reel"])
                self.assertEqual(fb_vid_res["video_id"], "fbvid_77")

                # TikTok PKCE OAuth flow (hex SHA-256)
                import hashlib
                import urllib.parse

                sp.save_tiktok_config("ck", "cs")
                auth_url, st_key = sp.start_tiktok_oauth_flow("http://127.0.0.1:7860/api/tiktok/oauth/callback")
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
                self.assertEqual(qs.get("code_challenge_method"), ["S256"])
                saved_verifier = sp._TT_PENDING_STATES[st_key]["code_verifier"]
                expected_challenge = hashlib.sha256(saved_verifier.encode("utf-8")).hexdigest()
                self.assertEqual(len(expected_challenge), 64)
                self.assertEqual(qs.get("code_challenge"), [expected_challenge])

                fake_tok_resp = MagicMock(
                    status_code=200,
                    content=b"{}",
                    json=lambda: {"access_token": "tt_pkce", "refresh_token": "rt_1", "open_id": "oid", "expires_in": 3600},
                )
                with patch.object(sp.requests, "post", return_value=fake_tok_resp) as mock_tok_post:
                    sp.finish_tiktok_oauth_flow("auth_code_1", state=st_key, redirect_uri="http://127.0.0.1:7860/api/tiktok/oauth/callback")
                posted_data = mock_tok_post.call_args.kwargs.get("data") or {}
                self.assertEqual(posted_data.get("code_verifier"), saved_verifier)

                # TikTok caption corta + hashtags + Inbox / SELF_ONLY / Public (+ fallback Sandbox)
                cap = sp.build_short_tiktok_caption("Por qué brilla la laguna #Shorts", hashtags=["Mexico", "Shorts", "Ciencia"])
                self.assertNotIn("#Shorts", cap)
                self.assertIn("#Mexico", cap)
                self.assertIn("#HistorIAndo", cap)
                self.assertLessEqual(len(cap), 220)

                tt_tok.write_text(json.dumps({"access_token": "tt_abc", "expires_at": time.time() + 3600}), encoding="utf-8")
                fake_tt_init = MagicMock(
                    status_code=200,
                    content=b"{}",
                    json=lambda: {"error": {"code": "ok"}, "data": {"publish_id": "pub_1", "upload_url": "https://open-upload.tiktokapis.com/u1"}},
                )
                fake_tt_unaudited = MagicMock(
                    status_code=403,
                    content=b"{}",
                    json=lambda: {"error": {"code": "unaudited_client_can_only_post_to_private_accounts", "message": "Sandbox"}},
                )
                fake_tt_put = MagicMock(status_code=201)
                with (
                    patch.object(sp.requests, "post", return_value=fake_tt_init),
                    patch.object(sp.requests, "put", return_value=fake_tt_put),
                ):
                    tt_inbox = sp.upload_video_to_tiktok(mp4, cap, mode="inbox")
                    tt_priv = sp.upload_video_to_tiktok(mp4, cap, mode="private")
                    tt_pub = sp.upload_video_to_tiktok(mp4, cap, mode="public")
                self.assertEqual(tt_inbox["mode"], "inbox")
                self.assertEqual(tt_priv["mode"], "private")
                self.assertEqual(tt_pub["mode"], "public")
                self.assertFalse(tt_pub["fallback_used"])

                with (
                    patch.object(sp.requests, "post", side_effect=[fake_tt_unaudited, fake_tt_init]),
                    patch.object(sp.requests, "put", return_value=fake_tt_put),
                ):
                    tt_fb = sp.upload_video_to_tiktok(mp4, cap, mode="public")
                self.assertEqual(tt_fb["mode"], "private")
                self.assertTrue(tt_fb["fallback_used"])
                self.assertEqual(tt_fb["caption_used"], cap)

                # Cuenta pública en Sandbox: public -> private (rechazado) -> inbox
                with (
                    patch.object(sp.requests, "post", side_effect=[fake_tt_unaudited, fake_tt_unaudited, fake_tt_init]),
                    patch.object(sp.requests, "put", return_value=fake_tt_put),
                ):
                    tt_inbox_fb = sp.upload_video_to_tiktok(mp4, cap, mode="public")
                self.assertEqual(tt_inbox_fb["mode"], "inbox")
                self.assertTrue(tt_inbox_fb["fallback_used"])
                self.assertEqual(tt_inbox_fb["caption_used"], cap)
                self.assertIn("Bandeja de TikTok", tt_inbox_fb["status_label"])

    def test_publish_all_three_platforms_and_partial_failure_isolation(self):
        import app as app_mod

        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "yt_test_all"
            proj_dir.mkdir(parents=True)
            (proj_dir / "video_youtube.mp4").write_bytes(b"\x00" * 1024)
            (proj_dir / "project.json").write_text(
                json.dumps(
                    {
                        "project_id": "yt_test_all",
                        "title": "Dato real de México",
                        "seo_description": "Descripción base #Mexico",
                        "hashtags": ["Mexico", "Ciencia"],
                        "aspect_ratio": "9:16",
                        "total_duration_sec": 55.0,
                    }
                ),
                encoding="utf-8",
            )

            req = app_mod.PublishAllPlatformsRequest(
                youtube=True,
                facebook=True,
                tiktok=True,
                title="Dato real de México",
                description="Desc",
                tags=["Mexico"],
            )
            with (
                patch.object(app_mod, "PROJECTS_DIR", Path(td)),
                patch("studio.youtube_publisher.upload_project_video_to_youtube", return_value={"video_id": "yt1", "is_short": True, "video_url": "https://youtube.com/shorts/yt1", "studio_url": "https://studio.youtube.com/video/yt1/edit"}),
                patch("studio.social_publishers.upload_video_to_facebook", return_value={"video_id": "fb1", "is_reel": True, "post_url": "https://facebook.com/reel/fb1"}),
                patch("studio.social_publishers.upload_video_to_tiktok", return_value={"publish_id": "tt1", "mode": "inbox", "status_label": "Inbox", "caption_used": "Dato real de México #Mexico #HistorIAndo"}),
                patch("studio.topic_history.record_created_topic"),
            ):
                out = app_mod.publish_project_all_platforms_endpoint("yt_test_all", req)
            self.assertEqual(out["summary"], {"succeeded": 3, "failed": 0, "skipped": 0})
            self.assertTrue(out["results"]["youtube"]["ok"])
            self.assertTrue(out["results"]["facebook"]["ok"])
            self.assertTrue(out["results"]["tiktok"]["ok"])

            # Si Facebook falla, YouTube y TikTok deben seguir completándose con éxito
            with (
                patch.object(app_mod, "PROJECTS_DIR", Path(td)),
                patch("studio.youtube_publisher.upload_project_video_to_youtube", return_value={"video_id": "yt2", "is_short": True}),
                patch("studio.social_publishers.upload_video_to_facebook", side_effect=RuntimeError("Token FB expirado")),
                patch("studio.social_publishers.upload_video_to_tiktok", return_value={"publish_id": "tt2", "mode": "inbox"}),
                patch("studio.topic_history.record_created_topic"),
            ):
                out2 = app_mod.publish_project_all_platforms_endpoint("yt_test_all", req)
            self.assertEqual(out2["summary"], {"succeeded": 2, "failed": 1, "skipped": 0})
            self.assertTrue(out2["results"]["youtube"]["ok"])
            self.assertFalse(out2["results"]["facebook"]["ok"])
            self.assertIn("Token FB expirado", out2["results"]["facebook"]["error"])
            self.assertTrue(out2["results"]["tiktok"]["ok"])

    def test_facebook_draft_and_batch_pause_resume_and_auto_topics(self):
        import app as app_mod
        import studio.social_publishers as sp
        from studio.batch_queue import BatchQueueManager
        from studio.job_queue import ProductionJobManager

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "draft_vid.mp4"
            mp4.write_bytes(b"\x00" * 2048)
            fb_cfg = Path(td) / "fb_draft.json"
            with patch.object(sp, "FB_CONFIG_FILE", fb_cfg):
                sp.save_facebook_config("999", "tok", verify=False)
                fake_start = MagicMock(status_code=200, content=b"{}", json=lambda: {"video_id": "dr1", "upload_url": "https://rupload.facebook.com/dr1"})
                fake_up = MagicMock(status_code=200, text="ok")
                fake_fin = MagicMock(status_code=200, content=b"{}", json=lambda: {"success": True})
                with (
                    patch.object(sp, "probe_mp4_video_info", return_value={"width": 1080, "height": 1920, "duration_sec": 45.0, "is_vertical": True}),
                    patch.object(sp.requests, "post", side_effect=[fake_start, fake_up, fake_fin]) as mp_reel,
                ):
                    r_draft = sp.upload_video_to_facebook(mp4, "Reel Draft", "desc", draft=True)
                self.assertTrue(r_draft["is_draft"])
                self.assertEqual(mp_reel.call_args_list[2].kwargs["data"]["video_state"], "DRAFT")

                fake_vid = MagicMock(status_code=200, content=b"{}", json=lambda: {"id": "dv1"})
                with (
                    patch.object(sp, "probe_mp4_video_info", return_value={"width": 1920, "height": 1080, "duration_sec": 200.0, "is_vertical": False}),
                    patch.object(sp.requests, "post", return_value=fake_vid) as mp_vid,
                ):
                    v_draft = sp.upload_video_to_facebook(mp4, "Video Draft", "desc", draft=True)
                self.assertTrue(v_draft["is_draft"])
                self.assertEqual(mp_vid.call_args.kwargs["data"]["published"], "false")
                self.assertEqual(mp_vid.call_args.kwargs["data"]["unpublished_content_type"], "DRAFT")

            # Batch queue pause on Gemini cookie expiry during scripting -> auto-resume -> auto-publish drafts
            flag = {"auth_ok": False, "drafts_called": 0}
            bq = BatchQueueManager(
                queue_file=Path(td) / "bq_pause.json",
                generate_script_fn=lambda it: (
                    {"best_title": f"OK: {it['topic']}", "script": "Guion real"}
                    if flag["auth_ok"]
                    else (_ for _ in ()).throw(RuntimeError("Cookies de Gemini Pro expiradas"))
                ),
                create_project_fn=lambda it, sr: {"project_id": "p_auto_1", "title": sr["best_title"]},
                start_job_fn=lambda pid, _o: {"job_id": f"j_{pid}"},
                get_job_fn=lambda jid: {"job_id": jid, "status": "completed"},
                publish_drafts_fn=lambda pid, _it: (
                    flag.__setitem__("drafts_called", flag["drafts_called"] + 1)
                    or {"results": {"youtube": {"ok": True}, "facebook": {"ok": True}, "tiktok": {"skipped": True}}}
                ),
                poll_interval_sec=0.05,
            )
            jm = ProductionJobManager(
                jobs_file=Path(td) / "jm_ext.json",
                verify_gemini_fn=lambda: {"valid": flag["auth_ok"], "email": "u@gmail.com"},
                on_gemini_recovered_fn=bq.resume_paused,
                has_external_paused_fn=bq.has_paused_items,
            )
            bq.add_items([{"topic": "El misterio de los cenotes", "duration_mode": "shorts_58s", "auto_publish_drafts": True}])
            bq.start()
            for _ in range(40):
                if bq.has_paused_items() and not bq.list_state()["running"]:
                    break
                time.sleep(0.05)
            self.assertTrue(bq.has_paused_items())
            self.assertEqual(jm.get_gemini_health({"gemini_1psid": "a", "gemini_1psidts": "b"})["paused_jobs_count"], 1)

            flag["auth_ok"] = True
            jm.notify_gemini_cookies_updated()
            jm.check_and_resume_paused_jobs(force_verify=True)
            for _ in range(40):
                st_b = bq.list_state()
                if not st_b["running"] and st_b["counts"]["completed"] == 1:
                    break
                time.sleep(0.05)
            st_b = bq.list_state()
            self.assertEqual(st_b["counts"]["completed"], 1)
            self.assertEqual(flag["drafts_called"], 1)
            self.assertIn("YT ✓", st_b["items"][0]["message"])
            self.assertIn("FB ✓", st_b["items"][0]["message"])

            # /api/batch-queue/add-auto round-robin diverse unseen topics (incl. anti-duplicado intra-lote)
            fake_bq = BatchQueueManager(queue_file=Path(td) / "bq_auto.json")
            req_auto = app_mod.BatchQueueAutoAddRequest(
                count=4,
                categories=["datos_mexico", "cuerpo_humano"],
                duration_mode="shorts_58s",
                auto_start=False,
            )
            fake_candidates = {
                "datos_mexico": [
                    {"title": "Los Prismas Basálticos de Huasca en Hidalgo"},
                    {"title": "Prismas Basálticos de Huasca: geometría volcánica"},  # duplicado intra-lote
                    {"title": "La misteriosa Isla Bermeja en el Golfo"},
                ],
                "cuerpo_humano": [
                    {"title": "Por qué el efecto Mpemba congela el agua caliente"},
                    {"title": "Cómo funciona la ecolocalización en los murciélagos"},
                ],
            }
            with (
                patch.object(app_mod, "BATCH_QUEUE", fake_bq),
                patch("studio.youtube_publisher.fetch_channel_video_titles", return_value=[]),
                patch("studio.topic_history.get_excluded_history_titles_and_fingerprints", return_value=([], set(), [])),
                patch(
                    "studio.dynamic_topic_service.get_more_fresh_topics",
                    side_effect=lambda category, **kw: fake_candidates.get(category, []),
                ),
            ):
                auto_out = app_mod.add_auto_batch_queue_endpoint(req_auto)
            self.assertEqual(len(auto_out["added"]), 4)
            self.assertEqual([x["category"] for x in auto_out["added"]], ["datos_mexico", "cuerpo_humano", "datos_mexico", "cuerpo_humano"])
            picked_titles = [x["topic"] for x in auto_out["added"]]
            self.assertNotIn("Prismas Basálticos de Huasca: geometría volcánica", picked_titles)

    def test_cookie_keeper_style_guard_voice_level_motifs_ass_and_daily_sched(self):
        import app as app_mod
        import video_pipeline
        from PIL import Image
        from studio.audio_mastering import level_scene_voice_rms
        from studio.gemini_session_keeper import rotate_gemini_1psidts
        from studio.job_queue import ProductionJobManager
        from studio.living_scene_engine import classify_living_motif, render_living_scene_frame
        from studio.style_guard import analyze_2d_style_consistency

        # 1. Voice RMS leveling preserves exact sample length and boosts quiet speech
        sr = 24000
        t = np.linspace(0, 0.5, sr // 2, endpoint=False, dtype=np.float32)
        quiet = (0.06 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
        leveled = level_scene_voice_rms(quiet, target_rms=0.145, max_gain_db=4.5)
        self.assertEqual(len(leveled), len(quiet))
        self.assertGreater(float(np.sqrt(np.mean(leveled ** 2))), float(np.sqrt(np.mean(quiet ** 2))))
        self.assertLessEqual(float(np.max(np.abs(leveled))), 0.96)

        # 2. Living motifs: science_sparks & sound_waves + frame render
        self.assertEqual(classify_living_motif("Dos estrellas muertas y un átomo en el espacio"), "science_sparks")
        self.assertEqual(classify_living_motif("El primer mensaje del telégrafo y su señal"), "sound_waves")
        base_img = Image.new("RGB", (256, 256), (25, 35, 60))
        f1 = render_living_scene_frame(base_img, 0.4, 3.0, "átomo en el espacio", 256, 256)
        f2 = render_living_scene_frame(base_img, 0.4, 3.0, "el eco del telégrafo", 256, 256)
        self.assertEqual(f1.size, (256, 256))
        self.assertEqual(f2.size, (256, 256))

        # 3. Smart ASS subtitles: auto-scale long 9:16 words & highlight numbers
        scenes = [
            {
                "index": 1,
                "text": "En 1851 nació el sistema de telecomunicaciones mexicano",
                "start_sec": 0.0,
                "end_sec": 4.0,
                "duration_sec": 4.0,
            }
        ]
        ass_out = video_pipeline.generate_ass_subtitles(scenes, width=1080, height=1920, subtitle_style="hormozi_yellow")
        self.assertIn(r"\fscx82\fscy82", ass_out)
        self.assertIn("&H00F8BD38&", ass_out)

        # 4. Daily batch schedule spacing (1 day apart)
        s0 = app_mod._compute_batch_daily_schedule_iso(0, "18:00", 360)
        s1 = app_mod._compute_batch_daily_schedule_iso(1, "18:00", 360)
        self.assertNotEqual(s0, s1)
        self.assertTrue(s0.endswith("T18:00"))
        self.assertTrue(s1.endswith("T18:00"))

        with tempfile.TemporaryDirectory() as td:
            # 5. 2D style guard approves flat image and flags noisy random texture
            flat_p = Path(td) / "flat.png"
            noisy_p = Path(td) / "noisy.png"
            Image.new("RGB", (256, 256), (240, 235, 220)).save(flat_p)
            rng = np.random.default_rng(7)
            Image.fromarray(rng.integers(0, 256, (256, 256, 3), dtype=np.uint8)).save(noisy_p)
            self.assertTrue(analyze_2d_style_consistency(flat_p)["is_2d_consistent"])
            self.assertFalse(analyze_2d_style_consistency(noisy_p)["is_2d_consistent"])

            # 6. RotateCookies mock updates settings.json
            sf = Path(td) / "settings.json"
            sdict = {"gemini_1psid": "psid_1", "gemini_1psidts": "sidts-old", "gemini_cookies_list": []}
            fake_resp = MagicMock(status_code=200, headers={}, cookies={"__Secure-1PSIDTS": "sidts-new-999"})
            with patch("curl_cffi.requests.post", return_value=fake_resp):
                r_rot = rotate_gemini_1psidts(sdict, settings_file=sf)
            self.assertTrue(r_rot["rotated"])
            self.assertEqual(sdict["gemini_1psidts"], "sidts-new-999")
            self.assertTrue(sf.exists())

            # 7. ProductionJobManager triggers auto_recapture_fn before giving up
            state = {"valid": False, "recaptured": 0, "resumed": False}
            def _verify():
                return {"valid": state["valid"], "email": "auto@gmail.com"}
            def _recap():
                state["recaptured"] += 1
                state["valid"] = True
                return {"ok": True}
            jm = ProductionJobManager(
                jobs_file=Path(td) / "jm_recap.json",
                verify_gemini_fn=_verify,
                auto_recapture_fn=_recap,
                has_external_paused_fn=lambda: True,
                on_gemini_recovered_fn=lambda: state.__setitem__("resumed", True),
            )
            jm.check_and_resume_paused_jobs(force_verify=True)
            self.assertEqual(state["recaptured"], 1)
            self.assertTrue(state["resumed"])

    def test_error_1095_fallback_no_attachment_and_real_cooldown(self):
        import video_pipeline
        from studio.job_queue import ProductionJobManager, is_fatal_gemini_auth_error, is_gemini_rate_limit_error

        msg_1095 = "Sesión de Gemini Pro: Failed to generate contents (stream). Unknown API error code: 1095. This might be a temporary Google service issue."
        self.assertTrue(is_gemini_rate_limit_error(msg_1095))
        self.assertFalse(is_fatal_gemini_auth_error(msg_1095))

        # 1. Fallback sin adjunto en generate_image_for_scene
        from PIL import Image
        with tempfile.TemporaryDirectory() as td:
            ref_p = Path(td) / "ref.png"
            out_p = Path(td) / "out.png"
            Image.new("RGB", (64, 64), (240, 240, 240)).save(ref_p)
            calls = []

            def fake_gen(prompt, width, height, reference_image_path=None, **kw):
                calls.append(reference_image_path)
                if reference_image_path is not None:
                    return None, msg_1095
                return Image.new("RGB", (64, 64), (200, 220, 240)), ""

            with patch.object(video_pipeline, "_generate_with_gemini_pro_web", side_effect=fake_gen):
                video_pipeline.generate_image_for_scene(
                    prompt="Test 2D stickman",
                    width=64,
                    height=64,
                    dest_path=out_p,
                    reference_image_path=ref_p,
                )
            self.assertEqual(len(calls), 2)
            self.assertIsNotNone(calls[0])
            self.assertIsNone(calls[1])
            self.assertTrue(out_p.exists())

            # 2. Enfriamiento real en ProductionJobManager sin martillar ni reanudar antes de tiempo
            gen_calls = []
            scenes = [{"index": i, "timestamp_label": f"0:0{i}", "image_url": None} for i in range(1, 5)]

            def sync_fn(_pid):
                return {"scenes": [dict(s) for s in scenes]}

            def gen_fn(_pid, sc_idx, only_if_missing=True, variation=False):
                gen_calls.append(sc_idx)
                raise RuntimeError(msg_1095)

            jm = ProductionJobManager(
                jobs_file=Path(td) / "jm_rl.json",
                generate_scene_fn=gen_fn,
                sync_project_fn=sync_fn,
                verify_gemini_fn=lambda: {"valid": True, "email": "ok@gmail.com"},
                cooldown_seconds=(0,),
            )
            job = jm.start_production_job("proj_rl", auto_render=False)
            deadline = time.time() + 4.0
            cur = None
            while time.time() < deadline:
                cur = jm.get_job(job["job_id"])
                if cur and cur["status"] == "paused_waiting_gemini":
                    break
                time.sleep(0.05)
            self.assertEqual(cur["status"], "paused_waiting_gemini")
            self.assertEqual(len(gen_calls), 2, "Debe detenerse tras 2 fallos seguidos 1095 sin martillar a Google")
            self.assertGreater(cur["retry_after"], time.time() + 500.0)
            self.assertEqual(
                jm.get_gemini_health({"gemini_1psid": "p", "gemini_1psidts": "t"})["badge_label"],
                "Enfriando",
            )
            # Tick automático NO debe reanudar mientras dura el enfriamiento aunque verify_gemini sea True
            self.assertEqual(jm.check_and_resume_paused_jobs(force_verify=False), [])

    def test_style_guard_text_artifact_and_decimal_comparison_badges(self):
        from PIL import Image, ImageDraw
        from studio.context_badges import (
            _interpolate_badge_number_text,
            build_animated_badge_sprites,
            extract_scene_context_badges,
        )
        from studio.style_guard import analyze_2d_style_consistency

        # 1. Decimal interpolation preserves decimal point
        mid_ph = _interpolate_badge_number_text("pH 1.5 vs Neutro 7.0", "comparison", 0.5)
        self.assertIn(".", mid_ph)
        self.assertEqual(_interpolate_badge_number_text("pH 1.5 vs Neutro 7.0", "comparison", 1.0), "pH 1.5 vs Neutro 7.0")

        # 2. Comparison badge extraction & dual-bar sprite rendering
        badges = extract_scene_context_badges([
            {"index": 1, "text": "El sonido viaja 4 veces más rápido bajo el agua.", "duration_sec": 4.0}
        ])
        self.assertIn(0, badges)
        self.assertEqual(badges[0]["kind"], "comparison")
        sprites = build_animated_badge_sprites(badges[0], 1080, 1920, steps=4)
        self.assertEqual(len(sprites), 4)
        self.assertGreater(sprites[-1].height, 60)

        # 3. Style guard text-artifact detection on synthetic label image vs clean image
        with tempfile.TemporaryDirectory() as td:
            clean_p = Path(td) / "clean.png"
            text_p = Path(td) / "text_band.png"
            Image.new("RGB", (256, 256), (240, 236, 225)).save(clean_p)
            ti = Image.new("RGB", (256, 256), (245, 245, 245))
            d = ImageDraw.Draw(ti)
            # Simulate dense crisp pseudo-text glyph strokes in one horizontal band
            for x in range(28, 180, 6):
                d.rectangle([x, 112, x + 2, 126], fill=(10, 10, 10))
            ti.save(text_p)
            sg_clean = analyze_2d_style_consistency(clean_p)
            sg_txt = analyze_2d_style_consistency(text_p)
            self.assertTrue(sg_clean["is_2d_consistent"])
            self.assertFalse(sg_clean["has_text_artifact_risk"])
            self.assertGreater(sg_txt["text_artifact_score"], sg_clean["text_artifact_score"])

    def test_mexican_phonetics_stereo_audio_and_evolving_music(self):
        import app as app_mod
        import video_pipeline
        from studio.audio_mastering import (
            _apply_dynamic_deesser,
            _apply_subtle_tube_warmth,
            master_final_mix_stereo,
            stereoize_background_bed,
        )

        # 1. Dual Mexican/Nahuatl/Scientific phonetic normalization
        src = "En 500 a. C. en Xochimilco los mexicas movían 12 km³ y usaban LiDAR."
        spoken = app_mod.enhance_spanish_prosody_for_youtube(src, expressive_mode=False)
        self.assertIn("antes de Cristo", spoken)
        self.assertIn("Sochimilco", spoken)
        self.assertIn("meshicas", spoken)
        self.assertIn("kilómetros cúbicos", spoken)
        self.assertIn("Láidar", spoken)

        # 2. Dynamic de-esser + subtle tube warmth finite & preserves length
        sr = 24000
        t = np.linspace(0, 0.4, int(sr * 0.4), endpoint=False, dtype=np.float32)
        sig = (0.2 * np.sin(2 * np.pi * 180 * t) + 0.15 * np.sin(2 * np.pi * 6500 * t)).astype(np.float32)
        warm = _apply_subtle_tube_warmth(sig, sr=sr)
        deessed = _apply_dynamic_deesser(warm, sr=sr)
        self.assertEqual(len(deessed), len(sig))
        self.assertTrue(np.all(np.isfinite(deessed)))

        # 3. True stereo bed & stereo final mix mastering (L != R for bed, shape == (N, 2))
        bed = (0.15 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        st_bed = stereoize_background_bed(bed, sr=sr, width=0.65, delay_ms=11.0)
        self.assertEqual(st_bed.shape, (len(bed), 2))
        self.assertGreater(float(np.max(np.abs(st_bed[:, 0] - st_bed[:, 1]))), 0.005)
        st_master = master_final_mix_stereo(st_bed, sample_rate=sr)
        self.assertEqual(st_master.shape, (len(bed), 2))
        self.assertTrue(np.all(np.isfinite(st_master)))

        # 4. Evolving multi-layer music generator
        mus = video_pipeline.generate_royalty_free_music("warm_story", duration_sec=24.0, sr=sr)
        self.assertEqual(len(mus), int(sr * 24.0))
        self.assertTrue(np.all(np.isfinite(mus)))

    def test_facebook_copy_long_lived_exchange_and_mp4_quality_gate(self):
        import subprocess
        import imageio_ffmpeg
        import studio.social_publishers as sp
        from studio.video_quality_extras import validate_rendered_mp4_quality

        # 1. Facebook Reel copy strips #Shorts and Chapters
        fb_t, fb_d = sp.build_facebook_reel_copy(
            title="¿Por qué brilla el mar en Oaxaca? #Shorts",
            seo_description="En Manialtepec el agua brilla de noche.\n\n⏱️ Capítulos:\n00:00 Inicio\n00:25 Ciencia\n\n#Oaxaca #Shorts",
            hashtags=["#Oaxaca", "#Shorts", "#Ciencia"],
            pinned_comment="¿Irías de noche? 👇",
            is_reel=True,
        )
        self.assertNotIn("#short", fb_t.lower())
        self.assertNotIn("#short", fb_d.lower())
        self.assertNotIn("Capítulos", fb_d)
        self.assertIn("#HistorIAndo", fb_d)
        self.assertIn("¿Irías de noche?", fb_d)

        # 2. Long-lived Page token exchange mock
        r1 = MagicMock(status_code=200, content=b"{}", json=lambda: {"access_token": "LONG_USER_TOK"})
        r2 = MagicMock(status_code=200, content=b"{}", json=lambda: {"access_token": "PERM_PAGE_TOK"})
        with patch("studio.social_publishers.requests.get", side_effect=[r1, r2]):
            tok, ok = sp.exchange_facebook_long_lived_page_token("12345", "SHORT_TOK", "APP_ID", "APP_SEC")
        self.assertTrue(ok)
        self.assertEqual(tok, "PERM_PAGE_TOK")

        # 3. MP4 Quality Gate on real tiny synthetic stereo MP4
        with tempfile.TemporaryDirectory() as td:
            mp4_p = Path(td) / "sample.mp4"
            ff = imageio_ffmpeg.get_ffmpeg_exe()
            cmd = [
                ff, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=0x2a5a9a:s=320x568:d=1.5:r=30",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-vf", "setsar=1:1",
                "-c:a", "aac", "-ac", "2", "-ar", "44100",
                "-shortest", str(mp4_p),
            ]
            # Pad video slightly with testsrc or write larger size check mock
            subprocess.run(cmd, check=True)
            # Synthesized tiny MP4 is <30KB if flat color; check real gate with size patch or richer source
            if mp4_p.stat().st_size < 31 * 1024:
                cmd_rich = [
                    ff, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=1.5",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                    "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-vf", "setsar=1:1",
                    "-c:a", "aac", "-ac", "2", "-ar", "44100",
                    "-shortest", str(mp4_p),
                ]
                subprocess.run(cmd_rich, check=True)
            qg = validate_rendered_mp4_quality(mp4_p, expected_duration_sec=1.5, require_stereo=True)
            self.assertTrue(qg["passed"], f"Quality gate warnings: {qg}")
            self.assertFalse(qg["fatal"])
            self.assertEqual(qg["audio_channels"], 2)

    def test_sebastian_default_voice_and_dedicated_mastering(self):
        import app as app_mod
        from studio.audio_mastering import _apply_plosive_pop_guard, master_audio_samples

        # 1. Sebastián es la primera voz en el catálogo Edge y default en los request models
        edge_keys = list(app_mod.EDGE_NEURAL_VOICE_CATALOG.keys())
        self.assertEqual(edge_keys[0], "es-VE-SebastianNeural")
        proj_req = app_mod.YouTubeProjectRequest(script="Texto de prueba suficientemente largo para validar.")
        self.assertEqual(proj_req.voice, "es-VE-SebastianNeural")
        self.assertEqual(proj_req.pitch_hz, 2)
        prev_req = app_mod.YouTubeVoicePreviewRequest()
        self.assertEqual(prev_req.voice, "es-VE-SebastianNeural")
        self.assertEqual(prev_req.pitch_hz, 2)

        # 2. Calibración juvenil sin pitch metálico + variación orgánica real entre hook / body / twist
        rate_p, pitch_p = app_mod._resolve_natural_edge_params("es-VE-SebastianNeural", 1.0, 2, True)
        self.assertLessEqual(pitch_p, 0)
        self.assertGreater(rate_p, 0)
        _, p_hook, _, _, r_hook = app_mod._compute_scene_dynamic_prosody(1, 5, "Gancho inicial.", 1.0, 2, 0.25, True)
        _, p_twist, _, _, r_twist = app_mod._compute_scene_dynamic_prosody(3, 5, "Sin embargo todo cambió.", 1.0, 2, 0.25, True)
        _, p_fact, _, _, r_fact = app_mod._compute_scene_dynamic_prosody(2, 5, "Mide 512 metros de profundidad.", 1.0, 2, 0.25, True)
        self.assertEqual(r_hook, "hook")
        self.assertEqual(r_twist, "twist")
        self.assertEqual(r_fact, "key_fact")
        self.assertEqual(p_hook, 0)
        self.assertEqual(p_fact, -1)
        self.assertEqual(p_twist, -2)

        # 3. Guardia anti-plosivos y cadena dedicada de masterización para Sebastián
        sr = 24000
        t = np.linspace(0, 0.5, sr // 2, endpoint=False, dtype=np.float32)
        sig = (0.28 * np.sin(2 * np.pi * 80 * t) + 0.18 * np.sin(2 * np.pi * 240 * t) + 0.12 * np.sin(2 * np.pi * 6800 * t)).astype(np.float32)
        guarded = _apply_plosive_pop_guard(sig, sr=sr)
        self.assertEqual(len(guarded), len(sig))
        self.assertTrue(np.all(np.isfinite(guarded)))
        out = master_audio_samples(sig, sr, profile="podcast_natural", voice_id="es-VE-SebastianNeural")
        self.assertEqual(len(out), len(sig))
        self.assertTrue(np.all(np.isfinite(out)))
        self.assertLessEqual(float(np.max(np.abs(out))), 1.0)

    def test_batch_retry_facebook_drafts_endpoint(self):
        import app as app_mod
        from studio.batch_queue import BatchQueueManager

        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "projects"
            p1 = pdir / "proj_done_ok"
            p2 = pdir / "proj_need_fb"
            for p in (p1, p2):
                p.mkdir(parents=True)
                (p / "video_youtube.mp4").write_bytes(b"\x00" * 1024)
                (p / "project.json").write_text(
                    json.dumps({
                        "project_id": p.name,
                        "title": f"Titulo {p.name}",
                        "seo_description": "Desc #Shorts",
                        "hashtags": ["#Mexico", "#Shorts"],
                        "pinned_comment": "¿Qué opinas?",
                        "aspect_ratio": "9:16",
                        "total_duration_sec": 42.0,
                    }),
                    encoding="utf-8",
                )
            bq = BatchQueueManager(queue_file=Path(td) / "bq.json")
            added = bq.add_items([
                {"topic": "Tema ya en FB", "category": "datos_mexico", "duration_mode": "shorts_58s"},
                {"topic": "Tema faltante en FB", "category": "curiosidades", "duration_mode": "shorts_58s"},
            ])
            id_ok, id_miss = added[0]["item_id"], added[1]["item_id"]
            with bq._lock:
                bq._items[0]["status"] = "completed"
                bq._items[0]["project_id"] = "proj_done_ok"
                bq._items[0]["publish_summary"] = {
                    "summary": {"succeeded": 2, "failed": 0, "skipped": 0},
                    "results": {
                        "youtube": {"ok": True, "skipped": False, "data": {"video_id": "y1"}},
                        "facebook": {"ok": True, "skipped": False, "data": {"video_id": "fb_old"}},
                    },
                }
                bq._items[1]["status"] = "completed"
                bq._items[1]["project_id"] = "proj_need_fb"
                bq._items[1]["publish_summary"] = {
                    "summary": {"succeeded": 1, "failed": 1, "skipped": 0},
                    "results": {
                        "youtube": {"ok": True, "skipped": False, "data": {"video_id": "y2"}},
                        "facebook": {"ok": False, "skipped": False, "error": "expired"},
                    },
                }
                bq._save()

            uploaded_paths = []
            def fake_fb_upload(video_path, title, description, draft=False, **kw):
                uploaded_paths.append((video_path.parent.name, draft, title, description))
                return {"video_id": "fb_new_999", "is_reel": True, "is_draft": True, "format_label": "Borrador Reel"}

            with (
                patch.object(app_mod, "PROJECTS_DIR", pdir),
                patch.object(app_mod, "BATCH_QUEUE", bq),
                patch("studio.social_publishers.get_facebook_status", return_value={"connected": True, "page_id": "123"}),
                patch("studio.social_publishers.upload_video_to_facebook", side_effect=fake_fb_upload),
            ):
                res = app_mod.retry_batch_facebook_drafts_endpoint(app_mod.BatchRetryFacebookRequest())

            self.assertEqual(res["uploaded"], 1)
            self.assertEqual(res["failed"], 0)
            self.assertEqual(res["skipped"], 1)
            self.assertEqual(len(uploaded_paths), 1)
            self.assertEqual(uploaded_paths[0][0], "proj_need_fb")
            self.assertTrue(uploaded_paths[0][1])
            self.assertNotIn("#short", uploaded_paths[0][3].lower())

            updated_items = {it["item_id"]: it for it in res["state"]["items"]}
            self.assertTrue(updated_items[id_miss]["publish_summary"]["results"]["facebook"]["ok"])
            self.assertIn("YT ✓ · FB ✓", updated_items[id_miss]["message"])
            self.assertEqual(updated_items[id_ok]["publish_summary"]["results"]["facebook"]["data"]["video_id"], "fb_old")

            # Verificar que project.json también registró la subida a Facebook
            saved_meta = json.loads((p2 / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_meta["social_uploads"]["facebook"]["video_id"], "fb_new_999")

    def test_facebook_user_token_auto_resolved_to_page_token(self):
        import studio.social_publishers as sp

        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "fb_cfg.json"
            r_page = MagicMock(
                status_code=200,
                content=b"{}",
                json=lambda: {"id": "1493085673882620", "name": "Historiando", "access_token": "REAL_PAGE_TOKEN"},
            )
            with (
                patch.object(sp, "FB_CONFIG_FILE", cfg_file),
                patch("studio.social_publishers.requests.get", return_value=r_page),
            ):
                st = sp.save_facebook_config("1493085673882620", "USER_TOKEN_ONLY", verify=True)
            self.assertTrue(st["connected"])
            saved = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["page_access_token"], "REAL_PAGE_TOKEN")
            self.assertEqual(saved["page_name"], "Historiando")

            # Fallback a /me/accounts si /{page_id} no devuelve access_token
            r_no_tok = MagicMock(status_code=200, content=b"{}", json=lambda: {"id": "1493085673882620", "name": "Historiando"})
            r_acc = MagicMock(
                status_code=200,
                content=b"{}",
                json=lambda: {"data": [{"id": "1493085673882620", "name": "Historiando", "access_token": "ACC_PAGE_TOKEN"}]},
            )
            with patch("studio.social_publishers.requests.get", side_effect=[r_no_tok, r_acc]):
                tok_res, nm_res, conv = sp._resolve_page_access_token("1493085673882620", "USER_TOKEN_ONLY")
            self.assertTrue(conv)
            self.assertEqual(tok_res, "ACC_PAGE_TOKEN")
            self.assertEqual(nm_res, "Historiando")

    def test_ensure_16_9_thumbnail_waits_for_bg_cover_and_fallback(self):
        import threading
        import app as app_mod
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "projects"
            # Caso 1: esperar a que un hilo en segundo plano escriba la portada IA 1280x720 antes de subir a YouTube
            proj1 = pdir / "yt_wait_cover"
            proj1.mkdir(parents=True)
            (proj1 / "video_youtube.mp4").write_bytes(b"\x00" * 1024)
            (proj1 / "project.json").write_text(
                json.dumps({
                    "project_id": "yt_wait_cover",
                    "title": "Video largo 16:9",
                    "seo_description": "Descripcion larga",
                    "hashtags": ["#Historia"],
                    "aspect_ratio": "16:9",
                    "total_duration_sec": 180.0,
                    "scenes": [{"index": 1, "text": "Escena uno"}],
                }),
                encoding="utf-8",
            )

            def _delayed_writer():
                time.sleep(0.25)
                Image.new("RGB", (1280, 720), (30, 80, 140)).save(proj1 / "miniatura_youtube_1280x720.png")

            bg_t = threading.Thread(target=_delayed_writer, daemon=True)
            captured_thumb = []

            def fake_yt_upload(**kw):
                captured_thumb.append(kw.get("thumbnail_path"))
                return {"video_id": "yt_16_9_ok", "is_short": False, "thumbnail_uploaded": True}

            with (
                patch.object(app_mod, "PROJECTS_DIR", pdir),
                patch.object(app_mod, "_ACTIVE_AI_COVER_THREADS", {"yt_wait_cover": bg_t}),
                patch("studio.youtube_publisher.upload_project_video_to_youtube", side_effect=fake_yt_upload),
            ):
                bg_t.start()
                out = app_mod.publish_project_all_platforms_endpoint(
                    "yt_wait_cover",
                    app_mod.PublishAllPlatformsRequest(youtube=True, facebook=False, tiktok=False, yt_upload_thumbnail=True),
                )
            self.assertTrue(out["results"]["youtube"]["ok"])
            self.assertEqual(len(captured_thumb), 1)
            self.assertIsNotNone(captured_thumb[0])
            self.assertEqual(captured_thumb[0].name, "miniatura_youtube_1280x720.png")

            # Caso 2: si no hay hilo ni cookies de Gemini, respaldo automático con generate_project_thumbnails
            proj2 = pdir / "yt_fallback_cover"
            (proj2 / "images").mkdir(parents=True)
            Image.new("RGB", (1280, 720), (80, 120, 60)).save(proj2 / "images" / "scene_001.png")
            (proj2 / "project.json").write_text(
                json.dumps({
                    "project_id": "yt_fallback_cover",
                    "title": "Video largo sin Gemini cover",
                    "aspect_ratio": "16:9",
                    "total_duration_sec": 150.0,
                    "scenes": [{"index": 1, "text": "El secreto de Tenochtitlan en 1521", "image_url": "/sc1.png"}],
                }),
                encoding="utf-8",
            )
            with (
                patch.object(app_mod, "PROJECTS_DIR", pdir),
                patch.object(app_mod, "_ACTIVE_AI_COVER_THREADS", {}),
                patch.object(app_mod, "_start_background_ai_cover_if_missing", return_value=False),
            ):
                fb_path = app_mod._ensure_16_9_thumbnail_ready_before_upload("yt_fallback_cover", timeout_sec=1.0)
            self.assertIsNotNone(fb_path)
            self.assertTrue(fb_path.exists())
            self.assertEqual(fb_path.name, "miniatura_youtube_1280x720.png")


if __name__ == "__main__":
    unittest.main()

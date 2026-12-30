"""Renovación automática de cookies de Gemini Pro (keep-alive RotateCookies + auto-recaptura headless).

Permite que un lote largo de videos continúe sin interrupciones manuales:
1. `rotate_gemini_1psidts(...)`: rota `__Secure-1PSIDTS` directamente contra `accounts.google.com/RotateCookies`.
2. `recapture_cookies_headless_chrome(...)`: si una cookie ya caducó y existe un perfil guardado en
   `.gemini_pro_browser/`, abre Chrome/Edge en modo invisible (`--headless=new`) unos segundos, extrae las
   cookies frescas de `gemini.google.com/app` y actualiza `settings.json`.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("studio.gemini_session_keeper")

ROTATE_COOKIES_URL = "https://accounts.google.com/RotateCookies"


def _find_browser_executable() -> Optional[str]:
    candidates = (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    )
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def _build_cookie_dict(image_settings: dict[str, Any]) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for entry in (image_settings.get("gemini_cookies_list") or []):
        name = str(entry.get("name") or "").strip()
        val = str(entry.get("value") or "").strip()
        if name and val:
            cookies[name] = val
    for key, cname in (
        ("gemini_1psid", "__Secure-1PSID"),
        ("gemini_1psidts", "__Secure-1PSIDTS"),
        ("gemini_osid", "__Secure-OSID"),
    ):
        v = str(image_settings.get(key) or "").strip()
        if v:
            cookies[cname] = v
    return cookies


def _save_settings_atomic(settings_file: Optional[Path], image_settings: dict[str, Any]) -> None:
    if not settings_file:
        return
    try:
        tmp = settings_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(image_settings, indent=2), encoding="utf-8")
        tmp.replace(settings_file)
    except Exception as exc:
        logger.debug(f"No se pudo guardar {settings_file}: {exc}")


def _upsert_cookie_list(image_settings: dict[str, Any], name: str, value: str, domain: str = ".google.com") -> None:
    clist = list(image_settings.get("gemini_cookies_list") or [])
    updated = False
    for c in clist:
        if c.get("name") == name:
            c["value"] = value
            updated = True
    if not updated:
        clist.append({"name": name, "value": value, "domain": domain})
    image_settings["gemini_cookies_list"] = clist


def rotate_gemini_1psidts(
    image_settings: dict[str, Any],
    settings_file: Optional[Path] = None,
    timeout_sec: float = 12.0,
) -> dict[str, Any]:
    """Ejecuta RotateCookies para extender la vida de `__Secure-1PSIDTS` antes de que expire."""
    cookies = _build_cookie_dict(image_settings)
    if not cookies.get("__Secure-1PSID"):
        return {"ok": False, "rotated": False, "message": "Sin __Secure-1PSID guardado."}

    try:
        import curl_cffi.requests as cffi_requests

        headers = {
            "Content-Type": "application/json",
            "Origin": "https://accounts.google.com",
            "Referer": "https://gemini.google.com/",
        }
        payload = '[000,"-0000000000000000000"]'
        resp = cffi_requests.post(
            ROTATE_COOKIES_URL,
            headers=headers,
            cookies=cookies,
            data=payload,
            impersonate="chrome",
            timeout=timeout_sec,
        )
        new_ts = ""
        try:
            new_ts = str(resp.cookies.get("__Secure-1PSIDTS") or "").strip()
        except Exception:
            new_ts = ""

        if not new_ts:
            set_cookie_hdr = str(resp.headers.get("set-cookie") or "")
            if "__Secure-1PSIDTS=" in set_cookie_hdr:
                frag = set_cookie_hdr.split("__Secure-1PSIDTS=", 1)[1]
                cand = frag.split(";", 1)[0].strip()
                if cand and cand.startswith("sidts-"):
                    new_ts = cand

        if resp.status_code == 200 and new_ts:
            prev_ts = str(image_settings.get("gemini_1psidts") or "").strip()
            image_settings["gemini_1psidts"] = new_ts
            _upsert_cookie_list(image_settings, "__Secure-1PSIDTS", new_ts, ".google.com")
            _upsert_cookie_list(image_settings, "__Secure-3PSIDTS", new_ts, ".google.com")
            _save_settings_atomic(settings_file, image_settings)
            return {
                "ok": True,
                "rotated": new_ts != prev_ts,
                "new_1psidts_prefix": new_ts[:12],
                "message": "Cookie __Secure-1PSIDTS renovada automáticamente.",
            }
        return {
            "ok": resp.status_code == 200,
            "rotated": False,
            "status_code": resp.status_code,
            "message": f"RotateCookies respondió HTTP {resp.status_code} sin nueva cookie 1PSIDTS.",
        }
    except Exception as exc:
        logger.debug(f"RotateCookies falló: {exc}")
        return {"ok": False, "rotated": False, "message": str(exc)[:180]}


def recapture_cookies_headless_chrome(
    profile_dir: Path,
    image_settings: dict[str, Any],
    settings_file: Optional[Path] = None,
    port: int = 9235,
    timeout_sec: float = 16.0,
) -> dict[str, Any]:
    """Abre silenciosamente el perfil aislado `.gemini_pro_browser` en `--headless=new` para recapturar cookies frescas."""
    pdir = Path(profile_dir).resolve()
    if not pdir.exists() or not (pdir / "Default").exists():
        return {"ok": False, "cookies_count": 0, "message": "No existe perfil guardado en .gemini_pro_browser."}

    browser_exe = _find_browser_executable()
    if not browser_exe:
        return {"ok": False, "cookies_count": 0, "message": "No se encontró Chrome ni Edge."}

    import curl_cffi.requests
    import requests

    proc = None
    found_psid = ""
    found_psidts = ""
    found_osid = ""
    found_cookies: list[dict[str, str]] = []

    try:
        si = None
        creationflags = 0
        if hasattr(subprocess, "STARTUPINFO"):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            creationflags = subprocess.CREATE_NO_WINDOW

        proc = subprocess.Popen(
            [
                browser_exe,
                "--headless=new",
                "--disable-gpu",
                f"--user-data-dir={pdir}",
                f"--remote-debugging-port={port}",
                "--remote-allow-origins=*",
                "--no-first-run",
                "--no-default-browser-check",
                "https://gemini.google.com/app",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            startupinfo=si,
            creationflags=creationflags,
        )

        deadline = time.time() + float(timeout_sec)
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                tabs_resp = requests.get(f"http://127.0.0.1:{port}/json", timeout=2)
                if tabs_resp.status_code == 200:
                    tabs = tabs_resp.json()
                    ws_url = None
                    for tb in tabs:
                        tb_url = str(tb.get("url") or "")
                        if (
                            tb.get("webSocketDebuggerUrl")
                            and tb_url.startswith("https://gemini.google.com")
                            and "accounts.google.com" not in tb_url
                        ):
                            ws_url = tb["webSocketDebuggerUrl"]
                            break
                    if ws_url:
                        with curl_cffi.requests.Session() as sess:
                            ws = sess.ws_connect(ws_url)
                            ws.send_json(
                                {
                                    "id": 1,
                                    "method": "Runtime.evaluate",
                                    "params": {
                                        "expression": "Boolean(window.WIZ_global_data && window.WIZ_global_data.SNlM0e && !document.querySelector('a[href*=\"ServiceLogin\"]'))",
                                        "returnByValue": True,
                                    },
                                }
                            )
                            eval_msg = ws.recv_json()
                            is_live = bool(((eval_msg.get("result") or {}).get("result") or {}).get("value"))
                            if is_live:
                                time.sleep(2.5)
                                ws.send_json({"id": 2, "method": "Network.getAllCookies"})
                                msg = ws.recv_json()
                                raw_cookies = ((msg.get("result") or {}).get("cookies")) or []
                                cmap = {
                                    str(c.get("name")): str(c.get("value"))
                                    for c in raw_cookies
                                    if "google.com" in str(c.get("domain") or "") and c.get("name") and c.get("value")
                                }
                                if cmap.get("__Secure-1PSID") and cmap.get("__Secure-1PSIDTS"):
                                    found_psid = cmap["__Secure-1PSID"]
                                    found_psidts = cmap["__Secure-1PSIDTS"]
                                    found_osid = cmap.get("__Secure-OSID") or cmap.get("OSID") or ""
                                    found_cookies = [
                                        {
                                            "name": str(c.get("name")),
                                            "value": str(c.get("value")),
                                            "domain": str(c.get("domain") or ".google.com"),
                                        }
                                        for c in raw_cookies
                                        if "google.com" in str(c.get("domain") or "") and c.get("name") and c.get("value")
                                    ]
                                    break
            except Exception:
                pass
            time.sleep(1.0)
    except Exception as exc:
        logger.debug(f"Auto-recaptura headless falló: {exc}")
        return {"ok": False, "cookies_count": 0, "message": str(exc)[:180]}
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    if not (found_psid and found_psidts):
        return {
            "ok": False,
            "cookies_count": 0,
            "message": "El perfil aislado no devolvió sesión activa de Gemini (requiere login visible 1 vez).",
        }

    image_settings["gemini_1psid"] = found_psid
    image_settings["gemini_1psidts"] = found_psidts
    if found_osid:
        image_settings["gemini_osid"] = found_osid
    image_settings["gemini_cookies_list"] = found_cookies
    image_settings["provider"] = "gemini_pro"
    _save_settings_atomic(settings_file, image_settings)
    return {
        "ok": True,
        "cookies_count": len(found_cookies),
        "message": f"Cookies frescas recapturadas silenciosamente ({len(found_cookies)} cookies).",
    }

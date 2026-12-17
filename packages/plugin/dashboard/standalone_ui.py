"""Authenticated standalone Cockpit shell served at ``GET /api/plugins/hermes-swarm/ui``.

Wave 28.21A. The browser/IDE-webview counterpart to the in-process Desktop plugin: one
self-contained HTML document (well under the 400 KB initial-boot budget) that mounts the
prebuilt cockpit bundle, hands it the authenticated viewer identity and locale direction,
and declares the ``plugin-rpc-v1`` client contract. No host internals are imported and the
route reuses the same viewer/token resolution as the other read routes.
"""

from __future__ import annotations

import html
import json
import os
import secrets
from typing import Any

from . import auth as _auth
from .auth import Request, Response

__all__ = [
    "UI_PATH",
    "PLUGIN_JS_PATH",
    "RPC_PROTOCOL",
    "SUPPORTED_LOCALES",
    "RTL_LOCALES",
    "INITIAL_BOOT_BUDGET_BYTES",
    "normalize_locale",
    "locale_direction",
    "locale_metadata",
    "render_ui_shell",
    "ui",
]

UI_PATH = "/ui"
PLUGIN_JS_PATH = "/api/plugins/hermes-swarm/plugin.js"
RPC_PROTOCOL = "plugin-rpc-v1"
#: Languages the standalone shell can boot in; the plugin ships matching locale packs.
SUPPORTED_LOCALES: tuple[str, ...] = ("en", "ar")
RTL_LOCALES: frozenset[str] = frozenset({"ar"})
INITIAL_BOOT_BUDGET_BYTES = 400 * 1024


def normalize_locale(raw: Any) -> str:
    """Return a supported locale id (``en`` when unknown), normalizing ``ar-SA`` -> ``ar``."""
    text = str(raw or "").strip().lower().replace("_", "-")
    if not text:
        return "en"
    base = text.split("-", 1)[0]
    return base if base in SUPPORTED_LOCALES else "en"


def locale_direction(locale: Any) -> str:
    """``rtl`` for right-to-left locales (Arabic), ``ltr`` otherwise."""
    return "rtl" if normalize_locale(locale) in RTL_LOCALES else "ltr"


def locale_metadata(locale: Any) -> dict[str, Any]:
    """Descriptor shared with the frontend boot config (locale, direction, rtl flag)."""
    loc = normalize_locale(locale)
    rtl = loc in RTL_LOCALES
    return {"locale": loc, "dir": "rtl" if rtl else "ltr", "rtl": rtl}


def _detect_locale(request: Any, explicit: str = "") -> str:
    if str(explicit or "").strip():
        return normalize_locale(explicit)
    if request is not None:
        query_locale = _auth._query_param(request, "locale")
        if query_locale:
            return normalize_locale(query_locale)
        headers = getattr(request, "headers", None) or {}
        try:
            accept = str(headers.get("accept-language") or headers.get("Accept-Language") or "")
        except Exception:
            accept = ""
        if accept:
            return normalize_locale(accept.split(",", 1)[0].split(";", 1)[0])
    return normalize_locale(os.environ.get("HERMES_SWARM_LOCALE") or "en")


def _json_for_script(payload: dict[str, Any]) -> str:
    """JSON safe to embed inside a ``<script type="application/json">`` element."""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def render_ui_shell(
    *,
    viewer: str = "",
    swarm: str = "",
    locale: str = "en",
    nonce: str = "",
    plugin_js: str = PLUGIN_JS_PATH,
) -> str:
    """Build the standalone HTML shell (no host imports, no inline executable JS)."""
    meta = locale_metadata(locale)
    loc = meta["locale"]
    direction = meta["dir"]
    boot = {
        "plugin": "hermes-swarm",
        "viewer": str(viewer or ""),
        "swarm": str(swarm or ""),
        "locale": loc,
        "dir": direction,
        "rtl": meta["rtl"],
        "rpc_protocol": RPC_PROTOCOL,
        "plugin_js": plugin_js,
    }
    nonce_attr = f' nonce="{html.escape(nonce, quote=True)}"' if nonce else ""
    title = "Hermes Swarm Cockpit" if loc != "ar" else "واجهة سرب هيرميس"
    skip = "Skip to cockpit" if loc != "ar" else "تخطَّ إلى لوحة القيادة"
    landing = "Agent Desktop Environment" if loc != "ar" else "بيئة سطح مكتب الوكلاء"
    css = (
        ":root{color-scheme:dark light}"
        "html,body{margin:0;height:100%;background:#0b0f14;color:#e6edf3;"
        "font-family:system-ui,-apple-system,Segoe UI,sans-serif}"
        "#hermes-swarm-root{display:flex;min-height:100vh;flex-direction:column}"
        ".hs-skip{position:absolute;left:-999px;top:0;padding:.5rem .75rem;background:#111;color:#fff}"
        ".hs-skip:focus{left:.5rem;top:.5rem;z-index:10}"
        ".hs-landing{flex:1;display:grid;place-items:center;text-align:center;padding:1.5rem}"
        "[dir='rtl'] .hs-landing{direction:rtl}"
    )
    return (
        "<!doctype html>\n"
        f'<html lang="{html.escape(loc, quote=True)}" dir="{direction}">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="dark light">\n'
        f'<meta name="hermes-swarm-rpc" content="{RPC_PROTOCOL}">\n'
        f'<meta name="hermes-swarm-locale" content="{html.escape(loc, quote=True)}">\n'
        f'<meta name="hermes-swarm-dir" content="{direction}">\n'
        f"<title>{html.escape(title)}</title>\n"
        f"<style{nonce_attr}>{css}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<a class="hs-skip" href="#hermes-swarm-cockpit">{html.escape(skip)}</a>\n'
        '<div id="hermes-swarm-root">\n'
        f'<main id="hermes-swarm-cockpit" class="hs-landing" tabindex="-1" role="main" '
        f'aria-label="{html.escape(title, quote=True)}">\n'
        f"<h1>{html.escape(landing)}</h1>\n"
        "</main>\n"
        "</div>\n"
        f'<script type="application/json" id="hermes-swarm-boot"{nonce_attr}>'
        f"{_json_for_script(boot)}</script>\n"
        f'<script type="module" src="{html.escape(plugin_js, quote=True)}" defer'
        f' data-viewer="{html.escape(boot["viewer"], quote=True)}"'
        f' data-swarm="{html.escape(boot["swarm"], quote=True)}"'
        f' data-locale="{html.escape(loc, quote=True)}"'
        f' data-dir="{direction}"{nonce_attr}></script>\n'
        "</body>\n"
        "</html>\n"
    )


def ui(
    viewer: str = "",
    swarm: str = "",
    locale: str = "",
    request: Request = None,
    response: Response = None,
) -> Any:
    """``GET /ui``: authenticated standalone shell or the typed refusal envelope."""
    eff_viewer, _aliases, err_payload = _auth._resolve_viewer_or_error(request, viewer, "", response)
    if err_payload is not None:
        return err_payload
    limited = _auth._rate_limited(
        request,
        eff_viewer,
        response,
        bucket="read",
        limit=_auth.READ_PER_MINUTE,
        peer_limit=_auth.READ_PEER_PER_MINUTE,
    )
    if limited is not None:
        return limited
    loc = _detect_locale(request, locale)
    nonce = secrets.token_urlsafe(16)
    body = render_ui_shell(
        viewer=eff_viewer,
        swarm=str(swarm or "").strip(),
        locale=loc,
        nonce=nonce,
    )
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            f"style-src 'self' 'nonce-{nonce}'; "
            "connect-src 'self' ws: wss:; img-src 'self' data: blob:; "
            "frame-ancestors 'self'; base-uri 'none'"
        ),
    }
    return Response(content=body, status_code=200, media_type="text/html; charset=utf-8", headers=headers)

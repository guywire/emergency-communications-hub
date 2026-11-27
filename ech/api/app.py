"""
ech/api/app.py
--------------
FastAPI application. Exposes:
  GET  /                        → serves the HTMX UI
  GET  /ws                      → WebSocket push channel
  GET  /api/messages            → paginated message log
  POST /api/messages            → send a message
  GET  /api/channels            → adapter health
  GET  /api/nodes/{adapter}     → mesh node list
  GET  /api/contacts            → contact list
  POST /api/contacts            → create/update contact
  DELETE /api/contacts/{id}     → delete contact
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, File, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ech.core.models import Priority
from ech import __version__ as ECH_VERSION
from ech.core import identity

if TYPE_CHECKING:
    from ech.core.cat_rigctld import CATController

log = logging.getLogger(__name__)

# PSKReporter rate-limit: 1 upstream request per 5 minutes per IP (their TOS).
# _psk_last_upstream is a GLOBAL gate — regardless of cache key, we never fire
# more than one real HTTP request to PSKReporter per _PSK_CACHE_TTL window.
# Without this, multiple cache keys (map=no-callsign, settings=KN0O|20m) each
# get their own 5-min timer and together exceed the rate limit.
_psk_cache: dict = {}          # key → (timestamp, payload)
_PSK_CACHE_TTL = 300           # seconds
_psk_last_upstream: float = 0.0     # monotonic timestamp of last real upstream request
_psk_default_callsign: str = ""    # operator callsign — used when API caller omits callsign
_psk_stats: dict = {"last_success": None, "last_failure": None, "last_error": None, "total_fetches": 0}

# POTA/SOTA activation spots — no documented rate limit like PSKReporter's TOS,
# just a courteous short cache so a busy map (auto-refresh + multiple browser
# tabs) doesn't re-poll on every render.
_pota_cache: dict = {}         # key → (timestamp, payload)
_POTA_CACHE_TTL = 60           # seconds
_sota_spot_cache: dict = {}    # key → (timestamp, payload)
_SOTA_CACHE_TTL = 60           # seconds
# Summit lat/lon never changes, so this cache has no TTL — it only grows.
_sota_summit_cache: dict = {}  # (associationCode, summitCode) → (lat, lon, name)

# DX cluster (via dxsummit.fi's plain-HTTP JSON mirror — no telnet client needed)
# backs the general DX, IOTA, and BOTA overlays, since IOTA/BOTA activators are
# spotted on the same cluster network tagged in the spot comment rather than
# through a dedicated API of their own.
_dxc_cache: dict = {}           # key(limit) → (timestamp, geocoded spot list)
_DXC_CACHE_TTL = 60             # seconds
# dxsummit's dx_/de_ latitude/longitude are used directly (longitude is
# west-positive there and negated on read) — see _fetch_dxcluster_spots.

# Package update (apt-get update && upgrade) runs in the background since it
# can take minutes — tracked here so /api/system/update/status can be polled
# instead of holding the triggering request open.
_update_state: dict = {"running": False, "started_at": None, "finished_at": None,
                        "exit_code": None, "log": []}
_UPDATE_LOG_MAX_LINES = 500

UI_DIR = Path(__file__).parent.parent / "ui"

# How often an open WebSocket re-checks that its login session still exists.
WS_SESSION_RECHECK_SEC = 60

# O100: ECH reverse-proxied under a sub-path (e.g. https://host/ech/ behind
# Caddy's `handle_path /ech/*`, which strips the prefix before forwarding)
# instead of a dedicated host/port at "/". Every template hardcodes absolute
# paths (fetch('/api/...'), new WebSocket('wss://host/ws'), href="/...",
# src="/...") — rather than editing every call site in every template,
# static href/src/action attributes are rewritten at render time
# (rewrite_base_path_links), and a tiny runtime patch injected first (before
# any other script) wraps fetch()/WebSocket() so same-origin absolute paths
# get the prefix too (base_path_patch_script). Both are no-ops when
# base_path is "". Pure functions (no app state) so they're unit-testable
# without constructing the full FastAPI app.
def atomic_write_yaml(path, cfg: dict) -> None:
    """Write `cfg` to `path` as YAML atomically.

    Real incident, 2026-10-09: every config.yaml write site in this file
    used to open the live path directly in "w" mode and stream
    `yaml.dump(cfg, f, ...)` straight into it. `open(path, "w")` truncates
    the file the instant it's opened — if the dump then throws partway
    through serializing (or a second concurrent request raced this one;
    neither held a lock), the file was left truncated. That happened for
    real: an operator's adapter-config save left config.yaml unparseable
    ("unexpected end of file"), and ECH could not restart at all.

    Fix: render the full YAML to a string FIRST (so any serialization
    error happens before the live file is touched at all), then write to
    a sibling temp file and `os.replace()` it into place — on POSIX and
    Windows alike, `os.replace` is atomic, so the live file is only ever
    swapped for a complete, valid one, never left half-written.
    """
    import os
    import yaml
    from pathlib import Path
    path = Path(path)
    # safe_dump, not dump: config.yaml is always read back with safe_load()
    # elsewhere, and safe_dump raises cleanly on any value it can't
    # represent in standard YAML instead of silently emitting a
    # !!python/object:... tag for it (plain dump's default behavior).
    rendered = yaml.safe_dump(cfg, default_flow_style=False, allow_unicode=True)
    tmp_path = path.with_name(path.name + ".tmp")
    # config.yaml holds API keys and passwords: owner-only (0600), never the
    # umask default (0644, world-readable).
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(rendered)
        os.chmod(tmp_path, 0o600)   # O_CREAT's mode is ignored if the file already existed
    except PermissionError:
        # Live incident 2026-10-10: /etc/ech is root-owned (the ech service
        # user owns config.yaml but can't create files beside it), so the
        # temp file failed and EVERY settings save returned "permission
        # denied" from rc247 on. deploy/install.sh now chowns the directory;
        # until then (or on any install laid out that way) fall back to
        # writing in place. The YAML is already fully rendered above, so a
        # serialisation error still can't truncate the file — only a crash
        # during the few-ms write itself could.
        logging.getLogger(__name__).warning(
            "config write: cannot create %s (directory not writable by this user) — "
            "writing %s in place; fix with: sudo chown ech:ech %s", tmp_path, path, path.parent)
        with open(path, "w", encoding="utf-8") as f:
            f.write(rendered)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return
    os.replace(tmp_path, path)


_HREF_SRC_RE = re.compile(r'\b(href|src|action)="/(?!/)')


def rewrite_base_path_links(content: str, base_path: str) -> str:
    if not base_path:
        return content
    return _HREF_SRC_RE.sub(lambda m: f'{m.group(1)}="{base_path}/', content)


def base_path_patch_script(base_path: str) -> str:
    bp = base_path
    return (
        "window.ECH_BASE_PATH=" + repr(bp) + ";"
        "(function(){"
        "if(!" + ("true" if bp else "false") + ")return;"
        "var bp=" + repr(bp) + ";"
        "var _fetch=window.fetch;"
        "window.fetch=function(input,init){"
        "if(typeof input==='string'&&input.charAt(0)==='/'&&input.charAt(1)!=='/'){input=bp+input;}"
        "return _fetch(input,init);};"
        "var _WS=window.WebSocket;"
        "window.WebSocket=function(url,protocols){"
        "if(typeof url==='string'){"
        "var m=url.match(/^(wss?:\\/\\/[^/]+)(\\/.*)$/);"
        "if(m&&m[2].charAt(0)==='/'&&m[2].charAt(1)!=='/'){url=m[1]+bp+m[2];}"
        "}"
        "return protocols!==undefined?new _WS(url,protocols):new _WS(url);};"
        "window.WebSocket.prototype=_WS.prototype;"
        "})();"
    )


def create_app(router, db, anomaly_engine=None, wx_service=None, aq_service=None, wb_service=None, mm_coverage_service=None, pota_service=None, auth=None, ech_state=None, mc_bridge=None, gps_reader=None, secure_cookies: bool = False, cat_ctrl=None, ca_cert_pem: bytes | None = None, config_path: str | None = None, mc_hub_compare=None, goes_service=None, net_probe=None) -> FastAPI:
    global _psk_default_callsign
    _op_callsign = "N0CALL"   # injected into pages as window.ECH_CALLSIGN
    # Build PSKReporter User-Agent from config: PSKReporter TOS requires a real
    # contact email so they can reach the app author if needed. A fake .local
    # address causes 503s from their infrastructure.
    # base_path (O100): lets ECH be reverse-proxied under a sub-path, e.g.
    # https://host/ech/ instead of a dedicated hostname/port at "/" — the
    # previous behavior only worked at "/" because the UI templates hardcode
    # absolute paths (/api/..., /ws, href="/...") and FastAPI had no
    # root_path configured. Normalized to "" (no prefix) or "/xxx" (leading
    # slash, no trailing slash).
    _base_path = ""
    _legal_in_config = ""   # set by scripts/install.sh when the installer's terms were accepted
    # server.admin_networks (O182): source networks allowed to reach admin pages/APIs
    # at all, whatever the account's role — e.g. home LAN yes, wider AREDN mesh no.
    # Empty/unset = no network restriction (previous behavior).
    _admin_networks: list = []
    if config_path:
        try:
            import yaml as _yaml
            _cfg = _yaml.safe_load(open(config_path, encoding="utf-8"))
            _legal_in_config = str(_cfg.get("legal_accepted") or "")
            _op_callsign  = (_cfg.get("operator", {}) or {}).get("callsign", "N0CALL")
            _psk_default_callsign = _op_callsign.split("-")[0]  # strip SSID
            # Outbound identity for every third-party service (identity.py):
            # this install's own callsign + contact email, never a shared one.
            identity.configure(_cfg)
            if not identity.email():
                log.warning("Contact email not set (Settings → PSKReporter, or operator.contact_email "
                            "in config.yaml) — NWS/PSKReporter/NOAA ask for one so they can reach "
                            "you instead of blocking you")
            _raw_base_path = str((_cfg.get("server", {}) or {}).get("base_path", "") or "").strip()
            if _raw_base_path:
                _base_path = "/" + _raw_base_path.strip("/")
            for _net in (_cfg.get("server", {}) or {}).get("admin_networks") or []:
                try:
                    _admin_networks.append(ipaddress.ip_network(str(_net), strict=False))
                except ValueError:
                    log.warning("server.admin_networks: ignoring invalid network %r", _net)
        except Exception:
            pass

    app = FastAPI(title="SignalMatrix", version=ECH_VERSION, root_path=_base_path)
    app.state.base_path = _base_path     # "" or "/xxx" — see _render_template()
    app.state.cat_ctrl = cat_ctrl        # CATController instance (may be None)
    app.state.ca_cert_pem = ca_cert_pem  # CA cert PEM for /ca.crt download (may be None)
    app.state.config_path = config_path  # Path to config.yaml (for live editing)

    # ── Role helpers ──────────────────────────────────────────────────────
    from fastapi import HTTPException

    def _admin_network_ok(request) -> bool:
        """True if the client's address may reach admin paths (server.admin_networks)."""
        if not _admin_networks:
            return True
        try:
            addr = ipaddress.ip_address(request.client.host)
        except (AttributeError, TypeError, ValueError):
            return False
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return any(addr in net for net in _admin_networks)

    async def _admin_required(request: Request):
        """Raise 403 if the caller is not an admin. No-op when auth is disabled."""
        if not _admin_network_ok(request):
            raise HTTPException(status_code=403, detail="Admin access is not allowed from this network")
        if not auth:
            return
        from ech.core.auth import SESSION_COOKIE
        token = request.cookies.get(SESSION_COOKIE, "")
        session = await auth.get_session(token)
        if not session or session.get("role") != "admin":
            raise HTTPException(status_code=403, detail="Admin access required")

    # ── Auth middleware ───────────────────────────────────────────────────
    # Public paths that don't require login
    PUBLIC_PATHS = {"/login", "/change-password", "/api/auth/login", "/api/auth/change-password",
                    "/api/health", "/ws", "/static", "/favicon.ico",
                    "/ca.crt", "/tls-setup", "/phonebook.xml",
                    "/phonebook-meshphone.xml", "/phonebook-streams.xml",
                    "/meshphone", "/meshphone/", "/meshphone/map.json", "/meshphone/cameras.json",
                    "/cameras", "/cameras/", "/meshphone/services.json", "/aredn", "/aredn/",
                    "/meshphone/trunks.json"}

    def _is_loopback(request) -> bool:
        try:
            addr = ipaddress.ip_address(request.client.host)
        except (AttributeError, TypeError, ValueError):
            return False
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return addr.is_loopback

    def _cross_site(request) -> bool:
        """True when a browser says this request came from another site.

        Origin (or Referer when a browser omits Origin) must name the host the
        request was sent to. Requests carrying neither are non-browser clients
        (curl, scripts) and pass - cross-site attacks need a victim's browser,
        and browsers send Origin on every cross-site POST/PUT/PATCH/DELETE.
        """
        from urllib.parse import urlsplit
        src = request.headers.get("origin") or request.headers.get("referer")
        if not src:
            return False
        if src == "null":       # sandboxed iframe / file:// - never our own pages
            return True
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").lower()
        return urlsplit(src).netloc.lower() != host

    # Paths/prefixes that require admin role (operators are blocked).
    # Covers the settings page, all adapter mutations, user management,
    # bridge rules, system commands, and message log wipe.
    ADMIN_PATHS = {"/settings", "/simulation"}
    ADMIN_PREFIXES = (
        "/api/adapters/",        # all adapter mutations (enable, channel, rename…)
        "/api/users",            # user CRUD
        "/api/config",           # config sections (channels, …)
        "/api/bridge-rules",     # bridge rules + status (was uncovered: lives outside /api/config)
        "/api/adapter-config",   # full config.yaml read/write (contains credentials)
        "/api/meshcore-bridge",  # MQTT bridge toggle
        "/api/phones",           # desk phones: log in as their admin, change settings
        "/api/system/",          # service restarts, reboot
        "/api/anomalies/clear",
        "/api/messages/clear",
    )

    @app.middleware("http")
    async def auth_middleware(request, call_next):
        path = request.url.path
        method = request.method
        # Cross-site request forgery: a page on another site can make the
        # browser POST here with the operator's session cookie. Refuse any
        # state-changing request whose Origin/Referer is another site.
        if method in ("POST", "PUT", "PATCH", "DELETE") and _cross_site(request):
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
        # Prometheus scrape: no login needed from this machine only.
        if path == "/metrics" and _is_loopback(request):
            return await call_next(request)
        # Network gate for admin paths (server.admin_networks) — applies before, and
        # regardless of, login/role, so a mesh client can't use even an admin account.
        is_admin_path = (
            path in ADMIN_PATHS or
            any(path.startswith(p) for p in ADMIN_PREFIXES)
        )
        # Read-only adapter GETs (health, node list, packet log) are allowed for operators
        is_readonly_adapter = (
            path.startswith("/api/adapters/") and method == "GET"
        )
        if is_admin_path and not is_readonly_adapter and not _admin_network_ok(request):
            from fastapi.responses import RedirectResponse, JSONResponse
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Admin access is not allowed from this network"},
                                    status_code=403)
            return RedirectResponse(url="/?access=denied", status_code=302)
        # Allow public paths and static files
        if not auth:
            return await call_next(request)
        is_public = (
            path in PUBLIC_PATHS or
            path.startswith("/static/") or
            path.startswith("/api/auth/") or
            path.startswith("/yealink/") or   # desk-phone XML pages: own key + LAN check per route
            path.startswith("/peer/v1/") or   # the exchange with other map copies: mesh/LAN check per route
            path.startswith("/meshphone/tiles/")   # map tiles for the mesh page: same check as the page
        )
        if is_public:
            return await call_next(request)
        # Check session cookie
        from ech.core.auth import SESSION_COOKIE
        from fastapi.responses import RedirectResponse, JSONResponse
        token = request.cookies.get(SESSION_COOKIE, "")
        session = await auth.get_session(token)
        if not session:
            # API requests get 401, page requests get redirect
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            return RedirectResponse(url=f"/login?next={path}", status_code=302)

        # Force password change if flagged (SEC-01)
        if session.get("must_change_pw") and path not in ("/change-password", "/api/auth/change-password"):
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Password change required", "must_change_pw": True}, status_code=403)
            return RedirectResponse(url="/change-password", status_code=302)

        # Admin-only enforcement: page GETs redirect, API calls get 403
        if is_admin_path and not is_readonly_adapter and session.get("role") != "admin":
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Admin access required"}, status_code=403)
            return RedirectResponse(url="/?access=denied", status_code=302)

        # Viewer role: can watch every page (map, messages, reports, Ham Log)
        # and log their own QSOs, but can't cause any adapter to transmit or
        # change any config. This is an ALLOWLIST, not a denylist of specific
        # "send" endpoints — a denylist has to be remembered and updated every
        # time a new transmit-capable endpoint is added (that's exactly how
        # time-sync, PBX, and Winlink connect slipped through the first pass).
        # Anything not explicitly listed here is blocked by default for a
        # state-changing (POST/PUT/DELETE) request.
        # (/api/auth/* — logout, self password-change — never reaches this
        # check at all: it's matched as a public path above and returns early.)
        VIEWER_ALLOWED_MUTATIONS = (
            "/api/hamlog/",              # logging a QSO isn't transmitting
            "/api/ping",                 # trace probe — diagnostic, not a composed message
            "/api/user/map-profiles",    # a user's own map-layer preferences
            "/api/user/muted",           # a user's own muted adapters / channels
        )
        if session.get("role") == "viewer" and method in ("POST", "PUT", "DELETE"):
            if not any(path == p or path.startswith(p) for p in VIEWER_ALLOWED_MUTATIONS):
                if path.startswith("/api/"):
                    return JSONResponse({"detail": "Viewer accounts are view-only"}, status_code=403)
                return RedirectResponse(url="/?access=denied", status_code=302)

        return await call_next(request)

    @app.middleware("http")
    async def security_headers_middleware(request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
        # X-Frame-Options is the older/wider-supported equivalent of the CSP
        # frame-ancestors directive above — kept alongside it as defense in
        # depth for any client that doesn't honor CSP.
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # HSTS only means something over HTTPS; the plain-HTTP port (the AREDN
        # mesh can't carry encrypted traffic) must not be told to upgrade.
        if secure_cookies and request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=63072000; includeSubDomains"
            )
        return response

    # ── Static files ──────────────────────────────────────────────────────
    static_dir = UI_DIR / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    # ── WebSocket ─────────────────────────────────────────────────────────

    # ── WebSocket admission ──────────────────────────────────────────────
    # WebSockets bypass the HTTP middleware's Origin check and role rules, so
    # each endpoint admits callers here: same-site Origin, a live session,
    # no pending forced password change, and (optionally) not a viewer.
    async def _ws_admit(ws: WebSocket, allow_viewer: bool = True):
        """Return the session token ("" when auth is off) or None after closing."""
        if _cross_site(ws):
            await ws.close(code=4403)
            return None
        if not auth:
            return ""
        from ech.core.auth import SESSION_COOKIE
        token = ws.cookies.get(SESSION_COOKIE, "")
        session = await auth.get_session(token)
        if not session or session.get("must_change_pw"):
            await ws.close(code=4401)
            return None
        if not allow_viewer and session.get("role") == "viewer":
            await ws.close(code=4403)
            return None
        return token

    async def _ws_session_watch(ws: WebSocket, token: str):
        """Close an open socket once its session ends (logout, expiry,
        password change, user deleted) - otherwise it kept streaming."""
        if not auth:
            return
        while True:
            await asyncio.sleep(WS_SESSION_RECHECK_SEC)
            session = await auth.get_session(token)
            if not session or session.get("must_change_pw"):
                log.info("WS %s: session ended, closing", ws.client)
                try:
                    await ws.close(code=4401)
                except Exception:
                    pass
                return

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        # Live-update push channel for every dashboard page. Server -> browser
        # only; anything the browser sends is a keepalive and ignored.
        token = await _ws_admit(ws)
        if token is None:
            return
        await ws.accept()
        router.add_ws_client(ws)
        log.info("WS client connected: %s", ws.client)
        watch = asyncio.ensure_future(_ws_session_watch(ws, token))
        try:
            while True:
                await ws.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            watch.cancel()
            router.remove_ws_client(ws)
            log.info("WS client disconnected: %s", ws.client)

    @app.websocket("/ws/remote-hw")
    async def remote_hw_endpoint(ws: WebSocket):
        """Browser-hosted hardware bridge: the operator's browser opens a
        device (Web Serial → MeshCore node, Web Audio → radio audio) and pumps
        raw bytes here; server adapters with a browser transport read/write
        through ech.core.remote_hw.registry. See remote_hw.py for the framing."""
        from ech.core.remote_hw import registry as hw_registry
        import json as _json
        # Viewers are refused: a bridge session carries the radio's traffic
        # both ways and replaces whatever bridge is already connected.
        token = await _ws_admit(ws, allow_viewer=False)
        if token is None:
            return
        await ws.accept()
        try:
            hello = _json.loads(await ws.receive_text())
            role = hello.get("role")
            adapter_name = str(hello.get("adapter", "")).strip()
            if role not in ("serial", "audio") or not adapter_name:
                await ws.send_text(_json.dumps({"type": "error", "detail": "bad hello"}))
                await ws.close(code=4400)
                return
            try:
                sess = hw_registry.register(role, adapter_name)
            except ValueError as exc:
                await ws.send_text(_json.dumps({"type": "error", "detail": str(exc)}))
                await ws.close(code=4409)
                return
        except Exception:
            await ws.close(code=4400)
            return

        def _browser_mismatch() -> str | None:
            """Why no adapter will use this session, or None if one will.
            (Live case: an adapter saved with transport: serial while its node
            was plugged into the browser — the page looked connected but the
            server kept trying to open a local port.)"""
            adapters = getattr(router, "_adapters", {}) or {}
            if role == "audio":
                users = [a for a in adapters.values()
                         if getattr(a, "_browser_session", None) == adapter_name
                         and str(getattr(a, "_input_device", "")).lower() == "browser"]
                return None if users else (
                    f'No CW/RTTY/PSK31 adapter listens on audio session "{adapter_name}" — set '
                    f'input_device: browser and browser_session: {adapter_name} on the adapter.')
            a = adapters.get(adapter_name)
            if a is None:
                return (f'No adapter named "{adapter_name}" is configured — add one in Settings with '
                        f'that exact name and transport "browser".')
            transport = getattr(a, "_transport_type", None) or getattr(a, "_transport", None)
            if transport is not None and str(transport).lower() != "browser":
                return (f'Adapter "{adapter_name}" is set to transport "{transport}", so the server is '
                        f'not using this browser connection — change its transport to "browser" in '
                        f'Settings and restart SignalMatrix.')
            return None

        async def _pump_tx():
            while True:
                data = await sess.next_tx()
                await ws.send_bytes(data)

        tx_task = None
        watch_task = None
        try:
            # Inside the try so any failure here still unregisters the session
            # (otherwise it lingers "alive" and the next connect logs a stale replace).
            await ws.send_text(_json.dumps({"type": "ready", "adapter": adapter_name, "role": role}))
            mismatch = _browser_mismatch()
            if mismatch:
                log.warning("RemoteHW: %s", mismatch)
                await ws.send_text(_json.dumps({"type": "warning", "detail": mismatch}))
            tx_task = asyncio.ensure_future(_pump_tx())
            watch_task = asyncio.ensure_future(_ws_session_watch(ws, token))
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    sess.feed(msg["bytes"])
                elif msg.get("text"):
                    log.debug("RemoteHW %s: status %s", adapter_name, msg["text"][:120])
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            if tx_task is not None:
                tx_task.cancel()
            if watch_task is not None:
                watch_task.cancel()
            hw_registry.unregister(sess)

    @app.get("/api/remote-hw")
    async def remote_hw_status():
        from ech.core.remote_hw import registry as hw_registry
        return {"sessions": hw_registry.status()}

    @app.get("/remote-hw", response_class=HTMLResponse)
    async def remote_hw_page():
        template = UI_DIR / "templates" / "remote_hw.html"
        if template.exists():
            return HTMLResponse(content=_render_template("remote_hw.html"), headers=_NO_CACHE)
        return HTMLResponse(content="<h1>Remote hardware page not found</h1>")

    # ── UI ────────────────────────────────────────────────────────────────
    _NO_CACHE = {"Cache-Control": "no-store"}

    # Shared app shell (rc285 UI refresh): brand + grouped text nav + links
    # pill, injected at the start of every page's #header. Styling lives in
    # /static/ech-ui.css, linked after each page's own <style>.
    _TOPNAV_HTML = """
<a id="sm-brand" href="/" title="SignalMatrix">
  <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="7" fill="#0f1620" stroke="#2a3644"/><path d="M12,13 Q16,8 20,13" fill="none" stroke="#3fb950" stroke-width="1.7" stroke-linecap="round"/><path d="M9,16 Q16,5 23,16" fill="none" stroke="#3fb950" stroke-width="1.2" stroke-linecap="round" opacity=".55"/><line x1="16" y1="13" x2="16" y2="24" stroke="#f0a500" stroke-width="2" stroke-linecap="round"/><line x1="16" y1="24" x2="11" y2="28" stroke="#f0a500" stroke-width="1.6" stroke-linecap="round"/><line x1="16" y1="24" x2="21" y2="28" stroke="#f0a500" stroke-width="1.6" stroke-linecap="round"/><circle cx="11" cy="28" r="1.9" fill="#388bfd"/><circle cx="21" cy="28" r="1.9" fill="#388bfd"/></svg>
  <span class="wm">Signal<b>Matrix</b></span>
  <span class="pg" id="sm-page"></span>
</a>
<nav id="ech-topnav" aria-label="Main">
  <a class="nv" href="/" data-p="/" data-t="Messages" title="Messages — all networks"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z" stroke-linejoin="round"/></svg><span class="lbl">Messages</span></a>
  <a class="nv" href="/map" data-p="/map" data-t="Map" title="Live map"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M1.5 3.5l4-1.5 5 1.5 4-1.5v10.5l-4 1.5-5-1.5-4 1.5z M5.5 2v10.5 M10.5 3.5V14" stroke-linejoin="round"/></svg><span class="lbl">Map</span></a>
  <div class="grp" data-grp="radio">
    <button type="button" title="Radio"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="2" y="6" width="12" height="8" rx="1.5"/><path d="M4 6l8-4"/><circle cx="10.5" cy="10" r="1.8"/><path d="M4 9h3M4 11h3"/></svg><span class="lbl">Radio</span><svg class="car" viewBox="0 0 10 10"><path d="M2 3.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4"/></svg></button>
    <div class="menu">
      <a href="/aprs" data-p="/aprs" data-t="APRS">APRS<small>Messages, objects, bulletins, packets, weather</small></a>
      <a href="/listen" data-p="/listen" data-t="Listen">Listen<small>Streams, AllStar, M17 audio and the web phone</small></a>
      <a href="/hamlog" data-p="/hamlog" data-t="Ham Log">Ham Log<small>QSO logging, contests, rig control</small></a>
      <a href="/remote-hw" data-p="/remote-hw" data-t="Remote Hardware">Remote hardware<small>Radios and devices on other machines</small></a>
    </div>
  </div>
  <div class="grp" data-grp="incident">
    <button type="button" title="Incident"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M3 14V2.5M3 3h9l-2 3 2 3H3" stroke-linejoin="round"/></svg><span class="lbl">Incident</span><svg class="car" viewBox="0 0 10 10"><path d="M2 3.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4"/></svg></button>
    <div class="menu">
      <a href="/skywarn" data-p="/skywarn /strips /reports" data-t="Reports">Reports<small>SKYWARN spotter and strip reports</small></a>
      <a href="/status-board" data-p="/status-board" data-t="Status Board">Status board<small>Local emergency status: shelters, beds, vehicles</small></a>
    </div>
  </div>
  <div class="grp" data-grp="monitor">
    <button type="button" title="Monitor"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M1.5 9h3l2-5 3 9 2-4h3" stroke-linejoin="round" stroke-linecap="round"/></svg><span class="lbl">Monitor</span><svg class="car" viewBox="0 0 10 10"><path d="M2 3.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4"/></svg></button>
    <div class="menu">
      <a href="/analytics" data-p="/analytics" data-t="Analytics">Analytics<small>Traffic and adapter history</small></a>
      <a href="/anomalies" data-p="/anomalies" data-t="Anomalies">Anomalies<small>Unusual node behaviour and alerts</small></a>
      <a href="/logs" data-p="/logs" data-t="Logs">Logs<small>Service log viewer</small></a>
    </div>
  </div>
  <a class="nv icon-only" href="/simulation" data-p="/simulation" data-t="Simulation" id="ech-topnav-sim" title="Simulation"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M6 2h4M7 2v4l-4 7.5h10L9 6V2" stroke-linejoin="round"/></svg></a>
  <a class="nv icon-only" href="/settings#selfupdate" id="ech-topnav-update" title="Update available" style="display:none"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M4 11V7a4 4 0 018 0v4l1 1.5H3z M6.5 14h3" stroke-linejoin="round"/></svg><i class="badge-dot"></i></a>
  <a class="nv icon-only warn" href="/settings#retention" id="ech-topnav-backup" title="Backup problem" style="display:none"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M8 2l6.5 11.5h-13z" stroke-linejoin="round"/><path d="M8 6.5v3.2M8 11.6v.1" stroke-linecap="round"/></svg></a>
  <a class="nv icon-only" href="/settings" data-p="/settings" data-t="Settings" id="ech-topnav-settings" title="Settings"><svg class="ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><circle cx="8" cy="8" r="2.2"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4" stroke-linecap="round"/></svg></a>
</nav>
<a id="sm-links" href="/settings#adapters" title="Network links">
  <i></i><span>links</span>
</a>
<script>
(function(){
  var bp = window.ECH_BASE_PATH || '';
  var path = location.pathname;
  if (bp && path.indexOf(bp) === 0) path = path.slice(bp.length) || '/';
  var nav = document.getElementById('ech-topnav');
  var title = '';
  nav.querySelectorAll('[data-p]').forEach(function(a){
    if (a.dataset.p.split(' ').indexOf(path) < 0) return;
    a.classList.add('active');
    title = a.dataset.t || '';
    var g = a.closest('.grp');
    if (g) g.classList.add('active');
  });
  var pg = document.getElementById('sm-page');
  if (pg) { if (title && path !== '/') pg.textContent = title; else pg.style.display = 'none'; }
  // Sign-out becomes an icon button. The page's own header items are parsed
  // after this script, so wait for them.
  document.addEventListener('DOMContentLoaded', function () {
  var lo = document.getElementById('logout-btn');
  if (lo) {
    lo.innerHTML = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 2.5H3.5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1H6M10.5 11l3-3-3-3M13.5 8H6"/></svg>';
    lo.title = 'Sign out'; lo.setAttribute('aria-label', 'Sign out'); lo.classList.add('sm-iconbtn');
  }
  });
  // The brand shows the page you are on, so clicking it reloads that page
  // (Messages is in the nav) instead of jumping somewhere else.
  var brand = document.getElementById('sm-brand');
  if (brand) { brand.href = location.pathname + location.search; brand.title = 'Reload ' + (title || 'this page'); }
  // Dropdowns: hover on desktop, click/tap anywhere (touch), Esc closes.
  var groups = nav.querySelectorAll('.grp');
  function closeAll(except){ groups.forEach(function(g){ if (g !== except) g.classList.remove('open'); }); }
  groups.forEach(function(g){
    var t = null;
    g.querySelector('button').addEventListener('click', function(e){ e.stopPropagation(); var o = !g.classList.contains('open'); closeAll(); g.classList.toggle('open', o); });
    g.addEventListener('mouseenter', function(){ if (matchMedia('(hover:hover)').matches) { clearTimeout(t); closeAll(g); g.classList.add('open'); } });
    g.addEventListener('mouseleave', function(){ if (matchMedia('(hover:hover)').matches) { t = setTimeout(function(){ g.classList.remove('open'); }, 180); } });
  });
  document.addEventListener('click', function(){ closeAll(); });
  // Busy page headers (Ham Log, Messages) degrade the shell instead of overflowing.
  var hdr = document.getElementById('header');
  function fit(){
    if (!hdr) return;
    hdr.classList.remove('sm-compact', 'sm-tight');
    if (hdr.scrollWidth > hdr.clientWidth + 1) hdr.classList.add('sm-compact');
    if (hdr.scrollWidth > hdr.clientWidth + 1) hdr.classList.add('sm-tight');
  }
  fit();
  window.addEventListener('resize', fit);
  window.addEventListener('load', fit);
  setTimeout(fit, 1500);
  document.addEventListener('keydown', function(e){ if (e.key === 'Escape') closeAll(); });
  // Settings/Simulation are admin-only — hide until we know the caller's role
  // (matches the auth middleware's own role check, so the link never dead-ends).
  var settingsA = document.getElementById('ech-topnav-settings');
  var simA = document.getElementById('ech-topnav-sim');
  settingsA.style.display = 'none'; simA.style.display = 'none';
  // GitHub update notice: admin-only endpoint (403 for others -> stays hidden).
  // Server caches the GitHub lookup for 6 h, so polling hourly is cheap.
  function checkUpdate(){
    fetch('/api/system/update-available').then(function(r){ return r.ok ? r.json() : null; }).then(function(u){
      var a = document.getElementById('ech-topnav-update');
      if (!a || !u) return;
      if (u.available) {
        a.style.display = '';
        a.title = 'Update available: v' + u.latest + ' (this install: v' + u.current + ') - click to open Settings';
      } else { a.style.display = 'none'; }
    }).catch(function(){});
  }
  checkUpdate();
  setInterval(checkUpdate, 3600000);
  // Backup warning: same admin-only gating; shown only when the nightly
  // backup can't run (drive unmounted, last run failed, or stale).
  function checkBackup(){
    fetch('/api/system/backup-status').then(function(r){ return r.ok ? r.json() : null; }).then(function(b){
      var a = document.getElementById('ech-topnav-backup');
      if (!a || !b) return;
      if (b.configured && !b.ok) {
        a.style.display = '';
        a.title = 'Backup problem: ' + b.problems.join('; ');
      } else { a.style.display = 'none'; }
    }).catch(function(){});
  }
  checkBackup();
  setInterval(checkBackup, 3600000);
  fetch('/api/auth/me').then(function(r){ return r.ok ? r.json() : {authenticated:false}; }).then(function(d){
    var isAdmin = !d.authenticated || d.role === 'admin';
    settingsA.style.display = isAdmin ? '' : 'none';
    simA.style.display = isAdmin ? '' : 'none';
  }).catch(function(){ settingsA.style.display = ''; simA.style.display = ''; });
  // Links pill: how many configured adapters are connected right now.
  function checkLinks(){
    fetch('/api/channels').then(function(r){ return r.ok ? r.json() : null; }).then(function(d){
      var el = document.getElementById('sm-links');
      if (!el || !d || !d.channels) return;
      var all = d.channels.filter(function(c){ return c.state !== 'disabled'; });
      var up = all.filter(function(c){ return c.state === 'connected'; });
      var down = all.filter(function(c){ return c.state !== 'connected'; }).map(function(c){ return c.adapter + ' (' + c.state + ')'; });
      el.className = !all.length ? '' : up.length === all.length ? 'ok' : up.length ? 'warn' : 'bad';
      el.querySelector('span').textContent = up.length + '/' + all.length + ' links';
      el.title = down.length ? 'Not connected: ' + down.join(', ') : 'All ' + all.length + ' network links connected';
      el.style.display = 'flex';
      fit();
    }).catch(function(){});
  }
  checkLinks();
  setInterval(checkLinks, 30000);
})();
</script>"""

    def _render_template(name: str) -> str:
        # Explicit UTF-8 — without it, Python falls back to the platform's
        # default encoding (e.g. cp1252 on Windows), which breaks on the
        # em-dashes and other non-ASCII characters throughout these
        # templates. Harmless on Linux (already UTF-8 by default there,
        # which is why this went unnoticed) but a real bug for any
        # Windows-based dev/test workflow.
        content = (UI_DIR / "templates" / name).read_text(encoding="utf-8")
        injections = [base_path_patch_script(_base_path), f"window.ECH_CALLSIGN={repr(_op_callsign)};"]
        if ech_state and ech_state.simulation_enabled:
            injections.append("window.ECH_SIM=true;")
        content = content.replace("</head>",
            f"<script>{''.join(injections)}</script>"
            '<link rel="stylesheet" href="/static/ech-ui.css"></head>', 1)
        content = content.replace('id="header">', 'id="header">' + _TOPNAV_HTML, 1)
        content = rewrite_base_path_links(content, _base_path)
        return content

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return HTMLResponse(content=_render_template("index.html"), headers=_NO_CACHE)

    @app.get("/hamlog", response_class=HTMLResponse)
    async def hamlog_page():
        return HTMLResponse(content=_render_template("hamlog.html"), headers=_NO_CACHE)

    @app.get("/aprs", response_class=HTMLResponse)
    async def aprs_page():
        return HTMLResponse(content=_render_template("aprs.html"), headers=_NO_CACHE)

    # ── Version ───────────────────────────────────────────────────────────

    @app.get("/api/version")
    async def get_version():
        import socket
        return {
            "version": ECH_VERSION,
            "host": socket.gethostname(),
        }

    # ── Messages ──────────────────────────────────────────────────────────

    @app.get("/api/messages")
    async def get_messages(
        limit: int = Query(100, le=5000),
        offset: int = 0,
        adapter: str | None = None,
        since: str | None = None,
        priority_min: int | None = None,
        from_id: str | None = None,
        per_adapter_limit: int | None = Query(None, le=2000),
        before: str | None = None,
    ):
        msgs = await db.get_messages(
            limit=limit, offset=offset,
            adapter=adapter, since=since,
            priority_min=priority_min,
            from_id=from_id,
            per_adapter_limit=per_adapter_limit,
            before=before,
        )
        total = await db.message_count()
        return {"total": total, "messages": msgs}

    class SendRequest(BaseModel):
        body: str
        adapters: list[str] | None = None
        to_id: str | None = None
        priority: int = 0

    @app.post("/api/messages")
    async def send_message(request: Request):
        data = await request.json()
        body      = data.get("body", "")
        adapters  = data.get("adapters")
        to_id     = data.get("to_id")
        priority  = Priority(data.get("priority", 0))
        subject     = (data.get("subject") or "").strip()
        channel_idx = data.get("channel_idx")
        if not body or not body.strip():
            return {"error": "Message body is empty"}
        # Radio text is capped at 900; Winlink is email, so a send that goes
        # ONLY to Winlink adapters (e.g. a ~1.2k USGS DYFI form) may be longer.
        winlink_only = bool(adapters) and all(
            "winlink" in type(router._adapters.get(a)).__name__.lower() for a in adapters)
        limit = 100_000 if winlink_only else 900
        if len(body) > limit:
            return {"error": f"Message too long ({len(body)} chars, max {limit}"
                             + ("" if winlink_only else "; Winlink-only sends allow more") + ")"}
        # subject: consumed by pat_winlink.py's send() (Winlink's email-style
        # Subject, distinct from the body). channel_idx: an explicit per-send
        # channel override, consumed by meshcore.py/meshtastic_adapter.py's
        # send() — lets the operator pick a channel for THIS message without
        # changing the adapter's persistently-tuned TX channel in Settings.
        # Both are harmless no-ops for adapter types that don't read them.
        raw: dict = {}
        if subject:
            raw["subject"] = subject
        channel_name = (data.get("channel_name") or "").strip()
        if channel_name:
            # By NAME: one send to several radios whose channel numbering
            # differs lands on the same channel on each (O131).
            raw["channel_name"] = channel_name
        elif channel_idx is not None:
            raw["channel_idx"] = int(channel_idx)
        tracked = await router.send_tracked(
            body=body,
            adapter_names=adapters,
            to_id=to_id,
            priority=priority,
            raw=raw or None,
        )
        # Build per-adapter failure reasons from router adapter state
        failure_reasons: dict[str, str] = {}
        for name, v in tracked.items():
            if not v["ok"]:
                adapter = router._adapters.get(name)
                if adapter is None:
                    failure_reasons[name] = "not found"
                elif not adapter._connected:
                    failure_reasons[name] = "not connected"
                elif adapter._paused:
                    failure_reasons[name] = "paused"
                else:
                    failure_reasons[name] = getattr(adapter, "last_send_error", None) or "send failed"
        return {
            "results": {k: v["ok"] for k, v in tracked.items()},
            "msg_ids": {k: v["msg_id"] for k, v in tracked.items() if v["msg_id"]},
            "failure_reasons": failure_reasons,
        }

    # ── Messages clear ────────────────────────────────────────────────────

    @app.post("/api/messages/clear")
    async def clear_messages_endpoint():
        count = await db.clear_messages()
        # Notify all WS clients
        try:
            await router.broadcast_ws_event("messages_cleared", {"count": count})
        except Exception:
            pass
        return {"status": "ok", "cleared": count}

    # ── Adapters enable/disable ───────────────────────────────────────────

    @app.post("/api/adapters/{adapter_name}/enabled")
    async def set_adapter_enabled(adapter_name: str, request: Request):
        import yaml
        from pathlib import Path
        data = await request.json()
        enabled = bool(data.get("enabled", True))
        persist = bool(data.get("persist", False))

        # Runtime pause/resume
        adapter = router._adapters.get(adapter_name)
        if adapter:
            if enabled:
                adapter.resume()
            else:
                adapter.pause()
                if persist and hasattr(adapter, 'disconnect'):
                    try:
                        await adapter.disconnect()
                    except Exception:
                        pass

        # Persist to config.yaml if requested (survives restart)
        if persist:
            config_path = Path("/etc/ech/config.yaml")
            if not config_path.exists():
                config_path = Path("config.yaml")
            try:
                with open(config_path, encoding="utf-8") as f:
                    cfg = yaml.safe_load(f) or {}
                for a in cfg.get("adapters", []):
                    if a.get("name") == adapter_name:
                        a["enabled"] = enabled
                        break
                atomic_write_yaml(config_path, cfg)
                return {"status": "ok", "adapter": adapter_name, "enabled": enabled, "persisted": True}
            except Exception as exc:
                return {"status": "ok", "adapter": adapter_name, "enabled": enabled,
                        "persisted": False, "warning": str(exc)}

        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        return {"status": "ok", "adapter": adapter_name, "enabled": enabled, "persisted": False}

    # ── Sound-card modem tuning (CW / RTTY / PSK31) ──────────────────────

    def _modem_adapter(adapter_name: str):
        from fastapi import HTTPException
        adapter = router._adapters.get(adapter_name)
        if adapter is None or not hasattr(adapter, "apply_tuning"):
            raise HTTPException(status_code=404, detail=f"No audio modem adapter '{adapter_name}'")
        return adapter

    @app.get("/api/adapters/{adapter_name}/modem")
    async def get_modem(adapter_name: str):
        return _modem_adapter(adapter_name).modem_settings()

    @app.post("/api/adapters/{adapter_name}/modem")
    async def set_modem(adapter_name: str, request: Request):
        """Live-tune a CW/RTTY/PSK31 adapter from the messages page: pitch/
        carrier, AFC, sensitivity, TX wpm (CW), shift/baud/reverse (RTTY).
        Unknown keys are ignored. `persist: true` also writes the changed
        values into config.yaml so they survive a restart."""
        import yaml
        from pathlib import Path
        from fastapi import HTTPException
        adapter = _modem_adapter(adapter_name)
        data = await request.json()
        persist = bool(data.pop("persist", False))
        try:
            settings = adapter.apply_tuning(data)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"bad tuning value: {exc}")
        result = {"status": "ok", "settings": settings, "persisted": False}
        if persist:
            config_path = Path(app.state.config_path or "/etc/ech/config.yaml")
            if not config_path.exists():
                config_path = Path("config.yaml")
            try:
                with open(config_path, encoding="utf-8") as f:
                    cfg = yaml.safe_load(f) or {}
                for a in cfg.get("adapters", []):
                    if a.get("name") == adapter_name:
                        for key, cfg_key in adapter.TUNING_CONFIG_KEYS.items():
                            if key in settings:
                                a[cfg_key] = settings[key]
                        a.pop("min_snr_db", None)   # sensitivity now governs it
                        break
                atomic_write_yaml(config_path, cfg)
                result["persisted"] = True
            except Exception as exc:
                result["warning"] = f"applied live but not saved: {exc}"
        return result

    # ── MeshCore channel switch ───────────────────────────────────────────

    @app.post("/api/adapters/{adapter_name}/m17/module")
    async def set_m17_module(adapter_name: str, request: Request):
        """Switch an M17 reflector link to another module ("room") in place, and
        write the module into config.yaml (as the Settings server switch, O99,
        does) so it is remembered until changed (O152). Viewers are blocked by
        auth_middleware."""
        if router._adapters.get(adapter_name) is None or not hasattr(router._adapters.get(adapter_name), "set_module"):
            raise HTTPException(status_code=404, detail=f"No M17 adapter '{adapter_name}'")
        data = await request.json()
        return await _switch_m17_module(adapter_name, str(data.get("module") or ""))

    async def _switch_m17_module(adapter_name: str, wanted: str) -> dict:
        """Shared by Settings and the desk-phone M17 panel."""
        adapter = router._adapters.get(adapter_name)
        if adapter is None or not hasattr(adapter, "set_module"):
            return {"status": "error", "detail": f"No M17 adapter '{adapter_name}'", "module": None}
        try:
            module = await adapter.set_module(wanted)
        except ValueError as exc:
            return {"status": "error", "detail": str(exc), "module": getattr(adapter, "_module", None)}
        import yaml
        cfg_path = Path("/etc/ech/config.yaml")
        if not cfg_path.exists():
            cfg_path = Path("config.yaml")
        try:
            with open(cfg_path, encoding="utf-8") as f:
                full_cfg = yaml.safe_load(f) or {}
            acfg = next((a for a in full_cfg.get("adapters", []) if a.get("name") == adapter_name), None)
            if acfg is not None and acfg.get("module") != module:
                acfg["module"] = module
                atomic_write_yaml(cfg_path, full_cfg)
        except (OSError, yaml.YAMLError) as exc:
            log.warning("set_m17_module %s: switched to %s but config.yaml not updated: %s",
                        adapter_name, module, exc)
            return {"status": "ok", "module": module,
                    "warning": "switched, but could not save it - it will revert on restart"}
        return {"status": "ok", "module": module}

    @app.post("/api/adapters/{adapter_name}/channel")
    async def set_adapter_channel(adapter_name: str, request: Request):
        import yaml as _yaml
        from pathlib import Path as _Path
        data = await request.json()
        channel = data.get("channel")  # name like "#testing", "LongFast", or index int
        persist = bool(data.get("persist", False))
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        # Meshtastic TX channel change
        if hasattr(adapter, 'set_tx_channel'):
            if isinstance(channel, int):
                adapter.set_tx_channel(channel)
                return {"status": "ok", "channel_idx": channel}
            elif isinstance(channel, str):
                # Try matching by name in the device channel list
                want = channel.lower()
                for c in getattr(adapter, '_channel_list', []):
                    ch_name = (c.get("name") or "").lower()
                    if ch_name == want or (c.get("index") == 0 and want in ("longfast", "long fast", "primary", "")):
                        adapter.set_tx_channel(c["index"])
                        return {"status": "ok", "channel_idx": c["index"], "channel_name": c.get("name") or "primary"}
                # Try as integer string
                try:
                    idx = int(channel)
                    adapter.set_tx_channel(idx)
                    return {"status": "ok", "channel_idx": idx}
                except ValueError:
                    pass
                return {"status": "error", "detail": f"Channel '{channel}' not found on device"}
        # MeshCoreAdapter channel switching
        if not hasattr(adapter, '_channels'):
            return {"status": "error", "detail": "Adapter does not support channel switching"}

        def _persist_channel(idx: int, name: str) -> bool:
            """Write channel_idx + channel_name back to config.yaml."""
            try:
                cp = _Path("/etc/ech/config.yaml")
                if not cp.exists():
                    cp = _Path("config.yaml")
                with open(cp, encoding="utf-8") as f:
                    cfg = _yaml.safe_load(f) or {}
                for a in cfg.get("adapters", []):
                    if a.get("name") == adapter_name:
                        a["channel_idx"] = idx
                        a["channel_name"] = name
                        break
                atomic_write_yaml(cp, cfg)
                return True
            except Exception as exc:
                log.warning("Channel persist to config failed: %s", exc)
                return False

        if isinstance(channel, int):
            adapter._channel_idx = channel
            adapter._channel_name_resolved = True
            ch_name = adapter._channels.get(channel, "")
            persisted = _persist_channel(channel, ch_name) if persist else False
            return {"status": "ok", "channel_idx": channel, "channel_name": ch_name, "persisted": persisted}
        elif isinstance(channel, str):
            want = channel.lstrip('#').lower()
            try:
                idx = int(want)
                if 0 <= idx <= 7:
                    adapter._channel_idx = idx
                    adapter._channel_name_resolved = True
                    ch_name = adapter._channels.get(idx, "")
                    log.info("Channel switch: %s → ch%d (%s)", adapter_name, idx, ch_name)
                    persisted = _persist_channel(idx, ch_name) if persist else False
                    return {"status": "ok", "channel_idx": idx, "channel_name": ch_name, "persisted": persisted}
            except ValueError:
                pass
            for idx, name in adapter._channels.items():
                if name.lower() == want or name.lower() == channel.lower():
                    adapter._channel_idx = idx
                    adapter._channel_name_resolved = True
                    log.info("Channel switch: %s → ch%d (%s)", adapter_name, idx, name)
                    persisted = _persist_channel(idx, name) if persist else False
                    return {"status": "ok", "channel_idx": idx, "channel_name": name, "persisted": persisted}
            known = list(adapter._channels.values()) or ["(none yet — init in progress)"]
            return {"status": "error", "detail": f"Channel '{channel}' not found. Known names: {known}. Or enter index 0–7."}
        return {"status": "error", "detail": "Provide channel name or index"}

    # ── Meshtastic-specific endpoints ─────────────────────────────────────

    @app.post("/api/adapters/{adapter_name}/meshtastic/channel")
    async def configure_meshtastic_channel(adapter_name: str, request: Request):
        """Configure a channel slot on the connected Meshtastic device."""
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, 'configure_channel'):
            return {"status": "error", "detail": "Not a Meshtastic adapter"}
        try:
            idx = int(data.get("idx", 0))
        except (ValueError, TypeError):
            return {"status": "error", "detail": "idx must be an integer 0–7"}
        if not 0 <= idx <= 7:
            return {"status": "error", "detail": "idx must be 0–7"}
        name       = data.get("name", "").strip()
        psk_b64    = data.get("psk_b64") or None
        preset     = data.get("modem_preset") or None
        return await adapter.configure_channel(idx, name, psk_b64, preset)

    @app.post("/api/adapters/{adapter_name}/meshtastic/lora")
    async def set_meshtastic_lora(adapter_name: str, request: Request):
        """Set LoRa region and/or modem preset on the device."""
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, 'set_lora_config'):
            return {"status": "error", "detail": "Not a Meshtastic adapter"}
        return await adapter.set_lora_config(
            region=data.get("region"),
            modem_preset=data.get("modem_preset"),
            channel_num=data.get("channel_num"),
        )

    @app.post("/api/adapters/{adapter_name}/meshtastic/gps")
    async def set_meshtastic_gps(adapter_name: str, request: Request):
        """Configure GPS mode on the Meshtastic device."""
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, 'configure_gps'):
            return {"status": "error", "detail": "Not a Meshtastic adapter"}
        return await adapter.configure_gps(
            gps_mode=data.get("gps_mode", "enabled"),
            broadcast_secs=data.get("broadcast_secs"),
        )

    @app.post("/api/adapters/{adapter_name}/meshtastic/monitored")
    async def set_meshtastic_monitored(adapter_name: str, request: Request):
        """Set which channel indices to receive from. Empty list = all."""
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, 'set_monitored_channels'):
            return {"status": "error", "detail": "Not a Meshtastic adapter"}
        indices = data.get("indices")  # list[int] or null
        adapter.set_monitored_channels(indices or None)
        return {"status": "ok", "monitored_channels": adapter._monitored_channels}

    @app.post("/api/adapters/{adapter_name}/rename")
    async def rename_adapter_device(adapter_name: str, request: Request):
        data = await request.json()
        new_name = data.get("name", "").strip()
        if not new_name:
            return {"status": "error", "detail": "name required"}
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, "rename_device"):
            return {"status": "error", "detail": "Adapter does not support rename"}
        import inspect
        sig = inspect.signature(adapter.rename_device)
        if "short_name" in sig.parameters:
            ok = await adapter.rename_device(new_name, data.get("short_name") or None)
        else:
            ok = await adapter.rename_device(new_name)
        return {"status": "ok" if ok else "error", "name": new_name}

    @app.post("/api/adapters/{adapter_name}/add_channel")
    async def add_meshcore_channel(adapter_name: str, request: Request):
        data = await request.json()
        try:
            idx = int(data.get("idx", 1))
        except (ValueError, TypeError):
            return {"status": "error", "detail": "idx must be an integer (0-15)"}
        if not 0 <= idx <= 15:
            return {"status": "error", "detail": "idx must be 0–15"}
        name = data.get("name", "").strip()
        key_hex = data.get("key_hex") or None
        if not name:
            return {"status": "error", "detail": "name required"}
        if key_hex and len(key_hex.replace(" ", "")) < 32:
            return {"status": "error",
                    "detail": f"key_hex too short ({len(key_hex.replace(' ',''))} hex chars, need ≥32 = 16 bytes)"}
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, "create_channel"):
            return {"status": "error", "detail": "Adapter does not support channel creation"}
        ok = await adapter.create_channel(idx, name, key_hex)
        return {"status": "ok" if ok else "error", "idx": idx, "name": name}

    @app.post("/api/adapters/{adapter_name}/scan_channels")
    async def scan_meshcore_channels(adapter_name: str, request: Request):
        """Query device for all configured channel slots using CMD_GET_CHANNEL (0x1F)."""
        data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        try:
            max_idx = int(data.get("max_idx", 255)) if isinstance(data, dict) else 255
        except (ValueError, TypeError):
            max_idx = 255
        max_idx = max(0, min(max_idx, 255))
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, "scan_channels"):
            return {"status": "error", "detail": "Adapter does not support channel scan"}
        channels = await adapter.scan_channels(max_idx=max_idx)
        channel_list = [{"idx": i, "name": n or f"ch{i}"} for i, n in sorted(channels.items())]
        return {"status": "ok", "adapter": adapter_name, "channels": channel_list, "count": len(channel_list)}

    @app.get("/api/adapters/{adapter_name}/privkey")
    async def get_meshcore_privkey(adapter_name: str):
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, "get_privkey_hex"):
            return {"status": "error", "detail": "Not supported"}
        key = adapter.get_privkey_hex()
        if not key:
            return {"status": "none", "detail": "No private_key configured — not needed for MQTT/JWT "
                    "auth (that signs on-device now via sign_data()); this only reflects a manually "
                    "configured fallback key, exported via the MeshCore app if you set one"}
        return {"status": "ok", "privkey_hex": key, "length": len(key)}

    @app.get("/api/adapters/{adapter_name}/key_inventory")
    async def get_key_inventory(adapter_name: str):
        """Return the list of channel decryption keys currently loaded (channels + common defaults)."""
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        channel_keys = getattr(adapter, "_channel_keys", {})
        channels = getattr(adapter, "_channels", {})
        from ech.adapters.meshcore import MeshCoreAdapter
        if not MeshCoreAdapter._COMMON_KEYS:
            MeshCoreAdapter._COMMON_KEYS = MeshCoreAdapter._build_common_keys()
        return {
            "channel_keys": [
                {"idx": idx, "name": channels.get(idx, f"ch{idx}"),
                 "key_hex": key.hex()[:32]}   # first 16 bytes (AES-128 key) only
                for idx, key in sorted(channel_keys.items())
            ],
            "common_keys": [
                {"label": label, "key_hex": key.hex()}
                for label, key in MeshCoreAdapter._COMMON_KEYS
            ],
        }

    @app.post("/api/adapters/{adapter_name}/clear_nodes")
    async def clear_adapter_nodes(adapter_name: str):
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, "clear_nodes"):
            return {"status": "error", "detail": "Adapter does not support node clearing"}
        count = await adapter.clear_nodes()
        return {"status": "ok", "cleared": count}

    @app.post("/api/adapters/{adapter_name}/beacon")
    async def send_aprs_beacon(adapter_name: str, request: Request):
        """Send an APRS position beacon from this adapter."""
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, "send_beacon"):
            return {"status": "error", "detail": "Adapter does not support position beacons"}
        lat = data.get("lat")
        lon = data.get("lon")
        comment = data.get("comment")
        return await adapter.send_beacon(
            lat=float(lat) if lat is not None else None,
            lon=float(lon) if lon is not None else None,
            comment=comment,
        )

    @app.get("/api/adapters/{adapter_name}/packets")
    async def get_adapter_packets(adapter_name: str, limit: int = 100):
        """Return recent raw frames/events received by an adapter (for diagnostics)."""
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        log_attr = getattr(adapter, "_packet_log", None)
        if log_attr is None:
            return {"packets": [], "note": "This adapter does not log raw frames"}
        packets = list(log_attr)[-limit:]
        packets.reverse()  # newest first
        return {"adapter": adapter_name, "count": len(packets), "packets": packets}

    @app.get("/api/adapters/{adapter_name}/resolve_path")
    async def resolve_meshcore_path(adapter_name: str, path: str = "", from_id: str = ""):
        """Resolve a MeshCore relay-hash path (and/or a sender's node_id) to
        known names/coordinates, for the message pane's hop-count badge.
        `path` is the same comma-separated hex hash list stored on
        NormalizedMessage.path (path[0] = first relay to touch the packet,
        i.e. closest to the sender; path[-1] = closest to us).

        If the sender itself has no known position, `approx` gives the
        nearest-to-sender resolved relay's coordinates as a rough guess —
        never exact, always labeled as such by the caller."""
        adapter = router._adapters.get(adapter_name)
        if not adapter or not hasattr(adapter, "_resolve_traffic_node"):
            return {"status": "error", "detail": "not a MeshCore adapter"}
        hashes = [h.strip() for h in path.split(",") if h.strip()]
        resolved = [adapter._resolve_traffic_node(h) for h in hashes]

        sender = None
        if from_id:
            node = adapter._nodes.get(from_id)
            if node:
                sender = {"id": node.node_id, "name": node.display_name,
                          "lat": node.lat, "lon": node.lon}

        approx = None
        if not sender or sender.get("lat") is None:
            # Best guess for the sender's area: the earliest-resolved relay in
            # the chain (closest to the sender) that has a known position.
            approx = next((r for r in resolved if r and r.get("lat") is not None), None)

        return {"status": "ok", "path": resolved, "sender": sender, "approx": approx}

    @app.get("/api/meshcore/raw")
    async def get_meshcore_raw(limit: int = 200):
        """Merged raw packet log from all MeshCore adapters, newest first. For protocol debugging."""
        from ech.adapters.meshcore import MeshCoreAdapter
        all_packets = []
        for name, adapter in router._adapters.items():
            if isinstance(adapter, MeshCoreAdapter):
                for pkt in getattr(adapter, "_packet_log", []):
                    all_packets.append({**pkt, "adapter": name})
        all_packets.sort(key=lambda p: p.get("ts", 0), reverse=True)
        return {"count": len(all_packets[:limit]), "packets": all_packets[:limit]}

    @app.post("/api/adapters/{adapter_name}/reconnect")
    async def reconnect_adapter(adapter_name: str):
        """Stop and restart the adapter's supervise task (full disconnect + reconnect)."""
        if adapter_name not in router._adapters:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        try:
            import asyncio
            await router.stop_adapter(adapter_name)
            await asyncio.sleep(1.0)
            # Re-read adapter config from disk to pick up any changes
            import yaml
            from pathlib import Path
            cfg_path = Path("/etc/ech/config.yaml")
            if not cfg_path.exists():
                cfg_path = Path("config.yaml")
            with open(cfg_path, encoding="utf-8") as f:
                full_cfg = yaml.safe_load(f) or {}
            adapter_cfgs = full_cfg.get("adapters", [])
            adapter_cfg = next((a for a in adapter_cfgs if a.get("name") == adapter_name), None)
            if adapter_cfg is None:
                return {"status": "error", "detail": f"Adapter '{adapter_name}' not found in config.yaml"}
            # Re-instantiate using the same factory logic as main.py
            from ech.main import build_adapter
            new_adapter = build_adapter(adapter_cfg)
            await router.start_adapter(new_adapter)
            return {"status": "ok", "adapter": adapter_name}
        except Exception as exc:
            log.error("reconnect_adapter %s: %s", adapter_name, exc)
            return {"status": "error", "detail": str(exc)}

    @app.post("/api/adapters/{adapter_name}/m17/server")
    async def set_m17_server(adapter_name: str, request: Request):
        """O99: switch an M17 reflector adapter to a different server/module
        from the UI instead of requiring a config.yaml edit + restart.
        Persists the new reflector_host/reflector_port/module into
        config.yaml, then does the same full stop/re-read-config/rebuild/
        start cycle /api/adapters/{name}/reconnect already uses — correct
        here (unlike MeshCore's live in-place channel switch) because this
        may be an entirely different server, not just a channel index on
        the same device."""
        from fastapi import HTTPException
        if not router._adapters.get(adapter_name):
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        data = await request.json()
        return await _switch_m17_server(adapter_name, str(data.get("reflector_host", "")),
                                        data.get("reflector_port", 17000), str(data.get("module", "")),
                                        str(data.get("name") or ""))

    async def _switch_m17_server(adapter_name: str, host: str, port, module: str, name: str = "") -> dict:
        """Point an M17 adapter at another reflector/module, save it in config.yaml
        (adapter + the saved m17_reflectors list), and restart the adapter."""
        from ech.adapters.m17_reflector import M17ReflectorAdapter
        from ech.core.m17_directory import valid_host
        adapter = router._adapters.get(adapter_name)
        if not isinstance(adapter, M17ReflectorAdapter):
            return {"status": "error", "detail": f"'{adapter_name}' is not an M17 reflector adapter"}
        host = host.strip().lower()
        module = module.strip().upper()
        if not valid_host(host):
            return {"status": "error", "detail": "reflector_host is required (a hostname or IP)"}
        if not module or len(module) != 1 or not module.isalpha():
            return {"status": "error", "detail": "module must be a single letter A-Z"}
        try:
            port = int(port or 17000)
            assert 0 < port < 65536
        except (TypeError, ValueError, AssertionError):
            return {"status": "error", "detail": "reflector_port must be a number"}

        import yaml
        cfg_path = Path("/etc/ech/config.yaml")
        if not cfg_path.exists():
            cfg_path = Path("config.yaml")
        try:
            with open(cfg_path, encoding="utf-8") as f:
                full_cfg = yaml.safe_load(f) or {}
            adapter_cfg = next((a for a in full_cfg.get("adapters", []) if a.get("name") == adapter_name), None)
            if adapter_cfg is None:
                return {"status": "error", "detail": f"Adapter '{adapter_name}' not found in config.yaml"}
            old_host, old_port = adapter_cfg.get("reflector_host"), adapter_cfg.get("reflector_port", 17000)
            adapter_cfg["reflector_host"] = host
            adapter_cfg["reflector_port"] = port
            adapter_cfg["module"] = module
            saved = full_cfg.setdefault("m17_reflectors", [])
            for h, p, n in ((old_host, old_port, adapter_name), (host, port, name or host)):
                if h and not any(str(s.get("host", "")).lower() == str(h).lower() for s in saved):
                    saved.append({"name": n, "host": str(h).lower(), "port": int(p or 17000)})
            atomic_write_yaml(cfg_path, full_cfg)
        except PermissionError:
            return {"status": "error", "detail": "could not write config.yaml (permission denied)"}

        try:
            import asyncio
            await router.stop_adapter(adapter_name)
            await asyncio.sleep(1.0)
            from ech.main import build_adapter
            new_adapter = build_adapter(adapter_cfg)
            await router.start_adapter(new_adapter)
            return {"status": "ok", "adapter": adapter_name, "reflector_host": host,
                    "reflector_port": port, "module": module}
        except Exception as exc:
            log.error("set_m17_server %s: %s", adapter_name, exc)
            return {"status": "error", "detail": str(exc)}

    # ── IRC channel browser: search the server's LIST, join / leave live ──

    def _irc_adapter(adapter_name: str):
        from ech.adapters.irc import IRCAdapter
        from fastapi import HTTPException
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not isinstance(adapter, IRCAdapter):
            raise HTTPException(status_code=400, detail=f"'{adapter_name}' is not an IRC adapter")
        return adapter

    def _irc_save_channels(adapter_name: str, channels: list, default_channel: str | None) -> str | None:
        """Write the adapter's channel list to config.yaml so it survives a
        restart. Returns an error string, or None when saved."""
        import yaml
        cfg_path = Path(app.state.config_path or "/etc/ech/config.yaml")
        if not cfg_path.exists():
            cfg_path = Path("config.yaml")
        try:
            with open(cfg_path, encoding="utf-8") as f:
                full_cfg = yaml.safe_load(f) or {}
            acfg = next((a for a in full_cfg.get("adapters", []) or [] if a.get("name") == adapter_name), None)
            if acfg is None:
                return f"adapter '{adapter_name}' not found in config.yaml — joined for now only"
            acfg["channels"] = list(channels)
            if acfg.get("default_channel") and default_channel and \
                    acfg["default_channel"].lower() not in {c.lower() for c in channels}:
                acfg["default_channel"] = default_channel
            atomic_write_yaml(cfg_path, full_cfg)
            return None
        except (OSError, yaml.YAMLError) as exc:
            log.error("IRC channel save %s: %s", adapter_name, exc)
            return f"joined for now, but config.yaml was not saved ({exc})"

    @app.post("/api/adapters/{adapter_name}/irc/list")
    async def irc_list_channels(adapter_name: str, request: Request):
        adapter = _irc_adapter(adapter_name)
        data = await request.json()
        try:
            min_users = max(0, int(data.get("min_users") or 0))
        except (TypeError, ValueError):
            return {"status": "error", "detail": "min_users must be a number"}
        query = str(data.get("query") or "").strip()[:50]
        if not query and min_users < 10:
            return {"status": "error",
                    "detail": "type something to search for, or set minimum users to 10 or more — "
                              "the full list on a big network is tens of thousands of channels"}
        try:
            res = await adapter.list_channels(query, min_users)
        except ConnectionError as exc:
            return {"status": "error", "detail": f"IRC not connected ({exc})"}
        return {"status": "ok", **res}

    @app.post("/api/adapters/{adapter_name}/irc/join")
    async def irc_join_channel(adapter_name: str, request: Request):
        adapter = _irc_adapter(adapter_name)
        data = await request.json()
        try:
            res = await adapter.join_channel(str(data.get("channel") or ""))
        except (ValueError, ConnectionError) as exc:
            return {"status": "error", "detail": str(exc)}
        warn = _irc_save_channels(adapter_name, res["channels"], None)
        return {"status": "ok", **res, "warning": warn}

    @app.post("/api/adapters/{adapter_name}/irc/part")
    async def irc_part_channel(adapter_name: str, request: Request):
        adapter = _irc_adapter(adapter_name)
        data = await request.json()
        try:
            res = await adapter.part_channel(str(data.get("channel") or ""))
        except (ValueError, ConnectionError) as exc:
            return {"status": "error", "detail": str(exc)}
        warn = _irc_save_channels(adapter_name, res["channels"], res["default_channel"])
        return {"status": "ok", **res, "warning": warn}

    @app.post("/api/adapters/{adapter_name}/discover")
    async def trigger_discovery(adapter_name: str):
        """Immediately send a discovery pulse (APP_START + DEVICE_QUERY) to solicit node adverts."""
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, '_discovery_pulse'):
            return {"status": "error", "detail": "Adapter does not support discovery"}
        if not getattr(adapter, '_connected', False):
            return {"status": "error", "detail": "Adapter not connected — cannot send discovery pulse"}
        await adapter._discovery_pulse()
        return {"status": "ok", "node_count": len(adapter._nodes)}

    @app.post("/api/adapters/{adapter_name}/max_hops")
    async def set_max_hops(adapter_name: str, request: Request):
        """Set the outgoing message hop limit for a MeshCore adapter."""
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, '_max_hops'):
            return {"status": "error", "detail": "Adapter does not support max_hops"}
        try:
            hops = int(data.get("max_hops", 0))
        except (ValueError, TypeError):
            return {"status": "error", "detail": "max_hops must be an integer"}
        if not 0 <= hops <= 10:
            return {"status": "error", "detail": "max_hops must be 0–10"}
        adapter._max_hops = hops
        log.info("MeshCore %s: max_hops set to %d", adapter_name, hops)
        return {"status": "ok", "max_hops": hops}

    @app.post("/api/adapters/{adapter_name}/rx_max_hops")
    async def set_rx_max_hops(adapter_name: str, request: Request):
        """Drop inbound MeshCore channel messages relayed over more than N hops
        (0 = off). Applied live and saved to config.yaml so it survives restarts."""
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, '_rx_max_hops'):
            return {"status": "error", "detail": "Adapter does not support rx_max_hops"}
        try:
            hops = int(data.get("rx_max_hops", 0))
        except (ValueError, TypeError):
            return {"status": "error", "detail": "rx_max_hops must be an integer"}
        if not 0 <= hops <= 16:
            return {"status": "error", "detail": "rx_max_hops must be 0–16"}
        adapter._rx_max_hops = hops
        log.info("MeshCore %s: rx_max_hops set to %d", adapter_name, hops)

        import yaml
        cfg_path = Path("/etc/ech/config.yaml")
        if not cfg_path.exists():
            cfg_path = Path("config.yaml")
        saved = False
        try:
            with open(cfg_path, encoding="utf-8") as f:
                full_cfg = yaml.safe_load(f) or {}
            adapter_cfg = next((a for a in full_cfg.get("adapters", []) if a.get("name") == adapter_name), None)
            if adapter_cfg is not None:
                adapter_cfg["rx_max_hops"] = hops
                atomic_write_yaml(cfg_path, full_cfg)
                saved = True
        except (OSError, yaml.YAMLError) as exc:
            log.warning("rx_max_hops %s: not saved to %s: %s", adapter_name, cfg_path, exc)
        return {"status": "ok", "rx_max_hops": hops, "saved": saved}

    @app.post("/api/adapters/{adapter_name}/region")
    async def set_region(adapter_name: str, request: Request):
        """MeshCore region: our home region (labels heard packets, optionally
        scopes our TX floods) + other region names to recognise. Applied live
        and saved to config.yaml."""
        import re
        data = await request.json()
        adapter = router._adapters.get(adapter_name)
        if not adapter:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")
        if not hasattr(adapter, 'set_region'):
            return {"status": "error", "detail": "Adapter does not support regions"}
        name_ok = re.compile(r"^#?[A-Za-z0-9\-_.$]{1,29}$")
        region = str(data.get("region", "") or "").strip()
        known = data.get("known_regions", [])
        if isinstance(known, str):
            known = known.split(",")
        known = [str(k).strip() for k in known if str(k).strip()]
        for n in ([region] if region else []) + known:
            if not name_ok.match(n):
                return {"status": "error", "detail": f"bad region name {n!r} (letters, digits, - _ . only, max 29)"}
        scope_tx = bool(data.get("region_scope_tx", False))
        adapter.set_region(region, known, scope_tx)
        try:
            await adapter.apply_region_scope()
        except Exception as exc:
            log.warning("set_region %s: scope push failed: %s", adapter_name, exc)
        log.info("MeshCore %s: region=%r known=%r scope_tx=%s", adapter_name, region, known, scope_tx)

        import yaml
        cfg_path = Path("/etc/ech/config.yaml")
        if not cfg_path.exists():
            cfg_path = Path("config.yaml")
        saved = False
        try:
            with open(cfg_path, encoding="utf-8") as f:
                full_cfg = yaml.safe_load(f) or {}
            adapter_cfg = next((a for a in full_cfg.get("adapters", []) if a.get("name") == adapter_name), None)
            if adapter_cfg is not None:
                adapter_cfg["region"] = adapter._region
                adapter_cfg["known_regions"] = adapter._known_regions
                adapter_cfg["region_scope_tx"] = scope_tx
                atomic_write_yaml(cfg_path, full_cfg)
                saved = True
        except (OSError, yaml.YAMLError) as exc:
            log.warning("region %s: not saved to %s: %s", adapter_name, cfg_path, exc)
        return {"status": "ok", "region": adapter._region, "known_regions": adapter._known_regions,
                "region_scope_tx": scope_tx, "saved": saved}

    # ── Channels ──────────────────────────────────────────────────────────

    @app.get("/api/channels")
    async def get_channels():
        return {"channels": await router.all_health()}

    # ── Satellites (map layer) ──────────────────────────────────────────────
    from pathlib import Path as _SatPath
    from ech.core.satellites import SatelliteService as _SatService
    try:
        _sat_dir = _SatPath(getattr(db, "_path", "ech.db")).resolve().parent
    except Exception:
        _sat_dir = None
    _sat_service = _SatService(cache_dir=_sat_dir)

    def _sat_hub():
        la = getattr(ech_state, "_base_lat", None) if ech_state else None
        lo = getattr(ech_state, "_base_lon", None) if ech_state else None
        return (la, lo) if la is not None and lo is not None else None

    @app.get("/api/satellites")
    async def satellites(starlink: bool = False):
        """Tracked amateur/weather satellites (+ Starlink trains when asked)
        with current sub-satellite points and elevation from the base."""
        try:
            return await _sat_service.snapshot(_sat_hub(), include_starlink=starlink)
        except Exception as exc:
            return {"satellites": [], "starlink": None, "error": f"{exc.__class__.__name__}: {exc}"}

    @app.get("/api/satellites/track")
    async def satellite_track(name: str, minutes: int = 100):
        return {"name": name, "points": await _sat_service.ground_track(name, min(max(minutes, 10), 240))}

    # ── Per-user map layer profiles (O139) ──────────────────────────────────
    async def _map_prof_user(request: Request) -> str:
        session = await auth.require_session(request) if auth else {"username": "guest"}
        return (session or {}).get("username") or "guest"

    @app.get("/api/user/map-profiles")
    async def get_map_profiles(request: Request):
        import json as _json
        user = await _map_prof_user(request)
        raw = await db.get_kv(f"map_profiles:{user}")
        try:
            data = _json.loads(raw) if raw else {}
        except Exception:
            data = {}
        return {"default": data.get("default"), "profiles": data.get("profiles", {})}

    @app.put("/api/user/map-profiles")
    async def put_map_profiles(request: Request):
        """Replace the caller's saved map profiles: {default, profiles:{name:state}}."""
        import json as _json
        from fastapi.responses import JSONResponse
        user = await _map_prof_user(request)
        body = await request.json()
        profiles = body.get("profiles") or {}
        if not isinstance(profiles, dict) or len(profiles) > 20:
            return JSONResponse({"detail": "profiles must be an object of at most 20 entries"}, status_code=400)
        clean = {}
        for name, state in profiles.items():
            name = str(name).strip()[:40]
            if not name or not isinstance(state, dict) or len(_json.dumps(state)) > 8000:
                return JSONResponse({"detail": f"invalid profile {name!r}"}, status_code=400)
            clean[name] = state
        default = body.get("default")
        if default not in clean:
            default = None
        await db.set_kv(f"map_profiles:{user}", _json.dumps({"default": default, "profiles": clean}))
        return {"status": "ok", "default": default, "profiles": clean}

    # ── Per-user mutes: adapters and individual channels hidden from the feed ──
    # Display only: muted traffic is still received, stored, bridged and
    # searchable; it just stays out of "All" views and unread counts.
    @app.get("/api/user/muted")
    async def get_muted(request: Request):
        import json as _json
        user = await _map_prof_user(request)
        raw = await db.get_kv(f"muted:{user}")
        try:
            data = _json.loads(raw) if raw else None
        except Exception:
            data = None
        if not isinstance(data, dict):
            return {"adapters": [], "channels": [], "saved": False}
        return {"adapters": data.get("adapters", []), "channels": data.get("channels", []), "saved": True}

    @app.put("/api/user/muted")
    async def put_muted(request: Request):
        """Replace the caller's mutes: {adapters: [name], channels: ["adapter|channel"]}."""
        import json as _json
        from fastapi.responses import JSONResponse
        user = await _map_prof_user(request)
        body = await request.json()
        out = {}
        for key, limit in (("adapters", 100), ("channels", 500)):
            vals = body.get(key) or []
            if not isinstance(vals, list) or len(vals) > limit:
                return JSONResponse({"detail": f"{key} must be a list of at most {limit}"}, status_code=400)
            clean = sorted({str(v)[:200] for v in vals if isinstance(v, str) and v.strip()})
            if key == "channels" and any("|" not in v for v in clean):
                return JSONResponse({"detail": "channels are 'adapter|channel'"}, status_code=400)
            out[key] = clean
        await db.set_kv(f"muted:{user}", _json.dumps(out))
        return {"status": "ok", **out}

    @app.get("/api/map/tracks")
    async def map_tracks(hours: float = 24.0):
        """Recorded position history for moving nodes (server keeps 7 days).
        {"tracks": {node_id: [[ts_ms, lat, lon, info|null], ...]},
         "adapters": {node_id: adapter}} - only nodes with at least two points,
        each thinned to <= 2000 points. ``info`` is what the node reported when
        that point was stored (speed, alt, SNR...). ``adapters`` lets the map
        show tracks of stations that have since dropped off the live node list
        (APRS forgets a station after an hour without a beacon)."""
        import time as _time
        from ech.core.track_history import downsample
        hours = min(max(hours, 0.1), 24 * 7)
        rows = await db.get_tracks(_time.time() - hours * 3600)
        tracks: dict[str, list] = {}
        adapters: dict[str, str] = {}
        for nid, ts, lat, lon, info, adapter in rows:
            adapters[nid] = adapter
            pt = [int(ts * 1000), lat, lon]
            if info:
                try:
                    pt.append(json.loads(info))
                except ValueError:
                    pass
            tracks.setdefault(nid, []).append(pt)
        kept = {k: downsample(v) for k, v in tracks.items() if len(v) >= 2}
        return {"hours": hours, "tracks": kept, "adapters": {k: adapters[k] for k in kept}}

    @app.get("/api/nodes/{adapter_name}")
    async def get_nodes(adapter_name: str):
        return {"nodes": await router.nodes_for(adapter_name)}

    # ── Contacts ──────────────────────────────────────────────────────────

    @app.get("/api/contacts")
    async def get_contacts(search: str | None = None):
        return {"contacts": await db.get_contacts(search=search)}

    @app.post("/api/contacts")
    async def upsert_contact(contact: dict):
        await db.upsert_contact(contact)
        return {"status": "ok"}

    @app.delete("/api/contacts/{contact_id}")
    async def delete_contact(contact_id: str):
        await db.delete_contact(contact_id)
        return {"status": "ok"}

    # ── Yealink remote phone book ────────────────────────────────────────
    # Roster mirrors /etc/asterisk/voicemail.conf and pjsip.conf callerid
    # on the PBX — update all three if extensions are added/renamed.
    # Deliberately boring names (no role/callsign-to-position mapping
    # broadcast to anyone who can fetch this URL). Yealink T4x series polls
    # this once configured under Directory > Remote Phone Book.
    _PBX_ROSTER = [(str(100 + i), f"{_op_callsign} Extension {i}") for i in range(1, 11)]   # this install's callsign
    _PBX_FEATURE_CODES = [
        ("*98", "Voicemail"),
        ("900", "Conference Room"),
        ("9999", "Page All Stations"),
        ("*43", "Echo Test"),
        ("*86", "Time Announcement"),
    ]
    # Short, human-scannable tag per radio_directory category, prefixed onto
    # the phone-UI name — the flat YealinkIPPhoneDirectory format has no
    # folder/group concept, so this is what lets someone scrolling the phone
    # itself tell "conference bridge" from "RF link" from "test number" at
    # a glance. See ech/core/radio_directory.py for where this data (HOIP's
    # own wiki reference lists, plus the generic AllStarLink parrot nodes)
    # actually comes from.
    _DIRECTORY_CATEGORY_TAGS = {
        "test": "TEST", "allstar": "ALLSTAR", "hoip_test": "HOIP TEST",
        "hoip_conference_us": "CONF-US", "hoip_conference_eu": "CONF-EU", "hoip_conference_ap": "CONF-AP",
        "hoip_rf_link_us": "RF-US", "hoip_rf_link_eu": "RF-EU", "hoip_rf_link_ap": "RF-AP",
        "hoip_audio_feed": "AUDIO",
    }

    @app.get("/phonebook.xml")
    async def pbx_phonebook():
        from xml.sax.saxutils import escape
        from ech.core.radio_directory import get_directory
        import yaml as _yaml
        cfg = {}
        if app.state.config_path:
            try:
                with open(app.state.config_path) as f:
                    cfg = _yaml.safe_load(f) or {}
            except Exception:
                pass
        directory = get_directory(cfg)

        # Prefer the PBX's live endpoint list so disabled extensions drop out;
        # fall back to the static roster before the first AMI poll lands.
        roster = _PBX_ROSTER
        pbx = _find_pbx_adapter()
        live = pbx.list_endpoint_status() if pbx and hasattr(pbx, "list_endpoint_status") else []
        if live:
            names = dict(_PBX_ROSTER)
            roster = [(e["extension"], names.get(e["extension"], f"{_op_callsign} Extension {e['extension']}"))
                      for e in live]
        if pbx and hasattr(pbx, "remote_extensions"):
            label = getattr(pbx, "_remote_label", "Remote PBX")
            roster = roster + [(x, f"{label} {x}") for x in pbx.remote_extensions()]
        entries = "".join(
            f'<DirectoryEntry><Name>{escape(name)}</Name><Telephone>{escape(ext)}</Telephone></DirectoryEntry>'
            for ext, name in roster
        )
        entries += "".join(
            f'<DirectoryEntry><Name>{escape(name)}</Name><Telephone>{escape(code)}</Telephone></DirectoryEntry>'
            for code, name in _PBX_FEATURE_CODES
        )
        for e in directory.get("hamvoip", []):
            if e.get("category") == "hoip_audio_feed":
                continue   # listed in /phonebook-streams.xml instead
            if e.get("asl_status") == "down":
                continue   # AllStar node not registered right now — don't put it on the phones
            if e.get("dialable") is False:
                continue   # AllStar node number: not reachable through this PBX's trunks
            tag = _DIRECTORY_CATEGORY_TAGS.get(e.get("category"))
            name = f"[{tag}] {e['name']}" if tag else e["name"]
            entries += (f'<DirectoryEntry><Name>{escape(name)}</Name>'
                        f'<Telephone>{escape(e["destination"])}</Telephone></DirectoryEntry>')
        xml = f'<?xml version="1.0" encoding="UTF-8"?><YealinkIPPhoneDirectory>{entries}</YealinkIPPhoneDirectory>'
        return Response(content=xml, media_type="application/xml")

    def _audio_rows() -> list[tuple[str, str]]:
        """(name, number) for the phones' "Audio Streams" book: internet streams (7xx),
        AllStar access (75x) and the Hams Over IP audio feeds (900xx)."""
        from ech.core.radio_directory import get_directory
        from ech.core.pbx_streams import streams_from_config, ALLSTAR_PHONE_ENTRIES
        import yaml as _yaml
        cfg = {}
        if app.state.config_path:
            try:
                with open(app.state.config_path) as f:
                    cfg = _yaml.safe_load(f) or {}
            except Exception:
                pass
        rows = [(f"[STREAM] {s['name']}", s["ext"]) for s in streams_from_config(cfg)]
        rows += [(n, x) for x, n in ALLSTAR_PHONE_ENTRIES]
        for ad, ext in _m17_listen_exts():
            if ext:
                rows.append((f"[M17] {getattr(ad, '_host', ad.name)} module {getattr(ad, '_module', '')}", ext))
        rows += [(f"[AUDIO] {e['name']}", e["destination"]) for e in get_directory(cfg).get("hamvoip", [])
                 if e.get("category") == "hoip_audio_feed" and e.get("dialable") is not False]
        return rows

    @app.get("/phonebook-streams.xml")
    async def pbx_phonebook_streams():
        from xml.sax.saxutils import escape
        entries = "".join(f"<DirectoryEntry><Name>{escape(n)}</Name><Telephone>{escape(t)}</Telephone></DirectoryEntry>"
                          for n, t in _audio_rows())
        xml = f'<?xml version="1.0" encoding="UTF-8"?><YealinkIPPhoneDirectory>{entries}</YealinkIPPhoneDirectory>'
        return Response(content=xml, media_type="application/xml")

    @app.post("/api/contacts/import")
    async def import_contacts(
        file: UploadFile = File(...),
        format: str = Query("auto", description="vcf | csv | auto"),
    ):
        """Import contacts from a vCard (.vcf) or CSV file upload."""
        import tempfile
        import os
        from ech.adapters.sms import import_vcf, import_csv

        suffix = Path(file.filename or "contacts.vcf").suffix.lower()
        detected = "vcf" if suffix == ".vcf" else "csv" if suffix == ".csv" else format

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(await file.read())
            tmp_path = tmp.name

        try:
            if detected == "vcf":
                contacts = import_vcf(tmp_path)
            else:
                contacts = import_csv(tmp_path)

            imported = 0
            for c in contacts:
                await db.upsert_contact(c)
                imported += 1
            return {"status": "ok", "imported": imported}
        except Exception as exc:
            return {"status": "error", "detail": str(exc)}
        finally:
            os.unlink(tmp_path)

    # ── Anomaly findings ──────────────────────────────────────────────────

    @app.get("/api/anomalies")
    async def get_anomalies(acknowledged: bool | None = None, limit: int = 200):
        findings = await db.get_anomalies(acknowledged=acknowledged, limit=limit)
        active = anomaly_engine.active_findings() if anomaly_engine else []
        return {
            "findings": findings,
            "active_count": len(active),
            "total": len(findings),
        }

    @app.post("/api/anomalies/{finding_id}/acknowledge")
    async def acknowledge_anomaly(finding_id: str):
        if anomaly_engine:
            anomaly_engine.acknowledge(finding_id)
        await db.acknowledge_anomaly(finding_id)
        return {"status": "ok"}

    @app.post("/api/anomalies/{finding_id}/verify")
    async def verify_anomaly(finding_id: str):
        """Actively verify a routing-related finding: run a live mesh trace and
        compare (a) the flagged hop count, (b) the device's stored route to the
        node (expected_hops from its contact record), and (c) the live measured
        trace depth. Results are merged into the finding's evidence so the
        comparison is preserved."""
        import json as _json
        from datetime import datetime, timezone
        from fastapi import HTTPException
        finding = await db.get_anomaly(finding_id)
        if finding is None:
            raise HTTPException(status_code=404, detail="finding not found")
        adapter = router._adapters.get(finding["adapter"])
        if adapter is None or not hasattr(adapter, "trace_and_wait"):
            raise HTTPException(status_code=400,
                                detail=f"adapter {finding['adapter']!r} does not support live trace verification")

        try:
            evidence = _json.loads(finding.get("evidence_json") or "{}")
        except Exception:
            evidence = {}
        flagged_hops = evidence.get("hop_count")

        # The device's own routing table: expected hops to this node
        expected_hops = None
        node_name = finding["node_id"]
        node = getattr(adapter, "_nodes", {}).get(finding["node_id"])
        if node is not None:
            expected_hops = (node.meta or {}).get("expected_hops")
            node_name = node.display_name or node_name

        trace = await adapter.trace_and_wait(timeout=25.0)

        # Build a plain-language verdict from the three numbers we now have
        parts, verdict = [], "inconclusive"
        if flagged_hops is not None:
            parts.append(f"flagged {flagged_hops} hops")
        if expected_hops is not None:
            parts.append(f"device's stored route to {node_name}: {expected_hops} hops")
        if trace.get("status") == "ok":
            parts.append(f"live trace measured {trace['hops']} hops"
                         + (f" via {' → '.join(trace['named'])}" if trace.get("named") else " (direct)"))
        else:
            parts.append(f"live trace: {trace.get('status')} ({trace.get('detail', '')})")

        if flagged_hops is not None:
            if expected_hops is not None and flagged_hops <= expected_hops + 1:
                verdict = "consistent — matches the device's stored route; not suspicious"
            elif trace.get("status") == "ok" and flagged_hops <= trace["hops"] + 1:
                verdict = "consistent — matches current live mesh depth; not suspicious"
            elif expected_hops is not None or trace.get("status") == "ok":
                verdict = ("inconsistent — flagged hops exceed both the stored route and the live "
                           "trace; possible relay loop, flood re-broadcast, or spoofed origin")

        verification = {
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "flagged_hops": flagged_hops,
            "expected_hops": expected_hops,
            "live_trace": trace,
            "comparison": "; ".join(parts),
            "verdict": verdict,
        }
        updated = await db.merge_anomaly_evidence(finding_id, {"verification": verification})
        return {"status": "ok", "verification": verification, "finding": updated}

    @app.post("/api/anomalies/clear-all")
    async def clear_all_anomalies():
        if anomaly_engine:
            anomaly_engine.clear_all()
        # rowcount is authoritative — engine may have empty in-memory list after restart
        db_count = await db.execute_raw("UPDATE anomaly_findings SET acknowledged=1 WHERE acknowledged=0")
        return {"status": "ok", "cleared": db_count}

    @app.post("/api/anomalies/{finding_id}/broadcast")
    async def broadcast_anomaly(finding_id: str):
        """Broadcast a warning about this finding to all mesh adapters."""
        findings = await db.get_anomalies(limit=500)
        finding = next((f for f in findings if f["id"] == finding_id), None)
        if not finding:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Finding not found")
        body = (f"NOTICE: Node {finding['node_id'][:12]} on {finding['adapter']} "
                f"flagged for {finding['rule']} — {finding['summary'][:80]}")
        results = await router.send(body=body[:200], adapter_names=[finding['adapter']], priority=1)
        await db.execute_raw(
            "UPDATE anomaly_findings SET broadcast_sent=1 WHERE id=?", (finding_id,)
        )
        return {"status": "ok", "results": results}

    # ── Weather service ────────────────────────────────────────────────────

    @app.get("/api/weather")
    async def get_weather():
        if not wx_service:
            return {"enabled": False}
        return wx_service.status()

    @app.post("/api/weather/broadcast")
    async def broadcast_weather(adapters: list[str] = Query(default=None)):
        if not wx_service:
            return {"status": "error", "detail": "Weather service not configured"}
        ok = await wx_service.broadcast_wx_summary(adapter_names=adapters or None)
        return {"status": "ok" if ok else "partial"}

    @app.post("/api/weather/share")
    async def share_weather(adapters: list[str] = Query(default=None)):
        """Broadcast current conditions + 12h forecast to all adapters."""
        if not wx_service:
            return {"status": "error", "detail": "Weather service not configured"}
        summary = await wx_service.fetch_conditions_and_forecast()
        results = await router.send(body=summary, adapter_names=adapters or None,
                                    raw=wx_service.channel_hint())
        return {"status": "ok", "summary": summary, "sent": results}

    # ── Air quality / wildfire smoke service ────────────────────────────────

    @app.get("/api/airquality")
    async def get_air_quality():
        if not aq_service:
            return {"enabled": False}
        return aq_service.status()

    @app.get("/api/airquality/stations")
    async def get_air_quality_stations():
        if not aq_service:
            return {"stations": []}
        return {"stations": aq_service.stations()}

    @app.get("/api/airquality/purpleair")
    async def get_air_quality_purpleair():
        if not aq_service:
            return {"sensors": []}
        return {"sensors": aq_service.purpleair_sensors()}

    @app.get("/api/airquality/hotspots")
    async def get_air_quality_hotspots():
        if not aq_service:
            return {"hotspots": []}
        if aq_service._lat is not None and aq_service._lon is not None:
            return {"hotspots": aq_service.hotspots_with_distance(aq_service._lat, aq_service._lon)}
        return {"hotspots": aq_service.hotspots()}

    @app.get("/api/airquality/smoke")
    async def get_air_quality_smoke():
        if not aq_service:
            return {"polygons": []}
        return {"polygons": aq_service.smoke_polygons()}

    @app.post("/api/airquality/poll")
    async def poll_air_quality():
        if not aq_service:
            return {"status": "error", "detail": "Air quality service not configured"}
        await aq_service.trigger_poll()
        return {"status": "ok", **aq_service.status()}

    @app.get("/api/airquality/config")
    async def get_aq_config():
        if not aq_service:
            return {"enabled": False}
        return {
            "enabled": aq_service.enabled,
            "airnow_api_key": aq_service._airnow_key,
            "firms_api_key": aq_service._firms_key,
            "purpleair_api_key": aq_service._purpleair_key,
            "poll_interval_sec": aq_service._poll_interval,
            "station_bbox_deg": aq_service._station_bbox_deg,
            "fire_bbox_deg": aq_service._fire_bbox_deg,
            "firms_source": aq_service._fire_source,
            "firms_dayrange": aq_service._fire_dayrange,
            "smoke_bbox_deg": aq_service._smoke_bbox_deg,
            "auto_broadcast_categories": sorted(aq_service._auto_broadcast_categories),
            "auto_broadcast_adapters": aq_service._auto_adapters,
            "auto_broadcast_channel": aq_service._auto_channel,
            "auto_broadcast_min_interval_sec": aq_service._auto_min_interval,
            "auto_broadcast_category_cooldown_sec": aq_service._auto_category_cooldown,
            "auto_broadcast_max_per_hour": aq_service._auto_max_per_hour,
            "broadcast_count_session": aq_service._broadcast_count,
        }

    @app.post("/api/airquality/config")
    async def update_aq_config(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.update_air_quality_config(data)
        return {"status": "ok"}

    @app.post("/api/airquality/share")
    async def share_air_quality(adapters: list[str] = Query(default=None)):
        """Broadcast current AQI/smoke conditions — mirrors /api/weather/share."""
        if not aq_service:
            return {"status": "error", "detail": "Air quality service not configured"}
        summary = aq_service.format_summary()
        results = await aq_service.share_summary(adapter_names=adapters or None)
        return {"status": "ok", "summary": summary, "sent": results}

    # ── Named water bodies (map markers) ─────────────────────────────────

    @app.get("/api/waterbodies")
    async def get_water_bodies():
        if not wb_service:
            return {"enabled": False, "bodies": []}
        wx_bot = getattr(router, "_weather_bot", None)
        bodies = []
        for b in wb_service.water_bodies():
            b = dict(b)
            if wx_bot and b.get("buoy"):
                try:
                    boating, kayak, color = wx_bot._boating_rating(b["buoy"])
                    b["boating_rating"], b["kayak_rating"], b["condition_color"] = boating, kayak, color
                except Exception:
                    pass
            if wx_bot:
                try:
                    factors, phase_label = wx_bot._fish_base_factors(b.get("buoy"))
                    rating, detail = wx_bot._finalize_fish_score(factors)
                    b["fishing_rating"], b["fishing_detail"] = rating, f"{phase_label}{', ' + detail if detail else ''}"
                except Exception:
                    pass
            bodies.append(b)
        return {"enabled": wb_service.enabled, "bodies": bodies}

    @app.get("/api/waterbodies/status")
    async def get_water_bodies_status():
        if not wb_service:
            return {"enabled": False}
        return wb_service.status()

    @app.post("/api/waterbodies/poll")
    async def poll_water_bodies():
        if not wb_service:
            return {"status": "error", "detail": "Water body service not configured"}
        await wb_service.trigger_poll()
        return {"status": "ok", **wb_service.status()}

    @app.get("/api/waterbodies/config")
    async def get_wb_config():
        if not wb_service:
            return {"enabled": False}
        return {
            "enabled": wb_service.enabled,
            "bbox_deg": wb_service._bbox_deg,
            "buoy_match_max_mi": wb_service._buoy_match_max_mi,
            "poll_interval_sec": wb_service._poll_interval,
        }

    @app.post("/api/waterbodies/config")
    async def update_wb_config(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.update_water_body_config(data)
        return {"status": "ok"}

    # ── MeshMapper Coverage API (RF one-way-link diagnostics) ──────────────

    @app.get("/api/meshmapper/status")
    async def get_meshmapper_status():
        if not mm_coverage_service:
            return {"enabled": False, "configured": False}
        return mm_coverage_service.status()

    @app.post("/api/meshmapper/poll")
    async def poll_meshmapper():
        if not mm_coverage_service:
            return {"status": "error", "detail": "MeshMapper coverage service not configured"}
        await mm_coverage_service.trigger_poll()
        return {"status": "ok", **mm_coverage_service.status()}

    @app.post("/api/meshmapper/config")
    async def update_meshmapper_config(request: Request):
        # Only the poll interval is live-editable — the API key stays
        # config.yaml-only so it never round-trips through a browser response.
        if not mm_coverage_service:
            return {"status": "error", "detail": "MeshMapper coverage service not configured"}
        data = await request.json()
        if "poll_interval_sec" in data:
            mm_coverage_service._poll_interval = max(864, int(data["poll_interval_sec"]))
        return {"status": "ok"}

    # ── Map mode colors ───────────────────────────────────────────────────
    # Per-mode marker color overrides for map.html's adapterColor(); falls
    # back to that function's hardcoded defaults for any mode not present.

    _MAP_COLOR_MODES = {"meshtastic", "meshcore", "aprs", "reticulum", "mqtt",
                         "winlink", "js8", "adsb", "ais"}

    @app.get("/api/map-colors")
    async def get_map_colors():
        import json as _json
        raw = await db.get_kv("map_colors")
        return {"colors": _json.loads(raw) if raw else {}}

    @app.post("/api/map-colors")
    async def update_map_colors(request: Request):
        import json as _json
        import re as _re
        data = await request.json()
        colors = data.get("colors", {})
        cleaned = {
            mode: color for mode, color in colors.items()
            if mode in _MAP_COLOR_MODES and isinstance(color, str)
            and _re.fullmatch(r"#[0-9a-fA-F]{6}", color)
        }
        await db.set_kv("map_colors", _json.dumps(cleaned))
        return {"status": "ok", "colors": cleaned}

    # ── Marine / boating buoy (map marker) ──────────────────────────────────

    @app.get("/api/map/mold")
    async def map_mold():
        """Mold-risk grid around the base (humidity/temperature estimate)."""
        from ech.core import map_layers
        lat, lon = getattr(ech_state, "_base_lat", None), getattr(ech_state, "_base_lon", None)
        if lat is None or lon is None:
            return {"cells": [], "error": "base location not set"}
        try:
            return await map_layers.mold_grid(lat, lon)
        except Exception as exc:
            return {"cells": [], "error": f"{type(exc).__name__}"}

    @app.get("/api/aredn/cameras")
    async def aredn_cameras_api():
        """Cameras / video streams advertised on the AREDN mesh, checked once a
        day (ech/core/aredn_cameras.py). Login required (middleware)."""
        from ech.core.aredn_cameras import service as cams
        d = cams.data or {}
        return {"cameras": d.get("cameras", []), "generated_at": d.get("generated_at"),
                "summary": d.get("summary", {}), "error": cams.last_error, "running": cams.running,
                "enabled": cams.enabled}

    def _services_payload() -> dict:
        from ech.core.aredn_services import service as svc
        d = svc.data or {}
        return {"services": d.get("services", []), "categories": d.get("categories", []),
                "generated_at": d.get("generated_at"), "summary": d.get("summary", {}),
                "regions": svc.regions_meta(), "sharing": svc.sharing_meta(), "error": svc.last_error,
                "running": svc.running, "enabled": svc.enabled}

    @app.get("/api/aredn/services")
    async def aredn_services_api():
        """Everything advertised as a service on the AREDN mesh, by category,
        checked once a day (ech/core/aredn_services.py). Login required."""
        return _services_payload()

    @app.get("/api/aircraft/watch")
    async def aircraft_watch_api(hours: float = 24):
        """Military / rescue / emergency / helicopter aircraft we see now, and the
        NGR&S (Gloucester Hill) spots matched against our own ADS-B tracks."""
        from ech.core import aircraft_watch
        return await aircraft_watch.watch(router, db, min(max(hours, 1), 24 * 7))

    @app.get("/api/map/tropical")
    async def map_tropical():
        """NHC active storms (their JSON has no CORS header, so the server fetches it)."""
        import httpx
        from ech.core import identity
        try:
            async with httpx.AsyncClient(timeout=12, headers={"User-Agent": identity.user_agent()}) as c:
                r = await c.get("https://www.nhc.noaa.gov/CurrentStorms.json")
                r.raise_for_status()
                return {"activeStorms": [{k: s.get(k) for k in ("id", "name", "classification", "intensity",
                                                                 "pressure", "latitudeNumeric", "longitudeNumeric",
                                                                 "movementDir", "movementSpeed", "lastUpdate")}
                                         for s in r.json().get("activeStorms") or []]}
        except Exception as exc:
            return {"activeStorms": [], "error": type(exc).__name__}

    @app.get("/api/map/pollen/status")
    async def map_pollen_status():
        key = ((_cfg_now().get("map_layers") or {}).get("google_pollen_api_key") or "")
        return {"available": bool(key)}

    @app.get("/api/map/pollen/{kind}/{z}/{x}/{y}.png")
    async def map_pollen_tile(kind: str, z: int, x: int, y: int):
        from ech.core import map_layers
        key = ((_cfg_now().get("map_layers") or {}).get("google_pollen_api_key") or "")
        if not key or kind not in map_layers.POLLEN_KINDS or not (0 <= z <= 16):
            raise HTTPException(status_code=404, detail="Not found")
        blob = await map_layers.pollen_tile(key, kind, z, x, y)
        if not blob:
            raise HTTPException(status_code=404, detail="Not found")
        return Response(content=blob, media_type="image/png", headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/outlook")
    async def get_outlook():
        """Sap runs, ski areas, nearby trains and the doom-o-meter (Messages page Outlook tab)."""
        from ech.core.outlook import get_service as _outlook
        from ech.core.news_markets import get_service as _news

        async def safe(coro, default):
            try:
                return await coro
            except Exception as exc:
                log.info("outlook panel: %s", exc)
                return default
        nm = _news(_cfg_now())
        out, panel, sent, local, world = await asyncio.gather(
            _outlook({}, state=ech_state, wx_service=wx_service).summary(),
            safe(nm.panel_quotes(), []), safe(nm.sentiment(), {}),
            safe(nm.headlines("local", 10), []), safe(nm.headlines("world", 10), []))
        out["markets"] = {"groups": panel, "sentiment": sent}
        # Conditions: the bot's own fishing/tide/marine/AQI/sun/moon/space-weather lines
        bot = getattr(router, "_weather_bot", None)
        cond = {}
        if bot is not None and getattr(bot, "_client", None) is not None:
            calls = {"fish": bot._cmd_fish, "tide": bot._cmd_tide, "marine": bot._cmd_marine,
                     "smoke": bot._cmd_smoke, "sun": bot._cmd_sun, "solar": bot._cmd_solar}
            res = await asyncio.gather(*(safe(asyncio.wait_for(f(), 20), "") for f in calls.values()))
            cond = {k: v for k, v in zip(calls, res) if v and not str(v).lower().startswith(k + ":")}
            try:
                cond["moon"] = bot._cmd_moon()
            except Exception:
                pass
        out["conditions"] = cond
        out["news"] = {"local": local, "world": world}
        return out

    @app.get("/api/marine")
    async def get_marine():
        wx_bot = getattr(router, "_weather_bot", None)
        if not wx_bot or not wx_bot._ndbc_station:
            return {"configured": False}
        result = {
            "configured": True,
            "station": wx_bot._ndbc_station,
            "lat": wx_bot._ndbc_lat,
            "lon": wx_bot._ndbc_lon,
        }
        try:
            result["summary"] = await wx_bot._cmd_marine()
        except Exception as exc:
            result["summary"] = f"marine: error ({type(exc).__name__})"
        try:
            reading = await wx_bot._fetch_buoy_reading()
            if reading:
                boating, kayak, color = wx_bot._boating_rating(reading)
                result.update({"boating_rating": boating, "kayak_rating": kayak, "color": color})
        except Exception:
            pass
        try:
            result["fishing_summary"] = await wx_bot._cmd_fish()
        except Exception:
            pass
        return result

    @app.post("/api/time-sync")
    async def time_sync_broadcast(adapters: list[str] = Query(default=None),
                                  incident: str = ""):
        if wx_service:
            ok = await wx_service.broadcast_time_sync(
                adapter_names=adapters, incident_name=incident
            )
        else:
            results = await router.send(
                body=f"TIME SYNC: {__import__('datetime').datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')}",
                adapter_names=adapters,
            )
            ok = all(results.values())
        targets = adapters or list(router._adapters.keys())
        synced = {}
        for name in targets:
            a = router._adapters.get(name)
            if a and a._connected:
                synced[name] = await a.time_sync()
        return {"status": "ok" if ok else "partial", "synced": synced}

    @app.post("/api/announce")
    async def announce_nodes(adapters: list[str] | None = None):
        targets = adapters or list(router._adapters.keys())
        results = {}
        for name in targets:
            a = router._adapters.get(name)
            if a and a._connected:
                results[name] = await a.announce()
        return {"status": "ok", "results": results}

    @app.post("/api/ping")
    async def ping_node(request: Request):
        data = await request.json()
        adapter_name = data.get("adapter")
        node_id      = data.get("node_id", "").strip()
        # flood=true sends an UNDIRECTED trace probe (the mesh picks the path)
        # — used alongside a directed trace to compare the stored route
        # against whatever route the mesh actually answers by.
        if data.get("flood"):
            node_id = ""
        elif not node_id:
            return {"status": "error", "detail": "adapter and node_id required"}
        if not adapter_name:
            return {"status": "error", "detail": "adapter required"}
        a = router._adapters.get(adapter_name)
        if not a:
            return {"status": "error", "detail": f"adapter '{adapter_name}' not found"}
        if not a._connected:
            return {"status": "error", "detail": "adapter not connected"}
        via = data.get("via")
        if via is not None and not isinstance(via, list):
            return {"status": "error", "detail": "via must be a list of node_ids"}
        result = await a.ping(node_id, via=via)
        return result

    _sweep_tasks: set = set()

    @app.post("/api/trace_sweep")
    async def trace_sweep(request: Request):
        """Hop-by-hop trace over every candidate route to a MeshCore node
        (operator idea 2026-10-16). Takes minutes - runs in the background and
        posts one summary to the message feed. Not viewer-allowed: it keys up
        the radio up to trace_sweep_max_probes times."""
        data = await request.json()
        a = router._adapters.get(data.get("adapter") or "")
        node_id = str(data.get("node_id") or "").strip()
        if a is None or not hasattr(a, "trace_sweep"):
            return {"status": "error", "detail": "a MeshCore adapter is required"}
        if not node_id:
            return {"status": "error", "detail": "node_id required"}
        if not a._connected:
            return {"status": "error", "detail": "adapter not connected"}
        if getattr(a, "_sweep_running", False):
            return {"status": "error", "detail": "a sweep is already running"}
        routes = a._infer_routes(node_id[:2]) if hasattr(a, "_infer_routes") else []
        t = asyncio.create_task(a.trace_sweep(node_id))
        _sweep_tasks.add(t)
        t.add_done_callback(_sweep_tasks.discard)
        return {"status": "started", "candidate_routes": max(1, len(routes)),
                "max_probes": int(a.config.get("trace_sweep_max_probes", 8))}

    # ── Prometheus metrics ────────────────────────────────────────────────

    @app.get("/metrics")
    async def prometheus_metrics():
        from ech.core.metrics import get_metrics_output
        body, content_type = get_metrics_output()
        return Response(content=body, media_type=content_type)

    # ── Audio devices (sound card enumeration for cw_audio etc.) ──────────

    @app.get("/api/audio/devices")
    async def audio_devices():
        from ech.adapters.cw_audio import list_audio_devices
        return list_audio_devices()

    # ── Analytics ──────────────────────────────────────────────────────────

    # 30-day floor requested for the Analytics page (O89) — message_stats_hourly
    # is independently retained 90 days (purge_old_stats()) specifically so it
    # outlives per-adapter message purging, so the data behind this chart was
    # already there; the API cap at 14 days was the only thing hiding it.
    @app.get("/api/analytics/messages_by_adapter")
    async def analytics_messages_by_adapter(hours: int = Query(48, le=24 * 30)):
        buckets = await db.get_message_time_buckets(hours=hours)
        return {"hours": hours, "buckets": buckets}

    @app.get("/api/analytics/commands")
    async def analytics_commands(hours: int | None = Query(None, le=24 * 30)):
        stats = await db.get_command_usage_stats(hours=hours)
        return {"hours": hours, "commands": stats}

    @app.get("/api/analytics/anomalies")
    async def analytics_anomalies(hours: int = Query(48, le=24 * 30)):
        buckets = await db.get_anomaly_time_buckets(hours=hours)
        return {"hours": hours, "buckets": buckets}

    # Network path probe (O168): speed tests + traceroutes. Hops are only sent
    # for the newest traceroute per target and for each route change, so a
    # 30-day range stays small (one row every 15 min x targets otherwise).
    @app.get("/api/analytics/netprobe")
    async def analytics_netprobe(hours: int = Query(48, le=24 * 90)):
        rows = await db.get_net_probe(hours=hours)
        last_sig: dict[str, str] = {}
        newest: dict[str, int] = {}
        for i, r in enumerate(rows):
            if r["kind"] != "traceroute":
                continue
            newest[r["target"]] = i
            sig = r.get("path_sig") or ""
            r["route_changed"] = bool(sig) and r["target"] in last_sig and last_sig[r["target"]] != sig
            r["first_seen"] = bool(sig) and r["target"] not in last_sig
            if sig:
                last_sig[r["target"]] = sig
        keep = set(newest.values())
        for i, r in enumerate(rows):
            hj = r.pop("hops_json", None)
            if hj and r["kind"] in ("web", "mesh"):
                try:
                    r["detail"] = json.loads(hj)   # small: timings / colo, or mesh hop SNRs
                except ValueError:
                    pass
            elif hj and (i in keep or r.get("route_changed") or r.get("first_seen")):
                try:
                    r["hops"] = json.loads(hj)
                except ValueError:
                    pass
        return {"hours": hours, "status": net_probe.status() if net_probe else {"enabled": False},
                "results": rows}

    @app.get("/api/analytics/netprobe/config")
    async def analytics_netprobe_config():
        if not net_probe:
            return {"enabled": False, "available": False}
        return {**net_probe.config(), **{k: v for k, v in net_probe.status().items()
                                        if k in ("speedtest_available", "traceroute_available",
                                                 "running", "last_run")}}

    @app.post("/api/analytics/netprobe/config")
    async def analytics_netprobe_set_config(request: Request):
        """Settings page: enable/disable, intervals, targets. Applied live and
        saved to config.yaml (network_probe section)."""
        await _admin_required(request)
        if not net_probe:
            raise HTTPException(status_code=400, detail="Network probe service not loaded")
        from ech.core.net_probe import validate_config
        try:
            cfg = validate_config(await request.json())
        except ValueError as exc:
            return {"status": "error", "detail": str(exc)}
        await net_probe.apply_config(cfg)
        import yaml
        cfg_path = Path("/etc/ech/config.yaml")
        if not cfg_path.exists():
            cfg_path = Path(config_path or "config.yaml")
        try:
            with open(cfg_path, encoding="utf-8") as f:
                full_cfg = yaml.safe_load(f) or {}
            section = full_cfg.get("network_probe") or {}
            section.update(cfg)
            full_cfg["network_probe"] = section
            atomic_write_yaml(cfg_path, full_cfg)
        except Exception as exc:
            log.warning("netprobe config save failed: %s", exc)
            return {"status": "ok", "saved": False,
                    "detail": f"Applied, but not saved to {cfg_path}: {exc}"}
        return {"status": "ok", "saved": True}

    @app.post("/api/analytics/netprobe/run")
    async def analytics_netprobe_run(request: Request, speedtest: bool = Query(True)):
        await _admin_required(request)
        if not net_probe or not net_probe.enabled:
            raise HTTPException(status_code=400, detail="Network path probe is off — enable it in Settings")
        if net_probe.status()["running"]:
            return {"ok": True, "detail": "A probe is already running"}
        asyncio.create_task(net_probe.run_once(force_speed=speedtest), name="net-probe-manual")
        return {"ok": True, "detail": "Probe started — results in about 2 minutes"}

    @app.get("/analytics", response_class=HTMLResponse)
    async def analytics_page():
        template = UI_DIR / "templates" / "analytics.html"
        if template.exists():
            return HTMLResponse(content=_render_template("analytics.html"), headers=_NO_CACHE)
        return HTMLResponse(content="<h1>Analytics page not found</h1>")

    # ── Anomaly dashboard page ────────────────────────────────────────────

    @app.get("/anomalies", response_class=HTMLResponse)
    async def anomaly_page():
        template = UI_DIR / "templates" / "anomalies.html"
        if template.exists():
            return HTMLResponse(content=_render_template("anomalies.html"), headers=_NO_CACHE)
        return HTMLResponse(content="<h1>Anomaly dashboard not found</h1>")

    # ── SKYWARN reports ───────────────────────────────────────────────────

    @app.get("/api/skywarn")
    async def get_skywarn_reports_api(limit: int = 200):
        reports = await db.get_skywarn_reports(limit=limit)
        return {"reports": reports, "total": len(reports)}

    @app.post("/api/skywarn/{report_id}")
    async def update_skywarn_report_api(report_id: int, request: Request):
        from fastapi import HTTPException
        fields = await request.json()
        updated = await db.update_skywarn_report(report_id, fields)
        if not updated:
            raise HTTPException(status_code=404, detail="report not found")
        return {"status": "ok", "report": updated}

    @app.post("/api/skywarn/{report_id}/complete")
    async def complete_skywarn_report_api(report_id: int, request: Request):
        from fastapi import HTTPException
        data = await request.json() if await request.body() else {}
        completed = bool(data.get("completed", True))
        updated = await db.set_skywarn_completed(report_id, completed)
        if not updated:
            raise HTTPException(status_code=404, detail="report not found")
        return {"status": "ok", "report": updated}

    @app.delete("/api/skywarn/{report_id}")
    async def delete_skywarn_report_api(report_id: int):
        from fastapi import HTTPException
        ok = await db.delete_skywarn_report(report_id)
        if not ok:
            raise HTTPException(status_code=404, detail="report not found")
        return {"status": "ok"}

    @app.get("/skywarn", response_class=HTMLResponse)
    @app.get("/strips", response_class=HTMLResponse)
    @app.get("/reports", response_class=HTMLResponse)
    async def reports_page():
        template = UI_DIR / "templates" / "reports.html"
        if template.exists():
            return HTMLResponse(content=_render_template("reports.html"), headers=_NO_CACHE)
        return HTMLResponse(content="<h1>Reports page not found</h1>")

    @app.get("/status-board", response_class=HTMLResponse)
    async def status_board_page():
        template = UI_DIR / "templates" / "status_board.html"
        if template.exists():
            return HTMLResponse(content=_render_template("status_board.html"), headers=_NO_CACHE)
        return HTMLResponse(content="<h1>Status Board page not found</h1>")

    # ── Strip (RI) reports ────────────────────────────────────────────────

    @app.get("/api/strip_reports")
    async def get_strip_reports_api(limit: int = 200):
        reports = await db.get_strip_reports(limit=limit)
        return {"reports": reports, "total": len(reports)}

    @app.post("/api/strip_reports/{report_id}")
    async def update_strip_report_api(report_id: int, request: Request):
        from fastapi import HTTPException
        data = await request.json()
        answers = data.get("answers")
        strip_text = data.get("strip_text")
        updated = await db.update_strip_report(report_id, answers=answers, strip_text=strip_text)
        if not updated:
            raise HTTPException(status_code=404, detail="report not found")
        return {"status": "ok", "report": updated}

    @app.post("/api/strip_reports/{report_id}/sent")
    async def set_strip_sent_api(report_id: int, request: Request):
        from fastapi import HTTPException
        data = await request.json() if await request.body() else {}
        sent = bool(data.get("sent", True))
        updated = await db.set_strip_sent(report_id, sent)
        if not updated:
            raise HTTPException(status_code=404, detail="report not found")
        return {"status": "ok", "report": updated}

    @app.delete("/api/strip_reports/{report_id}")
    async def delete_strip_report_api(report_id: int):
        from fastapi import HTTPException
        ok = await db.delete_strip_report(report_id)
        if not ok:
            raise HTTPException(status_code=404, detail="report not found")
        return {"status": "ok"}

    # ── Emergency status board (O93) ────────────────────────────────────────
    # Operator-entered — see ech/core/database.py's emergency_status table
    # docstring and ECH_REQUIREMENTS_AND_PROGRESS.md's O93 entry for why
    # (no confirmed-real open API exists for hospital-bed/shelter status).

    @app.get("/api/emergency-status")
    async def get_emergency_status_api(category: str | None = None):
        entries = await db.get_emergency_status(category=category)
        return {"entries": entries, "total": len(entries)}

    @app.post("/api/emergency-status")
    async def add_emergency_status_api(request: Request):
        data = await request.json()
        category = str(data.get("category", "")).strip()
        name = str(data.get("name", "")).strip()
        if not category or not name:
            return {"status": "error", "detail": "category and name are required"}
        entry_id = await db.add_emergency_status(
            category=category, name=name,
            status=str(data.get("status", "")), details=str(data.get("details", "")),
            lat=data.get("lat"), lon=data.get("lon"),
            updated_by=str(data.get("updated_by", "")) or _op_callsign,
        )
        return {"status": "ok", "id": entry_id}

    @app.post("/api/emergency-status/{entry_id}")
    async def update_emergency_status_api(entry_id: int, request: Request):
        from fastapi import HTTPException
        data = await request.json()
        fields = {k: data[k] for k in ("category", "name", "status", "details", "lat", "lon")
                   if k in data}
        fields["updated_by"] = str(data.get("updated_by", "")) or _op_callsign
        ok = await db.update_emergency_status(entry_id, **fields)
        if not ok:
            raise HTTPException(status_code=404, detail="entry not found")
        return {"status": "ok"}

    @app.delete("/api/emergency-status/{entry_id}")
    async def delete_emergency_status_api(entry_id: int):
        from fastapi import HTTPException
        ok = await db.delete_emergency_status(entry_id)
        if not ok:
            raise HTTPException(status_code=404, detail="entry not found")
        return {"status": "ok"}

    # ── Bot active sessions (strip/skywarn guided forms in progress) ───────

    @app.get("/api/bot/sessions")
    async def get_bot_active_sessions():
        wx_bot = getattr(router, "_weather_bot", None)
        if not wx_bot or not hasattr(wx_bot, "active_sessions"):
            return {"sessions": []}
        return {"sessions": wx_bot.active_sessions()}

    # ── Auth ──────────────────────────────────────────────────────────────

    @app.get("/login", response_class=HTMLResponse)
    async def login_page():
        # O100: must go through _render_template() (not a raw file read) so
        # the base_path patch script/link rewrite apply here too — this is
        # often the very first page hit behind a sub-path reverse proxy, and
        # its own fetch('/api/auth/login') would otherwise silently miss
        # the proxy prefix, locking operators out before they even start.
        content = _render_template("login.html") if (UI_DIR / "templates" / "login.html").exists() else "<h1>Login</h1>"
        return HTMLResponse(content=content, headers=_NO_CACHE)

    async def _legal_accepted() -> bool:
        """O180: the legal / licensing / interference terms were agreed to,
        by the installer (config legal_accepted) or at first sign-in (db)."""
        if _legal_in_config:
            return True
        try:
            return bool(await db.get_kv("legal_accepted"))
        except Exception:
            return False

    @app.get("/change-password", response_class=HTMLResponse)
    async def change_password_page(request: Request):
        content = (_render_template("change_password.html")
                   if (UI_DIR / "templates" / "change_password.html").exists() else "<h1>Change Password</h1>")
        # First-run setup (the forced change of the default password) also
        # asks for the legal agreement, unless the installer already got it.
        from ech.core.auth import SESSION_COOKIE
        session = await auth.get_session(request.cookies.get(SESSION_COOKIE, "")) if auth else None
        if session and session.get("must_change_pw") and not await _legal_accepted():
            content = content.replace('data-legal="0"', 'data-legal="1"', 1)
        return HTMLResponse(content=content, headers=_NO_CACHE)

    @app.post("/api/auth/change-password")
    async def do_change_password(request: Request):
        from fastapi.responses import JSONResponse, RedirectResponse
        from ech.core.auth import SESSION_COOKIE
        token = request.cookies.get(SESSION_COOKIE, "")
        session = await auth.get_session(token) if auth else {"username": "admin", "role": "admin"}
        if not session:
            raise HTTPException(status_code=401, detail="Not authenticated")
        content_type = request.headers.get("content-type", "")
        if "application/x-www-form-urlencoded" in content_type:
            form = await request.form()
            new_password = form.get("new_password", "")
            confirm = form.get("confirm_password", "")
            accept_legal = form.get("accept_legal") in ("1", "on", "true")
            use_redirect = True
        else:
            data = await request.json()
            new_password = data.get("new_password", "")
            confirm = data.get("confirm_password", "")
            accept_legal = data.get("accept_legal") is True
            use_redirect = False
        need_legal = bool(session.get("must_change_pw")) and not await _legal_accepted()
        if need_legal and not accept_legal:
            if use_redirect:
                return RedirectResponse(url="/change-password?error=legal", status_code=303)
            raise HTTPException(status_code=400, detail="Agree to the legal, licensing and interference terms to continue")
        if not new_password or len(new_password) < 8:
            if use_redirect:
                return RedirectResponse(url="/change-password?error=short", status_code=303)
            raise HTTPException(status_code=400, detail="Password must be at least 8 characters")
        if new_password != confirm:
            if use_redirect:
                return RedirectResponse(url="/change-password?error=mismatch", status_code=303)
            raise HTTPException(status_code=400, detail="Passwords do not match")
        if auth:
            await auth.change_password(session["username"], new_password)
        log.info("AUTH: %s changed password via forced change flow", session["username"])
        if need_legal:
            from datetime import datetime as _dt, timezone as _tz
            await db.set_kv("legal_accepted", f"{_dt.now(_tz.utc).isoformat(timespec='seconds')} by {session['username']}")
            log.info("AUTH: %s accepted the legal, licensing and interference terms", session["username"])
        from ech.core.audit import record as _audit_record
        await _audit_record(db, request, session["username"], session.get("role", ""), "password_change")
        if use_redirect:
            resp = RedirectResponse(url="/", status_code=303)
        else:
            resp = JSONResponse({"status": "ok"})
        return resp

    # Simple in-memory brute-force guard: track failed attempts per IP.
    _login_failures: dict[str, list[float]] = {}
    _LOGIN_MAX_ATTEMPTS = 10
    _LOGIN_WINDOW_SEC   = 60.0

    def _check_login_rate(ip: str) -> bool:
        """Return True if the IP is allowed to attempt login, False if rate-limited."""
        import time as _time
        now = _time.monotonic()
        attempts = _login_failures.get(ip, [])
        attempts = [t for t in attempts if now - t < _LOGIN_WINDOW_SEC]
        _login_failures[ip] = attempts
        return len(attempts) < _LOGIN_MAX_ATTEMPTS

    def _record_login_failure(ip: str) -> None:
        import time as _time
        _login_failures.setdefault(ip, []).append(_time.monotonic())

    @app.post("/api/auth/login")
    async def do_login(request: Request):
        from ech.core.auth import SESSION_COOKIE, SESSION_EXPIRE_HOURS
        from fastapi.responses import JSONResponse, RedirectResponse

        client_ip = (request.client.host if request.client else "unknown")
        if not _check_login_rate(client_ip):
            log.warning("AUTH: rate-limit hit from %s", client_ip)
            raise HTTPException(status_code=429, detail="Too many login attempts — wait 60 seconds")

        content_type = request.headers.get("content-type", "")
        if "application/x-www-form-urlencoded" in content_type:
            form = await request.form()
            username = form.get("username", "")
            password = form.get("password", "")
            next_url = form.get("next", "/")
            use_redirect = True
        else:
            data = await request.json()
            username = data.get("username", "")
            password = data.get("password", "")
            next_url = data.get("next", "/")
            use_redirect = False

        # Reject open-redirect payloads — next must be a relative path
        if not next_url or not next_url.startswith("/") or next_url.startswith("//"):
            next_url = "/"

        token = await auth.login(username, password) if auth else None
        from ech.core.audit import record as _audit_record
        if not token:
            _record_login_failure(client_ip)
            await _audit_record(db, request, username, "", "login", success=False)
            if use_redirect:
                return RedirectResponse(url="/login?error=1", status_code=303)
            raise HTTPException(status_code=401, detail="Invalid credentials")

        session_after = await auth.get_session(token) if auth else None
        await _audit_record(db, request, username, (session_after or {}).get("role", ""), "login", success=True)

        if use_redirect:
            resp = RedirectResponse(url=next_url, status_code=303)
        else:
            resp = JSONResponse({"status": "ok", "username": username})

        resp.set_cookie(
            SESSION_COOKIE, token,
            max_age=SESSION_EXPIRE_HOURS * 3600,
            httponly=True,
            samesite="lax",
            # Secure on the HTTPS port only: browsers drop Secure cookies over
            # plain HTTP, which made logins on the HTTP port bounce straight
            # back to /login.
            secure=secure_cookies and request.url.scheme == "https",
            path="/",
        )
        return resp

    @app.post("/api/auth/logout")
    async def do_logout(request: Request):
        from fastapi.responses import JSONResponse
        from ech.core.auth import SESSION_COOKIE
        token = request.cookies.get(SESSION_COOKIE, "")
        session = await auth.get_session(token) if (auth and token) else None
        if auth and token:
            await auth.logout(token)
        if session:
            from ech.core.audit import record as _audit_record
            await _audit_record(db, request, session["username"], session.get("role", ""), "logout")
        resp = JSONResponse({"status": "ok"})
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    @app.get("/api/auth/me")
    async def whoami(request: Request):
        session = await auth.require_session(request) if auth else {"username":"guest","role":"admin"}
        if not session:
            return {"authenticated": False}
        return {"authenticated": True, **session}

    @app.get("/api/auth/sessions")
    async def active_sessions():
        sessions = await db.get_active_sessions()
        return {"sessions": sessions, "count": len(sessions)}

    @app.delete("/api/auth/sessions/{username}")
    async def force_logout_user(username: str, request: Request):
        """Admin-only: revoke all sessions for a user, forcing them to re-login."""
        session = await auth.require_session(request) if auth else {"role": "admin"}
        if not session or session.get("role") != "admin":
            from starlette.responses import JSONResponse as _JR
            return _JR({"status": "error", "detail": "admin required"}, status_code=403)
        count = await db.delete_sessions_for_user(username)
        log.info("AUTH: admin '%s' force-logged-out '%s' (%d session(s) revoked)",
                 session.get("username", "?"), username, count)
        from ech.core.audit import record as _audit_record
        await _audit_record(db, request, session.get("username", "?"), "admin",
                             "force_logout", detail=f"target={username}")
        return {"status": "ok", "username": username, "sessions_revoked": count}

    @app.get("/api/users")
    async def get_users(request: Request):
        return {"users": await db.get_users()}

    @app.post("/api/users")
    async def create_user(request: Request):
        data = await request.json()
        if not auth:
            return {"status": "error", "detail": "auth not configured"}
        ok = await auth.create_user(data["username"], data["password"], data.get("role","operator"),
                                     color=data.get("color", "#8b949e"))
        acting = await auth.require_session(request)
        from ech.core.audit import record as _audit_record
        await _audit_record(db, request, (acting or {}).get("username", "?"), "admin",
                             "user_create", detail=f"target={data['username']} role={data.get('role','operator')}",
                             success=ok)
        return {"status": "ok" if ok else "error"}

    @app.delete("/api/users/{username}")
    async def delete_user(username: str, request: Request):
        await db.delete_user(username)
        acting = await auth.require_session(request) if auth else None
        from ech.core.audit import record as _audit_record
        await _audit_record(db, request, (acting or {}).get("username", "?"), "admin",
                             "user_delete", detail=f"target={username}")
        return {"status": "ok"}

    @app.post("/api/users/{username}/color")
    async def set_user_color(username: str, request: Request):
        import re as _re
        data = await request.json()
        color = data.get("color", "")
        if not _re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            from starlette.responses import JSONResponse as _JR
            return _JR({"status": "error", "detail": "color must be a #rrggbb hex value"}, status_code=400)
        await db.update_user_color(username, color)
        return {"status": "ok"}

    @app.post("/api/users/{username}/password")
    async def change_password(username: str, request: Request):
        """This whole path is already admin-gated (ADMIN_PREFIXES: '/api/users').
        force_change distinguishes an admin resetting SOMEONE ELSE's password
        (forces them to pick their own at next login) from an admin changing
        their own via the Settings page's "Change my password" box (shouldn't
        immediately re-demand a change)."""
        data = await request.json()
        if auth:
            if data.get("force_change"):
                await auth.admin_reset_password(username, data["password"])
            else:
                await auth.change_password(username, data["password"])
        acting = await auth.require_session(request) if auth else None
        from ech.core.audit import record as _audit_record
        await _audit_record(db, request, (acting or {}).get("username", "?"), "admin",
                             "password_reset", detail=f"target={username}")
        return {"status": "ok"}

    # ── ECH State / Mode ──────────────────────────────────────────────────

    @app.get("/api/state")
    async def get_state():
        return ech_state.snapshot() if ech_state else {}

    @app.post("/api/state/mode")
    async def set_mode(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.set_mode(data.get("mode", "standard"))
        return {"status": "ok", "mode": ech_state.mode if ech_state else "unknown"}

    @app.post("/api/state/simulation")
    async def set_simulation(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.set_simulation(bool(data.get("enabled", True)))
        return {"status": "ok"}

    @app.post("/api/state/incident")
    async def set_incident(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.set_incident(data.get("incident_name", ""))
        return {"status": "ok"}

    @app.post("/api/state/operator")
    async def set_operator(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.set_operator(data.get("callsign", ""))
        return {"status": "ok"}

    # ── System GPS ───────────────────────────────────────────────────────

    @app.get("/api/gps")
    async def get_gps_status():
        if gps_reader is None:
            return {"enabled": False, "detail": "No GPS configured (add 'gps:' section to config.yaml)"}
        return {"enabled": True, **gps_reader.status}

    # ── Adapter config management ─────────────────────────────────────────

    @app.get("/api/adapter-config")
    async def get_adapter_config():
        import yaml
        from pathlib import Path
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f)
            return {"adapters": cfg.get("adapters", []), "bridge_rules": cfg.get("bridge_rules", [])}
        except Exception as exc:
            return {"error": str(exc)}

    @app.post("/api/adapter-config")
    async def save_adapter_config(request: Request):
        import yaml
        from pathlib import Path
        data = await request.json()
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        # Pre-build yaml snippet in case write fails (permission error etc.)
        new_adapters = data.get("adapters", [])
        # Drop blank fields the editor sends for untouched inputs — "" is never
        # a meaningful setting, and e.g. port: '' made Meshtastic try to open a
        # device literally named '' instead of auto-detecting.
        if isinstance(new_adapters, list):
            new_adapters = [{k: v for k, v in a.items() if v != ""} if isinstance(a, dict) else a
                            for a in new_adapters]
        yaml_snippet = yaml.dump(
            {"adapters": new_adapters}, default_flow_style=False, allow_unicode=True
        ).strip()
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            cfg["adapters"] = new_adapters
            if "bridge_rules" in data:
                from ech.core.bridge import BridgeEngine, BridgeConfigError
                try:
                    cfg["bridge_rules"] = [r.to_dict() for r in BridgeEngine.validate(data["bridge_rules"])]
                except BridgeConfigError as exc:
                    return {"status": "error", "detail": f"bridge_rules: {exc}"}
            atomic_write_yaml(config_path, cfg)
            return {"status": "ok", "note": "Restart ECH to apply adapter changes"}
        except PermissionError as exc:
            return {
                "status": "error",
                "detail": str(exc),
                "yaml_snippet": yaml_snippet,
                "fix_hint": f"sudo chown $(whoami) {config_path}",
            }
        except Exception as exc:
            return {"status": "error", "detail": str(exc), "yaml_snippet": yaml_snippet}

    @app.post("/api/config/channels")
    async def save_channel_key(request: Request):
        """Add/update a channel PSK in config.yaml. Requires ECH restart to decrypt messages."""
        import yaml
        import re
        from pathlib import Path
        from fastapi import HTTPException
        data = await request.json()
        idx = int(data.get("idx", 0))
        key_hex = str(data.get("key_hex", "")).strip().lower()
        if not re.match(r'^[0-9a-f]{8,}$', key_hex):
            raise HTTPException(status_code=400, detail="key_hex must be a hex string (min 8 chars)")
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            channels = cfg.get("channels", [])
            if not isinstance(channels, list):
                channels = []
            # Update existing entry for this idx or append
            for ch in channels:
                if isinstance(ch, dict) and ch.get("idx") == idx:
                    ch["key_hex"] = key_hex
                    break
            else:
                channels.append({"idx": idx, "key_hex": key_hex})
            cfg["channels"] = channels
            atomic_write_yaml(config_path, cfg)
            return {"status": "ok", "note": "Restart ECH to decrypt messages with this key"}
        except PermissionError as exc:
            raise HTTPException(status_code=500, detail=f"Config write denied: {exc}. Run: sudo chown $(whoami) {config_path}")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.get("/api/bridge-rules/status")
    async def bridge_status():
        """Live per-rule counters (forwarded / dropped by reason / dry-run
        would-forward) and the recent decision log, for the Settings editor."""
        router._bridge.ensure_loaded(router._bridge_rules)
        return router._bridge.status()

    @app.post("/api/bridge-rules")
    async def save_bridge_rules(request: Request):
        """Save bridge rules to config.yaml and apply them live without restart."""
        import yaml
        from pathlib import Path
        from ech.core.bridge import BridgeEngine, BridgeConfigError
        data = await request.json()
        try:
            parsed = BridgeEngine.validate(data.get("rules", []))
        except BridgeConfigError as exc:
            return {"status": "error", "detail": str(exc)}
        # Store the normalised form (legacy {from_adapter,to_adapter} rules
        # come back as explicit one-way text bridges)
        rules = [r.to_dict() for r in parsed]
        # Apply live to running router
        router._bridge_rules = rules
        # Persist to config.yaml
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            cfg["bridge_rules"] = rules
            atomic_write_yaml(config_path, cfg)
            return {"status": "ok", "rules": rules,
                    "note": f"{len(rules)} rule(s) applied live and saved to config"}
        except Exception as exc:
            # Applied live but couldn't persist — warn rather than fail
            return {"status": "ok", "rules": rules, "applied_live": True,
                    "warning": f"Applied live but could not save to config: {exc}"}

    # ── Base location ──────────────────────────────────────────────────────

    @app.post("/api/base-location")
    async def set_base_location(request: Request):
        """Set the global base location — live-updates weather coords and mock adapter positions."""
        data = await request.json()
        lat = float(data.get("lat", 0))
        lon = float(data.get("lon", 0))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return {"status": "error", "detail": "Invalid coordinates"}
        # Live update: weather service, running mock adapters, DB
        if ech_state:
            await ech_state.set_base_location(lat, lon)
        return {"status": "ok", "lat": lat, "lon": lon,
                "note": "Mock adapter positions and weather coordinates updated live"}

    # ── Weather config ────────────────────────────────────────────────────

    @app.get("/api/weather/config")
    async def get_wx_config():
        if not wx_service:
            return {"enabled": False}
        return {
            "enabled": wx_service.enabled,
            "nws_area": wx_service._area,
            "nws_lat": wx_service._lat,
            "nws_lon": wx_service._lon,
            "poll_interval_sec": wx_service._poll_interval,
            "severity_filter": list(wx_service._severity_filter),
            "auto_broadcast_severities": sorted(wx_service._auto_broadcast_severities),
            "auto_broadcast_adapters": wx_service._auto_adapters,
            "auto_broadcast_channel": wx_service._auto_channel,
            "auto_broadcast_min_interval_sec": wx_service._auto_min_interval,
            "auto_broadcast_event_cooldown_sec": wx_service._auto_event_cooldown,
            "auto_broadcast_max_per_hour": wx_service._auto_max_per_hour,
            "broadcast_count_session": wx_service._broadcast_count,
        }

    @app.post("/api/weather/config")
    async def update_wx_config(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.update_weather_config(data)
        return {"status": "ok"}

    @app.get("/api/weather/alerts")
    async def get_weather_alerts():
        """Return currently active NWS alerts with seen/unseen status."""
        if not wx_service:
            return {"enabled": False, "alerts": []}
        alerts = [
            {**a, "seen": a["id"] in wx_service._seen_alert_ids}
            for a in wx_service._active_alerts
        ]
        using_coords = wx_service._lat is not None and wx_service._lon is not None
        return {
            "enabled": wx_service.enabled,
            "nws_area": wx_service._area,
            "poll_source": f"point:{wx_service._lat},{wx_service._lon}" if using_coords else f"area:{wx_service._area}",
            "last_poll": wx_service._last_poll.isoformat() if wx_service._last_poll else None,
            "alerts": alerts,
        }

    @app.get("/api/weather/map_alerts")
    async def get_weather_map_alerts():
        """Alerts for the map's weather layer, from up to three sources, each
        tagged so the map can colour them apart:
          nws_api    — api.weather.gov, the hub's state + neighbours (internet)
          goes_emwin — EMWIN text from a local GOES receiver (no internet)
          aprs       — NWS bulletins heard over APRS (APRS-IS or RF)
        goes_receiver.alerts_source picks internet vs GOES: auto (internet
        while its last poll is fresh, else GOES), internet, goes, or both.
        Zone-based alerts list `ugcs`; their shapes are in `zones`, sent once
        per zone instead of once per alert."""
        from ech.core import aprs_wx
        if not wx_service:
            return {"enabled": False, "alerts": [], "zones": {}}
        prefixes = wx_service.map_area_states()
        internet_ok = wx_service.map_alerts_fresh()
        mode = goes_service.alerts_source if (goes_service and goes_service.enabled) else "internet"
        use_api = mode in ("internet", "both") or (mode == "auto" and internet_ok)
        use_goes = bool(goes_service and goes_service.enabled) and (
            mode in ("goes", "both") or (mode == "auto" and not internet_ok))
        alerts: list[dict] = []
        if use_api:
            alerts.extend(wx_service._map_alerts)
        if use_goes:
            for a in goes_service.emwin_alerts():
                if prefixes and not any(u[:2] in prefixes for u in a["ugcs"]):
                    continue
                alerts.append({
                    "id": "goes:" + a["key"], "event": a["event"], "severity": a["severity"],
                    "headline": a["headline"], "area": ", ".join(a["ugcs"][:12]),
                    "sender": a["office"], "expires": a["expires"] or "",
                    "geometry": a["geometry"], "ugcs": a["ugcs"], "source": "goes_emwin",
                })
        for b in aprs_wx.store.active():
            if prefixes and not any(u[:2] in prefixes for u in b["ugcs"]):
                continue
            alerts.append({
                "id": b["id"], "event": b["event"], "severity": b["severity"],
                "headline": f'{b["event"]} ({b["kind"]}) from {b["from"]}',
                "area": ", ".join(b["ugcs"][:12]), "sender": b["office"],
                "expires": b["expires"] or "", "geometry": None, "ugcs": b["ugcs"],
                "source": "aprs", "via": b.get("via", ""),
            })
        alerts = [a for a in alerts if wx_service.near_hub(a.get("geometry"), a.get("ugcs"))]
        zones: dict[str, dict] = {}
        missing = 0
        for a in alerts:
            if a.get("geometry"):
                continue
            for u in a.get("ugcs") or []:
                if u in zones:
                    continue
                g = wx_service.zones.get(u)
                if g:
                    zones[u] = g
                else:
                    missing += 1
        return {
            "enabled": True,
            "areas": sorted(prefixes),
            "alerts": alerts,
            "zones": zones,
            "zones_missing": missing,
            "sources": {
                "nws_api": {"used": use_api, "fresh": internet_ok,
                            "error": wx_service._map_last_error},
                "goes_emwin": {"used": use_goes, "mode": mode},
                "aprs": {"used": True, "received": aprs_wx.store.received},
            },
        }

    # ── APRS page (O133) ──────────────────────────────────────────────────
    # Reads come from the in-memory APRS hub fed by every APRS adapter.
    # Transmitting endpoints (objects, messages, beacon now) are POST/DELETE,
    # so viewer accounts are blocked by auth_middleware; changing beacon
    # settings is admin-only.

    @app.get("/api/aprs/summary")
    async def aprs_summary():
        from ech.core.aprs_hub import hub
        from ech.core import aprs_wx
        return {
            "adapters": hub.tx_adapters(),
            "counts": {"packets": len(hub.packets), "objects": len(hub.objects),
                       "own_objects": len(hub.own_objects), "weather": len(hub.weather),
                       "objects_alive": sum(1 for o in hub.objects.values() if o.get("alive")),
                       "objects_killed": sum(1 for o in hub.objects.values() if not o.get("alive")),
                       "messages_pending": sum(1 for m in hub.outgoing.values() if m.get("state") == "pending"),
                       "messages_unacked": sum(1 for m in hub.outgoing.values() if m.get("state") in ("no_ack", "rejected")),
                       "bulletins": len(hub.bulletins) + len(aprs_wx.store.active())},
        }

    @app.get("/api/aprs/packets")
    async def aprs_packets(q: str = "", fmt: str = "", adapter: str = "", limit: int = Query(300, le=2000)):
        from ech.core.aprs_hub import hub
        ql = q.strip().upper()
        out = []
        for p in reversed(hub.packets):
            if fmt and p["format"] != fmt:
                continue
            if adapter and p["adapter"] != adapter:
                continue
            if ql and ql not in p["raw"].upper():
                continue
            out.append(p)
            if len(out) >= limit:
                break
        return {"packets": out}

    @app.get("/api/aprs/objects")
    async def aprs_objects():
        from ech.core.aprs_hub import hub
        return {"objects": sorted(hub.objects.values(), key=lambda o: -o["ts"]),
                "own": sorted(hub.own_objects.values(), key=lambda o: o["name"])}

    @app.post("/api/aprs/objects")
    async def aprs_object_upsert(request: Request):
        from ech.core.aprs_hub import hub
        try:
            obj = await hub.upsert_object(await request.json())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"status": "ok", "object": obj}

    @app.delete("/api/aprs/objects/{name}")
    async def aprs_object_kill(name: str):
        from ech.core.aprs_hub import hub
        if not await hub.kill_object(name):
            raise HTTPException(status_code=404, detail="Not one of our objects")
        return {"status": "ok"}

    @app.get("/api/aprs/weather")
    async def aprs_weather():
        from ech.core.aprs_hub import hub
        return {"stations": hub.weather_view()}

    @app.get("/api/aprs/bulletins")
    async def aprs_bulletins():
        from ech.core.aprs_hub import hub
        from ech.core import aprs_wx
        return {"bulletins": sorted(hub.bulletins.values(), key=lambda b: -b["ts"]),
                "nws": aprs_wx.store.active()}

    @app.get("/api/aprs/nws_shape")
    async def aprs_nws_shape(id: str = ""):
        """Outline of one APRS NWS bulletin (by its id) for the map's "show on
        map" link — anywhere in the country, not just the hub's area: missing
        zone shapes are fetched from api.weather.gov now (and cached)."""
        from ech.core import aprs_wx
        b = next((x for x in aprs_wx.store.active() if x["id"] == id), None)
        if b is None:
            return {"status": "error", "detail": "bulletin not found (expired?)"}
        if wx_service and wx_service._client:
            try:
                await wx_service.zones.ensure(b["ugcs"], wx_service._client, max_fetch=40)
            except Exception as exc:
                log.debug("aprs_nws_shape: zone fetch failed: %s", exc)
        polys, missing = [], []
        for u in b["ugcs"]:
            g = wx_service.zones.get(u) if wx_service else None
            if not g:
                missing.append(u)
            elif g.get("type") == "Polygon":
                polys.append(g["coordinates"])
            elif g.get("type") == "MultiPolygon":
                polys.extend(g["coordinates"])
        return {"status": "ok", "bulletin": b, "missing": missing,
                "geometry": {"type": "MultiPolygon", "coordinates": polys} if polys else None}

    @app.get("/api/aprs/messages")
    async def aprs_messages(limit: int = Query(200, le=1000)):
        from ech.core.aprs_hub import hub
        names = [a["name"] for a in hub.tx_adapters()] or [
            n for n, a in router._adapters.items() if type(a).__name__.startswith("APRS")]
        msgs: list = []
        for n in names:
            msgs.extend(await db.get_messages(limit=limit, adapter=n))
        msgs = [m for m in msgs if (m.get("body") or "").startswith("MSG ")]
        msgs.sort(key=lambda m: m.get("timestamp") or "", reverse=True)
        return {"messages": msgs[:limit],
                "outgoing": sorted(hub.outgoing.values(), key=lambda o: -o["sent_ts"])[:100]}

    @app.post("/api/aprs/messages")
    async def aprs_send_message(request: Request):
        data = await request.json()
        to = str(data.get("to") or "").strip().upper()
        text = str(data.get("text") or "").strip()
        adapter = str(data.get("adapter") or "")
        if not to or not text or adapter not in router._adapters:
            raise HTTPException(status_code=400, detail="adapter, to and text are required")
        if len(text) > 67:
            raise HTTPException(status_code=400, detail="APRS messages are limited to 67 characters")
        results = await router.send(body=text, adapter_names=[adapter], to_id=to)
        return {"status": "ok" if any(results.values()) else "error", "results": results}

    @app.get("/api/aprs/beacon")
    async def aprs_beacon_get():
        from ech.core.aprs_hub import hub
        return {"beacons": hub.beacon_view()}

    @app.post("/api/aprs/beacon/{adapter_name}")
    async def aprs_beacon_set(adapter_name: str, request: Request):
        await _admin_required(request)
        from ech.core.aprs_hub import hub
        try:
            b = await hub.set_beacon(adapter_name, await request.json())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"status": "ok", "beacon": b}

    @app.post("/api/aprs/beacon/{adapter_name}/now")
    async def aprs_beacon_now(adapter_name: str):
        a = router._adapters.get(adapter_name)
        if not a or not hasattr(a, "send_beacon"):
            raise HTTPException(status_code=404, detail="No APRS adapter by that name")
        return await a.send_beacon()

    # ── GOES local receiver ───────────────────────────────────────────────

    @app.get("/api/goes/status")
    async def get_goes_status():
        if not goes_service:
            return {"enabled": False, "use_local_imagery": False}
        return goes_service.status()

    @app.get("/api/goes/image.png")
    async def get_goes_image():
        import os
        from fastapi.responses import FileResponse
        if not goes_service or not goes_service.image_info or not os.path.exists(goes_service.image_path):
            raise HTTPException(status_code=404, detail="No local GOES image yet")
        return FileResponse(goes_service.image_path, media_type="image/png",
                            headers={"Cache-Control": "no-cache"})

    @app.post("/api/weather/poll")
    async def trigger_weather_poll():
        """Trigger an immediate NWS alert poll."""
        if not wx_service:
            return {"status": "error", "detail": "Weather service not configured"}
        await wx_service.trigger_poll()
        return {
            "status": "ok",
            "active_alerts": len(wx_service._active_alerts),
            "last_poll": wx_service._last_poll.isoformat() if wx_service._last_poll else None,
        }

    # ── Mesh bot config + test ───────────────────────────────────────────────

    @app.get("/api/bot/config")
    async def get_bot_config():
        wx_bot = getattr(router, "_weather_bot", None)
        if not wx_bot:
            return {"enabled": False}
        cfg = wx_bot._config.get("mesh_bot", {})
        # Collect channel names from all connected MeshCore/Meshtastic adapters
        known_ch: list[str] = []
        for a in router._adapters.values():
            ch_dict = getattr(a, "_channels", {})
            if isinstance(ch_dict, dict):
                for idx, name in sorted(ch_dict.items()):
                    entry = f"ch{idx}" + (f":{name}" if name else "")
                    if entry not in known_ch:
                        known_ch.append(entry)
        return {
            "enabled":               wx_bot.enabled,
            "channels":              wx_bot._channels,
            "known_channels":        known_ch,
            "adapters":              wx_bot._adapter_filter,
            "reply_dm":              wx_bot._reply_dm,
            "per_user_cooldown_sec": wx_bot._user_cooldown,
            "global_cooldown_sec":   wx_bot._global_cooldown,
            "max_reply_len":         wx_bot._max_len,
            "dump1090_path":         wx_bot._dump1090,
            "overhead_radius_nm":    wx_bot._radius_nm,
            "ships_radius_nm":       float(cfg.get("ships_radius_nm", 50)),
            "tle_targets":           wx_bot._tle_targets,
            "solar_cache_sec":       wx_bot._solar_cache_sec,
            "lat":                   wx_bot._lat,
            "lon":                   wx_bot._lon,
            "aprs_fi_key":           cfg.get("aprs_fi_key", ""),
            "tide_station":          wx_bot._tide_station,
            "ndbc_station":          wx_bot._ndbc_station,
            "ndbc_lat":              wx_bot._ndbc_lat,
            "ndbc_lon":              wx_bot._ndbc_lon,
            # A list internally (several names may address the bot); the form edits it comma-separated
            "mention_name":          ", ".join(wx_bot._mention_name),
            "respond_all_channels":  ", ".join(wx_bot._respond_all_channels),
        }

    def _split_names(v) -> list[str]:
        """Comma-separated string (or list) -> clean list of names."""
        items = v if isinstance(v, list) else str(v or "").split(",")
        return [str(x).strip() for x in items if str(x).strip()]

    @app.post("/api/bot/config")
    async def update_bot_config(request: Request):
        import yaml
        from pathlib import Path
        data = await request.json()
        wx_bot = getattr(router, "_weather_bot", None)
        if not wx_bot:
            return {"status": "error", "detail": "Bot not running"}
        # Apply in-memory immediately
        if "enabled" in data:               wx_bot.enabled               = bool(data["enabled"])
        if "channels" in data:              wx_bot._channels             = [c.lower() for c in data["channels"]]
        if "adapters" in data:              wx_bot._adapter_filter       = data["adapters"]
        if "reply_dm" in data:              wx_bot._reply_dm             = bool(data["reply_dm"])
        if "per_user_cooldown_sec" in data: wx_bot._user_cooldown        = int(data["per_user_cooldown_sec"])
        if "global_cooldown_sec" in data:   wx_bot._global_cooldown      = int(data["global_cooldown_sec"])
        if "max_reply_len" in data:         wx_bot._max_len              = int(data["max_reply_len"])
        if "dump1090_path" in data:         wx_bot._dump1090             = data["dump1090_path"]
        if "overhead_radius_nm" in data:    wx_bot._radius_nm            = float(data["overhead_radius_nm"])
        if "solar_cache_sec" in data:       wx_bot._solar_cache_sec      = int(data["solar_cache_sec"])
        if "lat" in data:                   wx_bot._lat                  = float(data["lat"]) if data["lat"] not in (None, "") else None
        if "lon" in data:                   wx_bot._lon                  = float(data["lon"]) if data["lon"] not in (None, "") else None
        if "tle_targets" in data:           wx_bot._tle_targets          = [t.upper() for t in data["tle_targets"]]
        if "aprs_fi_key" in data:
            wx_bot._config.setdefault("mesh_bot", {})["aprs_fi_key"] = data["aprs_fi_key"]
        if "ships_radius_nm" in data:
            wx_bot._config.setdefault("mesh_bot", {})["ships_radius_nm"] = float(data["ships_radius_nm"])
        if "mention_name" in data:          wx_bot._mention_name         = _split_names(data["mention_name"])
        if "respond_all_channels" in data:  wx_bot._respond_all_channels = [c.lower() for c in _split_names(data["respond_all_channels"])]
        if "tide_station" in data:          wx_bot._tide_station         = str(data["tide_station"]).strip()
        if "ndbc_station" in data:          wx_bot._ndbc_station         = str(data["ndbc_station"]).strip()
        if "ndbc_lat" in data:              wx_bot._ndbc_lat             = float(data["ndbc_lat"]) if data["ndbc_lat"] not in (None, "") else None
        if "ndbc_lon" in data:              wx_bot._ndbc_lon             = float(data["ndbc_lon"]) if data["ndbc_lon"] not in (None, "") else None
        # Persist to config.yaml so settings survive restart
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            bot_cfg = cfg.setdefault("mesh_bot", {})
            if "enabled" in data:               bot_cfg["enabled"]               = bool(data["enabled"])
            if "channels" in data:              bot_cfg["channels"]              = [c.lower() for c in data["channels"]]
            if "adapters" in data:              bot_cfg["adapters"]              = data["adapters"]
            if "reply_dm" in data:              bot_cfg["reply_dm"]              = bool(data["reply_dm"])
            if "per_user_cooldown_sec" in data: bot_cfg["per_user_cooldown_sec"] = int(data["per_user_cooldown_sec"])
            if "global_cooldown_sec" in data:   bot_cfg["global_cooldown_sec"]   = int(data["global_cooldown_sec"])
            if "max_reply_len" in data:         bot_cfg["max_reply_len"]         = int(data["max_reply_len"])
            if "dump1090_path" in data:         bot_cfg["dump1090_path"]         = data["dump1090_path"]
            if "overhead_radius_nm" in data:    bot_cfg["overhead_radius_nm"]    = float(data["overhead_radius_nm"])
            if "solar_cache_sec" in data:       bot_cfg["solar_cache_sec"]       = int(data["solar_cache_sec"])
            if "lat" in data:                   bot_cfg["lat"]                   = float(data["lat"]) if data["lat"] not in (None, "") else None
            if "lon" in data:                   bot_cfg["lon"]                   = float(data["lon"]) if data["lon"] not in (None, "") else None
            if "tle_targets" in data:           bot_cfg["tle_targets"]           = [t.upper() for t in data["tle_targets"]]
            if "aprs_fi_key" in data:           bot_cfg["aprs_fi_key"]           = data["aprs_fi_key"]
            if "ships_radius_nm" in data:       bot_cfg["ships_radius_nm"]       = float(data["ships_radius_nm"])
            if "tide_station" in data:          bot_cfg["tide_station"]          = str(data["tide_station"]).strip()
            if "ndbc_station" in data:          bot_cfg["ndbc_station"]          = str(data["ndbc_station"]).strip()
            if "ndbc_lat" in data:              bot_cfg["ndbc_lat"]              = float(data["ndbc_lat"]) if data["ndbc_lat"] not in (None, "") else None
            if "ndbc_lon" in data:              bot_cfg["ndbc_lon"]              = float(data["ndbc_lon"]) if data["ndbc_lon"] not in (None, "") else None
            if "mention_name" in data:
                _mn = _split_names(data["mention_name"])
                bot_cfg["mention_name"] = _mn[0] if len(_mn) == 1 else _mn
            if "respond_all_channels" in data:  bot_cfg["respond_all_channels"]  = _split_names(data["respond_all_channels"])
            atomic_write_yaml(config_path, cfg)
            return {"status": "ok"}
        except PermissionError as exc:
            return {"status": "ok", "warning": f"Saved in-memory only — config write denied: {exc}. Run: sudo chown $(whoami) {config_path}"}
        except Exception as exc:
            return {"status": "ok", "warning": f"Saved in-memory only — config write failed: {exc}"}

    @app.post("/api/bot/test")
    async def test_bot_command(request: Request):
        data      = await request.json()
        command   = (data.get("command") or "").strip()
        if not command:
            return {"error": "command required"}
        wx_bot = getattr(router, "_weather_bot", None)
        if not wx_bot:
            return {"error": "Bot not running"}
        if not wx_bot._client:
            return {"error": "Bot HTTP client not started — is bot enabled?"}
        # Parse command + args the same way the bot does
        import re as _re
        from ech.core.models import NormalizedMessage
        fake = NormalizedMessage(source_adapter="test", source_channel="DM", from_id="test-console", body=command)

        # An active guided session (strip/skywarn/mud) claims the next input as
        # a session reply, same priority order mesh_bot.handle() uses for real
        # traffic — otherwise a session's next prompt gets typed back in here
        # as if it were a brand-new, unrecognized command. These dispatchers
        # reply via _send(), which safely no-ops the actual radio send (no
        # adapter is named "test") but still updates _last_reply, so read the
        # response back from there instead of a return value.
        if fake.from_id in wx_bot._strip_sessions:
            await wx_bot._dispatch_strip(fake)
            return {"command": command, "response": wx_bot._last_reply.get(fake.from_id, "")}
        if fake.from_id in wx_bot._skywarn_sessions:
            await wx_bot._dispatch_skywarn(fake)
            return {"command": command, "response": wx_bot._last_reply.get(fake.from_id, "")}
        if fake.from_id in wx_bot._mud_sessions:
            await wx_bot._dispatch_mud(fake)
            return {"command": command, "response": wx_bot._last_reply.get(fake.from_id, "")}

        m = _re.match(r'^(\S+)\s*(.*)', command, _re.IGNORECASE)
        if not m:
            return {"error": "Could not parse command"}
        cmd  = m.group(1).lower().rstrip("?")
        args = m.group(2).strip()
        try:
            # Dispatch directly without cooldown / routing
            if cmd == "ping":
                result = wx_bot._cmd_ping(fake)
            elif cmd in ("weather", "wx"):   result = await wx_bot._cmd_weather(args)
            elif cmd == "overhead":          result = await wx_bot._cmd_overhead()
            elif cmd in ("satpass", "sat"):  result = await wx_bot._cmd_satpass(args)
            elif cmd in ("solar", "space"):  result = await wx_bot._cmd_solar()
            elif cmd == "ships":             result = await wx_bot._cmd_ships()
            elif cmd in ("news", "headlines", "localnews"):
                result = await wx_bot._cmd_news("local" if cmd == "localnews" or args.lower().startswith("local") else "world")
            elif cmd in ("markets", "futures"): result = await wx_bot._cmd_markets()
            elif cmd in ("sentiment", "kalshi"): result = await wx_bot._cmd_sentiment()
            elif cmd == "fcc":               result = await wx_bot._cmd_fcc(args)
            elif cmd == "trivia":            result = await wx_bot._cmd_trivia(fake)
            elif cmd == "skywarn":           result = await wx_bot._cmd_skywarn(fake)
            elif cmd == "strip":             result = await wx_bot._cmd_strip(fake)
            elif cmd in ("repeat", "again"):
                last = wx_bot._last_reply.get(fake.from_id, "")
                result = last if last else "Nothing to repeat yet."
            elif cmd == "dad":               result = await wx_bot._cmd_dad()
            elif cmd == "alerts":            result = await wx_bot._cmd_alerts()
            elif cmd == "metar":             result = await wx_bot._cmd_metar(args)
            elif cmd == "sun":               result = await wx_bot._cmd_sun()
            elif cmd == "nodes":             result = await wx_bot._cmd_nodes(args)
            elif cmd == "aprs":              result = await wx_bot._cmd_aprs(args)
            elif cmd == "anomalies":         result = await wx_bot._cmd_anomalies()
            elif cmd in ("tide", "tides"):   result = await wx_bot._cmd_tide()
            elif cmd == "grid":              result = wx_bot._cmd_grid(args)
            elif cmd == "id":                result = wx_bot._cmd_id()
            elif cmd == "moon":              result = wx_bot._cmd_moon()
            elif cmd == "dxcc":              result = await wx_bot._cmd_dxcc(args)
            elif cmd == "contest":           result = await wx_bot._cmd_contest()
            elif cmd in ("smoke", "aqi"):    result = await wx_bot._cmd_smoke()
            elif cmd in ("marine", "boating", "buoy", "kayak"): result = await wx_bot._cmd_marine(args)
            elif cmd in ("fish", "fishing", "solunar"):         result = await wx_bot._cmd_fish(args)
            elif cmd == "water":                                result = await wx_bot._cmd_water_list()
            elif cmd == "help":              result = wx_bot._cmd_help()
            else:                            result = f"unknown command: {cmd}"
        except Exception as exc:
            result = f"error: {type(exc).__name__}: {exc}"
        return {"command": command, "response": result}

    # ── Bot activity ──────────────────────────────────────────────────────────

    @app.get("/api/bot/activity")
    async def get_bot_activity(limit: int = 200, command: str | None = None):
        rows = await db.get_bot_activity(limit=limit, command=command)
        return {"activity": rows}

    @app.get("/api/bot/stats")
    async def get_bot_stats():
        return await db.get_bot_stats()

    # ── Config file read / write ──────────────────────────────────────────────

    @app.get("/api/config")
    async def get_config_file():
        """Return the parsed config.yaml as JSON (secrets like passwords redacted)."""
        import copy
        import yaml
        path = app.state.config_path
        if not path:
            return {"error": "config_path not set"}
        try:
            with open(path) as f:
                cfg = yaml.safe_load(f) or {}
        except FileNotFoundError:
            return {"error": f"config file not found: {path}"}
        # Redact sensitive fields before sending to browser
        safe = copy.deepcopy(cfg)
        for adapter in safe.get("adapters", []):
            for key in ("password", "secret", "private_key", "token"):
                if key in adapter:
                    adapter[key] = "••••••••"
        return {"config": safe, "path": path}

    @app.post("/api/config/section")
    async def save_config_section(request: Request):
        """Merge a partial config dict into the live config.yaml and reload affected services."""
        import yaml
        data    = await request.json()
        section = data.get("section")   # top-level key e.g. "mesh_bot", "server", "gps"
        values  = data.get("values", {})
        if not section or not isinstance(values, dict):
            return {"status": "error", "detail": "section and values required"}
        path = app.state.config_path
        if not path:
            return {"status": "error", "detail": "config_path not set on server"}
        try:
            with open(path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
        except FileNotFoundError:
            cfg = {}
        cfg[section] = {**(cfg.get(section) or {}), **values}
        atomic_write_yaml(path, cfg)
        return {"status": "ok", "saved": path}

    # ── Retention / purge settings ────────────────────────────────────────

    @app.get("/api/retention")
    async def get_retention():
        ret = dict(router._msg_retention)
        # Also read node_ttl from the first meshcore adapter
        node_ttl = 0
        for adp in router._adapters.values():
            if hasattr(adp, "_node_ttl_sec"):
                node_ttl = int(adp._node_ttl_sec / 3600) if adp._node_ttl_sec else 0
                break
        return {"retention": ret, "node_ttl_hours": node_ttl, "archive_days": router._archive_days}

    @app.post("/api/retention")
    async def save_retention(request: Request):
        import yaml
        data = await request.json()
        # Validate
        new_ret: dict[str, int] = {}
        for k, v in data.get("retention", {}).items():
            hours = int(v)
            if hours > 0:
                new_ret[k] = hours
        node_ttl = int(data.get("node_ttl_hours", 0))
        archive_days = int(data.get("archive_days", router._archive_days)) or 30

        # Apply live
        router._msg_retention = new_ret
        router._archive_days = archive_days

        # Update node TTL on all meshcore adapters (takes effect on next expiry cycle)
        for adp in router._adapters.values():
            if hasattr(adp, "_node_ttl_sec"):
                adp._node_ttl_sec = float(node_ttl * 3600) if node_ttl > 0 else 0.0

        # Persist to config.yaml
        path = app.state.config_path
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    cfg = yaml.safe_load(f) or {}
                ret_section = {"enabled": True, "archive_days": archive_days, **{k: v for k, v in new_ret.items()}}
                cfg["retention"] = ret_section
                # Save node_ttl_hours into each meshcore adapter config
                for adp_cfg in cfg.get("adapters", []):
                    if str(adp_cfg.get("type", "")).lower() in ("meshcore", "meshcore_adapter"):
                        adp_cfg["node_ttl_hours"] = node_ttl
                atomic_write_yaml(path, cfg)
            except PermissionError:
                return {"status": "ok", "warning": "settings applied but could not write config.yaml"}
        return {"status": "ok"}

    @app.post("/api/retention/purge")
    async def run_purge_now():
        """Immediately run a message purge using the current retention settings."""
        if not router._msg_retention:
            return {"status": "ok", "deleted": 0, "note": "no retention rules configured"}
        deleted = await db.purge_old_messages(router._msg_retention)
        await db.purge_old_archive(router._archive_days)
        return {"status": "ok", "deleted": deleted}

    @app.get("/api/retention/archive")
    async def list_retention_archive():
        """Dated archive files (purged-but-restorable messages), newest first."""
        return {"dates": await db.list_archive_dates()}

    @app.post("/api/retention/restore")
    async def restore_retention_archive(request: Request):
        """Restore every archived message for a given date (YYYY-MM-DD) back into
        the live messages table."""
        data = await request.json()
        date = str(data.get("date", ""))
        if not date:
            return {"status": "error", "error": "date is required"}
        restored = await db.restore_archived_messages(date)
        return {"status": "ok", "restored": restored}

    # ── Simulation management ─────────────────────────────────────────────

    @app.get("/api/simulation/nodes")
    async def get_sim_nodes():
        return {"nodes": await db.get_sim_nodes()}

    @app.post("/api/simulation/nodes")
    async def upsert_sim_node(request: Request):
        data = await request.json()
        await db.upsert_sim_node(data)
        return {"status": "ok"}

    @app.delete("/api/simulation/nodes/{node_id}")
    async def delete_sim_node(node_id: str):
        await db.delete_sim_node(node_id)
        return {"status": "ok"}

    @app.get("/api/simulation/messages")
    async def get_sim_messages():
        return {"messages": await db.get_sim_messages()}

    @app.post("/api/simulation/messages")
    async def upsert_sim_message(request: Request):
        data = await request.json()
        await db.upsert_sim_message(data)
        return {"status": "ok"}

    @app.delete("/api/simulation/messages/{msg_id}")
    async def delete_sim_message(msg_id: str):
        await db.delete_sim_message(msg_id)
        return {"status": "ok"}

    # ── Log viewer ────────────────────────────────────────────────────────

    @app.get("/api/logs")
    async def get_logs(limit: int = 500, level: str | None = None):
        limit = min(max(limit, 1), 2000)
        return {"logs": await db.get_log_entries(limit=limit, level=level)}

    @app.get("/logs", response_class=HTMLResponse)
    async def logs_page():
        tpl = UI_DIR / "templates" / "logs.html"
        return HTMLResponse(content=_render_template("logs.html") if tpl.exists() else "<h1>Logs</h1>",
                            headers=_NO_CACHE)

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(request: Request):
        await _admin_required(request)
        tpl = UI_DIR / "templates" / "settings.html"
        return HTMLResponse(content=_render_template("settings.html") if tpl.exists() else "<h1>Settings</h1>",
                            headers=_NO_CACHE)

    @app.get("/simulation", response_class=HTMLResponse)
    async def simulation_page():
        tpl = UI_DIR / "templates" / "simulation.html"
        return HTMLResponse(content=_render_template("simulation.html") if tpl.exists() else "<h1>Simulation</h1>",
                            headers=_NO_CACHE)

    @app.get("/map", response_class=HTMLResponse)
    async def map_page():
        tpl = UI_DIR / "templates" / "map.html"
        return HTMLResponse(content=_render_template("map.html") if tpl.exists() else "<h1>Map</h1>",
                            headers=_NO_CACHE)

    # ── System stats ─────────────────────────────────────────────────────

    @app.get("/api/system/services")
    async def system_services():
        """
        Check status of all ECH-related system services via systemctl.
        All service checks run concurrently so the endpoint responds in ~1s
        regardless of how many services are checked.
        """
        import asyncio as _aio
        import os as _os
        _systemctl = "/bin/systemctl" if _os.path.exists("/bin/systemctl") else "/usr/bin/systemctl"

        services = [
            {"name": "ech",         "label": "ECH",           "port": "8765"},
            {"name": "pat",         "label": "Pat (Winlink)",  "port": "8080"},
            {"name": "asterisk",    "label": "Asterisk PBX",   "port": "5060"},
            {"name": "mosquitto",   "label": "MQTT Broker",    "port": "1883"},
            {"name": "prometheus",  "label": "Prometheus",     "port": "9090"},
            {"name": "avahi-daemon","label": "mDNS (avahi)",   "port": "mdns"},
        ]

        systemctl_present = _os.path.exists(_systemctl)

        async def _check_one(svc: dict) -> dict:
            name = svc["name"]
            if not systemctl_present:
                return {**svc, "active": "unknown", "enabled": "unknown", "ok": None,
                        "note": "systemctl not available on this host"}
            try:
                async def _run(arg):
                    p = await _aio.create_subprocess_exec(
                        _systemctl, arg, name,
                        stdout=_aio.subprocess.PIPE,
                        stderr=_aio.subprocess.PIPE,
                    )
                    stdout, _ = await _aio.wait_for(p.communicate(), timeout=5.0)
                    return stdout.decode().strip() or "unknown"

                active, enabled = await _aio.gather(_run("is-active"), _run("is-enabled"))
                return {**svc, "active": active, "enabled": enabled, "ok": active == "active"}
            except Exception as exc:
                return {**svc, "active": "error", "enabled": "unknown", "ok": False,
                        "error": str(exc)}

        results = await _aio.gather(*[_check_one(s) for s in services])
        return {"services": list(results)}

    @app.post("/api/system/services/{service}/restart")
    async def restart_service(service: str, request: Request):
        """Restart a named systemd service (admin only)."""
        import asyncio as _aio
        from ech.core.audit import record as _audit_record
        acting = await auth.require_session(request) if auth else None
        acting_name = (acting or {}).get("username", "?")
        # Whitelist to prevent arbitrary command injection
        allowed = {"ech", "pat", "asterisk", "mosquitto", "prometheus", "avahi-daemon"}
        if service not in allowed:
            from fastapi import HTTPException
            raise HTTPException(status_code=400, detail=f"Service '{service}' not in allowed list")
        try:
            if service == "ech":
                # Self-restart hazard (same one self_update.py's module
                # docstring documents at length): this request is being
                # handled BY the "ech" process that "systemctl restart ech"
                # is about to SIGTERM. Awaiting p.communicate() here used to
                # block on that exact process exiting — so the response
                # (including this audit entry) never got sent at all, and
                # the browser saw its fetch() connection just die mid-flight
                # (surfaced in the UI as a confusing "unexpected end of
                # file"/JSON-parse error, not any real config corruption —
                # a real incident, 2026-10-09). Fire-and-forget detached,
                # exactly like self_update.py's own restart call, so this
                # handler can actually finish and respond first.
                await _audit_record(db, request, acting_name, "admin", "service_restart",
                                     detail="service=ech (self-restart, detached)", success=True)
                try:
                    with open("/tmp/ech_manual_restart.log", "ab") as logf:
                        await _aio.create_subprocess_exec(
                            "sudo", "-n", "systemctl", "restart", "ech",
                            stdout=logf, stderr=logf, start_new_session=True,
                        )
                except OSError:
                    # Can't open the log file (e.g. this exact code path
                    # running somewhere /tmp isn't writable) — the restart
                    # itself must not be skipped over a diagnostic log.
                    await _aio.create_subprocess_exec(
                        "sudo", "-n", "systemctl", "restart", "ech",
                        stdout=_aio.subprocess.DEVNULL, stderr=_aio.subprocess.DEVNULL,
                        start_new_session=True,
                    )
                return {"status": "ok", "service": service,
                        "note": "Restart issued in the background — this connection will drop now"}

            p = await _aio.create_subprocess_exec(
                "sudo", "systemctl", "restart", service,
                stdout=_aio.subprocess.PIPE,
                stderr=_aio.subprocess.PIPE,
            )
            stdout, stderr = await _aio.wait_for(p.communicate(), timeout=15.0)
            ok = p.returncode == 0
            await _audit_record(db, request, acting_name, "admin", "service_restart",
                                 detail=f"service={service}", success=ok)
            return {
                "status": "ok" if ok else "error",
                "service": service,
                "stdout": stdout.decode(),
                "stderr": stderr.decode(),
            }
        except Exception as exc:
            await _audit_record(db, request, acting_name, "admin", "service_restart",
                                 detail=f"service={service} error={exc}", success=False)
            return {"status": "error", "detail": str(exc)}

    @app.post("/api/system/reboot")
    async def reboot_system(request: Request):
        """Reboot the whole host (admin only). Requires the ech-services sudoers
        entry to include 'systemctl reboot' — see scripts/install.sh."""
        import asyncio as _aio
        from ech.core.audit import record as _audit_record
        acting = await auth.require_session(request) if auth else None
        acting_name = (acting or {}).get("username", "?")
        try:
            p = await _aio.create_subprocess_exec(
                "sudo", "systemctl", "reboot",
                stdout=_aio.subprocess.PIPE,
                stderr=_aio.subprocess.PIPE,
            )
            # Don't wait for completion — a successful reboot never returns,
            # and the host will drop this connection out from under us anyway.
            # A quick wait_for just catches the immediate sudo-permission-denied
            # case so the UI can report it instead of hanging on a dead process.
            try:
                stdout, stderr = await _aio.wait_for(p.communicate(), timeout=3.0)
                if p.returncode not in (None, 0):
                    await _audit_record(db, request, acting_name, "admin", "system_reboot", success=False)
                    return {"status": "error", "detail": stderr.decode() or stdout.decode()}
            except _aio.TimeoutError:
                pass
            await _audit_record(db, request, acting_name, "admin", "system_reboot", success=True)
            return {"status": "ok"}
        except Exception as exc:
            await _audit_record(db, request, acting_name, "admin", "system_reboot",
                                 detail=str(exc), success=False)
            return {"status": "error", "detail": str(exc)}

    @app.post("/api/system/update")
    async def update_packages():
        """Kick off `apt-get update && apt-get upgrade -y` in the background
        (admin only). Requires the ech-services sudoers entry to include those
        two commands — see scripts/install.sh."""
        import asyncio as _aio
        if _update_state["running"]:
            return {"status": "error", "detail": "Update already running"}

        _update_state.update(running=True, started_at=time.time(),
                              finished_at=None, exit_code=None, log=[])

        async def _run_step(*argv: str) -> int:
            p = await _aio.create_subprocess_exec(
                "sudo", *argv,
                stdout=_aio.subprocess.PIPE,
                stderr=_aio.subprocess.STDOUT,
            )
            async for line in p.stdout:
                _update_state["log"].append(line.decode(errors="replace").rstrip())
                if len(_update_state["log"]) > _UPDATE_LOG_MAX_LINES:
                    _update_state["log"] = _update_state["log"][-_UPDATE_LOG_MAX_LINES:]
            await p.wait()
            return p.returncode

        async def _run():
            try:
                # Two separate exec calls (no shell) so the sudoers rule can
                # whitelist each exact argv rather than a quoted shell string.
                rc = await _run_step("/usr/bin/apt-get", "-y", "update")
                if rc == 0:
                    rc = await _run_step("/usr/bin/apt-get", "-y", "upgrade")
                else:
                    _update_state["log"].append("[ech] apt-get update failed — skipping upgrade")
                _update_state["exit_code"] = rc
            except Exception as exc:
                _update_state["log"].append(f"[ech] update failed to start: {exc}")
                _update_state["exit_code"] = -1
            finally:
                _update_state["running"] = False
                _update_state["finished_at"] = time.time()

        _aio.ensure_future(_run())
        return {"status": "ok"}

    @app.get("/api/system/update/status")
    async def update_status():
        return {
            "running": _update_state["running"],
            "started_at": _update_state["started_at"],
            "finished_at": _update_state["finished_at"],
            "exit_code": _update_state["exit_code"],
            "log_tail": "\n".join(_update_state["log"][-100:]),
        }

    @app.get("/api/system/selfupdate/check")
    async def selfupdate_check(branch: str = "main"):
        """Latest commit on GitHub, for a 'check for updates' button — does
        not download or install anything (see ech/core/self_update.py)."""
        from ech.core import self_update
        try:
            commit = await self_update.check_latest_commit(branch)
            return {"status": "ok", "branch": branch, **commit}
        except Exception as exc:
            return {"status": "error", "detail": str(exc)}

    @app.get("/api/system/update-available")
    async def update_available(refresh: bool = False):
        """Cheap, cached "is GitHub ahead of this install?" for the nav
        notification icon. Admin-only like the rest of /api/system/."""
        from ech.core import self_update
        return await self_update.update_available(ECH_VERSION, force=refresh)

    @app.get("/api/system/backup-status")
    async def get_backup_status(refresh: bool = False):
        """Nightly backup health (drive mounted, last run OK and recent) for
        the nav warning icon. Admin-only like the rest of /api/system/."""
        from ech.core import backup_status
        return await backup_status.backup_status(force=refresh)

    @app.post("/api/system/selfupdate")
    async def selfupdate_start(request: Request):
        """Update ECH's own code from GitHub and restart — runs entirely on
        this server (O103). See ech/core/self_update.py's module docstring
        for the self-restart handling and why this reuses install.sh
        unmodified rather than reinventing deployment."""
        from ech.core import self_update
        data = {}
        try:
            data = await request.json()
        except Exception:
            pass
        branch = str(data.get("branch", "main")).strip() or "main"
        acting = await auth.require_session(request) if auth else None
        from ech.core.audit import record as _audit_record
        await _audit_record(db, request, (acting or {}).get("username", "?"), "admin",
                             "self_update_triggered", detail=f"branch={branch}")
        return await self_update.start_update(branch)

    @app.get("/api/system/selfupdate/status")
    async def selfupdate_status():
        from ech.core import self_update
        return self_update.status()

    @app.get("/api/system/audit-log")
    async def get_audit_log(limit: int = 200, username: str | None = None, action: str | None = None):
        """SEC-14/SEC-15: tamper-evident audit trail for auth events and
        admin/service actions. Admin-only (covered by the generic
        '/api/system/' ADMIN_PREFIXES entry — no separate check needed)."""
        entries = await db.get_audit_log(limit=min(limit, 1000), username=username, action=action)
        return {"entries": entries}

    @app.get("/api/system/audit-log/verify")
    async def verify_audit_log():
        """Recompute the hash chain and report the first break found, if
        any — the actual tamper-detection check, not just that entries
        exist. See Database.verify_audit_chain()."""
        return await db.verify_audit_chain()

    @app.get("/api/system/adapter-types")
    async def list_adapter_types():
        """Known adapter 'type' values, read straight from main.py's own
        build_adapter() dispatch tables so this can't drift out of sync
        with what's actually instantiable — used to populate the Settings
        adapter editor's type picker instead of a second hardcoded list."""
        from ech.main import MOCK_ADAPTER_TYPES, REAL_ADAPTER_TYPES
        return {"types": sorted(REAL_ADAPTER_TYPES), "mock_types": sorted(MOCK_ADAPTER_TYPES)}

    @app.get("/api/system/adapter-schema/{adapter_type}")
    async def get_adapter_schema(adapter_type: str):
        """Field schema (key/kind/required/default/help/options) for a
        given adapter type, curated from each adapter module's own
        'Config keys:' docstring — see ech/core/adapter_schemas.py. Lets
        the Settings adapter editor pre-fill real defaults and offer a
        real field picker instead of a blind '+ field' text prompt.
        Returns {"fields": []} (not a 404) for any type not yet covered —
        the editor's blind-prompt fallback still works for those."""
        from ech.core.adapter_schemas import get_schema
        schema = get_schema(adapter_type)
        return schema or {"fields": []}

    @app.get("/api/system/serial-ports")
    async def list_serial_ports():
        """List attached serial devices (USB radios, GPS receivers, etc.)
        so Settings' adapter/GPS editors can offer a picker instead of
        requiring the operator to find and type a /dev/ttyUSBn or COMn
        path by hand. Admin-only (covered by the generic '/api/system/'
        ADMIN_PREFIXES entry)."""
        try:
            from serial.tools import list_ports
        except ImportError:
            return {"ports": [], "error": "pyserial not installed"}
        ports = []
        for p in list_ports.comports():
            ports.append({
                "device": p.device,
                "description": p.description or "",
                "hwid": p.hwid or "",
                "manufacturer": p.manufacturer or "",
                "product": p.product or "",
                "serial_number": p.serial_number or "",
                "vid": p.vid, "pid": p.pid,
            })
        return {"ports": ports}

    @app.get("/api/system/gps-config")
    async def get_gps_config():
        """Current gps: block from config.yaml, or enabled:False if absent
        — presence/absence of the key is what actually enables GpsReader in
        main.py (no separate enabled flag there), so this endpoint surfaces
        that as a boolean for the UI rather than making the Settings form
        reverse-engineer it."""
        import yaml
        from pathlib import Path
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
        except Exception as exc:
            return {"error": str(exc)}
        gps_cfg = cfg.get("gps")
        if not gps_cfg:
            return {"enabled": False}
        return {"enabled": True, **gps_cfg}

    @app.post("/api/system/gps-config")
    async def save_gps_config(request: Request):
        """Write (or remove) the gps: block in config.yaml — GUI equivalent
        of hand-editing it, including picking a serial port from
        GET /api/system/serial-ports instead of typing a device path blind.
        Takes effect on next ECH restart, same as adapter config changes."""
        import yaml
        from pathlib import Path
        data = await request.json()
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            if not data.get("enabled", True):
                cfg.pop("gps", None)
            else:
                port = str(data.get("port", "")).strip()
                if not port:
                    return {"status": "error", "detail": "Serial port is required"}
                cfg["gps"] = {
                    "port": port,
                    "baud": int(data.get("baud", 9600)),
                    "time_sync": bool(data.get("time_sync", False)),
                    "update_interval": float(data.get("update_interval", 30)),
                    "min_satellites": int(data.get("min_satellites", 4)),
                }
            atomic_write_yaml(config_path, cfg)
            return {"status": "ok", "note": "Restart ECH to apply"}
        except PermissionError as exc:
            return {"status": "error", "detail": str(exc),
                    "fix_hint": f"sudo chown $(whoami) {config_path}"}
        except Exception as exc:
            return {"status": "error", "detail": str(exc)}

    @app.get("/api/system/db_health")
    async def db_health():
        """Result of the last periodic (daily) SQLite integrity_check, plus
        the live db file path — see Database._health_check_loop()."""
        return {"path": db._path, **db.last_health_check}

    @app.post("/api/system/db_health/check")
    async def db_health_check_now():
        """Run integrity_check immediately rather than waiting for the
        daily loop. PRAGMA integrity_check does a full scan — can take a
        while on a large db, and briefly competes with normal query load."""
        ok, detail = await db.integrity_check()
        return {"path": db._path, **db.last_health_check}

    @app.get("/api/system/stats")
    async def system_stats():
        try:
            import psutil
            cpu   = psutil.cpu_percent(interval=None)
            mem   = psutil.virtual_memory()
            net   = psutil.net_io_counters()
            disk  = psutil.disk_usage("/")
            temps = {}
            try:
                for name, entries in psutil.sensors_temperatures().items():
                    if entries:
                        temps[name] = round(entries[0].current, 1)
            except Exception:
                pass
            return {
                "cpu_pct":        round(cpu, 1),
                "mem_total_mb":   round(mem.total / 1024**2),
                "mem_used_mb":    round(mem.used  / 1024**2),
                "mem_pct":        round(mem.percent, 1),
                "net_bytes_sent": net.bytes_sent,
                "net_bytes_recv": net.bytes_recv,
                "net_pkts_sent":  net.packets_sent,
                "net_pkts_recv":  net.packets_recv,
                "disk_total_gb":  round(disk.total / 1024**3, 1),
                "disk_used_gb":   round(disk.used  / 1024**3, 1),
                "disk_pct":       round(disk.percent, 1),
                "temps":          temps,
            }
        except ImportError:
            return {"error": "psutil not installed"}
        except Exception as exc:
            return {"error": str(exc)}

    # ── MeshCore bridge status ────────────────────────────────────────────

    @app.get("/api/meshcore-bridge")
    async def get_bridge_status():
        if not mc_bridge:
            return {"enabled": False}
        return mc_bridge.status()

    @app.post("/api/meshcore-bridge/enable")
    async def enable_bridge(request: Request):
        import yaml
        from pathlib import Path
        data = await request.json()
        enabled = bool(data.get("enabled", True))
        # Persist to config.yaml
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            bridge_cfg = cfg.get("meshcore_bridge", {})
            bridge_cfg["enabled"] = enabled
            if enabled and "mqtt_host" not in bridge_cfg:
                bridge_cfg.setdefault("mqtt_host", "localhost")
                bridge_cfg.setdefault("mqtt_port", 1883)
                bridge_cfg.setdefault("topic_prefix", "meshcore")
            cfg["meshcore_bridge"] = bridge_cfg
            atomic_write_yaml(config_path, cfg)
        except Exception as exc:
            return {"status": "error", "detail": str(exc)}
        # Update in-memory state
        if mc_bridge:
            mc_bridge.enabled = enabled
        return {"status": "ok", "enabled": enabled, "note": "Restart ECH to fully start the bridge"}

    # ── PSKReporter proxy ────────────────────────────────────────────────────

    @app.get("/api/pskreporter/spots")
    async def pskreporter_spots(callsign: str = "", band: str = "", limit: int = 200,
                                 mode: str = "mine", radius_km: float = 300.0):
        """
        Proxy for PSKReporter JSON API.
        PSKReporter doesn't support CORS so browser can't fetch directly.
        Rate limited to 1 upstream request per 5 minutes (PSKReporter TOS).

        mode="mine" (default, used by the Settings diagnostic tool): who has
        heard MY callsign — falls back to the configured operator callsign so
        a missing callsign parameter never causes an all-band query instead.
        mode="nearby" (used by the map overlay): general band activity with
        no callsign filter, then filtered server-side to senders within
        radius_km of the configured base position — "who's transmitting near
        me" rather than a self-check.
        """
        import time as _time
        global _psk_last_upstream
        if mode == "nearby" and not callsign.strip():
            effective_call = ""
            # An unrestricted query has no callsign filter to narrow it, so without
            # a base position to filter by proximity we'd otherwise return (and burn
            # our one rate-limited upstream call on) an unfiltered global spot dump.
            base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
            base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
            if base_lat is None or base_lon is None:
                return {"spots": [], "error": "Set a base position (Settings → base_lat/base_lon, "
                                               "or your GPS) to use nearby-station mode", "cached": False}
        else:
            effective_call = callsign.strip().upper() or _psk_default_callsign.upper()
        cache_key = f"{effective_call}|{band}|{mode}"
        cached = _psk_cache.get(cache_key)
        if cached:
            age = _time.monotonic() - cached[0]
            if age < _PSK_CACHE_TTL:
                payload = cached[1]
                return {"spots": payload["spots"][:limit], "total": payload["total"],
                        "cached": True, "cache_age_sec": round(age)}

        # Global rate gate: PSKReporter TOS allows 1 upstream request per 5 min per IP.
        # Different cache keys (map=no-callsign vs settings=KN0O|20m) each had their own
        # timers, collectively exceeding the limit.  Now one global timestamp enforces it.
        now_mono = _time.monotonic()
        global_age = now_mono - _psk_last_upstream
        if _psk_last_upstream > 0 and global_age < _PSK_CACHE_TTL:
            # Find any cached payload to return rather than an empty error
            best = max(_psk_cache.values(), key=lambda x: x[0]) if _psk_cache else None
            wait = int(_PSK_CACHE_TTL - global_age)
            if best:
                payload = best[1]
                return {"spots": payload["spots"][:limit], "total": payload["total"],
                        "cached": True, "cache_age_sec": round(now_mono - best[0]),
                        "warning": f"Rate limit: next upstream fetch in {wait}s"}
            return {"spots": [], "error": f"Rate limited — retry in {wait}s", "cached": False}

        try:
            import httpx as _httpx
            import xml.etree.ElementTree as _ET
            # Do NOT include statistics=1 — it changes the XML schema to <activeReceiver>
            # elements and suppresses <receptionReport> entirely, returning 0 spots.
            # Do NOT include lastSequence — it's for incremental polling; on first call
            # with -1 the server may return nothing depending on its sequence state.
            params = {
                "active": "1",
                "flowStartSeconds": "-900",
            }
            if effective_call:
                params["senderCallsign"] = effective_call
            if band:
                params["band"] = band
            async with _httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get(
                    "https://retrieve.pskreporter.info/query",
                    params=params,
                    headers={"User-Agent": identity.user_agent()},
                )
                r.raise_for_status()
                root = _ET.fromstring(r.text)
                spots = []
                for rx in root.findall(".//receptionReport"):
                    grid = rx.get("receiverLocator", "")
                    lat, lon = _grid_to_latlon(grid) if len(grid) >= 4 else (None, None)
                    tx_grid = rx.get("senderLocator", "")
                    tx_lat, tx_lon = _grid_to_latlon(tx_grid) if len(tx_grid) >= 4 else (None, None)
                    spots.append({
                        "senderCallsign": rx.get("senderCallsign", ""),
                        "senderLocator": tx_grid,
                        "receiverCallsign": rx.get("receiverCallsign", ""),
                        "mode": rx.get("mode", ""),
                        "frequency": int(rx.get("frequency", 0)),
                        "band": int(rx.get("frequency", 0)),
                        "sNR": int(rx.get("sNR", 0)),
                        "rxLat": lat,
                        "rxLon": lon,
                        "txLat": tx_lat,
                        "txLon": tx_lon,
                        "receiverLocator": grid,
                        "flowStartSeconds": int(rx.get("flowStartSeconds", 0)),
                    })
                if mode == "nearby":
                    base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
                    base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
                    if base_lat is not None and base_lon is not None:
                        from ech.core.anomaly import _haversine_km
                        # Keep spots where the TRANSMITTING station is nearby — that's
                        # "who's on the air near me", regardless of how far their
                        # signal happened to be heard (skip can carry it thousands of km).
                        spots = [
                            s for s in spots
                            if s["txLat"] is not None and s["txLon"] is not None
                            and _haversine_km(base_lat, base_lon, s["txLat"], s["txLon"]) <= radius_km
                        ]
                payload = {"spots": spots, "total": len(spots)}
                _psk_cache[cache_key] = (_time.monotonic(), payload)
                _psk_last_upstream = _time.monotonic()
                _psk_stats["last_success"] = __import__("datetime").datetime.utcnow().isoformat() + "Z"
                _psk_stats["total_fetches"] = _psk_stats.get("total_fetches", 0) + 1
                return {"spots": spots[:limit], "total": len(spots), "cached": False,
                        "cache_age_sec": 0}
        except Exception as exc:
            _psk_stats["last_failure"] = __import__("datetime").datetime.utcnow().isoformat() + "Z"
            # Produce a concise human-readable message instead of the full httpx exception
            err_str = str(exc)
            if "503" in err_str:
                friendly = "PSKReporter is temporarily unavailable (503). Try again in a few minutes."
            elif "timeout" in err_str.lower() or "connect" in err_str.lower():
                friendly = "PSKReporter request timed out. Check your internet connection."
            else:
                friendly = f"PSKReporter fetch failed: {exc.__class__.__name__}"
            _psk_stats["last_error"] = friendly
            # Serve stale cache rather than an empty error response if we have any data at all
            stale = _psk_cache.get(cache_key)
            if stale:
                age = _time.monotonic() - stale[0]
                payload = stale[1]
                return {"spots": payload["spots"][:limit], "total": payload["total"],
                        "cached": True, "cache_age_sec": round(age),
                        "warning": friendly}
            return {"spots": [], "error": friendly, "cached": False}

    @app.get("/api/system/contact-email")
    async def get_contact_email():
        """The operator's contact email for external data services (sent in
        the PSKReporter request header so they can reach this station
        instead of blocking it). Admin-only (/api/system/)."""
        import yaml
        from pathlib import Path
        p = Path(app.state.config_path or "/etc/ech/config.yaml")
        if not p.exists():
            p = Path("config.yaml")
        try:
            cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception:
            cfg = {}
        return {"contact_email": ((cfg.get("operator") or {}).get("contact_email")
                                  or (cfg.get("pskreporter") or {}).get("contact_email") or "")}

    @app.post("/api/system/contact-email")
    async def set_contact_email(request: Request):
        """Set the contact email live and save it to config.yaml
        (pskreporter.contact_email). Empty string clears it."""
        import re as _re
        import yaml
        from pathlib import Path
        from fastapi import HTTPException
        email = str((await request.json()).get("contact_email", "")).strip()
        if email and not _re.fullmatch(r"[^@\s<>()]+@[^@\s<>()]+\.[A-Za-z]{2,}", email):
            raise HTTPException(status_code=400, detail="Enter a valid email address")
        identity.set_email(email)
        p = Path(app.state.config_path or "/etc/ech/config.yaml")
        if not p.exists():
            p = Path("config.yaml")
        try:
            cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            op = cfg.get("operator") or {}
            op["contact_email"] = email
            cfg["operator"] = op
            if isinstance(cfg.get("pskreporter"), dict) and "contact_email" in cfg["pskreporter"]:
                cfg["pskreporter"]["contact_email"] = email   # keep the legacy key in step
            atomic_write_yaml(p, cfg)
            return {"status": "ok", "contact_email": email, "persisted": True}
        except Exception as exc:
            return {"status": "ok", "contact_email": email, "persisted": False,
                    "warning": f"applied live but not saved: {exc}"}

    @app.get("/api/pskreporter/status")
    async def pskreporter_status():
        import time as _time
        best_key = next(iter(_psk_cache), None)
        cache_age = None
        spot_count = 0
        if best_key and best_key in _psk_cache:
            cache_age = round(_time.monotonic() - _psk_cache[best_key][0])
            spot_count = _psk_cache[best_key][1].get("total", 0)
            if cache_age >= _PSK_CACHE_TTL:
                cache_age = None  # expired
        return {
            "last_success": _psk_stats.get("last_success"),
            "last_failure": _psk_stats.get("last_failure"),
            "last_error": _psk_stats.get("last_error"),
            "total_fetches": _psk_stats.get("total_fetches", 0),
            "cache_age_sec": cache_age,
            "cache_ttl_sec": _PSK_CACHE_TTL,
            "spot_count": spot_count,
            "cache_valid": cache_age is not None,
        }

    def _grid_to_latlon(grid: str):
        """Convert Maidenhead locator to center lat/lon."""
        g = grid.upper()
        if len(g) < 4:
            return 0.0, 0.0
        lon = (ord(g[0]) - ord('A')) * 20 - 180
        lat = (ord(g[1]) - ord('A')) * 10 - 90
        lon += (int(g[2])) * 2
        lat += (int(g[3])) * 1
        if len(g) >= 6:
            lon += (ord(g[4]) - ord('A')) * (2/24) + (1/24)
            lat += (ord(g[5]) - ord('A')) * (1/24) + (1/48)
        else:
            lon += 1.0   # center of 2-degree cell
            lat += 0.5   # center of 1-degree cell
        return round(lat, 4), round(lon, 4)

    # ── POTA / SOTA activation spots ────────────────────────────────────────

    @app.get("/api/pota/spots")
    async def pota_spots_endpoint(radius_km: float = 0.0):
        """Parks on the Air activator spots. radius_km=0 (default) = worldwide;
        a positive radius keeps only spots within that distance of the base
        position. POTA's spot API already includes lat/lon per spot."""
        import time as _time
        cache_key = f"{radius_km}"
        cached = _pota_cache.get(cache_key)
        if cached and _time.monotonic() - cached[0] < _POTA_CACHE_TTL:
            return cached[1]
        base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
        base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
        if radius_km > 0 and (base_lat is None or base_lon is None):
            return {"spots": [], "total": 0,
                    "error": "Set a base position (Settings → GPS, or base_lat/base_lon) to see nearby POTA activity"}
        try:
            import httpx as _httpx
            from ech.core.anomaly import _haversine_km
            async with _httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get("https://api.pota.app/spot/activator")
                r.raise_for_status()
                raw_spots = r.json()
            spots = []
            for s in raw_spots:
                lat, lon = s.get("latitude"), s.get("longitude")
                if lat is None or lon is None:
                    continue
                if radius_km > 0 and _haversine_km(base_lat, base_lon, lat, lon) > radius_km:
                    continue
                spots.append({
                    "activator": s.get("activator", ""),
                    "reference": s.get("reference", ""),
                    "parkName": s.get("name") or s.get("parkName") or "",
                    "locationDesc": s.get("locationDesc", ""),
                    "frequency": s.get("frequency", ""),
                    "mode": s.get("mode", ""),
                    "comments": s.get("comments", ""),
                    "spotTime": s.get("spotTime", ""),
                    "lat": lat, "lon": lon,
                })
            payload = {"spots": spots, "total": len(spots)}
            _pota_cache[cache_key] = (_time.monotonic(), payload)
            return payload
        except Exception as exc:
            return {"spots": [], "total": 0, "error": f"POTA fetch failed: {exc.__class__.__name__}"}

    # ── POTA proximity alerts (auto-broadcast new nearby activators) ────────

    @app.get("/api/pota/config")
    async def get_pota_config():
        if not pota_service:
            return {"enabled": False}
        return pota_service.status()

    @app.post("/api/pota/config")
    async def update_pota_config(request: Request):
        data = await request.json()
        if ech_state:
            await ech_state.update_pota_config(data)
        return {"status": "ok"}

    @app.post("/api/pota/poll")
    async def poll_pota():
        if not pota_service:
            return {"status": "error", "detail": "POTA service not configured"}
        await pota_service.trigger_poll()
        return {"status": "ok", **pota_service.status()}

    @app.get("/api/meshcore/compare")
    async def meshcore_compare(window_min: int = 60, limit: int = 100, only: str = ""):
        """Packet-level comparison: packets this station heard vs packets other
        MeshCore observers reported (LetsMesh / own observer broker), matched by
        the path-independent observer packet hash. only = both | local_only |
        observers_only (observers_only = what we're missing)."""
        from ech.core.packet_compare import registry as pkt_cmp
        window_s = max(60, min(int(window_min), 24 * 60)) * 60
        if only not in ("", "both", "local_only", "observers_only"):
            only = ""
        return {"summary": pkt_cmp.summary(window_s),
                "recent": pkt_cmp.recent(limit=max(1, min(limit, 500)), window_s=window_s, only=only)}

    @app.get("/api/rivers/gauges")
    async def rivers_gauges(radius_km: float = 80.0):
        """NOAA NWPS river/tide gauges near base with observed + forecast
        flood category (ech/core/hydro.py). Most severe first."""
        base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
        base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
        if base_lat is None or base_lon is None:
            return {"gauges": [], "error": "Set a base position (Settings → GPS) to see nearby river gauges"}
        try:
            from ech.core.hydro import river_gauges
            return await river_gauges(base_lat, base_lon, radius_km=min(max(radius_km, 10.0), 400.0))
        except Exception as exc:
            return {"gauges": [], "error": f"NOAA river gauges fetch failed: {exc.__class__.__name__}"}

    @app.get("/api/water/temperature")
    async def water_temperature(radius_km: float = 150.0):
        """Latest water temperature at the nearest NOAA stations with a sensor."""
        base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
        base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
        if base_lat is None or base_lon is None:
            return {"stations": [], "error": "Set a base position (Settings → GPS) first"}
        try:
            from ech.core.hydro import water_temps
            return await water_temps(base_lat, base_lon, radius_km=min(max(radius_km, 10.0), 500.0))
        except Exception as exc:
            return {"stations": [], "error": f"NOAA water temperature fetch failed: {exc.__class__.__name__}"}

    @app.get("/api/tides/nearby")
    async def tides_nearby(radius_km: float = 60.0, limit: int = 6):
        """Nearest NOAA tide-prediction stations to the base with next
        high/low and rising/falling (ech/core/tides.py). In-memory caches only."""
        base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
        base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
        if base_lat is None or base_lon is None:
            return {"stations": [], "error": "Set a base position (Settings → GPS) to see nearby tides"}
        try:
            from ech.core.tides import nearby_tides
            return await nearby_tides(base_lat, base_lon, radius_km=min(max(radius_km, 5.0), 300.0),
                                      limit=min(max(limit, 1), 15))
        except Exception as exc:
            return {"stations": [], "error": f"NOAA tides fetch failed: {exc.__class__.__name__}"}

    @app.get("/api/sota/spots")
    async def sota_spots_endpoint(radius_km: float = 0.0):
        """Summits on the Air activator spots (radius_km=0 = worldwide, else
        within radius_km of the base position). SOTA's spot API has no lat/lon, only a summit code — resolve
        each summit's coordinates via a lookup, cached forever since summit
        locations don't change."""
        import time as _time
        # OFF unless the operator opts in (`sota: {api_enabled: true}`).
        # 2026-10-11: api2.sota.org.uk/api/spots/... is DEPRECATED — it now
        # returns one placeholder "DEPRECATED" spot, so this layer silently
        # showed nothing. SOTA's API terms (https://api-db2.sota.org.uk/docs)
        # say deprecated-endpoint use can get a user blocked, require app
        # developers to join the SOTA Reflector "API-consumers" group, and
        # forbid AI-generated software from connecting without SOTA's prior
        # approval. Don't point this at a newer endpoint without that.
        try:
            import yaml as _yaml
            from pathlib import Path as _P
            _cp = _P(app.state.config_path or "/etc/ech/config.yaml")
            if not _cp.exists():
                _cp = _P("config.yaml")
            _sota_cfg = ((_yaml.safe_load(_cp.read_text(encoding="utf-8")) or {}).get("sota") or {})
        except Exception:
            _sota_cfg = {}
        if not _sota_cfg.get("api_enabled", False):
            return {"spots": [], "total": 0, "disabled": True,
                    "error": ("the SOTA spots API this layer used has been deprecated by SOTA; "
                              "it needs updating to SOTA's current API (see README).")}
        cache_key = f"{radius_km}"
        cached = _sota_spot_cache.get(cache_key)
        if cached and _time.monotonic() - cached[0] < _SOTA_CACHE_TTL:
            return cached[1]
        base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
        base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
        if radius_km > 0 and (base_lat is None or base_lon is None):
            return {"spots": [], "total": 0,
                    "error": "Set a base position (Settings → GPS, or base_lat/base_lon) to see nearby SOTA activity"}
        try:
            import asyncio as _asyncio
            import httpx as _httpx
            from ech.core.anomaly import _haversine_km
            async with _httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get("https://api2.sota.org.uk/api/spots/100/all")
                r.raise_for_status()
                raw_spots = r.json()

                need = {(s.get("associationCode", ""), s.get("summitCode", ""))
                        for s in raw_spots
                        if s.get("associationCode") and s.get("summitCode")
                        and (s.get("associationCode"), s.get("summitCode")) not in _sota_summit_cache}

                async def _lookup(assoc: str, code: str, sem: "_asyncio.Semaphore") -> None:
                    async with sem:
                        try:
                            resp = await client.get(f"https://api2.sota.org.uk/api/summits/{assoc}/{code}")
                            resp.raise_for_status()
                            d = resp.json()
                            _sota_summit_cache[(assoc, code)] = (d.get("latitude"), d.get("longitude"), d.get("name", ""))
                        except Exception:
                            _sota_summit_cache[(assoc, code)] = (None, None, "")

                if need:
                    sem = _asyncio.Semaphore(5)  # cap concurrent lookups on a big first-run batch
                    await _asyncio.gather(*(_lookup(a, c, sem) for a, c in need))

            spots = []
            for s in raw_spots:
                key = (s.get("associationCode", ""), s.get("summitCode", ""))
                lat, lon, summit_name = _sota_summit_cache.get(key, (None, None, ""))
                if lat is None or lon is None:
                    continue
                if radius_km > 0 and _haversine_km(base_lat, base_lon, lat, lon) > radius_km:
                    continue
                spots.append({
                    "activator": s.get("activatorCallsign") or s.get("callsign", ""),
                    "summitCode": f"{s.get('associationCode','')}/{s.get('summitCode','')}",
                    "summitName": summit_name,
                    "frequency": s.get("frequency", ""),
                    "mode": s.get("mode", ""),
                    "comments": s.get("comments", ""),
                    "spotTime": s.get("timeStamp", ""),
                    "lat": lat, "lon": lon,
                })
            payload = {"spots": spots, "total": len(spots)}
            _sota_spot_cache[cache_key] = (_time.monotonic(), payload)
            return payload
        except Exception as exc:
            return {"spots": [], "total": 0, "error": f"SOTA fetch failed: {exc.__class__.__name__}"}

    # ── DX cluster / IOTA / BOTA (shared feed) ──────────────────────────────

    async def _fetch_dxcluster_spots(limit: int = 300) -> list[dict]:
        """Recent DX cluster spots from dxsummit.fi's JSON feed. Shared by the
        DX/IOTA/BOTA endpoints so three overlays running at once still only
        hit dxsummit.fi once per cache window.

        2026-10-11 audit fixes:
          * dxsummit reports longitudes WEST-POSITIVE (Slovenia −14, Japan
            −133, Massachusetts +71.65) — negated here. Uncorrected, every
            non-geocoded spot landed in the wrong hemisphere and "spotted near
            me" filtering matched nothing.
          * No more callook.info lookups: they placed US stations at their FCC
            licence (home) address — wrong for portable/park/mobile operation,
            needlessly exposes home locations, and hammered a volunteer
            service with doomed lookups for non-US calls.
        """
        import time as _time
        cache_key = str(limit)
        cached = _dxc_cache.get(cache_key)
        if cached and _time.monotonic() - cached[0] < _DXC_CACHE_TTL:
            return cached[1]

        import httpx as _httpx
        async with _httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"http://www.dxsummit.fi/api/v1/spots?limit={limit}")
            r.raise_for_status()
            raw = r.json()

        def _lon(v):
            return -float(v) if v is not None else None

        spots = []
        for s in raw:
            spots.append({
                "dxCall": s.get("dx_call", ""),
                "spotter": s.get("de_call", ""),
                "frequency": s.get("frequency"),
                "info": s.get("info", ""),
                "time": s.get("time", ""),
                "country": s.get("dx_country", ""),
                "lat": s.get("dx_latitude"), "lon": _lon(s.get("dx_longitude")),
                "spotterLat": s.get("de_latitude"), "spotterLon": _lon(s.get("de_longitude")),
            })
        _dxc_cache[cache_key] = (_time.monotonic(), spots)
        return spots

    import re as _re_top
    _REF_RE = _re_top.compile(r"\b([A-Z]{1,3}[/-]?\d{1,4}[A-Z]{0,2})\b")

    async def _dxcluster_tag_spots(tag: str) -> dict:
        """IOTA / BOTA: the DX cluster feed filtered to spots whose comment
        names the program (neither has its own live spot API). Worldwide —
        only a handful are spotted per hour, so a radius around the base was
        almost always empty."""
        try:
            spots = await _fetch_dxcluster_spots(limit=1000)
            out = []
            for s in spots:
                if tag not in (s["info"] or "").upper():
                    continue
                if s["lat"] is None or s["lon"] is None:
                    continue
                # Best-effort reference code (e.g. "EU-005") pulled from the
                # comment text right after the program tag; blank if not found.
                after_tag = (s["info"] or "").upper().split(tag, 1)[-1]
                m = _REF_RE.search(after_tag)
                out.append({**s, "reference": m.group(1) if m else ""})
            return {"spots": out, "total": len(out)}
        except Exception as exc:
            return {"spots": [], "total": 0, "error": f"{tag} fetch failed: {exc.__class__.__name__}"}

    @app.get("/api/dxcluster/spots")
    async def dxcluster_spots_endpoint(radius_km: float = 500.0):
        """DX stations being SPOTTED by spotters within radius_km of the base —
        i.e. what's being heard from this area right now. Each spot is placed
        at the DX station's location as dxsummit reports it, with the nearby
        spotter's call and distance."""
        base_lat = getattr(ech_state, "_base_lat", None) if ech_state else None
        base_lon = getattr(ech_state, "_base_lon", None) if ech_state else None
        if base_lat is None or base_lon is None:
            return {"spots": [], "total": 0,
                    "error": "Set a base position (Settings → GPS, or base_lat/base_lon) to see what's being heard nearby"}
        try:
            from ech.core.anomaly import _haversine_km
            spots = await _fetch_dxcluster_spots(limit=1000)
            out = []
            for s in spots:
                if s["lat"] is None or s["lon"] is None or s["spotterLat"] is None:
                    continue
                d = _haversine_km(base_lat, base_lon, s["spotterLat"], s["spotterLon"])
                if d <= radius_km:
                    out.append({**s, "spotterKm": round(d)})
            return {"spots": out, "total": len(out), "radius_km": radius_km}
        except Exception as exc:
            return {"spots": [], "total": 0, "error": f"DX cluster fetch failed: {exc.__class__.__name__}"}

    # "On the Air" programs recognised in DX cluster spot comments. Measured
    # 2026-10-11 over 7 h of dxsummit spots: WWFF 135, IOTA 36, SOTA 35,
    # Bunkers (BOTA) 21, lighthouses 11, castles 3, LLOTA 1; Beaches on the
    # Air, Boats on the Air and HSOTA none — kept so they appear if spotted.
    # Plain POTA stays on its own layer (it has the real park coordinates).
    _OTA_PROGRAMS = (
        ("sota",  "SOTA",  "Summits on the Air",
         _re_top.compile(r"\bSOTA\b"), _re_top.compile(r"\b([A-Z0-9]{1,4}/[A-Z]{2}-\d{3})\b")),
        ("wwff",  "WWFF",  "World Wide Flora & Fauna",
         _re_top.compile(r"\bWWFF\b|\b[A-Z0-9]{1,4}FF-\d{4}\b"), _re_top.compile(r"\b([A-Z0-9]{1,4}FF-\d{4})\b")),
        ("iota",  "IOTA",  "Islands on the Air",
         _re_top.compile(r"\bIOTA\b|\b(?:AF|AN|AS|EU|NA|OC|SA)-\d{3}\b"), _re_top.compile(r"\b((?:AF|AN|AS|EU|NA|OC|SA)-\d{3})\b")),
        ("bunker", "BOTA", "Bunkers on the Air (WWBOTA)",
         _re_top.compile(r"\bBUNKER|\bWWBOTA\b|\bB/[A-Z0-9]{1,3}-\d{3,5}\b|\b[A-Z0-9]{1,3}/B-\d{3,5}\b"),
         _re_top.compile(r"\b(B/[A-Z0-9]{1,3}-\d{3,5}|[A-Z0-9]{1,3}/B-\d{3,5})\b")),
        ("beach", "BEACH", "Beaches on the Air",
         _re_top.compile(r"\bBEACH(?:ES)?\b"), None),
        ("bota",  "BOTA",  "BOTA (Bunkers or Beaches — reference not recognised)",
         _re_top.compile(r"\bBOTA\b"), None),
        ("light", "LIGHT", "Lighthouses (ILLW / ARLHS)",
         _re_top.compile(r"\bILLW\b|LIGHTHOUSE|LIGHTSHIP|\bARLHS\b|\bLH\b"), _re_top.compile(r"\b([A-Z]{3}-\d{3,4})\b")),
        ("cota",  "COTA",  "Castles on the Air",
         _re_top.compile(r"\bCOTA\b|\bWCA\b|CASTLE"), _re_top.compile(r"\b((?:COTA/)?[A-Z]{1,3}-\d{2,5})\b")),
        ("llota", "LLOTA", "Lakes & Lagoons on the Air",
         _re_top.compile(r"\bLLOTA\b"), None),
        ("hsota", "HSOTA", "Historical Sites on the Air",
         _re_top.compile(r"\bHSOTA\b"), None),
        ("boat",  "BOAT",  "Boats on the Air / maritime mobile",
         _re_top.compile(r"\bBOATS?\b|\bBOTA-?BOAT"), None),
    )

    def _classify_ota(spot: dict) -> list[dict]:
        text = (spot.get("info") or "").upper()
        call = (spot.get("dxCall") or "").upper()
        progs = []
        for key, tag, name, rx, ref_rx in _OTA_PROGRAMS:
            if key == "bota" and any(p["key"] in ("bunker", "beach") for p in progs):
                continue                      # already identified which BOTA
            if rx.search(text):
                m = ref_rx.search(text) if ref_rx else None
                progs.append({"key": key, "tag": tag, "name": name, "ref": m.group(1) if m else ""})
        if call.endswith("/MM") and not any(p["key"] == "boat" for p in progs):
            progs.append({"key": "boat", "tag": "/MM", "name": "Maritime mobile (on a boat)", "ref": ""})
        return progs

    @app.get("/api/ota/spots")
    async def ota_spots_endpoint():
        """"On the Air" activations spotted on the DX cluster in the last ~hour,
        worldwide, each tagged with the program(s) its comment names (SOTA,
        WWFF, IOTA, Bunkers, Beaches, lighthouses, castles, LLOTA, HSOTA,
        boats). Placed at the DX station's location as dxsummit reports it."""
        try:
            spots = await _fetch_dxcluster_spots(limit=1000)
            out, seen = [], set()
            for s in spots:
                if s["lat"] is None or s["lon"] is None:
                    continue
                progs = _classify_ota(s)
                if not progs:
                    continue
                key = (s["dxCall"], round(float(s["frequency"] or 0)))
                if key in seen:                  # same activation re-spotted
                    continue
                seen.add(key)
                out.append({**s, "programs": progs})
            counts: dict = {}
            for s in out:
                for p in s["programs"]:
                    counts[p["tag"]] = counts.get(p["tag"], 0) + 1
            return {"spots": out, "total": len(out), "counts": counts}
        except Exception as exc:
            return {"spots": [], "total": 0, "error": f"On the Air fetch failed: {exc.__class__.__name__}"}

    @app.get("/api/iota/spots")
    async def iota_spots_endpoint(radius_km: float = 0.0):
        """Islands on the Air activator spots worldwide — filtered from the DX
        cluster feed (IOTA has no dedicated live spot API of its own).
        radius_km is accepted for backward compatibility and ignored."""
        return await _dxcluster_tag_spots("IOTA")

    @app.get("/api/bota/spots")
    async def bota_spots_endpoint(radius_km: float = 0.0):
        """Bunkers on the Air activator spots worldwide — filtered from the DX
        cluster feed (no dedicated live spot API). Low volume; an empty result
        is normal. radius_km accepted for backward compatibility, ignored."""
        return await _dxcluster_tag_spots("BOTA")

    # ── PBX / Asterisk AMI ───────────────────────────────────────────────

    def _find_pbx_adapter():
        """Return first adapter that connects to Asterisk AMI (any type)."""
        for a in router._adapters.values():
            # AsteriskAdapter, AREDNAMIAdapter, MockAsteriskAdapter all qualify
            if hasattr(a, "recent_calls") and (
                hasattr(a, "originate") or hasattr(a, "_pbx_version")
            ):
                return a
        return None

    @app.get("/api/pbx/status")
    async def pbx_status():
        """AMI connection state, active and recent calls."""
        a = _find_pbx_adapter()
        if not a:
            return {"enabled": False, "detail": "No PBX adapter configured"}
        return {
            "enabled":      True,
            "adapter":      a.name,
            "connected":    a._connected,
            "active_calls": a.active_calls(),
            "recent_calls": a.recent_calls()[:20],
            "detail":       a._health_detail(),
        }

    @app.get("/api/pbx/directory")
    async def pbx_directory():
        """HamVOIP/AllStarLink node + AREDN address directory (O98) — see
        ech/core/radio_directory.py for the built-in-vs-config-extended
        scope and why some categories have no built-in entries."""
        from ech.core.radio_directory import get_directory
        import yaml as _yaml
        cfg = {}
        if app.state.config_path:
            try:
                with open(app.state.config_path) as f:
                    cfg = _yaml.safe_load(f) or {}
            except Exception:
                pass
        return get_directory(cfg)

    @app.post("/api/pbx/directory/refresh")
    async def pbx_directory_refresh(request: Request):
        """Re-read the HOIP lists and AllStarLink's registered-node list now
        (directory_status.py). Admin only; at most once per 5 minutes, which
        is AllStarLink's stated cache time for the node list."""
        await _admin_required(request)
        from ech.core.directory_status import status as live
        ok, wait = live.can_refresh_now()
        if not ok:
            return {"ok": False, "detail": f"Refreshed recently — try again in {wait // 60 + 1} min",
                    "status": live.status()}
        st = await live.refresh()
        return {"ok": not st.get("last_error"), "detail": st.get("last_error") or "Directory refreshed",
                "status": st}

    @app.get("/api/pbx/meshphone")
    async def pbx_meshphone():
        """AREDN MeshPhone offices + white pages (meshphone_directory.py),
        from the last hourly refresh. People/offices carry `dial` (78 + number)."""
        from ech.core.directory_status import status as live
        return live.meshphone()

    def _meshphone_rows() -> list[tuple[str, str]]:
        """(label, dial) for every MeshPhone person and office with a number."""
        from ech.core.directory_status import status as live
        d = live.meshphone()
        rows = []
        for p in d["people"]:
            label = " ".join(x for x in (p["callsign"], p.get("name") or "") if x)
            if p.get("pbx"):
                label += f" ({p['pbx']})"
            rows.append((label, p["dial"]))
        for o in d["offices"]:
            if o.get("dial"):
                rows.append((f"[OFFICE] {o['name']} {o.get('admin_callsign') or ''}".strip(), o["dial"]))
        return rows

    def _direct_local(request) -> bool:
        """A direct request (no reverse proxy) from a private, loopback or
        amateur 44-net address: the LAN or the AREDN mesh (10/8; AMPRNet 44.0/9
        and 44.128/10; 44.192/10 was sold in 2019), never the internet."""
        try:
            addr = ipaddress.ip_address(request.client.host)
            if addr.version == 6 and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            local = (addr.is_private or addr.is_loopback
                     or any(addr in n for n in (ipaddress.ip_network("44.0.0.0/9"),
                                                 ipaddress.ip_network("44.128.0.0/10"))))
        except (AttributeError, TypeError, ValueError):
            return False
        return local and not request.headers.get("x-forwarded-for") and not request.headers.get("forwarded")

    # ── MeshPhone map + directory, shared with the whole AREDN mesh ─────────
    # No login on mesh/LAN addresses (mesh users have no ECH account), and
    # read-only: the page is a static file and the JSON holds only what the
    # public MeshPhone directory and white pages already publish on the mesh,
    # plus this station's own measurements (ech/core/meshphone_map.py).
    # From anywhere else (the internet through the reverse proxy) it needs an
    # ECH login, like every other page.
    async def _meshphone_ok(request) -> bool:
        if _direct_local(request) or not auth:
            return True
        from ech.core.auth import SESSION_COOKIE
        session = await auth.get_session(request.cookies.get(SESSION_COOKIE, ""))
        return bool(session) and not session.get("must_change_pw")

    @app.get("/meshphone")
    async def meshphone_map_redirect(request: Request):
        from fastapi.responses import RedirectResponse
        if not await _meshphone_ok(request):
            return RedirectResponse(url="/login?next=/meshphone/", status_code=302)
        return RedirectResponse(url="/meshphone/", status_code=302)

    # /cameras/: the same page, opened on the AREDN cameras layer
    @app.get("/cameras")
    @app.get("/cameras/")
    async def aredn_cameras_alias(request: Request):
        from fastapi.responses import RedirectResponse
        if not await _meshphone_ok(request):
            return RedirectResponse(url="/login?next=/cameras/", status_code=302)
        return RedirectResponse(url="/meshphone/?show=cameras", status_code=302)

    # /aredn/: the same page, opened on all AREDN services
    @app.get("/aredn")
    @app.get("/aredn/")
    async def aredn_services_alias(request: Request):
        from fastapi.responses import RedirectResponse
        if not await _meshphone_ok(request):
            return RedirectResponse(url="/login?next=/aredn/", status_code=302)
        return RedirectResponse(url="/meshphone/?show=services", status_code=302)

    @app.get("/meshphone/services.json")
    async def meshphone_services_json(request: Request):
        """Services advertised on the mesh: what their owners advertise mesh-wide,
        plus this station's daily check."""
        if not await _meshphone_ok(request):
            raise HTTPException(status_code=401, detail="Log in to ECH, or open this on the mesh / local network")
        return _services_payload()

    @app.get("/meshphone/trunks.json")
    async def meshphone_trunks_json(request: Request):
        """This PBX's mesh trunks and their live status, for other copies of the
        MeshPhone map (advertise it on the node as "PBX Trunk Status")."""
        if not await _meshphone_ok(request):
            raise HTTPException(status_code=401, detail="Log in to ECH, or open this on the mesh / local network")
        from ech.core.meshphone_map import service as mp_map
        return await mp_map.trunk_status()

    @app.get("/meshphone/cameras.json")
    async def meshphone_cameras_json(request: Request):
        """Cameras advertised on the mesh (ech/core/aredn_cameras.py): only what
        their owners advertise mesh-wide, plus this station's daily check."""
        if not await _meshphone_ok(request):
            raise HTTPException(status_code=401, detail="Log in to ECH, or open this on the mesh / local network")
        from ech.core.aredn_cameras import service as cams
        d = cams.data or {}
        return {"cameras": d.get("cameras", []), "generated_at": d.get("generated_at"),
                "summary": d.get("summary", {}), "error": cams.last_error, "running": cams.running}

    @app.get("/meshphone/", response_class=HTMLResponse)
    async def meshphone_map_page(request: Request):
        if not await _meshphone_ok(request):
            from fastapi.responses import RedirectResponse
            return RedirectResponse(url="/login?next=/meshphone/", status_code=302)
        html = (UI_DIR / "templates" / "meshphone_map.html").read_text(encoding="utf-8")
        return HTMLResponse(content=html, headers=_NO_CACHE)

    # ── the exchange with other copies of the AREDN map on the mesh ─────────
    # (ech/core/aredn_sharing.py; the same protocol as guywire/aredn-services-map)
    # Machine-to-machine and read-only: mesh / LAN addresses only, no login.
    def _tile_response(t):
        from fastapi.responses import Response
        if not t:
            return Response(status_code=404)
        return Response(t[0], media_type=t[1], headers={"Cache-Control": "max-age=86400"})

    @app.get("/meshphone/tiles/{z}/{x}/{y}.png")
    async def meshphone_tile(z: int, x: int, y: int, request: Request):
        if not await _meshphone_ok(request):
            raise HTTPException(status_code=401, detail="Log in to ECH, or open this on the mesh / local network")
        from ech.core.tile_cache import tiles as tile_cache
        return _tile_response(await tile_cache.get(z, x, y))

    @app.get("/peer/v1/info")
    async def peer_info_api(request: Request):
        from ech.core.aredn_services import service as svc, peer_info
        from ech.core.tile_cache import tiles as tile_cache
        if not _direct_local(request) or not svc.share["enabled"]:
            raise HTTPException(status_code=404)
        layers = {"services": svc.layer_info()}
        if tile_cache.share:
            layers["tiles"] = tile_cache.layer_info()
        from fastapi.responses import JSONResponse
        return JSONResponse(peer_info(ECH_VERSION, layers), headers=_NO_CACHE)

    @app.get("/peer/v1/services/region/{n}")
    async def peer_region_api(n: int, request: Request):
        from ech.core.aredn_services import service as svc
        st = svc.regions.get(n - 1) if _direct_local(request) and svc.share["enabled"] else None
        if not st or not st.get("doc"):
            raise HTTPException(status_code=404, detail="no result for that region")
        from fastapi.responses import JSONResponse
        return JSONResponse(st["doc"], headers=_NO_CACHE)       # exactly as signed

    @app.get("/peer/v1/tiles/{z}/{x}/{y}.png")
    async def peer_tile_api(z: int, x: int, y: int, request: Request):
        from ech.core.aredn_services import service as svc
        from ech.core.tile_cache import tiles as tile_cache
        if not _direct_local(request) or not svc.share["enabled"]:
            raise HTTPException(status_code=404)
        return _tile_response(await tile_cache.get(z, x, y, for_peer=True))

    @app.get("/meshphone/map.json")
    async def meshphone_map_json(request: Request):
        if not await _meshphone_ok(request):
            raise HTTPException(status_code=401, detail="Log in to ECH, or open this on the mesh / local network")
        from ech.core.directory_status import status as live
        from ech.core.meshphone_map import service as mp_map
        m = mp_map.data
        if m and m.get("people"):
            # located by their office PBX's AREDN node (meshphone_map.py)
            people, created = m["people"], m.get("people_created", "")
        else:
            d = live.meshphone()
            loc = {o["name"].upper(): o.get("location", "") for o in d["offices"]}
            people = [{**{k: p.get(k, "") for k in ("callsign", "name", "number", "pbx")},
                       "location": loc.get((p.get("pbx") or "").upper(), "")} for p in d["people"]]
            created = live.mp_people_created
        return {"map": m, "map_error": mp_map.last_error, "people": people, "people_created": created,
                "offices_refreshed_at": live.mp_offices_refreshed_at}

    @app.get("/phonebook-meshphone.xml")
    async def pbx_phonebook_meshphone(request: Request):
        """Yealink remote phonebook of MeshPhone people and offices, kept apart
        from /phonebook.xml so ~700 listings don't crowd the main one (add it
        as a second remote phonebook on the phone). No login, like
        /phonebook.xml, but only for direct requests from private/loopback
        addresses: the white pages are other operators' contact details and
        must not leak to the internet through a reverse proxy."""
        from xml.sax.saxutils import escape
        from ech.core.directory_status import status as live
        try:
            addr = ipaddress.ip_address(request.client.host)
            if addr.version == 6 and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            local = addr.is_private or addr.is_loopback
        except (AttributeError, TypeError, ValueError):
            local = False
        if not local or request.headers.get("x-forwarded-for") or request.headers.get("forwarded"):
            raise HTTPException(status_code=403, detail="MeshPhone phonebook is only served on the local network")
        rows = _meshphone_rows()
        entries = "".join(f"<DirectoryEntry><Name>{escape(n)}</Name><Telephone>{escape(t)}</Telephone></DirectoryEntry>"
                          for n, t in rows)
        xml = f'<?xml version="1.0" encoding="UTF-8"?><YealinkIPPhoneDirectory>{entries}</YealinkIPPhoneDirectory>'
        return Response(content=xml, media_type="application/xml")

    @app.get("/api/pbx/aredn-discovery")
    async def pbx_aredn_discovery():
        """Live-queries a configured local AREDN node's sysinfo.json for
        mesh-wide PBX/phone-like services (see ech/core/aredn_service_
        discovery.py) and returns them in the same shape as directory
        entries — NOT merged into GET /api/pbx/directory since this one
        does real network I/O and can fail/time out, unlike that endpoint's
        pure config-driven merge. Returns status:'not_configured' if no
        radio_directory.aredn_discovery.sysinfo_url is set — there's no
        default since which AREDN node/IP exists is entirely deployment-
        specific."""
        import yaml as _yaml
        cfg = {}
        if app.state.config_path:
            try:
                with open(app.state.config_path) as f:
                    cfg = _yaml.safe_load(f) or {}
            except Exception:
                pass
        sysinfo_url = ((cfg.get("radio_directory") or {}).get("aredn_discovery") or {}).get("sysinfo_url")
        if not sysinfo_url:
            return {"status": "not_configured",
                    "detail": "Set radio_directory.aredn_discovery.sysinfo_url in config.yaml "
                              "to a local AREDN node's sysinfo.json URL to enable this."}
        from ech.core.aredn_service_discovery import fetch_services, to_directory_entries
        try:
            sysinfo = await fetch_services(sysinfo_url)
        except Exception as exc:
            return {"status": "error", "detail": f"Could not reach {sysinfo_url}: {exc}"}
        entries = to_directory_entries(sysinfo)
        return {"status": "ok", "node": sysinfo.get("node"), "entries": entries}

    @app.post("/api/pbx/call")
    async def pbx_call(request: Request):
        """Click-to-call: ring local phone then bridge to destination."""
        data = await request.json()
        destination = data.get("destination", "").strip()
        caller_ext  = (data.get("caller_extension") or "").strip() or None
        if not destination:
            return {"status": "error", "detail": "destination required"}
        a = _find_pbx_adapter()
        if not a:
            return {"status": "error", "detail": "No PBX adapter configured"}
        if not a._connected:
            return {"status": "error", "detail": "PBX adapter not connected"}
        # O154: the operator picks which of their phones rings first; refuse a
        # phone the PBX knows is not registered instead of ringing nothing.
        err = _pbx_ext_problem(a, caller_ext) if caller_ext else None
        if err:
            return {"status": "error", "detail": err}
        ok = await a.originate(destination, caller_ext)
        return {"status": "ok" if ok else "error", "destination": destination,
                "caller_extension": caller_ext or getattr(a, "_local_ext", None)}

    def _pbx_ext_problem(a, ext: str) -> "str | None":
        from ech.adapters.asterisk_adapter import valid_extension
        if not valid_extension(ext):
            return f"'{ext}' is not a valid extension"
        if ext in (a.remote_extensions() if hasattr(a, "remote_extensions") else []):
            return (f"ext {ext} is on the {getattr(a, '_remote_label', 'remote PBX')} - "
                    "intercom and text-to-speech only reach phones on this PBX (calls work)")
        known ={e["extension"]: e for e in (a.list_endpoint_status() if hasattr(a, "list_endpoint_status") else [])}
        if ext in known and not known[ext].get("online"):
            return f"ext {ext} has no phone connected ({known[ext].get('device_state') or 'unavailable'})"
        return None

    @app.post("/api/pbx/intercom")
    async def pbx_intercom(request: Request):
        """O155: open the loudspeaker of one or more phones (auto-answer).
        {targets: ["102"] | "all", text?: str, caller_extension?: str} -
        with text it is spoken (TTS); without, the caller's phone rings and is
        joined live to the targets. Viewers are blocked by auth_middleware."""
        data = await request.json()
        a = _find_pbx_adapter()
        if not a or not hasattr(a, "intercom"):
            return {"status": "error", "detail": "No PBX adapter configured"}
        if not a._connected:
            return {"status": "error", "detail": "PBX adapter not connected"}
        caller_ext = (data.get("caller_extension") or "").strip() or None
        targets = data.get("targets")
        if targets == "all":
            targets = [e["extension"] for e in a.list_endpoint_status()
                       if e.get("online") and e["extension"] != (caller_ext or getattr(a, "_local_ext", ""))]
        if isinstance(targets, str):
            targets = [t.strip() for t in targets.split(",")]
        if not isinstance(targets, list) or not [t for t in targets if str(t).strip()]:
            return {"status": "error", "detail": "no target extensions (none online?)"}
        targets = [str(t).strip() for t in targets if str(t).strip()]
        for t in targets + ([caller_ext] if caller_ext else []):
            err = _pbx_ext_problem(a, t)
            if err:
                return {"status": "error", "detail": err}
        text = (data.get("text") or "").strip()[:500] or None
        res = await a.intercom(targets, text=text, caller_extension=caller_ext)
        if not res.get("ok"):
            return {"status": "error", "detail": res.get("detail", "intercom failed")}
        return {"status": "ok", **{k: v for k, v in res.items() if k != "ok"}}

    @app.post("/api/pbx/announce")
    async def pbx_announce(request: Request):
        """Page / announce to all configured extensions."""
        data = await request.json()
        target = data.get("target", None)
        a = _find_pbx_adapter()
        if not a:
            return {"status": "error", "detail": "No PBX adapter configured"}
        if not a._connected:
            return {"status": "error", "detail": "PBX adapter not connected"}
        ok = await a.page(target)
        return {"status": "ok" if ok else "error"}

    @app.post("/api/pbx/speak")
    async def pbx_speak(request: Request):
        """Text-to-speech: ring an extension and read the given text aloud."""
        data = await request.json()
        extension = data.get("extension", "").strip()
        text = data.get("text", "").strip()
        if not extension or not text:
            return {"status": "error", "detail": "extension and text required"}
        a = _find_pbx_adapter()
        if not a or not hasattr(a, "speak"):
            return {"status": "error", "detail": "No PBX adapter configured"}
        if not a._connected:
            return {"status": "error", "detail": "PBX adapter not connected"}
        if extension in (a.remote_extensions() if hasattr(a, "remote_extensions") else []):
            return {"status": "error", "detail": _pbx_ext_problem(a, extension)}
        ok = await a.speak(extension, text)
        return {"status": "ok" if ok else "error", "extension": extension}

    @app.get("/api/pbx/endpoints")
    async def pbx_endpoints():
        """Live registration status for every configured SIP extension."""
        a = _find_pbx_adapter()
        if not a or not hasattr(a, "list_endpoint_status"):
            return {"endpoints": [], "remote": []}
        return {"endpoints": a.list_endpoint_status(),
                "remote": a.list_remote_status() if hasattr(a, "list_remote_status") else []}

    @app.get("/api/pbx/voicemail")
    async def pbx_voicemail_mailboxes():
        """Mailboxes with waiting messages: {mailbox: count}."""
        a = _find_pbx_adapter()
        if not a or not hasattr(a, "list_voicemail_mailboxes"):
            return {"mailboxes": {}}
        return {"mailboxes": a.list_voicemail_mailboxes()}

    @app.get("/api/pbx/voicemail/{mailbox}")
    async def pbx_voicemail_list(mailbox: str):
        """Message metadata (caller ID, duration, time) for one mailbox."""
        a = _find_pbx_adapter()
        if not a or not hasattr(a, "list_voicemail"):
            return {"messages": []}
        return {"messages": a.list_voicemail(mailbox)}

    @app.get("/api/pbx/voicemail/{mailbox}/{msg_id}/audio")
    async def pbx_voicemail_audio(mailbox: str, msg_id: str):
        """Stream one voicemail's audio as WAV."""
        from fastapi import HTTPException
        a = _find_pbx_adapter()
        if not a or not hasattr(a, "voicemail_audio_path"):
            raise HTTPException(status_code=404, detail="No PBX adapter configured")
        path = a.voicemail_audio_path(mailbox, msg_id)
        if not path:
            raise HTTPException(status_code=404, detail="Voicemail not found")
        return Response(content=path.read_bytes(), media_type="audio/wav")

    # ── Desk phones: push directory/settings, install apps ───────────────
    # ech/core/phone_provision.py. Admin-only (/api/phones prefix): these log
    # into the phones as their admin and change their settings.
    _phone_last: dict = {}

    async def _json_or_empty(request) -> dict:
        try:
            d = await request.json()
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _local_ipv4s() -> set:
        import subprocess
        ips = set()
        try:
            out = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True,
                                 text=True, timeout=5).stdout
            ips |= set(re.findall(r"inet (\d+\.\d+\.\d+\.\d+)/", out))
        except Exception:
            pass
        ips.discard("127.0.0.1")
        return ips

    def _phone_manager():
        from ech.core.phone_provision import PhoneManager
        import yaml as _yaml
        cfg = {}
        if app.state.config_path:
            try:
                with open(app.state.config_path) as f:
                    cfg = _yaml.safe_load(f) or {}
            except Exception:
                pass
        pc = cfg.get("pbx_phones") or {}
        hosts = _local_ipv4s() | {str(h) for h in (pc.get("ech_hosts") or [])}
        try:
            bdir = Path(getattr(db, "_path", "ech.db")).resolve().parent / "phone_backups"
        except Exception:
            bdir = Path("phone_backups")
        m = PhoneManager(cfg, hosts, bdir)
        m.last = _phone_last
        # Intercom keys go to every other connected local phone (not the
        # ones listed in pbx_phones.intercom_exclude, e.g. a guest extension).
        try:
            pbx = _find_pbx_adapter()
            skip = {str(x) for x in (pc.get("intercom_exclude") or [])}
            m.opts["intercom_targets"] = [e["extension"] for e in (pbx.list_endpoint_status() if pbx else [])
                                          if e.get("online") and e["extension"] not in skip]
        except Exception:
            m.opts["intercom_targets"] = []
        if _xml_key_cache.get("k"):
            m.opts["xml_key"] = _xml_key_cache["k"]
        return m

    async def _phone_manager_ready():
        await _phone_xml_key()
        return _phone_manager()

    @app.get("/api/phones")
    async def phones_list():
        m = _phone_manager()
        return {"phones": m.public_list(), "ech_hosts": sorted(m.ech_hosts),
                "options": {k: m.opts.get(k) for k in ("http_port", "flash_time", "voicemail_code", "show_browser")}}

    @app.post("/api/phones/check")
    async def phones_check(request: Request):
        data = await _json_or_empty(request)
        return {"results": await (await _phone_manager_ready()).check(data.get("host") or None)}

    @app.get("/api/phones/generic.cfg")
    async def phones_generic_cfg(server: str = "", account: int = 1):
        """ECH phone settings as a .cfg to import by hand (phones ECH can't log into, e.g. a T45)."""
        from ech.core.phone_provision import generic_cfg, valid_server
        m = await _phone_manager_ready()
        server = server or next(iter(sorted(m.ech_hosts)), "")
        if not valid_server(server):
            raise HTTPException(status_code=400, detail=f"'{server[:20]}' is not an address: give ECH's IP address "
                                                        "as the phone reaches it (e.g. its mesh 10.x address), not an extension")
        if not 1 <= account <= 16:
            raise HTTPException(status_code=400, detail="line must be 1-16")
        return PlainTextResponse(generic_cfg(server, account, m.opts),
                                 headers={"Content-Disposition": 'attachment; filename="ech-phone.cfg"'})

    @app.post("/api/phones/push")
    async def phones_push(request: Request):
        data = await _json_or_empty(request)
        m = await _phone_manager_ready()
        contacts = None
        if m.opts.get("local_contacts", True):
            books = await _phone_books()
            contacts = [("ECH", books["ech"][1]), ("Audio Streams", books["streams"][1]), ("MeshPhone", books["mesh"][1])]
        return {"results": await m.push(data.get("host") or None, force=bool(data.get("force")), contacts=contacts)}

    @app.post("/api/phones/file")
    async def phones_file(host: str = Query(...), kind: str = Query("apk"), file: UploadFile = File(...)):
        """Install an app (kind=apk) or add a wallpaper / screensaver / ringtone."""
        name = Path(file.filename or "upload").name
        blob = await file.read()
        if len(blob) > 200 * 1024 * 1024:
            return {"ok": False, "error": "file is larger than 200 MB"}
        return await _phone_manager().send_file(host, kind, name, blob)

    # ── Yealink XML Browser menu (line key "ECH" on the desk phones) ────
    # No login (the phone can't do one): a random key in the path that only
    # phones ECH configured know, plus local-network-only like the MeshPhone
    # phonebook. ech/core/yealink_xml.py builds the pages.
    _xml_key_cache: dict = {}

    async def _phone_xml_key() -> str:
        if _xml_key_cache.get("k"):
            return _xml_key_cache["k"]
        import secrets as _secrets
        k = await db.get_kv("phone_xml_key")
        if not k:
            k = _secrets.token_urlsafe(18)
            await db.set_kv("phone_xml_key", k)
        _xml_key_cache["k"] = k
        return k

    def _xml_local(request) -> bool:
        try:
            addr = ipaddress.ip_address(request.client.host)
            if addr.version == 6 and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            local = addr.is_private or addr.is_loopback
        except (AttributeError, TypeError, ValueError):
            local = False
        return local and not request.headers.get("x-forwarded-for") and not request.headers.get("forwarded")

    async def _xml_guard(request, key: str) -> str:
        """Return the base URL for links, or raise 404 (don't confirm the route exists)."""
        import hmac as _hmac
        if not _xml_local(request) or not _hmac.compare_digest(key, await _phone_xml_key()):
            raise HTTPException(status_code=404, detail="Not found")
        return f"{str(request.base_url).rstrip('/')}/yealink/{key}"

    def _xml(doc: str) -> Response:
        return Response(content=doc, media_type="text/xml; charset=utf-8", headers=_NO_CACHE)

    @app.get("/yealink/{key}/menu.xml")
    async def yealink_menu(request: Request, key: str):
        from ech.core import yealink_xml as yx
        return _xml(yx.main_menu(await _xml_guard(request, key)))

    @app.get("/yealink/{key}/winlink.xml")
    async def yealink_winlink(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        try:
            inbox = await winlink_inbox_list()
        except Exception as e:
            return _xml(yx.text_screen("Winlink", f"Pat is not reachable: {e.__class__.__name__}"))
        return _xml(yx.winlink_menu(base, inbox))

    @app.get("/yealink/{key}/winlink/{mid}.xml")
    async def yealink_winlink_msg(request: Request, key: str, mid: str, page: int = 0):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        if not re.fullmatch(r"[A-Za-z0-9]{1,32}", mid):
            raise HTTPException(status_code=404, detail="Not found")
        try:
            msg = await winlink_inbox_message(mid)
        except HTTPException:
            return _xml(yx.text_screen("Winlink", "Message not found."))
        for adapter in router._adapters.values():          # opening it on the phone marks it read in Pat
            if hasattr(adapter, "set_read"):
                try:
                    await adapter.set_read("in", mid, True)
                except Exception:
                    pass
                break
        return _xml(yx.winlink_message(msg, f"{base}/winlink/{mid}.xml", page))

    @app.get("/yealink/{key}/alerts.xml")
    async def yealink_alerts(request: Request, key: str):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        return _xml(yx.alerts_screen(list(wx_service._active_alerts) if wx_service else []))

    @app.get("/yealink/{key}/aq.xml")
    async def yealink_aq(request: Request, key: str):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        return _xml(yx.aq_screen(aq_service.status() if aq_service else {}))

    @app.get("/yealink/{key}/hf.xml")
    async def yealink_hf(request: Request, key: str):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        return _xml(yx.hf_screen(await get_propagation()))

    @app.get("/yealink/{key}/mesh.xml")
    async def yealink_mesh(request: Request, key: str):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        return _xml(yx.mesh_screen(await db.get_messages(limit=1000)))

    @app.get("/yealink/{key}/pbx.xml")
    async def yealink_pbx(request: Request, key: str):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        return _xml(yx.pbx_screen((await pbx_endpoints()).get("endpoints") or []))

    async def _phone_books(request=None) -> dict:
        """Entries of the two remote phonebooks: key -> (label, [(name, number)])."""
        import xml.etree.ElementTree as _ET
        out = {}
        try:
            root = _ET.fromstring((await pbx_phonebook()).body)
            out["ech"] = ("ECH / PBX", [((e.findtext("Name") or "").strip(), (e.findtext("Telephone") or "").strip())
                                        for e in root.iter("DirectoryEntry")])
        except Exception as e:
            log.warning("phone directory ech: %s", e)
            out["ech"] = ("ECH / PBX", [])
        try:
            out["streams"] = ("Audio Streams", _audio_rows())
        except Exception as e:
            log.warning("phone directory streams: %s", e)
            out["streams"] = ("Audio Streams", [])
        try:
            out["mesh"] = ("MeshPhone", _meshphone_rows())
        except Exception as e:
            log.warning("phone directory mesh: %s", e)
            out["mesh"] = ("MeshPhone", [])
        return out

    @app.get("/yealink/{key}/dir.xml")
    async def yealink_dir(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        books = await _phone_books(request)
        return _xml(yx.directory_index(base, [(k, lbl, len(e)) for k, (lbl, e) in books.items()]))

    @app.get("/yealink/{key}/dir/{book}.xml")
    async def yealink_dir_book(request: Request, key: str, book: str, page: int = 0, letter: str = ""):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        books = await _phone_books(request)
        if book not in books or (letter and not re.fullmatch(r"[A-Za-z0]", letter)):
            raise HTTPException(status_code=404, detail="Not found")
        label, entries = books[book]
        url = f"{base}/dir/{book}.xml"
        if not letter and not page and len(entries) > 2 * yx.DIR_PAGE:
            return _xml(yx.directory_letters(label, entries, url))
        return _xml(yx.directory_page(label, entries, url, f"{base}/dial.xml", page or 1, letter))

    @app.get("/yealink/{key}/news/{kind}.xml")
    async def yealink_news(request: Request, key: str, kind: str):
        from ech.core import yealink_xml as yx
        from ech.core.news_markets import get_service
        base = await _xml_guard(request, key)
        if kind not in ("local", "world"):
            raise HTTPException(status_code=404, detail="Not found")
        return _xml(yx.news_menu(base, kind, await get_service(_cfg_now()).headlines(kind, 30)))

    @app.get("/yealink/{key}/news/{kind}/{idx}.xml")
    async def yealink_news_item(request: Request, key: str, kind: str, idx: int):
        from ech.core import yealink_xml as yx
        from ech.core.news_markets import get_service
        await _xml_guard(request, key)
        if kind not in ("local", "world"):
            raise HTTPException(status_code=404, detail="Not found")
        items = await get_service(_cfg_now()).headlines(kind, 30)
        if not 0 <= idx < len(items):
            return _xml(yx.text_screen("News", "That story has rolled off the list. Go back and reopen the headlines."))
        return _xml(yx.news_item(items[idx]))

    @app.get("/yealink/{key}/outlook.xml")
    async def yealink_outlook(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        return _xml(yx.outlook_menu(base))

    @app.get("/yealink/{key}/outlook/{card}.xml")
    async def yealink_outlook_card(request: Request, key: str, card: str):
        from ech.core import yealink_xml as yx
        from ech.core.outlook import get_service as _outlook
        await _xml_guard(request, key)
        if card not in dict(yx.OUTLOOK_PAGES):
            raise HTTPException(status_code=404, detail="Not found")
        svc = _outlook({}, state=ech_state, wx_service=wx_service)
        try:
            if card == "markets":
                from ech.core.news_markets import get_service as _news
                nm = _news(_cfg_now())
                groups, sent = await asyncio.gather(nm.panel_quotes(), nm.sentiment())
                data = {"groups": groups, "sentiment": sent}
            else:
                fn = {"hunt": svc.hunt, "sap": svc.sap, "garden": svc.garden_outlook, "ski": svc.ski,
                      "trains": svc.trains, "doom": svc.doom}[card]
                data = await asyncio.wait_for(fn(), 40)
        except Exception as exc:
            data = {"error": type(exc).__name__}
        return _xml(yx.outlook_screen(card, data))

    @app.get("/yealink/{key}/markets.xml")
    async def yealink_markets(request: Request, key: str):
        from ech.core import yealink_xml as yx
        from ech.core.news_markets import get_service, fmt_quote, fmt_kalshi, vix_label
        await _xml_guard(request, key)
        svc = get_service(_cfg_now())
        quotes, sent = await asyncio.gather(svc.futures(), svc.sentiment())
        return _xml(yx.markets_screen(quotes, fmt_quote, sent, fmt_kalshi, vix_label))

    @app.get("/yealink/{key}/allstar.xml")
    async def yealink_allstar(request: Request, key: str):
        from ech.core import yealink_xml as yx
        from ech.core import audio_hub as ah
        base = await _xml_guard(request, key)
        node = (ah.state.get("options") or {}).get("allstar_node") or ""
        if not node:
            return _xml(yx.text_screen("AllStar", "No AllStar node is set up (config pbx_audio.allstar_node)."))
        presets = [{"node": "620860", "name": "W1PBR Pen Bay ARC hub"},
                   {"node": "620861", "name": "W1PBR 147.060 Hope ME"}]
        return _xml(yx.allstar_menu(base, node, await _asl_links(node), presets))

    @app.get("/yealink/{key}/talk.xml")
    async def yealink_talk_help(request: Request, key: str, t: str = "allstar"):
        from ech.core import yealink_xml as yx
        from ech.core import audio_hub as ah
        await _xml_guard(request, key)
        return _xml(yx.talk_help(t, (ah.state.get("options") or {}).get("allstar_node") or ""))

    @app.get("/yealink/{key}/allstar/input.xml")
    async def yealink_allstar_input(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        return _xml(yx.input_screen("Link node (listen)", f"{base}/allstar/link.xml", "node", "Node:"))

    @app.get("/yealink/{key}/allstar/link.xml")
    async def yealink_allstar_link(request: Request, key: str, node: str = "", mode: str = "", dial: str = ""):
        """Link our node to `node`: monitor by default, mode=tx = transceive (the
        directory asks first). dial=1 then has the phone call 750 to listen."""
        from ech.core import yealink_xml as yx
        from ech.core import audio_hub as ah
        await _xml_guard(request, key)
        mine = (ah.state.get("options") or {}).get("allstar_node")
        pbx = _find_pbx_adapter()
        if not re.fullmatch(r"\d{4,7}", node) or not mine or not pbx or not hasattr(pbx, "cli"):
            return _xml(yx.text_screen("AllStar", "Enter a 4-7 digit node number."))
        tx = mode == "tx"
        await pbx.cli(f"rpt cmd {mine} ilink {3 if tx else 2} {node}")
        _asl_links_cache["t"] = 0.0
        log.info("AllStar %s: phone panel linked %s (%s)", mine, node, "transceive" if tx else "monitor")
        if dial == "1":
            return _xml(yx.dial_execute("750"))
        how = "transceive: *99 on 750 talks there" if tx else "listen only"
        return _xml(yx.text_screen("AllStar", f"Linking {mine} to {node} ({how}).\n\nDial 750 to hear it.", timeout=8))

    @app.get("/yealink/{key}/allstar/unlink.xml")
    async def yealink_allstar_unlink(request: Request, key: str, node: str = ""):
        from ech.core import yealink_xml as yx
        from ech.core import audio_hub as ah
        await _xml_guard(request, key)
        mine = (ah.state.get("options") or {}).get("allstar_node")
        pbx = _find_pbx_adapter()
        one = bool(re.fullmatch(r"\d{4,7}", node))
        if mine and pbx and hasattr(pbx, "cli"):
            await pbx.cli(f"rpt cmd {mine} ilink 1 {node}" if one else f"rpt cmd {mine} ilink 6 0")
            _asl_links_cache["t"] = 0.0
            log.info("AllStar %s: phone panel disconnected %s", mine, node if one else "all links")
        return _xml(yx.text_screen("AllStar", f"Disconnected {node}." if one else "All links disconnected.", timeout=6))

    _asl_dir: dict = {}

    async def _allstar_directory():
        from ech.core.allstar_directory import AllStarDirectory
        if "d" not in _asl_dir:
            try:
                cache = Path(getattr(db, "_path", "ech.db")).resolve().parent / "allstar_nodes.txt"
            except Exception:
                cache = Path("allstar_nodes.txt")
            _asl_dir["d"] = AllStarDirectory(cache, (_cfg_now().get("allstar_directory") or {}).get("source") or "")
        d = _asl_dir["d"]
        from ech.core import audio_hub as ah
        al = ah.state.get("allstar")
        if al is not None and al.name_for is None:
            def name_for(n, d=d):
                r = d.lookup(n)
                return f"{r['call']} {r['loc']}".strip() if r else ""
            al.name_for = name_for          # AllStar talker shows callsign + place
        if d.nodes:
            asyncio.ensure_future(d.refresh())       # stale copy now, fresh one next time
        else:
            await d.refresh()
        return d

    def _allstar_state(d) -> str:
        """Our state for the state list: config allstar_directory.state, else our node's own entry."""
        from ech.core import audio_hub as ah
        from ech.core.allstar_directory import state_of, US_STATES
        want = str((_cfg_now().get("allstar_directory") or {}).get("state") or "").strip().lower()
        if want:
            return want if want in US_STATES else state_of(want)
        me = d.lookup((ah.state.get("options") or {}).get("allstar_node") or "")
        return state_of(me["loc"]) if me else ""

    @app.get("/yealink/{key}/allstar/dir.xml")
    async def yealink_allstar_dir(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        d = await _allstar_directory()
        st = _allstar_state(d)
        return _xml(yx.allstar_dir_menu(base, st, len(d.in_state(st)), len(d.nodes), d.error))

    @app.get("/yealink/{key}/allstar/dir/state.xml")
    async def yealink_allstar_dir_state(request: Request, key: str, page: int = 1):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        d = await _allstar_directory()
        st = _allstar_state(d)
        return _xml(yx.allstar_node_list(base, f"AllStar {st.title()}", d.in_state(st),
                                         f"{base}/allstar/dir/state.xml", page))

    @app.get("/yealink/{key}/allstar/dir/callinput.xml")
    async def yealink_allstar_dir_callinput(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        return _xml(yx.input_screen("Search AllStar by callsign", f"{base}/allstar/dir/search.xml", "q",
                                    "Callsign:", kind="string"))

    @app.get("/yealink/{key}/allstar/dir/nodeinput.xml")
    async def yealink_allstar_dir_nodeinput(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        return _xml(yx.input_screen("Look up AllStar node", f"{base}/allstar/node.xml", "node", "Node:"))

    @app.get("/yealink/{key}/allstar/dir/search.xml")
    async def yealink_allstar_dir_search(request: Request, key: str, q: str = "", page: int = 1):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        q = re.sub(r"[^A-Za-z0-9]", "", q)[:10].upper()
        if len(q) < 2:
            return _xml(yx.text_screen("AllStar search", "Enter at least 2 letters or digits of a callsign."))
        d = await _allstar_directory()
        return _xml(yx.allstar_node_list(base, f"Callsign {q}", d.search_call(q),
                                         f"{base}/allstar/dir/search.xml?q={q}", page))

    @app.get("/yealink/{key}/allstar/node.xml")
    async def yealink_allstar_node(request: Request, key: str, node: str = "", confirm: str = ""):
        from ech.core import yealink_xml as yx
        from ech.core import audio_hub as ah
        base = await _xml_guard(request, key)
        if not re.fullmatch(r"\d{4,7}", node):
            return _xml(yx.text_screen("AllStar", "Enter a 4-7 digit node number."))
        mine = (ah.state.get("options") or {}).get("allstar_node") or ""
        d = await _allstar_directory()
        r = d.lookup(node) or {"node": node, "call": "?", "desc": "not in the AllStar directory", "loc": ""}
        if confirm == "tx":
            return _xml(yx.allstar_confirm_tx(base, mine, r))
        linked = any(x.lstrip("RTC") == node for x in (await _asl_links(mine) if mine else []))
        return _xml(yx.allstar_node_menu(base, r, linked))

    def _m17_adapters() -> list:
        return [a for a in router._adapters.values() if hasattr(a, "set_module") and a.__class__.__name__ == "M17ReflectorAdapter"]

    @app.get("/yealink/{key}/m17.xml")
    async def yealink_m17(request: Request, key: str):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        rows = [{"name": a.name, "host": getattr(a, "_host", ""), "module": getattr(a, "_module", ""),
                 "connected": getattr(a, "_connected", False), "ext": ext,
                 "listen_only": getattr(a, "_listen_only", False)}
                for a, ext in _m17_listen_exts()]
        return _xml(yx.m17_menu(base, rows))

    def _m17_listen_exts() -> list:
        """(adapter, listen extension) in the order the dialplan numbers them (760 = first by name)."""
        from ech.core import audio_hub as ah
        first = (ah.state.get("options") or {}).get("m17_ext") or ""
        ads = sorted(_m17_adapters(), key=lambda a: a.name)
        if not re.fullmatch(r"7[5-9]0", first):
            return [(a, "") for a in ads]
        return [(a, str(int(first) + i) if i < 5 else "") for i, a in enumerate(ads)]

    @app.get("/yealink/{key}/m17/module.xml")
    async def yealink_m17_module(request: Request, key: str, a: str = "", m: str = "", h: str = "", p: int = 17000):
        from ech.core import yealink_xml as yx
        from ech.core.m17_directory import valid_host
        base = await _xml_guard(request, key)
        ad = next((x for x in _m17_adapters() if x.name == a), None)
        if not ad:
            return _xml(yx.text_screen("M17", "Unknown M17 adapter."))
        if h and valid_host(h) and h.lower() != str(getattr(ad, "_host", "")).lower():
            return _xml(yx.m17_modules(base, a, "", h.lower(), p))     # new reflector: pick its module
        if not m:
            return _xml(yx.m17_modules(base, a, getattr(ad, "_module", "")))
        if not re.fullmatch(r"[A-Za-z]", m):
            return _xml(yx.text_screen("M17", "Pick a module letter A-Z."))
        r = await _switch_m17_module(a, m)
        msg = (f"Now on module {r.get('module')}." if r.get("status") == "ok"
               else f"Could not switch: {r.get('detail')}")
        return _xml(yx.text_screen("M17", msg + ("\n" + r["warning"] if r.get("warning") else ""), timeout=8))

    @app.get("/yealink/{key}/m17/reflectors.xml")
    async def yealink_m17_reflectors(request: Request, key: str, a: str = "", page: int = 1):
        from ech.core import yealink_xml as yx
        from ech.core.m17_directory import saved_from_config
        base = await _xml_guard(request, key)
        ad = next((x for x in _m17_adapters() if x.name == a), None)
        if not ad:
            return _xml(yx.text_screen("M17", "Unknown M17 adapter."))
        d = _m17_directory()
        asyncio.ensure_future(d.refresh())
        rows = d.merged(saved_from_config(_cfg_now()))
        return _xml(yx.m17_reflectors(base, a, rows, str(getattr(ad, "_host", "")).lower(), page))

    @app.get("/yealink/{key}/m17/server.xml")
    async def yealink_m17_server(request: Request, key: str, a: str = "", h: str = "", p: int = 17000, m: str = ""):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        name = next((r["name"] for r in _m17_directory().entries if r["host"] == h.lower()), "")
        r = await _switch_m17_server(a, h, p, m, name)
        log.info("M17 %s: phone panel switched to %s:%s module %s -> %s", a, h, p, m, r.get("status"))
        msg = (f"Linked to {h} module {r.get('module')}." if r.get("status") == "ok"
               else f"Could not switch: {r.get('detail')}")
        return _xml(yx.text_screen("M17", msg, timeout=8))

    @app.get("/yealink/{key}/m17/messages.xml")
    async def yealink_m17_messages(request: Request, key: str, a: str = ""):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        rows = [m for m in await db.get_messages(limit=1000) if m.get("source_adapter") == a and m.get("msg_type", "text") == "text"]
        return _xml(yx.m17_messages(rows))

    @app.get("/yealink/{key}/dial.xml")
    async def yealink_dial(request: Request, key: str, n: str = ""):
        from ech.core import yealink_xml as yx
        await _xml_guard(request, key)
        if not re.fullmatch(r"[0-9*#]{1,24}", n):
            raise HTTPException(status_code=404, detail="Not found")
        return _xml(yx.dial_execute(n))

    @app.get("/yealink/{key}/forecast.xml")
    async def yealink_forecast(request: Request, key: str, period: int = 0):
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        if not wx_service or not hasattr(wx_service, "fetch_forecast_periods"):
            return _xml(yx.text_screen("Forecast", "Weather service is not running."))
        try:
            periods = await asyncio.wait_for(wx_service.fetch_forecast_periods(), timeout=25)
        except Exception as e:
            log.warning("phone forecast: %s", e)
            return _xml(yx.text_screen("Forecast", f"Forecast unavailable ({e.__class__.__name__})."))
        if 1 <= period <= len(periods):
            return _xml(yx.forecast_period(periods[period - 1]))
        return _xml(yx.forecast_menu(base, periods))

    @app.get("/yealink/{key}/aprs.xml")
    async def yealink_aprs(request: Request, key: str):
        from ech.core import yealink_xml as yx
        from ech.core.aprs_hub import hub
        return _xml(yx.aprs_menu(await _xml_guard(request, key), list(hub.packets)))

    @app.get("/yealink/{key}/bot/{name}.xml")
    async def yealink_bot(request: Request, key: str, name: str, call: str = "", page: int = 0):
        """Run one allowlisted mesh-bot command and show its reply on the phone."""
        import inspect as _inspect
        from ech.core import yealink_xml as yx
        base = await _xml_guard(request, key)
        if name == "aprs":
            if not re.fullmatch(r"[A-Za-z0-9]{3,9}(-[A-Za-z0-9]{1,2})?", call):
                raise HTTPException(status_code=404, detail="Not found")
            title, cmd, args = f"APRS {call.upper()}", "aprs", call.upper()
            url = f"{base}/bot/aprs.xml?call={call.upper()}"
        elif name in yx.BOT_PAGES:
            title, cmd = yx.BOT_PAGES[name]
            args, url = "", f"{base}/bot/{name}.xml"
        else:
            raise HTTPException(status_code=404, detail="Not found")
        bot = getattr(router, "_weather_bot", None)
        fn = getattr(bot, f"_cmd_{cmd}", None) if bot else None
        if not fn:
            return _xml(yx.text_screen(title, "The mesh bot is not running."))
        try:
            res = fn(args) if _inspect.signature(fn).parameters else fn()
            if _inspect.isawaitable(res):
                res = await asyncio.wait_for(res, timeout=25)
        except asyncio.TimeoutError:
            res = "Timed out fetching data. Try again in a minute."
        except Exception as e:
            log.warning("phone bot page %s: %s", name, e)
            res = f"Not available right now ({e.__class__.__name__})."
        return _xml(yx.paged_screen(title, str(res or "(no data)"), url, page))

    # ── Live audio in the browser (O191) ──────────────────────────────────
    # Internet streams are relayed as MP3 (the outside URL stays server-side);
    # AllStar, M17 and the web phone travel as 8 kHz 16-bit PCM over /ws/audio.

    def _cfg_now() -> dict:
        import yaml as _yaml
        try:
            with open(app.state.config_path) as f:
                return _yaml.safe_load(f) or {}
        except Exception:
            return {}

    _asl_links_cache: dict = {"t": 0.0, "links": []}

    async def _asl_links(node: str) -> list[str]:
        """Nodes linked to ours, from AllStarLink's public stats (cached 20 s)."""
        if time.time() - _asl_links_cache["t"] < 20:
            return _asl_links_cache["links"]
        links: list[str] = []
        try:
            import httpx as _httpx
            async with _httpx.AsyncClient(timeout=8) as c:
                d = (await c.get(f"https://stats.allstarlink.org/api/stats/{node}")).json()
            links = [str(x) for x in (((d.get("stats") or {}).get("data") or {}).get("links") or [])]
        except Exception:
            pass
        _asl_links_cache.update(t=time.time(), links=links)
        return links

    _m17_dir: dict = {}

    def _m17_directory():
        from ech.core.m17_directory import M17Directory
        if "d" not in _m17_dir:
            try:
                cache = Path(getattr(db, "_path", "ech.db")).resolve().parent / "m17_reflectors.json"
            except Exception:
                cache = Path("m17_reflectors.json")
            _m17_dir["d"] = M17Directory(cache, (_cfg_now().get("m17_directory") or {}).get("sources"))
        return _m17_dir["d"]

    def _m17_adapter_rows() -> list[dict]:
        return [{"adapter": a.name, "host": getattr(a, "_host", ""), "port": getattr(a, "_port", 17000),
                 "module": getattr(a, "_module", ""), "connected": bool(getattr(a, "_connected", False)),
                 "listen_only": bool(getattr(a, "_listen_only", False))}
                for a in sorted(_m17_adapters(), key=lambda x: x.name)]

    @app.get("/api/m17/reflectors")
    async def m17_reflectors():
        """Reflectors for the server pickers: saved first, then the downloaded directory."""
        from ech.core.m17_directory import saved_from_config
        d = _m17_directory()
        asyncio.ensure_future(d.refresh())          # background; never blocks the page
        return {"reflectors": d.merged(saved_from_config(_cfg_now())), "adapters": _m17_adapter_rows(),
                "directory_fetched_at": d.fetched_at or None, "directory_error": d.error}

    @app.post("/api/m17/reflectors/refresh")
    async def m17_reflectors_refresh():
        d = _m17_directory()
        await d.refresh(force=True)
        return {"count": len(d.entries), "error": d.error}

    @app.get("/listen", response_class=HTMLResponse)
    async def listen_page():
        return HTMLResponse(content=_render_template("listen.html"), headers=_NO_CACHE)

    @app.get("/api/audio/sources")
    async def audio_sources(request: Request):
        from ech.core import audio_hub as ah
        from ech.core.pbx_streams import streams_from_config
        role = "admin"
        if auth:
            from ech.core.auth import SESSION_COOKIE
            sess = await auth.get_session(request.cookies.get(SESSION_COOKIE, "")) or {}
            role = sess.get("role") or "viewer"
        opts = ah.state.get("options") or {}
        node = opts.get("allstar_node") or ""
        if node and "d" not in _asl_dir:
            asyncio.ensure_future(_allstar_directory())     # names for the AllStar talker
        return {
            "streams": [{"ext": s["ext"], "name": s["name"]} for s in streams_from_config(_cfg_now())],
            "live": ah.hub.listing(),
            "allstar": {"node": node, "links": await _asl_links(node) if node else [],
                        "presets": [{"node": "620860", "name": "W1PBR Pen Bay ARC hub"},
                                    {"node": "620861", "name": "W1PBR 147.060 Hope ME"}]},
            "webphone": {"ext": opts.get("webphone_ext") or "", "enabled": bool(ah.state.get("webphone")),
                         "allowed": role != "viewer"},
        }

    @app.get("/api/audio/stream/{ext}")
    async def audio_stream(ext: str):
        """Relay one PBX internet stream (MP3) to the browser."""
        from ech.core.pbx_streams import streams_from_config
        from fastapi.responses import StreamingResponse
        import httpx as _httpx
        s = next((x for x in streams_from_config(_cfg_now()) if x["ext"] == ext), None)
        if not s:
            raise HTTPException(status_code=404, detail="Unknown stream")
        client = _httpx.AsyncClient(timeout=_httpx.Timeout(15, read=60), follow_redirects=True,
                                    headers={"User-Agent": f"ECH/{ECH_VERSION}"})
        try:
            upstream = await client.send(client.build_request("GET", s["url"]), stream=True)
        except Exception as e:
            await client.aclose()
            raise HTTPException(status_code=502, detail=f"stream unavailable: {e.__class__.__name__}")
        if upstream.status_code != 200:
            await upstream.aclose()
            await client.aclose()
            raise HTTPException(status_code=502, detail=f"stream returned HTTP {upstream.status_code}")

        async def body():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()
        return StreamingResponse(body(), media_type="audio/mpeg",
                                 headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.post("/api/audio/allstar")
    async def audio_allstar(request: Request):
        """Link/unlink our AllStar node (operators). mode: monitor | transceive."""
        from ech.core import audio_hub as ah
        data = await _json_or_empty(request)
        node = (ah.state.get("options") or {}).get("allstar_node")
        pbx = _find_pbx_adapter()
        if not node or not pbx or not hasattr(pbx, "cli"):
            raise HTTPException(status_code=409, detail="AllStar node or PBX not available")
        action = data.get("action")
        target = str(data.get("node") or "")
        if action in ("link", "unlink") and not re.fullmatch(r"\d{4,7}", target):
            raise HTTPException(status_code=400, detail="node number required")
        if action == "link":
            fn = "3" if data.get("mode") == "transceive" else "2"
            await pbx.cli(f"rpt cmd {node} ilink {fn} {target}")
        elif action == "unlink":
            await pbx.cli(f"rpt cmd {node} ilink 1 {target}")
        elif action == "unlink_all":
            await pbx.cli(f"rpt cmd {node} ilink 6 0")
        else:
            raise HTTPException(status_code=400, detail="unknown action")
        _asl_links_cache["t"] = 0.0
        log.info("AllStar %s: %s %s %s", node, action, target, data.get("mode") or "")
        return {"ok": True}

    class _AudioClient:
        """One /ws/audio browser: binary frames = 1-byte kind (1 listen, 2 call) + PCM."""

        def __init__(self, ws: WebSocket):
            self.ws = ws
            self._send_lock = asyncio.Lock()

        async def send_json(self, obj: dict) -> None:
            async with self._send_lock:
                await self.ws.send_text(json.dumps(obj))

        def send_audio(self, pcm: bytes, kind: int = 2) -> None:
            asyncio.ensure_future(self._send_bytes(bytes([kind]) + pcm))

        async def _send_bytes(self, b: bytes) -> None:
            try:
                async with self._send_lock:
                    await self.ws.send_bytes(b)
            except Exception:
                pass

    @app.websocket("/ws/audio")
    async def ws_audio(ws: WebSocket):
        from ech.core import audio_hub as ah
        token = await _ws_admit(ws)
        if token is None:
            return
        role = "admin"
        if auth:
            role = (await auth.get_session(token) or {}).get("role") or "viewer"
        await ws.accept()
        client = _AudioClient(ws)
        wp = ah.state.get("webphone")
        listen: dict = {"key": None, "q": None, "task": None}
        m17tx: dict = {"key": None}                  # hold-to-talk on an M17 source
        owner = f"web-{id(client):x}"
        watch = asyncio.ensure_future(_ws_session_watch(ws, token))

        def m17_release():
            tx = ah.hub.tx_for(m17tx["key"]) if m17tx["key"] else None
            if tx:
                tx.voice_end(owner)
            m17tx["key"] = None

        async def stop_listen():
            if listen["task"]:
                listen["task"].cancel()
            if listen["key"]:
                await ah.hub.unsubscribe(listen["key"], listen["q"])
            listen.update(key=None, q=None, task=None)

        async def pump(q, key):
            last = None
            while True:
                pcm = await q.get()
                await client._send_bytes(b"\x01" + pcm)
                src = ah.hub.sources.get(key)
                who = src.talker if src and time.time() - src.talker_at < 2 else ""
                if who != last:
                    last = who
                    await client.send_json({"type": "talker", "name": who})

        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    if role == "viewer":
                        continue
                    if m17tx["key"]:
                        tx = ah.hub.tx_for(m17tx["key"])
                        if not tx or tx.voice_push(owner, msg["bytes"]) is False:
                            m17tx["key"] = None
                            await client.send_json({"type": "m17_tx", "on": False,
                                                    "reason": "transmission ended (3 minute limit or link down)"})
                    elif wp:
                        wp.mic(client, msg["bytes"])
                    continue
                try:
                    op = json.loads(msg.get("text") or "{}")
                except ValueError:
                    continue
                kind = op.get("op")
                if kind == "listen":
                    await stop_listen()
                    key = str(op.get("source") or "")
                    try:
                        q = await ah.hub.subscribe(key)
                    except KeyError:
                        await client.send_json({"type": "error", "message": f"unknown source {key}"})
                        continue
                    listen.update(key=key, q=q, task=asyncio.ensure_future(pump(q, key)))
                    await client.send_json({"type": "listening", "source": key})
                elif kind == "stop":
                    await stop_listen()
                    await client.send_json({"type": "listening", "source": None})
                elif kind == "m17_tx":
                    key = str(op.get("source") or "")
                    if role == "viewer":
                        await client.send_json({"type": "m17_tx", "on": False, "reason": "viewer accounts cannot transmit"})
                        continue
                    if not op.get("on"):
                        m17_release()
                        await client.send_json({"type": "m17_tx", "on": False, "source": key})
                        continue
                    dst = str(op.get("dst") or "")
                    if dst not in ("", "#PARROT"):
                        dst = ""
                    tx = ah.hub.tx_for(key)
                    err = tx.voice_start(owner, dst) if tx else "this source cannot transmit"
                    if err:
                        await client.send_json({"type": "m17_tx", "on": False, "source": key, "reason": err})
                        continue
                    m17tx["key"] = key
                    log.info("M17 PTT: web user keyed %s%s", key, " (echo test)" if dst else "")
                    await client.send_json({"type": "m17_tx", "on": True, "source": key, "dst": dst})
                elif kind == "dtmf":
                    ok = bool(wp and role != "viewer" and
                              await wp.dtmf(client, str(op.get("id") or ""), re.sub(r"[^0-9*#]", "", str(op.get("digits") or ""))))
                    if not ok:
                        await client.send_json({"type": "error", "message": "key presses only work on a connected call you placed"})
                elif kind in ("available", "call", "answer", "hangup"):
                    if not wp or role == "viewer":
                        await client.send_json({"type": "error", "message": "web phone not available for this account"})
                        continue
                    if kind == "available":
                        await wp.set_available(client, bool(op.get("on")))
                        await client.send_json({"type": "available", "on": bool(op.get("on")), "ext": wp.ext})
                    elif kind == "call":
                        number = str(op.get("number") or "")
                        if not re.fullmatch(r"[0-9*#]{1,24}", number):
                            await client.send_json({"type": "error", "message": "enter digits, * or #"})
                            continue
                        try:
                            c = await wp.call(client, number)
                            await client.send_json({"type": "call", "id": c.id, "state": "calling", "peer": number})
                        except Exception as e:
                            await client.send_json({"type": "error", "message": str(e)})
                    elif kind == "answer":
                        await wp.answer(client, str(op.get("id") or ""))
                    elif kind == "hangup":
                        await wp.hangup(str(op.get("id") or ""))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            watch.cancel()
            m17_release()
            await stop_listen()
            if wp:
                await wp.drop_client(client)

    @app.get("/phone-display", response_class=HTMLResponse)
    async def phone_display_page():
        return HTMLResponse(content=_render_template("phone_display.html"), headers=_NO_CACHE)

    @app.get("/api/winlink/rms")
    async def winlink_rms_list():
        """Return list of known Winlink RMS gateways from the Pat adapter."""
        for adapter in router._adapters.values():
            if hasattr(adapter, "_rms_stations"):
                stations = adapter._rms_stations
                return {
                    "count": len(stations),
                    "session_status": getattr(adapter, "_session_status", ""),
                    "session_log": getattr(adapter, "_session_lines", [])[-10:],
                    "gateways": stations[:200],  # cap response size
                }
        return {"count": 0, "gateways": [], "session_status": "", "session_log": []}

    @app.get("/api/winlink/inbox")
    async def winlink_inbox_list():
        """Current Winlink inbox listing straight from Pat, for the dashboard's
        mail panel — separate from the message feed, which only shows mail that
        arrived while ECH was running and polling."""
        for adapter in router._adapters.values():
            if hasattr(adapter, "list_inbox"):
                messages = await adapter.list_inbox()
                return {
                    "callsign": getattr(adapter, "_callsign", ""),
                    "pat_url": getattr(adapter, "_pat_url", ""),
                    "count": len(messages),
                    "unread": sum(1 for m in messages if m.get("unread")),
                    "messages": messages,
                    "connect": adapter.connect_info() if hasattr(adapter, "connect_info") else None,
                }
        return {"count": 0, "unread": 0, "messages": []}

    @app.get("/api/winlink/inbox/{mid}")
    async def winlink_inbox_message(mid: str):
        """Full body of one inbox message, for the mail panel's read view."""
        for adapter in router._adapters.values():
            if hasattr(adapter, "fetch_message_for_display"):
                msg = await adapter.fetch_message_for_display("in", mid)
                if msg is None:
                    raise HTTPException(status_code=404, detail="Message not found")
                return msg
        raise HTTPException(status_code=404, detail="No Winlink adapter configured")

    @app.post("/api/winlink/inbox/{mid}/read")
    async def winlink_inbox_set_read(mid: str, request: Request):
        """Mark an inbox message read/unread on Pat itself — {"read": bool}.
        Opening the message detail pane calls this with read=true; a "Mark
        unread" button in the same pane calls it with read=false."""
        data = await request.json()
        read = bool(data.get("read", True))
        for adapter in router._adapters.values():
            if hasattr(adapter, "set_read"):
                ok = await adapter.set_read("in", mid, read)
                return {"status": "ok" if ok else "error", "read": read}
        raise HTTPException(status_code=404, detail="No Winlink adapter configured")

    @app.get("/api/winlink/templates")
    async def winlink_templates_list():
        """Plain-text Winlink message templates (ICS-213, Radiogram, SITREP) —
        see ech/core/winlink_forms.py's module docstring for scope/limits."""
        from ech.core.winlink_forms import list_templates
        return {"templates": list_templates()}

    @app.post("/api/winlink/templates/{template_id}/render")
    async def winlink_template_render(template_id: str, request: Request):
        from ech.core.winlink_forms import TemplateValidationError, render_template
        data = await request.json()
        values = data.get("values", {})
        if not isinstance(values, dict):
            return {"status": "error", "error": "values must be an object"}
        # Forms that carry the sender's callsign (USGS DYFI) default it to the
        # station's Winlink callsign, as Winlink's own forms fill {Callsign}.
        if template_id == "usgs_dyfi" and not str(values.get("user_id") or "").strip():
            values["user_id"] = next((a._callsign for a in router._adapters.values()
                                      if getattr(a, "_callsign", "") and "winlink" in type(a).__name__.lower()),
                                     "" if _op_callsign == "N0CALL" else _op_callsign)
        try:
            rendered = render_template(template_id, values)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"Unknown template '{template_id}'")
        except TemplateValidationError as exc:
            # Per-field errors so the form can mark each bad field (O127)
            return {"status": "error", "error": str(exc), "errors": exc.errors}
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        return {"status": "ok", **rendered}

    @app.post("/api/winlink/connect")
    async def winlink_connect(request: Request):
        """Start one Pat session in the background. Body (all optional):
        {"mode": "telnet|varahf|mercury|varafm|ardop|ax25|<pat alias>",
         "target": "W1ABC-10", "bandwidth": 2300}. Omitted fields use the
        adapter config. Progress/result: GET /api/winlink/connect."""
        try:
            data = await request.json()
        except Exception:
            data = {}
        mode = data.get("mode") or data.get("alias")
        target = data.get("target")
        bw = data.get("bandwidth")
        for adapter in router._adapters.values():
            if hasattr(adapter, "_trigger_connect") and hasattr(adapter, "connect_url"):
                try:
                    url = adapter.connect_url(mode, target, int(bw) if bw not in (None, "") else None)
                except (ValueError, TypeError) as exc:
                    return {"status": "error", "detail": str(exc)}
                if adapter.connect_busy():
                    return {"status": "error", "detail": "A Winlink session is already running"}
                adapter.start_session(mode, target, int(bw) if bw not in (None, "") else None)
                return {"status": "started", "url": url}
        return {"status": "error", "detail": "No Winlink adapter configured"}

    @app.get("/api/winlink/connect")
    async def winlink_connect_status():
        for adapter in router._adapters.values():
            if hasattr(adapter, "connect_info"):
                return adapter.connect_info()
        return {}

    # ── meshcore-hub gap comparison (O96) ───────────────────────────────────

    @app.get("/api/meshcore-hub/status")
    async def meshcore_hub_status():
        if not mc_hub_compare or not mc_hub_compare.enabled:
            return {"enabled": False}
        health = await mc_hub_compare.check_connectivity()
        return {"enabled": True, **health}

    @app.get("/api/meshcore-hub/gaps")
    async def meshcore_hub_gaps(hours: int = Query(24, le=24 * 7)):
        """Messages a meshcore-hub instance's other observers heard that
        don't appear in ECH's own message log — see
        ech/core/meshcore_hub_compare.py for the comparison heuristic and
        this feature's honesty caveats (unconfirmed hub response schema)."""
        if not mc_hub_compare or not mc_hub_compare.enabled:
            return {"enabled": False, "gaps": []}
        gaps = await mc_hub_compare.find_gaps(hours=hours)
        return {"enabled": True, "hours": hours, "count": len(gaps),
                "gaps": [{"timestamp": g["timestamp"].isoformat(), "body": g["body"],
                          "channel": g["channel"], "observer": g["observer"]} for g in gaps]}

    @app.post("/api/phone/push")
    async def phone_push(request: Request):
        """Push a short text notification to the screen phone display."""
        data = await request.json()
        text = data.get("text", "").strip()[:100]
        if not text:
            return {"status": "error", "detail": "text required"}
        a = _find_pbx_adapter()
        if not a or not hasattr(a, "push_to_screen"):
            return {"status": "error", "detail": "No screen phone adapter configured"}
        ok = await a.push_to_screen(text)
        return {"status": "ok" if ok else "not_configured"}

    @app.get("/api/phone/directory")
    async def phone_directory():
        """Return Yealink XML remote phone book built from ECH contacts."""
        a = _find_pbx_adapter()
        contacts = await db.get_contacts()
        if not a or not hasattr(a, "xml_directory"):
            return Response(
                content='<?xml version="1.0"?><YealinkIPPhoneDirectory></YealinkIPPhoneDirectory>',
                media_type="text/xml",
            )
        return Response(content=a.xml_directory(contacts), media_type="text/xml")

    # ── Health check ──────────────────────────────────────────────────────

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/system/storage")
    async def system_storage():
        """Return disk usage stats for the volume where ECH is running."""
        import shutil
        usage = shutil.disk_usage(".")
        free_gb  = usage.free  / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3)
        free_pct = usage.free / usage.total * 100
        # Thresholds sized for a small SSD (8 GB thin-client target).
        # Warning  : < 1 GB free  OR  < 10 % free (whichever triggers first)
        # Critical : < 250 MB free
        return {
            "free_gb":  round(free_gb,  1),
            "used_gb":  round(usage.used / (1024 ** 3), 1),
            "total_gb": round(total_gb, 1),
            "free_pct": round(free_pct, 1),
            "warning":  free_gb < 1.0 or free_pct < 10,
            "critical": free_gb < 0.25,
        }

    # ── TLS / HTTPS support ───────────────────────────────────────────────

    @app.get("/ca.crt")
    async def download_ca_cert():
        """Serve the ECH CA cert so operators can trust it once in their browser/OS."""
        pem = getattr(app.state, "ca_cert_pem", None)
        if pem is None:
            return PlainTextResponse(
                "TLS is not enabled on this ECH server.\n"
                "Set  tls: enabled: true  in config.yaml to enable HTTPS.",
                status_code=404,
            )
        return Response(
            content=pem,
            media_type="application/x-pem-file",
            headers={"Content-Disposition": 'attachment; filename="ech-ca.crt"'},
        )

    @app.get("/tls-setup", response_class=HTMLResponse)
    async def tls_setup_page():
        """HTTPS setup guide — explains how to trust the CA cert and use Web Serial."""
        tls_enabled = getattr(app.state, "ca_cert_pem", None) is not None
        status_color = "#3fb950" if tls_enabled else "#d29922"
        status_text = "HTTPS is active on this server" if tls_enabled else "HTTPS is not enabled — TLS is disabled in config.yaml"
        dl_section = (
            '<p><a href="/ca.crt" style="color:#388bfd;font-weight:600">'
            '⬇ Download SignalMatrix CA Certificate (ech-ca.crt)</a></p>'
        ) if tls_enabled else '<p style="color:#d29922">Enable TLS first, then reload this page.</p>'
        return f"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SignalMatrix HTTPS Setup</title>
<style>
body{{font-family:'IBM Plex Sans',sans-serif;background:#0d1117;color:#e6edf3;max-width:700px;margin:40px auto;padding:20px;line-height:1.6}}
h1{{color:#3fb950;font-size:1.4rem}}h2{{color:#8b949e;font-size:1rem;text-transform:uppercase;letter-spacing:.08em;margin-top:2rem}}
.status{{padding:8px 14px;border-radius:6px;border:1px solid {status_color};color:{status_color};display:inline-block;margin-bottom:1.5rem;font-size:.9rem}}
code{{background:#161b22;padding:2px 6px;border-radius:4px;font-family:'IBM Plex Mono',monospace;font-size:.85rem;color:#79c0ff}}
ol li{{margin-bottom:.5rem}}a{{color:#388bfd}}
.box{{background:#161b22;border:1px solid #30363d;border-radius:6px;padding:16px;margin:12px 0}}
</style></head><body>
<h1>SignalMatrix HTTPS / Web Serial Setup</h1>
<div class="status">{status_text}</div>
{dl_section}
<p>Web Serial API (used for browser-side CAT radio control) requires HTTPS.
SignalMatrix uses a self-signed CA so the cert works on any IP address — operators trust the CA once
and every future deployment is trusted automatically.</p>

<h2>Step 1 — Enable TLS in config.yaml</h2>
<div class="box"><code>tls:<br>&nbsp;&nbsp;enabled: true<br>&nbsp;&nbsp;https_port: 8766&nbsp;&nbsp;&nbsp;# HTTPS port (keep 8765 for HTTP)<br>&nbsp;&nbsp;data_dir: "."&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;# where ech-ca.crt is stored</code></div>
<p>Restart SignalMatrix. The CA cert is generated once and reused across deployments.</p>

<h2>Step 2 — Trust the CA cert (one-time per device)</h2>
<ol>
<li><strong>Windows:</strong> Double-click <code>ech-ca.crt</code> → Install Certificate → Local Machine → Trusted Root Certification Authorities</li>
<li><strong>macOS:</strong> Double-click to import into Keychain, then set Trust to "Always Trust"</li>
<li><strong>Linux / Chrome:</strong> chrome://settings/certificates → Authorities → Import <code>ech-ca.crt</code></li>
<li><strong>Firefox:</strong> Settings → Privacy → View Certificates → Authorities → Import</li>
<li><strong>Android Chrome:</strong> Copy cert to phone → Settings → Security → Install certificate</li>
</ol>

<h2>Step 3 — Connect</h2>
<p>Browse to <code>https://&lt;server-ip&gt;:8766</code> (or <code>https://ech.local:8766</code> if mDNS is working).
The Ham Log page will show a <strong>🔌 Connect Radio</strong> button when Web Serial is available.</p>

<h2>Supported radios (Web Serial CAT)</h2>
<div class="box">
<strong>Icom CI-V protocol</strong> — Xiegu G90 (0x70), IC-7300 (0x94), IC-705 (0x91), IC-9700 (0x98)<br>
<strong>Kenwood/Yaesu text CAT</strong> — Elecraft K3/K4/KX3, TS-590/2000, Yaesu FT-991A, FT-891, FT-857, FT-450, FT-DX10<br>
<strong>DigiRig Mobile</strong> — not a rig itself; pick the protocol/baud for whichever radio it's wired to
</div>

<p><a href="/">← Back to SM</a></p>
</body></html>"""

    # ── CAT radio control (rigctld / Hamlib) ──────────────────────────────

    def _get_cat() -> "CATController | None":
        return getattr(app.state, "cat_ctrl", None)

    @app.get("/api/cat/config")
    async def get_cat_config():
        cfg = _load_raw_config()
        cc = cfg.get("cat", {})
        return {
            "enabled":          bool(cc.get("enabled", False)),
            "rigctld_host":     cc.get("rigctld_host", "localhost"),
            "rigctld_port":     int(cc.get("rigctld_port", 4532)),
            "poll_interval":    float(cc.get("poll_interval", 2.0)),
            "auto_fill_hamlog": bool(cc.get("auto_fill_hamlog", True)),
            "max_ptt_seconds":  float(cc.get("max_ptt_seconds", 120)),
        }

    @app.patch("/api/cat/config")
    async def patch_cat_config(request: Request):
        import yaml
        from pathlib import Path
        body = await request.json()
        allowed = {"enabled", "rigctld_host", "rigctld_port", "poll_interval",
                   "auto_fill_hamlog", "max_ptt_seconds"}
        updates = {k: v for k, v in body.items() if k in allowed}
        if not updates:
            return {"status": "ok", "updated": []}
        config_path = Path("/etc/ech/config.yaml")
        if not config_path.exists():
            config_path = Path("config.yaml")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            cfg.setdefault("cat", {}).update(updates)
            atomic_write_yaml(config_path, cfg)
            return {"status": "ok", "updated": list(updates.keys()),
                    "note": "Restart ECH to apply CAT connection changes"}
        except PermissionError as exc:
            return {"status": "error", "detail": str(exc),
                    "fix_hint": f"sudo chown $(whoami) {config_path}"}
        except Exception as exc:
            return {"status": "error", "detail": str(exc)}

    @app.get("/api/cat/status")
    async def cat_status():
        cat = _get_cat()
        if cat is None:
            return {"enabled": False, "connected": False, "detail": "CAT not configured"}
        return cat.status()

    @app.post("/api/cat/set_freq")
    async def cat_set_freq(request: Request):
        cat = _get_cat()
        if cat is None:
            return {"status": "error", "detail": "CAT not configured"}
        data = await request.json()
        hz = data.get("hz") or int(float(data.get("mhz", 0)) * 1_000_000)
        if not hz:
            return {"status": "error", "detail": "provide hz or mhz"}
        ok = await cat.set_freq(int(hz))
        return {"status": "ok" if ok else "error", "freq_hz": int(hz),
                "freq_mhz": round(int(hz) / 1e6, 6)}

    @app.post("/api/cat/set_mode")
    async def cat_set_mode(request: Request):
        cat = _get_cat()
        if cat is None:
            return {"status": "error", "detail": "CAT not configured"}
        data = await request.json()
        mode = data.get("mode", "").upper()
        bw   = int(data.get("bw", 0))
        if not mode:
            return {"status": "error", "detail": "mode required"}
        ok = await cat.set_mode(mode, bw)
        return {"status": "ok" if ok else "error", "mode": mode}

    @app.post("/api/cat/browser-update")
    async def cat_browser_update(request: Request):
        """Freq/mode push from a browser-side Web Serial CAT connection (e.g. the
        Remote Hardware page). Broadcasts the same cat_update/cat_status WS events
        the rigctld poll loop uses, so ham log and other pages auto-fill from it too.
        This is read-only from the server's perspective — set_freq/set_mode/PTT still
        require rigctld; the browser owns the serial port directly."""
        data = await request.json()
        event = "cat_status" if "connected" in data and not data.get("freq_hz") else "cat_update"
        await router.broadcast_ws_event(event, data)
        return {"status": "ok"}

    @app.post("/api/cat/ptt")
    async def cat_set_ptt(request: Request):
        """Key/unkey the transmitter via rigctld. Body: {"on": true|false}."""
        cat = _get_cat()
        if cat is None:
            return {"status": "error", "detail": "CAT not configured"}
        data = await request.json()
        on = bool(data.get("on"))
        ok = await cat.set_ptt(on)
        return {"status": "ok" if ok else "error", "ptt": on if ok else await cat.get_ptt()}

    @app.post("/api/cat/set")
    async def cat_set_both(request: Request):
        """Convenience: set freq and mode in one call (e.g. from ham log QSO row)."""
        cat = _get_cat()
        if cat is None:
            return {"status": "error", "detail": "CAT not configured"}
        data = await request.json()
        results: dict = {}
        hz = data.get("hz") or (int(float(data.get("mhz", 0)) * 1_000_000) if data.get("mhz") else None)
        if hz:
            results["freq"] = await cat.set_freq(int(hz))
        mode = data.get("mode", "").upper()
        if mode:
            bw = int(data.get("bw", 0))
            results["mode"] = await cat.set_mode(mode, bw)
        return {"status": "ok" if all(results.values()) else "partial", "results": results}

    # ── Ham Log ───────────────────────────────────────────────────────────

    def _hamlog_config(cfg: dict) -> dict:
        """Extract the hamlog config block, merging defaults."""
        h = cfg.get("hamlog", {}) if cfg else {}
        return {
            "callsign":           h.get("callsign", cfg.get("operator", {}).get("callsign", "N0CALL") if cfg else "N0CALL"),
            "operator":           h.get("operator", ""),
            "grid":               h.get("grid", ""),
            "power":              h.get("power", "LOW"),
            "contest":            h.get("contest", "ARRL-FIELD-DAY"),
            "field_day_class":    h.get("field_day_class", "1A"),
            "field_day_section":  h.get("field_day_section", ""),
            "pota_ref":           h.get("pota_ref", ""),
            "sota_ref":           h.get("sota_ref", ""),
            "qrz_api_key":        h.get("qrz_api_key", ""),
            "clublog_api_key":    h.get("clublog_api_key", ""),
            "clublog_email":      h.get("clublog_email", ""),
            "pota_username":      h.get("pota_username", ""),
            "sota_username":      h.get("sota_username", ""),
        }

    # Load config once at route-definition time via closure
    import yaml as _yaml
    _cfg_path = None
    for _arg in __import__("sys").argv:
        if _arg.endswith(".yaml") or _arg.endswith(".yml"):
            _cfg_path = _arg
            break

    def _load_raw_config() -> dict:
        import yaml
        path = _cfg_path or "config.yaml"
        try:
            with open(path) as f:
                return yaml.safe_load(f) or {}
        except Exception:
            return {}

    @app.get("/api/hamlog/config")
    async def get_hamlog_config():
        cfg = _load_raw_config()
        hc = _hamlog_config(cfg)
        # Don't expose passwords/keys in the GET response
        safe = {k: v for k, v in hc.items()
                if not any(x in k for x in ("key", "password", "username"))}
        safe["qrz_configured"]     = bool(hc.get("qrz_api_key"))
        safe["clublog_configured"]  = bool(hc.get("clublog_api_key") and hc.get("clublog_email"))
        safe["pota_configured"]     = bool(hc.get("pota_username"))
        safe["sota_configured"]     = bool(hc.get("sota_username"))
        return safe

    # Allowed fields operators can update without full admin config access
    _HAMLOG_OPERATOR_FIELDS = {"grid", "callsign", "operator", "field_day_class",
                                "field_day_section", "contest", "power",
                                "pota_ref", "sota_ref"}

    @app.patch("/api/hamlog/config")
    async def patch_hamlog_config(request: Request):
        import yaml
        from pathlib import Path
        body = await request.json()
        allowed = {k: v for k, v in body.items() if k in _HAMLOG_OPERATOR_FIELDS}
        if not allowed:
            return {"status": "ok", "updated": []}
        config_path = Path("/etc/ech/config.yaml")
        try:
            cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {} if config_path.exists() else {}
            if "hamlog" not in cfg:
                cfg["hamlog"] = {}
            cfg["hamlog"].update(allowed)
            atomic_write_yaml(config_path, cfg)
            return {"status": "ok", "updated": list(allowed.keys())}
        except Exception as exc:
            return {"status": "error", "detail": str(exc)}

    @app.get("/api/hamlog/qsos")
    async def get_hamlog_qsos(
        contest: str | None = None,
        limit: int = Query(1000, le=5000),
        since: str | None = None,
        source: str | None = None,
    ):
        qsos  = await db.get_qsos(contest=contest, limit=limit, since=since, source=source)
        total = await db.get_qso_count(contest=contest)
        return {"qsos": qsos, "total": total}

    @app.post("/api/hamlog/qsos")
    async def add_hamlog_qso(request: Request):
        import uuid
        data = await request.json()
        if not data.get("callsign"):
            return {"status": "error", "detail": "callsign required"}
        if not data.get("band"):
            return {"status": "error", "detail": "band required"}
        if not data.get("mode"):
            return {"status": "error", "detail": "mode required"}
        qso = {
            "id":             data.get("id") or str(uuid.uuid4()),
            "station_id":     str(data.get("station_id", "1")),
            "callsign":       data["callsign"].upper().strip(),
            "band":           data["band"].upper(),
            "mode":           data["mode"].upper(),
            "freq_mhz":       data.get("freq_mhz"),
            "sent_rst":       data.get("sent_rst", "59") or "59",
            "rcvd_rst":       data.get("rcvd_rst", "59") or "59",
            "sent_exch":      data.get("sent_exch", ""),
            "rcvd_exch":      data.get("rcvd_exch", ""),
            "notes":          data.get("notes", ""),
            "timestamp":      data.get("timestamp") or __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
            "source":         data.get("source", "manual"),
            "source_adapter": data.get("source_adapter"),
            "contest":        data.get("contest", "GENERAL"),
            "pota_ref":       data.get("pota_ref", ""),
            "sota_ref":       data.get("sota_ref", ""),
            "name":           data.get("name", ""),
            "power":          data.get("power", ""),
            "state":          data.get("state", ""),
            "country":        data.get("country", ""),
            "county":         data.get("county", ""),
            "time_off":       data.get("time_off", ""),
            "grid":           data.get("grid", ""),
        }
        await db.save_qso(qso)
        await router.broadcast_ws_event("qso", qso)
        log.info("Ham log: QSO added %s on %s/%s (%s)", qso["callsign"], qso["band"], qso["mode"], qso["contest"])
        return {"status": "ok", "qso": qso}

    @app.delete("/api/hamlog/qsos/{qso_id}")
    async def delete_hamlog_qso(qso_id: str):
        ok = await db.delete_qso(qso_id)
        if ok:
            await router.broadcast_ws_event("qso_deleted", {"id": qso_id})
        return {"status": "ok" if ok else "not_found"}

    @app.patch("/api/hamlog/qsos/{qso_id}")
    async def update_hamlog_qso(qso_id: str, request: Request):
        from fastapi import HTTPException
        body = await request.json()
        qso = await db.update_qso(qso_id, body)
        if qso is None:
            raise HTTPException(status_code=404, detail="QSO not found")
        await router.broadcast_ws_event("qso_updated", {"qso": qso})
        return {"status": "ok", "qso": qso}

    @app.get("/api/hamlog/stations")
    async def get_hamlog_stations():
        return {"stations": await db.get_stations()}

    @app.post("/api/hamlog/stations")
    async def upsert_hamlog_station(request: Request):
        data = await request.json()
        sid  = data.get("station_id", "")[:64]
        op   = data.get("operator", "")[:16].upper()
        band = data.get("band", "20M")[:8]
        mode = data.get("mode", "PH")[:8]
        if not sid:
            return {"error": "station_id required"}
        st = await db.upsert_station(sid, op, band, mode)
        await router.broadcast_ws_event("hamlog_station", st)
        return {"status": "ok", "station": st}

    @app.get("/api/hamlog/chat")
    async def get_hamlog_chat(since_id: int = 0, limit: int = 200):
        msgs = await db.get_chat_msgs(since_id=since_id, limit=limit)
        return {"messages": msgs}

    @app.post("/api/hamlog/chat")
    async def send_hamlog_chat(request: Request):
        data = await request.json()
        sid  = data.get("station_id", "")[:64]
        op   = data.get("operator", "?")[:16].upper()
        text = data.get("text", "").strip()[:300]
        if not text:
            return {"error": "text required"}
        msg = await db.save_chat_msg(sid, op, text)
        await router.broadcast_ws_event("hamlog_chat", msg)
        return {"status": "ok", "message": msg}

    @app.get("/api/hamlog/export/{fmt}")
    async def export_hamlog(fmt: str, contest: str | None = None, bonuses: str | None = None):
        import json as _json
        from ech.core.hamlog import format_adif, format_cabrillo, format_pota_csv, format_sota_csv
        qsos = await db.get_qsos(contest=contest, limit=10000)
        cfg  = _hamlog_config(_load_raw_config())
        if contest:
            cfg["contest"] = contest

        bonus_dict: dict = {}
        if bonuses:
            try:
                bonus_dict = _json.loads(bonuses)
            except Exception:
                pass

        fmt = fmt.lower()
        if fmt == "adif":
            content = format_adif(qsos, cfg)
            media   = "text/plain"
            fname   = f"hamlog_{contest or 'all'}.adi"
        elif fmt == "cabrillo":
            content = format_cabrillo(qsos, cfg, bonus_dict or None)
            media   = "text/plain"
            fname   = f"hamlog_{contest or 'all'}.cbr"
        elif fmt == "pota":
            content = format_pota_csv(qsos, cfg)
            media   = "text/csv"
            fname   = "pota_log.csv"
        elif fmt == "sota":
            content = format_sota_csv(qsos, cfg)
            media   = "text/csv"
            fname   = "sota_log.csv"
        else:
            from fastapi import HTTPException
            raise HTTPException(status_code=400, detail=f"Unknown format: {fmt}")

        return Response(
            content=content,
            media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.post("/api/hamlog/upload/{service}")
    async def upload_hamlog(service: str, request: Request):
        from ech.core import hamlog as hl
        data    = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        contest = data.get("contest") or request.query_params.get("contest")
        qsos    = await db.get_qsos(contest=contest, limit=10000)
        if not qsos:
            return {"status": "error", "detail": "No QSOs to upload"}
        cfg  = _hamlog_config(_load_raw_config())
        if contest:
            cfg["contest"] = contest

        service = service.lower()
        if service == "qrz":
            result = await hl.upload_qrz(qsos, cfg)
        elif service == "clublog":
            result = await hl.upload_clublog(qsos, cfg)
        elif service == "pota":
            result = await hl.upload_pota(qsos, cfg)
        elif service == "sota":
            result = await hl.upload_sota(qsos, cfg)
        else:
            return {"status": "error", "detail": f"Unknown service: {service}"}

        if result["status"] == "ok":
            for q in qsos:
                await db.mark_qso_uploaded(q["id"], service)
            log.info("Ham log: uploaded %d QSOs to %s", len(qsos), service)
        return result

    @app.post("/api/hamlog/import")
    async def import_hamlog(request: Request):
        from ech.core.hamlog import import_from_messages
        data    = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        contest = data.get("contest", "GENERAL")
        # Pull recent messages (last 7 days)
        from datetime import datetime, timezone, timedelta
        since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        messages = await db.get_messages(limit=2000, since=since)
        cfg = _hamlog_config(_load_raw_config())
        cfg["contest"] = contest
        new_qsos = import_from_messages(messages, cfg)
        # Deduplicate against existing — skip if same callsign+band+mode already in log
        existing = await db.get_qsos(contest=contest, limit=10000)
        existing_keys = {(q["callsign"], q["band"], q["mode"]) for q in existing}
        added = 0
        for qso in new_qsos:
            key = (qso["callsign"], qso["band"], qso["mode"])
            if key not in existing_keys:
                await db.save_qso(qso)
                await router.broadcast_ws_event("qso", qso)
                existing_keys.add(key)
                added += 1
        return {"status": "ok", "added": added, "skipped": len(new_qsos) - added}

    @app.post("/api/hamlog/import/file")
    async def import_hamlog_file(request: Request):
        """Import QSOs from an uploaded ADIF, Cabrillo, or CSV file."""
        from fastapi import HTTPException as _HE
        form = await request.form()
        file_obj = form.get("file")
        fmt      = str(form.get("format", "adif")).lower().strip()
        contest  = str(form.get("contest", "GENERAL")).strip() or "GENERAL"

        if not file_obj or not hasattr(file_obj, "read"):
            raise _HE(status_code=400, detail="No file provided")

        content = await file_obj.read()
        try:
            text = content.decode("utf-8", errors="replace")
        except Exception:
            text = content.decode("latin-1", errors="replace")

        from ech.core.hamlog import (
            parse_adif_file, adif_to_ech_qso,
            parse_cabrillo_file, cabrillo_to_ech_qso,
            parse_csv_file, csv_to_ech_qso,
        )

        if fmt == "adif":
            raw  = parse_adif_file(text)
            conv = lambda r: adif_to_ech_qso(r, contest)
        elif fmt == "cabrillo":
            raw  = parse_cabrillo_file(text)
            conv = lambda r: cabrillo_to_ech_qso(r, contest)
        elif fmt == "csv":
            raw  = parse_csv_file(text)
            conv = lambda r: csv_to_ech_qso(r, contest)
        else:
            raise _HE(status_code=400, detail=f"Unknown format: {fmt!r} — use adif/cabrillo/csv")

        parsed = [q for r in raw if (q := conv(r))]

        # Deduplicate: same callsign + band + mode + UTC date
        existing = await db.get_qsos(limit=50000)
        existing_keys = {
            (q["callsign"], q["band"], q["mode"], (q["timestamp"] or "")[:10])
            for q in existing
        }
        added = skipped = 0
        for qso in parsed:
            key = (qso["callsign"], qso["band"], qso["mode"], (qso["timestamp"] or "")[:10])
            if key not in existing_keys:
                await db.save_qso(qso)
                await router.broadcast_ws_event("qso", qso)
                existing_keys.add(key)
                added += 1
            else:
                skipped += 1

        log.info("hamlog import: fmt=%s parsed=%d added=%d skipped=%d contest=%s",
                 fmt, len(parsed), added, skipped, contest)
        return {"status": "ok", "added": added, "skipped": skipped, "parsed": len(parsed)}

    def _freq_to_band(khz: float) -> str:
        if khz < 2000:   return "160m"
        if khz < 4000:   return "80m"
        if khz < 5500:   return "60m"
        if khz < 7500:   return "40m"
        if khz < 11000:  return "30m"
        if khz < 15000:  return "20m"
        if khz < 18500:  return "17m"
        if khz < 21500:  return "15m"
        if khz < 25000:  return "12m"
        if khz < 30000:  return "10m"
        if khz < 60000:  return "6m"
        if khz < 150000: return "2m"
        return ""

    _local_spots: list[dict] = []   # in-process store; clears on restart

    @app.get("/api/dx/spots")
    async def get_dx_spots(band: str | None = None, limit: int = 75):
        import httpx as _hx
        url = f"https://www.dxsummit.fi/api/v1/spots?limit={min(limit,200)}"
        if band:
            url += f"&band={band.lower().replace('m','m')}"
        try:
            async with _hx.AsyncClient(timeout=10) as client:
                r = await client.get(url, headers={"User-Agent": identity.user_agent()})
            remote = r.json() if r.status_code == 200 else []
        except Exception:
            remote = []
        # Prepend our locally submitted spots (newest first)
        band_filter = (band or "").lower().replace("m", "m")
        local = [s for s in reversed(_local_spots)
                 if not band_filter or s.get("band", "").lower() == band_filter]
        spots = local + remote
        return {"spots": spots, "error": None}

    @app.post("/api/dx/spots")
    async def submit_dx_spot(request: Request):
        from datetime import datetime as _dt, timezone as _tz
        body = await request.json()
        dx   = (body.get("dx") or "").upper().strip()
        freq = (body.get("freq") or "").strip()
        spotter = (body.get("spotter") or "").upper().strip()
        comment = (body.get("comment") or "").strip()[:80]
        if not dx or not freq:
            return {"error": "dx and freq required"}
        try:
            freq_khz = float(freq)
        except ValueError:
            return {"error": "freq must be numeric kHz"}
        band = _freq_to_band(freq_khz)
        spot = {
            "dx_call":     dx,
            "callsign":    spotter,
            "freq":        freq,
            "band":        band,
            "info":        comment,
            "time":        _dt.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source":      "local",
        }
        _local_spots.append(spot)
        if len(_local_spots) > 200:
            _local_spots.pop(0)
        return {"status": "ok", "spot": spot}

    @app.get("/api/callsign/{cs}")
    async def lookup_callsign(cs: str):
        import httpx as _hx
        import re
        cs = cs.upper().strip()
        if not re.match(r'^[A-Z0-9]{3,10}$', cs):
            return {"error": "invalid callsign"}

        us_prefix = re.match(r'^[WKNA][A-Z0-9]', cs)

        async def try_callook(call):
            async with _hx.AsyncClient(timeout=8) as client:
                r = await client.get(f"https://callook.info/api/{call}/json",
                                     headers={"User-Agent": identity.user_agent()})
            if r.status_code != 200:
                return None
            d = r.json()
            if d.get("status") != "VALID":
                return None
            cur = d.get("current", {})
            addr = cur.get("address", {})
            loc  = cur.get("location", {})
            name_raw = cur.get("name", "")
            # FCC stores "LASTNAME, FIRSTNAME" or just club name
            if "," in name_raw:
                parts = [p.strip().title() for p in name_raw.split(",", 1)]
                fname = parts[1] if len(parts) > 1 else ""
                lname = parts[0]
                full_name = f"{fname} {lname}".strip()
            else:
                full_name = name_raw.title()
            line2 = addr.get("line2", "")
            state = ""
            if line2:
                m2 = re.search(r',\s*([A-Z]{2})\s', line2)
                if m2:
                    state = m2.group(1)
            return {
                "call":    call,
                "name":    full_name,
                "state":   state,
                "country": "USA",
                "county":  "",
                "grid":    loc.get("gridsquare", ""),
                "lat":     loc.get("latitude", ""),
                "lon":     loc.get("longitude", ""),
                "source":  "callook.info",
            }

        async def try_hamdb(call):
            async with _hx.AsyncClient(timeout=8) as client:
                r = await client.get(f"https://api.hamdb.org/v1/{call}/json/ech-logger",
                                     headers={"User-Agent": identity.user_agent()})
            if r.status_code != 200:
                return None
            d = r.json().get("hamdb", {}).get("callsign", {})
            if not d or d.get("call", "").upper() != call:
                return None
            fname = d.get("fname", "").strip().title()
            lname = d.get("name", "").strip().title()
            full  = f"{fname} {lname}".strip() if fname or lname else ""
            return {
                "call":    call,
                "name":    full,
                "state":   d.get("state", ""),
                "country": d.get("country", ""),
                "county":  d.get("county", ""),
                "grid":    d.get("grid", ""),
                "lat":     d.get("lat", ""),
                "lon":     d.get("lon", ""),
                "source":  "hamdb.org",
            }

        try:
            result = None
            if us_prefix:
                result = await try_callook(cs)
            if result is None:
                result = await try_hamdb(cs)
            if result is None and us_prefix:
                result = await try_hamdb(cs)
            if result is None:
                return {"error": f"callsign {cs} not found"}
            result["error"] = None
            return result
        except Exception as e:
            return {"error": str(e)}

    @app.get("/api/propagation")
    async def get_propagation():
        import re
        import httpx as _hx
        try:
            async with _hx.AsyncClient(timeout=12) as client:
                r = await client.get("https://www.hamqsl.com/solarxml.php",
                                     headers={"User-Agent": identity.user_agent()})
            text = r.text

            def tag(*names, default=""):
                for name in names:
                    m = re.search(
                        rf"<{re.escape(name)}[^>]*>\s*([^<]*?)\s*</{re.escape(name)}>",
                        text, re.IGNORECASE
                    )
                    if m and m.group(1).strip():
                        return m.group(1).strip()
                return default

            bands = {}
            # Try both formats: <band...><condition>X</condition></band>
            #                   <band...>X</band>
            for pat in [
                r'<band\s+[^>]*name="([^"]+)"[^>]*time="([^"]+)"[^>]*>\s*<condition>\s*([^<]+?)\s*</condition>',
                r'<band\s+[^>]*time="([^"]+)"[^>]*name="([^"]+)"[^>]*>\s*<condition>\s*([^<]+?)\s*</condition>',
                r'<band\s+[^>]*name="([^"]+)"[^>]*time="([^"]+)"[^>]*>\s*([A-Za-z][^<]*?)\s*</band>',
                r'<band\s+[^>]*time="([^"]+)"[^>]*name="([^"]+)"[^>]*>\s*([A-Za-z][^<]*?)\s*</band>',
            ]:
                for m in re.finditer(pat, text, re.DOTALL | re.IGNORECASE):
                    g1, g2, g3 = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
                    # First two patterns: g1=name, g2=time; swapped patterns: g1=time, g2=name
                    if pat.startswith(r'<band\s+[^>]*name'):
                        bname, btime, cond = g1, g2, g3
                    else:
                        btime, bname, cond = g1, g2, g3
                    if bname not in bands:
                        bands[bname] = {}
                    bands[bname][btime] = cond
                if bands:
                    break

            return {
                "sfi":         tag("SFI", "solarflux"),
                "sunspots":    tag("sunspots"),
                "aindex":      tag("aindex"),
                "kindex":      tag("kindex"),
                "xray":        tag("xray"),
                "geomagfield": tag("geomagfield"),
                "signalnoise": tag("signalnoise"),
                "solarwind":   tag("solarwind"),
                "created":     tag("created", "updated"),
                "bands":       bands,
                "error":       None,
            }
        except Exception as e:
            return {"error": str(e), "bands": {}}

    return app

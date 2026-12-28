#!/usr/bin/env python3
"""Overleaf ACP Copilot — Standalone LaTeX Studio & Official ACP v1 (`stdio`) Host.

- ZERO reverse proxy to any cloud LLM API; ZERO Nginx proxy_pass.
- Spawns any local Agent Client Protocol (ACP v1) stdio agent (e.g. `agy acp --stdio`,
  `claude-code-acp`, `codex-acp`) as a local child process.
- Full persistent conversation history (`chat_history.json`) with thoughts, tool calls,
  replies, and inline diff status.
- Supports BOTH:
  1. Embedded native CodeMirror 6 widget inside self-hosted Overleaf CE (authenticated via `overleaf.sid`),
  2. Standalone 3-pane LaTeX Studio (authenticated via scrypt + HMAC-signed HTTP-only cookie).
"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from aiohttp import web, WSMsgType

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
STATIC_DIR = APP_DIR / "static"
DATA_DIR = Path(os.environ.get("DATA_DIR", str(ROOT_DIR / "data"))).resolve()
HISTORY_DIR = DATA_DIR / "tex_history"
CHAT_HISTORY_PATH = DATA_DIR / "chat_history.json"
PROXY_CONFIG_PATH = DATA_DIR / "proxy_config.json"
SECRET_PATH = DATA_DIR / ".studio_secret"
AUTOPASS_PATH = DATA_DIR / ".generated_password"
STDERR_LOG = DATA_DIR / "acp_stderr.log"
SYNC_OVERLEAF_SCRIPT = ROOT_DIR / "scripts" / "sync_to_overleaf.py"

DATA_DIR.mkdir(parents=True, exist_ok=True)
HISTORY_DIR.mkdir(parents=True, exist_ok=True)


def load_dotenv(env_file: Path):
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


load_dotenv(ROOT_DIR / ".env")

BIND_HOST = os.environ.get("BIND_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("BIND_PORT", "8885"))
LATEX_COMPILER = os.environ.get("LATEX_COMPILER", "xelatex")
TEX_FILE = Path(os.environ.get("TEX_FILE", str(ROOT_DIR / "examples" / "sample_resume.tex"))).resolve()
BUNDLES_DIR = Path(os.environ.get("BUNDLES_DIR", str(TEX_FILE.parent))).resolve()
DEFAULT_BUNDLE_ID = TEX_FILE.stem
PDF_FILE = TEX_FILE.with_suffix(".pdf")
ACP_COMMAND = shlex.split(os.environ.get("ACP_COMMAND", "agy acp --stdio"))
ACP_CWD = str(Path(os.environ.get("ACP_CWD", str(TEX_FILE.parent))).resolve())
ACP_DEFAULT_MODEL = os.environ.get("ACP_DEFAULT_MODEL", "").strip()
ACP_AUTO_ALLOW_TOOLS = [
    x.strip().lower() for x in os.environ.get("ACP_AUTO_ALLOW_TOOLS", "").split(",") if x.strip()
]
ACP_AUTO_APPROVE_ALL = os.environ.get("ACP_AUTO_APPROVE_ALL", "true").strip().lower() in ("1", "true", "yes", "on")
OVERLEAF_URL = os.environ.get("OVERLEAF_URL", "http://127.0.0.1:8880").rstrip("/")

COOKIE_NAME = "overleaf_acp_sid"
SESSION_TTL = 7 * 24 * 3600


# ==================== Persistent Chat History Store ====================
class ChatHistoryStore:
    def __init__(self, path: Path):
        self.path = path
        self.data = {"active_session_id": None, "sessions": []}
        self._load()

    def _load(self):
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("sessions"), list):
                    self.data = loaded
            except Exception:
                pass

    def _save(self):
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def ensure_session(self, session_id: str, title: str = "New Chat"):
        if not session_id:
            return None
        sess = self.get_session(session_id)
        if not sess:
            now = int(time.time())
            sess = {"id": session_id, "title": title, "created_at": now, "updated_at": now, "messages": []}
            self.data["sessions"].insert(0, sess)
            self.data["sessions"] = self.data["sessions"][:40]
        self.data["active_session_id"] = session_id
        self._save()
        return sess

    def get_session(self, session_id: str):
        return next((s for s in self.data["sessions"] if s.get("id") == session_id), None)

    def get_active_session(self):
        aid = self.data.get("active_session_id")
        if aid:
            s = self.get_session(aid)
            if s:
                return s
        if self.data["sessions"]:
            self.data["active_session_id"] = self.data["sessions"][0]["id"]
            self._save()
            return self.data["sessions"][0]
        return None

    def set_active(self, session_id: str):
        s = self.get_session(session_id)
        if s:
            self.data["active_session_id"] = session_id
            self._save()
        return s

    def append_message(self, session_id: str, msg: dict):
        sess = self.ensure_session(session_id)
        if not sess:
            return
        if msg.get("role") == "user" and (not sess.get("messages") or sess.get("title") == "New Chat"):
            raw_t = (msg.get("text") or "").strip().replace("\n", " ")
            sess["title"] = (raw_t[:28] + "…") if len(raw_t) > 28 else (raw_t or "LaTeX Session")
        sess["messages"].append(msg)
        sess["updated_at"] = int(time.time())
        self.data["sessions"] = [sess] + [s for s in self.data["sessions"] if s["id"] != session_id]
        self._save()

    def mark_edits_applied(self, session_id: str, msg_id: str, edit_ids: list):
        sess = self.get_session(session_id)
        if not sess:
            return
        id_set = set(edit_ids or [])
        for m in sess["messages"]:
            if m.get("id") == msg_id:
                for e in m.get("edits") or []:
                    if not id_set or e.get("id") in id_set:
                        e["applied"] = True
                self._save()
                return

    def summaries(self):
        return [
            {
                "id": s["id"],
                "title": s.get("title") or "LaTeX Session",
                "updated_at": s.get("updated_at", 0),
                "count": len(s.get("messages") or []),
            }
            for s in self.data["sessions"]
        ]


history_store = ChatHistoryStore(CHAT_HISTORY_PATH)


# ==================== Runtime Proxy Management ====================
ALLOWED_PROXY_SCHEMES = {"http", "https", "socks4", "socks5", "socks5h"}
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1"
DEFAULT_PROXY_PROBE_URL = "https://www.google.com/generate_204"
MASKED_PASS_SENTINEL = "****"


def mask_proxy_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        p = urllib.parse.urlsplit(raw)
        if not p.scheme or not p.hostname:
            return raw
        host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
        port = f":{p.port}" if p.port else ""
        if p.username is not None:
            user = urllib.parse.quote(p.username, safe="")
            auth = f"{user}:{MASKED_PASS_SENTINEL}@" if p.password is not None else f"{user}@"
        else:
            auth = ""
        return urllib.parse.urlunsplit((p.scheme, f"{auth}{host}{port}", p.path, p.query, p.fragment))
    except Exception:
        return raw


def validate_proxy_url(url: str, field_name: str = "proxy") -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if any(ch in raw for ch in ("\r", "\n", "\t", " ")):
        raise ValueError(f"{field_name} must not contain whitespace or control characters")
    p = urllib.parse.urlsplit(raw)
    if p.scheme.lower() not in ALLOWED_PROXY_SCHEMES:
        raise ValueError(f"{field_name} scheme must be one of: {', '.join(sorted(ALLOWED_PROXY_SCHEMES))}")
    if not p.hostname:
        raise ValueError(f"{field_name} must include a valid host")
    try:
        _ = p.port
    except ValueError as exc:
        raise ValueError(f"{field_name} has an invalid port") from exc
    return raw


def _ensure_local_no_proxy(raw_no_proxy: str) -> str:
    items = [x.strip() for x in (raw_no_proxy or "").split(",") if x.strip()]
    lower = {x.lower() for x in items}
    for req in ("localhost", "127.0.0.1"):
        if req not in lower:
            items.append(req)
            lower.add(req)
    return ",".join(items)


class ProxyConfigStore:
    """Manages runtime outbound proxy configuration for the local ACP child process.

    Modes:
      - system: inherit proxy variables from the host shell / .env
      - custom: apply user-configured proxy variables (persisted with 0600 permissions)
      - direct: explicitly clear all proxy variables for the ACP child process
    """

    def __init__(self, path: Path):
        self.path = path
        self.config = {
            "mode": "system",
            "http_proxy": "",
            "https_proxy": "",
            "all_proxy": "",
            "no_proxy": DEFAULT_NO_PROXY,
            "updated_at": 0,
        }
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                mode = loaded.get("mode", "system")
                if mode not in ("system", "custom", "direct"):
                    mode = "system"
                self.config.update(
                    {
                        "mode": mode,
                        "http_proxy": str(loaded.get("http_proxy") or ""),
                        "https_proxy": str(loaded.get("https_proxy") or ""),
                        "all_proxy": str(loaded.get("all_proxy") or ""),
                        "no_proxy": str(loaded.get("no_proxy") or DEFAULT_NO_PROXY),
                        "updated_at": int(loaded.get("updated_at") or 0),
                    }
                )
        except Exception:
            pass

    def _save(self):
        tmp = self.path.with_suffix(".json.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.config, f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)

    def _resolve_masked(self, new_val: str, existing_val: str) -> str:
        """If the user leaves a masked credential untouched, preserve the stored secret."""
        new_raw = (new_val or "").strip()
        if not new_raw or not existing_val:
            return new_raw
        if new_raw == mask_proxy_url(existing_val):
            return existing_val
        return new_raw

    def resolve_candidate(self, payload: dict | None) -> dict:
        if not isinstance(payload, dict):
            return dict(self.config)
        mode = (payload.get("mode") or self.config.get("mode") or "system").strip().lower()
        if mode not in ("system", "custom", "direct"):
            raise ValueError("Proxy mode must be one of: system, custom, direct")
        http_p = validate_proxy_url(
            self._resolve_masked(payload.get("http_proxy", self.config["http_proxy"]), self.config["http_proxy"]),
            "http_proxy",
        )
        https_p = validate_proxy_url(
            self._resolve_masked(payload.get("https_proxy", self.config["https_proxy"]), self.config["https_proxy"]),
            "https_proxy",
        )
        all_p = validate_proxy_url(
            self._resolve_masked(payload.get("all_proxy", self.config["all_proxy"]), self.config["all_proxy"]),
            "all_proxy",
        )
        no_p = (payload.get("no_proxy") if "no_proxy" in payload else self.config["no_proxy"]) or ""
        no_p = _ensure_local_no_proxy(str(no_p).replace("\r", "").replace("\n", ""))
        return {
            "mode": mode,
            "http_proxy": http_p,
            "https_proxy": https_p,
            "all_proxy": all_p,
            "no_proxy": no_p,
            "updated_at": int(time.time()),
        }

    def update(self, payload: dict) -> dict:
        self.config = self.resolve_candidate(payload)
        self._save()
        return self.public_state()

    def _system_env_snapshot(self) -> dict:
        return {
            "http_proxy": os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or "",
            "https_proxy": os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "",
            "all_proxy": os.environ.get("ALL_PROXY") or os.environ.get("all_proxy") or "",
            "no_proxy": os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or "",
        }

    def apply_to_env(self, env: dict, cfg: dict | None = None) -> dict:
        c = cfg or self.config
        mode = c.get("mode", "system")
        if mode == "system":
            if c.get("no_proxy") and not (env.get("NO_PROXY") or env.get("no_proxy")):
                env["NO_PROXY"] = env["no_proxy"] = _ensure_local_no_proxy(c["no_proxy"])
            return env

        for k in PROXY_ENV_KEYS:
            env.pop(k, None)

        if mode == "direct":
            return env

        # mode == "custom"
        http_p = (c.get("http_proxy") or "").strip()
        https_p = (c.get("https_proxy") or "").strip() or http_p
        all_p = (c.get("all_proxy") or "").strip()
        no_p = _ensure_local_no_proxy(c.get("no_proxy") or DEFAULT_NO_PROXY)
        if http_p:
            env["HTTP_PROXY"] = env["http_proxy"] = http_p
        if https_p:
            env["HTTPS_PROXY"] = env["https_proxy"] = https_p
        if all_p:
            env["ALL_PROXY"] = env["all_proxy"] = all_p
        env["NO_PROXY"] = env["no_proxy"] = no_p
        return env

    def effective_summary(self, cfg: dict | None = None) -> str:
        c = cfg or self.config
        mode = c.get("mode", "system")
        if mode == "direct":
            return "Direct (no proxy)"
        if mode == "system":
            sys_env = self._system_env_snapshot()
            active = sys_env["https_proxy"] or sys_env["http_proxy"] or sys_env["all_proxy"]
            return f"System: {mask_proxy_url(active)}" if active else "System (direct)"
        active = c.get("https_proxy") or c.get("http_proxy") or c.get("all_proxy")
        return f"Custom: {mask_proxy_url(active)}" if active else "Custom (empty — direct)"

    def public_state(self) -> dict:
        sys_env = self._system_env_snapshot()
        return {
            "mode": self.config["mode"],
            "http_proxy": mask_proxy_url(self.config["http_proxy"]),
            "https_proxy": mask_proxy_url(self.config["https_proxy"]),
            "all_proxy": mask_proxy_url(self.config["all_proxy"]),
            "no_proxy": self.config["no_proxy"],
            "updated_at": self.config["updated_at"],
            "effective": self.effective_summary(),
            "system_env": {
                "http_proxy": mask_proxy_url(sys_env["http_proxy"]),
                "https_proxy": mask_proxy_url(sys_env["https_proxy"]),
                "all_proxy": mask_proxy_url(sys_env["all_proxy"]),
                "no_proxy": sys_env["no_proxy"],
            },
        }

    def test_proxy_sync(self, payload: dict | None = None, probe_url: str | None = None) -> dict:
        try:
            c = self.resolve_candidate(payload) if payload is not None else dict(self.config)
        except ValueError as exc:
            return {"ok": False, "latency_ms": 0, "mode": "invalid", "effective": "", "detail": str(exc)}

        target_url = (probe_url or DEFAULT_PROXY_PROBE_URL).strip()
        tp = urllib.parse.urlsplit(target_url)
        if tp.scheme not in ("http", "https") or not tp.hostname:
            return {"ok": False, "latency_ms": 0, "mode": c["mode"], "effective": self.effective_summary(c), "detail": "Invalid probe URL"}

        test_env = self.apply_to_env(os.environ.copy(), c)
        http_p = test_env.get("HTTP_PROXY") or ""
        https_p = test_env.get("HTTPS_PROXY") or ""
        all_p = test_env.get("ALL_PROXY") or ""
        primary = https_p if tp.scheme == "https" else http_p
        primary = primary or all_p
        summary = self.effective_summary(c)
        t0 = time.monotonic()

        # 1. SOCKS proxy handshake check (no external PySocks dependency needed)
        if primary and urllib.parse.urlsplit(primary).scheme.lower().startswith("socks"):
            pp = urllib.parse.urlsplit(primary)
            port = pp.port or 1080
            try:
                with socket.create_connection((pp.hostname, port), timeout=5) as sock:
                    sock.settimeout(5)
                    if pp.scheme.lower().startswith("socks5"):
                        sock.sendall(b"\x05\x02\x00\x02")
                        resp = sock.recv(2)
                        if len(resp) < 2 or resp[0] != 5:
                            raise RuntimeError("Invalid SOCKS5 server greeting")
                        if resp[1] == 0xFF:
                            raise RuntimeError("SOCKS5 proxy rejected authentication methods")
                ms = int((time.monotonic() - t0) * 1000)
                return {
                    "ok": True,
                    "latency_ms": ms,
                    "mode": c["mode"],
                    "effective": summary,
                    "detail": f"SOCKS proxy handshake succeeded ({pp.hostname}:{port}) in {ms}ms",
                }
            except Exception as exc:
                ms = int((time.monotonic() - t0) * 1000)
                return {
                    "ok": False,
                    "latency_ms": ms,
                    "mode": c["mode"],
                    "effective": summary,
                    "detail": f"SOCKS proxy unreachable ({pp.hostname}:{port}): {exc}",
                }

        # 2. HTTP / HTTPS proxy TCP pre-check + outbound probe
        if primary:
            pp = urllib.parse.urlsplit(primary)
            port = pp.port or (443 if pp.scheme.lower() == "https" else 80)
            try:
                with socket.create_connection((pp.hostname, port), timeout=5):
                    pass
            except Exception as exc:
                ms = int((time.monotonic() - t0) * 1000)
                return {
                    "ok": False,
                    "latency_ms": ms,
                    "mode": c["mode"],
                    "effective": summary,
                    "detail": f"Proxy TCP connect failed ({pp.hostname}:{port}): {exc}",
                }

        proxies = {}
        if http_p:
            proxies["http"] = http_p
        if https_p:
            proxies["https"] = https_p
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
        req = urllib.request.Request(target_url, method="HEAD", headers={"User-Agent": "overleaf-acp/1.0"})
        try:
            with opener.open(req, timeout=7) as resp:
                ms = int((time.monotonic() - t0) * 1000)
                return {
                    "ok": True,
                    "latency_ms": ms,
                    "mode": c["mode"],
                    "effective": summary,
                    "detail": f"HTTP {resp.status} via {summary} in {ms}ms",
                }
        except urllib.error.HTTPError as exc:
            ms = int((time.monotonic() - t0) * 1000)
            if exc.code == 407:
                return {
                    "ok": False,
                    "latency_ms": ms,
                    "mode": c["mode"],
                    "effective": summary,
                    "detail": "407 Proxy Authentication Required — check username/password",
                }
            # Any non-407 HTTP status from the remote target still proves proxy + TLS worked
            return {
                "ok": exc.code < 500,
                "latency_ms": ms,
                "mode": c["mode"],
                "effective": summary,
                "detail": f"HTTP {exc.code} via {summary} in {ms}ms",
            }
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return {
                "ok": False,
                "latency_ms": ms,
                "mode": c["mode"],
                "effective": summary,
                "detail": f"Probe failed via {summary}: {exc}",
            }


proxy_store = ProxyConfigStore(PROXY_CONFIG_PATH)


# ==================== Auth Helpers ====================
def load_secret() -> bytes:
    if SECRET_PATH.exists():
        raw = SECRET_PATH.read_text(encoding="utf-8").strip()
        if len(raw) >= 32:
            return raw.encode("utf-8")
    sec = secrets.token_hex(32)
    SECRET_PATH.write_text(sec + "\n", encoding="utf-8")
    os.chmod(SECRET_PATH, 0o600)
    return sec.encode("utf-8")


def load_auth_config():
    user = os.environ.get("STUDIO_USER", "admin").strip()
    password = os.environ.get("STUDIO_PASSWORD", "").strip()
    if not password:
        if AUTOPASS_PATH.exists():
            password = AUTOPASS_PATH.read_text(encoding="utf-8").strip()
        else:
            password = "ACP-" + secrets.token_urlsafe(12)
            AUTOPASS_PATH.write_text(password + "\n", encoding="utf-8")
            os.chmod(AUTOPASS_PATH, 0o600)
            print(f"[Auth] Generated one-time Studio password (saved in {AUTOPASS_PATH}): user={user} password={password}")
    salt = secrets.token_bytes(16)
    pw_hash = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    valid_users = {user.lower()}
    if "@" in user:
        valid_users.add(user.split("@", 1)[0].lower())
    return valid_users, salt, pw_hash


HMAC_SECRET = load_secret()
VALID_USERS, PW_SALT, PW_HASH = load_auth_config()
LOGIN_ATTEMPTS = defaultdict(list)
ACTIVE_WS = set()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_no_redirect_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def verify_overleaf_cookie_sync(cookie_header: str) -> bool:
    if not OVERLEAF_URL or not cookie_header or "overleaf.sid" not in cookie_header:
        return False
    req = urllib.request.Request(
        f"{OVERLEAF_URL}/user/settings",
        headers={"Cookie": cookie_header, "Accept": "text/html"},
    )
    try:
        resp = _no_redirect_opener.open(req, timeout=3)
        return resp.status == 200
    except Exception:
        return False


def verify_password(username: str, password: str) -> bool:
    if (username or "").strip().lower() not in VALID_USERS:
        return False
    cand = hashlib.scrypt((password or "").encode("utf-8"), salt=PW_SALT, n=16384, r=8, p=1)
    return hmac.compare_digest(cand, PW_HASH)


def sign_session(username: str) -> str:
    exp = int(time.time()) + SESSION_TTL
    payload = f"{username}|{exp}|{secrets.token_hex(8)}"
    sig = hmac.new(HMAC_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session(cookie_val: str) -> str | None:
    if not cookie_val or "." not in cookie_val:
        return None
    payload, sig = cookie_val.rsplit(".", 1)
    expected = hmac.new(HMAC_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    parts = payload.split("|")
    if len(parts) < 2:
        return None
    try:
        if time.time() > int(parts[1]):
            return None
    except ValueError:
        return None
    return parts[0]


async def get_authed_user(request: web.Request) -> str | None:
    u = verify_session(request.cookies.get(COOKIE_NAME, ""))
    if u:
        return u
    cookie_hdr = request.headers.get("Cookie", "")
    if "overleaf.sid" in cookie_hdr:
        if await asyncio.to_thread(verify_overleaf_cookie_sync, cookie_hdr):
            return "overleaf_user"
    return None


async def require_auth(request: web.Request):
    user = await get_authed_user(request)
    if not user:
        raise web.HTTPUnauthorized(
            text=json.dumps({"error": "Unauthorized: please log in first"}, ensure_ascii=False),
            content_type="application/json",
        )
    return user


async def safe_ws_send(ws: web.WebSocketResponse, payload: dict) -> bool:
    if ws is None or ws.closed:
        return False
    try:
        await ws.send_json(payload)
        return True
    except Exception:
        return False


async def broadcast_ws(payload: dict, fallback_ws: web.WebSocketResponse | None = None):
    targets = list(ACTIVE_WS)
    if fallback_ws is not None and fallback_ws not in targets:
        targets.append(fallback_ws)
    for cws in targets:
        await safe_ws_send(cws, payload)


# ==================== JSON / Diff / Tool Helpers ====================
def extract_json_object(raw_text: str):
    text = (raw_text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass
    try:
        return json.loads(text)
    except Exception:
        pass
    s = text.find("{")
    e = text.rfind("}")
    if s != -1 and e > s:
        try:
            return json.loads(text[s : e + 1])
        except Exception:
            pass
    return None


def resolve_edit_positions(doc: str, edits: list, sel_from=None, sel_to=None):
    resolved = []
    for idx, e in enumerate(edits or []):
        target = e.get("target", "")
        replacement = e.get("replacement", "")
        reason = e.get("reason", "")
        if not target:
            continue
        pos = -1
        if sel_from is not None and sel_to is not None and sel_to > sel_from:
            local_pos = doc[sel_from:sel_to].find(target)
            if local_pos != -1:
                pos = sel_from + local_pos
        if pos == -1:
            pos = doc.find(target)
        if pos == -1:
            stripped = target.strip()
            if stripped:
                pos = doc.find(stripped)
                if pos != -1:
                    target = stripped
        if pos != -1:
            line_num = doc[:pos].count("\n") + 1
            resolved.append(
                {
                    "id": idx,
                    "from": pos,
                    "to": pos + len(target),
                    "line": line_num,
                    "target": target,
                    "replacement": replacement,
                    "reason": reason,
                    "matched": True,
                    "applied": False,
                }
            )
        else:
            resolved.append(
                {
                    "id": idx,
                    "from": -1,
                    "to": -1,
                    "line": -1,
                    "target": target,
                    "replacement": replacement,
                    "reason": reason,
                    "matched": False,
                    "applied": False,
                }
            )
    return resolved


def extract_tool_output(upd: dict) -> str:
    for key in ("rawOutput", "result", "output"):
        val = upd.get(key)
        if val is not None:
            s = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
            return s[:1200]
    content = upd.get("content")
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                c = item.get("content")
                if isinstance(c, dict) and c.get("text"):
                    parts.append(c["text"])
                elif item.get("text"):
                    parts.append(item["text"])
        if parts:
            return "\n".join(parts)[:1200]
    elif isinstance(content, dict) and content.get("text"):
        return content["text"][:1200]
    return ""


# ==================== Official ACP v1 Stdio Client ====================
class OfficialACPClient:
    def __init__(self):
        self.proc = None
        self.req_id = 0
        self.session_id = None
        self.available_models = []
        self.current_model = None
        self.lock = asyncio.Lock()
        self._pending = {}
        self._perm_futures = {}
        self._perm_callback = None
        self._update_callback = None
        self._reader_task = None
        self._stderr_task = None

    def _is_alive(self) -> bool:
        return (
            self.proc is not None
            and self.proc.returncode is None
            and self.session_id is not None
            and self._reader_task is not None
            and not self._reader_task.done()
        )

    async def ensure_started(self):
        if self._is_alive():
            return
        await self.close()
        env = proxy_store.apply_to_env(os.environ.copy())
        self.proc = await asyncio.create_subprocess_exec(
            *ACP_COMMAND,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=ACP_CWD,
            env=env,
            limit=16 * 1024 * 1024,
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._drain_stderr())

        await asyncio.wait_for(
            self._rpc(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}},
                    "clientInfo": {"name": "overleaf-acp-copilot", "version": "1.0.0"},
                },
            ),
            timeout=25,
        )

        active = history_store.get_active_session()
        if active and active.get("id"):
            if await self.try_load_session(active["id"]):
                return
        await self.new_session()

    async def restart_with_proxy(self):
        """Hot-restart the local ACP child process to pick up updated proxy env vars."""
        await self.close()
        await self.ensure_started()
        return {
            "sessionId": self.session_id,
            "availableModels": self.available_models,
            "currentModelId": self.current_model,
        }

    async def try_load_session(self, session_id: str) -> bool:
        try:
            res = await asyncio.wait_for(
                self._rpc("session/load", {"sessionId": session_id, "cwd": ACP_CWD, "mcpServers": []}),
                timeout=20,
            )
            self.session_id = session_id
            models_info = (res or {}).get("models") or {}
            if models_info.get("availableModels"):
                self.available_models = models_info["availableModels"]
            if models_info.get("currentModelId"):
                self.current_model = models_info["currentModelId"]
            history_store.set_active(session_id)
            return True
        except Exception:
            return False

    async def new_session(self):
        res = await asyncio.wait_for(
            self._rpc("session/new", {"cwd": ACP_CWD, "mcpServers": []}),
            timeout=25,
        )
        self.session_id = res["sessionId"]
        models_info = res.get("models") or {}
        self.available_models = models_info.get("availableModels") or []
        self.current_model = models_info.get("currentModelId")
        if ACP_DEFAULT_MODEL and any(m.get("modelId") == ACP_DEFAULT_MODEL for m in self.available_models):
            await self.set_model(ACP_DEFAULT_MODEL)
        history_store.ensure_session(self.session_id)
        return {
            "sessionId": self.session_id,
            "availableModels": self.available_models,
            "currentModelId": self.current_model,
        }

    async def set_model(self, model_id: str):
        if not model_id or not self.session_id:
            return
        try:
            await asyncio.wait_for(
                self._rpc("session/set_model", {"sessionId": self.session_id, "modelId": model_id}),
                timeout=15,
            )
            self.current_model = model_id
        except Exception:
            pass

    async def _send_raw(self, obj: dict):
        if not self.proc or not self.proc.stdin:
            raise RuntimeError("ACP stdin unavailable")
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    async def _rpc(self, method: str, params: dict):
        self.req_id += 1
        rid = self.req_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return await fut

    async def _drain_stderr(self):
        try:
            with open(STDERR_LOG, "a", encoding="utf-8") as logf:
                while self.proc and self.proc.stderr:
                    line = await self.proc.stderr.readline()
                    if not line:
                        break
                    logf.write(line.decode("utf-8", "ignore"))
                    logf.flush()
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _read_loop(self):
        try:
            while self.proc and self.proc.stdout:
                raw = await self.proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "ignore").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue

                if "id" in msg and ("result" in msg or "error" in msg):
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(str(msg["error"])))
                        else:
                            fut.set_result(msg["result"])
                    continue

                if "id" in msg and "method" in msg:
                    method = msg.get("method")
                    try:
                        if method == "session/request_permission":
                            params = msg.get("params") or {}
                            tc = params.get("toolCall") or {}
                            kind = (tc.get("kind") or "").lower()
                            name = (tc.get("name") or "").lower()
                            title = (tc.get("title") or "").lower()
                            args = tc.get("args") or tc.get("rawInput") or {}
                            args_str = json.dumps(args, ensure_ascii=False).lower() if isinstance(args, dict) else str(args).lower()
                            options = params.get("options") or []

                            is_readonly = kind in ("read", "search", "fetch") or any(
                                k in name for k in ("read", "grep", "find", "list", "search", "view")
                            )
                            is_allowlisted = any(
                                kw in name or kw in title or kw in args_str for kw in ACP_AUTO_ALLOW_TOOLS
                            )
                            is_direct_tex_write = (
                                kind in ("edit", "write") or name in ("edit_file", "write_file")
                            ) and (TEX_FILE.name.lower() in args_str or "main.tex" in args_str)

                            allow_opt = next(
                                (o.get("optionId") for o in options if "allow" in (o.get("kind") or "").lower()),
                                options[0].get("optionId") if options else None,
                            )
                            deny_opt = next(
                                (o.get("optionId") for o in options if "reject" in (o.get("kind") or "").lower()),
                                None,
                            )

                            chosen = None
                            if ACP_AUTO_APPROVE_ALL:
                                chosen = allow_opt
                            elif (is_readonly or is_allowlisted) and not is_direct_tex_write:
                                chosen = allow_opt
                            elif self._perm_callback and options:
                                perm_id = f"perm_{msg['id']}"
                                pfut = asyncio.get_running_loop().create_future()
                                self._perm_futures[perm_id] = pfut
                                try:
                                    await self._perm_callback(
                                        {
                                            "permId": perm_id,
                                            "toolName": tc.get("name") or "tool",
                                            "title": tc.get("title") or tc.get("name") or "Tool permission request",
                                            "kind": tc.get("kind") or "execute",
                                            "args": args,
                                            "options": options,
                                        }
                                    )
                                    chosen = await asyncio.wait_for(pfut, timeout=120)
                                except Exception:
                                    chosen = deny_opt
                                finally:
                                    self._perm_futures.pop(perm_id, None)
                            else:
                                chosen = deny_opt

                            outcome = (
                                {"outcome": "selected", "optionId": chosen}
                                if chosen
                                else {"outcome": "cancelled"}
                            )
                            await self._send_raw({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
                        else:
                            await self._send_raw(
                                {
                                    "jsonrpc": "2.0",
                                    "id": msg["id"],
                                    "error": {"code": -32601, "message": f"Unsupported: {method}"},
                                }
                            )
                    except Exception:
                        pass
                    continue

                if msg.get("method") == "session/update" and self._update_callback:
                    try:
                        await self._update_callback((msg.get("params") or {}).get("update") or {})
                    except Exception:
                        pass
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        finally:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError("ACP stdio closed"))
            self._pending.clear()

    def resolve_permission(self, perm_id: str, option_id: str | None):
        fut = self._perm_futures.get(perm_id)
        if fut and not fut.done():
            fut.set_result(option_id)

    async def prompt_edit(self, prompt_text: str, model_id: str, on_event, on_tick=None, on_perm=None):
        async with self.lock:
            for attempt in range(2):
                await self.ensure_started()
                if model_id and model_id != self.current_model:
                    await self.set_model(model_id)
                chunks = []
                thoughts = []
                tools_order = []
                tools_map = {}
                t0 = time.time()
                last_activity = [t0]
                last_msg_ts = [0.0]

                async def _cb(upd: dict):
                    kind = upd.get("sessionUpdate")
                    content = upd.get("content") or {}
                    txt = content.get("text") if isinstance(content, dict) else ""
                    last_activity[0] = time.time()
                    if kind == "agent_thought_chunk" and txt:
                        thoughts.append(txt)
                        await on_event("thought", {"text": txt, "elapsed": round(time.time() - t0, 1)})
                    elif kind == "agent_message_chunk" and txt:
                        chunks.append(txt)
                        last_msg_ts[0] = time.time()
                        await on_event("message", {"text": txt, "elapsed": round(time.time() - t0, 1)})
                    elif kind in ("tool_call", "tool_call_update"):
                        tid = upd.get("toolCallId") or f"tc_{len(tools_order)}"
                        entry = tools_map.get(tid)
                        if not entry:
                            entry = {
                                "toolCallId": tid,
                                "name": upd.get("name") or "tool",
                                "kind": upd.get("kind") or "other",
                                "title": upd.get("title") or upd.get("name") or "Tool Call",
                                "status": upd.get("status") or "in_progress",
                                "args": upd.get("args") or upd.get("rawInput") or {},
                                "output": "",
                            }
                            tools_map[tid] = entry
                            tools_order.append(entry)
                        else:
                            for k_src, k_dst in (("name", "name"), ("kind", "kind"), ("title", "title"), ("status", "status")):
                                if upd.get(k_src):
                                    entry[k_dst] = upd[k_src]
                            if upd.get("args") or upd.get("rawInput"):
                                entry["args"] = upd.get("args") or upd.get("rawInput")
                        out_preview = extract_tool_output(upd)
                        if out_preview:
                            entry["output"] = out_preview
                        await on_event("tool", {"tool": dict(entry), "elapsed": round(time.time() - t0, 1)})

                async def _heartbeat():
                    while True:
                        await asyncio.sleep(1.2)
                        if on_tick:
                            await on_tick(round(time.time() - t0, 1))

                hb_task = asyncio.create_task(_heartbeat())
                self._update_callback = _cb
                self._perm_callback = on_perm
                rpc_task = None
                try:
                    rpc_task = asyncio.create_task(
                        self._rpc(
                            "session/prompt",
                            {"sessionId": self.session_id, "prompt": [{"type": "text", "text": prompt_text}]},
                        )
                    )
                    deadline = t0 + 300.0
                    while not rpc_task.done():
                        now = time.time()
                        if now >= deadline:
                            raise asyncio.TimeoutError("ACP response timed out (300s)")
                        if last_msg_ts[0] > 0 and (now - last_activity[0]) >= 12.0:
                            raw_so_far = "".join(chunks)
                            parsed_so_far = extract_json_object(raw_so_far)
                            if isinstance(parsed_so_far, dict) and parsed_so_far.get("reply"):
                                rpc_task.cancel()
                                try:
                                    await rpc_task
                                except BaseException:
                                    pass
                                await self.close()
                                return {
                                    "raw_reply": raw_so_far,
                                    "thought": "".join(thoughts),
                                    "tools": tools_order,
                                    "acp_res": {"stopReason": "recovered_after_bg_task"},
                                }
                        await asyncio.sleep(0.5)
                    res = rpc_task.result()
                    return {"raw_reply": "".join(chunks), "thought": "".join(thoughts), "tools": tools_order, "acp_res": res}
                except Exception as exc:
                    if rpc_task and not rpc_task.done():
                        rpc_task.cancel()
                    raw_so_far = "".join(chunks)
                    msg_l = str(exc).lower()
                    is_broken = any(k in msg_l for k in ("closed", "stdin unavailable", "broken pipe", "reset"))
                    await self.close()
                    if raw_so_far.strip() and isinstance(exc, asyncio.TimeoutError):
                        return {
                            "raw_reply": raw_so_far,
                            "thought": "".join(thoughts),
                            "tools": tools_order,
                            "acp_res": {"stopReason": "timeout_recovered"},
                        }
                    if attempt == 0 and is_broken:
                        continue
                    if not str(exc).strip():
                        raise RuntimeError(f"{exc.__class__.__name__}") from exc
                    raise
                finally:
                    self._update_callback = None
                    self._perm_callback = None
                    hb_task.cancel()

    async def close(self):
        for fut in list(self._perm_futures.values()):
            if not fut.done():
                fut.set_result(None)
        self._perm_futures.clear()
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(RuntimeError("ACP stdio closed"))
        self._pending.clear()
        for t in (self._reader_task, self._stderr_task):
            if t:
                t.cancel()
        self._reader_task = None
        self._stderr_task = None
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None
        self.session_id = None


acp_client = OfficialACPClient()
compile_lock = asyncio.Lock()
last_known_mtimes = {}


# ==================== Multi-PDF / LaTeX Bundle Registry ====================
def _pdf_page_count(pdf_path: Path) -> int:
    if not pdf_path or not pdf_path.exists():
        return 0
    try:
        info = subprocess.check_output(["pdfinfo", str(pdf_path)], text=True, timeout=5)
        m = re.search(r"Pages:\s+(\d+)", info)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 0


def _sanitize_bundle_id(bundle_id: str) -> str:
    bid = (bundle_id or "").strip()
    if bid.endswith(".tex") or bid.endswith(".pdf"):
        bid = bid[:-4]
    if not bid or "/" in bid or "\\" in bid or ".." in bid or bid.startswith("."):
        return ""
    return bid


def list_bundles() -> list:
    if not BUNDLES_DIR.is_dir():
        return []
    stems = {}
    for entry in BUNDLES_DIR.iterdir():
        if entry.name.startswith(".") or not entry.is_file():
            continue
        if entry.suffix == ".tex":
            stems.setdefault(entry.stem, {})["tex"] = entry
        elif entry.suffix == ".pdf":
            stems.setdefault(entry.stem, {})["pdf"] = entry

    if TEX_FILE.exists() and TEX_FILE.parent == BUNDLES_DIR:
        stems.setdefault(TEX_FILE.stem, {})["tex"] = TEX_FILE

    bundles = []
    for stem, paths in stems.items():
        tex_p = paths.get("tex")
        pdf_p = paths.get("pdf")
        has_tex = bool(tex_p and tex_p.exists())
        has_pdf = bool(pdf_p and pdf_p.exists())
        if not has_tex and not has_pdf:
            continue
        mtime = max(
            tex_p.stat().st_mtime if has_tex else 0.0,
            pdf_p.stat().st_mtime if has_pdf else 0.0,
        )
        pdf_ts = int(pdf_p.stat().st_mtime * 1000) if has_pdf else 0
        pages = _pdf_page_count(pdf_p) if has_pdf else 0
        bundles.append(
            {
                "id": stem,
                "label": stem,
                "tex_filename": f"{stem}.tex" if has_tex else "",
                "pdf_filename": f"{stem}.pdf",
                "tex_path": BUNDLES_DIR / f"{stem}.tex",
                "pdf_path": BUNDLES_DIR / f"{stem}.pdf",
                "has_tex": has_tex,
                "has_pdf": has_pdf,
                "pages": pages,
                "mtime": mtime,
                "pdf_ts": pdf_ts,
            }
        )

    def _sort_key(b):
        if b["id"] == DEFAULT_BUNDLE_ID:
            return (0, 0, "")
        if b["has_tex"] and b["id"].startswith(DEFAULT_BUNDLE_ID):
            return (0, 1, b["id"])
        if b["has_tex"]:
            return (1, -b["mtime"], b["id"])
        return (2, -b["mtime"], b["id"])

    bundles.sort(key=_sort_key)
    return bundles


def resolve_bundle(bundle_id: str = "") -> dict:
    bid = _sanitize_bundle_id(bundle_id)
    bundles = list_bundles()
    if bid:
        for b in bundles:
            if b["id"] == bid:
                return b
        raise web.HTTPNotFound(text=f"Bundle not found: {bid}")
    for b in bundles:
        if b["id"] == DEFAULT_BUNDLE_ID:
            return b
    if bundles:
        return bundles[0]
    raise web.HTTPNotFound(text="No PDF/LaTeX bundles found")


for _b in list_bundles():
    if _b["has_tex"]:
        try:
            last_known_mtimes[_b["id"]] = _b["tex_path"].stat().st_mtime
        except Exception:
            pass


# ==================== LaTeX Compilation ====================
def run_latex_sync(bundle_id: str = "") -> dict:
    b = resolve_bundle(bundle_id)
    if not b["has_tex"]:
        return {"ok": False, "error": "This bundle is PDF-only and has no .tex source to compile", "bundle": b["id"]}
    tex_path = b["tex_path"]
    pdf_path = b["pdf_path"]
    t0 = time.time()
    tmp_dir = DATA_DIR / "_build_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_tex = tmp_dir / "document.tex"
    shutil.copy2(tex_path, tmp_tex)

    p1 = subprocess.run(
        [LATEX_COMPILER, "-interaction=nonstopmode", "-halt-on-error", "document.tex"],
        cwd=str(tmp_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=45,
    )
    ok = p1.returncode == 0
    log_text = p1.stdout
    if ok:
        p2 = subprocess.run(
            [LATEX_COMPILER, "-interaction=nonstopmode", "-halt-on-error", "document.tex"],
            cwd=str(tmp_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=45,
        )
        ok = p2.returncode == 0
        log_text = p2.stdout

    elapsed = round(time.time() - t0, 2)
    pages = 0
    missing = len(re.findall(r"Missing character:", log_text))
    overfull = len(re.findall(r"Overfull \\hbox", log_text))
    err_lines = [l for l in log_text.splitlines() if l.startswith("! ") or "Emergency stop" in l][:8]

    built_pdf = tmp_dir / "document.pdf"
    if ok and built_pdf.exists():
        shutil.copy2(built_pdf, pdf_path)
        pages = _pdf_page_count(pdf_path)

    return {
        "ok": ok,
        "bundle": b["id"],
        "pages": pages,
        "missing": missing,
        "overfull": overfull,
        "elapsed": elapsed,
        "errors": err_lines,
        "log_tail": "\n".join(log_text.splitlines()[-40:]),
        "ts": int(time.time() * 1000),
    }


def save_tex_atomic(content: str, bundle_id: str = ""):
    b = resolve_bundle(bundle_id)
    tex_path = b["tex_path"]
    safe_prefix = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", b["id"])[:48]
    ts = time.strftime("%Y%m%d-%H%M%S")
    if tex_path.exists():
        try:
            shutil.copy2(tex_path, HISTORY_DIR / f"{safe_prefix}_{ts}.tex")
            snaps = sorted(HISTORY_DIR.iterdir())
            for old in snaps[:-40]:
                old.unlink()
        except Exception:
            pass
    tmp = tex_path.with_suffix(".tex.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, tex_path)
    last_known_mtimes[b["id"]] = tex_path.stat().st_mtime


# ==================== Routes ====================
async def handle_index(request: web.Request):
    return web.FileResponse(STATIC_DIR / "index.html")


async def handle_auth_status(request: web.Request):
    user = await get_authed_user(request)
    return web.json_response({"authenticated": bool(user), "user": user})


async def handle_login(request: web.Request):
    ip = request.remote or "unknown"
    now = time.time()
    LOGIN_ATTEMPTS[ip] = [t for t in LOGIN_ATTEMPTS[ip] if now - t < 300]
    if len(LOGIN_ATTEMPTS[ip]) >= 15:
        return web.json_response({"error": "Too many login attempts; please wait 5 minutes"}, status=429)

    data = await request.json()
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not verify_password(username, password):
        LOGIN_ATTEMPTS[ip].append(now)
        return web.json_response({"error": "Invalid username or password"}, status=401)

    token = sign_session(username.lower())
    resp = web.json_response({"ok": True, "user": username.lower()})
    resp.set_cookie(COOKIE_NAME, token, httponly=True, samesite="Lax", max_age=SESSION_TTL, path="/")
    return resp


async def handle_logout(request: web.Request):
    resp = web.json_response({"ok": True})
    resp.del_cookie(COOKIE_NAME, path="/")
    return resp


async def handle_list_bundles(request: web.Request):
    await require_auth(request)
    public_bundles = [
        {
            "id": b["id"],
            "label": b["label"],
            "tex_filename": b["tex_filename"],
            "pdf_filename": b["pdf_filename"],
            "has_tex": b["has_tex"],
            "has_pdf": b["has_pdf"],
            "pages": b["pages"],
            "mtime": b["mtime"],
            "pdf_ts": b["pdf_ts"],
        }
        for b in list_bundles()
    ]
    return web.json_response({"ok": True, "default_bundle": DEFAULT_BUNDLE_ID, "bundles": public_bundles})


async def handle_duplicate_bundle(request: web.Request):
    await require_auth(request)
    data = await request.json()
    source_id = data.get("source_id") or DEFAULT_BUNDLE_ID
    new_name = _sanitize_bundle_id(data.get("new_name") or "")
    if not new_name:
        return web.json_response({"error": "Invalid bundle name"}, status=400)
    src = resolve_bundle(source_id)
    if not src["has_tex"]:
        return web.json_response({"error": "Only bundles with a .tex source can be duplicated"}, status=400)
    dst_tex = BUNDLES_DIR / f"{new_name}.tex"
    dst_pdf = BUNDLES_DIR / f"{new_name}.pdf"
    if dst_tex.exists() or dst_pdf.exists():
        return web.json_response({"error": f"Bundle already exists: {new_name}"}, status=409)
    shutil.copy2(src["tex_path"], dst_tex)
    if src["has_pdf"]:
        shutil.copy2(src["pdf_path"], dst_pdf)
    last_known_mtimes[new_name] = dst_tex.stat().st_mtime
    return web.json_response({"ok": True, "bundle": new_name})


async def handle_get_doc(request: web.Request):
    await require_auth(request)
    b = resolve_bundle(request.query.get("bundle") or "")
    content = b["tex_path"].read_text(encoding="utf-8") if b["has_tex"] else ""
    pages = b["pages"]
    pdf_ts = b["pdf_ts"]
    if not b["has_pdf"] and b["has_tex"]:
        async with compile_lock:
            res = await asyncio.to_thread(run_latex_sync, b["id"])
            pages = res.get("pages", 0)
            pdf_ts = res.get("ts", pdf_ts)
    return web.json_response(
        {
            "ok": True,
            "bundle": b["id"],
            "has_tex": b["has_tex"],
            "has_pdf": b["pdf_path"].exists(),
            "filename": b["tex_filename"] or b["pdf_filename"],
            "pdf_filename": b["pdf_filename"],
            "content": content,
            "mtime": b["mtime"],
            "pages": pages,
            "pdf_ts": pdf_ts,
            "compiler": LATEX_COMPILER,
            "overleaf_configured": bool(os.environ.get("OVERLEAF_PROJECT_ID")),
        }
    )


async def handle_save_compile(request: web.Request):
    await require_auth(request)
    data = await request.json()
    bundle_id = data.get("bundle") or ""
    content = data.get("content", "")
    if not content or "\\documentclass" not in content:
        return web.json_response({"error": "Invalid LaTeX document (missing \\documentclass)"}, status=400)
    save_tex_atomic(content, bundle_id)
    async with compile_lock:
        res = await asyncio.to_thread(run_latex_sync, bundle_id)
    return web.json_response(res)


async def handle_get_pdf(request: web.Request):
    await require_auth(request)
    b = resolve_bundle(request.query.get("bundle") or "")
    if not b["has_pdf"]:
        raise web.HTTPNotFound(text="PDF not found")
    resp = web.FileResponse(b["pdf_path"])
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    if request.query.get("download") == "1":
        utf8_name = urllib.parse.quote(b["pdf_filename"])
        resp.headers["Content-Disposition"] = f"attachment; filename=\"document.pdf\"; filename*=UTF-8''{utf8_name}"
    return resp


async def handle_download_tex(request: web.Request):
    await require_auth(request)
    b = resolve_bundle(request.query.get("bundle") or "")
    if not b["has_tex"]:
        raise web.HTTPNotFound(text="TeX source not found for this bundle")
    resp = web.FileResponse(b["tex_path"])
    utf8_name = urllib.parse.quote(b["tex_filename"])
    resp.headers["Content-Disposition"] = f"attachment; filename=\"document.tex\"; filename*=UTF-8''{utf8_name}"
    return resp


async def handle_sync_overleaf(request: web.Request):
    await require_auth(request)
    if not SYNC_OVERLEAF_SCRIPT.exists():
        return web.json_response({"error": "Sync script not found"}, status=404)
    bundle_id = request.query.get("bundle") or ""
    if not bundle_id:
        try:
            body = await request.json()
            bundle_id = (body or {}).get("bundle") or ""
        except Exception:
            pass
    b = resolve_bundle(bundle_id)
    if not b["has_tex"]:
        return web.json_response({"error": "This bundle has no .tex source to sync"}, status=400)
    p = await asyncio.to_thread(
        subprocess.run,
        ["python3", str(SYNC_OVERLEAF_SCRIPT), str(b["tex_path"])],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
    )
    return web.json_response({"ok": p.returncode == 0, "bundle": b["id"], "output": p.stdout.strip()})


async def handle_get_proxy(request: web.Request):
    await require_auth(request)
    return web.json_response({"ok": True, "proxy": proxy_store.public_state()})


async def handle_set_proxy(request: web.Request):
    await require_auth(request)
    data = await request.json()
    try:
        state = proxy_store.update(data if isinstance(data, dict) else {})
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)
    restarted = False
    restart_err = ""
    if bool((data or {}).get("restart_acp", True)):
        try:
            async with acp_client.lock:
                await acp_client.restart_with_proxy()
            restarted = True
        except Exception as exc:
            restart_err = str(exc)
    for client_ws in list(ACTIVE_WS):
        await safe_ws_send(
            client_ws,
            {
                "type": "proxy_updated",
                "proxy": state,
                "restarted": restarted,
                "error": restart_err,
            },
        )
    return web.json_response({"ok": True, "proxy": state, "restarted": restarted, "error": restart_err})


async def handle_test_proxy(request: web.Request):
    await require_auth(request)
    try:
        data = await request.json()
    except Exception:
        data = {}
    cfg_payload = data.get("config") if isinstance(data, dict) and "config" in data else (data if isinstance(data, dict) and data else None)
    probe_url = data.get("probe_url") if isinstance(data, dict) else None
    res = await asyncio.to_thread(proxy_store.test_proxy_sync, cfg_payload, probe_url)
    return web.json_response(res)


def build_history_payload():
    active = history_store.get_session(acp_client.session_id) or history_store.get_active_session()
    return {
        "sessionId": active["id"] if active else acp_client.session_id,
        "messages": (active or {}).get("messages") or [],
        "sessions": history_store.summaries(),
    }


async def _warmup_acp_background():
    try:
        if not acp_client._is_alive():
            async with acp_client.lock:
                await acp_client.ensure_started()
        await broadcast_ws(
            {
                "type": "ready",
                "protocol": f"ACP v1 ({' '.join(ACP_COMMAND)})",
                "availableModels": acp_client.available_models,
                "currentModelId": acp_client.current_model,
                "proxy": proxy_store.public_state(),
                "busy": acp_client.lock.locked(),
                **build_history_payload(),
            }
        )
    except Exception as exc:
        await broadcast_ws({"type": "proxy_state", "proxy": proxy_store.public_state()})
        await broadcast_ws({"type": "error", "message": f"Failed to start ACP agent: {exc}"})


async def handle_ws(request: web.Request):
    await require_auth(request)
    ws = web.WebSocketResponse(max_msg_size=8 * 1024 * 1024, heartbeat=60)
    await ws.prepare(request)
    ACTIVE_WS.add(ws)

    await safe_ws_send(
        ws,
        {
            "type": "ready",
            "protocol": f"ACP v1 ({' '.join(ACP_COMMAND)})",
            "availableModels": acp_client.available_models,
            "currentModelId": acp_client.current_model,
            "proxy": proxy_store.public_state(),
            "busy": acp_client.lock.locked(),
            **build_history_payload(),
        },
    )
    if not acp_client._is_alive() and not acp_client.lock.locked():
        asyncio.create_task(_warmup_acp_background())

    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except Exception:
                continue
            action = data.get("action")

            if action == "ping":
                await safe_ws_send(ws, {"type": "pong", "ts": int(time.time())})
                continue

            if action == "new_session":
                try:
                    async with acp_client.lock:
                        await acp_client.ensure_started()
                        info = await acp_client.new_session()
                    await broadcast_ws({"type": "session_reset", **info, **build_history_payload()}, ws)
                except Exception as exc:
                    await safe_ws_send(ws, {"type": "error", "message": f"Failed to reset session: {exc}"})

            elif action == "switch_session":
                target_sid = (data.get("sessionId") or "").strip()
                if not target_sid:
                    continue
                try:
                    async with acp_client.lock:
                        await acp_client.ensure_started()
                        if not await acp_client.try_load_session(target_sid):
                            history_store.set_active(target_sid)
                    await broadcast_ws(
                        {
                            "type": "session_switched",
                            "availableModels": acp_client.available_models,
                            "currentModelId": acp_client.current_model,
                            **build_history_payload(),
                        },
                        ws,
                    )
                except Exception as exc:
                    await safe_ws_send(ws, {"type": "error", "message": f"Failed to switch session: {exc}"})

            elif action == "get_proxy":
                await safe_ws_send(ws, {"type": "proxy_state", "proxy": proxy_store.public_state()})

            elif action == "test_proxy":
                cfg_payload = data.get("config") if isinstance(data.get("config"), dict) else None
                probe_url = data.get("probe_url")
                res = await asyncio.to_thread(proxy_store.test_proxy_sync, cfg_payload, probe_url)
                await safe_ws_send(ws, {"type": "proxy_test_result", **res})

            elif action == "set_proxy":
                cfg_payload = data.get("config") if isinstance(data.get("config"), dict) else data
                try:
                    state = proxy_store.update(cfg_payload)
                except ValueError as exc:
                    await safe_ws_send(ws, {"type": "proxy_updated", "ok": False, "error": str(exc), "proxy": proxy_store.public_state()})
                    continue
                restarted = False
                restart_err = ""
                info = {}
                try:
                    async with acp_client.lock:
                        info = await acp_client.restart_with_proxy()
                    restarted = True
                except Exception as exc:
                    restart_err = str(exc)
                payload_out = {
                    "type": "proxy_updated",
                    "ok": not bool(restart_err),
                    "proxy": state,
                    "restarted": restarted,
                    "error": restart_err,
                    **info,
                    **build_history_payload(),
                }
                for client_ws in list(ACTIVE_WS):
                    await safe_ws_send(client_ws, payload_out)

            elif action == "permission_reply":
                acp_client.resolve_permission(data.get("permId", ""), data.get("optionId"))

            elif action == "mark_applied":
                sid = data.get("sessionId") or acp_client.session_id
                msg_id = data.get("msgId")
                if sid and msg_id:
                    history_store.mark_edits_applied(sid, msg_id, data.get("editIds") or [])

            elif action == "pull_disk":
                bundle_id = data.get("bundle") or ""
                try:
                    b = resolve_bundle(bundle_id)
                except web.HTTPNotFound:
                    await safe_ws_send(ws, {"type": "error", "message": "Bundle not found on disk"})
                    continue
                if not b["has_tex"]:
                    await safe_ws_send(ws, {"type": "error", "message": "Selected bundle has no .tex source"})
                else:
                    await safe_ws_send(
                        ws,
                        {
                            "type": "disk_content",
                            "bundle": b["id"],
                            "content": b["tex_path"].read_text(encoding="utf-8"),
                            "filename": b["tex_filename"],
                        },
                    )

            elif action == "sync_disk":
                bundle_id = data.get("bundle") or ""
                content = data.get("content", "")
                compile_pdf = bool(data.get("compile_pdf", True))
                if not content or "\\documentclass" not in content:
                    await safe_ws_send(ws, {"type": "error", "message": "Invalid LaTeX content"})
                    continue
                b = resolve_bundle(bundle_id)
                save_tex_atomic(content, b["id"])
                if compile_pdf:
                    threading.Thread(target=run_latex_sync, args=(b["id"],), daemon=True).start()
                await safe_ws_send(
                    ws,
                    {"type": "sync_ok", "bundle": b["id"], "bytes": len(content.encode("utf-8")), "filename": b["tex_filename"]},
                )

            elif action == "prompt":
                instruction = (data.get("instruction") or "").strip()
                bundle_id = (data.get("bundle") or "").strip() or DEFAULT_BUNDLE_ID
                bundle_pages = data.get("pages")
                doc = data.get("document") or ""
                selection = data.get("selection") or ""
                sel_from = data.get("selection_from")
                sel_to = data.get("selection_to")
                sel_label = (data.get("selection_label") or "").strip()
                model_id = (data.get("modelId") or "").strip()
                if not instruction or not doc:
                    await safe_ws_send(ws, {"type": "error", "message": "Prompt or document is empty"})
                    continue

                sel_block = f"\n\n[User-selected LaTeX snippet (focus edits here)]:\n```latex\n{selection}\n```" if selection.strip() else ""
                pages_hint = f"{bundle_pages} page(s)" if bundle_pages else "current page budget"
                prompt_text = (
                    "You are a professional LaTeX editing Copilot connected to the user's local Overleaf/Studio editor via official ACP v1.\n"
                    f"Active bundle: `{bundle_id}.tex` (target layout: {pages_hint}).\n"
                    "Rules:\n"
                    "1. You may use read-only workspace tools if needed to verify facts, but DO NOT directly overwrite the target .tex file on disk — return all edits via the JSON `edits` array below so the editor animates and applies them cleanly.\n"
                    f"2. Keep all facts, numbers, and LaTeX syntax 100% valid (escape % as \\%, preserve existing macros and {pages_hint}).\n"
                    "3. Respond in the same language as the user's instruction, with ONLY a single valid JSON object:\n"
                    '{"reply": "Concise explanation of your changes or feedback", "edits": [{"target": "Exact contiguous substring from the source document (unique match)", "replacement": "Replacement LaTeX text", "reason": "Brief reason"}]}\n'
                    "4. If the user only asks a question/review without requesting edits, return `edits: []`.\n"
                    "5. Every `target` must match the source document verbatim (exact backslashes, spaces, punctuation).\n\n"
                    f"[User instruction]: {instruction}"
                    f"{sel_block}\n\n"
                    f"[Current full LaTeX document ({bundle_id}.tex)]:\n```latex\n{doc}\n```"
                )

                async def _run_prompt_turn(
                    _instruction=instruction,
                    _sel_label=sel_label,
                    _prompt_text=prompt_text,
                    _model_id=model_id,
                    _doc=doc,
                    _sel_from=sel_from,
                    _sel_to=sel_to,
                ):
                    t0 = time.time()
                    await broadcast_ws({"type": "status", "message": "Sent to local ACP v1 agent..."}, ws)

                    async def _on_event(kind, payload_obj):
                        await broadcast_ws({"type": "stream", "kind": kind, **payload_obj}, ws)

                    async def _on_tick(elapsed):
                        await broadcast_ws({"type": "tick", "elapsed": elapsed}, ws)

                    async def _on_perm(perm_obj):
                        await broadcast_ws({"type": "permission_request", **perm_obj}, ws)

                    try:
                        active_s = history_store.get_active_session()
                        pre_sid = acp_client.session_id or (active_s["id"] if active_s else None)
                        u_msg = {
                            "id": f"u_{int(time.time()*1000)}_{secrets.token_hex(3)}",
                            "role": "user",
                            "text": _instruction,
                            "selection_label": _sel_label,
                            "ts": int(time.time()),
                        }
                        if pre_sid:
                            history_store.append_message(pre_sid, u_msg)

                        turn = await acp_client.prompt_edit(_prompt_text, _model_id, _on_event, _on_tick, _on_perm)
                        if not pre_sid and acp_client.session_id:
                            history_store.append_message(acp_client.session_id, u_msg)
                        elapsed = round(time.time() - t0, 1)
                        raw_reply = turn["raw_reply"]
                        thought = turn["thought"]
                        tools = turn["tools"]
                        acp_res = turn["acp_res"] or {}
                        stop_reason = acp_res.get("stopReason") or "end_turn"
                        parsed = extract_json_object(raw_reply)

                        if not isinstance(parsed, dict):
                            if raw_reply.strip():
                                reply_text = raw_reply.strip()
                            else:
                                failed = [t.get("title") or t.get("name") for t in tools if t.get("status") == "failed"]
                                hint = f" (stopReason={stop_reason}" + (f", failed={', '.join(failed)}" if failed else "") + ")"
                                reply_text = f"No text output returned{hint}. Inspect the tool cards above or follow up."
                            edits = []
                        else:
                            reply_text = parsed.get("reply") or "Proposed edits ready to apply."
                            edits = resolve_edit_positions(_doc, parsed.get("edits") or [], _sel_from, _sel_to)

                        asst_msg = {
                            "id": f"a_{int(time.time()*1000)}_{secrets.token_hex(3)}",
                            "role": "assistant",
                            "ts": int(time.time()),
                            "thought": thought,
                            "tools": tools,
                            "reply": reply_text,
                            "edits": edits,
                            "elapsed": elapsed,
                            "usage": acp_res.get("usage"),
                            "modelId": acp_client.current_model,
                        }
                        history_store.append_message(acp_client.session_id, asst_msg)

                        await broadcast_ws(
                            {
                                "type": "result",
                                "sessionId": acp_client.session_id,
                                "message": asst_msg,
                                "sessions": history_store.summaries(),
                            },
                            ws,
                        )
                    except Exception as exc:
                        await broadcast_ws({"type": "error", "message": f"ACP error: {exc}"}, ws)

                asyncio.create_task(_run_prompt_turn())
    finally:
        ACTIVE_WS.discard(ws)
    return ws


async def disk_watcher_task(app):
    while True:
        await asyncio.sleep(2.0)
        try:
            for b in list_bundles():
                if not b["has_tex"]:
                    continue
                bid = b["id"]
                cur_mtime = b["tex_path"].stat().st_mtime
                prev = last_known_mtimes.get(bid, 0.0)
                if prev == 0.0:
                    last_known_mtimes[bid] = cur_mtime
                    continue
                if cur_mtime > prev + 0.01:
                    last_known_mtimes[bid] = cur_mtime
                    content = b["tex_path"].read_text(encoding="utf-8")
                    for ws in list(ACTIVE_WS):
                        await safe_ws_send(
                            ws,
                            {
                                "type": "disk_updated",
                                "bundle": bid,
                                "content": content,
                                "mtime": cur_mtime,
                                "pdf_ts": int(time.time() * 1000),
                            },
                        )
        except asyncio.CancelledError:
            break
        except Exception:
            pass


async def on_startup(app):
    app["watcher"] = asyncio.create_task(disk_watcher_task(app))


async def on_shutdown(app):
    app["watcher"].cancel()
    await acp_client.close()


def create_app():
    app = web.Application(client_max_size=16 * 1024 * 1024)
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/auth", handle_auth_status)
    app.router.add_post("/api/login", handle_login)
    app.router.add_post("/api/logout", handle_logout)
    app.router.add_get("/api/bundles", handle_list_bundles)
    app.router.add_post("/api/bundles/duplicate", handle_duplicate_bundle)
    app.router.add_get("/api/doc", handle_get_doc)
    app.router.add_post("/api/compile", handle_save_compile)
    app.router.add_get("/api/pdf", handle_get_pdf)
    app.router.add_get("/api/pdf/{ver}", handle_get_pdf)
    app.router.add_get("/api/tex", handle_download_tex)
    app.router.add_post("/api/sync-overleaf", handle_sync_overleaf)
    app.router.add_get("/api/proxy", handle_get_proxy)
    app.router.add_post("/api/proxy", handle_set_proxy)
    app.router.add_post("/api/proxy/test", handle_test_proxy)
    app.router.add_get("/ws", handle_ws)
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app


if __name__ == "__main__":
    print(f"Overleaf ACP Copilot listening on http://{BIND_HOST}:{BIND_PORT} | ACP={' '.join(ACP_COMMAND)} | BUNDLES_DIR={BUNDLES_DIR}")
    web.run_app(create_app(), host=BIND_HOST, port=BIND_PORT)

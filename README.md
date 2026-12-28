# overleaf-acp

[English](./README.md) | [简体中文](./README_ZH.md)

Bring **any local [Agent Client Protocol (ACP v1)](https://agentclientprotocol.com/) coding agent** (`agy acp --stdio`, `claude-code-acp`, `codex-acp`, etc.) natively into your self-hosted **Overleaf Community Edition** — with live CodeMirror 6 editing animations, collapsible thought/tool-call timelines, interactive permission cards, and **zero Nginx reverse proxying**.

Also ships with a built-in, zero-CDN **3-pane LaTeX Studio** (`Editor + Live PDF + ACP Copilot`) if you want to run without Docker/Overleaf.

---

## Architecture (Zero Reverse Proxy)

```text
Browser (Overleaf CE @ :8880)
  ├── Standard Overleaf HTTP/WS ──▶ Official Overleaf CE Container (:8880)
  │                                  (static /minjs/overleaf-acp-embed.js only,
  │                                   ZERO Nginx proxy_pass to any AI service)
  │
  └── Direct Local WS (:8885) ────▶ Local ACP Host (app/server.py @ 127.0.0.1:8885)
      (reuses Overleaf session       ├── Verifies overleaf.sid cookie locally
       cookie automatically via      ├── Persists chat history & backups in data/
       RFC 6265 same-host ports)     └── Official ACP v1 JSON-RPC 2.0 over stdio
                                           └── Local CLI Agent (e.g. `agy acp --stdio`)
```

Why this architecture?
- **No reverse proxy & no API spoofing**: Your local CLI agent runs strictly on your own machine over its official ACP v1 `stdio` protocol. Overleaf's Nginx never proxies any AI endpoint.
- **No AGPLv3 contamination**: We do not fork or redistribute Overleaf source code or modified Docker images. `docker-compose.overleaf.yml` pulls the official `sharelatex/sharelatex:latest` image, and `scripts/install_overleaf_embed.sh` attaches a single static JS file at runtime.
- **Native live editing**: Edits proposed by the agent are applied directly to Overleaf's CodeMirror 6 editor with line-by-line diff highlighting, typewriter animation, undo support, and automatic recompile.

---

## Features

- **Any ACP v1 Stdio Agent**: Configured via `ACP_COMMAND` in `.env` (`agy acp --stdio`, `claude-code-acp`, `codex-acp`, etc.), with runtime model switching from the agent's advertised `availableModels`.
- **Live Editing Animations**: Inline CodeMirror 6 diff preview + smooth typewriter patch application + one-click Undo and auto-recompile.
- **Full Agent Observability**: Streams `agent_thought_chunk` (collapsible reasoning), `tool_call` / `tool_call_update` cards, and final markdown replies with exact `<<<FIND>>> / <<<REPLACE>>>` patch extraction.
- **Interactive Tool Permissions**: Read/search/fetch tools (plus optional user-defined `ACP_AUTO_ALLOW_TOOLS`) are auto-approved; write/execute tools pause and display interactive **Allow / Deny** cards right inside the chat panel (`session/request_permission`).
- **Runtime Proxy Management**: Click **🌐 Proxy** right inside Overleaf or Studio to switch between **System Env**, **Custom Proxy** (`http://`, `https://`, `socks5h://`, with masked credentials & `NO_PROXY`), and **Direct** mode, test proxy connectivity/auth (`407` detection + latency), and hot-reload the ACP agent without restarting the server.
- **Persistent Chat History**: Full conversation log (thoughts, tool cards, patches, timestamps) is saved locally in `data/chat_history.json` and restored across reloads.
- **Ergonomic Input**: `Enter` sends, `Shift+Enter` inserts a newline, full CJK IME composition safety (`isComposing`), and `Ctrl/Cmd + K` toggles the copilot drawer inside Overleaf.
- **Clean PDF View**: Automatically suppresses Overleaf's auto-popping File Outline / PDF Document Outline sidebar after compilation.
- **Multi-PDF / LaTeX Bundle Switcher**: Auto-discovers all `.tex` + `.pdf` and standalone `.pdf` files under `BUNDLES_DIR` (defaults to `TEX_FILE`'s directory), lets you switch bundles or duplicate `.tex` variants with one click (`＋`), keeps per-bundle compile/download/disk-sync isolated, and passes the active bundle & page count to the ACP agent.
- **Resilient ACP Stream Recovery**: Automatically recovers completed JSON replies if an ACP agent lingers on a background shell task or hits timeout, with auto-queued sends across reconnects.
- **Standalone Mode Included**: Open `http://127.0.0.1:8885` directly for a fast 3-pane LaTeX Studio (with collapsible `.tex` editor) without needing Overleaf.

---

## Quick Start

### Prerequisites

- Python 3.10+
- An installed local ACP v1 CLI agent (e.g., `agy` supporting `agy acp --stdio`, or `claude-code-acp` / `codex-acp`)
- *(Optional, for Standalone Studio compilation)* `xelatex` / `lualatex` / `pdflatex`
- *(Optional, for Overleaf CE)* Docker & Docker Compose

### 1. Configure & Start the Local ACP Host

```bash
git clone https://github.com/dongZheX/overleaf-acp.git
cd overleaf-acp

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env to set ACP_COMMAND (default: agy acp --stdio) and TEX_FILE
./scripts/start.sh
```

- By default, the server binds to `127.0.0.1:8885`.
- If `STUDIO_PASSWORD` is left blank in `.env`, a strong random password is generated on first launch and printed to the console.
- Open `http://127.0.0.1:8885` to use the built-in **Standalone 3-Pane Studio** immediately!

---

### 2. Attach to Self-Hosted Overleaf CE (Optional)

If you don't have Overleaf CE running yet, generate local session secrets and launch the official stack (MongoDB 8.0 auto-initialized replica set + Redis 7 + Overleaf CE):

```bash
echo "OVERLEAF_INVITE_TOKEN_SECRET=$(openssl rand -base64 32)" > .overleaf.env
echo "SESSION_SECRET=$(openssl rand -base64 32)" >> .overleaf.env
docker compose -f docker-compose.overleaf.yml up -d
```

Open `http://127.0.0.1:8880/launchpad` to create your admin account, then attach the zero-proxy static Copilot widget:

```bash
# Uses OVERLEAF_CONTAINER (default: overleaf) and BIND_PORT (default: 8885)
./scripts/install_overleaf_embed.sh
```

Refresh your Overleaf project and click **ACP Copilot** (or press `Ctrl/Cmd + K`). Authentication is seamless: the browser automatically sends your existing `overleaf.sid` cookie to `ws://<same-host>:8885/ws`, which `app/server.py` verifies locally against `OVERLEAF_URL`.

> **Tip (CJK / XeLaTeX in Overleaf CE)**: Official `sharelatex/sharelatex:latest` ships with a minimal TeX Live. To compile Chinese/XeLaTeX resumes, run `tlmgr install scheme-full` (or `xecjk ctex fontawesome5 titlesec enumitem geometry`) inside the container and set your project compiler to **XeLaTeX**.

---

## Configuration Reference (`.env`)

| Variable | Default | Description |
| --- | --- | --- |
| `BIND_HOST` | `127.0.0.1` | Bind address. Keep `127.0.0.1` for local use; use `0.0.0.0` only on a trusted LAN/VPN. |
| `BIND_PORT` | `8885` | Local ACP Host & Standalone Studio port. |
| `STUDIO_USER` | `admin` | Username for Standalone Studio login. |
| `STUDIO_PASSWORD` | *(auto)* | Password for Standalone Studio. Auto-generated if empty. |
| `TEX_FILE` | `./examples/sample_resume.tex` | Target `.tex` file for Standalone Studio. |
| `LATEX_COMPILER` | `xelatex` | Compiler binary (`xelatex`, `lualatex`, `pdflatex`). |
| `ACP_COMMAND` | `agy acp --stdio` | Command line to launch any local ACP v1 stdio agent. |
| `ACP_CWD` | `.` | Working directory exposed to the ACP agent. |
| `ACP_DEFAULT_MODEL` | *(agent default)* | Optional preferred model ID. |
| `ACP_AUTO_ALLOW_TOOLS` | *(empty)* | Comma-separated keywords for additional MCP/tools to auto-approve. |
| `OVERLEAF_URL` | `http://127.0.0.1:8880` | Local Overleaf CE base URL for `overleaf.sid` SSO verification. |
| `OVERLEAF_CONTAINER` | `overleaf` | Docker container name targeted by `scripts/install_overleaf_embed.sh`. |
| `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` | *(inherited)* | Optional outbound proxy inherited in `System Env` mode (can also be managed at runtime via the **🌐 Proxy** panel, saved to `data/proxy_config.json` with `0600` permissions). |

---

## Optional: One-Way Local-to-Overleaf Sync

To push a locally edited `.tex` file into an existing Overleaf CE project and trigger a compile:

```bash
# Set OVERLEAF_EMAIL, OVERLEAF_PASSWORD, OVERLEAF_PROJECT_ID, OVERLEAF_ROOT_FOLDER_ID in .env
set -a && source .env && set +a
python3 scripts/sync_to_overleaf.py ./examples/sample_resume.tex
```

---

## Security, Licensing & Account Compliance

1. **Local Personal Use Only**: This tool is a local personal ACP client connecting your own browser to your own local CLI agent over `stdio`. **Never** expose `BIND_PORT` to the public internet or operate it as a shared/multi-tenant proxy service.
2. **Tool Permissions**: `ACP_AUTO_APPROVE_ALL=true` is enabled by default for frictionless local editing; set `ACP_AUTO_APPROVE_ALL=false` in `.env` if you want interactive in-UI approval prompts for non-readonly tool calls (`run_command`, writes, etc.).
3. **Respect Agent Terms of Service**: You are responsible for complying with the Terms of Service of whichever ACP agent you configure (`agy`, Claude Code, Codex, etc.). This project intentionally contains **zero** reverse-proxy endpoints, credential-sharing logic, or API emulation.
4. **License Separation**: All code in this repository is licensed under the [MIT License](./LICENSE). Overleaf Community Edition is a separate upstream project licensed under AGPLv3 and is neither bundled nor redistributed here.
5. **Never Commit Secrets**: `.env`, `data/`, `.studio_secret`, and `.generated_password` are git-ignored by default.

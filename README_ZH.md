# overleaf-acp

[English](./README.md) | [简体中文](./README_ZH.md)

将任意本机 **[Agent Client Protocol (ACP v1)](https://agentclientprotocol.com/) 编程 Agent**（如 `agy acp --stdio`、`claude-code-acp`、`codex-acp` 等）原生接入私有部署的 **Overleaf 社区版（CE）**——支持 CodeMirror 6 实时修改动效、可折叠思考/工具调用时间线、交互式工具权限审批，且 **零 Nginx 反向代理**。

同时内置零外部 CDN 依赖的 **三栏本地 LaTeX Studio**（`编辑器 + 实时 PDF 预览 + ACP Copilot`），不装 Docker / Overleaf 也能开箱即用。

---

## 架构设计（零反向代理）

```text
浏览器（Overleaf CE @ :8880）
  ├── 正常 Overleaf HTTP/WS ──────▶ 官方 Overleaf CE 容器（:8880）
  │                                  （仅注入单个静态 /minjs/overleaf-acp-embed.js，
  │                                   Nginx 零 proxy_pass 代理任何 AI 接口）
  │
  └── 直连本机 WS（:8885） ───────▶ 本机 ACP 宿主服务（app/server.py @ 127.0.0.1:8885）
      （同域名跨端口自动携带           ├── 本地校验 overleaf.sid 登录态（免二次登录）
       Overleaf 会话 Cookie）          ├── 持久化保存完整对话历史与备份至 data/
                                      └── 官方 ACP v1 JSON-RPC 2.0（标准 stdio 管道）
                                            └── 本机 CLI Agent（如 `agy acp --stdio`）
```

为什么这样设计？
- **绝不反代、绝不劫持 API**：本机 CLI Agent 严格通过官方 ACP v1 `stdio` 协议在你的本地运行，Overleaf Nginx 不代理任何模型或 Agent 接口。
- **许可证边界清晰**：不修改也不分发 Overleaf 源码或定制镜像；`docker-compose.overleaf.yml` 直接拉取官方 `sharelatex/sharelatex:latest`，`scripts/install_overleaf_embed.sh` 仅在运行时挂载单个静态前端脚本。
- **原生实时编辑动效**：Agent 生成的修改片段直接作用于 Overleaf 的 CodeMirror 6 编辑器，带行级高亮、逐字符打字机动效、一键撤销与自动重编译。

---

## 核心特性

- **通用 ACP v1 协议**：通过 `.env` 中的 `ACP_COMMAND` 接入任意支持 ACP v1 `stdio` 的本机 Agent（`agy acp --stdio`、`claude-code-acp`、`codex-acp` 等），并自动同步 Agent 上报的 `availableModels` 支持界面热切换模型。
- **实时修改动效**：CodeMirror 6 行级定位预览 + 打字机式应用修改 + 一键撤销（Undo）+ 自动触发重编译。
- **完整执行过程可视化**：实时流式展示 `agent_thought_chunk`（可折叠思考过程）、`tool_call` / `tool_call_update` 工具调用卡片，以及自动解析 `<<<FIND>>> / <<<REPLACE>>>` 补丁块。
- **交互式权限审批**：只读/检索类工具（及用户通过 `ACP_AUTO_ALLOW_TOOLS` 显式放行的工具）自动放行；写文件/执行命令类工具自动在前端弹出 **Allow / Deny** 审批卡片（响应 `session/request_permission`）。
- **可视化代理管理**：在 Overleaf 侧边栏与独立 Studio 顶部点击 **🌐 Proxy** 即可切换 **继承系统环境 / 自定义代理 / 直连** 模式，支持 `http://`、`https://`、`socks5h://` 及 `NO_PROXY`、密码脱敏展示、一键连通性与鉴权测试（`407` 检测 + 延迟），保存后自动热重启 ACP 子进程并恢复当前会话。
- **完整对话历史持久化**：历史对话、思考折叠块、工具调用卡片和时间戳全部落盘保存至 `data/chat_history.json`，刷新页面不丢失。
- **顺手的输入交互**：`Enter` 直接发送、`Shift+Enter` 换行，兼容中文输入法选词（`isComposing` 保护），Overleaf 内支持 `Ctrl/Cmd + K` 快速唤起/收起侧边栏。
- **干净的 PDF 预览**：自动屏蔽每次编译后弹出的文件大纲（File Outline）与 PDF 书签侧边栏。
- **多 PDF / LaTeX Bundle 切换与复制**：自动发现 `BUNDLES_DIR`（默认为 `TEX_FILE` 所在目录）下的全部 `.tex+.pdf` 与独立 `.pdf` 文件，支持顶部下拉一键切换与 `＋` 复制新建变体，按 Bundle 独立编译/下载/热同步并自动向 ACP 透传当前页数目标。
- **ACP 断连排队与防吞回复**：重连期间发送自动排队不丢消息；若 Agent 吐完完整 JSON 回复后被孤儿后台命令阻塞或超时，自动无损恢复已收到的完整回复。
- **附带独立三栏 Studio**：直接访问 `http://127.0.0.1:8885` 即可无需 Overleaf 进行本地 LaTeX 编写与 AI 润色（支持一键隐藏左侧 `.tex` 源码栏）。

---

## 快速开始

### 环境准备

- Python 3.10+
- 已安装任意支持 ACP v1 `stdio` 的本机 CLI Agent（如 `agy acp --stdio`、`claude-code-acp`、`codex-acp`）
- *（可选，独立 Studio 本地编译需安装）* `xelatex` / `lualatex` / `pdflatex`
- *（可选，接入 Overleaf CE 需安装）* Docker & Docker Compose

### 1. 配置并启动本机 ACP 服务

```bash
git clone https://github.com/dongZheX/overleaf-acp.git
cd overleaf-acp

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# 按需修改 .env 中的 ACP_COMMAND（默认 agy acp --stdio）与 TEX_FILE
./scripts/start.sh
```

- 默认仅监听 `127.0.0.1:8885`，确保本机安全。
- 若 `.env` 中 `STUDIO_PASSWORD` 留空，首次启动会自动生成高强度随机密码并打印在终端。
- 浏览器打开 `http://127.0.0.1:8885` 即可立即体验内置 **三栏 LaTeX Studio**。

---

### 2. 接入私有部署的 Overleaf CE（可选）

如果尚未部署 Overleaf CE，先生成本地随机密钥，再用仓库自带的官方编排文件一键启动（MongoDB 8.0 自动初始化副本集 + Redis 7 + Overleaf CE）：

```bash
echo "OVERLEAF_INVITE_TOKEN_SECRET=$(openssl rand -base64 32)" > .overleaf.env
echo "SESSION_SECRET=$(openssl rand -base64 32)" >> .overleaf.env
docker compose -f docker-compose.overleaf.yml up -d
```

访问 `http://127.0.0.1:8880/launchpad` 创建管理员账号后，一键注入零反代静态 Copilot 组件：

```bash
# 默认读取 OVERLEAF_CONTAINER（默认 overleaf）和 BIND_PORT（默认 8885）
./scripts/install_overleaf_embed.sh
```

刷新 Overleaf 项目页面，点击顶部 **ACP Copilot** 按钮（或按 `Ctrl/Cmd + K`）即可使用。浏览器会自动携带当前 Overleaf 登录后的 `overleaf.sid` Cookie 直连 `ws://<同域名>:8885/ws`，由本机 `app/server.py` 校验会话，无需二次登录。

> **中文简历 / XeLaTeX 提示**：官方 `sharelatex/sharelatex:latest` 镜像默认仅包含精简版 TeX Live。编译中文 XeLaTeX 简历前，可在容器内执行 `tlmgr install scheme-full`（或按需安装 `xecjk ctex fontawesome5 titlesec enumitem geometry`），并在 Overleaf 左上角菜单将编译器切换为 **XeLaTeX**。

---

## 环境变量说明（`.env`）

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `BIND_HOST` | `127.0.0.1` | 监听地址。本机使用保持 `127.0.0.1`；仅在可信局域网/VPN 下设为 `0.0.0.0`。 |
| `BIND_PORT` | `8885` | 本机 ACP 宿主服务与独立 Studio 端口。 |
| `STUDIO_USER` | `admin` | 独立 Studio 登录用户名。 |
| `STUDIO_PASSWORD` | *（自动生成）* | 独立 Studio 登录密码，留空时首次启动自动生成。 |
| `TEX_FILE` | `./examples/sample_resume.tex` | 独立 Studio 默认打开的目标 `.tex` 文件路径。 |
| `LATEX_COMPILER` | `xelatex` | LaTeX 编译器（`xelatex` / `lualatex` / `pdflatex`）。 |
| `ACP_COMMAND` | `agy acp --stdio` | 启动本机 ACP v1 stdio Agent 的完整命令。 |
| `ACP_CWD` | `.` | 暴露给 ACP Agent 的工作目录。 |
| `ACP_DEFAULT_MODEL` | *（Agent 默认）* | 可选默认模型 ID。 |
| `ACP_AUTO_ALLOW_TOOLS` | *（空）* | 额外自动放行的 MCP/工具关键字（逗号分隔）。 |
| `OVERLEAF_URL` | `http://127.0.0.1:8880` | 本地 Overleaf CE 地址，用于校验 `overleaf.sid` 实现免登联动。 |
| `OVERLEAF_CONTAINER` | `overleaf` | `scripts/install_overleaf_embed.sh` 目标容器名称。 |
| `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` | *（继承 shell）* | 默认在 `System Env` 模式下继承终端代理；也支持在网页 **🌐 Proxy** 面板实时配置（本地 `0600` 权限保存至 `data/proxy_config.json`，已 git-ignore）。 |

---

## 可选：本地 `.tex` 单向同步至 Overleaf

如需把本地编辑好的 `.tex` 覆盖上传至 Overleaf CE 项目并自动编译：

```bash
# 在 .env 中填写 OVERLEAF_EMAIL / OVERLEAF_PASSWORD / OVERLEAF_PROJECT_ID / OVERLEAF_ROOT_FOLDER_ID
set -a && source .env && set +a
python3 scripts/sync_to_overleaf.py ./examples/sample_resume.tex
```

---

## 安全、许可证与账号合规声明

1. **仅限个人本机自用**：本项目是连接个人浏览器与个人本机 CLI Agent 的本地 ACP 客户端。**切勿**将 `BIND_PORT` 直接暴露到公网，也不要改造为多人共享或商业代理服务。
2. **遵守所接入 Agent 的服务条款**：使用者需自行遵守所配置 ACP Agent（`agy`、Claude Code、Codex 等）的使用条款。本项目刻意不包含任何反向代理、API 模拟或账号共享逻辑。
3. **许可证隔离**：本仓库原创代码采用 [MIT License](./LICENSE)。Overleaf Community Edition 为上游独立的 AGPLv3 项目，本仓库不打包也不二次分发 Overleaf 源码或镜像。
4. **切勿提交敏感信息**：`.env`、`data/`、`.studio_secret`、`.generated_password` 默认均已加入 `.gitignore`。

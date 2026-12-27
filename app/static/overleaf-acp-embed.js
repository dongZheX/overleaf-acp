/* Overleaf ACP Copilot — Native Overleaf CE Embed (Direct WS · ZERO Nginx Reverse Proxy)
 * Features: Official ACP v1 streaming, persistent history, collapsible thoughts & tool-call cards,
 * interactive permission prompts, CodeMirror 6 live editing animations, Enter=Send / Shift+Enter=Newline.
 */
(function () {
  "use strict";

  const pidMatch = window.location.pathname.match(/^\/project\/([0-9a-f]{16,})/i);
  if (!pidMatch) return;
  if (document.getElementById("acp-copilot-fab")) return;

  // Keep Overleaf's File Outline & PDF.js Document Outline sidebar closed after recompiles
  try { localStorage.setItem(`file_outline.expanded.${pidMatch[1]}`, "false"); } catch (e) {}

  const ACP_PORT = window.__OVERLEAF_ACP_PORT__ || 8885;
  const WS_URL = `${location.protocol === "https:" ? "wss" : "ws"}://${location.hostname}:${ACP_PORT}/ws`;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  let ws = null;
  let wsConnected = false;
  let reconnectTimer = null;
  let pingTimer = null;
  let lastRenderedSig = "";
  let currentSessionId = null;
  let lastSnapshotBeforeApply = null;
  let isApplying = false;
  let liveTurn = null;

  const style = document.createElement("style");
  style.textContent = `
.pdfjs-viewer #sidebarContainer, .pdfjs-viewer #viewsManager, .pdfjs-viewer .viewsManager,
[class*="outline-pane"], [class*="file-outline"] { display: none !important; }
.pdfjs-viewer #viewerContainer { inset-inline-start: 0 !important; left: 0 !important; }
body.acp-hide-tex #ide-redesign-editor-panel { width: 0 !important; min-width: 0 !important; max-width: 0 !important; flex: 0 0 0px !important; overflow: hidden !important; opacity: 0 !important; pointer-events: none !important; border: none !important; padding: 0 !important; margin: 0 !important; }
body.acp-hide-tex #ide-redesign-pdf-panel { flex: 1 1 100% !important; width: 100% !important; max-width: 100% !important; }
body.acp-hide-tex.acp-drawer-open #ide-redesign-pdf-panel { padding-right: 458px !important; box-sizing: border-box !important; }
body.acp-hide-tex [aria-label="Go to code location in PDF"], body.acp-hide-tex [aria-label*="Go to PDF location in code"] { display: none !important; }

#acp-copilot-fab {
  position: fixed; right: 22px; bottom: 22px; z-index: 99990;
  display: inline-flex; align-items: center; gap: 8px;
  padding: 10px 16px; border: 1px solid rgba(29, 78, 216, 0.28); border-radius: 999px;
  background: linear-gradient(135deg, #1b2230 0%, #1d4ed8 100%); color: #fff;
  font-family: -apple-system, BlinkMacSystemFont, "Noto Sans CJK SC", "Segoe UI", sans-serif;
  font-size: 13px; font-weight: 600;
  box-shadow: 0 10px 28px rgba(27, 34, 48, 0.28); cursor: pointer;
  transition: transform 0.2s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.2s ease; user-select: none;
}
#acp-copilot-fab:hover { transform: translateY(-2px) scale(1.02); box-shadow: 0 14px 34px rgba(29, 78, 216, 0.38); }
#acp-copilot-fab .acp-dot { width: 8px; height: 8px; border-radius: 50%; background: #f59e0b; transition: background 0.2s; }
#acp-copilot-fab .acp-dot.online { background: #34d399; box-shadow: 0 0 0 0 rgba(52,211,153,.7); animation: acpPulse 2.2s infinite; }
@keyframes acpPulse { 0%{box-shadow:0 0 0 0 rgba(52,211,153,.75)} 70%{box-shadow:0 0 0 8px rgba(52,211,153,0)} 100%{box-shadow:0 0 0 0 rgba(52,211,153,0)} }

#acp-copilot-drawer {
  position: fixed; top: 48px; right: 14px; bottom: 14px; width: 450px; max-width: calc(100vw - 28px);
  z-index: 99995; display: flex; flex-direction: column; border-radius: 14px;
  background: rgba(252, 251, 248, 0.98); backdrop-filter: blur(16px);
  border: 1px solid rgba(27, 34, 48, 0.14); box-shadow: 0 24px 64px rgba(15, 23, 42, 0.24);
  font-family: -apple-system, BlinkMacSystemFont, "Noto Sans CJK SC", "Segoe UI", sans-serif; color: #1b2230;
  transform: translateX(490px); opacity: 0; pointer-events: none;
  transition: transform 0.28s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.22s ease; overflow: hidden;
}
#acp-copilot-drawer.open { transform: translateX(0); opacity: 1; pointer-events: auto; }
.acp-h { display:flex; align-items:center; justify-content:space-between; padding:10px 14px; background:linear-gradient(135deg,#1b2230 0%,#24344d 100%); color:#fff; }
.acp-hl { display:flex; align-items:center; gap:7px; }
.acp-title { font-size:14px; font-weight:700; }
.acp-badge { font-size:10px; font-weight:600; padding:2px 7px; border-radius:999px; background:rgba(52,211,153,.18); color:#6ee7b7; border:1px solid rgba(52,211,153,.35); }
.acp-badge.off { background:rgba(245,158,11,.2); color:#fcd34d; border-color:rgba(245,158,11,.4); }
.acp-ibtn { background:rgba(255,255,255,.12); color:#e2e8f0; border:none; border-radius:6px; padding:4px 8px; font-size:11.5px; cursor:pointer; }
.acp-ibtn:hover { background:rgba(255,255,255,.24); color:#fff; }
.acp-ibtn.active { background:#1d4ed8; color:#fff; }
.acp-proxy-panel { display:none; padding:10px 12px; background:#f8fafc; border-bottom:1px solid #cbd5e1; font-size:11.5px; color:#1e293b; }
.acp-proxy-panel.open { display:block; }
.acp-pm-head { display:flex; align-items:center; justify-content:space-between; margin-bottom:7px; gap:6px; }
.acp-pm-eff { font-size:10.5px; color:#0f766e; background:#ecfdf5; border:1px solid #a7f3d0; padding:2px 7px; border-radius:999px; max-width:255px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.acp-pm-modes { display:flex; gap:4px; margin-bottom:8px; }
.acp-pm-mbtn { flex:1; padding:5px 6px; border:1px solid #cbd5e1; border-radius:6px; background:#fff; color:#475569; font-size:11px; font-weight:600; cursor:pointer; }
.acp-pm-mbtn.on { background:#1d4ed8; color:#fff; border-color:#1d4ed8; }
.acp-pm-grid { display:flex; flex-direction:column; gap:6px; margin-bottom:8px; }
.acp-pm-row { display:flex; flex-direction:column; gap:2px; }
.acp-pm-row label { font-size:10.5px; font-weight:600; color:#475569; }
.acp-pm-row input { width:100%; box-sizing:border-box; padding:5px 8px; border:1px solid #cbd5e1; border-radius:6px; font-family:"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace; font-size:11px; background:#fff; color:#0f172a; outline:none; }
.acp-pm-row input:focus { border-color:#1d4ed8; box-shadow:0 0 0 2px rgba(29,78,216,.12); }
.acp-pm-sys { padding:6px 8px; border-radius:6px; background:#f1f5f9; border:1px solid #e2e8f0; font-family:"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace; font-size:10.5px; color:#475569; margin-bottom:8px; line-height:1.45; word-break:break-all; }
.acp-pm-acts { display:flex; gap:6px; }
.acp-pm-res { margin-top:7px; padding:5px 8px; border-radius:6px; font-size:11px; line-height:1.4; display:none; }
.acp-pm-res.ok { display:block; background:#dcfce7; color:#166534; border:1px solid #86efac; }
.acp-pm-res.err { display:block; background:#fee2e2; color:#991b1b; border:1px solid #fca5a5; }
.acp-pm-res.info { display:block; background:#eff4ff; color:#1e40af; border:1px solid #bfdbfe; }
.acp-sbar { display:flex; align-items:center; gap:6px; padding:6px 12px; background:#ebe6dc; border-bottom:1px solid #dcd6ca; font-size:11px; }
.acp-ssel { flex:1; min-width:0; border:1px solid #cbd5e1; border-radius:6px; padding:3px 7px; font-size:11.5px; background:#fff; color:#1e293b; font-weight:500; }
.acp-bar { display:flex; align-items:center; justify-content:space-between; gap:6px; padding:6px 12px; background:#f4f1ea; border-bottom:1px solid #e2ddd3; font-size:11px; }
.acp-pill { display:inline-flex; align-items:center; gap:4px; padding:3px 8px; border-radius:999px; background:#fff; border:1px solid #cbd5e1; color:#334155; font-weight:500; max-width:210px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.acp-pill.sel { background:#eff4ff; border-color:#93c5fd; color:#1d4ed8; }
.acp-mbtn { padding:3px 8px; border-radius:6px; border:1px solid #cbd5e1; background:#fff; color:#334155; font-size:11px; font-weight:600; cursor:pointer; }
.acp-mbtn:hover { border-color:#1d4ed8; color:#1d4ed8; background:#eff4ff; }
.acp-presets { display:flex; flex-wrap:wrap; gap:5px; padding:7px 12px 6px; background:#fcfbf8; border-bottom:1px solid #ece8df; }
.acp-chip { padding:4px 9px; border-radius:999px; border:1px solid #dbe2ec; background:#fff; color:#334155; font-size:11px; font-weight:500; cursor:pointer; transition:all .15s; }
.acp-chip:hover { border-color:#1d4ed8; color:#1d4ed8; background:#eff4ff; transform:translateY(-1px); }
.acp-msgs { flex:1; overflow-y:auto; padding:8px 10px; display:flex; flex-direction:column; gap:8px; }
.acp-msg { padding:7px 10px; border-radius:9px; font-size:11.5px; line-height:1.5; animation:acpIn .2s ease; }
@keyframes acpIn { from{opacity:0;transform:translateY(5px)} to{opacity:1;transform:translateY(0)} }
.acp-msg.user { align-self:flex-end; max-width:90%; background:#1d4ed8; color:#fff; border-bottom-right-radius:3px; }
.acp-msg.user .acp-stag { display:inline-block; font-size:9.5px; background:rgba(255,255,255,.18); padding:1px 5px; border-radius:4px; margin-bottom:3px; }
.acp-msg.assistant { align-self:stretch; background:#fff; border:1px solid #e2e8f0; color:#1e293b; box-shadow:0 1px 4px rgba(15,23,42,.04); }
.acp-msg.system { align-self:stretch; background:#eff4ff; border:1px solid #bfdbfe; color:#1e40af; font-size:11px; }
.acp-think { display:flex; align-items:center; gap:7px; color:#1d4ed8; font-weight:600; font-size:11px; margin-bottom:5px; }
.acp-spin { width:12px; height:12px; border:2px solid rgba(29,78,216,.2); border-top-color:#1d4ed8; border-radius:50%; animation:acpSpin .75s linear infinite; flex-shrink:0; }
@keyframes acpSpin { to{transform:rotate(360deg)} }
.acp-tdet { margin-bottom:6px; border:1px solid #e2e8f0; border-radius:7px; background:#f8fafc; overflow:hidden; }
.acp-tdet summary { cursor:pointer; padding:4px 8px; font-size:10.5px; font-weight:600; color:#475569; list-style:none; display:flex; justify-content:space-between; user-select:none; }
.acp-tdet summary::-webkit-details-marker { display:none; }
.acp-tbody { padding:5px 8px 7px; border-top:1px solid #e2e8f0; font-size:10.5px; color:#64748b; white-space:pre-wrap; word-break:break-word; max-height:150px; overflow-y:auto; line-height:1.45; }
.acp-tools { display:flex; flex-direction:column; gap:4px; margin-bottom:6px; }
.acp-tool { border:1px solid #dbe2ec; border-radius:7px; background:#fafbfc; overflow:hidden; }
.acp-tool summary { cursor:pointer; padding:4px 7px; font-size:10.5px; display:flex; align-items:center; justify-content:space-between; gap:5px; list-style:none; user-select:none; background:#f1f5f9; }
.acp-tool summary::-webkit-details-marker { display:none; }
.acp-tl { display:flex; align-items:center; gap:4px; min-width:0; overflow:hidden; }
.acp-tn { font-family:"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace; font-size:9.8px; font-weight:700; color:#1d4ed8; background:#eff4ff; padding:0.5px 4px; border-radius:4px; flex-shrink:0; }
.acp-tt { color:#334155; font-weight:500; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.acp-ts { font-size:9.5px; font-weight:700; padding:0.5px 5px; border-radius:999px; flex-shrink:0; }
.acp-ts.run { background:#dbeafe; color:#1d4ed8; } .acp-ts.ok { background:#dcfce7; color:#15803d; } .acp-ts.err { background:#fee2e2; color:#b91c1c; }
.acp-tb { padding:5px 7px; border-top:1px solid #e2e8f0; font-family:"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace; font-size:10px; line-height:1.4; color:#334155; max-height:160px; overflow:auto; white-space:pre-wrap; word-break:break-all; }
.acp-tsec { font-size:9.5px; font-weight:700; color:#64748b; text-transform:uppercase; margin:2px 0 1px; }
.acp-diffs { margin-top:6px; border:1px solid #e4e4e7; border-radius:7px; background:#fafafa; overflow:hidden; }
.acp-diffs-bar { list-style:none; cursor:pointer; display:flex; align-items:center; justify-content:space-between; gap:6px; padding:3.5px 8px; min-height:24px; background:#f4f4f5; font-size:10px; color:#52525b; font-weight:600; user-select:none; transition:background .12s; }
.acp-diffs-bar::-webkit-details-marker { display:none; }
.acp-diffs-bar:hover { background:#ececef; }
details.acp-diffs[open] > .acp-diffs-bar { border-bottom:1px solid #e4e4e7; }
.acp-diffs-bar-l { display:inline-flex; align-items:center; gap:5px; min-width:0; }
.acp-d-gchev { font-size:8px; color:#a1a1aa; transition:transform .15s ease; display:inline-block; flex-shrink:0; }
details.acp-diffs[open] > .acp-diffs-bar .acp-d-gchev { transform:rotate(90deg); color:#52525b; }
.acp-diff { border-bottom:1px solid #f0f0f2; background:#fff; }
.acp-diff:last-child { border-bottom:none; }
.acp-diff summary { list-style:none; cursor:pointer; display:flex; align-items:center; gap:5px; padding:3px 7px; min-height:24px; user-select:none; }
.acp-diff summary::-webkit-details-marker { display:none; }
.acp-diff summary:hover { background:#fafafa; }
.acp-d-chev { font-size:8px; color:#a1a1aa; transition:transform .15s ease; flex-shrink:0; }
.acp-diff[open] .acp-d-chev { transform:rotate(90deg); color:#52525b; }
.acp-d-ln { font-family:"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace; font-size:9px; color:#71717a; background:#f4f4f5; padding:0.5px 4px; border-radius:3px; flex-shrink:0; }
.acp-d-rsn { flex:1; min-width:0; font-size:10.5px; line-height:1.3; color:#27272a; font-weight:500; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.acp-d-stat { font-family:"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace; font-size:9px; display:inline-flex; gap:3px; flex-shrink:0; }
.acp-d-stat .dm { color:#be123c; } .acp-d-stat .dp { color:#15803d; }
.acp-db { padding:5px 8px 6px; border-top:1px solid #f4f4f5; background:#fcfcfd; font-family:"JetBrains Mono","DejaVu Sans Mono",Menlo,monospace; font-size:9.8px; line-height:1.48; color:#52525b; max-height:115px; overflow-y:auto; white-space:pre-wrap; word-break:break-word; }
.acp-db .ctx { color:#a1a1aa; }
.acp-db del { background:rgba(225,29,72,.09); color:#9f1239; text-decoration:line-through; text-decoration-color:rgba(159,18,57,.45); padding:0 2px; border-radius:2px; }
.acp-db ins { background:rgba(16,185,129,.11); color:#065f46; text-decoration:none; padding:0 2px; border-radius:2px; }
.acp-bone { padding:1.5px 6px; border:1px solid #18181b; border-radius:4px; background:#18181b; color:#fff; font-size:9.5px; font-weight:600; cursor:pointer; flex-shrink:0; transition:all .14s; line-height:1.35; }
.acp-bone:hover { background:#27272a; }
.acp-bone.done { background:transparent; color:#71717a; border-color:#e4e4e7; font-weight:500; }
.acp-bone.done:hover { color:#18181b; border-color:#a1a1aa; background:#f4f4f5; }
.acp-bone:disabled { opacity:.5; cursor:wait; }
.acp-ball { padding:1.5px 7px; border:1px solid #18181b; border-radius:4px; background:#18181b; color:#fff; font-size:9.5px; font-weight:600; cursor:pointer; transition:all .14s; line-height:1.35; flex-shrink:0; }
.acp-ball:hover { background:#27272a; }
.acp-ball.done { background:transparent; color:#71717a; border-color:#e4e4e7; font-weight:500; }
.acp-ball:disabled { opacity:.5; cursor:wait; }
.acp-meta { font-size:9.8px; color:#a1a1aa; margin-top:4px; }
.acp-in { padding:10px 12px 12px; background:#fff; border-top:1px solid #e2ddd3; }
.acp-irow { display:flex; gap:8px; align-items:flex-end; }
#acp-prompt { flex:1; min-height:52px; max-height:130px; resize:vertical; padding:8px 10px; border:1px solid #cbd5e1; border-radius:9px; font-size:12.5px; font-family:inherit; background:#fcfbf8; color:#0f172a; outline:none; }
#acp-prompt:focus { border-color:#1d4ed8; box-shadow:0 0 0 3px rgba(29,78,216,.12); background:#fff; }
#acp-send { padding:9px 14px; height:38px; border:none; border-radius:9px; background:#1d4ed8; color:#fff; font-size:12.5px; font-weight:600; cursor:pointer; }
#acp-send:disabled { background:#94a3b8; cursor:wait; }
.acp-ctrl { display:flex; align-items:center; justify-content:space-between; gap:6px; margin-top:7px; font-size:11px; color:#64748b; }
.acp-ctrl label { display:inline-flex; align-items:center; gap:4px; margin:0; cursor:pointer; }
.acp-ctrl select { border:1px solid #cbd5e1; border-radius:5px; padding:2px 5px; font-size:11px; background:#fff; color:#334155; max-width:165px; }

.acp-ov { position:fixed; pointer-events:none; z-index:99985; border-radius:4px; transition:all .1s ease-out; }
.acp-scan { background:linear-gradient(90deg,rgba(245,158,11,.14) 0%,rgba(245,158,11,.46) 50%,rgba(239,68,68,.24) 100%); border:1px solid rgba(239,68,68,.55); box-shadow:0 0 18px rgba(245,158,11,.35); animation:acpScan .42s ease-in-out; }
@keyframes acpScan { 0%{opacity:0;transform:scaleX(.2);transform-origin:left} 50%{opacity:1;transform:scaleX(1)} 100%{opacity:.8} }
.acp-caret { width:3px; background:linear-gradient(180deg,#10b981 0%,#1d4ed8 100%); box-shadow:0 0 12px 3px rgba(16,185,129,.8); border-radius:2px; animation:acpGlow .42s ease-in-out infinite alternate; }
@keyframes acpGlow { from{opacity:.85;transform:scaleY(1)} to{opacity:1;transform:scaleY(1.14)} }
.acp-flash { background:linear-gradient(90deg,rgba(16,185,129,.30) 0%,rgba(52,211,153,.16) 70%,rgba(16,185,129,0) 100%); border-left:3px solid #10b981; animation:acpFlash 1.25s cubic-bezier(.22,1,.36,1) forwards; }
@keyframes acpFlash { 0%{opacity:1} 55%{opacity:.85} 100%{opacity:0} }
.acp-fbadge { position:fixed; z-index:99988; pointer-events:none; padding:4px 10px; border-radius:999px; background:linear-gradient(135deg,#1b2230 0%,#0f766e 100%); color:#fff; font-size:11px; font-weight:600; box-shadow:0 8px 20px rgba(15,118,110,.35); display:inline-flex; align-items:center; gap:6px; animation:acpIn .18s ease; }
`;
  document.head.appendChild(style);

  function getEditorView() {
    const cmContent = document.querySelector(".cm-content");
    if (cmContent && cmContent.cmView && cmContent.cmView.view) return cmContent.cmView.view;
    const cmEditor = document.querySelector(".cm-editor");
    if (cmEditor && cmEditor.cmView && cmEditor.cmView.view) return cmEditor.cmView.view;
    const cmLine = document.querySelector(".cm-line");
    if (cmLine && cmLine.cmView) {
      let cur = cmLine.cmView;
      while (cur && !cur.view && cur.parent) cur = cur.parent;
      if (cur && cur.view) return cur.view;
    }
    return null;
  }

  function getDocAndSelection() {
    const view = getEditorView();
    if (!view) return null;
    const doc = view.state.doc.toString();
    const sel = view.state.selection.main;
    const selText = sel.to > sel.from ? doc.slice(sel.from, sel.to) : "";
    const startLine = view.state.doc.lineAt(sel.from).number;
    const endLine = view.state.doc.lineAt(sel.to).number;
    return { view, doc, selText, from: sel.from, to: sel.to, startLine, endLine, selLabel: selText.trim() ? `L${startLine}-L${endLine}` : "" };
  }

  function triggerRecompile() {
    const btn =
      document.querySelector(".btn-recompile") ||
      document.querySelector('button[aria-label*="Recompile"]') ||
      document.querySelector('button[aria-label*="Compile"]') ||
      Array.from(document.querySelectorAll("button")).find((b) => /recompile|重新编译|编译/i.test((b.textContent || "").trim()));
    if (btn && !btn.disabled) { btn.click(); return true; }
    const view = getEditorView();
    if (view && view.contentDOM) view.contentDOM.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", ctrlKey: true, bubbles: true }));
    return false;
  }

  function escapeHtml(s) {
    return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function toolKindIcon(kind, name) {
    const k = (kind || "").toLowerCase(), n = (name || "").toLowerCase();
    if (k === "read" || n.includes("read") || n.includes("view")) return "📖";
    if (k === "search" || n.includes("grep") || n.includes("find") || n.includes("search")) return "🔍";
    if (k === "fetch" || n.includes("web") || n.includes("http")) return "🌐";
    return "🔧";
  }

  function renderToolCardHtml(t) {
    const st = (t.status || "in_progress").toLowerCase();
    const stCls = st === "completed" ? "ok" : (st === "failed" || st === "error" ? "err" : "run");
    const stText = st === "completed" ? "✓ Done" : (st === "failed" || st === "error" ? "✕ Failed" : "⏳ Running");
    const argsStr = t.args && Object.keys(t.args).length ? JSON.stringify(t.args, null, 2) : "";
    const outStr = t.output || "";
    return `
      <details class="acp-tool" data-tid="${escapeHtml(t.toolCallId || "")}">
        <summary>
          <span class="acp-tl">
            <span>${toolKindIcon(t.kind, t.name)}</span>
            <span class="acp-tn">${escapeHtml(t.name || "tool")}</span>
            <span class="acp-tt">${escapeHtml(t.title || "")}</span>
          </span>
          <span class="acp-ts ${stCls}">${stText}</span>
        </summary>
        <div class="acp-tb">
          ${argsStr ? `<div class="acp-tsec">Args</div>${escapeHtml(argsStr)}` : ""}
          ${outStr ? `<div class="acp-tsec">Output</div>${escapeHtml(outStr)}` : (!argsStr ? "(No details)" : "")}
        </div>
      </details>`;
  }

  function createOv(cls, rect) {
    const el = document.createElement("div");
    el.className = "acp-ov " + cls;
    el.style.left = rect.left + "px"; el.style.top = rect.top + "px";
    el.style.width = Math.max(rect.width, 6) + "px"; el.style.height = Math.max(rect.height, 16) + "px";
    document.body.appendChild(el);
    return el;
  }

  function showLiveBadge(text, rect) {
    const old = document.getElementById("acp-live-b"); if (old) old.remove();
    const b = document.createElement("div");
    b.id = "acp-live-b"; b.className = "acp-fbadge";
    b.innerHTML = `<span class="acp-spin" style="border-color:rgba(255,255,255,.3);border-top-color:#6ee7b7;width:11px;height:11px;"></span><span>${escapeHtml(text)}</span>`;
    b.style.top = Math.max(54, rect.top - 30) + "px";
    b.style.left = Math.min(window.innerWidth - 480, Math.max(20, rect.left)) + "px";
    document.body.appendChild(b);
  }
  function hideLiveBadge() { const old = document.getElementById("acp-live-b"); if (old) old.remove(); }

  function findFlexibleSpan(doc, needle) {
    if (!needle) return null;
    let idx = doc.indexOf(needle);
    if (idx !== -1) return { from: idx, to: idx + needle.length };
    const trimmed = needle.trim();
    if (!trimmed) return null;
    idx = doc.indexOf(trimmed);
    if (idx !== -1) return { from: idx, to: idx + trimmed.length };
    const tokens = trimmed.split(/\s+/).filter(Boolean);
    if (tokens.length > 0 && tokens.length <= 200) {
      const pattern = tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
      try {
        const m = new RegExp(pattern).exec(doc);
        if (m) return { from: m.index, to: m.index + m[0].length };
      } catch (e) {}
    }
    return null;
  }

  function highlightSpanInView(view, from, to) {
    view.dispatch({ selection: { anchor: from, head: to }, scrollIntoView: true });
    setTimeout(() => {
      const edRect = view.scrollDOM.getBoundingClientRect();
      const cStart = view.coordsAtPos(from);
      const cEnd = view.coordsAtPos(Math.min(to, from + 200)) || cStart;
      if (cStart) {
        const flash = createOv("acp-flash", {
          left: edRect.left + 4,
          top: Math.max(edRect.top, cStart.top - 2),
          width: edRect.width - 14,
          height: Math.min(Math.max(22, (cEnd ? cEnd.bottom : cStart.bottom) - cStart.top + 6), 130),
        });
        setTimeout(() => flash.remove(), 1300);
      }
    }, 100);
  }

  function locateEditInEditor(edit) {
    const view = getEditorView();
    if (!view) return addMessage("system", "Open a .tex file in the editor first.");
    const doc = view.state.doc.toString();
    const span = findFlexibleSpan(doc, edit.replacement) || findFlexibleSpan(doc, edit.target);
    if (span) highlightSpanInView(view, span.from, span.to);
    else addMessage("system", "This snippet is no longer present in the document (it may have been overwritten).");
  }

  async function animateSingleEdit(view, edit) {
    const doc = view.state.doc.toString();
    const span = findFlexibleSpan(doc, edit.target);
    if (!span) {
      const repSpan = findFlexibleSpan(doc, edit.replacement);
      if (repSpan) {
        highlightSpanInView(view, repSpan.from, repSpan.to);
        return { applied: false, alreadyApplied: true };
      }
      return { applied: false, alreadyApplied: false };
    }
    const from = span.from;
    const to = span.to;

    if (document.body.classList.contains("acp-hide-tex")) {
      view.dispatch({ changes: { from, to, insert: edit.replacement || "" } });
      return { applied: true, alreadyApplied: false };
    }

    view.dispatch({ selection: { anchor: from, head: to }, scrollIntoView: true });
    await sleep(140);

    const edRect = view.scrollDOM.getBoundingClientRect();
    const cStart = view.coordsAtPos(from) || { left: edRect.left + 40, top: edRect.top + 80, bottom: edRect.top + 98 };
    const cEnd = view.coordsAtPos(Math.min(to, from + 180)) || cStart;
    const scanRect = { left: edRect.left + 4, top: Math.max(edRect.top, cStart.top - 2), width: edRect.width - 14, height: Math.min(Math.max(22, cEnd.bottom - cStart.top + 4), 110) };

    showLiveBadge(edit.reason ? `ACP Editing: ${edit.reason}` : "ACP Editing...", scanRect);
    const scan = createOv("acp-scan", scanRect);
    await sleep(380); scan.remove();

    let rem = to - from;
    const delStep = Math.ceil(rem / Math.min(6, Math.max(1, Math.ceil(rem / 40))));
    while (rem > 0) {
      const cut = Math.min(rem, delStep);
      view.dispatch({ changes: { from: from + rem - cut, to: from + rem, insert: "" } });
      rem -= cut;
      await sleep(22);
    }

    const rep = edit.replacement || "";
    const caret = createOv("acp-caret", { left: cStart.left, top: cStart.top, width: 3, height: Math.max(18, cStart.bottom - cStart.top) });
    const targetMs = Math.min(1250, Math.max(360, rep.length * 8));
    const frameMs = 18;
    const chunkSize = Math.max(1, Math.ceil(rep.length / Math.max(1, Math.round(targetMs / frameMs))));

    let curPos = from;
    for (let i = 0; i < rep.length; i += chunkSize) {
      const piece = rep.slice(i, i + chunkSize);
      view.dispatch({ changes: { from: curPos, to: curPos, insert: piece }, selection: { anchor: curPos + piece.length } });
      curPos += piece.length;
      const cNow = view.coordsAtPos(curPos);
      if (cNow) { caret.style.left = cNow.left + "px"; caret.style.top = cNow.top + "px"; caret.style.height = Math.max(18, cNow.bottom - cNow.top) + "px"; }
      await sleep(frameMs);
    }
    caret.remove();

    const cNewStart = view.coordsAtPos(from) || cStart;
    const cNewEnd = view.coordsAtPos(curPos) || cNewStart;
    const flash = createOv("acp-flash", { left: edRect.left + 4, top: Math.max(edRect.top, cNewStart.top - 2), width: edRect.width - 14, height: Math.min(Math.max(22, cNewEnd.bottom - cNewStart.top + 6), 130) });
    setTimeout(() => flash.remove(), 1300);
    return { applied: true };
  }

  async function applyEditsWithAnimation(edits, msgId, autoCompile = true, autoSync = true) {
    if (isApplying) return { appliedIds: [], alreadyIds: [] };
    const view = getEditorView();
    if (!view) { addMessage("system", "Open a .tex file in the editor first."); return { appliedIds: [], alreadyIds: [] }; }
    isApplying = true;
    lastSnapshotBeforeApply = view.state.doc.toString();
    const appliedIds = [];
    const alreadyIds = [];
    try {
      for (const e of edits) {
        const r = await animateSingleEdit(view, e);
        if (r.applied) { e.applied = true; appliedIds.push(e.id); }
        else if (r.alreadyApplied) { e.applied = true; alreadyIds.push(e.id); }
        await sleep(160);
      }
      hideLiveBadge();
      const doneIds = appliedIds.concat(alreadyIds);
      if (doneIds.length > 0 && msgId && wsConnected) {
        ws.send(JSON.stringify({ action: "mark_applied", sessionId: currentSessionId, msgId, editIds: doneIds }));
      }
      if (appliedIds.length > 0) {
        if (autoCompile) { await sleep(180); triggerRecompile(); }
        if (autoSync && wsConnected) ws.send(JSON.stringify({ action: "sync_disk", content: view.state.doc.toString(), compile_pdf: true }));
        const extra = alreadyIds.length ? ` (${alreadyIds.length} already active)` : "";
        addMessage("system", `✨ Applied ${appliedIds.length}/${edits.length} edit(s)${extra}${autoCompile ? " + triggered recompile" : ""}.`);
      } else if (alreadyIds.length > 0) {
        addMessage("system", "✅ Edit is already applied in the editor (scrolled & highlighted).");
      } else {
        addMessage("system", "⚠️ Original text was modified manually and could not be matched. Please ask ACP Copilot to regenerate.");
      }
      return { appliedIds, alreadyIds };
    } finally {
      hideLiveBadge();
      isApplying = false;
    }
  }

  function undoLastApply() {
    if (!lastSnapshotBeforeApply) return addMessage("system", "No ACP edit snapshot to undo.");
    const view = getEditorView(); if (!view) return;
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: lastSnapshotBeforeApply } });
    lastSnapshotBeforeApply = null;
    triggerRecompile();
    addMessage("system", "↩ Restored previous snapshot and recompiled.");
  }

  const fab = document.createElement("button");
  fab.id = "acp-copilot-fab";
  fab.innerHTML = `<span class="acp-dot" id="acp-dot"></span><span>ACP Copilot ✦</span>`;
  document.body.appendChild(fab);

  const drawer = document.createElement("aside");
  drawer.id = "acp-copilot-drawer";
  drawer.innerHTML = `
    <div class="acp-h">
      <div class="acp-hl"><span class="acp-title">Overleaf ACP Copilot</span><span class="acp-badge off" id="acp-badge">Connecting...</span></div>
      <div style="display:flex;gap:5px;">
        <button class="acp-ibtn" id="acp-proxy-btn" title="Outbound Proxy Settings">🌐 Proxy</button>
        <button class="acp-ibtn" id="acp-new" title="New session (archives history)">+ New</button>
        <button class="acp-ibtn" id="acp-undo" title="Undo last animated edit">↩ Undo</button>
        <button class="acp-ibtn" id="acp-close">✕</button>
      </div>
    </div>
    <div class="acp-proxy-panel" id="acp-proxy-panel">
      <div class="acp-pm-head">
        <span style="font-weight:700;">🌐 ACP Outbound Proxy</span>
        <span class="acp-pm-eff" id="acp-pm-eff">System</span>
      </div>
      <div class="acp-pm-modes" id="acp-pm-modes">
        <button class="acp-pm-mbtn on" data-mode="system" type="button">System Env</button>
        <button class="acp-pm-mbtn" data-mode="custom" type="button">Custom</button>
        <button class="acp-pm-mbtn" data-mode="direct" type="button">Direct</button>
      </div>
      <div class="acp-pm-sys" id="acp-pm-sys">Inherits shell / .env HTTP_PROXY &amp; HTTPS_PROXY.</div>
      <div class="acp-pm-grid" id="acp-pm-fields" style="display:none;">
        <div class="acp-pm-row"><label>HTTP_PROXY</label><input id="acp-pm-http" type="text" placeholder="http://127.0.0.1:7890 or http://user:pass@host:port" autocomplete="off" /></div>
        <div class="acp-pm-row"><label>HTTPS_PROXY <span style="font-weight:400;color:#94a3b8;">(defaults to HTTP_PROXY)</span></label><input id="acp-pm-https" type="text" placeholder="Optional — leave blank to reuse HTTP_PROXY" autocomplete="off" /></div>
        <div class="acp-pm-row"><label>ALL_PROXY <span style="font-weight:400;color:#94a3b8;">(optional, supports socks5h://)</span></label><input id="acp-pm-all" type="text" placeholder="socks5h://127.0.0.1:7891" autocomplete="off" /></div>
        <div class="acp-pm-row"><label>NO_PROXY</label><input id="acp-pm-no" type="text" placeholder="localhost,127.0.0.1,::1" autocomplete="off" /></div>
      </div>
      <div class="acp-pm-acts">
        <button class="acp-mbtn" id="acp-pm-test" type="button" style="flex:0 0 auto;padding:6px 10px;">🔌 Test</button>
        <button class="acp-bone" id="acp-pm-save" type="button">💾 Save &amp; Reload ACP</button>
      </div>
      <div class="acp-pm-res" id="acp-pm-res"></div>
    </div>
    <div class="acp-sbar"><span>📜 History</span><select class="acp-ssel" id="acp-ssel"><option value="">Current session</option></select></div>
    <div class="acp-bar">
      <span class="acp-pill" id="acp-ctx">📄 Full document</span>
      <div style="display:flex;gap:5px;">
        <button class="acp-mbtn" id="acp-hide-tex" title="Hide or show Overleaf .tex source pane">🙈 Hide .tex</button>
        <button class="acp-mbtn" id="acp-pull">↓ Pull Disk</button>
        <button class="acp-mbtn" id="acp-push">↑ Save Disk</button>
      </div>
    </div>
    <div class="acp-presets">
      <button class="acp-chip" data-p="Polish the selected text (or full document) to sound concise, technical, and natural while preserving all metrics and LaTeX syntax.">✨ Polish</button>
      <button class="acp-chip" data-p="Tighten the 1-2 most verbose bullets by ~1 line each without losing key achievements so the document fits cleanly within its page budget.">✂️ Tighten</button>
      <button class="acp-chip" data-p="Review this document critically as a senior hiring manager / reviewer and propose concrete phrasing improvements.">🔍 Critique</button>
      <button class="acp-chip" data-p="Check for LaTeX syntax issues, unescaped %, spacing, and formatting consistency, and fix any defects.">🛠 Lint LaTeX</button>
    </div>
    <div class="acp-msgs" id="acp-msgs"></div>
    <div class="acp-in">
      <div class="acp-irow">
        <textarea id="acp-prompt" placeholder="Ask ACP Copilot to edit or review... (Enter to send, Shift+Enter for newline)"></textarea>
        <button id="acp-send">Send</button>
      </div>
      <div class="acp-ctrl">
        <label><input type="checkbox" id="acp-auto" checked /> Auto-apply</label>
        <label><input type="checkbox" id="acp-sync" checked /> Sync disk</label>
        <select id="acp-model" title="ACP Model"><option value="">Default model</option></select>
      </div>
    </div>
  `;
  document.body.appendChild(drawer);

  const msgBox = drawer.querySelector("#acp-msgs");
  const promptInput = drawer.querySelector("#acp-prompt");
  const sendBtn = drawer.querySelector("#acp-send");
  const ctxPill = drawer.querySelector("#acp-ctx");
  const connBadge = drawer.querySelector("#acp-badge");
  const dotEl = fab.querySelector("#acp-dot");
  const modelSel = drawer.querySelector("#acp-model");
  const sessSel = drawer.querySelector("#acp-ssel");
  const autoApplyChk = drawer.querySelector("#acp-auto");
  const autoSyncChk = drawer.querySelector("#acp-sync");
  const proxyBtn = drawer.querySelector("#acp-proxy-btn");
  const proxyPanel = drawer.querySelector("#acp-proxy-panel");
  const pmEff = drawer.querySelector("#acp-pm-eff");
  const pmSys = drawer.querySelector("#acp-pm-sys");
  const pmFields = drawer.querySelector("#acp-pm-fields");
  const pmHttp = drawer.querySelector("#acp-pm-http");
  const pmHttps = drawer.querySelector("#acp-pm-https");
  const pmAll = drawer.querySelector("#acp-pm-all");
  const pmNo = drawer.querySelector("#acp-pm-no");
  const pmTestBtn = drawer.querySelector("#acp-pm-test");
  const pmSaveBtn = drawer.querySelector("#acp-pm-save");
  const pmRes = drawer.querySelector("#acp-pm-res");
  let proxyMode = "system";

  function setProxyModeUI(mode) {
    proxyMode = mode || "system";
    proxyPanel.querySelectorAll(".acp-pm-mbtn").forEach((b) => b.classList.toggle("on", b.getAttribute("data-mode") === proxyMode));
    pmFields.style.display = proxyMode === "custom" ? "flex" : "none";
    pmSys.style.display = proxyMode === "custom" ? "none" : "block";
    if (proxyMode === "direct") pmSys.textContent = "Direct mode: strips HTTP_PROXY / HTTPS_PROXY / ALL_PROXY from the ACP agent.";
  }

  function applyProxyState(p) {
    if (!p) return;
    pmEff.textContent = p.effective || p.mode || "System";
    pmEff.title = p.effective || "";
    proxyBtn.title = `Proxy: ${p.effective || p.mode}`;
    pmHttp.value = p.http_proxy || "";
    pmHttps.value = p.https_proxy || "";
    pmAll.value = p.all_proxy || "";
    pmNo.value = p.no_proxy || "localhost,127.0.0.1,::1";
    setProxyModeUI(p.mode || "system");
    if (p.mode === "system") {
      const se = p.system_env || {};
      const parts = [se.http_proxy ? `HTTP=${se.http_proxy}` : "", se.https_proxy ? `HTTPS=${se.https_proxy}` : "", se.all_proxy ? `ALL=${se.all_proxy}` : ""].filter(Boolean);
      pmSys.textContent = parts.length ? `Inherited env: ${parts.join(" · ")}` : "Inherited env: (none — direct connection)";
    }
  }

  function readProxyForm() {
    return {
      mode: proxyMode,
      http_proxy: pmHttp.value.trim(),
      https_proxy: pmHttps.value.trim(),
      all_proxy: pmAll.value.trim(),
      no_proxy: pmNo.value.trim(),
    };
  }

  function showProxyMsg(cls, txt) {
    pmRes.className = "acp-pm-res " + cls;
    pmRes.textContent = txt;
  }

  function addMessage(role, html) {
    const d = document.createElement("div"); d.className = "acp-msg " + role; d.innerHTML = html;
    msgBox.appendChild(d); msgBox.scrollTop = msgBox.scrollHeight; return d;
  }

  function renderWelcome() {
    msgBox.innerHTML = `<div class="acp-msg system">🚀 <b>Connected via Official ACP v1 (Zero Proxy)</b><br>Select any LaTeX snippet or ask about the whole document (<b>Enter</b> to send, <b>Shift+Enter</b> for newline, <code>Ctrl/Cmd+K</code> to toggle).</div>`;
  }

  function updateSessionDropdown(sessions, activeId) {
    if (!Array.isArray(sessions)) return;
    currentSessionId = activeId || currentSessionId;
    sessSel.innerHTML = sessions.map((s) => `<option value="${escapeHtml(s.id)}" ${s.id === currentSessionId ? "selected" : ""}>${escapeHtml(s.title)} (${s.count})</option>`).join("");
  }

  function renderHistoryMessages(messages) {
    renderWelcome();
    if (!Array.isArray(messages) || !messages.length) return;
    for (const m of messages) {
      if (m.role === "user") {
        const tag = m.selection_label ? `<div class="acp-stag">✂️ ${escapeHtml(m.selection_label)}</div><br>` : "";
        addMessage("user", `${tag}${escapeHtml(m.text).replace(/\n/g, "<br>")}`);
      } else if (m.role === "assistant") {
        renderAssistantMessage(addMessage("assistant", ""), m, false);
      }
    }
    msgBox.scrollTop = msgBox.scrollHeight;
  }

  function renderAssistantMessage(container, m, allowAutoApply) {
    const edits = (m.edits || []).filter((e) => e.matched);
    const tools = m.tools || [];
    const thought = (m.thought || "").trim();
    let html = "";
    if (thought) html += `<details class="acp-tdet"><summary><span>💭 Thinking (${thought.length} chars)</span><span style="color:#94a3b8;">▾</span></summary><div class="acp-tbody">${escapeHtml(thought)}</div></details>`;
    if (tools.length) html += `<div class="acp-tools">${tools.map(renderToolCardHtml).join("")}</div>`;
    html += `<div>${escapeHtml(m.reply || "").replace(/\n/g, "<br>")}</div>`;

    const meta = [];
    if (m.elapsed) meta.push(`⚡ ${m.elapsed}s`);
    if (tools.length) meta.push(`🔧 ${tools.length} tool(s)`);
    if (edits.length) meta.push(`✏️ ${edits.length} edit(s)`);
    if (m.modelId) meta.push(m.modelId);
    if (meta.length) html += `<div class="acp-meta">${escapeHtml(meta.join(" · "))}</div>`;

    function buildInlineDiffHtml(oldStr, newStr) {
      const a = String(oldStr || ""), b = String(newStr || "");
      let p = 0; const minL = Math.min(a.length, b.length);
      while (p < minL && a[p] === b[p]) p++;
      let s = 0; while (s < minL - p && a[a.length - 1 - s] === b[b.length - 1 - s]) s++;
      const pre = a.slice(Math.max(0, p - 22), p), suf = s > 0 ? a.slice(a.length - s, Math.min(a.length, a.length - s + 22)) : "";
      const rm = a.slice(p, a.length - s), ins = b.slice(p, b.length - s);
      const preH = (p > 22 ? "…" : "") + escapeHtml(pre), sufH = escapeHtml(suf) + (s > 22 ? "…" : "");
      return { rmN: rm.length, addN: ins.length, html: `${preH ? `<span class="ctx">${preH}</span>` : ""}${rm ? `<del>${escapeHtml(rm)}</del>` : ""}${rm && ins ? " " : ""}${ins ? `<ins>${escapeHtml(ins)}</ins>` : ""}${sufH ? `<span class="ctx">${sufH}</span>` : ""}` };
    }

    const allApplied = edits.length > 0 && edits.every((e) => e.applied);
    if (edits.length) {
      const parsed = edits.map((e) => buildInlineDiffHtml(e.target, e.replacement));
      const totRm = parsed.reduce((s, d) => s + d.rmN, 0), totAdd = parsed.reduce((s, d) => s + d.addN, 0);
      if (edits.length > 1) {
        html += `<details class="acp-diffs"${allApplied ? "" : " open"}><summary class="acp-diffs-bar"><span class="acp-diffs-bar-l"><span class="acp-d-gchev">▸</span><span>${edits.length} edits</span><span class="acp-d-stat">${totRm ? `<span class="dm">-${totRm}</span>` : ""}${totAdd ? `<span class="dp">+${totAdd}</span>` : ""}</span></span><button type="button" class="acp-ball${allApplied ? " done" : ""}">${allApplied ? "✓ Applied" : "Apply all"}</button></summary>`;
      } else {
        html += `<div class="acp-diffs">`;
      }
      edits.forEach((e, idx) => {
        const d = parsed[idx];
        const openAttr = (!e.applied && edits.length === 1) ? " open" : "";
        html += `
          <details class="acp-diff"${openAttr}>
            <summary>
              <span class="acp-d-chev">▸</span>
              ${e.line > 0 ? `<span class="acp-d-ln">L${e.line}</span>` : ""}
              <span class="acp-d-rsn" title="${escapeHtml(e.reason || "")}">${escapeHtml(e.reason || `Edit #${idx + 1}`)}</span>
              <span class="acp-d-stat">${d.rmN ? `<span class="dm">-${d.rmN}</span>` : ""}${d.addN ? `<span class="dp">+${d.addN}</span>` : ""}</span>
              <button type="button" class="acp-bone${e.applied ? " done" : ""}" data-single="${idx}">${e.applied ? "✓ Applied" : "Apply"}</button>
            </summary>
            <div class="acp-db">${d.html}</div>
          </details>`;
      });
      html += edits.length > 1 ? `</details>` : `</div>`;
    }
    container.innerHTML = html;

    const refreshButtons = () => {
      container.querySelectorAll("[data-single]").forEach((b) => {
        const i = parseInt(b.getAttribute("data-single"), 10);
        if (edits[i] && edits[i].applied) { b.classList.add("done"); b.textContent = "✓ Applied"; const det = b.closest("details.acp-diff"); if (det) det.open = false; }
      });
      const ab = container.querySelector(".acp-ball");
      if (ab && edits.every((e) => e.applied)) { ab.classList.add("done"); ab.textContent = "✓ Applied"; const grp = container.querySelector("details.acp-diffs"); if (grp) grp.open = false; }
    };

    const singleBtns = Array.from(container.querySelectorAll("[data-single]"));
    singleBtns.forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        const idx = parseInt(btn.getAttribute("data-single"), 10);
        if (edits[idx].applied) { locateEditInEditor(edits[idx]); return; }
        btn.disabled = true; btn.textContent = "Applying…";
        await applyEditsWithAnimation([edits[idx]], m.id, true, autoSyncChk.checked);
        btn.disabled = false;
        refreshButtons();
      });
    });

    const allBtn = container.querySelector(".acp-ball");
    if (allBtn) {
      allBtn.addEventListener("click", async (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        const pending = edits.filter((e) => !e.applied);
        if (!pending.length) { const grp = container.querySelector("details.acp-diffs"); if (grp) grp.open = !grp.open; return; }
        allBtn.disabled = true; allBtn.textContent = "Applying…";
        await applyEditsWithAnimation(pending, m.id, true, autoSyncChk.checked);
        allBtn.disabled = false;
        refreshButtons();
      });
    }

    if (allowAutoApply && autoApplyChk.checked && edits.length > 0 && !allApplied) {
      setTimeout(() => {
        if (allBtn && !allBtn.disabled) allBtn.click();
        else if (singleBtns[0] && !singleBtns[0].disabled) singleBtns[0].click();
      }, 260);
    }
    msgBox.scrollTop = msgBox.scrollHeight;
  }

  function createLiveTurnBox() {
    const box = addMessage("assistant", `
      <div class="acp-think"><span class="acp-spin"></span><span class="acp-lst">Sending via official ACP v1...</span></div>
      <details class="acp-tdet" style="display:none;" open>
        <summary><span>💭 Thinking...</span><span class="acp-tcnt" style="color:#94a3b8;">0 chars</span></summary>
        <div class="acp-tbody"></div>
      </details>
      <div class="acp-tools"></div>
    `);
    return {
      box, statusTxt: box.querySelector(".acp-lst"), thoughtWrap: box.querySelector(".acp-tdet"),
      thoughtPre: box.querySelector(".acp-tbody"), thoughtCount: box.querySelector(".acp-tcnt"),
      toolsWrap: box.querySelector(".acp-tools"), toolEls: {}, thoughtBuf: "", toolCount: 0,
    };
  }

  function setConnState(ok, label) {
    wsConnected = ok;
    dotEl.classList.toggle("online", ok);
    connBadge.classList.toggle("off", !ok);
    connBadge.textContent = label;
  }

  let lastMsgCount = 0, pendingSend = null, disconnectTimer = null;
  function clearTurnTimers() {
    if (pendingSend && pendingSend.timer) { clearTimeout(pendingSend.timer); pendingSend.timer = null; }
    if (disconnectTimer) { clearTimeout(disconnectTimer); disconnectTimer = null; }
  }
  function failLiveTurn(errMsg) {
    clearTurnTimers(); pendingSend = null; sendBtn.disabled = false;
    const html = `<span style="color:#a4453a;font-weight:600;">❌ ${escapeHtml(errMsg)}</span>`;
    if (liveTurn && liveTurn.box && liveTurn.box.isConnected) liveTurn.box.innerHTML = html; else addMessage("system", html);
    liveTurn = null;
  }
  function flushPendingSend() {
    if (!pendingSend || !ws || ws.readyState !== WebSocket.OPEN) return;
    const item = pendingSend; pendingSend = null; if (item.timer) clearTimeout(item.timer);
    if (liveTurn) liveTurn.statusTxt.textContent = "Connected, sending to local ACP v1 agent...";
    try { ws.send(JSON.stringify(item.payload)); } catch (err) { failLiveTurn(`Send failed: ${err.message || err}`); }
  }

  function scheduleReconnect(delayMs = 1500) {
    if (reconnectTimer) return;
    reconnectTimer = setTimeout(() => { reconnectTimer = null; connectWS(); }, delayMs);
  }

  function connectWS(force = false) {
    if (!force && ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    if (force && ws && ws.readyState === WebSocket.CONNECTING) return;
    if (ws && ws.readyState !== WebSocket.CLOSED) { try { ws.close(); } catch (e) {} }
    try { ws = new WebSocket(WS_URL); } catch (e) { setConnState(false, "Failed"); scheduleReconnect(2500); return; }
    ws.onopen = () => {
      setConnState(true, "ACP v1");
      if (pingTimer) clearInterval(pingTimer);
      pingTimer = setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          try { ws.send(JSON.stringify({ action: "ping" })); } catch (e) {}
        }
      }, 25000);
    };
    ws.onclose = () => {
      if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }
      setConnState(false, "Reconnecting...");
      if (liveTurn && !pendingSend) {
        if (liveTurn.statusTxt) liveTurn.statusTxt.textContent = "⏳ Connection dropped, reconnecting...";
        if (!disconnectTimer) disconnectTimer = setTimeout(() => { disconnectTimer = null; if (liveTurn && !pendingSend && !wsConnected) failLiveTurn("Connection lost. You can resend now."); }, 15000);
      } else if (!liveTurn && !pendingSend) { sendBtn.disabled = false; }
      scheduleReconnect(1500);
    };
    ws.onerror = () => { try { ws.close(); } catch (e) {} };
    ws.onmessage = (ev) => {
      const data = JSON.parse(ev.data);
      if (data.type === "pong") return;
      if (data.type === "ready" || data.type === "session_reset" || data.type === "session_switched") {
        setConnState(true, "ACP v1 Live");
        if (data.proxy) applyProxyState(data.proxy);
        if (Array.isArray(data.availableModels) && data.availableModels.length) {
          modelSel.innerHTML = data.availableModels.map((m) => `<option value="${escapeHtml(m.modelId)}" ${m.modelId === data.currentModelId ? "selected" : ""}>${escapeHtml(m.name || m.modelId)}</option>`).join("");
        }
        updateSessionDropdown(data.sessions, data.sessionId);
        const msgs = data.messages || [];
        const sig = `${data.sessionId || ""}:${msgs.length}`;
        if (data.type === "ready" && liveTurn && !pendingSend) {
          if (disconnectTimer) { clearTimeout(disconnectTimer); disconnectTimer = null; }
          const lastM = msgs[msgs.length - 1];
          if (msgs.length > lastMsgCount && lastM && lastM.role === "assistant") {
            clearTurnTimers(); liveTurn = null; sendBtn.disabled = false; lastMsgCount = msgs.length; lastRenderedSig = sig; renderHistoryMessages(msgs);
          } else if (!data.busy) {
            failLiveTurn("Previous turn interrupted. You can resend now.");
          } else if (liveTurn.statusTxt) {
            liveTurn.statusTxt.textContent = "Reconnected, resuming ACP stream...";
          }
        } else if (data.type !== "ready" || (!liveTurn && !pendingSend && sig !== lastRenderedSig)) {
          if (data.type !== "ready") { clearTurnTimers(); pendingSend = null; liveTurn = null; sendBtn.disabled = false; }
          lastMsgCount = msgs.length; lastRenderedSig = sig; renderHistoryMessages(msgs);
        }
        if (pendingSend) flushPendingSend();
      } else if (data.type === "proxy_state") {
        applyProxyState(data.proxy);
      } else if (data.type === "proxy_test_result") {
        pmTestBtn.disabled = false; pmTestBtn.textContent = "🔌 Test";
        showProxyMsg(data.ok ? "ok" : "err", (data.ok ? "✅ " : "❌ ") + (data.detail || "Test completed"));
      } else if (data.type === "proxy_updated") {
        pmSaveBtn.disabled = false; pmSaveBtn.textContent = "💾 Save & Reload ACP";
        if (data.proxy) applyProxyState(data.proxy);
        if (Array.isArray(data.availableModels) && data.availableModels.length) {
          modelSel.innerHTML = data.availableModels.map((m) => `<option value="${escapeHtml(m.modelId)}" ${m.modelId === data.currentModelId ? "selected" : ""}>${escapeHtml(m.name || m.modelId)}</option>`).join("");
        }
        if (data.ok !== false && !data.error) {
          setConnState(true, "ACP v1 Live");
          showProxyMsg("ok", `✅ Saved (${data.proxy ? data.proxy.effective : "OK"}) & reloaded ACP agent.`);
        } else {
          showProxyMsg("err", `⚠️ Saved, but ACP reload error: ${data.error}`);
        }
      } else if (data.type === "status") {
        if (disconnectTimer) { clearTimeout(disconnectTimer); disconnectTimer = null; }
        if (liveTurn) liveTurn.statusTxt.textContent = data.message;
      } else if (data.type === "tick") {
        if (disconnectTimer) { clearTimeout(disconnectTimer); disconnectTimer = null; }
        if (liveTurn) {
          const extra = [];
          if (liveTurn.thoughtBuf.length) extra.push(`${liveTurn.thoughtBuf.length} thought chars`);
          if (liveTurn.toolCount) extra.push(`${liveTurn.toolCount} tool(s)`);
          liveTurn.statusTxt.textContent = `ACP working (${data.elapsed}s${extra.length ? " · " + extra.join(" / ") : ""})...`;
        }
      } else if (data.type === "stream") {
        if (disconnectTimer) { clearTimeout(disconnectTimer); disconnectTimer = null; }
        if (!liveTurn) return;
        if (data.kind === "thought") {
          liveTurn.thoughtBuf += data.text || "";
          liveTurn.thoughtWrap.style.display = "block";
          liveTurn.thoughtPre.textContent = liveTurn.thoughtBuf;
          liveTurn.thoughtPre.scrollTop = liveTurn.thoughtPre.scrollHeight;
          liveTurn.thoughtCount.textContent = `${liveTurn.thoughtBuf.length} chars`;
        } else if (data.kind === "tool" && data.tool) {
          const t = data.tool, tid = t.toolCallId || `tc_${liveTurn.toolCount}`;
          const tmp = document.createElement("div"); tmp.innerHTML = renderToolCardHtml(t).trim();
          const newEl = tmp.firstElementChild;
          if (liveTurn.toolEls[tid]) {
            if (liveTurn.toolEls[tid].open) newEl.open = true;
            liveTurn.toolEls[tid].replaceWith(newEl);
          } else {
            liveTurn.toolCount++;
            liveTurn.toolsWrap.appendChild(newEl);
          }
          liveTurn.toolEls[tid] = newEl;
          liveTurn.statusTxt.textContent = `Running tool: ${t.name || "tool"} (${data.elapsed}s)...`;
        } else if (data.kind === "message") {
          liveTurn.thoughtWrap.open = false;
          liveTurn.statusTxt.textContent = `Formatting diff (${data.elapsed}s)...`;
        }
        msgBox.scrollTop = msgBox.scrollHeight;
      } else if (data.type === "permission_request") {
        const opts = data.options || [];
        const allowOpt = opts.find((o) => /allow/i.test(o.kind || "")) || opts[0];
        const denyOpt = opts.find((o) => /reject/i.test(o.kind || ""));
        const pCard = addMessage("system", `
          <div style="font-weight:700;margin-bottom:5px;">🔐 Permission request: <code>${escapeHtml(data.toolName)}</code></div>
          <div style="font-size:11px;color:#334155;margin-bottom:7px;">${escapeHtml(data.title || "")}</div>
          <div style="display:flex;gap:6px;">
            <button class="acp-bone" data-perm="allow">✅ Allow</button>
            <button class="acp-mbtn" data-perm="deny" style="color:#b91c1c;border-color:#fca5a5;">✕ Deny</button>
          </div>
        `);
        const replyPerm = (optId, label) => {
          if (wsConnected && ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ action: "permission_reply", permId: data.permId, optionId: optId }));
          pCard.innerHTML = `🔐 <b>${escapeHtml(data.toolName)}</b>: ${label}`;
        };
        pCard.querySelector('[data-perm="allow"]').addEventListener("click", () => replyPerm(allowOpt ? allowOpt.optionId : null, "Allowed"));
        pCard.querySelector('[data-perm="deny"]').addEventListener("click", () => replyPerm(denyOpt ? denyOpt.optionId : null, "Denied"));
      } else if (data.type === "result") {
        clearTurnTimers(); pendingSend = null; sendBtn.disabled = false;
        updateSessionDropdown(data.sessions, data.sessionId);
        lastMsgCount += 2; lastRenderedSig = `${data.sessionId || currentSessionId || ""}:${lastMsgCount}`;
        if (liveTurn && data.message) { if (liveTurn.box && liveTurn.box.isConnected) renderAssistantMessage(liveTurn.box, data.message, true); else renderAssistantMessage(addMessage("assistant", ""), data.message, true); }
        liveTurn = null;
      } else if (data.type === "disk_content") {
        const info = getDocAndSelection();
        if (info) {
          if (data.content === info.doc) addMessage("system", "✅ Editor matches disk.");
          else {
            lastSnapshotBeforeApply = info.doc;
            info.view.dispatch({ changes: { from: 0, to: info.doc.length, insert: data.content } });
            triggerRecompile();
            addMessage("system", `📥 Pulled ${escapeHtml(data.filename || "file")} from disk and recompiled.`);
          }
        }
      } else if (data.type === "sync_ok") {
        addMessage("system", `✅ Saved ${escapeHtml(data.filename || "file")} to disk (${data.bytes} B).`);
      } else if (data.type === "error") {
        failLiveTurn(data.message || "Unknown error");
      }
    };
  }

  function sendPrompt() {
    const instruction = promptInput.value.trim();
    if (!instruction) return;
    if (sendBtn.disabled && !liveTurn && !pendingSend) sendBtn.disabled = false;
    if (sendBtn.disabled) return;
    const info = getDocAndSelection();
    if (!info) return addMessage("system", "Open a .tex file in the editor first.");
    const payload = { action: "prompt", instruction, document: info.doc, selection: info.selText, selection_from: info.from, selection_to: info.to, selection_label: info.selLabel, modelId: modelSel.value };
    promptInput.value = ""; sendBtn.disabled = true;
    const tag = info.selLabel ? `<div class="acp-stag">✂️ ${escapeHtml(info.selLabel)}</div><br>` : "";
    addMessage("user", `${tag}${escapeHtml(instruction).replace(/\n/g, "<br>")}`);
    liveTurn = createLiveTurnBox();
    if (wsConnected && ws && ws.readyState === WebSocket.OPEN) {
      try { ws.send(JSON.stringify(payload)); return; } catch (err) {}
    }
    liveTurn.statusTxt.textContent = "⏳ Connecting to local ACP v1 agent, will send automatically...";
    pendingSend = { payload, timer: setTimeout(() => { if (pendingSend) failLiveTurn("ACP connection timed out. Please retry."); }, 25000) };
    connectWS(true);
  }

  setInterval(() => {
    const info = getDocAndSelection(); if (!info) return;
    if (info.selText.trim()) { ctxPill.textContent = `✂️ ${info.selLabel} (${info.selText.length} chars)`; ctxPill.classList.add("sel"); }
    else { ctxPill.textContent = `📄 Full document (${info.doc.length} chars)`; ctxPill.classList.remove("sel"); }
  }, 900);

  setInterval(() => {
    const outer = document.querySelector("#outerContainer.sidebarOpen"); if (outer) outer.classList.remove("sidebarOpen");
    const vm = document.querySelector("#viewsManager:not(.hidden), .viewsManager:not(.hidden)"); if (vm) vm.classList.add("hidden");
  }, 500);

  const toggle = (force) => { const open = force !== undefined ? force : !drawer.classList.contains("open"); drawer.classList.toggle("open", open); document.body.classList.toggle("acp-drawer-open", open); if (open) setTimeout(() => promptInput.focus(), 120); };
  const hideTexBtn = drawer.querySelector("#acp-hide-tex");
  const applyHideTex = (hidden) => {
    document.body.classList.toggle("acp-hide-tex", hidden);
    hideTexBtn.textContent = hidden ? "📝 Show .tex" : "🙈 Hide .tex";
    hideTexBtn.style.background = hidden ? "#0f766e" : "";
    hideTexBtn.style.color = hidden ? "#fff" : "";
    hideTexBtn.style.borderColor = hidden ? "#0f766e" : "";
    try { localStorage.setItem("overleaf_acp_embed_hide_tex", hidden ? "1" : "0"); } catch (e) {}
    setTimeout(() => window.dispatchEvent(new Event("resize")), 80);
  };
  hideTexBtn.addEventListener("click", () => applyHideTex(!document.body.classList.contains("acp-hide-tex")));
  try { if (localStorage.getItem("overleaf_acp_embed_hide_tex") === "1") applyHideTex(true); } catch (e) {}
  fab.addEventListener("click", () => toggle());
  drawer.querySelector("#acp-close").addEventListener("click", () => toggle(false));
  drawer.querySelector("#acp-undo").addEventListener("click", undoLastApply);
  drawer.querySelector("#acp-new").addEventListener("click", () => wsConnected && ws.send(JSON.stringify({ action: "new_session" })));
  proxyBtn.addEventListener("click", () => {
    const open = !proxyPanel.classList.contains("open");
    proxyPanel.classList.toggle("open", open);
    proxyBtn.classList.toggle("active", open);
    if (open && wsConnected) ws.send(JSON.stringify({ action: "get_proxy" }));
  });
  proxyPanel.querySelectorAll(".acp-pm-mbtn").forEach((b) => b.addEventListener("click", () => {
    setProxyModeUI(b.getAttribute("data-mode"));
    pmRes.className = "acp-pm-res";
  }));
  pmTestBtn.addEventListener("click", () => {
    if (!wsConnected) return showProxyMsg("err", "Not connected to local ACP server.");
    pmTestBtn.disabled = true; pmTestBtn.textContent = "⏳ Testing...";
    showProxyMsg("info", "Testing proxy connectivity...");
    ws.send(JSON.stringify({ action: "test_proxy", config: readProxyForm() }));
  });
  pmSaveBtn.addEventListener("click", () => {
    if (!wsConnected) return showProxyMsg("err", "Not connected to local ACP server.");
    pmSaveBtn.disabled = true; pmSaveBtn.textContent = "⏳ Reloading ACP...";
    showProxyMsg("info", "Saving proxy settings & restarting local ACP child process...");
    ws.send(JSON.stringify({ action: "set_proxy", config: readProxyForm() }));
  });
  sessSel.addEventListener("change", () => { if (wsConnected && sessSel.value && sessSel.value !== currentSessionId) ws.send(JSON.stringify({ action: "switch_session", sessionId: sessSel.value })); });
  drawer.querySelector("#acp-pull").addEventListener("click", () => wsConnected && ws.send(JSON.stringify({ action: "pull_disk" })));
  drawer.querySelector("#acp-push").addEventListener("click", () => { const info = getDocAndSelection(); if (info && wsConnected) ws.send(JSON.stringify({ action: "sync_disk", content: info.doc, compile_pdf: true })); });
  drawer.querySelectorAll(".acp-chip").forEach((c) => c.addEventListener("click", () => { promptInput.value = c.getAttribute("data-p"); sendPrompt(); }));
  sendBtn.addEventListener("click", sendPrompt);
  promptInput.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); sendPrompt(); } });
  document.addEventListener("keydown", (e) => { if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); toggle(); } else if (e.key === "Escape" && drawer.classList.contains("open")) toggle(false); });

  document.addEventListener("visibilitychange", () => { if (!document.hidden && (!ws || ws.readyState === WebSocket.CLOSED)) connectWS(); });
  window.addEventListener("online", () => { if (!ws || ws.readyState === WebSocket.CLOSED) connectWS(); });

  connectWS();
})();

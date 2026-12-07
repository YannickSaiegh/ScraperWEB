"""Gerador automático de servidor Localhost (`localhost_viewer.py` + `Iniciar_Localhost.bat`) dentro da pasta do site clonado."""

from __future__ import annotations

from pathlib import Path

LOCALHOST_BAT_CONTENT = """@echo off
chcp 65001 >nul
title Servidor Localhost - Site Clonado
cd /d "%~dp0"
python "%~dp0localhost_viewer.py" %*
if %errorlevel% neq 0 (
    echo.
    echo [!] O servidor localhost terminou com codigo %errorlevel%.
    pause
)
"""

LOCALHOST_VIEWER_SCRIPT = '''#!/usr/bin/env python3
"""
Servidor Localhost para pré-visualizar o site clonado no navegador.
Compatível com pastas geradas pelo Redesign Scraper (`sitemap.json` + `raw_html/`)
e pelo ScraperWEB (`dataset.jsonl` + `assets/`).

Uso:
    Duplo clique em `Iniciar_Localhost.bat`
    ou: `python localhost_viewer.py [--port 8080] [--no-browser]`
"""

from __future__ import annotations

import argparse
import html
import json
import mimetypes
import re
import socket
import sys
import threading
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

STATIC_ASSET_EXTS = {
    ".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif",
    ".ico", ".avif", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp4",
    ".webm", ".mp3", ".wav", ".ogg", ".pdf", ".map",
}


def _norm_route(url_or_path: str) -> tuple[str, str]:
    """Devolve (rota_com_query_ou_path, rota_sem_barra_final) a partir de URL ou caminho."""
    sp = urlsplit(url_or_path)
    raw_path = unquote(sp.path or "/")
    if not raw_path.startswith("/"):
        raw_path = "/" + raw_path
    clean_no_slash = raw_path.rstrip("/") or "/"
    if sp.query:
        with_query = f"{clean_no_slash}?{sp.query}"
        return with_query, clean_no_slash
    return raw_path, clean_no_slash


def _canonical_host(netloc: str) -> str:
    host = netloc.split("@")[-1].split(":")[0].strip().lower()
    return host[4:] if host.startswith("www.") else host


@dataclass
class PageEntry:
    url: str
    route: str
    title: str
    status: int = 200
    raw_html_file: Path | None = None
    jsonl_offset: int | None = None
    markdown_rel: str = ""
    screenshot_rel: str = ""
    word_count: int = 0


@dataclass
class ClonedSiteIndex:
    root_dir: Path
    origin_base: str = ""
    domain_host: str = ""
    pages: list[PageEntry] = field(default_factory=list)
    routes: dict[str, PageEntry] = field(default_factory=dict)
    asset_url_map: dict[str, str] = field(default_factory=dict)
    asset_path_map: dict[str, str] = field(default_factory=dict)
    dataset_jsonl: Path | None = None
    extra_links: list[tuple[str, str]] = field(default_factory=list)

    def register_page(self, entry: PageEntry) -> None:
        sp = urlsplit(entry.url)
        exact, stripped = _norm_route(entry.url)
        existing_exact = self.routes.get(exact)
        if existing_exact and existing_exact.status < 400 and entry.status >= 400:
            return
        self.pages.append(entry)
        self.routes[exact] = entry
        if sp.query:
            if stripped != "/":
                self.routes[f"{stripped}/?{sp.query}"] = entry
            self.routes.setdefault(stripped, entry)
        else:
            existing_base = self.routes.get(stripped)
            if not (existing_base and existing_base.status < 400 and entry.status >= 400):
                self.routes[stripped] = entry
                if stripped != "/":
                    self.routes[stripped + "/"] = entry
                else:
                    self.routes["/index.html"] = entry

    def lookup(self, request_target: str) -> PageEntry | None:
        sp = urlsplit(request_target)
        path_unq = unquote(sp.path or "/")
        stripped = path_unq.rstrip("/") or "/"
        if sp.query:
            q_key = f"{stripped}?{sp.query}"
            if q_key in self.routes:
                return self.routes[q_key]
        return self.routes.get(path_unq) or self.routes.get(stripped)


def _detect_run_dir(base_dir: Path) -> Path:
    if (base_dir / "sitemap.json").exists() or (base_dir / "dataset.jsonl").exists():
        return base_dir
    if (base_dir / "raw_html").is_dir() or (base_dir / "pages").is_dir():
        return base_dir
    candidates = [
        sub
        for sub in base_dir.iterdir()
        if sub.is_dir() and ((sub / "dataset.jsonl").exists() or (sub / "sitemap.json").exists())
    ]
    if candidates:
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0]
    return base_dir


def build_site_index(base_dir: Path) -> ClonedSiteIndex:
    run_dir = _detect_run_dir(base_dir)
    idx = ClonedSiteIndex(root_dir=run_dir)

    if (run_dir / "dashboard.html").exists():
        idx.extra_links.append(("Dashboard Analítico", "/_local/dashboard.html"))
    if (run_dir / "REDESIGN_BRIEF.md").exists():
        idx.extra_links.append(("Briefing de Redesign", "/_md?file=REDESIGN_BRIEF.md"))
    elif (run_dir / "ANTIGRAVITY_BRIEF.md").exists():
        idx.extra_links.append(("Briefing", "/_md?file=ANTIGRAVITY_BRIEF.md"))
    if (run_dir / "design-tokens.json").exists():
        idx.extra_links.append(("Design Tokens (JSON)", "/_local/design-tokens.json"))

    # Formato 1: site-scraper (`sitemap.json` + `raw_html/`)
    sitemap_file = run_dir / "sitemap.json"
    if sitemap_file.exists():
        data = json.loads(sitemap_file.read_text(encoding="utf-8"))
        start_url = str(data.get("start_url") or "")
        if start_url:
            sp = urlsplit(start_url)
            if sp.scheme and sp.netloc:
                idx.origin_base = f"{sp.scheme}://{sp.netloc}"
                idx.domain_host = _canonical_host(sp.netloc)

        for asset in data.get("assets") or []:
            orig = str(asset.get("original_url") or "")
            local_rel = str(asset.get("local_path") or "").replace("\\\\", "/")
            if orig and local_rel and (run_dir / local_rel).exists():
                idx.asset_url_map[orig] = f"/_local/{local_rel}"
                asp = urlsplit(orig)
                if asp.path:
                    idx.asset_path_map[unquote(asp.path)] = f"/_local/{local_rel}"

        for p in data.get("pages") or []:
            url = str(p.get("url") or start_url or "/")
            raw_rel = str(p.get("raw_html_path") or "").replace("\\\\", "/")
            raw_file = (run_dir / raw_rel) if raw_rel and (run_dir / raw_rel).is_file() else None
            if raw_file is None:
                slug = str(p.get("slug") or "index")
                cand = run_dir / "raw_html" / f"{slug}.html"
                if cand.is_file():
                    raw_file = cand
            _, route_clean = _norm_route(url)
            entry = PageEntry(
                url=url,
                route=route_clean,
                title=str(p.get("title") or p.get("slug") or route_clean),
                status=200,
                raw_html_file=raw_file,
                markdown_rel=str(p.get("markdown_path") or "").replace("\\\\", "/"),
                screenshot_rel=str(p.get("screenshot_desktop") or "").replace("\\\\", "/"),
                word_count=int(p.get("word_count") or 0),
            )
            idx.register_page(entry)
        return idx

    # Formato 2: ScraperWEB (`dataset.jsonl`)
    dataset_file = run_dir / "dataset.jsonl"
    if dataset_file.exists():
        idx.dataset_jsonl = dataset_file
        with dataset_file.open("rb") as fh:
            while True:
                offset = fh.tell()
                line = fh.readline()
                if not line:
                    break
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue

                url = str(rec.get("final_url") or rec.get("url") or "")
                if not url:
                    continue
                if not idx.origin_base:
                    sp = urlsplit(url)
                    if sp.scheme and sp.netloc:
                        idx.origin_base = f"{sp.scheme}://{sp.netloc}"
                        idx.domain_host = _canonical_host(sp.netloc)

                status = int(rec.get("status_code") or 200)
                seo = rec.get("seo") or {}
                title = str(seo.get("title") or rec.get("title") or url)
                md_rel = str(rec.get("markdown_relpath") or "").replace("\\\\", "/")
                shot_rel = str(rec.get("screenshot_relpath") or "").replace("\\\\", "/")
                words = int(rec.get("word_count") or 0)

                for group in ("images", "documents", "videos", "audios"):
                    for item in rec.get(group) or []:
                        if isinstance(item, dict):
                            a_url = str(item.get("url") or "")
                            a_loc = str(item.get("local_path") or "").replace("\\\\", "/")
                            if a_url and a_loc and (run_dir / a_loc).is_file():
                                idx.asset_url_map[a_url] = f"/_local/{a_loc}"
                                asp = urlsplit(a_url)
                                if asp.path:
                                    idx.asset_path_map[unquote(asp.path)] = f"/_local/{a_loc}"

                _, route_clean = _norm_route(url)
                entry = PageEntry(
                    url=url,
                    route=route_clean,
                    title=title,
                    status=status,
                    jsonl_offset=offset,
                    markdown_rel=md_rel,
                    screenshot_rel=shot_rel,
                    word_count=words,
                )
                idx.register_page(entry)
                orig_req_url = str(rec.get("url") or "")
                if orig_req_url and orig_req_url != url:
                    _, orig_clean = _norm_route(orig_req_url)
                    idx.routes.setdefault(orig_clean, entry)
                    if orig_clean != "/":
                        idx.routes.setdefault(orig_clean + "/", entry)
        return idx

    # Fallback: pasta `raw_html/` isolada
    raw_dir = run_dir / "raw_html"
    if raw_dir.is_dir():
        for html_file in sorted(raw_dir.glob("*.html")):
            route = "/" if html_file.stem == "index" else f"/{html_file.stem}"
            idx.register_page(
                PageEntry(
                    url=route,
                    route=route,
                    title=html_file.stem,
                    raw_html_file=html_file,
                )
            )
    return idx


def _load_raw_html(idx: ClonedSiteIndex, entry: PageEntry) -> str:
    if entry.raw_html_file and entry.raw_html_file.is_file():
        return entry.raw_html_file.read_text(encoding="utf-8", errors="replace")
    if entry.jsonl_offset is not None and idx.dataset_jsonl and idx.dataset_jsonl.is_file():
        with idx.dataset_jsonl.open("rb") as fh:
            fh.seek(entry.jsonl_offset)
            line = fh.readline()
            rec = json.loads(line)
            return str(rec.get("raw_html") or "")
    return ""


def _render_markdown_fallback(idx: ClonedSiteIndex, entry: PageEntry) -> str:
    md_text = ""
    if entry.markdown_rel and (idx.root_dir / entry.markdown_rel).is_file():
        md_text = (idx.root_dir / entry.markdown_rel).read_text(encoding="utf-8", errors="replace")
    escaped_md = html.escape(md_text or "Sem HTML bruto gravado nesta execução (modo --fast / --no-raw-html).")
    shot_html = ""
    if entry.screenshot_rel and (idx.root_dir / entry.screenshot_rel).is_file():
        shot_html = f\'<div style="margin:18px 0"><img src="/_local/{html.escape(entry.screenshot_rel)}" style="max-width:100%;border-radius:10px;border:1px solid #334155"></div>\'
    return f"""<!DOCTYPE html>
<html lang="pt"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(entry.title)}</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#e2e8f0;max-width:960px;margin:0 auto;padding:32px 20px;line-height:1.6}}
a{{color:#38bdf8}} pre{{white-space:pre-wrap;background:#1e293b;padding:20px;border-radius:10px;border:1px solid #334155;font-family:inherit}}
.top{{display:flex;gap:12px;align-items:center;justify-content:space-between;margin-bottom:18px;flex-wrap:wrap}}
.btn{{background:#2563eb;color:#fff;text-decoration:none;padding:8px 14px;border-radius:8px;font-size:14px}}
</style></head><body>
<div class="top">
  <div><strong>{html.escape(entry.title)}</strong><br><small>{html.escape(entry.url)}</small></div>
  <div><a class="btn" href="/_painel">Mapa de Páginas ({len(idx.pages)})</a></div>
</div>
{shot_html}
<pre>{escaped_md}</pre>
</body></html>"""


def _prepare_cloned_html(idx: ClonedSiteIndex, entry: PageEntry, raw_html: str, host_origin: str) -> str:
    doc = raw_html
    # 1. Substitui URLs de assets descarregados localmente para carregamento offline imediato
    for orig_url, local_route in idx.asset_url_map.items():
        if orig_url in doc:
            doc = doc.replace(orig_url, f"{host_origin}{local_route}")

    # 2. Injeta <base href="..."> da página original caso não exista, preservando CSS/fontes externas
    sp = urlsplit(entry.url)
    page_origin = f"{sp.scheme}://{sp.netloc}/" if (sp.scheme and sp.netloc) else (
        f"{idx.origin_base.rstrip('/')}/" if idx.origin_base else ""
    )
    if page_origin and not re.search(r"<base\\b", doc, flags=re.IGNORECASE):
        base_tag = f\'<base href="{html.escape(page_origin)}">\'
        if re.search(r"<head[^>]*>", doc, flags=re.IGNORECASE):
            doc = re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + base_tag, doc, count=1, flags=re.IGNORECASE)
        else:
            doc = base_tag + doc

    # 3. Injeta router de links internos + barra flutuante isolada em Shadow DOM
    md_btn = (
        f\'<a href="{host_origin}/_md?file={quote(entry.markdown_rel)}" style="color:#93c5fd;text-decoration:none">Markdown</a> · \'
        if entry.markdown_rel
        else ""
    )
    injected_js = f"""
<script>
(function() {{
  const LOCAL_ORIGIN = {json.dumps(host_origin)};
  const CLONED_DOMAIN = {json.dumps(idx.domain_host)};
  function isClonedHost(hostname) {{
    if (!hostname) return false;
    const h = hostname.toLowerCase().replace(/^www\\\\./, "");
    return h === CLONED_DOMAIN || h === "127.0.0.1" || h === "localhost";
  }}
  document.addEventListener("click", function(ev) {{
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    const a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    if (!a) return;
    const rawHref = (a.getAttribute("href") || "").trim();
    if (!rawHref || rawHref.startsWith("#") || /^(mailto:|tel:|javascript:|data:)/i.test(rawHref)) return;
    if (rawHref.startsWith(LOCAL_ORIGIN + "/_")) return;
    try {{
      const resolved = new URL(a.href, window.location.href);
      if (isClonedHost(resolved.hostname)) {{
        ev.preventDefault();
        window.location.href = LOCAL_ORIGIN + resolved.pathname + resolved.search + resolved.hash;
      }}
    }} catch (_) {{}}
  }}, true);

  window.addEventListener("DOMContentLoaded", function() {{
    const host = document.createElement("div");
    host.id = "__localhost_clone_bar";
    const shadow = host.attachShadow({{ mode: "closed" }});
    shadow.innerHTML = `
      <style>
        .pill {{
          position: fixed; right: 14px; bottom: 14px; z-index: 2147483647;
          background: rgba(15, 23, 42, 0.92); color: #f8fafc;
          border: 1px solid rgba(148, 163, 184, 0.35); border-radius: 999px;
          padding: 7px 13px; font: 12.5px/1.3 system-ui, -apple-system, sans-serif;
          box-shadow: 0 8px 24px rgba(0,0,0,0.35); backdrop-filter: blur(8px);
          display: flex; align-items: center; gap: 8px;
        }}
        .dot {{ width: 8px; height: 8px; border-radius: 50%; background: #22c55e; display: inline-block; }}
        a {{ color: #38bdf8; text-decoration: none; font-weight: 600; }}
        a:hover {{ text-decoration: underline; }}
        button {{ background: none; border: 0; color: #94a3b8; cursor: pointer; font-size: 15px; padding: 0 2px; }}
        button:hover {{ color: #fff; }}
      </style>
      <div class="pill" id="bar">
        <span class="dot"></span>
        <span>Localhost · <strong>{len(idx.pages)}</strong> págs</span>
        <span>·</span>
        <a href="{host_origin}/_painel">Mapa do Site</a>
        <span>·</span>
        {md_btn}<button id="closeBtn" title="Ocultar barra">&times;</button>
      </div>
    `;
    shadow.getElementById("closeBtn").onclick = function() {{
      shadow.getElementById("bar").remove();
    }};
    document.documentElement.appendChild(host);
  }});
}})();
</script>
"""
    if re.search(r"</body\\s*>", doc, flags=re.IGNORECASE):
        doc = re.sub(r"(</body\\s*>)", lambda m: injected_js + m.group(1), doc, count=1, flags=re.IGNORECASE)
    else:
        doc = doc + injected_js
    return doc


def _render_panel_html(idx: ClonedSiteIndex) -> str:
    ok_pages = [p for p in idx.pages if p.status < 400]
    extras = "".join(
        f\'<a class="btn sec" href="{html.escape(href)}">{html.escape(label)}</a>\'
        for label, href in idx.extra_links
    )
    rows: list[str] = []
    for p in sorted(idx.pages, key=lambda x: (x.status >= 400, x.route)):
        badge_cls = "ok" if p.status < 400 else "err"
        md_link = f\'<a href="/_md?file={quote(p.markdown_rel)}">Markdown</a>\' if p.markdown_rel else "-"
        shot_link = f\'<a href="/_local/{html.escape(p.screenshot_rel)}" target="_blank">Print</a>\' if p.screenshot_rel else "-"
        open_href = p.route if p.route.startswith("/") else "/" + p.route
        rows.append(
            f"<tr data-search=\\"{html.escape((p.title + \' \' + p.route + \' \' + p.url).lower())}\\">"
            f"<td><span class=\\"badge {badge_cls}\\">{p.status}</span></td>"
            f"<td><a class=\\"page-link\\" href=\\"{html.escape(open_href)}\\">{html.escape(p.title or p.route)}</a>"
            f"<div class=\\"route\\">{html.escape(p.route)}</div></td>"
            f"<td class=\\"num\\">{p.word_count}</td>"
            f"<td>{md_link}</td>"
            f"<td>{shot_link}</td>"
            f"</tr>"
        )
    rows_html = "\\n".join(rows)
    return f"""<!DOCTYPE html>
<html lang="pt"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Painel Localhost — {html.escape(idx.domain_host or idx.root_dir.name)}</title>
<style>
:root{{color-scheme:dark}}
body{{font-family:system-ui,-apple-system,sans-serif;background:#0b1120;color:#e2e8f0;margin:0;padding:28px 20px}}
.wrap{{max-width:1180px;margin:0 auto}}
.hdr{{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:22px}}
h1{{margin:0;font-size:22px;color:#f8fafc}}
.sub{{color:#94a3b8;font-size:13.5px;margin-top:4px}}
.actions{{display:flex;gap:10px;flex-wrap:wrap}}
.btn{{background:#2563eb;color:#fff;text-decoration:none;padding:9px 15px;border-radius:8px;font-size:13.5px;font-weight:600}}
.btn.sec{{background:#1e293b;border:1px solid #334155;color:#cbd5e1}}
.btn:hover{{filter:brightness(1.1)}}
input{{width:100%;box-sizing:border-box;padding:11px 14px;border-radius:10px;border:1px solid #334155;background:#1e293b;color:#f8fafc;font-size:14px;margin-bottom:16px}}
table{{width:100%;border-collapse:collapse;background:#111827;border-radius:12px;overflow:hidden;border:1px solid #1f2937}}
th,td{{padding:11px 14px;text-align:left;border-bottom:1px solid #1f2937;font-size:13.5px}}
th{{background:#1e293b;color:#94a3b8;font-weight:600}}
tr:hover td{{background:#172033}}
.page-link{{color:#38bdf8;text-decoration:none;font-weight:600}}
.page-link:hover{{text-decoration:underline}}
.route{{color:#64748b;font-size:12px;margin-top:2px}}
.num{{text-align:right;font-variant-numeric:tabular-nums}}
.badge{{padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:700}}
.badge.ok{{background:rgba(34,197,94,0.16);color:#4ade80}}
.badge.err{{background:rgba(239,68,68,0.16);color:#f87171}}
a{{color:#93c5fd}}
</style></head><body>
<div class="wrap">
  <div class="hdr">
    <div>
      <h1>Site Clonado em Localhost — {html.escape(idx.domain_host or idx.root_dir.name)}</h1>
      <div class="sub">{len(ok_pages)} páginas válidas ({len(idx.pages)} registadas) · Pasta: {html.escape(str(idx.root_dir))}</div>
    </div>
    <div class="actions">
      <a class="btn" href="/">Abrir Página Inicial (/)</a>
      {extras}
    </div>
  </div>
  <input id="q" type="search" placeholder="Pesquisar página por título ou rota (ex: cursos, contactos...)" oninput="filterRows(this.value)">
  <table>
    <thead><tr><th style="width:65px">HTTP</th><th>Título & Rota Local</th><th class="num" style="width:90px">Palavras</th><th style="width:95px">Texto</th><th style="width:75px">Print</th></tr></thead>
    <tbody id="tb">{rows_html}</tbody>
  </table>
</div>
<script>
function filterRows(q) {{
  const term = q.trim().toLowerCase();
  for (const tr of document.querySelectorAll("#tb tr")) {{
    tr.style.display = (!term || tr.dataset.search.includes(term)) ? "" : "none";
  }}
}}
</script>
</body></html>"""


def make_handler(idx: ClonedSiteIndex, port: int) -> type[BaseHTTPRequestHandler]:
    host_origin = f"http://127.0.0.1:{port}"

    class CloneHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            sp = urlsplit(self.path)
            raw_path = unquote(sp.path or "/")

            if raw_path == "/_painel":
                self._send_html(200, _render_panel_html(idx))
                return

            if raw_path == "/_md":
                qs = parse_qs(sp.query)
                rel = (qs.get("file") or [""])[0]
                target = (idx.root_dir / rel).resolve()
                if rel and target.is_file() and idx.root_dir.resolve() in target.parents:
                    content = target.read_text(encoding="utf-8", errors="replace")
                    page = (
                        "<!DOCTYPE html><html lang=\'pt\'><head><meta charset=\'utf-8\'>"
                        f"<title>{html.escape(rel)}</title>"
                        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;max-width:960px;margin:0 auto;padding:28px 20px}"
                        "pre{white-space:pre-wrap;background:#1e293b;padding:20px;border-radius:10px;border:1px solid #334155;line-height:1.6}"
                        "a{color:#38bdf8}</style></head><body>"
                        f"<p><a href=\'/_painel\'>&larr; Voltar ao Painel Localhost</a> · <strong>{html.escape(rel)}</strong></p>"
                        f"<pre>{html.escape(content)}</pre></body></html>"
                    )
                    self._send_html(200, page)
                    return
                self._send_html(404, "<h1>Ficheiro Markdown não encontrado</h1>")
                return

            if raw_path.startswith("/_local/"):
                rel = raw_path[len("/_local/"):]
                target = (idx.root_dir / rel).resolve()
                if rel and target.is_file() and idx.root_dir.resolve() in target.parents:
                    self._send_file(target)
                    return
                self.send_error(404)
                return

            # Verifica se corresponde a um asset local mapeado pelo caminho original
            mapped_local = idx.asset_path_map.get(raw_path)
            if mapped_local:
                rel = mapped_local[len("/_local/"):]
                target = (idx.root_dir / rel).resolve()
                if target.is_file():
                    self._send_file(target)
                    return

            # Verifica se corresponde a uma página clonada
            entry = idx.lookup(self.path)
            if entry is None and raw_path == "/" and idx.pages:
                entry = idx.pages[0]

            if entry is not None:
                raw_html = _load_raw_html(idx, entry)
                if raw_html.strip():
                    prepared = _prepare_cloned_html(idx, entry, raw_html, host_origin)
                    self._send_html(200, prepared)
                else:
                    self._send_html(200, _render_markdown_fallback(idx, entry))
                return

            # Verifica ficheiro estático direto na pasta (ex: assets/...)
            direct_candidate = (idx.root_dir / raw_path.lstrip("/")).resolve()
            if (
                raw_path != "/"
                and direct_candidate.is_file()
                and idx.root_dir.resolve() in direct_candidate.parents
            ):
                self._send_file(direct_candidate)
                return

            # Se for um recurso estático (.css, .js, imagem, fonte) não guardado localmente, redireciona para a origem
            ext = Path(raw_path).suffix.lower()
            if idx.origin_base and ext in STATIC_ASSET_EXTS:
                remote_url = f"{idx.origin_base.rstrip(\'/\')}{sp.path}"
                if sp.query:
                    remote_url += f"?{sp.query}"
                self.send_response(302)
                self.send_header("Location", remote_url)
                self.end_headers()
                return

            # Página não incluída na cópia local -> mostra ecrã amigável com opções
            live_link = (
                f\'<a class="btn sec" href="{html.escape(idx.origin_base.rstrip("/") + raw_path)}" target="_blank">Ver no Site Original &nearr;</a>\'
                if idx.origin_base
                else ""
            )
            not_found_html = f"""<!DOCTYPE html>
<html lang="pt"><head><meta charset="utf-8"><title>Página não clonada</title>
<style>
body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;min-height:90vh;align-items:center;justify-content:center;margin:0;padding:20px}}
.card{{max-width:540px;background:#1e293b;border:1px solid #334155;border-radius:14px;padding:28px;text-align:center}}
.btns{{display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-top:20px}}
.btn{{background:#2563eb;color:#fff;text-decoration:none;padding:10px 16px;border-radius:8px;font-weight:600;font-size:14px}}
.btn.sec{{background:#0f172a;border:1px solid #475569}}
code{{background:#0f172a;padding:3px 7px;border-radius:6px;color:#38bdf8}}
</style></head><body>
<div class="card">
  <h2 style="margin-top:0">Página não incluída nesta cópia local</h2>
  <p>A rota <code>{html.escape(raw_path)}</code> não faz parte das <strong>{len(idx.pages)}</strong> páginas guardadas nesta pasta.</p>
  <div class="btns">
    <a class="btn" href="/">Ir para a Página Inicial</a>
    <a class="btn sec" href="/_painel">Ver Mapa das {len(idx.pages)} Páginas</a>
    {live_link}
  </div>
</div></body></html>"""
            self._send_html(404, not_found_html)

        def _send_html(self, status: int, body: str) -> None:
            encoded = body.encode("utf-8", errors="replace")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _send_file(self, file_path: Path) -> None:
            mime, _ = mimetypes.guess_type(str(file_path))
            ctype = mime or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/json", "application/javascript"):
                ctype += "; charset=utf-8"
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt: str, *args: object) -> None:
            pass

    return CloneHandler


def _pick_free_port(preferred: int) -> int:
    for p in range(preferred, preferred + 25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor Localhost para visualizar o site clonado.")
    parser.add_argument("--port", "-p", type=int, default=8080, help="Porta inicial preferida (predefinição: 8080).")
    parser.add_argument("--dir", "-d", type=str, default="", help="Pasta do site clonado (predefinição: pasta atual).")
    parser.add_argument("--no-browser", action="store_true", help="Não abre o navegador automaticamente.")
    args = parser.parse_args()

    base_dir = Path(args.dir).resolve() if args.dir else Path(__file__).resolve().parent
    print("\\n[*] A indexar páginas clonadas em:", base_dir)
    idx = build_site_index(base_dir)
    if not idx.pages:
        print("[!] Nenhuma página clonada encontrada nesta pasta.")
        return

    port = _pick_free_port(args.port)
    url_home = f"http://127.0.0.1:{port}/"
    url_panel = f"http://127.0.0.1:{port}/_painel"

    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(idx, port))
    print("=" * 64)
    print(f"  SITE CLONADO ONLINE EM LOCALHOST ({len(idx.pages)} páginas)")
    print(f"  -> Ver Site Clonado : {url_home}")
    print(f"  -> Mapa de Páginas  : {url_panel}")
    print("  Pressiona Ctrl+C nesta janela para desligar o servidor.")
    print("=" * 64)

    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url_home)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\\n[*] Servidor localhost encerrado.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
'''


def write_localhost_starter(target_dir: Path) -> tuple[Path, Path]:
    """Cria `localhost_viewer.py` e `Iniciar_Localhost.bat` dentro da pasta do site clonado."""
    target_dir.mkdir(parents=True, exist_ok=True)
    viewer_path = target_dir / "localhost_viewer.py"
    bat_path = target_dir / "Iniciar_Localhost.bat"
    viewer_path.write_text(LOCALHOST_VIEWER_SCRIPT, encoding="utf-8")
    bat_path.write_text(LOCALHOST_BAT_CONTENT, encoding="utf-8")
    return bat_path, viewer_path

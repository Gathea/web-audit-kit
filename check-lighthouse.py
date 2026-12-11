#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit officiel Google Lighthouse (Performance, Accessibilité, Bonnes pratiques, SEO)
sur une page précise ou sur l'ensemble d'un site (via mapsite.xml).

Exemples :
  # Page unique
  # Page unique ou URL live
  python check-lighthouse.py ./my-site/index.html
  python check-lighthouse.py https://example.com --mobile-only
  python check-lighthouse.py http://localhost:3000 --desktop-only

  # Site statique complet (via sitemap.xml, mapsite.xml ou scan HTML)
  python check-lighthouse.py ./my-site --runs 3
  python check-lighthouse.py ./my-site --limit 10 --min-score 90
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from functools import partial
import html
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET

from audit_common import (
    CleanUrlHandler,
    QuietHTTPServer,
    find_chrome,
    find_lighthouse,
    is_url,
    resolve_target,
)

ROOT_DIR = Path.cwd()
CHROME_DEFAULT = find_chrome()


class QuietHTTPServer(ThreadingHTTPServer):
    """Serveur HTTP silencieux sur les coupures de connexion client."""

    def handle_error(self, request, client_address) -> None:
        pass


class CleanUrlHandler(SimpleHTTPRequestHandler):
    """Sert les fichiers statiques en reproduisant la réécriture .html d'.htaccess."""

    def translate_path(self, path: str) -> str:
        clean = path.split("?", 1)[0].split("#", 1)[0]
        fs_path = Path(super().translate_path(clean))
        if fs_path.is_file():
            return str(fs_path)
        if fs_path.is_dir() and (fs_path / "index.html").is_file():
            return str(fs_path / "index.html")
        html_cand = Path(str(fs_path) + ".html")
        if html_cand.is_file():
            return str(html_cand)
        return str(fs_path)

    def log_message(self, format: str, *args) -> None:
        pass  # Silence HTTP logs


def resolve_site_and_urls(target: str, use_source: bool = True, sitemap: str = "") -> tuple[Path | None, list[str]]:
    serve_root, urls, _, _ = resolve_target(target, sitemap_arg=sitemap)
    return serve_root, urls


def run_lighthouse(lh_bin: str, url: str, desktop: bool, chrome_path: Path | None) -> dict:
    cmd = [
        lh_bin,
        url,
        "--output=json",
        "--output-path=stdout",
        "--quiet",
        "--only-categories=performance,accessibility,best-practices,seo",
        '--chrome-flags=--headless=new --no-sandbox --disable-gpu',
    ]
    if desktop:
        cmd.append("--preset=desktop")

    env = os.environ.copy()
    if chrome_path and chrome_path.is_file():
        env["CHROME_PATH"] = str(chrome_path)

    res = subprocess.run(cmd, capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
    if res.returncode != 0 or not res.stdout.strip().startswith("{"):
        raise RuntimeError(res.stderr.strip() or f"Lighthouse exit code {res.returncode}")
    return json.loads(res.stdout)


def format_score(val: float | None) -> int:
    return round((val or 0.0) * 100)


def badge(score: int, target: int) -> str:
    return f"{score} {'🟢' if score >= target else '🔴'}"


def print_summary_table(results: list[dict]) -> None:
    """Affiche le tableau final à 5 colonnes avec indicateurs vert/rouge."""
    headers = ["URL", "Performances", "Accessibilité", "Bonnes pratiques", "SEO"]
    rows = [
        [
            r["url"],
            badge(r["performance"], 95),
            badge(r["accessibility"], 100),
            badge(r["best_practices"], 100),
            badge(r["seo"], 100),
        ]
        for r in results
    ]
    widths = [max(len(h), *(len(row[i]) for row in rows)) for i, h in enumerate(headers)]
    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    fmt = lambda row: "| " + " | ".join(row[i].ljust(widths[i]) for i in range(len(headers))) + " |"

    print("\n=== TABLEAU RÉCAPITULATIF LIGHTHOUSE ===")
    print(sep)
    print(fmt(headers))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


def export_html_report(
    results: list[dict],
    out_path: Path,
    mode: str,
    runs: int = 3,
    site_name: str = "site",
) -> None:
    """Génère un rapport HTML/CSS/JS autonome responsive aux couleurs du site, prêt à publier."""
    n = len(results)
    avg = lambda k: round(sum(r[k] for r in results) / n, 1) if n else 0
    ok_all = sum(
        1
        for r in results
        if r["performance"] >= 95
        and r["accessibility"] == 100
        and r["best_practices"] == 100
        and r["seo"] == 100
    )
    to_fix = n - ok_all
    now = datetime.now()
    generated_at = now.strftime("%d/%m/%Y %H:%M")
    year = now.year
    page_title = f"Audit Lighthouse {mode} — {site_name} | Web Audit Kit"
    meta_desc = (
        f"Rapport d'audit Google Lighthouse ({mode}) sur {n} page(s) de {site_name} : "
        f"Performances, Accessibilité, Bonnes pratiques, SEO et motifs détaillés (médiane sur {runs} exécution(s))."
    )

    rows_html = []
    for r in results:
        p, a, b, s = r["performance"], r["accessibility"], r["best_practices"], r["seo"]
        all_ok = int(p >= 95 and a == 100 and b == 100 and s == 100)
        full_u = html.escape(r.get("full_url", r["url"]))
        rel_u = html.escape(r["url"])
        cell = lambda val, tgt, lbl: (
            f'<td class="{"ok" if val >= tgt else "ko"}" data-label="{lbl}" data-val="{val}">'
            f'<span class="dot {"dot-ok" if val >= tgt else "dot-ko"}"></span>{val}</td>'
        )
        motifs = r.get("failed_audits") or []
        if all_ok or not motifs:
            motifs_html = '<td class="col-motifs ok-dash" data-label="Motifs" data-val="">—</td>'
        else:
            items = "".join(f"<li>{html.escape(m)}</li>" for m in motifs)
            motifs_val = html.escape(" ; ".join(motifs).lower())
            motifs_html = f'<td class="col-motifs" data-label="Motifs" data-val="{motifs_val}"><ul class="motifs-list">{items}</ul></td>'

        rows_html.append(
            f'<tr data-url="{full_u.lower()}" data-ok="{all_ok}" data-perf="{p}" data-a11y="{a}" data-bp="{b}" data-seo="{s}">'
            f'<td class="col-url" data-label="URL"><a href="{full_u}" target="_blank" rel="noopener">{rel_u}</a></td>'
            f'{cell(p, 95, "Performances")}{cell(a, 100, "Accessibilité")}{cell(b, 100, "Bonnes pratiques")}{cell(s, 100, "SEO")}'
            f'{motifs_html}'
            f"</tr>"
        )

    doc = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(page_title)}</title>
<meta name="description" content="{html.escape(meta_desc)}">
<meta name="author" content="Thierry P. Gaillard">
<meta name="theme-color" content="#000102">
<style>
  :root {{
    --principal-color:#000102;
    --primary-color:#F7BF3E;
    --background-color:#20325f;
    --background-color-second:#10192f;
    --secondary-color:#8ebaff;
    --font-color:#d1d1d1;
    --ok-txt:#86efac;
    --ko-txt:#fca5a5;
  }}
  * {{ box-sizing:border-box; }}
  html {{ background-color:var(--background-color); color:var(--font-color); max-width:100%; overflow-x:hidden; scroll-padding-top:6.60rem; }}
  body {{ margin:0; font-family:Roboto,system-ui,-apple-system,Segoe UI,sans-serif; background-color:var(--background-color); color:var(--font-color); min-height:100vh; display:flex; flex-direction:column; padding-top:6.60rem; max-width:100%; overflow-x:hidden; }}
  /* BANDEAU DU HAUT (identique à la page d'accueil) */
  .bandeau {{ align-items:center; background-color:var(--principal-color); display:flex; height:6.60rem; justify-content:space-around; padding:0 1.5rem; box-sizing:border-box; left:0; position:fixed; top:0; width:100%; max-width:100%; z-index:2; }}
  .bandeau-slogan {{ letter-spacing:0.2rem; font-style:oblique; width:300px; margin:0; color:var(--font-color); }}
  .bandeau-bouton {{ font-size:1rem; }}
  .bandeau-bouton a {{ text-decoration:none; color:var(--font-color); display:flex; flex-direction:column; align-items:center; gap:2px; font-weight:500; }}
  .bandeau-bouton a:hover {{ color:var(--primary-color); }}
  .bandeau-bouton-cta {{ border-radius:0.2rem; background:#20325F; border:2px solid #8EBAFF; display:flex; transition:background-color 0.2s, border-color 0.2s, transform 0.2s; }}
  .bandeau-bouton-cta:hover {{ background-color:#8EBAFF; border:2px solid #F7BF3E; transform:scale(1.12); }}
  .bandeau .hero-bubble-nav {{ width:auto; flex:0 1 auto; min-width:0; padding:0; margin:0; display:flex; justify-content:center; align-items:center; }}
  .bandeau .hero-bubble-rail {{ position:relative; background:transparent; border:none; padding:0; max-width:100%; }}
  .bandeau .hero-bubble-track {{ display:flex; overflow-x:auto; scroll-snap-type:x mandatory; -webkit-overflow-scrolling:touch; scrollbar-width:none; padding:0.2rem 0.4rem; gap:clamp(0.75rem, 1.6vw, 1.8rem); justify-content:center; max-width:100%; }}
  .bandeau .hero-bubble-track::-webkit-scrollbar {{ display:none; }}
  .bandeau .hero-bubble-item {{ display:flex; flex-direction:column; align-items:center; text-decoration:none; flex-shrink:0; scroll-snap-align:center; transition:transform 0.2s cubic-bezier(0.34, 1.56, 0.64, 1); width:clamp(62px, 5.5vw, 78px); gap:0.3rem; cursor:pointer; }}
  .bandeau .hero-bubble-item:hover, .bandeau .hero-bubble-item:focus {{ text-decoration:none; transform:translateY(-3px); }}
  .bandeau .hero-bubble-circle-outer {{ width:clamp(38px, 3.4vw, 46px); height:clamp(38px, 3.4vw, 46px); border-radius:50%; border:2px solid rgba(142,186,255,0.6); padding:2px; background-color:var(--background-color-second); display:flex; align-items:center; justify-content:center; transition:transform 0.25s ease, border-color 0.25s ease, box-shadow 0.25s ease; }}
  .bandeau .hero-bubble-item:hover .hero-bubble-circle-outer, .bandeau .hero-bubble-item:focus .hero-bubble-circle-outer {{ transform:scale(1.08); }}
  .bandeau .hero-bubble-circle-inner {{ width:100%; height:100%; border-radius:50%; display:flex; align-items:center; justify-content:center; }}
  .bubble-ia.hero-bubble-circle-outer {{ border-color:#5c8df6; box-shadow:0 4px 12px rgba(0,0,0,0.25), 0 0 10px rgba(92,141,246,0.45); }}
  .bubble-ia .hero-bubble-circle-inner {{ background:radial-gradient(circle at 35% 35%, #1e3a73, #0f1c3a); }}
  .bubble-management.hero-bubble-circle-outer {{ border-color:#587be0; box-shadow:0 4px 12px rgba(0,0,0,0.25), 0 0 10px rgba(88,123,224,0.45); }}
  .bubble-management .hero-bubble-circle-inner {{ background:radial-gradient(circle at 35% 35%, #1b2d5a, #0d1730); }}
  .bubble-negociation.hero-bubble-circle-outer {{ border-color:#7b8de6; box-shadow:0 4px 12px rgba(0,0,0,0.25), 0 0 10px rgba(123,141,230,0.45); }}
  .bubble-negociation .hero-bubble-circle-inner {{ background:radial-gradient(circle at 35% 35%, #252e54, #12172d); }}
  .bubble-podcast.hero-bubble-circle-outer {{ border-color:#49b4d6; box-shadow:0 4px 12px rgba(0,0,0,0.25), 0 0 10px rgba(73,180,214,0.45); }}
  .bubble-podcast .hero-bubble-circle-inner {{ background:radial-gradient(circle at 35% 35%, #164052, #0b222d); }}
  .bubble-apropos.hero-bubble-circle-outer {{ border-color:#7e75e0; box-shadow:0 4px 12px rgba(0,0,0,0.25), 0 0 10px rgba(126,117,224,0.45); }}
  .bubble-apropos .hero-bubble-circle-inner {{ background:radial-gradient(circle at 35% 35%, #25214e, #13102b); }}
  .bandeau .hero-bubble-icon {{ width:clamp(16px, 1.4vw, 20px); height:clamp(16px, 1.4vw, 20px); fill:#ffffff; }}
  .bandeau .hero-bubble-label {{ font-size:clamp(0.58rem, 0.62vw, 0.68rem); font-weight:400; color:var(--font-color); text-align:center; padding:0.15rem 0.35rem; line-height:1.15; white-space:nowrap; }}
  .button-head {{ align-items:center; background-color:var(--secondary-color); border-radius:0.3rem; box-shadow:0px 3px 4px -4px rgba(0,0,0,0.75); color:var(--principal-color); display:inline-flex; justify-content:space-between; font-size:1rem; height:48px; width:180px; font-weight:bold; overflow:hidden; padding-left:1rem; position:relative; text-decoration:underline var(--principal-color); z-index:0; cursor:pointer; }}
  .button-head::before {{ content:''; position:absolute; background-color:var(--primary-color); left:0; top:0; transform:scaleX(0); transform-origin:0 50%; width:100%; height:100%; z-index:-1; transition:transform 750ms; }}
  .button-head:hover::before {{ transform:scaleX(1); }}
  .button-head span {{ padding:1rem; overflow:hidden; background-color:var(--secondary-color); display:flex; align-items:center; justify-content:center; }}
  .button-head:hover span {{ background-color:var(--primary-color); transition:1.2s; }}
  .button-head svg {{ max-width:20px; width:20px; height:18px; fill:var(--principal-color); }}
  /* CONTENU RAPPORT */
  main.wrap {{ width:100%; max-width:1320px; margin:0 auto; padding:24px; flex:1; }}
  h1 {{ margin:0 0 6px; font-size:clamp(1.35rem, 2.5vw, 1.8rem); color:var(--primary-color); }}
  .meta {{ color:var(--secondary-color); font-size:0.9rem; margin-bottom:20px; line-height:1.45; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:12px; margin-bottom:20px; }}
  .kpi {{ background:var(--background-color-second); border:1px solid var(--secondary-color); border-radius:0.5rem; padding:12px 14px; }}
  .kpi .lbl {{ font-size:0.78rem; color:var(--secondary-color); text-transform:uppercase; letter-spacing:.04em; }}
  .kpi .val {{ font-size:1.5rem; font-weight:700; margin-top:4px; color:#fff; }}
  .toolbar {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:14px; }}
  .btn {{ background:var(--background-color-second); color:var(--font-color); border:1px solid var(--secondary-color); border-radius:0.5rem; padding:7px 12px; cursor:pointer; font-size:0.86rem; transition:all .2s; }}
  .btn:hover {{ border-color:var(--primary-color); color:var(--primary-color); }}
  .btn.active {{ background:var(--primary-color); color:var(--background-color-second); border-color:var(--primary-color); font-weight:700; }}
  .search {{ margin-left:auto; background:var(--background-color-second); color:var(--font-color); border:1px solid var(--secondary-color); border-radius:0.5rem; padding:7px 12px; min-width:240px; font-size:0.88rem; }}
  .search::placeholder {{ color:var(--secondary-color); opacity:.75; }}
  .count {{ font-size:0.85rem; color:var(--secondary-color); margin-bottom:8px; }}
  .table-box {{ overflow-x:auto; background:var(--background-color-second); border:1px solid var(--secondary-color); border-radius:0.5rem; }}
  table {{ width:100%; border-collapse:collapse; font-size:0.92rem; table-layout:fixed; }}
  th, td {{ padding:10px 12px; border-bottom:1px solid rgba(142,186,255,0.22); text-align:center; vertical-align:middle; }}
  th {{ background:var(--principal-color); color:var(--primary-color); cursor:pointer; user-select:none; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
  th:first-child, td.col-url, th:last-child, td.col-motifs {{ text-align:left; }}
  td.col-url a {{ color:var(--secondary-color); text-decoration:none; word-break:break-word; }}
  td.col-url a:hover {{ color:var(--primary-color); text-decoration:underline; }}
  td.ok {{ background:rgba(34,197,94,.16); color:var(--ok-txt); font-weight:700; white-space:nowrap; }}
  td.ko {{ background:rgba(239,68,68,.18); color:var(--ko-txt); font-weight:700; white-space:nowrap; }}
  td.ok-dash {{ color:var(--secondary-color); opacity:0.7; text-align:center; }}
  .motifs-list {{ margin:0; padding-left:16px; font-size:0.83rem; line-height:1.4; color:var(--ko-txt); }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:6px; vertical-align:middle; }}
  .dot-ok {{ background:#22c55e; }}
  .dot-ko {{ background:#ef4444; }}
  tr.hidden {{ display:none; }}
  /* FOOTER (identique à la page d'accueil) */
  footer {{ display:flex; align-items:center; justify-content:center; background-color:var(--principal-color); width:100%; min-height:10vh; color:var(--font-color); font-size:0.95rem; text-align:center; margin-top:24px; }}
  footer p {{ margin:0; }}
  @media screen and (max-width: 1200px) {{
    .bandeau-slogan {{ display:none; }}
  }}
  @media screen and (max-width: 768px) {{
    .bandeau {{ height:6.60rem; padding:0 10px; justify-content:space-between; gap:4px; }}
    .bandeau-bouton a {{ font-size:0.8rem; }}
    .bandeau-bouton-cta {{ width:42px; height:42px; }}
    .bandeau .hero-bubble-nav {{ margin:0 4px; flex:1 1 auto; min-width:0; }}
    .button-head {{ font-size:0; height:42px; width:42px; min-width:42px; max-width:42px; padding:0; border-radius:50%; justify-content:center; flex-shrink:0; }}
    .button-head span {{ padding:0; background:transparent; width:100%; height:100%; }}
    .button-head svg {{ width:20px; height:20px; }}
    footer p {{ padding:0 2vh; }}
    main.wrap {{ padding:16px; }}
    .kpis {{ grid-template-columns:repeat(2,1fr); }}
    .search {{ margin-left:0; width:100%; min-width:0; }}
    .table-box {{ border:none; background:transparent; overflow:visible; }}
    table {{ table-layout:auto; }}
    table, thead, tbody, tr, td {{ display:block; width:100%; }}
    colgroup, thead {{ display:none; }}
    tbody tr {{ background:var(--background-color-second); border:1px solid var(--secondary-color); border-radius:0.5rem; margin-bottom:12px; padding:8px 12px; }}
    tbody td {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; text-align:right; padding:8px 4px; border-bottom:1px solid rgba(142,186,255,0.16); }}
    tbody td:last-child {{ border-bottom:none; }}
    tbody td::before {{ content:attr(data-label); font-weight:700; color:var(--primary-color); text-align:left; flex-shrink:0; }}
    td.col-url, td.col-motifs {{ flex-direction:column; text-align:left; }}
    td.ok-dash {{ flex-direction:row; text-align:right; }}
  }}
</style>
</head>
<body>
<header id="top-of-page" class="bandeau" style="padding:1.25rem 2rem;background:#000102;border-bottom:2px solid rgba(142,186,255,0.25)">
  <div style="font-weight:700;color:#F7BF3E;font-size:1.15rem">Web Audit Kit — Lighthouse</div>
</header>
<main class="wrap">
  <h1>Rapport Lighthouse ({html.escape(mode)}) — {html.escape(site_name)}</h1>
  <div class="meta">Généré le {generated_at} — Médiane sur {runs} exécution(s) — Seuils : Performances &ge; 95, Accessibilité = 100, Bonnes pratiques = 100, SEO = 100</div>
  <div class="kpis">
    <div class="kpi"><div class="lbl">Pages</div><div class="val">{n}</div></div>
    <div class="kpi"><div class="lbl">100 % conformes</div><div class="val" style="color:#86efac">{ok_all}</div></div>
    <div class="kpi"><div class="lbl">À corriger</div><div class="val" style="color:#fca5a5">{to_fix}</div></div>
    <div class="kpi"><div class="lbl">Moy. Perf</div><div class="val">{avg('performance')}</div></div>
    <div class="kpi"><div class="lbl">Moy. A11y</div><div class="val">{avg('accessibility')}</div></div>
    <div class="kpi"><div class="lbl">Moy. BP</div><div class="val">{avg('best_practices')}</div></div>
    <div class="kpi"><div class="lbl">Moy. SEO</div><div class="val">{avg('seo')}</div></div>
  </div>
  <div class="toolbar">
    <button class="btn active" data-filter="all">Toutes ({n})</button>
    <button class="btn" data-filter="ok">100 % vert ({ok_all})</button>
    <button class="btn" data-filter="fix">À corriger ({to_fix})</button>
    <button class="btn" data-filter="perf">Perf &lt; 95</button>
    <button class="btn" data-filter="a11y">A11y &lt; 100</button>
    <button class="btn" data-filter="bp">BP &lt; 100</button>
    <button class="btn" data-filter="seo">SEO &lt; 100</button>
    <input type="search" id="searchInput" class="search" placeholder="Filtrer par URL...">
  </div>
  <div class="count" id="rowCount">{n} / {n} page(s) affichée(s)</div>
  <div class="table-box">
    <table id="lhTable">
      <colgroup>
        <col style="width:22%">
        <col style="width:11%">
        <col style="width:11%">
        <col style="width:11%">
        <col style="width:11%">
        <col style="width:34%">
      </colgroup>
      <thead>
        <tr>
          <th data-col="0" data-type="str">URL &#x21C5;</th>
          <th data-col="1" data-type="num">Performances &#x21C5;</th>
          <th data-col="2" data-type="num">Accessibilité &#x21C5;</th>
          <th data-col="3" data-type="num">Bonnes pratiques &#x21C5;</th>
          <th data-col="4" data-type="num">SEO &#x21C5;</th>
          <th data-col="5" data-type="str">Motifs &#x21C5;</th>
        </tr>
      </thead>
      <tbody>
        {"".join(rows_html)}
      </tbody>
    </table>
  </div>
</main>
<footer>
  <p>&copy; Site web designed from scratch by Thierry P. Gaillard&nbsp;-&nbsp;2017&nbsp;/&nbsp;{year}</p>
</footer>
<script>
const rows = Array.from(document.querySelectorAll('#lhTable tbody tr'));
const buttons = document.querySelectorAll('[data-filter]');
const searchInput = document.getElementById('searchInput');
const rowCount = document.getElementById('rowCount');
let activeFilter = 'all';

function applyFilters() {{
  const q = searchInput.value.trim().toLowerCase();
  let visible = 0;
  rows.forEach(tr => {{
    const url = tr.dataset.url;
    const p = +tr.dataset.perf, a = +tr.dataset.a11y, b = +tr.dataset.bp, s = +tr.dataset.seo, ok = tr.dataset.ok === '1';
    let matchFilter = true;
    if (activeFilter === 'ok') matchFilter = ok;
    else if (activeFilter === 'fix') matchFilter = !ok;
    else if (activeFilter === 'perf') matchFilter = p < 95;
    else if (activeFilter === 'a11y') matchFilter = a < 100;
    else if (activeFilter === 'bp') matchFilter = b < 100;
    else if (activeFilter === 'seo') matchFilter = s < 100;
    const show = matchFilter && (!q || url.includes(q));
    tr.classList.toggle('hidden', !show);
    if (show) visible++;
  }});
  rowCount.textContent = `${{visible}} / ${{rows.length}} page(s) affichée(s)`;
}}

buttons.forEach(btn => btn.addEventListener('click', () => {{
  buttons.forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  activeFilter = btn.dataset.filter;
  applyFilters();
}}));
searchInput.addEventListener('input', applyFilters);

document.querySelectorAll('#lhTable th').forEach(th => {{
  let asc = true;
  th.addEventListener('click', () => {{
    const col = +th.dataset.col, isNum = th.dataset.type === 'num';
    const tbody = document.querySelector('#lhTable tbody');
    rows.sort((r1, r2) => {{
      const v1 = isNum ? +r1.children[col].dataset.val : r1.children[col].innerText.toLowerCase();
      const v2 = isNum ? +r2.children[col].dataset.val : r2.children[col].innerText.toLowerCase();
      return asc ? (v1 > v2 ? 1 : -1) : (v1 < v2 ? 1 : -1);
    }});
    asc = !asc;
    rows.forEach(r => tbody.appendChild(r));
  }});
}});
</script>
</body>
</html>"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")


def audit_single_page(
    lh_bin: str,
    port: int,
    site_label: str,
    upath: str,
    desktop: bool,
    chrome_path: Path | None,
    runs: int,
) -> tuple[dict | None, str]:
    """Audite une page `runs` fois et retourne le résultat médian + la trace des runs."""
    full_url = f"http://127.0.0.1:{port}{upath}"
    run_samples: list[dict] = []
    errors: list[str] = []

    for run_i in range(1, runs + 1):
        try:
            data = run_lighthouse(lh_bin, full_url, desktop, chrome_path)
        except Exception as exc:
            errors.append(f"run {run_i}/{runs}: {exc}")
            continue
        cats = data.get("categories", {})
        audits = data.get("audits", {})
        failed = []
        for k, a in audits.items():
            if a.get("score") is not None and a.get("score") < 0.9 and a.get("scoreDisplayMode") in ("binary", "numeric"):
                title = a.get("title", k)
                disp = a.get("displayValue")
                failed.append(f"{title} ({disp})" if disp else title)
                if len(failed) >= 5:
                    break
        run_samples.append({
            "performance": format_score(cats.get("performance", {}).get("score")),
            "accessibility": format_score(cats.get("accessibility", {}).get("score")),
            "best_practices": format_score(cats.get("best-practices", {}).get("score")),
            "seo": format_score(cats.get("seo", {}).get("score")),
            "lcp": audits.get("largest-contentful-paint", {}).get("displayValue", "?"),
            "cls": audits.get("cumulative-layout-shift", {}).get("displayValue", "?"),
            "tbt": audits.get("total-blocking-time", {}).get("displayValue", "?"),
            "failed_audits": failed,
        })

    if not run_samples:
        return None, " ; ".join(errors) or "Échec inconnu"

    perf = int(round(statistics.median(s["performance"] for s in run_samples)))
    a11y = int(round(statistics.median(s["accessibility"] for s in run_samples)))
    bp = int(round(statistics.median(s["best_practices"] for s in run_samples)))
    seo = int(round(statistics.median(s["seo"] for s in run_samples)))
    median_sample = sorted(run_samples, key=lambda s: s["performance"])[len(run_samples) // 2]
    perf_list = ", ".join(str(s["performance"]) for s in run_samples)

    return {
        "url": upath,
        "full_url": f"https://www.{serve_root.name}{upath}",
        "performance": perf,
        "accessibility": a11y,
        "best_practices": bp,
        "seo": seo,
        "lcp": median_sample["lcp"],
        "cls": median_sample["cls"],
        "tbt": median_sample["tbt"],
        "failed_audits": median_sample["failed_audits"],
    }, perf_list


def audit_profile(
    lh_bin: str,
    port: int,
    site_label: str,
    url_paths: list[str],
    desktop: bool,
    chrome_path: Path | None,
    min_score: int,
    runs: int,
    workers: int,
    mode_label: str,
    html_out: str,
    no_html: bool,
) -> tuple[list[dict], int]:
    """Exécute `runs` audits Lighthouse par page pour un profil et retient la médiane."""
    effective_workers = max(1, min(workers, len(url_paths))) if url_paths else 1
    print(f"\n=== AUDIT LIGHTHOUSE ({mode_label.upper()}, médiane sur {runs} exécution(s), {effective_workers} worker(s)) — {len(url_paths)} page(s) ===\n")

    ordered_results: list[dict | None] = [None] * len(url_paths)
    below_threshold = 0
    total = len(url_paths)

    def handle_done(idx: int, upath: str, item: dict | None, info: str) -> None:
        nonlocal below_threshold
        if item is None:
            print(f"[{idx + 1}/{total}] {upath} -> ERREUR : {info}")
            below_threshold += 1
            return
        ordered_results[idx] = item
        low = min(item["performance"], item["accessibility"], item["best_practices"], item["seo"]) < min_score
        if low:
            below_threshold += 1
        status = "ALERTE" if low else "OK"
        print(f"[{idx + 1}/{total}] [{status}] {upath}")
        print(
            f"   Perf: {item['performance']} (runs: {info}) | A11y: {item['accessibility']} | BP: {item['best_practices']} | SEO: {item['seo']}"
            f"  (LCP: {item['lcp']}, CLS: {item['cls']}, TBT: {item['tbt']})"
        )
        if item["failed_audits"]:
            print(f"   Motifs : {' ; '.join(item['failed_audits'])}")

    if effective_workers == 1:
        for idx, upath in enumerate(url_paths):
            item, info = audit_single_page(lh_bin, port, serve_root, upath, desktop, chrome_path, runs)
            handle_done(idx, upath, item, info)
    else:
        with ThreadPoolExecutor(max_workers=effective_workers) as pool:
            future_map = {
                pool.submit(audit_single_page, lh_bin, port, serve_root, upath, desktop, chrome_path, runs): (idx, upath)
                for idx, upath in enumerate(url_paths)
            }
            for fut in as_completed(future_map):
                idx, upath = future_map[fut]
                try:
                    item, info = fut.result()
                except Exception as exc:
                    item, info = None, str(exc)
                handle_done(idx, upath, item, info)

    results = [r for r in ordered_results if r is not None]
    if results:
        print_summary_table(results)
        n = len(results)
        avg = lambda k: round(sum(r[k] for r in results) / n, 1)
        print(f"\n=== MOYENNE GLOBALE ({mode_label.upper()}) ===")
        print(f"Pages auditées : {n} | Perf: {avg('performance')} | A11y: {avg('accessibility')} | BP: {avg('best_practices')} | SEO: {avg('seo')}")
        print(f"Pages sous le seuil ({min_score}/100) : {below_threshold}")
        if not no_html:
            html_path = Path(html_out)
            if not html_path.is_absolute():
                html_path = ROOT_DIR / html_path
            export_html_report(results, html_path, mode_label, runs=runs, site_name=site_label)
            print(f"Rapport HTML ({mode_label}) généré : {html_path}")

    return results, below_threshold


def main() -> int:
    date_prefix = datetime.now().strftime("%y%m%d")
    default_mobile_html = f"reports/{date_prefix}-report-lighthouse-mobile.html"
    default_desktop_html = f"reports/{date_prefix}-report-lighthouse-desktop.html"
    parser = argparse.ArgumentParser(description="Audit Lighthouse local (page ou site entier)")
    parser.add_argument("target", help="Dossier site, fichier HTML ou URL (ex: ./my-site ou https://example.com)")
    parser.add_argument("--sitemap", default="", help="Chemin optionnel vers un sitemap XML")
    parser.add_argument("--runs", type=int, default=3, help="Nombre d'exécutions par page pour calculer la médiane (défaut: 3)")
    parser.add_argument("--workers", type=int, default=3, help="Nombre de pages auditées en parallèle (défaut: 3)")
    parser.add_argument("--mobile-only", action="store_true", help="N'auditer que le profil Mobile")
    parser.add_argument("--desktop-only", "--desktop", dest="desktop_only", action="store_true", help="N'auditer que le profil Ordinateur (Desktop)")
    parser.add_argument("--source", action="store_true", help="Auditer le dossier source au lieu de dist/")
    parser.add_argument("--min-score", type=int, default=90, help="Seuil d'alerte sur les scores /100 (défaut: 90)")
    parser.add_argument("--limit", type=int, default=0, help="Limiter aux N premières pages (0 = toutes)")
    parser.add_argument("--json-out", help="Chemin optionnel pour enregistrer le résumé JSON")
    parser.add_argument("--mobile-html-out", default=default_mobile_html, help=f"Rapport HTML Mobile (défaut: {default_mobile_html})")
    parser.add_argument("--desktop-html-out", default=default_desktop_html, help=f"Rapport HTML Ordinateur (défaut: {default_desktop_html})")
    parser.add_argument("--no-html", action="store_true", help="Ne pas générer de rapport HTML")
    args = parser.parse_args()

    if args.runs < 1:
        print("[ERREUR] --runs doit être >= 1")
        return 1
    if args.workers < 1:
        print("[ERREUR] --workers doit être >= 1")
        return 1
    if args.mobile_only and args.desktop_only:
        print("[ERREUR] --mobile-only et --desktop-only sont mutuellement exclusifs.")
        return 1

    lh_bin = find_lighthouse()
    if not lh_bin:
        print("[ERREUR] 'lighthouse' est introuvable. Installez Node.js puis exécutez : npm install -g lighthouse")
        return 1

    try:
        serve_root, url_paths, site_label, live_base = resolve_target(args.target, sitemap_arg=args.sitemap)
    except Exception as exc:
        print(f"[ERREUR] {exc}")
        return 1

    if args.limit > 0:
        url_paths = url_paths[: args.limit]

    chrome_path = find_chrome()
    server = None
    port = 0
    if serve_root is not None:
        handler = partial(CleanUrlHandler, directory=str(serve_root))
        server = QuietHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(f"Serveur local : http://127.0.0.1:{port} ({serve_root})")
    else:
        print(f"Audit URL live : {url_paths[0]}")

    all_json: dict[str, list[dict]] = {}
    total_below = 0
    try:
        if not args.desktop_only:
            res_m, low_m = audit_profile(
                lh_bin, port, site_label, url_paths, False, chrome_path,
                args.min_score, args.runs, args.workers, "Mobile", args.mobile_html_out, args.no_html,
            )
            all_json["mobile"] = res_m
            total_below += low_m

        if not args.mobile_only:
            res_d, low_d = audit_profile(
                lh_bin, port, site_label, url_paths, True, chrome_path,
                args.min_score, args.runs, args.workers, "Ordinateur", args.desktop_html_out, args.no_html,
            )
            all_json["desktop"] = res_d
            total_below += low_d
    finally:
        if server is not None:
            server.shutdown()

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(all_json, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Rapport JSON enregistré dans : {args.json_out}")

    return 1 if total_below > 0 else 0


if __name__ == "__main__":
    sys.exit(main())

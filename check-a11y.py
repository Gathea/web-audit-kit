#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit d'accessibilité avancé (RGAA 4.1.2 statique + WCAG 2.2 AA dynamique).
Réutilise le serveur local et les utilitaires de check-lighthouse.py sans duplication.

Exemples :
  python check-a11y.py ./my-site --fast
  python check-a11y.py ./my-site/index.html --fast
  python check-a11y.py https://example.com --browser
  python check-a11y.py ./my-site --all --limit 15
"""

import argparse
from datetime import datetime
from functools import partial
import html
from html.parser import HTMLParser
import importlib.util
from pathlib import Path
import re
import sys
import threading

ROOT_DIR = Path.cwd()
SCRIPT_DIR = Path(__file__).resolve().parent

from audit_common import CleanUrlHandler, QuietHTTPServer, find_chrome, is_url, resolve_target
CHROME_DEFAULT = find_chrome()

GENERIC_ALT_RE = re.compile(
    r"^(?:image|photo|picture|img|icon|icone|avatar|logo|banniere|banner|illustration)?\s*\d*$"
    r"|\.(?:webp|jpe?g|png|svg|gif|avif)$",
    re.IGNORECASE,
)
GENERIC_LINK_TEXTS = {
    "cliquez ici", "cliquer ici", "ici", "lire la suite", "en savoir plus",
    "voir plus", "plus", "lien", "suite",
    "click here", "here", "read more", "learn more", "see more", "more", "link",
}
CSS_BARE_VW_CLAMP_RE = re.compile(
    r"font-size:\s*clamp\([^;)]*?,\s*\d+(?:\.\d+)?vw\s*,[^;)]*\)"
)


class RgaaHtmlAuditor(HTMLParser):
    """Analyse statique RGAA 4.1.2 d'un document HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_svg = 0
        self.html_lang = ""
        self.has_main = False
        self.has_header = False
        self.has_footer = False
        self.nav_count = 0
        self.navs_without_label = 0
        self.has_skip_link = False

        self.headings: list[tuple[int, str]] = []
        self._cur_heading_level: int | None = None
        self._heading_buf: list[str] = []

        self.imgs_missing_alt = 0
        self.imgs_generic_alt: list[str] = []
        self.imgs_long_alt = 0

        self._link_stack: list[dict] = []
        self.link_texts: dict[str, set[str]] = {}
        self.vague_links: list[str] = []
        self.blank_links_missing_rel = 0

        self.labels_for: set[str] = set()
        self.in_label = False
        self.pending_inputs: list[tuple[str, str]] = []
        self.inputs_missing_label: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr = {k.lower(): (v or "") for k, v in attrs}

        if t == "svg":
            self.in_svg += 1
        if self.in_svg > 0 and t != "svg":
            return

        if t == "html":
            self.html_lang = attr.get("lang", "").strip()
        elif t == "main":
            self.has_main = True
        elif t == "header":
            self.has_header = True
        elif t == "footer":
            self.has_footer = True
        elif t == "nav":
            self.nav_count += 1
            if not (attr.get("aria-label", "").strip() or attr.get("aria-labelledby", "").strip()):
                self.navs_without_label += 1
        elif t == "label":
            self.in_label = True
            if attr.get("for", "").strip():
                self.labels_for.add(attr["for"].strip())
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._cur_heading_level = int(t[1])
            self._heading_buf = []
        elif t == "img":
            is_deco = attr.get("aria-hidden", "").lower() == "true" or attr.get("role", "").lower() == "presentation"
            if "alt" not in attr:
                if not is_deco:
                    self.imgs_missing_alt += 1
            else:
                alt_txt = attr["alt"].strip()
                if alt_txt and GENERIC_ALT_RE.search(alt_txt):
                    self.imgs_generic_alt.append(alt_txt[:50])
                if len(alt_txt) > 140:
                    self.imgs_long_alt += 1
                if self._link_stack and alt_txt:
                    self._link_stack[-1]["text"].append(alt_txt)
        elif t == "a":
            href = attr.get("href", "").strip()
            cls = attr.get("class", "")
            if "skip-link" in cls or href == "#main-content":
                self.has_skip_link = True
            if attr.get("target", "").lower() == "_blank":
                rel = attr.get("rel", "").lower()
                if "noopener" not in rel:
                    self.blank_links_missing_rel += 1
            self._link_stack.append({
                "href": href,
                "aria": attr.get("aria-label", "").strip(),
                "title": attr.get("title", "").strip(),
                "text": [],
            })
        elif t in ("input", "select", "textarea") and not self.in_label:
            itype = attr.get("type", "text").lower()
            if t == "input" and itype in ("hidden", "submit", "button", "reset", "image"):
                return
            has_aria = bool(attr.get("aria-label", "").strip() or attr.get("aria-labelledby", "").strip())
            fid = attr.get("id", "").strip()
            if not has_aria:
                self.pending_inputs.append((fid, f"<{t} name={attr.get('name', fid or '?')}>"))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        t = tag.lower()
        if t == "svg" and self.in_svg > 0:
            self.in_svg -= 1
        elif t == "a" and self._link_stack:
            self._close_link()

    def handle_data(self, data: str) -> None:
        if self._cur_heading_level is not None:
            self._heading_buf.append(data)
        if self._link_stack and data.strip():
            self._link_stack[-1]["text"].append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "svg" and self.in_svg > 0:
            self.in_svg -= 1
            return
        if t == "label":
            self.in_label = False
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6") and self._cur_heading_level is not None:
            txt = re.sub(r"\s+", " ", "".join(self._heading_buf)).strip()
            self.headings.append((self._cur_heading_level, txt))
            self._cur_heading_level = None
            self._heading_buf = []
        elif t == "a" and self._link_stack:
            self._close_link()

    def _close_link(self) -> None:
        item = self._link_stack.pop()
        visible = re.sub(r"\s+", " ", " ".join(item["text"])).strip()
        label = item["aria"] or visible or item["title"]
        low = label.lower()
        href = item["href"]
        if href and low in GENERIC_LINK_TEXTS and not item["aria"]:
            self.vague_links.append(f"{label} -> {href[:40]}")
        if href and not href.startswith("#") and label and len(label) > 2:
            norm_href = href
            if norm_href.startswith(("http://", "https://")):
                from urllib.parse import urlparse
                norm_href = urlparse(norm_href).path or "/"
            if norm_href.startswith("/") and len(norm_href) > 1 and not norm_href.endswith("/"):
                norm_href = norm_href
            self.link_texts.setdefault(low, set()).add(norm_href or "/")


def audit_html_rgaa(html_path: Path) -> list[dict]:
    """Retourne la liste des constats RGAA statiques pour une page HTML."""
    findings: list[dict] = []
    txt = html_path.read_text(encoding="utf-8", errors="replace")
    auditor = RgaaHtmlAuditor()
    try:
        auditor.feed(txt)
        auditor.close()
    except Exception as exc:
        return [{"severity": "error", "rule": "RGAA-PARSE", "detail": f"Erreur parse HTML : {exc}"}]

    if not auditor.html_lang:
        findings.append({"severity": "error", "rule": "RGAA 8.3", "detail": "Attribut lang manquant sur <html>"})

    h1s = [h for lvl, h in auditor.headings if lvl == 1]
    if len(h1s) != 1:
        findings.append({"severity": "error", "rule": "RGAA 9.1", "detail": f"{len(h1s)} balise(s) <h1> (attendu : 1)"})

    prev_lvl = 0
    for lvl, htxt in auditor.headings:
        if not htxt:
            findings.append({"severity": "warn", "rule": "RGAA 9.1", "detail": f"<h{lvl}> vide"})
        if prev_lvl and lvl > prev_lvl + 1:
            findings.append({"severity": "warn", "rule": "RGAA 9.1", "detail": f"Saut de titre <h{prev_lvl}> -> <h{lvl}> ({htxt[:45]})"})
        prev_lvl = lvl

    is_amp_story = "<amp-story" in txt.lower()
    if not is_amp_story:
        if not auditor.has_main:
            findings.append({"severity": "warn", "rule": "RGAA 9.2", "detail": "Balise <main> absente"})
        if not auditor.has_skip_link:
            findings.append({"severity": "warn", "rule": "RGAA 12.7", "detail": "Lien d'évitement (.skip-link / #main-content) absent"})
    if auditor.nav_count > 1 and auditor.navs_without_label > 0:
        findings.append({"severity": "warn", "rule": "RGAA 12.6", "detail": f"{auditor.navs_without_label} <nav> sans aria-label parmi {auditor.nav_count}"})

    if auditor.imgs_missing_alt > 0:
        findings.append({"severity": "error", "rule": "RGAA 1.1", "detail": f"{auditor.imgs_missing_alt} <img> sans attribut alt"})
    if auditor.imgs_generic_alt:
        findings.append({"severity": "warn", "rule": "RGAA 1.3", "detail": f"alt générique/nom de fichier : {', '.join(auditor.imgs_generic_alt[:3])}"})
    if auditor.imgs_long_alt > 0:
        findings.append({"severity": "warn", "rule": "RGAA 1.3", "detail": f"{auditor.imgs_long_alt} alt > 140 caractères"})

    if auditor.vague_links:
        findings.append({"severity": "warn", "rule": "RGAA 6.1", "detail": f"Lien(s) non explicite(s) : {', '.join(auditor.vague_links[:3])}"})
    if auditor.blank_links_missing_rel > 0:
        findings.append({"severity": "warn", "rule": "WCAG/Sec", "detail": f"{auditor.blank_links_missing_rel} lien(s) target=\"_blank\" sans rel=\"noopener\""})
    ambiguous = [f"{k} ({len(v)} URLs)" for k, v in auditor.link_texts.items() if len(v) > 1]
    if ambiguous:
        findings.append({"severity": "warn", "rule": "RGAA 6.1", "detail": f"Même intitulé vers des URLs distinctes : {', '.join(ambiguous[:2])}"})

    inputs_missing_label = [
        desc for fid, desc in auditor.pending_inputs
        if not fid or fid not in auditor.labels_for
    ]
    if inputs_missing_label:
        findings.append({"severity": "error", "rule": "RGAA 11.1", "detail": f"Champ(s) sans label : {', '.join(inputs_missing_label[:3])}"})

    return findings


def audit_css_a11y(css_path: Path) -> list[dict]:
    """Contrôle CSS RGAA / WCAG 2.2 / DESIGN.md."""
    findings: list[dict] = []
    txt = css_path.read_text(encoding="utf-8", errors="replace")
    if css_path.name != "slides.css":
        for m in CSS_BARE_VW_CLAMP_RE.finditer(txt):
            findings.append({"severity": "error", "rule": "WCAG 1.4.4", "detail": f"clamp() sans rem : {m.group(0)}"})
        if re.search(r"text-align:\s*justify\b", txt) and "hyphens:" not in txt:
            findings.append({"severity": "error", "rule": "DESIGN.md", "detail": "text-align: justify sans hyphens: auto"})
        if re.search(r"outline:\s*(?:none|0)\b", txt) and ":focus-visible" not in txt:
            findings.append({"severity": "error", "rule": "WCAG 2.4.7", "detail": "outline: none/0 sans :focus-visible"})
    if "@keyframes" in txt and "prefers-reduced-motion" not in txt:
        findings.append({"severity": "warn", "rule": "WCAG 2.3.3", "detail": "Animation @keyframes sans garde prefers-reduced-motion"})
    return findings


def run_browser_wcag22(urls: list[str], site_dir: Path, port: int) -> dict[str, list[dict]]:
    """Exécute les tests dynamiques WCAG 2.2 AA via Playwright (reflow 320px, focus, cibles, thème clair)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[INFO] Playwright non installé : tests navigateur WCAG 2.2 ignorés.")
        print("       Pour l'activer : pip install playwright && playwright install chromium")
        return {}

    results: dict[str, list[dict]] = {}
    axe_js = None
    for candidate in (
        ROOT_DIR / "node_modules" / "axe-core" / "axe.min.js",
        Path.home() / ".cache" / "axe.min.js",
    ):
        if candidate.is_file():
            axe_js = candidate.read_text(encoding="utf-8", errors="ignore")
            break

    with sync_playwright() as p:
        launch_args = {"headless": True}
        if CHROME_DEFAULT.exists():
            launch_args["executable_path"] = str(CHROME_DEFAULT)
        browser = p.chromium.launch(**launch_args)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        for upath in urls:
            full_url = f"http://127.0.0.1:{port}{upath}"
            page_findings: list[dict] = []
            try:
                page.set_viewport_size({"width": 1280, "height": 800})
                page.goto(full_url, wait_until="networkidle", timeout=25000)

                # 1. Focus Not Obscured (WCAG 2.4.11) sur les 15 premiers Tab
                obscured = page.evaluate("""() => {
                    const issues = [];
                    const header = document.querySelector('.bandeau');
                    const hRect = header ? header.getBoundingClientRect() : null;
                    const focusables = Array.from(document.querySelectorAll('a[href], button:not([disabled]), input, select, textarea, [tabindex="0"]'))
                        .filter(el => el.offsetParent !== null).slice(0, 15);
                    for (const el of focusables) {
                        el.focus({preventScroll: false});
                        const r = el.getBoundingClientRect();
                        if (hRect && r.width > 0 && r.height > 0 && r.top < hRect.bottom && r.bottom > hRect.top) {
                            issues.push(el.tagName.toLowerCase() + (el.className ? '.' + String(el.className).split(' ')[0] : ''));
                        }
                    }
                    return issues;
                }""")
                if obscured:
                    page_findings.append({"severity": "warn", "rule": "WCAG 2.4.11", "detail": f"Focus masqué par .bandeau : {', '.join(obscured[:3])}"})

                # 2. Reflow 320px (WCAG 1.4.10)
                page.set_viewport_size({"width": 320, "height": 568})
                overflow_320 = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                if overflow_320 > 2:
                    page_findings.append({"severity": "error", "rule": "WCAG 1.4.10", "detail": f"Débordement horizontal à 320px (+{overflow_320}px)"})

                # 3. Target Size mobile 375px (WCAG 2.5.8 >= 24x24px)
                page.set_viewport_size({"width": 375, "height": 812})
                small_targets = page.evaluate("""() => {
                    const bad = [];
                    const els = document.querySelectorAll('button, nav a[href], .headline-tag, .bandeau a[href]');
                    for (const el of els) {
                        if (el.offsetParent === null) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width > 0 && r.height > 0 && (r.width < 24 || r.height < 24)) {
                            bad.push((el.textContent || el.getAttribute('aria-label') || el.tagName).trim().slice(0, 25) + ` (${Math.round(r.width)}x${Math.round(r.height)})`);
                        }
                    }
                    return bad;
                }""")
                if small_targets:
                    page_findings.append({"severity": "warn", "rule": "WCAG 2.5.8", "detail": f"Cible(s) < 24x24px : {', '.join(small_targets[:3])}"})

                # 4. Thème clair (light-theme) : vérifier qu'il s'applique sans erreur
                page.evaluate("() => document.documentElement.classList.add('light-theme')")
                same_color = page.evaluate("""() => {
                    const body = getComputedStyle(document.body);
                    return body.color === body.backgroundColor;
                }""")
                if same_color:
                    page_findings.append({"severity": "error", "rule": "Theme Clair", "detail": "Couleur texte == fond en mode .light-theme"})

                # 5. axe-core complet si présent localement
                if axe_js:
                    page.add_script_tag(content=axe_js)
                    violations = page.evaluate("""async () => {
                        const res = await axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa'] } });
                        return res.violations.map(v => ({ id: v.id, impact: v.impact, count: v.nodes.length, help: v.help }));
                    }""")
                    for v in violations:
                        sev = "error" if v["impact"] in ("critical", "serious") else "warn"
                        page_findings.append({"severity": sev, "rule": f"axe:{v['id']}", "detail": f"{v['help']} ({v['count']} nœud(s))"})
            except Exception as exc:
                page_findings.append({"severity": "error", "rule": "BROWSER", "detail": str(exc)[:100]})
            results[upath] = page_findings

        browser.close()
    return results


def render_html_report(site_name: str, page_rows: list[dict], css_rows: list[dict], out_path: Path) -> None:
    """Génère un rapport HTML filtrable sur le modèle des rapports mesures/."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    err_total = sum(1 for r in page_rows + css_rows for f in r["findings"] if f["severity"] == "error")
    warn_total = sum(1 for r in page_rows + css_rows for f in r["findings"] if f["severity"] == "warn")

    rows_html = []
    for r in page_rows + css_rows:
        errs = sum(1 for f in r["findings"] if f["severity"] == "error")
        warns = sum(1 for f in r["findings"] if f["severity"] == "warn")
        badge = "OK" if not r["findings"] else f"{errs} err / {warns} warn"
        details = "<br>".join(
            f'<span class="sev-{f["severity"]}">[{html.escape(f["rule"])}]</span> {html.escape(f["detail"])}'
            for f in r["findings"]
        ) or '<span class="ok">Aucun écart détecté</span>'
        rows_html.append(
            f'<tr data-err="{errs}" data-warn="{warns}">'
            f'<td><code>{html.escape(r["target"])}</code></td>'
            f'<td>{badge}</td>'
            f'<td>{details}</td></tr>'
        )

    doc = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Audit Accessibilité RGAA / WCAG 2.2 — {html.escape(site_name)}</title>
<style>
  body{{font-family:system-ui,-apple-system,sans-serif;background:#10192f;color:#e8eefc;margin:0;padding:2rem}}
  h1{{color:#F7BF3E;margin-top:0}}
  .kpis{{display:flex;gap:1rem;flex-wrap:wrap;margin:1rem 0 1.25rem}}
  .kpi{{background:#20325f;padding:.8rem 1.2rem;border-radius:.5rem;border:1px solid rgba(142,186,255,.3)}}
  .kpi strong{{display:block;font-size:1.4rem;color:#F7BF3E}}
  .filters{{display:flex;gap:.6rem;flex-wrap:wrap;align-items:center;margin:0 0 1rem}}
  .btn{{background:#20325f;color:#e8eefc;border:1px solid rgba(142,186,255,.4);padding:.45rem .85rem;border-radius:.4rem;cursor:pointer;font-weight:600;font-size:.88rem}}
  .btn:hover,.btn.active{{background:#F7BF3E;color:#10192f;border-color:#F7BF3E}}
  .btn:focus-visible,.search:focus-visible{{outline:2px solid #F7BF3E;outline-offset:2px}}
  .search{{background:#182442;color:#e8eefc;border:1px solid rgba(142,186,255,.4);padding:.45rem .75rem;border-radius:.4rem;font-size:.88rem;min-width:220px;margin-left:auto}}
  .count{{font-size:.85rem;color:#8ebaff}}
  table{{width:100%;border-collapse:collapse;background:#182442;border-radius:.5rem;overflow:hidden}}
  th,td{{padding:.65rem .8rem;border-bottom:1px solid rgba(142,186,255,.15);text-align:left;vertical-align:top;font-size:.9rem}}
  th{{background:#0b1320;color:#8ebaff}}
  .sev-error{{color:#ff6b81;font-weight:700}}
  .sev-warn{{color:#F7BF3E;font-weight:700}}
  .ok{{color:#7bed9f}}
</style>
</head>
<body>
  <h1>Audit Accessibilité (RGAA 4.1.2 + WCAG 2.2) — {html.escape(site_name)}</h1>
  <div class="kpis">
    <div class="kpi"><strong>{len(page_rows)}</strong>Pages HTML analysées</div>
    <div class="kpi"><strong>{len(css_rows)}</strong>Feuilles CSS analysées</div>
    <div class="kpi"><strong>{err_total}</strong>Erreurs</div>
    <div class="kpi"><strong>{warn_total}</strong>Avertissements</div>
  </div>
  <div class="filters">
    <button type="button" class="btn active" data-filter="all">Tout voir</button>
    <button type="button" class="btn" data-filter="error">Pages avec erreurs</button>
    <button type="button" class="btn" data-filter="warn">Pages avec avertissements</button>
    <button type="button" class="btn" data-filter="ok">Conformes (OK)</button>
    <span class="count" id="visibleCount"></span>
    <input type="search" id="searchInput" class="search" placeholder="Filtrer par URL ou constat..." aria-label="Filtrer par URL ou constat">
  </div>
  <table>
    <thead><tr><th>Cible</th><th>Statut</th><th>Constats</th></tr></thead>
    <tbody id="rowsBody">{''.join(rows_html)}</tbody>
  </table>
  <script>
  (() => {{
    let mode = 'all';
    const rows = Array.from(document.querySelectorAll('#rowsBody tr'));
    const countEl = document.getElementById('visibleCount');
    const searchEl = document.getElementById('searchInput');
    function apply() {{
      const q = (searchEl.value || '').trim().toLowerCase();
      let shown = 0;
      for (const tr of rows) {{
        const e = +tr.dataset.err, w = +tr.dataset.warn;
        let okMode = mode === 'all'
          || (mode === 'error' && e > 0)
          || (mode === 'warn' && w > 0)
          || (mode === 'ok' && e === 0 && w === 0);
        const okText = !q || tr.textContent.toLowerCase().includes(q);
        const vis = okMode && okText;
        tr.style.display = vis ? '' : 'none';
        if (vis) shown++;
      }}
      countEl.textContent = shown + ' / ' + rows.length + ' ligne(s)';
    }}
    document.querySelectorAll('.btn[data-filter]').forEach(btn => {{
      btn.addEventListener('click', () => {{
        document.querySelectorAll('.btn[data-filter]').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        mode = btn.dataset.filter;
        apply();
      }});
    }});
    searchEl.addEventListener('input', apply);
    apply();
  }})();
  </script>
</body>
</html>"""
    out_path.write_text(doc, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit accessibilité avancé (RGAA 4.1.2 statique + WCAG 2.2 navigateur)")
    parser.add_argument("target", nargs="?", default=".", help="Dossier site, fichier HTML ou URL (défaut: .)")
    parser.add_argument("--sitemap", default="", help="Chemin optionnel vers un sitemap XML")
    parser.add_argument("--fast", action="store_true", help="Audit statique RGAA + CSS uniquement (sans navigateur)")
    parser.add_argument("--browser", action="store_true", help="Audit navigateur WCAG 2.2 uniquement")
    parser.add_argument("--all", action="store_true", help="Combine audit statique RGAA + navigateur WCAG 2.2")
    parser.add_argument("--limit", type=int, default=0, help="Limiter le nombre de pages")
    parser.add_argument("--output", default="", help="Chemin du rapport HTML de sortie")
    args = parser.parse_args()

    run_static = not args.browser or args.all or args.fast
    run_browser = args.browser or args.all

    site_dir, urls, site_label, _ = resolve_target(args.target, sitemap_arg=args.sitemap)
    if site_dir is None:
        run_static = False
        run_browser = True
    if args.limit > 0:
        urls = urls[: args.limit]

    page_rows: list[dict] = []
    css_rows: list[dict] = []

    if run_static:
        print(f"=== AUDIT STATIQUE RGAA 4.1.2 ({site_label}) : {len(urls)} page(s) ===")
        for upath in urls:
            rel = "index.html" if upath == "/" else (f"{upath.lstrip('/')}index.html" if upath.endswith("/") else f"{upath.lstrip('/')}.html")
            html_file = site_dir / rel
            if not html_file.is_file():
                continue
            findings = audit_html_rgaa(html_file)
            page_rows.append({"target": upath, "findings": findings})
            errs = sum(1 for f in findings if f["severity"] == "error")
            warns = sum(1 for f in findings if f["severity"] == "warn")
            if errs or warns:
                print(f"  {upath}: {errs} err, {warns} warn")
                for f in findings:
                    print(f"    [{f['severity'].upper()} {f['rule']}] {f['detail']}")

        css_dir = site_dir / "styles"
        if css_dir.is_dir():
            for css_file in sorted(css_dir.glob("*.css")):
                c_findings = audit_css_a11y(css_file)
                css_rows.append({"target": f"styles/{css_file.name}", "findings": c_findings})
                if c_findings:
                    for f in c_findings:
                        print(f"  styles/{css_file.name}: [{f['severity'].upper()} {f['rule']}] {f['detail']}")

    if run_browser:
        print(f"\n=== AUDIT DYNAMIQUE WCAG 2.2 ({site_label}) : {len(urls)} page(s) ===")
        if site_dir is not None:
            handler = partial(CleanUrlHandler, directory=str(site_dir))
            server = QuietHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                browser_res = run_browser_wcag22(urls, site_dir, port)
            finally:
                server.shutdown()
                server.server_close()
        else:
            browser_res = run_browser_wcag22(urls, Path.cwd(), 0)

        by_target = {r["target"]: r for r in page_rows}
        for upath, b_findings in browser_res.items():
            if upath in by_target:
                by_target[upath]["findings"].extend(b_findings)
            else:
                page_rows.append({"target": upath, "findings": b_findings})
            for f in b_findings:
                print(f"  {upath}: [{f['severity'].upper()} {f['rule']}] {f['detail']}")

    date_prefix = datetime.now().strftime("%y%m%d")
    lang_suffix = "francais" if site_label.endswith(".fr") else "anglais"
    out_path = Path(args.output) if args.output else ROOT_DIR / "mesures" / f"{date_prefix}-rapport-a11y-{lang_suffix}.html"
    render_html_report(site_label, page_rows, css_rows, out_path)
    total_err = sum(1 for r in page_rows + css_rows for f in r["findings"] if f["severity"] == "error")
    total_warn = sum(1 for r in page_rows + css_rows for f in r["findings"] if f["severity"] == "warn")
    print(f"\nRapport HTML généré : {out_path}")
    print(f"Total : {total_err} erreur(s), {total_warn} avertissement(s)")
    return 1 if total_err > 0 else 0


if __name__ == "__main__":
    sys.exit(main())

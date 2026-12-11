#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit SEO inter-pages (Google Search Central, Schema.org, Sitemaps.org) générique.

Contrôle :
  - Doublons inter-pages (<title>, <meta name="description">) et longueurs SERP
  - Réciprocité bidirectionnelle hreflang (.fr <-> .com) et x-default
  - Cohérence rel="canonical", noindex (contact.html) et mapsite.xml (orphelines / oubliées)
  - Maillage interne : liens cassés ou pointant vers des redirections 301 (.htaccess)
  - Propriétés JSON-LD attendues par Google Rich Results (Article / BlogPosting)

Exemples :
  python check-seo.py ./my-site --domain https://example.com
  python check-seo.py ./site-fr --domain https://example.fr --lang fr-fr --mirror ./site-en --mirror-domain https://example.com --mirror-lang en-us
"""

import argparse
from datetime import datetime
import html
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import re
import sys
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

ROOT_DIR = Path.cwd()
SCRIPT_DIR = Path(__file__).resolve().parent

from audit_common import find_sitemap, parse_sitemap_urls, scan_html_urls

SKIP_WORDCOUNT_PREFIXES = ("/amp/", "/outils/vanilla-rgpd-consent/", "/outils/rss-reader/", "/tools/vanilla-rgpd-consent/", "/tools/rss-reader/")
SKIP_WORDCOUNT_URLS = {"/contact", "/404", "/plan-de-site", "/sitemap", "/mentions-legales", "/legal-notice", "/politique-de-confidentialite", "/privacy-policy"}


class SeoPageParser(HTMLParser):
    """Extrait les métadonnées SEO, liens internes, JSON-LD et comptage de mots d'une page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.in_script_ld = False
        self.in_ignored = 0
        self.in_body = False
        self.title_parts: list[str] = []
        self.ld_parts: list[str] = []
        self.jsonld_blocks: list[object] = []
        self.description = ""
        self.robots = ""
        self.canonical = ""
        self.hreflangs: dict[str, str] = {}
        self.internal_links: list[str] = []
        self.words_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr = {k.lower(): (v or "") for k, v in attrs}

        if t == "body":
            self.in_body = True
        if t in ("script", "style", "noscript", "svg"):
            self.in_ignored += 1

        if t == "title" and self.in_ignored == 0:
            self.in_title = True
        elif t == "script" and attr.get("type", "").lower() == "application/ld+json":
            self.in_script_ld = True
            self.ld_parts = []
        elif t == "meta":
            name = attr.get("name", "").lower()
            content = attr.get("content", "").strip()
            if name == "description" and content:
                self.description = content
            elif name == "robots" and content:
                self.robots = content.lower()
        elif t == "link":
            rels = {r.lower() for r in attr.get("rel", "").split()}
            href = attr.get("href", "").strip()
            if "canonical" in rels and href:
                self.canonical = href
            if "alternate" in rels and attr.get("hreflang") and href:
                self.hreflangs[attr["hreflang"].lower()] = href
        elif t == "a":
            href = attr.get("href", "").strip()
            if href and not href.startswith(("#", "mailto:", "tel:", "javascript:")):
                self.internal_links.append(href)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() in ("script", "style", "noscript", "svg") and self.in_ignored > 0:
            self.in_ignored -= 1

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.in_script_ld:
            self.ld_parts.append(data)
        if self.in_body and self.in_ignored == 0 and data.strip():
            self.words_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title = False
        elif t == "script" and self.in_script_ld:
            self.in_script_ld = False
            raw = "".join(self.ld_parts).strip()
            if raw:
                try:
                    self.jsonld_blocks.append(json.loads(raw))
                except Exception:
                    pass
        if t in ("script", "style", "noscript", "svg") and self.in_ignored > 0:
            self.in_ignored -= 1


def url_to_file(site_dir: Path, upath: str) -> Path:
    if upath == "/":
        return site_dir / "index.html"
    clean = upath.lstrip("/")
    if upath.endswith("/"):
        return site_dir / clean / "index.html"
    return site_dir / f"{clean}.html"


def normalize_internal_url(base_url: str, href: str, domain: str) -> str | None:
    resolved = urljoin(base_url, href)
    p = urlparse(resolved)
    dom_host = urlparse(domain).netloc
    if p.netloc != dom_host:
        return None
    path = p.path or "/"
    if path.endswith(".html"):
        path = path[:-5] or "/"
        if path.endswith("/index"):
            path = path[:-5] or "/"
    return path


def load_sitemap_urls(site_dir: Path, domain: str) -> set[str]:
    sm = site_dir / "mapsite.xml"
    urls: set[str] = set()
    if not sm.is_file():
        return urls
    try:
        tree = ET.parse(sm)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        for loc in tree.findall(".//sm:loc", ns):
            if loc.text:
                p = urlparse(loc.text.strip())
                if p.netloc == urlparse(domain).netloc:
                    urls.add(p.path or "/")
    except Exception:
        pass
    return urls


def load_htaccess_redirects(site_dir: Path) -> set[str]:
    ht = site_dir / ".htaccess"
    sources: set[str] = set()
    if not ht.is_file():
        return sources
    for line in ht.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s.startswith("Redirect 301 "):
            parts = s.split()
            if len(parts) >= 3:
                sources.add(parts[2])
        elif s.startswith("RewriteRule "):
            m = re.match(r"RewriteRule\s+\^?([^\s$?]+)", s)
            if m and "[R=301" in s:
                sources.add("/" + m.group(1).lstrip("/").rstrip("/"))
    return sources


def check_jsonld_items(blocks: list[object], findings: list[dict]) -> None:
    items: list[dict] = []
    for b in blocks:
        if isinstance(b, list):
            items.extend(x for x in b if isinstance(x, dict))
        elif isinstance(b, dict):
            if "@graph" in b and isinstance(b["@graph"], list):
                items.extend(x for x in b["@graph"] if isinstance(x, dict))
            else:
                items.append(b)

    for obj in items:
        raw_type = obj.get("@type", "")
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        if any(t in ("Article", "BlogPosting", "NewsArticle") for t in types):
            missing = [k for k in ("headline", "datePublished", "dateModified", "author", "image") if not obj.get(k)]
            if missing:
                findings.append({"severity": "warn", "rule": "GSC-JSONLD", "detail": f"Article sans champ(s) recommandé(s) : {', '.join(missing)}"})


def audit_site_data(site_path: str, domain: str, lang_code: str = "", sitemap_arg: str = "") -> dict:
    site_dir, raw_urls = resolve_site_and_urls(site_name, use_source=True)
    urls = [u for u in dict.fromkeys(raw_urls) if not u.startswith("/amp/")]
    sitemap_urls = {u for u in load_sitemap_urls(site_dir, domain) if not u.startswith("/amp/")}
    redirects_301 = load_htaccess_redirects(site_dir)

    pages: dict[str, dict] = {}
    inbound_links: dict[str, int] = {u: 0 for u in urls}
    titles_map: dict[str, list[str]] = {}
    descs_map: dict[str, list[str]] = {}

    for upath in urls:
        fpath = url_to_file(site_dir, upath)
        if not fpath.is_file():
            continue
        txt = fpath.read_text(encoding="utf-8", errors="replace")
        parser = SeoPageParser()
        try:
            parser.feed(txt)
            parser.close()
        except Exception as exc:
            pages[upath] = {"findings": [{"severity": "error", "rule": "SEO-PARSE", "detail": str(exc)}], "hreflangs": {}, "noindex": False}
            continue

        findings: list[dict] = []
        title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
        desc = re.sub(r"\s+", " ", parser.description).strip()
        noindex = "noindex" in parser.robots
        words = len(re.findall(r"\b\w+\b", " ".join(parser.words_buf)))
        full_url = f"{domain}{upath}"

        # 1. Title & Description (GSC)
        if not title:
            findings.append({"severity": "error", "rule": "GSC-TITLE", "detail": "Balise <title> manquante ou vide"})
        elif not noindex:
            titles_map.setdefault(title.lower(), []).append(upath)
            if len(title) < 20 or len(title) > 70:
                findings.append({"severity": "warn", "rule": "GSC-TITLE", "detail": f"Longueur <title> ({len(title)} car., idéal ~30–65)"})

        if not desc and not noindex:
            findings.append({"severity": "error", "rule": "GSC-DESC", "detail": "Meta description manquante"})
        elif desc and not noindex:
            descs_map.setdefault(desc.lower(), []).append(upath)
            if len(desc) < 60 or len(desc) > 165:
                findings.append({"severity": "warn", "rule": "GSC-DESC", "detail": f"Longueur meta description ({len(desc)} car., idéal ~70–160)"})

        # 2. Canonical & noindex (GSC + AGENTS.md)
        if noindex and upath in sitemap_urls:
            findings.append({"severity": "error", "rule": "GSC-SITEMAP", "detail": "Page en noindex présente dans mapsite.xml"})
        if not noindex:
            if not parser.canonical:
                findings.append({"severity": "error", "rule": "GSC-CANONICAL", "detail": "Balise rel=\"canonical\" manquante"})
            elif parser.canonical.rstrip("/") != full_url.rstrip("/"):
                findings.append({"severity": "warn", "rule": "GSC-CANONICAL", "detail": f"Canonical différent de l'URL ({parser.canonical})"})

        # 3. hreflang auto-référence
        if not noindex and parser.hreflangs and lang_code:
            if lang_code not in parser.hreflangs:
                findings.append({"severity": "error", "rule": "GSC-HREFLANG", "detail": f"Auto-référence hreflang=\"{lang_code}\" manquante"})
            if "x-default" not in parser.hreflangs:
                findings.append({"severity": "warn", "rule": "GSC-HREFLANG", "detail": "Attribut hreflang=\"x-default\" manquant"})

        # 4. Sitemap présence
        if sitemap_urls and not noindex and not upath.startswith("/amp/") and upath not in ("/404",) and upath not in sitemap_urls:
            findings.append({"severity": "warn", "rule": "GSC-SITEMAP", "detail": "Page indexable absente de mapsite.xml"})

        # 5. JSON-LD
        check_jsonld_items(parser.jsonld_blocks, findings)

        # 6. Contenu court
        if not noindex and not upath.startswith(SKIP_WORDCOUNT_PREFIXES) and upath not in SKIP_WORDCOUNT_URLS and words < 250:
            findings.append({"severity": "warn", "rule": "GSC-CONTENT", "detail": f"Contenu court ({words} mots)"})

        # 7. Maillage interne (301 ou 404 internes)
        for href in parser.internal_links:
            norm = normalize_internal_url(full_url, href, domain)
            if norm is None:
                continue
            if norm in inbound_links:
                inbound_links[norm] += 1
            elif norm.rstrip("/") in inbound_links:
                inbound_links[norm.rstrip("/")] += 1
            elif norm + "/" in inbound_links:
                inbound_links[norm + "/"] += 1
            elif norm in redirects_301 or norm.rstrip("/") in redirects_301:
                findings.append({"severity": "warn", "rule": "GSC-LINK-301", "detail": f"Lien interne vers une redirection 301 : {norm}"})
            else:
                # Vérifier fichier statique ou page HTML non auditée (ex: /amp/)
                static_cand = site_dir / norm.lstrip("/")
                if not static_cand.exists() and not url_to_file(site_dir, norm).is_file():
                    findings.append({"severity": "error", "rule": "GSC-LINK-404", "detail": f"Lien interne introuvable : {norm}"})

        pages[upath] = {
            "findings": findings,
            "hreflangs": parser.hreflangs,
            "noindex": noindex,
            "full_url": full_url,
        }

    # Doublons inter-pages
    for t_val, paths in titles_map.items():
        if len(paths) > 1:
            for p in paths:
                pages[p]["findings"].append({"severity": "error", "rule": "GSC-DUP-TITLE", "detail": f"Title identique à {len(paths) - 1} autre(s) page(s)"})
    for d_val, paths in descs_map.items():
        if len(paths) > 1:
            for p in paths:
                pages[p]["findings"].append({"severity": "error", "rule": "GSC-DUP-DESC", "detail": f"Meta description identique à {len(paths) - 1} autre(s) page(s)"})

    # Pages orphelines (dans sitemap mais 0 lien interne)
    for u in sitemap_urls:
        if u != "/" and u in pages and inbound_links.get(u, 0) == 0 and not u.startswith("/amp/"):
            pages[u]["findings"].append({"severity": "warn", "rule": "GSC-ORPHAN", "detail": "Page dans mapsite.xml avec 0 lien interne entrant"})

    return {"site_name": site_name, "domain": domain, "lang": lang_code, "pages": pages}


def verify_cross_hreflang(src: dict, dst: dict) -> None:
    """Vérifie la réciprocité bidirectionnelle hreflang entre deux sites miroirs."""
    pairs = [
        (src, dst, dst["lang"], src["lang"], dst["domain"]),
        (dst, src, src["lang"], dst["lang"], src["domain"]),
    ]
    for s, d, target_lang, back_lang, dst_domain in pairs:
        if not target_lang or not back_lang:
            continue
        for upath, pdata in s["pages"].items():
            if pdata["noindex"]:
                continue
            target_url = pdata["hreflangs"].get(target_lang)
            if not target_url:
                continue
            parsed = urlparse(target_url)
            if parsed.netloc != urlparse(dst_domain).netloc:
                continue
            dst_path = parsed.path or "/"
            dst_page = d["pages"].get(dst_path)
            if not dst_page:
                pdata["findings"].append({"severity": "error", "rule": "GSC-HREFLANG", "detail": f"Cible hreflang={target_lang} introuvable ({dst_path})"})
            elif dst_page["hreflangs"].get(back_lang, "").rstrip("/") != pdata["full_url"].rstrip("/"):
                pdata["findings"].append({"severity": "error", "rule": "GSC-HREFLANG", "detail": f"Réciprocité hreflang manquante sur {dst_path}"})


def render_html_report(sites_data: list[dict], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    all_rows = []
    for site_data in (fr_data, com_data):
        for upath, pdata in sorted(site_data["pages"].items()):
            all_rows.append({"site": site_data["site_name"], "target": upath, "findings": pdata["findings"]})

    err_total = sum(1 for r in all_rows for f in r["findings"] if f["severity"] == "error")
    warn_total = sum(1 for r in all_rows for f in r["findings"] if f["severity"] == "warn")

    rows_html = []
    for r in all_rows:
        errs = sum(1 for f in r["findings"] if f["severity"] == "error")
        warns = sum(1 for f in r["findings"] if f["severity"] == "warn")
        badge = "OK" if not r["findings"] else f"{errs} err / {warns} warn"
        details = "<br>".join(
            f'<span class="sev-{f["severity"]}">[{html.escape(f["rule"])}]</span> {html.escape(f["detail"])}'
            for f in r["findings"]
        ) or '<span class="ok">Conforme Google Search Central</span>'
        rows_html.append(
            f'<tr data-site="{html.escape(r["site"])}" data-err="{errs}" data-warn="{warns}">'
            f'<td><code>{html.escape(r["site"])}</code></td>'
            f'<td><code>{html.escape(r["target"])}</code></td>'
            f'<td>{badge}</td>'
            f'<td>{details}</td></tr>'
        )

    doc = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Audit SEO Google Search Central — Web Audit Kit</title>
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
  <h1>Audit SEO (Google Search Central) — Web Audit Kit</h1>
  <div class="kpis">
    <div class="kpi"><strong>{len(all_rows)}</strong>Pages analysées</div>
    <div class="kpi"><strong>{err_total}</strong>Erreurs</div>
    <div class="kpi"><strong>{warn_total}</strong>Avertissements</div>
  </div>
  <div class="filters">
    <button type="button" class="btn active" data-filter="all">Tout voir</button>
    <button type="button" class="btn" data-filter="error">Pages avec erreurs</button>
    <button type="button" class="btn" data-filter="warn">Pages avec avertissements</button>
    <button type="button" class="btn" data-filter="ok">Conformes (OK)</button>
    <span class="count" id="visibleCount"></span>
    <input type="search" id="searchInput" class="search" placeholder="Filtrer par site, URL ou règle..." aria-label="Filtrer par site, URL ou règle">
  </div>
  <table>
    <thead><tr><th>Site</th><th>URL</th><th>Statut</th><th>Constats</th></tr></thead>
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
    parser = argparse.ArgumentParser(description="Audit SEO Google Search Central inter-pages")
    parser.add_argument("target", nargs="?", default=".", help="Dossier du site statique (défaut: .)")
    parser.add_argument("--domain", default="https://example.com", help="Domaine canonique (ex: https://example.com)")
    parser.add_argument("--lang", default="", help="Code langue hreflang attendu (ex: fr-fr)")
    parser.add_argument("--sitemap", default="", help="Chemin optionnel vers un sitemap XML")
    parser.add_argument("--mirror", default="", help="Dossier optionnel d'un site miroir bilingue")
    parser.add_argument("--mirror-domain", default="", help="Domaine du site miroir (ex: https://example.co.uk)")
    parser.add_argument("--mirror-lang", default="", help="Code langue hreflang du miroir (ex: en-us)")
    parser.add_argument("--output", default="", help="Chemin du rapport HTML de sortie")
    args = parser.parse_args()

    main_data = audit_site_data(args.target, args.domain.rstrip("/"), args.lang.lower(), args.sitemap)
    sites_data = [main_data]
    if args.mirror:
        m_domain = (args.mirror_domain or args.domain).rstrip("/")
        mirror_data = audit_site_data(args.mirror, m_domain, args.mirror_lang.lower(), args.sitemap)
        verify_cross_hreflang(main_data, mirror_data)
        sites_data.append(mirror_data)

    for site_data in sites_data:
        print(f"=== AUDIT SEO ({site_data['site_name']}) : {len(site_data['pages'])} page(s) ===")
        for upath, pdata in sorted(site_data["pages"].items()):
            for f in pdata["findings"]:
                print(f"  {upath}: [{f['severity'].upper()} {f['rule']}] {f['detail']}")

    date_prefix = datetime.now().strftime("%y%m%d")
    out_path = Path(args.output) if args.output else ROOT_DIR / "reports" / f"{date_prefix}-report-seo.html"
    render_html_report(sites_data, out_path)

    err_total = sum(1 for sd in sites_data for pd in sd["pages"].values() for f in pd["findings"] if f["severity"] == "error")
    warn_total = sum(1 for sd in sites_data for pd in sd["pages"].values() for f in pd["findings"] if f["severity"] == "warn")
    print(f"\nRapport HTML généré : {out_path}")
    print(f"Total : {err_total} erreur(s), {warn_total} avertissement(s)")
    return 1 if err_total > 0 else 0


if __name__ == "__main__":
    sys.exit(main())

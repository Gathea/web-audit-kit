#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit de sécurité statique et en-têtes HTTP (--live / URL) pour tout site Web.
Contrôle :
  - En-têtes HTTP et durcissement .htaccess (CSP, HSTS, X-Frame-Options, nosniff, Referrer-Policy, Permissions-Policy)
  - HTML : liens target="_blank" sans rel="noopener", URLs javascript:, contenu mixte http://, handlers inline
  - JS : eval(), new Function(), document.write(), innerHTML dynamique, secrets/clés API
  - PHP : fonctions dangereuses, display_errors, CSRF/hash_equals sur formulaires POST
  - Fichiers sensibles (.env, .sql, .bak, phpinfo.php)

Exemples :
  python check-security.py ./my-site
  python check-security.py ./my-site --live --domain https://example.com
  python check-security.py https://example.com
"""

import argparse
from datetime import datetime
import html
import importlib.util
from pathlib import Path
import re
import sys
import urllib.request

ROOT_DIR = Path.cwd()
SCRIPT_DIR = Path(__file__).resolve().parent

from audit_common import is_url, resolve_target

SECRET_RE = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{35}|ghp_[0-9A-Za-z]{36}|sk-[0-9A-Za-z]{20,}|AKIA[0-9A-Z]{16})"
)
MIXED_CONTENT_RE = re.compile(
    r'(?:src|action|data)\s*=\s*["\'](http://(?!localhost|127\.0\.0\.1)[^"\']+)["\']',
    re.IGNORECASE,
)
JAVASCRIPT_URI_RE = re.compile(r'href\s*=\s*["\']\s*javascript:', re.IGNORECASE)
INLINE_HANDLER_RE = re.compile(r'\bon(?:click|load|error|mouseover|submit|focus)\s*=\s*["\']', re.IGNORECASE)
TARGET_BLANK_RE = re.compile(r'<a\b([^>]*\btarget\s*=\s*["\']_blank["\'][^>]*)>', re.IGNORECASE)
REL_RE = re.compile(r'\brel\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)


def audit_htaccess(ht_path: Path) -> list[dict]:
    findings: list[dict] = []
    if not ht_path.is_file():
        return [{"severity": "warn", "rule": "SEC-HTACCESS", "detail": ".htaccess absent (normal si Nginx/Cloud/Static ; utilisez --live pour vérifier les en-têtes HTTP)"}]

    txt = ht_path.read_text(encoding="utf-8", errors="replace")
    required_headers = [
        ("Content-Security-Policy", "SEC-CSP"),
        ("Strict-Transport-Security", "SEC-HSTS"),
        ("X-Content-Type-Options", "SEC-NOSNIFF"),
        ("Referrer-Policy", "SEC-REFERRER"),
        ("Permissions-Policy", "SEC-PERMISSIONS"),
    ]
    for hdr, code in required_headers:
        if hdr.lower() not in txt.lower():
            findings.append({"severity": "error", "rule": code, "detail": f"En-tête manquant dans .htaccess : {hdr}"})

    if "x-frame-options" not in txt.lower() and "frame-ancestors" not in txt.lower():
        findings.append({"severity": "error", "rule": "SEC-CLICKJACK", "detail": "Ni X-Frame-Options ni CSP frame-ancestors configuré"})

    if "'unsafe-eval'" in txt:
        findings.append({"severity": "error", "rule": "SEC-CSP", "detail": "Directive CSP dangereuse : 'unsafe-eval'"})

    if "unsafe-inline" in txt and "script-src" in txt:
        for line in txt.splitlines():
            if not line.strip().startswith("#") and re.search(r"script-src\b[^;]*'unsafe-inline'", line):
                findings.append({"severity": "warn", "rule": "SEC-CSP", "detail": "CSP script-src autorise 'unsafe-inline'"})
                break

    if "http://" in txt.lower():
        for idx, line in enumerate(txt.splitlines(), 1):
            s = line.strip()
            if s.startswith("#") or "RewriteCond %{HTTPS} off" in s:
                continue
            if "http://" in s.lower() and "localhost" not in s.lower() and "127.0.0.1" not in s.lower():
                findings.append({"severity": "warn", "rule": "SEC-HTACCESS", "detail": f"URL http:// ligne {idx} : {s[:60]}"})

    return findings


def audit_html_security(html_path: Path) -> list[dict]:
    findings: list[dict] = []
    txt = html_path.read_text(encoding="utf-8", errors="replace")

    for m in MIXED_CONTENT_RE.finditer(txt):
        findings.append({"severity": "error", "rule": "SEC-MIXED", "detail": f"Ressource en HTTP non chiffré : {m.group(1)[:65]}"})

    if JAVASCRIPT_URI_RE.search(txt):
        findings.append({"severity": "error", "rule": "SEC-XSS", "detail": "Lien javascript: détecté"})

    for m in INLINE_HANDLER_RE.finditer(txt):
        findings.append({"severity": "warn", "rule": "SEC-CSP", "detail": f"Gestionnaire d'événement inline : {m.group(0).strip()}"})

    missing_noopener = 0
    for m in TARGET_BLANK_RE.finditer(txt):
        rm = REL_RE.search(m.group(1))
        rel = rm.group(1).lower() if rm else ""
        if "noopener" not in rel:
            missing_noopener += 1
    if missing_noopener > 0:
        findings.append({"severity": "warn", "rule": "SEC-TABNAB", "detail": f"{missing_noopener} lien(s) target=\"_blank\" sans rel=\"noopener\""})

    sm = SECRET_RE.search(txt)
    if sm:
        findings.append({"severity": "error", "rule": "SEC-SECRET", "detail": f"Secret potentiel exposé : {sm.group(0)[:16]}..."})

    return findings


def audit_js_security(js_path: Path) -> list[dict]:
    findings: list[dict] = []
    txt = js_path.read_text(encoding="utf-8", errors="replace")
    # Ignorer commentaires simples lors de la détection eval/Function
    no_comments = re.sub(r"//.*?$|/\*.*?\*/", "", txt, flags=re.MULTILINE | re.DOTALL)

    if re.search(r"\beval\s*\(", no_comments):
        findings.append({"severity": "error", "rule": "SEC-JS", "detail": "Utilisation d'eval() détectée"})
    if re.search(r"\bnew\s+Function\s*\(", no_comments):
        findings.append({"severity": "error", "rule": "SEC-JS", "detail": "Utilisation de new Function() détectée"})
    if re.search(r"\bdocument\.write\s*\(", no_comments):
        findings.append({"severity": "error", "rule": "SEC-XSS", "detail": "Utilisation de document.write() détectée"})

    # innerHTML non vide (= "" ou = '' sont sûrs)
    dyn_inner = re.findall(r"\.innerHTML\s*=\s*(?!['\"]['\"])[^\n;]{3,50}", no_comments)
    if dyn_inner:
        findings.append({"severity": "warn", "rule": "SEC-XSS", "detail": f"{len(dyn_inner)} assignation(s) .innerHTML non vide (préférer textContent/DOMPurify/replaceChildren)"})

    sm = SECRET_RE.search(no_comments)
    if sm:
        findings.append({"severity": "error", "rule": "SEC-SECRET", "detail": f"Secret potentiel exposé : {sm.group(0)[:16]}..."})

    return findings


def audit_php_security(php_path: Path) -> list[dict]:
    findings: list[dict] = []
    txt = php_path.read_text(encoding="utf-8", errors="replace")
    for fn in ("eval", "shell_exec", "exec", "system", "passthru", "unserialize", "phpinfo"):
        if re.search(rf"\b{fn}\s*\(", txt):
            findings.append({"severity": "error", "rule": "SEC-PHP", "detail": f"Fonction PHP sensible détectée : {fn}()"})

    if re.search(r"ini_set\s*\(\s*['\"]display_errors['\"]\s*,\s*['\"]?(?:1|on)['\"]?\s*\)", txt, re.IGNORECASE):
        findings.append({"severity": "error", "rule": "SEC-PHP", "detail": "display_errors activé en PHP"})

    if "REQUEST_METHOD" in txt and "POST" in txt:
        if "csrf" not in txt.lower() and "hash_equals" not in txt.lower():
            findings.append({"severity": "warn", "rule": "SEC-CSRF", "detail": "Traitement POST sans jeton CSRF / hash_equals visible"})

    return findings


def check_live_headers(domain: str) -> list[dict]:
    findings: list[dict] = []
    req = urllib.request.Request(domain, method="HEAD", headers={"User-Agent": "SecurityAuditBot/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            for needed in (
                "strict-transport-security",
                "content-security-policy",
                "x-frame-options",
                "x-content-type-options",
                "referrer-policy",
                "permissions-policy",
            ):
                if needed not in hdrs:
                    findings.append({"severity": "error", "rule": "SEC-LIVE", "detail": f"En-tête absent en production ({domain}) : {needed}"})
    except Exception as exc:
        findings.append({"severity": "warn", "rule": "SEC-LIVE", "detail": f"Impossible d'interroger {domain} : {exc}"})
    return findings


def render_html_report(site_name: str, rows: list[dict], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    err_total = sum(1 for r in rows for f in r["findings"] if f["severity"] == "error")
    warn_total = sum(1 for r in rows for f in r["findings"] if f["severity"] == "warn")

    rows_html = []
    for r in rows:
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
<title>Audit Sécurité — {html.escape(site_name)}</title>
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
  <h1>Audit Sécurité — {html.escape(site_name)}</h1>
  <div class="kpis">
    <div class="kpi"><strong>{len(rows)}</strong>Cibles analysées</div>
    <div class="kpi"><strong>{err_total}</strong>Erreurs</div>
    <div class="kpi"><strong>{warn_total}</strong>Avertissements</div>
  </div>
  <div class="filters">
    <button type="button" class="btn active" data-filter="all">Tout voir</button>
    <button type="button" class="btn" data-filter="error">Avec erreurs</button>
    <button type="button" class="btn" data-filter="warn">Avec avertissements</button>
    <button type="button" class="btn" data-filter="ok">Conformes (OK)</button>
    <span class="count" id="visibleCount"></span>
    <input type="search" id="searchInput" class="search" placeholder="Filtrer par cible ou règle..." aria-label="Filtrer par cible ou règle">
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
    parser = argparse.ArgumentParser(description="Audit de sécurité statique et en-têtes HTTP")
    parser.add_argument("target", nargs="?", default=".", help="Dossier site, page HTML ou URL HTTPS (défaut: .)")
    parser.add_argument("--live", action="store_true", help="Vérifie aussi les en-têtes HTTPS en production")
    parser.add_argument("--domain", default="", help="URL HTTPS du site pour le contrôle --live (ex: https://example.com)")
    parser.add_argument("--sitemap", default="", help="Chemin optionnel vers un sitemap XML")
    parser.add_argument("--output", default="", help="Chemin du rapport HTML de sortie")
    args = parser.parse_args()

    if is_url(args.target):
        rows = [{"target": f"Live HTTPS ({args.target})", "findings": check_live_headers(args.target)}]
        date_prefix = datetime.now().strftime("%y%m%d")
        out_path = Path(args.output) if args.output else ROOT_DIR / "reports" / f"{date_prefix}-report-security.html"
        render_html_report(args.target, rows, out_path)
        err_total = sum(1 for r in rows for f in r["findings"] if f["severity"] == "error")
        warn_total = sum(1 for r in rows for f in r["findings"] if f["severity"] == "warn")
        for r in rows:
            for f in r["findings"]:
                print(f"  {r['target']}: [{f['severity'].upper()} {f['rule']}] {f['detail']}")
        print(f"\nRapport HTML généré : {out_path}")
        print(f"Total : {err_total} erreur(s), {warn_total} avertissement(s)")
        return 1 if err_total > 0 else 0

    site_dir, urls, site_label, _ = resolve_target(args.target, sitemap_arg=args.sitemap)
    domain = args.domain.rstrip("/")
    rows: list[dict] = []

    print(f"=== AUDIT SÉCURITÉ ({site_dir.name}) : {len(urls)} page(s) ===")

    # 1. .htaccess
    ht_findings = audit_htaccess(site_dir / ".htaccess")
    rows.append({"target": ".htaccess", "findings": ht_findings})

    # 2. Fichiers sensibles
    sens_findings: list[dict] = []
    for p in site_dir.rglob("*"):
        if p.is_file() and (p.name == ".env" or p.suffix.lower() in (".bak", ".sql", ".tmp") or p.name == "phpinfo.php"):
            sens_findings.append({"severity": "error", "rule": "SEC-FILE", "detail": f"Fichier sensible présent : {p.relative_to(site_dir).as_posix()}"})
    rows.append({"target": "Fichiers sensibles", "findings": sens_findings})

    # 3. HTML
    for upath in urls:
        rel = "index.html" if upath == "/" else (f"{upath.lstrip('/')}index.html" if upath.endswith("/") else f"{upath.lstrip('/')}.html")
        html_file = site_dir / rel
        if html_file.is_file():
            rows.append({"target": upath, "findings": audit_html_security(html_file)})

    # 4. JS
    for js_file in sorted((site_dir / "app").glob("*.js")) if (site_dir / "app").is_dir() else []:
        rows.append({"target": f"app/{js_file.name}", "findings": audit_js_security(js_file)})

    # 5. PHP
    for php_file in sorted(site_dir.rglob("*.php")):
        rows.append({"target": php_file.relative_to(site_dir).as_posix(), "findings": audit_php_security(php_file)})

    # 6. Live HTTPS optionnel
    if args.live:
        if not domain:
            print("[AVERTISSEMENT] --live ignoré : précisez --domain https://...")
        else:
            rows.append({"target": f"Live HTTPS ({domain})", "findings": check_live_headers(domain)})

    for r in rows:
        for f in r["findings"]:
            print(f"  {r['target']}: [{f['severity'].upper()} {f['rule']}] {f['detail']}")

    date_prefix = datetime.now().strftime("%y%m%d")
    out_path = Path(args.output) if args.output else ROOT_DIR / "reports" / f"{date_prefix}-report-security.html"
    render_html_report(site_dir.name, rows, out_path)

    err_total = sum(1 for r in rows for f in r["findings"] if f["severity"] == "error")
    warn_total = sum(1 for r in rows for f in r["findings"] if f["severity"] == "warn")
    print(f"\nRapport HTML généré : {out_path}")
    print(f"Total : {err_total} erreur(s), {warn_total} avertissement(s)")
    return 1 if err_total > 0 else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit d'écoconception web et d'empreinte carbone (EcoIndex + Website Carbon SWDM v4).
Réutilise le serveur local et Chrome/Lighthouse pour mesurer DOM, requêtes et poids réel transféré.

Exemples :
  python check-eco.py ./my-site/index.html
  python check-eco.py ./my-site
  python check-eco.py https://example.com --green-host
  python check-eco.py ./my-site --limit 10
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from functools import partial
import html
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import threading

ROOT_DIR = Path.cwd()
SCRIPT_DIR = Path(__file__).resolve().parent

# Réutilise les utilitaires de check-lighthouse.py sans duplication
_lh_spec = importlib.util.spec_from_file_location("check_lighthouse", SCRIPT_DIR / "check-lighthouse.py")
_lh_mod = importlib.util.module_from_spec(_lh_spec)
_lh_spec.loader.exec_module(_lh_mod)

CleanUrlHandler = _lh_mod.CleanUrlHandler
QuietHTTPServer = _lh_mod.QuietHTTPServer
from audit_common import find_chrome, find_lighthouse, is_url, resolve_target
CHROME_DEFAULT = find_chrome()

# Quantiles officiels EcoIndex (GreenIT.fr)
_ECO_QUANTILES_DOM = [0, 47, 75, 159, 233, 298, 358, 417, 476, 537, 603, 674, 753, 843, 949, 1076, 1237, 1459, 1801, 2479, 594601]
_ECO_QUANTILES_REQ = [0, 2, 15, 25, 33, 40, 46, 52, 58, 64, 70, 76, 83, 91, 100, 111, 125, 143, 171, 223, 3912]
_ECO_QUANTILES_SIZE = [0, 1.37, 144.7, 319.53, 479.46, 631.97, 783.38, 937.91, 1098.62, 1265.47, 1448.32, 1648.27, 1876.08, 2142.06, 2465.37, 2866.31, 3401.59, 4155.73, 5400.08, 8037.54, 223212.26]


def _compute_quantile(quantiles: list[float], val: float) -> float:
    for i in range(1, len(quantiles)):
        if val < quantiles[i]:
            return (i - 1) + (val - quantiles[i - 1]) / (quantiles[i] - quantiles[i - 1])
    return float(len(quantiles) - 1)


def compute_ecoindex(dom: int, requests: int, size_kb: float) -> dict:
    """Calcule le score EcoIndex (0-100), la note (A-G) et les estimations CO2 / eau."""
    q_dom = _compute_quantile(_ECO_QUANTILES_DOM, dom)
    q_req = _compute_quantile(_ECO_QUANTILES_REQ, requests)
    q_size = _compute_quantile(_ECO_QUANTILES_SIZE, size_kb)
    score = round(100.0 - 5.0 * (3.0 * q_dom + 2.0 * q_req + q_size) / 6.0, 1)
    score = max(0.0, min(100.0, score))

    if score > 80:
        grade = "A"
    elif score > 70:
        grade = "B"
    elif score > 55:
        grade = "C"
    elif score > 40:
        grade = "D"
    elif score > 25:
        grade = "E"
    elif score > 10:
        grade = "F"
    else:
        grade = "G"

    co2_g = round(2.0 + 2.0 * (50.0 - score) / 100.0, 2)
    water_cl = round(3.0 + 3.0 * (50.0 - score) / 100.0, 2)
    return {"score": score, "grade": grade, "co2_g": co2_g, "water_cl": water_cl}


def compute_swdm_v4(transfer_bytes: int, green_host: bool = False) -> dict:
    """Calcule l'empreinte carbone selon Sustainable Web Design Model v4 (Website Carbon)."""
    gb = transfer_bytes / (1000 ** 3)
    grid_intensity = 494.0  # gCO2e/kWh (moyenne mondiale SWDM v4)
    green_factor = 1.0 if green_host else 0.0

    # Énergie opérationnelle & intrinsèque (kWh/GB) — SWDM v4
    op_dc = 0.055 * (1.0 - green_factor)
    op_net = 0.059
    op_dev = 0.080
    emb_total = 0.012 + 0.013 + 0.081

    first_visit_g = gb * (op_dc + op_net + op_dev + emb_total) * grid_intensity
    # Pondération Website Carbon : 75% nouvelles visites + 25% retours (2% rechargés)
    adjusted_g = first_visit_g * (0.75 + 0.25 * 0.02)

    if adjusted_g <= 0.095:
        rating = "A+"
    elif adjusted_g <= 0.186:
        rating = "A"
    elif adjusted_g <= 0.341:
        rating = "B"
    elif adjusted_g <= 0.493:
        rating = "C"
    elif adjusted_g <= 0.656:
        rating = "D"
    elif adjusted_g <= 0.846:
        rating = "E"
    else:
        rating = "F"

    return {
        "co2_first_g": round(first_visit_g, 3),
        "co2_adjusted_g": round(adjusted_g, 3),
        "rating": rating,
    }


def run_eco_lighthouse(lh_bin: str, url: str, chrome_path: Path | None, retries: int = 1) -> dict:
    cmd = [
        lh_bin,
        url,
        "--output=json",
        "--output-path=stdout",
        "--quiet",
        "--only-audits=network-requests,dom-size-insight",
        "--chrome-flags=--headless=new --no-sandbox --disable-gpu --ignore-certificate-errors",
    ]
    if chrome_path:
        cmd.append(f"--chrome-path={chrome_path}")
    last_err = ""
    for attempt in range(retries + 1):
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
        last_err = res.stderr.strip() or f"Lighthouse exit code {res.returncode}"
    raise RuntimeError(last_err)


class _DomCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        self.count += 1

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.count += 1


def _count_html_dom_nodes(serve_root: Path, url_path: str) -> int:
    rel = url_path.lstrip("/")
    if not rel or url_path.endswith("/"):
        cand = serve_root / rel / "index.html"
    else:
        cand = serve_root / f"{rel}.html"
        if not cand.is_file():
            cand = serve_root / rel
    if not cand.is_file():
        return 0
    counter = _DomCounter()
    counter.feed(cand.read_text(encoding="utf-8", errors="ignore"))
    return counter.count


def _extract_dom_nodes(audits: dict, serve_root: Path, url_path: str) -> int:
    for key in ("dom-size-insight", "dom-size"):
        audit = audits.get(key) or {}
        if audit.get("numericValue"):
            return int(round(audit["numericValue"]))
        for item in (audit.get("details") or {}).get("items") or []:
            val = item.get("value")
            if isinstance(val, (int, float)) and val > 0:
                return int(round(val))
            if isinstance(val, dict) and val.get("value"):
                return int(round(val["value"]))
    return _count_html_dom_nodes(serve_root, url_path)


def extract_eco_metrics(lhr: dict, green_host: bool, serve_root: Path, url_path: str) -> dict:
    audits = lhr.get("audits", {})
    dom_nodes = _extract_dom_nodes(audits, serve_root, url_path)
    net_items = audits.get("network-requests", {}).get("details", {}).get("items", [])

    req_count = 0
    total_bytes = 0
    by_type = {"Document": 0, "Stylesheet": 0, "Script": 0, "Image": 0, "Font": 0, "Other": 0}

    for item in net_items:
        status = item.get("statusCode", 0)
        if status and status < 0:
            continue
        req_count += 1
        t_size = int(item.get("transferSize") or 0)
        total_bytes += t_size
        rtype = item.get("resourceType") or "Other"
        if rtype in by_type:
            by_type[rtype] += t_size
        else:
            by_type["Other"] += t_size

    size_kb = round(total_bytes / 1024.0, 1)
    eco = compute_ecoindex(dom_nodes, req_count, size_kb)
    swdm = compute_swdm_v4(total_bytes, green_host=green_host)

    alerts = []
    if dom_nodes > 800:
        alerts.append(f"DOM élevé ({dom_nodes} > 800)")
    if req_count > 30:
        alerts.append(f"Requêtes élevées ({req_count} > 30)")
    if size_kb > 1000:
        alerts.append(f"Poids élevé ({size_kb:.0f} Ko > 1000 Ko)")

    return {
        "dom_nodes": dom_nodes,
        "requests": req_count,
        "transfer_bytes": total_bytes,
        "size_kb": size_kb,
        "by_type_kb": {k: round(v / 1024.0, 1) for k, v in by_type.items()},
        "ecoindex": eco["score"],
        "eco_grade": eco["grade"],
        "eco_co2_g": eco["co2_g"],
        "eco_water_cl": eco["water_cl"],
        "swdm_first_g": swdm["co2_first_g"],
        "swdm_adjusted_g": swdm["co2_adjusted_g"],
        "swdm_rating": swdm["rating"],
        "alerts": alerts,
    }


def export_html_report(results: list[dict], out_path: Path, site_name: str, green_host: bool) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ok_results = [r for r in results if not r.get("error")]
    n_total = len(results)
    n = len(ok_results) or 1
    avg_eco = round(sum(r["ecoindex"] for r in ok_results) / n, 1) if ok_results else 0.0
    avg_swdm = round(sum(r["swdm_adjusted_g"] for r in ok_results) / n, 3) if ok_results else 0.0
    avg_kb = round(sum(r["size_kb"] for r in ok_results) / n, 1) if ok_results else 0.0
    avg_dom = round(sum(r["dom_nodes"] for r in ok_results) / n) if ok_results else 0
    avg_req = round(sum(r["requests"] for r in ok_results) / n, 1) if ok_results else 0.0

    def badge_cls(grade: str) -> str:
        if grade in ("A+", "A", "B"):
            return "ok"
        if grade in ("C", "D"):
            return "warn"
        return "err"

    rows_html = ""
    for r in results:
        if r.get("error"):
            rows_html += (
                "<tr>"
                f"<td><code>{html.escape(r['url'])}</code></td>"
                "<td><span class='badge err'>ERREUR</span></td>"
                "<td>—</td><td>—</td><td>—</td><td>—</td><td>—</td>"
                f"<td class='small'>{html.escape(r['error'])}</td>"
                "</tr>"
            )
            continue
        alerts_txt = ", ".join(r["alerts"]) if r["alerts"] else "—"
        bt = r["by_type_kb"]
        breakdown = f"HTML {bt['Document']} | CSS {bt['Stylesheet']} | JS {bt['Script']} | Img {bt['Image']} | Font {bt['Font']}"
        rows_html += (
            "<tr>"
            f"<td><code>{html.escape(r['url'])}</code></td>"
            f"<td><span class='badge {badge_cls(r['eco_grade'])}'>{r['eco_grade']} ({r['ecoindex']})</span></td>"
            f"<td><span class='badge {badge_cls(r['swdm_rating'])}'>{r['swdm_rating']} ({r['swdm_adjusted_g']} g)</span></td>"
            f"<td>{r['size_kb']} Ko</td>"
            f"<td>{r['dom_nodes']}</td>"
            f"<td>{r['requests']}</td>"
            f"<td class='small'>{html.escape(breakdown)}</td>"
            f"<td class='small'>{html.escape(alerts_txt)}</td>"
            "</tr>"
        )

    host_label = "Hébergeur vert activé (--green-host)" if green_host else "Mix électrique mondial standard (494 gCO2e/kWh)"
    doc = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<title>Rapport Écoconception &amp; Carbone — {html.escape(site_name)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 2rem; background: #0f172a; color: #e2e8f0; }}
  h1 {{ color: #f7bf3e; margin-bottom: .25rem; }}
  .meta {{ color: #94a3b8; margin-bottom: 1.5rem; font-size: .9rem; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 1rem; margin-bottom: 1.75rem; }}
  .kpi {{ background: #1e293b; border: 1px solid #334155; border-radius: .6rem; padding: 1rem; }}
  .kpi-val {{ font-size: 1.5rem; font-weight: 700; color: #8ebaff; }}
  .kpi-lbl {{ font-size: .8rem; color: #94a3b8; margin-top: .25rem; }}
  table {{ width: 100%; border-collapse: collapse; background: #1e293b; border-radius: .6rem; overflow: hidden; }}
  th, td {{ padding: .65rem .75rem; border-bottom: 1px solid #334155; text-align: left; font-size: .9rem; }}
  th {{ background: #0b1329; color: #f7bf3e; }}
  .badge {{ padding: .2rem .5rem; border-radius: .35rem; font-weight: 700; font-size: .82rem; display: inline-block; }}
  .badge.ok {{ background: #14532d; color: #86efac; }}
  .badge.warn {{ background: #713f12; color: #fde047; }}
  .badge.err {{ background: #7f1d1d; color: #fca5a5; }}
  .small {{ font-size: .78rem; color: #cbd5e1; }}
  code {{ color: #93c5fd; }}
</style>
</head>
<body>
  <h1>Audit Écoconception &amp; Empreinte Carbone — {html.escape(site_name)}</h1>
  <div class="meta">Généré le {datetime.now().strftime('%d/%m/%Y à %H:%M')} · {n_total} page(s) · {html.escape(host_label)}</div>
  <div class="kpis">
    <div class="kpi"><div class="kpi-val">{avg_eco} / 100</div><div class="kpi-lbl">EcoIndex moyen</div></div>
    <div class="kpi"><div class="kpi-val">{avg_swdm} gCO2e</div><div class="kpi-lbl">SWDM v4 moyen / visite</div></div>
    <div class="kpi"><div class="kpi-val">{avg_kb} Ko</div><div class="kpi-lbl">Poids transféré moyen</div></div>
    <div class="kpi"><div class="kpi-val">{avg_dom}</div><div class="kpi-lbl">Nœuds DOM moyens</div></div>
    <div class="kpi"><div class="kpi-val">{avg_req}</div><div class="kpi-lbl">Requêtes HTTP moyennes</div></div>
  </div>
  <table>
    <thead>
      <tr>
        <th>URL</th>
        <th>EcoIndex</th>
        <th>Website Carbon (SWDM v4)</th>
        <th>Poids</th>
        <th>DOM</th>
        <th>Requêtes</th>
        <th>Répartition (Ko)</th>
        <th>Alertes</th>
      </tr>
    </thead>
    <tbody>{rows_html}</tbody>
  </table>
</body>
</html>"""
    out_path.write_text(doc, encoding="utf-8")


def audit_target(target: str, lh_bin: str, chrome_path: Path | None, args) -> list[dict]:
    serve_root, url_paths = resolve_site_and_urls(target, args.source)
    if args.limit > 0:
        url_paths = url_paths[: args.limit]

    handler = partial(CleanUrlHandler, directory=str(serve_root))
    server = QuietHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    print(f"\n=== AUDIT ÉCOCONCEPTION & CARBONE : {serve_root.name} ({len(url_paths)} page(s)) ===")
    ordered: list[dict | None] = [None] * len(url_paths)

    def worker(upath: str) -> dict:
        lhr = run_eco_lighthouse(lh_bin, f"http://127.0.0.1:{port}{upath}", chrome_path)
        m = extract_eco_metrics(lhr, green_host=args.green_host, serve_root=serve_root, url_path=upath)
        m["url"] = f"{serve_root.name}{upath}"
        return m

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            fmap = {pool.submit(worker, u): (i, u) for i, u in enumerate(url_paths)}
            for fut in as_completed(fmap):
                idx, upath = fmap[fut]
                try:
                    item = fut.result()
                    ordered[idx] = item
                    print(
                        f"[{idx + 1}/{len(url_paths)}] {upath} -> "
                        f"EcoIndex: {item['eco_grade']} ({item['ecoindex']}) | "
                        f"SWDM v4: {item['swdm_rating']} ({item['swdm_adjusted_g']} gCO2e) | "
                        f"{item['size_kb']} Ko, {item['dom_nodes']} DOM, {item['requests']} req"
                    )
                except Exception as exc:
                    ordered[idx] = {"url": f"{serve_root.name}{upath}", "error": str(exc)}
                    print(f"[{idx + 1}/{len(url_paths)}] {upath} -> [ERREUR] {exc}")
    finally:
        server.shutdown()
        server.server_close()

    return [r for r in ordered if r is not None]


def main() -> int:
    date_prefix = datetime.now().strftime("%y%m%d")
    default_html = f"reports/{date_prefix}-report-eco.html"

    parser = argparse.ArgumentParser(description="Audit Écoconception (EcoIndex) & Carbone (Website Carbon SWDM v4)")
    parser.add_argument(
        "targets",
        nargs="*",
        help="Site(s), page(s) HTML ou URL(s) à auditer (défaut : dossier courant .)",
    )
    parser.add_argument("--sitemap", default="", help="Chemin optionnel vers un sitemap XML")
    parser.add_argument("--workers", type=int, default=3, help="Pages auditées en parallèle (défaut: 3)")
    parser.add_argument("--limit", type=int, default=0, help="Limiter aux N premières pages par site (0 = toutes)")
    parser.add_argument("--source", action="store_true", help="Auditer le dossier source au lieu de dist/")
    parser.add_argument("--green-host", action="store_true", help="Activer le facteur hébergeur vert dans SWDM v4")
    parser.add_argument("--html-out", default=default_html, help=f"Chemin rapport HTML (défaut: {default_html})")
    parser.add_argument("--no-html", action="store_true", help="Ne pas générer de rapport HTML")
    args = parser.parse_args()

    lh_bin = find_lighthouse()
    if not lh_bin:
        print("[ERREUR] Lighthouse introuvable dans le PATH.")
        return 1

    chrome_path = find_chrome()
    targets = args.targets if args.targets else ["."]
    all_results: list[dict] = []
    for target in targets:
        all_results.extend(audit_target(target, lh_bin, chrome_path, args))

    if all_results and not args.no_html:
        out_path = Path(args.html_out)
        if not out_path.is_absolute():
            out_path = ROOT_DIR / out_path
        label = ", ".join(targets)
        export_html_report(all_results, out_path, label, args.green_host)
        print(f"Rapport HTML généré : {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

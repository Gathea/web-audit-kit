#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Validation officielle W3C Nu (HTML & CSS en local via vnu.bat, ou --online),
AMP (amphtml-validator) et syntaxe JavaScript (Node.js).

Exemples :
  python check-w3c.py
  python check-w3c.py ./my-site
  python check-w3c.py ./my-site/index.html
  python check-w3c.py ./my-site/styles/main.css
  python check-w3c.py ./my-site --errors-only
"""

import argparse
import html
import io
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = Path.cwd()
W3C_ENDPOINT = "https://validator.w3.org/nu/?out=json"
VNU_ZIP_URL = "https://github.com/validator/validator/releases/latest/download/vnu.windows.zip"
LOCAL_VNU_DIR = SCRIPT_DIR / ".tools" / "vnu"
LOCAL_VNU_BIN = LOCAL_VNU_DIR / "vnu-runtime-image" / "bin" / ("vnu.bat" if sys.platform == "win32" else "vnu")
USER_AGENT = "Web-Audit-Kit-W3C/1.0"
NODE_BIN = shutil.which("node")
AMP_BIN = shutil.which("amphtml-validator")
NPX_BIN = shutil.which("npx.cmd") or shutil.which("npx")
GOOGLE_VERIFY_RE = re.compile(r"^google[0-9a-f]+\.html$", re.IGNORECASE)
AMP_LINE_RE = re.compile(r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+):\s*(?P<msg>.+)$")


def rel_path_str(file_path: Path) -> str:
    resolved = file_path.resolve()
    if resolved.is_relative_to(ROOT_DIR):
        return resolved.relative_to(ROOT_DIR).as_posix()
    return str(file_path)


def is_amp_file(file_path: Path) -> bool:
    return file_path.suffix.lower() in (".html", ".htm") and "amp" in file_path.parts


def find_local_vnu() -> str | None:
    if LOCAL_VNU_BIN.is_file():
        return str(LOCAL_VNU_BIN)
    return shutil.which("vnu")


def ensure_local_vnu() -> str | None:
    """Retourne le chemin vers vnu local, ou le télécharge dans .tools/vnu si absent."""
    vnu_bin = find_local_vnu()
    if vnu_bin:
        return vnu_bin
    vnu_url = VNU_ZIP_URL
    if sys.platform == "darwin":
        vnu_url = "https://github.com/validator/validator/releases/latest/download/vnu.osx.zip"
    elif sys.platform.startswith("linux"):
        vnu_url = "https://github.com/validator/validator/releases/latest/download/vnu.linux.zip"
    print("Téléchargement unique du validateur W3C Nu local (.tools/vnu)...")
    try:
        LOCAL_VNU_DIR.mkdir(parents=True, exist_ok=True)
        data = urllib.request.urlopen(vnu_url, timeout=120).read()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            zf.extractall(LOCAL_VNU_DIR)
        return find_local_vnu()
    except Exception as exc:
        print(f"[AVERTISSEMENT] Impossible de télécharger vnu local ({exc}), bascule sur l'API en ligne.")
        return None


def file_url_to_path(url: str) -> Path | None:
    if not url.startswith("file:"):
        return None
    parsed = urllib.parse.urlparse(url)
    path_str = urllib.parse.unquote(parsed.path)
    if sys.platform == "win32" and re.match(r"^/[A-Za-z]:", path_str):
        path_str = path_str[1:]
    try:
        return Path(path_str).resolve()
    except Exception:
        return None


def validate_w3c_local_batch(file_paths: list[Path], vnu_bin: str, errors_only: bool = False) -> dict[Path, dict]:
    """Valide une liste de fichiers HTML/CSS localement via vnu.bat --format json."""
    results: dict[Path, dict] = {}
    if not file_paths:
        return results

    by_resolved: dict[Path, Path] = {}
    for p in file_paths:
        ext = p.suffix.lower()
        kind = "HTML" if ext in (".html", ".htm") else "CSS"
        results[p] = {"rel": rel_path_str(p), "kind": kind, "errors": 0, "warnings": 0, "messages": []}
        by_resolved[p.resolve()] = p

    chunk_size = 40
    for i in range(0, len(file_paths), chunk_size):
        chunk = file_paths[i : i + chunk_size]
        proc = subprocess.run(
            [vnu_bin, "--format", "json", "--also-check-css", *(str(p) for p in chunk)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        raw_json = (proc.stderr or proc.stdout or "").strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            for p in chunk:
                res = results[p]
                res["errors"] += 1
                res["messages"].append({"level": "error", "line": "?", "text": f"Sortie vnu invalide : {exc}"})
            continue

        for msg in payload.get("messages", []):
            target_resolved = file_url_to_path(msg.get("url", ""))
            target = by_resolved.get(target_resolved) if target_resolved else None
            if not target:
                continue

            res = results[target]
            mtype = msg.get("type", "info")
            sub = msg.get("subType", "")
            line = msg.get("lastLine", "?")
            text = msg.get("message", "").strip()

            # @view-transition et CSS Containment Level 3 (@container / container-type / container-name) sont valides mais non encore reconnus par le parseur CSS de vnu
            if ("Unrecognized at-rule" in text and ("@view-transition" in text or "@container" in text)) or (
                "doesn't exist" in text and ("container-type" in text or "container-name" in text)
            ):
                continue

            if mtype == "error":
                res["errors"] += 1
                res["messages"].append({"level": "error", "line": line, "text": text})
                print(f"[ERREUR] {res['rel']}:{line} -> {text}")
            elif not errors_only and (mtype == "info" and sub == "warning" or mtype == "warning"):
                res["warnings"] += 1
                res["messages"].append({"level": "warning", "line": line, "text": text})
                print(f"[AVERTISSEMENT] {res['rel']}:{line} -> {text}")

    for p in file_paths:
        res = results[p]
        if res["errors"] == 0 and res["warnings"] == 0:
            print(f"[OK] {res['rel']}")
    return results


def validate_w3c_file_online(file_path: Path, errors_only: bool = False) -> dict:
    """Envoie un fichier HTML ou CSS à l'API W3C Nu en ligne."""
    ext = file_path.suffix.lower()
    kind = "HTML" if ext in (".html", ".htm") else "CSS"
    content_type = "text/html; charset=utf-8" if kind == "HTML" else "text/css; charset=utf-8"
    rel = rel_path_str(file_path)

    data = file_path.read_bytes()
    payload = None
    last_err = None

    for attempt in range(3):
        req = urllib.request.Request(
            W3C_ENDPOINT,
            data=data,
            method="POST",
            headers={
                "Content-Type": content_type,
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code} : {exc.reason}"
            if exc.code == 429 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            break
        except Exception as exc:
            last_err = f"Erreur réseau : {exc}"
            break

    if payload is None:
        print(f"[ERREUR] {rel} -> {last_err}")
        return {
            "rel": rel,
            "kind": kind,
            "errors": 1,
            "warnings": 0,
            "messages": [{"level": "error", "line": "?", "text": str(last_err)}],
        }

    err_count = 0
    warn_count = 0
    messages: list[dict] = []

    for msg in payload.get("messages", []):
        mtype = msg.get("type", "info")
        sub = msg.get("subType", "")
        line = msg.get("lastLine", "?")
        text = msg.get("message", "").strip()

        if mtype == "error":
            err_count += 1
            messages.append({"level": "error", "line": line, "text": text})
            print(f"[ERREUR] {rel}:{line} -> {text}")
        elif not errors_only and (mtype == "info" and sub == "warning" or mtype == "warning"):
            warn_count += 1
            messages.append({"level": "warning", "line": line, "text": text})
            print(f"[AVERTISSEMENT] {rel}:{line} -> {text}")

    if err_count == 0 and warn_count == 0:
        print(f"[OK] {rel}")

    return {
        "rel": rel,
        "kind": kind,
        "errors": err_count,
        "warnings": warn_count,
        "messages": messages,
    }


def validate_amp_batch(file_paths: list[Path]) -> dict[Path, dict]:
    """Valide une liste de fichiers AMP en une seule passe via amphtml-validator."""
    results: dict[Path, dict] = {}
    if not file_paths:
        return results

    cmd_prefix = [AMP_BIN] if AMP_BIN else ([NPX_BIN, "--yes", "amphtml-validator"] if NPX_BIN else None)
    if not cmd_prefix:
        for fpath in file_paths:
            rel = rel_path_str(fpath)
            msg = "amphtml-validator / npx introuvable pour valider les pages AMP."
            print(f"[ERREUR] {rel} -> {msg}")
            results[fpath] = {
                "rel": rel,
                "kind": "AMP",
                "errors": 1,
                "warnings": 0,
                "messages": [{"level": "error", "line": "?", "text": msg}],
            }
        return results

    by_rel = {rel_path_str(p): p for p in file_paths}
    by_abs = {str(p.resolve()): p for p in file_paths}
    for p in file_paths:
        results[p] = {"rel": rel_path_str(p), "kind": "AMP", "errors": 0, "warnings": 0, "messages": []}

    chunk_size = 25
    for i in range(0, len(file_paths), chunk_size):
        chunk = file_paths[i : i + chunk_size]
        proc = subprocess.run(
            cmd_prefix + [str(p) for p in chunk],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
        for raw_line in combined.splitlines():
            line_str = raw_line.strip()
            if not line_str:
                continue
            m = AMP_LINE_RE.match(line_str)
            if not m:
                continue
            raw_file = m.group("file").replace("\\", "/")
            target = by_rel.get(raw_file) or by_abs.get(str(Path(m.group("file")).resolve()))
            if not target:
                for rel_k, p_obj in by_rel.items():
                    if raw_file.endswith(rel_k):
                        target = p_obj
                        break
            if target:
                res = results[target]
                res["errors"] += 1
                res["messages"].append({"level": "error", "line": m.group("line"), "text": m.group("msg").strip()})
                print(f"[ERREUR AMP] {res['rel']}:{m.group('line')} -> {m.group('msg').strip()}")

    for p in file_paths:
        res = results[p]
        if res["errors"] == 0:
            print(f"[OK AMP] {res['rel']}")
    return results


def validate_js_file(file_path: Path) -> dict:
    """Vérifie la syntaxe d'un fichier JavaScript via `node --check`."""
    rel = rel_path_str(file_path)
    if not NODE_BIN:
        msg = "Node.js introuvable dans PATH pour vérifier la syntaxe JS."
        print(f"[ERREUR] {rel} -> {msg}")
        return {
            "rel": rel,
            "kind": "JS",
            "errors": 1,
            "warnings": 0,
            "messages": [{"level": "error", "line": "?", "text": msg}],
        }

    proc = subprocess.run(
        [NODE_BIN, "--check", str(file_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode == 0:
        print(f"[OK] {rel}")
        return {"rel": rel, "kind": "JS", "errors": 0, "warnings": 0, "messages": []}

    err_text = (proc.stderr or proc.stdout or "Erreur de syntaxe JavaScript").strip()
    print(f"[ERREUR] {rel} -> {err_text}")
    return {
        "rel": rel,
        "kind": "JS",
        "errors": 1,
        "warnings": 0,
        "messages": [{"level": "error", "line": "?", "text": err_text}],
    }


def collect_targets(paths: list[str], skip_amp: bool = False) -> list[tuple[str, Path]]:
    """Collecte les fichiers .html/.css/.js groupés par cible/site."""
    if not paths:
        paths = ["."]

    targets: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw)
        if not p.is_absolute():
            p = ROOT_DIR / p
        label = raw.rstrip("/\\") or p.name
        if p.is_file():
            if p.suffix.lower() in (".html", ".htm", ".css", ".js") and p not in seen:
                if skip_amp and is_amp_file(p):
                    continue
                seen.add(p)
                targets.append((label, p))
        elif p.is_dir():
            for pattern in ("*.html", "*.htm", "*.css", "*.js"):
                for fpath in sorted(p.rglob(pattern)):
                    if any(part in {".git", "node_modules", ".tools", "reports", "__pycache__"} for part in fpath.parts):
                        continue
                    if fpath in seen:
                        continue
                    if GOOGLE_VERIFY_RE.match(fpath.name):
                        continue
                    if skip_amp and is_amp_file(fpath):
                        continue
                    seen.add(fpath)
                    targets.append((label, fpath))
        else:
            print(f"[IGNORÉ] Chemin introuvable : {raw}")
    return targets


def compute_site_stats(results: list[dict]) -> list[dict]:
    """Agrège les statistiques HTML, AMP, CSS et JS par site/cible."""
    by_site: dict[str, dict[str, dict[str, int]]] = {}
    order: list[str] = []
    kinds = ("HTML", "AMP", "CSS", "JS")

    for r in results:
        site = r["site"]
        if site not in by_site:
            order.append(site)
            by_site[site] = {k: {"total": 0, "ok": 0, "errors": 0, "warnings": 0} for k in kinds}
        bucket = by_site[site][r["kind"]]
        bucket["total"] += 1
        if r["errors"] == 0:
            bucket["ok"] += 1
        bucket["errors"] += r["errors"]
        bucket["warnings"] += r["warnings"]

    summary: list[dict] = []
    for site in order:
        row = {"site": site}
        for kind in kinds:
            b = by_site[site][kind]
            pct = round((b["ok"] / b["total"]) * 100) if b["total"] else None
            row[kind] = {**b, "pct": pct}
        summary.append(row)
    return summary


def format_badge(bucket: dict) -> str:
    if bucket["total"] == 0:
        return "N/A"
    pct = bucket["pct"]
    icon = "🟢" if pct == 100 and bucket["errors"] == 0 else "🔴"
    return f"{pct} % ({bucket['ok']}/{bucket['total']}) {icon}"


def print_summary_table(summary: list[dict]) -> None:
    """Affiche le tableau récapitulatif final avec indicateurs vert/rouge."""
    headers = ["Site / Cible", "HTML (W3C)", "AMP", "CSS (W3C)", "JS (Node)"]
    rows = [
        [
            s["site"],
            format_badge(s["HTML"]),
            format_badge(s["AMP"]),
            format_badge(s["CSS"]),
            format_badge(s["JS"]),
        ]
        for s in summary
    ]
    widths = [max(len(h), *(len(row[i]) for row in rows)) for i, h in enumerate(headers)]
    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    fmt = lambda row: "| " + " | ".join(row[i].ljust(widths[i]) for i in range(len(headers))) + " |"

    print("\n=== TABLEAU RÉCAPITULATIF W3C, AMP & JS ===")
    print(sep)
    print(fmt(headers))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


def export_html_report(results: list[dict], summary: list[dict], out_path: Path) -> None:
    """Génère un rapport HTML autonome reprenant la charte visuelle des rapports du projet."""
    now = datetime.now()
    generated_at = now.strftime("%d/%m/%Y %H:%M")
    total_files = len(results)
    total_ok = sum(1 for r in results if r["errors"] == 0)
    total_err = sum(r["errors"] for r in results)
    total_warn = sum(r["warnings"] for r in results)

    summary_rows_html = []
    for s in summary:
        cells = []
        all_green = True
        for kind in ("HTML", "AMP", "CSS", "JS"):
            b = s[kind]
            if b["total"] == 0:
                cells.append(f'<td class="na" data-label="{kind}">N/A</td>')
            else:
                is_ok = b["pct"] == 100 and b["errors"] == 0
                if not is_ok:
                    all_green = False
                cls = "ok" if is_ok else "ko"
                dot = "dot-ok" if is_ok else "dot-ko"
                cells.append(
                    f'<td class="{cls}" data-label="{kind}">'
                    f'<span class="dot {dot}"></span>{b["pct"]} % ({b["ok"]}/{b["total"]})</td>'
                )
        row_cls = "row-ok" if all_green else "row-ko"
        summary_rows_html.append(
            f'<tr class="{row_cls}">'
            f'<td class="col-site" data-label="Site / Cible">{html.escape(s["site"])}</td>'
            f'{"".join(cells)}'
            f"</tr>"
        )

    detail_rows_html = []
    for r in results:
        is_ok = r["errors"] == 0
        status_cls = "ok" if is_ok else "ko"
        status_dot = "dot-ok" if is_ok else "dot-ko"
        status_txt = "100 % Conforme" if is_ok else f"{r['errors']} erreur(s)"
        msgs = r.get("messages") or []
        if msgs:
            items = "".join(
                f'<li class="msg-{m["level"]}">'
                f'<strong>L.{html.escape(str(m["line"]))}</strong> — {html.escape(m["text"])}'
                f"</li>"
                for m in msgs
            )
            details_html = f'<ul class="motifs-list">{items}</ul>'
        else:
            details_html = '<span class="ok-dash">—</span>'

        detail_rows_html.append(
            f'<tr data-kind="{r["kind"]}" data-ok="{1 if is_ok else 0}" data-file="{html.escape(r["rel"].lower())}">'
            f'<td class="col-url">{html.escape(r["rel"])}</td>'
            f'<td class="col-type"><span class="type-pill type-{r["kind"].lower()}">{r["kind"]}</span></td>'
            f'<td class="{status_cls}"><span class="dot {status_dot}"></span>{status_txt}</td>'
            f'<td class="{status_cls}">{r["errors"]}</td>'
            f'<td>{r["warnings"]}</td>'
            f'<td class="col-motifs">{details_html}</td>'
            f"</tr>"
        )

    doc = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Audit W3C (HTML / CSS), AMP &amp; JavaScript — Web Audit Kit</title>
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
  body {{ margin:0; font-family:Roboto,system-ui,-apple-system,Segoe UI,sans-serif; background:var(--background-color); color:var(--font-color); min-height:100vh; display:flex; flex-direction:column; }}
  header.topbar {{ background:var(--principal-color); padding:1.1rem 2rem; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:1rem; border-bottom:2px solid rgba(142,186,255,0.25); }}
  header.topbar h1 {{ margin:0; font-size:1.35rem; color:var(--primary-color); }}
  header.topbar .meta {{ font-size:0.9rem; color:var(--secondary-color); }}
  main {{ width:min(1280px, 94vw); margin:2rem auto; flex:1; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(190px, 1fr)); gap:1rem; margin-bottom:2rem; }}
  .kpi-card {{ background:var(--background-color-second); border:1px solid rgba(142,186,255,0.22); border-radius:0.6rem; padding:1rem 1.2rem; }}
  .kpi-label {{ font-size:0.82rem; text-transform:uppercase; letter-spacing:0.05em; color:var(--secondary-color); }}
  .kpi-value {{ font-size:1.8rem; font-weight:700; margin-top:0.3rem; color:#fff; }}
  .kpi-value.ok {{ color:var(--ok-txt); }}
  .kpi-value.ko {{ color:var(--ko-txt); }}
  section.card {{ background:var(--background-color-second); border:1px solid rgba(142,186,255,0.22); border-radius:0.75rem; padding:1.4rem; margin-bottom:2rem; overflow-x:auto; }}
  section.card h2 {{ margin:0 0 1rem 0; font-size:1.15rem; color:var(--primary-color); }}
  table {{ width:100%; border-collapse:collapse; font-size:0.93rem; }}
  th, td {{ padding:0.7rem 0.8rem; border-bottom:1px solid rgba(142,186,255,0.14); text-align:left; vertical-align:top; }}
  th {{ color:var(--secondary-color); font-weight:700; background:rgba(0,0,0,0.2); }}
  td.ok {{ color:var(--ok-txt); font-weight:600; }}
  td.ko {{ color:var(--ko-txt); font-weight:600; }}
  td.na {{ color:#94a3b8; }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:0.45rem; vertical-align:middle; }}
  .dot-ok {{ background:#22c55e; box-shadow:0 0 8px rgba(34,197,94,0.6); }}
  .dot-ko {{ background:#ef4444; box-shadow:0 0 8px rgba(239,68,68,0.6); }}
  .filters {{ display:flex; flex-wrap:wrap; gap:0.6rem; margin-bottom:1rem; align-items:center; }}
  .filters button {{ background:#20325f; color:var(--font-color); border:1px solid rgba(142,186,255,0.35); border-radius:0.4rem; padding:0.45rem 0.85rem; cursor:pointer; font-weight:600; }}
  .filters button.active, .filters button:hover {{ background:var(--primary-color); color:#000102; border-color:var(--primary-color); }}
  .filters input {{ margin-left:auto; padding:0.45rem 0.8rem; border-radius:0.4rem; border:1px solid rgba(142,186,255,0.35); background:#0b1320; color:#fff; min-width:220px; }}
  .type-pill {{ display:inline-block; padding:0.15rem 0.5rem; border-radius:0.3rem; font-size:0.78rem; font-weight:700; }}
  .type-html {{ background:rgba(247,191,62,0.18); color:var(--primary-color); }}
  .type-amp {{ background:rgba(192,132,252,0.18); color:#d8b4fe; }}
  .type-css {{ background:rgba(142,186,255,0.18); color:var(--secondary-color); }}
  .type-js {{ background:rgba(134,239,172,0.18); color:var(--ok-txt); }}
  .motifs-list {{ margin:0; padding-left:1.1rem; }}
  .motifs-list li {{ margin-bottom:0.25rem; }}
  .msg-error {{ color:var(--ko-txt); }}
  .msg-warning {{ color:#fde68a; }}
  footer {{ text-align:center; padding:1rem; font-size:0.85rem; color:#94a3b8; background:var(--principal-color); }}
</style>
</head>
<body>
  <header class="topbar">
    <h1>Audit W3C (HTML / CSS), AMP &amp; JavaScript</h1>
    <div class="meta">Généré le {html.escape(generated_at)}</div>
  </header>
  <main>
    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label">Fichiers audités</div><div class="kpi-value">{total_files}</div></div>
      <div class="kpi-card"><div class="kpi-label">Conformes (0 erreur)</div><div class="kpi-value ok">{total_ok} / {total_files}</div></div>
      <div class="kpi-card"><div class="kpi-label">Erreurs totales</div><div class="kpi-value {'ok' if total_err == 0 else 'ko'}">{total_err}</div></div>
      <div class="kpi-card"><div class="kpi-label">Avertissements</div><div class="kpi-value">{total_warn}</div></div>
    </div>

    <section class="card">
      <h2>Tableau récapitulatif par site / cible</h2>
      <table>
        <thead>
          <tr><th>Site / Cible</th><th>HTML (W3C)</th><th>AMP</th><th>CSS (W3C)</th><th>JS (Node)</th></tr>
        </thead>
        <tbody>
          {''.join(summary_rows_html)}
        </tbody>
      </table>
    </section>

    <section class="card">
      <h2>Détail par fichier</h2>
      <div class="filters">
        <button type="button" class="active" data-filter="all">Tous</button>
        <button type="button" data-filter="ko">Erreurs uniquement</button>
        <button type="button" data-filter="HTML">HTML</button>
        <button type="button" data-filter="AMP">AMP</button>
        <button type="button" data-filter="CSS">CSS</button>
        <button type="button" data-filter="JS">JS</button>
        <input type="search" id="searchInput" placeholder="Filtrer par nom de fichier...">
      </div>
      <table>
        <thead>
          <tr><th>Fichier</th><th>Type</th><th>Statut</th><th>Erreurs</th><th>Avertissements</th><th>Détails</th></tr>
        </thead>
        <tbody id="detailBody">
          {''.join(detail_rows_html)}
        </tbody>
      </table>
    </section>
  </main>
  <footer>Thierry P. Gaillard — Rapport d'audit W3C, AMP &amp; JavaScript</footer>
  <script>
    (function () {{
      var currentFilter = "all";
      var buttons = document.querySelectorAll(".filters button[data-filter]");
      var search = document.getElementById("searchInput");
      var rows = document.querySelectorAll("#detailBody tr");
      function applyFilters() {{
        var q = (search.value || "").trim().toLowerCase();
        rows.forEach(function (tr) {{
          var kind = tr.getAttribute("data-kind");
          var ok = tr.getAttribute("data-ok");
          var file = tr.getAttribute("data-file") || "";
          var matchFilter = currentFilter === "all"
            || (currentFilter === "ko" && ok === "0")
            || (currentFilter === kind);
          var matchQuery = !q || file.indexOf(q) !== -1;
          tr.style.display = (matchFilter && matchQuery) ? "" : "none";
        }});
      }}
      buttons.forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          buttons.forEach(function (b) {{ b.classList.remove("active"); }});
          btn.classList.add("active");
          currentFilter = btn.getAttribute("data-filter");
          applyFilters();
        }});
      }});
      search.addEventListener("input", applyFilters);
    }})();
  </script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")


def main() -> int:
    default_html_out = f"reports/{datetime.now().strftime('%y%m%d')}-report-w3c.html"
    parser = argparse.ArgumentParser(description="Validateur officiel W3C Nu (local/en ligne), AMP et syntaxe JS")
    parser.add_argument("paths", nargs="*", help="Fichier(s) ou dossier(s) à vérifier")
    parser.add_argument("--errors-only", action="store_true", help="N'afficher que les erreurs")
    parser.add_argument("--online", action="store_true", help="Forcer l'API W3C en ligne au lieu du validateur local")
    parser.add_argument("--delay", type=float, default=1.0, help="Pause en secondes entre requêtes W3C en mode --online (défaut: 1.0)")
    parser.add_argument("--skip-amp", action="store_true", help="Ignorer les fichiers AMP (dossier amp/)")
    parser.add_argument("--html-out", default=default_html_out, help=f"Chemin du rapport HTML (défaut: {default_html_out})")
    parser.add_argument("--no-html", action="store_true", help="Ne pas générer de rapport HTML")
    args = parser.parse_args()

    targets = collect_targets(args.paths, skip_amp=args.skip_amp)
    if not targets:
        print("Aucun fichier HTML, AMP, CSS ou JS trouvé.")
        return 1

    amp_paths = [p for _, p in targets if is_amp_file(p)]
    amp_results = validate_amp_batch(amp_paths)

    w3c_paths = [p for _, p in targets if p.suffix.lower() in (".html", ".htm", ".css") and not is_amp_file(p)]
    vnu_bin = None if args.online else ensure_local_vnu()
    w3c_local_results = validate_w3c_local_batch(w3c_paths, vnu_bin, errors_only=args.errors_only) if (vnu_bin and w3c_paths) else {}

    results: list[dict] = []
    w3c_online_seen = 0

    for site_label, fpath in targets:
        ext = fpath.suffix.lower()
        if ext == ".js":
            res = validate_js_file(fpath)
        elif is_amp_file(fpath):
            res = dict(amp_results[fpath])
        elif vnu_bin:
            res = dict(w3c_local_results[fpath])
        else:
            res = validate_w3c_file_online(fpath, errors_only=args.errors_only)
            w3c_online_seen += 1
            if w3c_online_seen < len(w3c_paths) and args.delay > 0:
                time.sleep(args.delay)
        res["site"] = site_label
        results.append(res)

    summary = compute_site_stats(results)
    print_summary_table(summary)

    total_err = sum(r["errors"] for r in results)
    total_warn = sum(r["warnings"] for r in results)
    print(f"\nRésumé W3C, AMP & JS ({len(results)} fichier(s)) : {total_err} erreur(s), {total_warn} avertissement(s).")

    if not args.no_html:
        out_path = Path(args.html_out)
        if not out_path.is_absolute():
            out_path = ROOT_DIR / out_path
        export_html_report(results, summary, out_path)
        print(f"Rapport HTML généré : {out_path}")

    return 1 if total_err else 0


if __name__ == "__main__":
    sys.exit(main())

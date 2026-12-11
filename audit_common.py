#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Utilitaires partagés multi-OS pour Web Audit Kit :
- Détection Chrome/Chromium et Lighthouse (Windows, macOS, Linux)
- Serveur HTTP statique local avec réécriture d'URLs propres (.html / index.html)
- Résolution générique de cibles : URL live, fichier HTML, dossier avec sitemap.xml/mapsite.xml ou scan récursif
"""

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import sys
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

IGNORED_DIRS = {".git", "node_modules", ".tools", "reports", "__pycache__"}


class QuietHTTPServer(ThreadingHTTPServer):
    """Serveur HTTP silencieux sur les coupures de connexion client."""

    def handle_error(self, request, client_address) -> None:
        pass


class CleanUrlHandler(SimpleHTTPRequestHandler):
    """Sert les fichiers statiques en reproduisant la réécriture sans extension .html."""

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
        pass


def is_url(target: str) -> bool:
    return target.startswith("http://") or target.startswith("https://")


def find_chrome() -> Path | None:
    """Détecte Chrome/Chromium sur Windows, macOS ou Linux."""
    env_chrome = os.environ.get("CHROME_PATH")
    if env_chrome and Path(env_chrome).is_file():
        return Path(env_chrome)

    for cmd in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(cmd)
        if found:
            return Path(found)

    candidates: list[Path] = []
    if sys.platform.startswith("win"):
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates.extend([
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ])
    elif sys.platform == "darwin":
        candidates.extend([
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ])
    else:
        candidates.extend([
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path("/snap/bin/chromium"),
        ])

    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def find_lighthouse() -> str | None:
    """Détecte l'exécutable Lighthouse multi-OS."""
    for name in ("lighthouse.cmd", "lighthouse"):
        lh = shutil.which(name)
        if lh and not lh.lower().endswith(".ps1"):
            return lh
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "")
        cand = Path(appdata) / "npm" / "lighthouse.cmd"
        if cand.is_file():
            return str(cand)
    return shutil.which("lighthouse")


def scan_html_urls(site_dir: Path) -> list[str]:
    """Découvre récursivement les pages HTML d'un dossier statique sous forme d'URLs propres."""
    urls: list[str] = []
    for fpath in sorted(site_dir.rglob("*.html")):
        if any(part in IGNORED_DIRS for part in fpath.relative_to(site_dir).parts):
            continue
        rel = fpath.relative_to(site_dir).as_posix()
        if rel == "index.html":
            urls.append("/")
        elif rel.endswith("/index.html"):
            urls.append("/" + rel[:-10])
        else:
            urls.append("/" + rel[:-5])
    return urls


def find_sitemap(site_dir: Path, sitemap_arg: str = "") -> Path | None:
    if sitemap_arg:
        p = Path(sitemap_arg)
        return p if p.is_absolute() else (site_dir / p)
    for name in ("sitemap.xml", "mapsite.xml"):
        cand = site_dir / name
        if cand.is_file():
            return cand
    return None


def parse_sitemap_urls(sitemap_path: Path, domain: str = "") -> list[str]:
    """Extrait les chemins URL d'un fichier sitemap XML standard."""
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    tree = ET.parse(sitemap_path)
    urls: list[str] = []
    seen: set[str] = set()
    for loc_el in tree.getroot().findall(".//sm:url/sm:loc", ns):
        if not loc_el.text:
            continue
        raw = loc_el.text.strip()
        parsed = urlparse(raw)
        if domain and parsed.netloc and parsed.netloc != urlparse(domain).netloc:
            continue
        path_u = parsed.path or "/"
        if path_u not in seen:
            seen.add(path_u)
            urls.append(path_u)
    return urls


def resolve_target(
    target: str,
    sitemap_arg: str = "",
    domain: str = "",
) -> tuple[Path | None, list[str], str, str | None]:
    """
    Résout une cible (URL, fichier HTML ou dossier) vers :
      (serve_root | None, urls, label, live_base_url | None)
    """
    if is_url(target):
        parsed = urlparse(target)
        base_url = f"{parsed.scheme}://{parsed.netloc}"
        return None, [target], parsed.netloc or "live-site", base_url

    p = Path(target).resolve()
    if p.is_file():
        serve_root = p.parent
        url_path = "/" if p.name == "index.html" else f"/{p.stem}"
        return serve_root, [url_path], serve_root.name, None

    if not p.is_dir():
        raise FileNotFoundError(f"Cible introuvable : {target}")

    sm = find_sitemap(p, sitemap_arg)
    if sm and sm.is_file():
        urls = parse_sitemap_urls(sm, domain=domain)
        if urls:
            return p, urls, p.name, None

    urls = scan_html_urls(p)
    if not urls:
        raise FileNotFoundError(f"Aucune page HTML trouvée dans {p}")
    return p, urls, p.name, None


def default_report_path(filename: str) -> Path:
    return Path.cwd() / "reports" / filename

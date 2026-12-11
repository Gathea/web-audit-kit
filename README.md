# Web Audit Kit

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)
![Zero Python Dependencies](https://img.shields.io/badge/Python%20deps-0%20(stdlib%20only)-green.svg)

A **zero-dependency Python** toolkit (standard library only) to audit any website across **6 technical pillars**:

1. **W3C / AMP / JS Validation** (`check-w3c.py`)
2. **Performance, Accessibility, Best Practices & SEO** (`check-lighthouse.py`)
3. **Eco-Design & Carbon Footprint** (`check-eco.py`)
4. **Static & Live Security** (`check-security.py`)
5. **Inter-Page SEO & Google Search Central Rules** (`check-seo.py`)
6. **Accessibility (RGAA 4.1.2 + WCAG 2.2 AA)** (`check-a11y.py`)

Every script prints a clean CLI summary, exits with `0` (pass) or `1` (errors found — ready for CI/CD), and generates a **self-contained, filterable HTML report** in `reports/`.

> Version française disponible : [README.fr.md](README.fr.md)

---

## Table of Contents

- [Requirements & Installation](#requirements--installation)
- [How Targets Work (Static Folder, Single File, or Live URL)](#how-targets-work)
- [Tool-by-Tool Reference](#tool-by-tool-reference)
  - [1. `check-w3c.py` — W3C Nu (HTML/CSS), AMP & JS](#1-check-w3cpy--w3c-nu-htmlcss-amp--js)
  - [2. `check-lighthouse.py` — Google Lighthouse Audit](#2-check-lighthousepy--google-lighthouse-audit)
  - [3. `check-eco.py` — EcoIndex & Website Carbon (SWDM v4)](#3-check-ecopy--ecoindex--website-carbon-swdm-v4)
  - [4. `check-security.py` — Static & Live Security Audit](#4-check-securitypy--static--live-security-audit)
  - [5. `check-seo.py` — Inter-Page SEO (Google Search Central)](#5-check-seopy--inter-page-seo-google-search-central)
  - [6. `check-a11y.py` — Accessibility (RGAA 4.1.2 + WCAG 2.2)](#6-check-a11ypy--accessibility-rgaa-412--wcag-22)
- [CI/CD Integration (GitHub Actions)](#cicd-integration-github-actions)
- [HTML Reports](#html-reports)
- [License](#license)

---

## Requirements & Installation

### 1. Core (required for all tools)
- **Python 3.10+** — zero `pip install` needed (100% standard library).

### 2. Optional external binaries (depending on the tools you run)
| Tool | External requirement | Install |
| :--- | :--- | :--- |
| `check-lighthouse.py`, `check-eco.py`, `check-a11y.py --browser` | **Google Chrome / Chromium** + **Lighthouse CLI** | `npm install -g lighthouse` |
| `check-w3c.py` (local mode) | **Java** or auto-downloaded `vnu` binary (`.tools/vnu/`) | Automatic on first run (or `--online`) |
| `check-w3c.py` (JS syntax) | **Node.js** | [nodejs.org](https://nodejs.org/) |
| `check-w3c.py` (AMP pages) | **amphtml-validator** | `npm install -g amphtml-validator` |
| `check-security.py` (PHP files) | **PHP CLI** (`php -l`) | Optional, only if auditing `.php` files |

### Clone
```bash
git clone https://github.com/Gathea/web-audit-kit.git
cd web-audit-kit
```

---

## How Targets Work

Most scripts accept **any** of the following as `target`:
- **A static site folder** (e.g., `./dist` or `./public`):
  - If `sitemap.xml` or `mapsite.xml` is present (or passed via `--sitemap`), URLs are read from it.
  - Otherwise, `.html` files are discovered recursively (ignoring `.git`, `node_modules`, `.tools`, `reports`).
  - For browser-based audits (`check-lighthouse.py`, `check-eco.py`, `check-a11y.py`), an embedded Python HTTP server serves clean URLs (`/about` → `/about.html` or `/about/index.html`).
- **A single HTML file** (e.g., `./dist/index.html`).
- **A live or local URL** (e.g., `https://example.com` or `http://localhost:3000`) for `check-lighthouse.py`, `check-eco.py`, `check-security.py`, and `check-a11y.py --browser`.

---

## Tool-by-Tool Reference

### 1. `check-w3c.py` — W3C Nu (HTML/CSS), AMP & JS
Validates HTML & CSS via W3C Nu (local batch mode or `--online` API), AMP pages via `amphtml-validator`, and JS syntax via `node --check`.

```bash
python check-w3c.py ./my-site
python check-w3c.py ./my-site/index.html
python check-w3c.py ./my-site/styles/main.css
python check-w3c.py ./my-site --errors-only
python check-w3c.py ./my-site --online --delay 1.5
python check-w3c.py ./my-site --skip-amp
```

| Flag | Description |
| :--- | :--- |
| `--errors-only` | Report errors only, skip warnings |
| `--online` | Use `validator.w3.org/nu/` instead of local `vnu` |
| `--delay SEC` | Delay between online requests (default: `1.0`) |
| `--skip-amp` | Skip files inside `amp/` folders |
| `--html-out PATH` | Custom HTML report path |
| `--no-html` | Disable HTML report generation |

---

### 2. `check-lighthouse.py` — Google Lighthouse Audit
Runs official Lighthouse (Performance, Accessibility, Best Practices, SEO) across Mobile and Desktop profiles, computing the **median** across `--runs` executions.

```bash
python check-lighthouse.py ./my-site/index.html
python check-lighthouse.py https://example.com --mobile-only
python check-lighthouse.py http://localhost:3000 --desktop-only
python check-lighthouse.py ./my-site --runs 3 --workers 3 --min-score 90
python check-lighthouse.py ./my-site --limit 10 --json-out reports/lh.json
```

| Flag | Description |
| :--- | :--- |
| `--runs N` | Runs per page to compute median (default: `3`) |
| `--workers N` | Parallel workers (default: `3`) |
| `--mobile-only` / `--desktop-only` | Run only one profile |
| `--min-score N` | Alert threshold `/100` (default: `90`) |
| `--limit N` | Audit only the first `N` pages |
| `--sitemap PATH` | Custom sitemap XML path |
| `--json-out PATH` | Export raw summary JSON |
| `--mobile-html-out` / `--desktop-html-out` | Custom HTML report paths |
| `--no-html` | Disable HTML report generation |

---

### 3. `check-eco.py` — EcoIndex & Website Carbon (SWDM v4)
Measures DOM nodes, HTTP requests, and transferred weight via Lighthouse/Chrome to compute **EcoIndex (0–100, grade A–G)**, **CO₂ per page view (SWDM v4)**, and **water footprint**.

```bash
python check-eco.py ./my-site/index.html
python check-eco.py ./my-site --limit 10
python check-eco.py https://example.com --green-host
```

| Flag | Description |
| :--- | :--- |
| `--green-host` | Assume green hosting in SWDM v4 calculation |
| `--limit N` | Audit only the first `N` pages |
| `--workers N` | Parallel workers (default: `2`) |
| `--sitemap PATH` | Custom sitemap XML path |
| `--output PATH` | Custom HTML report path |

---

### 4. `check-security.py` — Static & Live Security Audit
Checks `.htaccess` security headers (if present), mixed `http://` content, `target="_blank"` without `rel="noopener"`, `javascript:` URIs, inline event handlers, JS sinks (`eval`, `new Function`, `document.write`, dynamic `innerHTML`), hardcoded API keys, PHP hazards, sensitive files (`.env`, `.bak`, `.sql`), and live HTTPS headers.

```bash
python check-security.py ./my-site
python check-security.py ./my-site --live --domain https://example.com
python check-security.py https://example.com
```

| Flag | Description |
| :--- | :--- |
| `--live` | Fetch and inspect live HTTPS response headers |
| `--domain URL` | Base HTTPS URL used with `--live` on a local folder |
| `--sitemap PATH` | Custom sitemap XML path |
| `--output PATH` | Custom HTML report path |

---

### 5. `check-seo.py` — Inter-Page SEO (Google Search Central)
Audits `<title>` and `<meta name="description">` lengths & duplicates, `rel="canonical"`, `robots` `noindex` vs sitemap consistency, JSON-LD (`Article` / `BlogPosting`), thin content (`< 250` words), broken internal links / 301 links, orphan pages, and optional **bidirectional `hreflang` reciprocity** between mirrored sites.

```bash
# Single site
python check-seo.py ./my-site --domain https://example.com --lang en

# Bilingual / mirrored sites
python check-seo.py ./site-fr --domain https://example.fr --lang fr-fr \
  --mirror ./site-en --mirror-domain https://example.com --mirror-lang en-us
```

| Flag | Description |
| :--- | :--- |
| `--domain URL` | Canonical base URL (default: `https://example.com`) |
| `--lang CODE` | Expected self-referencing `hreflang` code (e.g., `en-us`, `fr-fr`) |
| `--sitemap PATH` | Custom sitemap XML path |
| `--mirror DIR` | Path to a mirrored language site |
| `--mirror-domain URL` | Canonical base URL of the mirrored site |
| `--mirror-lang CODE` | `hreflang` code of the mirrored site |
| `--output PATH` | Custom HTML report path |

---

### 6. `check-a11y.py` — Accessibility (RGAA 4.1.2 + WCAG 2.2)
Combines a fast static RGAA 4.1.2 HTML/CSS audit (`lang`, landmarks `<main>`/`<header>`/`<footer>`, skip link, heading hierarchy, `alt` quality, vague link texts, form labels, `clamp(...vw)` zoom safety) with an optional headless Chrome WCAG 2.2 AA check (contrast, focus visibility, tap target size `>= 24x24px`).

```bash
python check-a11y.py ./my-site --fast
python check-a11y.py ./my-site --all --limit 15
python check-a11y.py https://example.com --browser
```

| Flag | Description |
| :--- | :--- |
| `--fast` | Static RGAA + CSS audit only (no browser) |
| `--browser` | Dynamic Chrome WCAG 2.2 audit only |
| `--all` | Run both static RGAA and dynamic WCAG 2.2 |
| `--limit N` | Limit to first `N` pages |
| `--sitemap PATH` | Custom sitemap XML path |
| `--output PATH` | Custom HTML report path |

---

## CI/CD Integration (GitHub Actions)

```yaml
name: Web Audit
on: [push, pull_request]

jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - uses: actions/setup-node@v4
        with:
          node-version: "20"
      - name: Run static audits
        run: |
          python web-audit-kit/check-seo.py ./dist --domain https://example.com
          python web-audit-kit/check-security.py ./dist
          python web-audit-kit/check-a11y.py ./dist --fast
```

---

## HTML Reports

All reports are written by default to `reports/YYMMDD-report-<tool>.html` and include:
- KPI summary cards
- Interactive status filters (**All**, **Errors**, **Warnings**, **OK**)
- Live search bar

---

## License

[MIT](LICENSE)

# Web Audit Kit (Documentation Française)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)
![Zéro dépendance Python](https://img.shields.io/badge/D%C3%A9pendances%20Python-0%20(stdlib)-green.svg)

Boîte à outils **Python sans aucune dépendance tierce** (100 % bibliothèque standard) pour auditer n'importe quel site Web sur **6 axes complémentaires** :

1. **Validation W3C / AMP / JS** (`check-w3c.py`)
2. **Performance, Accessibilité, Bonnes pratiques & SEO** (`check-lighthouse.py`)
3. **Écoconception & Empreinte carbone** (`check-eco.py`)
4. **Sécurité statique & En-têtes HTTP** (`check-security.py`)
5. **SEO inter-pages (Google Search Central)** (`check-seo.py`)
6. **Accessibilité avancée (RGAA 4.1.2 + WCAG 2.2 AA)** (`check-a11y.py`)

Chaque script affiche un résumé dans le terminal, renvoie un code de sortie `0` (conforme) ou `1` (erreurs détectées — exploitable en CI/CD), et génère un **rapport HTML autonome avec filtres et recherche** dans `reports/`.

> English version: [README.md](README.md)

---

## Prérequis & Installation

- **Python 3.10+** (aucun `pip install` nécessaire).
- Selon les outils lancés :
  - `check-lighthouse.py`, `check-eco.py`, `check-a11y.py --browser` : **Google Chrome / Chromium** + `npm install -g lighthouse`.
  - `check-w3c.py` : **Node.js** (syntaxe JS), `npm install -g amphtml-validator` (AMP), et validateur **W3C Nu** (téléchargé automatiquement dans `.tools/vnu/` ou via `--online`).
  - `check-security.py` : **PHP CLI** (`php -l`) uniquement si votre site contient des fichiers `.php`.

---

## Modes de ciblage

Les scripts acceptent au choix :
- **Un dossier de site statique** (`./dist`, `./public`, `.`) : utilise `sitemap.xml` / `mapsite.xml` s'il existe (ou `--sitemap`), sinon scanne récursivement tous les fichiers `.html`. Un serveur HTTP local est démarré automatiquement pour les audits navigateur.
- **Un fichier HTML unique** (`./mon-site/index.html`).
- **Une URL live ou locale** (`https://exemple.fr`, `http://localhost:3000`) pour `check-lighthouse.py`, `check-eco.py`, `check-security.py` et `check-a11y.py --browser`.

---

## Exemples rapides

```bash
# 1. W3C HTML/CSS, AMP & JS
python check-w3c.py ./mon-site --errors-only

# 2. Lighthouse (médiane sur 3 exécutions)
python check-lighthouse.py ./mon-site --runs 3 --min-score 90
python check-lighthouse.py https://exemple.fr --mobile-only

# 3. Écoconception (EcoIndex + CO2 SWDM v4)
python check-eco.py ./mon-site --green-host

# 4. Sécurité statique + en-têtes HTTPS
python check-security.py ./mon-site --live --domain https://exemple.fr

# 5. SEO inter-pages (monolingue ou bilingue miroir)
python check-seo.py ./mon-site --domain https://exemple.fr --lang fr-fr
python check-seo.py ./site-fr --domain https://exemple.fr --lang fr-fr \
  --mirror ./site-en --mirror-domain https://example.com --mirror-lang en-us

# 6. Accessibilité (RGAA 4.1.2 statique + WCAG 2.2 navigateur)
python check-a11y.py ./mon-site --fast
python check-a11y.py ./mon-site --all --limit 15
```

Pour le détail complet de toutes les options CLI et l'exemple GitHub Actions, consultez [README.md](README.md).

---

## Licence

[MIT](LICENSE)

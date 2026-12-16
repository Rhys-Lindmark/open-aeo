#!/usr/bin/env python3
"""Write one HTML file per view so every clean path (/aeo/<slug>, /aeo/method, ...) serves
real HTML with its own title, description, canonical link and social tags at the first byte.
Crawlers and link previews don't run JavaScript; app.js takes over once the page loads.

Usage: python3 scripts/build_pages.py <dest-dir> [--base /aeo/] [--origin https://ai.rhyslindmark.com]
Reads site/index.html as the template and site/data/*.json for the text.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
sys.path.insert(0, str(ROOT))
from aeo import RESERVED_SLUGS  # noqa: E402

SITE_NAME = "What does AI recommend?"


def pct(x: float) -> str:
    return f"{round(x * 100)}%"


def head_tags(title: str, og_title: str, desc: str, url: str, base: str) -> str:
    e = lambda s: html.escape(s, quote=True)  # noqa: E731
    # No og:image / twitter:image / twitter:card here: the website build (scripts/og/build.mjs)
    # adds per-page cards with a cache-busting hash. A page that sets its own keeps it.
    return "\n".join([
        f'  <base href="{e(base)}">',
        f"  <title>{e(title)}</title>",
        f'  <meta name="description" content="{e(desc)}">',
        f'  <link rel="canonical" href="{e(url)}">',
        '  <meta property="og:type" content="website">',
        f'  <meta property="og:site_name" content="{e(SITE_NAME)}">',
        f'  <meta property="og:title" content="{e(og_title)}">',
        f'  <meta property="og:description" content="{e(desc)}">',
        f'  <meta property="og:url" content="{e(url)}">',
        f'  <meta name="twitter:title" content="{e(og_title)}">',
        f'  <meta name="twitter:description" content="{e(desc)}">',
    ])


def render(template: str, title: str, og_title: str, desc: str, url: str, base: str, h1: str) -> str:
    t = template
    # Drop the template's own page-specific tags, then add this page's set after the viewport tag.
    t = re.sub(r"\s*<title>.*?</title>", "", t, flags=re.S)
    t = re.sub(r'\s*<meta (name|property)="(description|og:[a-z_]+|twitter:[a-z_]+)"[^>]*>', "", t)
    t = re.sub(r'\s*<link rel="canonical"[^>]*>', "", t)
    t = re.sub(r"\s*<base [^>]*>", "", t)
    t = re.sub(r'(<meta name="viewport"[^>]*>)', lambda m: m.group(1) + "\n" + head_tags(title, og_title, desc, url, base), t, count=1)
    # Readable text before the script runs (and for crawlers that index the body).
    body = f'<main id="app"><h1>{html.escape(h1)}</h1><p>{html.escape(desc)}</p></main>'
    t = re.sub(r'<main id="app">.*?</main>', lambda m: body, t, count=1, flags=re.S)
    return t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dest")
    ap.add_argument("--base", default="/aeo/")
    ap.add_argument("--origin", default="https://ai.rhyslindmark.com")
    args = ap.parse_args()
    dest = Path(args.dest)
    template = (dest / "index.html").read_text() if (dest / "index.html").exists() else (SITE / "index.html").read_text()
    results = json.loads((SITE / "data" / "results.json").read_text())
    why = SITE / "data" / "why.json"
    root = args.origin.rstrip("/") + args.base
    t = results["totals"]
    n_models = len(results["models"])
    pages = {
        "": ("What does AI recommend?", "What does AI recommend?",
             f"Which products do AI models recommend? {t['categories']} buyer situations, six phrasings each, "
             f"{t['valid']:,} answers from {n_models} models. Every question, answer and score is open."),
        "method": ("Method · What does AI recommend?", "How the study works",
                   "How we ask AI models what to buy and turn their answers into scores: buyer scenarios, six phrasings, "
                   "extraction with quote checks, and the scoring rules."),
        "models": ("Models · What does AI recommend?", "How the models compare",
                   f"How often {n_models} AI models agree on what to recommend, what each costs to ask, and where they differ."),
        "products": ("Products · What does AI recommend?", "Products across categories",
                     "Every product AI models recommended, with its score in each category."),
        "latent-space": ("Compared with Latent Space · What does AI recommend?", "Who is gaining and losing in AI answers",
                         "How AI recommendations changed since Latent Space's September 2026 tracker, on the same buyer questions."),
    }
    if why.exists():
        pages["why"] = ("Why tools win in AI answers · What does AI recommend?", "Why tools win in AI answers, and how to gain share",
                        "What AI models say when they pick a tool, which public signals go with winning, and what a dev-tools "
                        "startup could do about it. From our own raw answers.")
    for c in results["categories"]:
        slug = c["slug"]
        if slug in RESERVED_SLUGS or slug in pages:
            sys.exit(f"category slug '{slug}' collides with a page name")
        top = c["products"][:3]
        picks = ", ".join(f"{p['name']} {pct(p['score'])}" for p in top)
        desc = (f"What AI models recommend for this buyer: {picks}. "
                f"From {c['valid']} answers across {c.get('models') or n_models} models, six phrasings of one situation.")
        pages[slug] = (f"{c['headline']} · What AI recommends", c["headline"], desc)

    dest.mkdir(parents=True, exist_ok=True)
    for path, (title, og, desc) in pages.items():
        url = root + path
        out = render(template, title, og, desc, url, args.base, og)
        (dest / ("index.html" if path == "" else f"{path}.html")).write_text(out)
    today = dt.date.today().isoformat()
    urls = "\n".join(f"  <url><loc>{html.escape(root + p)}</loc><lastmod>{today}</lastmod></url>" for p in pages)
    (dest / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}\n</urlset>\n')
    print(f"wrote {len(pages)} pages and sitemap.xml to {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

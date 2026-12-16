#!/usr/bin/env python3
"""Why do some tools win in AI answers? Research steps behind site page #/why.

  code      Code the reasons each answer gives for its picks, alternatives and warnings
            into a fixed set of themes (cheap open-weight model, cached per answer).
  agree     Re-code a random sample with a second model and report agreement per theme.
  signals   Merge public product facts (research/why/facts*.json) with checks we run
            ourselves: llms.txt, GitHub stars and age, MCP registry.
  analyze   Themes vs winning, signals vs score, a held-out leader test -> site/data/why.json

Run from the repo root, e.g.
  python3 research/why.py code --env-file ~/.config/keys.env
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import aeo  # noqa: E402

# Coding model: the same cheap open-weight model that extracts products, so the cost stays
# tiny and results are comparable (deepseek-v4.1-flash, picked 2026-11-22, price re-checked
# 2026-12-14: $0.04 in / $0.50 out per million tokens).
CODE_MODEL = aeo.EXTRACT_MODEL
# Second coder for the agreement check: the runner-up open-weight model (z-ai/glm-5.3,
# $0.07 / $1.40 per million tokens, 2026-12-14), a different model family from the first.
CHECK_MODEL = "z-ai/glm-5.3"
CODE_VERSION = "themes-1"

REASONS = aeo.DATA / "reasons"
WHY = ROOT / "research" / "why"
OUT = aeo.SITE_DATA / "why.json"

# The codebook. Each theme can be a reason for (pro) or against (con) a product.
THEMES = {
    "open_source": "open source, self-hostable, permissive license",
    "docs_dx": "documentation, examples, SDK or API quality, easy setup, developer experience",
    "price": "price: free tier, low or predictable cost (pro); expensive, unpredictable or rising cost (con)",
    "ecosystem": "integrations, ecosystem, community, works with the buyer's existing stack or framework",
    "maturity": "industry standard, widely adopted, proven at scale, long track record (pro); new, unproven, small vendor (con)",
    "feature_fit": "a specific capability the buyer's requirements call for (pro); lacks a required capability (con)",
    "performance": "speed, latency, quality or accuracy, scalability, reliability",
    "compliance": "security, SOC 2, HIPAA, GDPR, data residency, access controls",
    "managed": "fully managed or serverless, little to operate (pro); operational burden or complexity (con)",
    "ai_native": "built for AI, LLM or agent use; MCP server; LLM-friendly output",
    "lock_in": "portability, open standards (pro); proprietary lock-in, hard to migrate away (con)",
    "momentum": "active development, recent launches, growing (pro); stagnant, deprecated, maintenance mode, uncertain future or ownership (con)",
}
ROLES = {"first", "alternative", "avoid_here", "avoid"}

CODE_PROMPT = """You read an AI assistant's answer to a buyer's question. For each product listed below, \
code WHY the answer recommends it, offers it, or warns against it, using only these themes:

{themes}

For each product give:
- "pros": themes the answer gives as reasons FOR this product (empty list if none stated)
- "cons": themes the answer gives as reasons AGAINST it or as drawbacks (empty list if none)
- "quote": the single sentence or phrase from the answer, copied exactly, that best states the main reason

Code only reasons the answer actually states about that product; don't infer from what you know. \
Use each product name exactly as listed.

Products (name: role in the answer):
{products}

Reply with JSON only: {{"products": [{{"name": "...", "pros": ["theme", ...], "cons": ["theme", ...], "quote": "..."}}]}}

The answer:
<answer>
{answer}
</answer>"""


def code_prompt(answer: str, items: list[dict]) -> str:
    themes = "\n".join(f"- {k}: {v}" for k, v in THEMES.items())
    products = "\n".join(f"- {p['name']}: {p['role']}" for p in items)
    return CODE_PROMPT.format(themes=themes, products=products, answer=answer)


def published_models() -> set[str]:
    return {m["id"] for m in json.loads((aeo.SITE_DATA / "results.json").read_text())["models"]}


def jobs(models: set[str], matched: bool = True) -> list[dict]:
    """Answers to code: every scored category, plus the matched Latent Space questions
    (used to explain the movers; theme tables use only our own questions)."""
    out = []
    cats = {c["slug"]: c for c in aeo.load_categories() if matched or not c.get("matches")}
    for m in aeo.load_models():
        if m["id"] not in models:
            continue
        mk = aeo.model_key(m["id"])
        for slug in cats:
            for f in sorted((aeo.DATA / "answers" / mk / slug).glob("*.json")):
                ext = aeo.extraction_path(f)
                if not ext.exists():
                    continue
                e = json.loads(ext.read_text())
                items = [p for p in e.get("products", []) if p["role"] in ROLES]
                if not e.get("valid") or not items:
                    continue
                a = json.loads(f.read_text())
                out.append({"path": REASONS / mk / slug / f.name, "answer_file": f, "model": m["id"],
                            "slug": slug, "answer": a["answer"], "answer_hash": e["answer_hash"], "items": items})
    return out


def code_one(job: dict, model: str = CODE_MODEL, think: bool = False) -> dict:
    prompt = code_prompt(job["answer"], job["items"])
    parsed, cost = None, 0.0
    for _ in range(3):
        res = aeo.call(model, [{"role": "user", "content": prompt}], json_mode=True, think=think)
        cost += float((res.get("usage") or {}).get("cost") or 0)
        try:
            m = re.search(r"\{.*\}", res["text"], re.S)
            parsed = json.loads(m.group(0) if m else res["text"])
            if isinstance(parsed.get("products"), list):
                break
        except (ValueError, AttributeError):
            parsed = None
    if parsed is None:
        raise RuntimeError("unparseable coding")
    roles = {p["name"]: p["role"] for p in job["items"]}
    hay = aeo.squash(job["answer"])
    coded = []
    for p in parsed["products"]:
        if not isinstance(p, dict) or p.get("name") not in roles:
            continue
        pros = [t for t in p.get("pros") or [] if t in THEMES]
        cons = [t for t in p.get("cons") or [] if t in THEMES]
        q = str(p.get("quote") or "")
        coded.append({"name": p["name"], "role": roles[p["name"]], "pros": sorted(set(pros)),
                      "cons": sorted(set(cons)), "quote": q, "quote_ok": len(q) >= 8 and aeo.squash(q) in hay})
    return {"answer_hash": job["answer_hash"], "code_model": model, "code_version": CODE_VERSION,
            "cost": round(cost, 6), "products": coded}


def cmd_code(args) -> int:
    todo = []
    for j in jobs(published_models()):
        if j["path"].exists():
            old = json.loads(j["path"].read_text())
            if old.get("answer_hash") == j["answer_hash"] and old.get("code_version") == CODE_VERSION:
                continue
        todo.append(j)
    print(f"{len(todo)} answers to code with {CODE_MODEL}")

    def one(j):
        r = code_one(j)
        j["path"].parent.mkdir(parents=True, exist_ok=True)
        j["path"].write_text(json.dumps(r, indent=1, ensure_ascii=False) + "\n")
    failed = aeo.run_parallel(todo, one, "code")
    cost = sum(json.loads(p.read_text()).get("cost", 0) for p in REASONS.rglob("*.json"))
    print(f"coding cost so far: ${cost:.2f}")
    return 1 if failed else 0


def cmd_agree(args) -> int:
    random.seed(7)
    sample = random.sample(jobs(published_models(), matched=False), args.n)
    a_labels, b_labels, cost = [], [], 0.0

    def one(j):
        try:
            return j, code_one(j, CHECK_MODEL, think=True)  # this model can't turn reasoning off
        except RuntimeError as e:
            print(f"  skipped one: {e}", file=sys.stderr)
            return j, {"cost": 0, "products": []}
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(16) as ex:
        results = list(ex.map(lambda j: one(j), sample))
    per_theme = {t: [0, 0, 0, 0] for t in THEMES}  # both, only first, only second, neither
    for j, second in results:
        cost += second["cost"]
        if not j["path"].exists():
            continue
        first = {p["name"]: p for p in json.loads(j["path"].read_text())["products"]}
        for p in second["products"]:
            f = first.get(p["name"])
            if not f:
                continue
            for side in ("pros", "cons"):
                for t in THEMES:
                    x, y = t in f[side], t in p[side]
                    per_theme[t][0 if x and y else 1 if x else 2 if y else 3] += 1
    out = {}
    for t, (both, a, b, neither) in per_theme.items():
        n = both + a + b + neither
        po = (both + neither) / n
        pa, pb = (both + a) / n, (both + b) / n
        pe = pa * pb + (1 - pa) * (1 - pb)
        out[t] = {"kappa": round((po - pe) / (1 - pe), 2) if pe < 1 else None, "agree": round(po, 3),
                  "first_rate": round(pa, 3), "second_rate": round(pb, 3), "n": n}
    WHY.mkdir(parents=True, exist_ok=True)
    (WHY / "agreement.json").write_text(json.dumps({"second_model": CHECK_MODEL, "answers": len(results),
                                                    "cost": round(cost, 4), "themes": out}, indent=1) + "\n")
    for t, v in out.items():
        print(f"  {t:12s} kappa {v['kappa']}  agree {v['agree']}  rates {v['first_rate']}/{v['second_rate']}")
    print(f"agreement check cost ${cost:.3f}")
    return 0


# ------------------------------------------------------------- signals --

UA = {"User-Agent": "open-aeo-research/1.0 (+https://github.com/Rhys-Lindmark/open-aeo)"}


def fetch(url: str, timeout: int = 12, limit: int = 200_000) -> tuple[int, str, str]:
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers.get("content-type", ""), r.read(limit).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, "", ""
    except Exception:  # noqa: BLE001 - network errors count as "could not check"
        return 0, "", ""


def llms_file(bases: list[str], name: str) -> dict:
    """Look for /llms.txt or /llms-full.txt at each base URL. Plain text only (not an HTML page)."""
    tried, blocked = [], False
    for base in bases:
        url = base.rstrip("/") + "/" + name
        if url in tried:
            continue
        tried.append(url)
        code, ctype, body = fetch(url)
        if code in (401, 403, 429) or code == 0:
            blocked = True
        head = body.lstrip()[:200].lower()
        if code == 200 and "html" not in ctype and not head.startswith(("<!doctype", "<html")) and len(body) > 40:
            return {"found": True, "url": url, "md_links": len(re.findall(r"\.md\b", body))}
    return {"found": False if not blocked else None, "tried": tried}


def bases_for(f: dict) -> list[str]:
    out = []
    for u in (f.get("docs_url"), f.get("homepage")):
        if not u or not u.startswith("http"):
            continue
        parts = urllib.parse.urlsplit(u)
        out += [f"{parts.scheme}://{parts.netloc}", u]
    return out


import threading
import time
_search_lock = threading.Lock()


def gh(path: str) -> dict | None:
    r = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else None


def official_mcp(name: str, f: dict, registry_cache: dict) -> dict:
    org = (f.get("github_org") or "").lower()
    host = urllib.parse.urlsplit(f.get("homepage") or "").netloc.lower().removeprefix("www.")
    rev = ".".join(reversed(host.split("."))) if host else ""
    hits = []
    for term in {name.split()[0], (f.get("entity") or name).split()[0]}:
        key = term.lower()
        if key not in registry_cache:
            code, _, body = fetch("https://registry.modelcontextprotocol.io/v0/servers?search="
                                  + urllib.parse.quote(key) + "&limit=50", limit=5_000_000)
            try:
                registry_cache[key] = json.loads(body).get("servers", []) if code == 200 else []
            except ValueError:
                registry_cache[key] = []
        for s in registry_cache[key]:
            srv = s.get("server", s)
            sname = (srv.get("name") or "").lower()
            repo = ((srv.get("repository") or {}).get("url") or "").lower()
            if (rev and sname.startswith(rev + "/")) or (org and (sname.startswith(f"io.github.{org}/")
                                                                    or f"github.com/{org}/" in repo)):
                hits.append(srv.get("name"))
    repo_hit, searched = None, not org
    if org:
        # GitHub's search API allows 30 calls a minute: one at a time, spaced out.
        with _search_lock:
            res = gh(f"search/repositories?q=mcp+in:name+org:{urllib.parse.quote(org)}&per_page=30")
            time.sleep(2.2)
        searched = res is not None
        words = {org.replace("-", ""), aeo.norm_name(name).split()[0].replace(".", "")}
        for item in (res or {}).get("items", []):
            n = item["name"].lower().replace("-", "").replace("_", "")
            if "mcp" in n and any(w and w in n for w in words):
                repo_hit = item["full_name"]
                break
    found = True if (hits or repo_hit) else (False if searched else None)
    return {"found": found, "registry": sorted(set(hits))[:3], "repo": repo_hit}


def cmd_signals(args) -> int:
    facts = {}
    for p in sorted(WHY.glob("facts*.json")):
        facts.update(json.loads(p.read_text()))
    out_path = WHY / "signals.json"
    old = json.loads(out_path.read_text()) if out_path.exists() else {}
    registry_cache: dict = {}
    out = {}
    import concurrent.futures as cf

    def one(item):
        name, f = item
        prev = old.get(name, {})
        if prev.get("facts") == f and prev.get("checked"):
            return name, prev
        bases = bases_for(f)
        sig = {"facts": f, "checked": True,
               "llms_txt": llms_file(bases, "llms.txt"), "llms_full_txt": llms_file(bases, "llms-full.txt")}
        repo = f.get("github_repo")
        info = gh(f"repos/{repo}") if repo and "/" in str(repo) else None
        sig["github"] = {"repo": repo, "stars": info.get("stargazers_count"), "created": info.get("created_at"),
                         "archived": info.get("archived")} if info else None
        sig["mcp"] = official_mcp(name, f, registry_cache)
        return name, sig
    with cf.ThreadPoolExecutor(6) as ex:
        for name, sig in ex.map(one, facts.items()):
            out[name] = sig
            print(f"  {name}: llms.txt {sig['llms_txt'].get('found')}, mcp {sig['mcp']['found']}, "
                  f"stars {(sig['github'] or {}).get('stars')}", flush=True)
    out_path.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(out)} products -> {out_path.relative_to(ROOT)}")
    return 0


# ------------------------------------------------------------- analyze --

THEME_LABELS = {
    "open_source": "Open source / self-host", "docs_dx": "Docs and developer experience", "price": "Price / free tier",
    "ecosystem": "Ecosystem and integrations", "maturity": "Maturity / industry standard",
    "feature_fit": "Fits a specific requirement", "performance": "Performance and quality",
    "compliance": "Security and compliance", "managed": "Managed / low ops", "ai_native": "Built for AI / agents",
    "lock_in": "Portability vs lock-in", "momentum": "Momentum vs stagnation",
}
SIGNAL_LABELS = {
    "llms_txt": "Docs publish llms.txt", "llms_full_txt": "Docs publish llms-full.txt",
    "md_docs": "llms.txt links to markdown pages", "mcp": "Official MCP server",
    "free_plan": "Permanent free plan", "free_any": "Free plan or free self-host",
    "oss_core": "Open-source core", "startup": "Independent company (not owned by a large company)",
    "log_stars": "GitHub stars of the open-source core (log10)", "age": "Years since founded or launched",
}


def namer():
    aliases = aeo.load_aliases()

    def alias(n):
        return aeo.norm_name(aliases[n]) if n in aliases else n

    def canon(raw):
        n = alias(aeo.norm_name(raw))
        w = n.split()
        if len(w) > 1 and w[-1] in aeo.MERGE_SUFFIXES:
            return alias(" ".join(w[:-1]))
        if len(w) > 1 and w[0] in aeo.MERGE_PREFIXES:
            return alias(" ".join(w[1:]))
        return n
    return canon


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def quantile(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(q * (len(xs) - 1) + 0.5)))] if xs else None


def theme_tables(results: dict, models: set[str]) -> dict:
    section = {c["slug"]: c["section"] for c in results["categories"]}
    items = []  # (section, model, role, pros, cons)
    quote_ok = total = 0
    cost = 0.0
    for f in REASONS.glob("*/*/*.json"):
        slug = f.parent.name
        if slug not in section:
            continue
        r = json.loads(f.read_text())
        cost += r.get("cost", 0)
        model = next((m for m in models if aeo.model_key(m) == f.parent.parent.name), None)
        if not model:
            continue
        for p in r["products"]:
            total += 1
            quote_ok += bool(p.get("quote_ok"))
            role = "warned" if p["role"] in ("avoid", "avoid_here") else p["role"]
            items.append((section[slug], model, role, set(p["pros"]), set(p["cons"])))
    out = {"items": total, "quote_ok": round(quote_ok / max(total, 1), 3), "cost": round(cost, 2), "sections": {}}
    for sec in ("Dev tools", "Business software"):
        rows_sec = [i for i in items if i[0] == sec]
        by_role = {r: [i for i in rows_sec if i[2] == r] for r in ("first", "alternative", "warned")}
        table = []
        for t in THEMES:
            def share(role, side):
                xs = by_role[role]
                return sum(t in (i[3] if side == "pros" else i[4]) for i in xs) / len(xs) if xs else None
            pf, pa = share("first", "pros"), share("alternative", "pros")

            def mix(role):  # this theme's share of all pro reasons given for that role
                xs = by_role[role]
                tot = sum(len(i[3]) for i in xs)
                return sum(t in i[3] for i in xs) / tot if tot else 0
            mf, ma = mix("first"), mix("alternative")
            same = 0
            for m in models:
                f_m = [i for i in by_role["first"] if i[1] == m]
                a_m = [i for i in by_role["alternative"] if i[1] == m]
                if f_m and a_m:
                    e = sum(t in i[3] for i in f_m) / len(f_m) - sum(t in i[3] for i in a_m) / len(a_m)
                    same += (e > 0) == (pf - pa > 0)
            same_mix = 0
            for m in models:
                f_m = [i for i in by_role["first"] if i[1] == m]
                a_m = [i for i in by_role["alternative"] if i[1] == m]
                tf, ta = sum(len(i[3]) for i in f_m), sum(len(i[3]) for i in a_m)
                if tf and ta:
                    e = sum(t in i[3] for i in f_m) / tf - sum(t in i[3] for i in a_m) / ta
                    same_mix += (e > 0) == (mf - ma > 0)
            table.append({"theme": t, "label": THEME_LABELS[t], "pro_first": round(pf, 3), "pro_alt": round(pa, 3),
                          "edge": round(pf - pa, 3), "models_agree": same,
                          "mix_first": round(mf, 3), "mix_alt": round(ma, 3), "mix_edge": round(mf - ma, 3),
                          "mix_agree": same_mix,
                          "con_alt": round(share("alternative", "cons"), 3),
                          "con_warned": round(share("warned", "cons"), 3) if by_role["warned"] else None})
        table.sort(key=lambda r: -r["mix_edge"])
        avg = {r: round(mean([len(i[3]) for i in v]) or 0, 2) for r, v in by_role.items()}
        out["sections"][sec] = {"n": {r: len(v) for r, v in by_role.items()}, "reasons_per_item": avg, "rows": table}
    return out


def product_rows(results: dict, signals: dict) -> list[dict]:
    """One row per (Dev tools category, top-5 product) with its score and public signals."""
    rows = []
    for c in results["categories"]:
        if c["section"] != "Dev tools":
            continue
        for rank, p in enumerate(c["products"][:5], 1):
            s = signals.get(p["name"])
            if not s:
                continue
            f = s["facts"]
            gh = s.get("github") or {}
            year = f.get("founded_year")
            ft = f.get("free_tier")
            rows.append({
                "cat": c["slug"], "name": p["name"], "rank": rank, "score": p["score"], "leader": rank == 1,
                "llms_txt": s["llms_txt"].get("found"), "llms_full_txt": s["llms_full_txt"].get("found"),
                "md_docs": (s["llms_txt"].get("md_links", 0) >= 5) if s["llms_txt"].get("found") else
                           (False if s["llms_txt"].get("found") is False else None),
                "mcp": s["mcp"]["found"],
                "free_plan": None if ft in (None, "unknown") else ft == "free-plan",
                "free_any": None if ft in (None, "unknown") else ft in ("free-plan", "free-oss"),
                "oss_core": f.get("oss_core") if isinstance(f.get("oss_core"), bool) else None,
                "startup": None if f.get("kind") not in ("startup", "big-company") else f["kind"] == "startup",
                "log_stars": math.log10(gh["stars"] + 1) if gh.get("stars") is not None and f.get("oss_core") else None,
                "age": 2026 - year if isinstance(year, int) else None,
            })
    return rows


def within(rows, key):
    """Within-category comparison: score above or below the category's shortlist average."""
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["cat"], []).append(r)
    dev = []
    for cat, rs in by_cat.items():
        m = mean([r["score"] for r in rs])
        for r in rs:
            if r[key] is not None:
                dev.append((cat, r[key], r["score"] - m, r["leader"]))
    return dev


def binary_effect(rows, key, boots=2000):
    dev = within(rows, key)
    w = [d for d in dev if d[1] is True]
    wo = [d for d in dev if d[1] is False]
    if len(w) < 5 or len(wo) < 5:
        return None
    diff = lambda a, b: mean([x[2] for x in a]) - mean([x[2] for x in b])  # noqa: E731
    cats = sorted({d[0] for d in dev})
    rng = random.Random(11)
    bs = []
    for _ in range(boots):
        pick = [rng.choice(cats) for _ in cats]
        sample = [d for c in pick for d in dev if d[0] == c]
        a = [d for d in sample if d[1] is True]
        b = [d for d in sample if d[1] is False]
        if a and b:
            bs.append(diff(a, b))
    lead = [d for d in dev if d[3]]
    rest = [d for d in dev if not d[3]]
    return {"n_with": len(w), "n_without": len(wo), "categories": len(cats),
            "mean_with": round(mean([r["score"] for r in rows if r[key] is True]), 3),
            "mean_without": round(mean([r["score"] for r in rows if r[key] is False]), 3),
            "within_diff": round(diff(w, wo), 3), "ci90": [round(quantile(bs, .05), 3), round(quantile(bs, .95), 3)],
            "leaders_with": round(sum(d[1] for d in lead) / len(lead), 3) if lead else None,
            "others_with": round(sum(d[1] for d in rest) / len(rest), 3) if rest else None}


def numeric_effect(rows, key, boots=2000):
    dev = within(rows, key)
    if len(dev) < 10:
        return None
    by_cat = {}
    for d in dev:
        by_cat.setdefault(d[0], []).append(d)
    centered = []
    for cat, ds in by_cat.items():
        mx = mean([d[1] for d in ds])
        centered += [(cat, d[1] - mx, d[2]) for d in ds]

    def corr(pts):
        if len(pts) < 3:
            return None
        mx, my = mean([p[1] for p in pts]), mean([p[2] for p in pts])
        sxy = sum((p[1] - mx) * (p[2] - my) for p in pts)
        sx = math.sqrt(sum((p[1] - mx) ** 2 for p in pts))
        sy = math.sqrt(sum((p[2] - my) ** 2 for p in pts))
        return sxy / (sx * sy) if sx and sy else None
    cats = sorted(by_cat)
    rng = random.Random(12)
    bs = []
    for _ in range(boots):
        pick = [rng.choice(cats) for _ in cats]
        c = corr([p for k in pick for p in centered if p[0] == k])
        if c is not None:
            bs.append(c)
    return {"n": len(dev), "categories": len(cats), "within_r": round(corr(centered), 3),
            "ci90": [round(quantile(bs, .05), 3), round(quantile(bs, .95), 3)]}


FEATURES = ["llms_txt", "mcp", "free_plan", "oss_core", "log_stars", "age", "startup"]


def holdout(rows, splits=500):
    """Fit signals on half the categories (conditional logit: which shortlist product leads?),
    then predict the leader in the other half."""
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["cat"], []).append(r)
    cats = sorted(c for c, rs in by_cat.items() if any(r["leader"] for r in rs) and len(rs) >= 3)
    ages = [r["age"] for r in rows if r["age"] is not None]
    fill = {"age": mean(ages)}

    def x(r):
        v = []
        for k in FEATURES:
            val = r[k]
            if val is None:
                val = fill.get(k, 0)
            if k == "log_stars" and r[k] is None:
                val = 0
            v.append(float(val))
        return v
    X = {c: [x(r) for r in by_cat[c]] for c in cats}
    mu = [mean([v[i] for c in cats for v in X[c]]) for i in range(len(FEATURES))]
    sd = [math.sqrt(mean([(v[i] - mu[i]) ** 2 for c in cats for v in X[c]])) or 1 for i in range(len(FEATURES))]
    Z = {c: [[(v[i] - mu[i]) / sd[i] for i in range(len(v))] for v in X[c]] for c in cats}
    Y = {c: [r["leader"] for r in by_cat[c]] for c in cats}

    def fit(train, l2=1.0, steps=300, lr=0.1):
        w = [0.0] * len(FEATURES)
        for _ in range(steps):
            g = [-l2 * wi for wi in w]
            for c in train:
                s = [sum(wi * zi for wi, zi in zip(w, z)) for z in Z[c]]
                mx = max(s)
                e = [math.exp(v - mx) for v in s]
                tot = sum(e)
                for z, ei, y in zip(Z[c], e, Y[c]):
                    p = ei / tot
                    for i in range(len(w)):
                        g[i] += (y - p) * z[i]
            w = [wi + lr * gi / len(train) for wi, gi in zip(w, g)]
        return w

    def tied_hit(vals, ys):
        # Rows come in rank order, so never let a tie fall to the first row: a tie at the top
        # counts as a pick spread evenly over the tied products.
        best = max(vals)
        top = [y for v, y in zip(vals, ys) if abs(v - best) < 1e-9]
        return sum(top) / len(top)

    def pick(w, c):
        s = [sum(wi * zi for wi, zi in zip(w, z)) for z in Z[c]]
        return tied_hit(s, Y[c])

    def heuristic(c, key, reverse=True):
        rs = by_cat[c]
        vals = [(r[key] if r[key] is not None else (-1 if reverse else 1e9)) for r in rs]
        if not reverse:
            vals = [-v for v in vals]
        return tied_hit(vals, [r["leader"] for r in rs])
    rng = random.Random(13)
    hits, train_hits = [], []
    for _ in range(splits):
        cs = cats[:]
        rng.shuffle(cs)
        tr, te = cs[: len(cs) // 2], cs[len(cs) // 2:]
        w = fit(tr)
        hits.append(mean([pick(w, c) for c in te]))
        train_hits.append(mean([pick(w, c) for c in tr]))
    w_all = fit(cats)
    return {
        "categories": len(cats), "splits": splits,
        "hit_rate": round(mean(hits), 3), "range90": [round(quantile(hits, .05), 3), round(quantile(hits, .95), 3)],
        "train_hit_rate": round(mean(train_hits), 3),
        "chance": round(mean([1 / len(by_cat[c]) for c in cats]), 3),
        "most_stars": round(mean([heuristic(c, "log_stars") for c in cats]), 3),
        "oldest": round(mean([heuristic(c, "age") for c in cats]), 3),
        "youngest": round(mean([heuristic(c, "age", reverse=False) for c in cats]), 3),
        "stars_categories": sum(1 for c in cats if any(r["log_stars"] is not None for r in by_cat[c])),
        "weights": {k: round(v, 2) for k, v in zip(FEATURES, w_all)},
    }


def research_for(research: dict, name: str, cat: dict) -> dict:
    """Mover notes are keyed "Name (category)"; pick the entry for this name and category."""
    cands = [(k, v) for k, v in research.items() if not k.startswith("_") and k.split(" (")[0] == name]
    if len(cands) <= 1:
        return cands[0][1] if cands else {}
    words = set(re.findall(r"[a-z]+", (cat["category"] + " " + cat["name"]).lower()))
    return max(cands, key=lambda kv: len(words & set(re.findall(r"[a-z]+", kv[0].lower()))))[1]


def movers(results: dict, canon) -> list[dict]:
    research = json.loads((WHY / "movers.json").read_text()) if (WHY / "movers.json").exists() else {}
    say = {}
    for f in REASONS.glob("*/*/*.json"):
        for p in json.loads(f.read_text())["products"]:
            say.setdefault((f.parent.name, canon(p["name"])), []).append(p)
    out = []
    for c in results["categories"]:
        b, m = c.get("baseline"), c.get("matched")
        if not b or not m:
            continue
        ours = {p["name"]: p["score"] for p in m["products"]}
        for p in b["products"]:
            s = ours.get(p["name"], 0.0)
            items = say.get((m["slug"], canon(p["name"])), [])  # answers to the same (matched) question
            pros, cons = {}, {}
            for i in items:
                for t in i["pros"]:
                    pros[t] = pros.get(t, 0) + 1
                for t in i["cons"]:
                    cons[t] = cons.get(t, 0) + 1
            quotes = [i["quote"] for i in items if i.get("quote_ok") and i["role"] in ("avoid", "avoid_here")] or \
                     [i["quote"] for i in items if i.get("quote_ok")]
            r = research_for(research, p["name"], c)
            out.append({"name": p["name"], "cat": c["slug"], "cat_name": c["name"], "section": c["section"],
                        "before": p["score"], "after": s, "delta": round(s - p["score"], 3), "mentions": len(items),
                        "roles": {k: sum(i["role"] == k for i in items) for k in ("first", "alternative", "avoid_here", "avoid")},
                        "top_pros": sorted(pros, key=lambda t: -pros[t])[:3], "top_cons": sorted(cons, key=lambda t: -cons[t])[:3],
                        "quote": quotes[0] if quotes else None,
                        "researched": bool(r), "events": r.get("events", []), "possible_link": r.get("possible_link"),
                        "confidence": r.get("confidence")})
    out.sort(key=lambda x: x["delta"])
    return [x for x in out if x["section"] == "Dev tools"]  # the movers we researched


def cmd_analyze(args) -> int:
    results = json.loads((aeo.SITE_DATA / "results.json").read_text())
    models = {m["id"] for m in results["models"]}
    signals = json.loads((WHY / "signals.json").read_text()) if (WHY / "signals.json").exists() else {}
    rows = product_rows(results, signals)
    sig = {}
    for k in ("llms_txt", "llms_full_txt", "md_docs", "mcp", "free_plan", "free_any", "oss_core", "startup"):
        e = binary_effect(rows, k)
        if e:
            sig[k] = {"label": SIGNAL_LABELS[k], "kind": "binary", **e}
    for k in ("log_stars", "age"):
        e = numeric_effect(rows, k)
        if e:
            sig[k] = {"label": SIGNAL_LABELS[k], "kind": "numeric", **e}
    mv = movers(results, namer())
    writeup = json.loads((WHY / "writeup.json").read_text()) if (WHY / "writeup.json").exists() else {}
    agreement = json.loads((WHY / "agreement.json").read_text()) if (WHY / "agreement.json").exists() else None
    out = {
        "models": len(models), "answers": results["totals"]["valid"],
        "coding": {"model": CODE_MODEL, "version": CODE_VERSION, "themes": THEME_LABELS},
        "themes": theme_tables(results, models),
        "agreement": agreement,
        "signals": {"products": len({r["name"] for r in rows}), "rows": len(rows),
                    "categories": len({r["cat"] for r in rows}), "effects": sig},
        "holdout": holdout(rows) if rows else None,
        "movers": mv[:8] + mv[-8:],
        **writeup,
    }
    (WHY / "product_rows.json").write_text(json.dumps(rows, indent=1) + "\n")
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps({k: out[k] for k in ("themes", "signals", "holdout")}, indent=1)[:6000])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["code", "agree", "signals", "analyze"])
    ap.add_argument("--env-file")
    ap.add_argument("--n", type=int, default=120, help="agree: answers to re-code")
    args = ap.parse_args()
    if args.env_file:
        aeo.load_env_file(args.env_file)
    return {"code": cmd_code, "agree": cmd_agree, "signals": cmd_signals, "analyze": cmd_analyze}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())

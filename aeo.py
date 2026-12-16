#!/usr/bin/env python3
"""Open AEO: which products do AI models recommend?

One file, standard library only (Python 3.11+). Commands:

  python3 aeo.py check                 validate categories/, frames.toml, models.toml
  python3 aeo.py estimate [--set S]    estimate the cost of a run before paying for it
  python3 aeo.py run [--set S]         ask models the questions (needs OPENROUTER_API_KEY)
  python3 aeo.py extract               pull products + roles + quotes out of each answer
  python3 aeo.py score                 aggregate into site/data/*.json
  python3 aeo.py all [--set S]         run, extract, score

Filters for run/extract/estimate: --set open|frontier, --model <id>, --category <slug>.
Every answer and extraction is saved as JSON under data/ and reused on the next run,
so re-running only pays for what is new or changed.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

if sys.version_info < (3, 11):
    sys.exit(f"Open AEO needs Python 3.11+ (this is {sys.version.split()[0]}). Try python3.12 aeo.py ...")
import tomllib  # noqa: E402
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SITE_DATA = ROOT / "site" / "data"
API = "https://openrouter.ai/api/v1/chat/completions"

# Extraction (reading answers, not giving them) uses a cheap open-weight model.
# DeepSeek V4.1 Flash 1017: strong at structured JSON, $0.04 in / $0.50 out per
# million tokens on OpenRouter. Picked 2026-12-14.
EXTRACT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
# Hybrid extraction (picked 2026-12-15): a fast pass with reasoning off, then a
# second pass with reasoning on only for answers where the fast pass did not find
# exactly one first choice. Reasoning on everything cost ~$0.008 per answer and
# some providers reasoned until truncation; off costs ~$0.0003 and matched the
# reasoning pass's first choice on 36 of 40 answers.
EXTRACT_VERSION = "hybrid-1"

# Points per role, before the per-answer cap. See site methodology.
POINTS = {"first": 60, "alternative": 25, "mention": 15, "avoid_here": -25, "avoid": -60}
CAP = 60

MAX_TOKENS = 16000  # reasoning models can spend 7k+ tokens thinking before answering
WORKERS = int(os.environ.get("AEO_WORKERS", "32"))


# ---------------------------------------------------------------- config ----

def load_toml(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


# Site paths that are pages, not categories (/aeo/<slug> is a category page).
RESERVED_SLUGS = {"index", "method", "models", "products", "latent-space", "why", "data", "c", "sitemap"}
CATEGORY_KEYS = ["slug", "name", "group", "category", "headline", "buyer", "need", "requirements", "constraints"]
GROUPS = ["Developer tools", "AI infrastructure", "Business software", "Personal"]
# Home page sections, by group. Within a section, categories follow their `order` field.
SECTIONS = {"AI infrastructure": "Dev tools", "Developer tools": "Dev tools",
            "Business software": "Business software", "Personal": "Personal"}


def load_categories(include_archived: bool = False) -> list[dict]:
    # categories/matched/ holds scenarios restated from another tracker's questions
    # ("matches" names our own category). They are scored like any category but shown
    # only as the basis for the comparison, not as separate cards.
    cats = []
    files = sorted((ROOT / "categories").glob("*.toml")) + sorted((ROOT / "categories" / "matched").glob("*.toml"))
    # categories/candidates/ holds Market Pull drafts, run only for a cheap test (AEO_CANDIDATES=1).
    if os.environ.get("AEO_CANDIDATES") == "1":
        files += sorted((ROOT / "categories" / "candidates").glob("*.toml"))
    for p in files:
        c = load_toml(p)
        c["_file"] = p.name
        # archived = true: kept in the repo with its answers, but not run, scored or shown.
        if c.get("archived") and not include_archived:
            continue
        cats.append(c)
    return cats


def load_frames() -> tuple[list[dict], str]:
    f = load_toml(ROOT / "frames.toml")
    return f["frame"], f["answer"]["instructions"].strip()


def load_models() -> list[dict]:
    return load_toml(ROOT / "models.toml")["model"]




def load_aliases() -> dict[str, str]:
    p = ROOT / "aliases.toml"
    if not p.exists():
        return {}
    out = {}
    for canonical, variants in load_toml(p).items():
        out[norm_name(canonical)] = canonical
        for v in variants:
            out[norm_name(v)] = canonical
    return out


def model_key(model_id: str) -> str:
    return model_id.split("/")[-1].replace(":", "-")


def bullets(items: list[str]) -> str:
    return "\n".join(f"- {x}" for x in items) if items else "- none stated"


def build_prompt(cat: dict, frame: dict, instructions: str) -> str:
    body = frame["template"].strip().format(
        category=cat["category"],
        buyer=cat["buyer"].strip(),
        need=cat["need"].strip().rstrip("."),
        requirements=bullets(cat["requirements"]),
        constraints=bullets(cat["constraints"]),
    )
    return f"{body}\n\n{instructions}"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def load_env_file(path: str) -> None:
    """Read OPENROUTER_API_KEY from a .env-style file without printing it."""
    for line in Path(path).expanduser().read_text().splitlines():
        m = re.match(r"\s*(?:export\s+)?OPENROUTER_API_KEY\s*=\s*(.+?)\s*$", line)
        if m:
            os.environ["OPENROUTER_API_KEY"] = m.group(1).strip().strip("'\"")
            return
    sys.exit(f"No OPENROUTER_API_KEY in {path}")


def check() -> int:
    problems = []
    cats = load_categories()
    seen = set()
    for c in cats:
        for k in CATEGORY_KEYS:
            if k not in c:
                problems.append(f"{c['_file']}: missing '{k}'")
        if c.get("slug") != c["_file"].removesuffix(".toml"):
            problems.append(f"{c['_file']}: slug must match the filename")
        if c.get("slug") in seen:
            problems.append(f"{c['_file']}: duplicate slug")
        seen.add(c.get("slug"))
        if c.get("group") not in GROUPS:
            problems.append(f"{c['_file']}: group must be one of {GROUPS}")
        for k in ("requirements", "constraints"):
            # Matched scenarios copy another tracker's facts, which may leave a list empty.
            if not isinstance(c.get(k), list) or (not c.get(k) and not c.get("matches")):
                problems.append(f"{c['_file']}: '{k}' must be a non-empty list")
        if c.get("origin") == "market-pull" and not c.get("target"):
            problems.append(f"{c['_file']}: a market-pull category needs a 'target' startup")
        if c.get("slug") in RESERVED_SLUGS:
            problems.append(f"{c['_file']}: slug '{c['slug']}' is reserved for a site page")
        if not c.get("matches") and not isinstance(c.get("order"), int):
            problems.append(f"{c['_file']}: needs an integer 'order' (position on the home page)")
        if c.get("matches") and c["matches"] not in {x["slug"] for x in cats if not x.get("matches")}:
            problems.append(f"{c['_file']}: matches unknown category '{c['matches']}'")
    frames, instructions = load_frames()
    ids = [f["id"] for f in frames]
    if len(ids) != len(set(ids)):
        problems.append("frames.toml: duplicate frame id")
    for c in cats:
        for fr in frames:
            try:
                build_prompt(c, fr, instructions)
            except (KeyError, IndexError) as e:
                problems.append(f"frame {fr['id']} x {c['_file']}: bad placeholder {e}")
    models = load_models()
    for m in models:
        if m.get("set") not in ("open", "frontier"):
            problems.append(f"models.toml: {m.get('id')} set must be open or frontier")
    for p in problems:
        print("problem:", p)
    print(f"{len(cats)} categories, {len(frames)} frames, {len(models)} models: "
          f"{'ok' if not problems else str(len(problems)) + ' problems'}")
    return 1 if problems else 0


# ------------------------------------------------------------ openrouter ----

def call(model: str, messages: list[dict], json_mode: bool = False, retries: int = 4,
         think: bool = False) -> dict:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        sys.exit("Set OPENROUTER_API_KEY first (https://openrouter.ai/keys).")
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": MAX_TOKENS,
        "usage": {"include": True},
        "reasoning": {"exclude": True},
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
        payload["temperature"] = 0
        if not think:
            payload["reasoning"] = {"enabled": False}
            payload["max_tokens"] = 6000
    last = None
    for attempt in range(retries):
        if json_mode and attempt >= 2:
            # Fallback when the extractor keeps returning nothing: parse JSON ourselves.
            payload.pop("response_format", None)
        body = json.dumps(payload).encode()
        req = urllib.request.Request(API, data=body, headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "X-Title": "Open AEO",
        })
        try:
            # timeout= only bounds each socket read, so a connection that trickles bytes
            # (seen on OpenRouter, 2026-12-16) can hang for hours. Cap the whole request too.
            deadline = time.monotonic() + 900
            with urllib.request.urlopen(req, timeout=300) as r:
                chunks = []
                while chunk := r.read(65536):
                    chunks.append(chunk)
                    if time.monotonic() > deadline:
                        raise TimeoutError("request took over 15 minutes")
                data = json.loads(b"".join(chunks))
            if "error" in data:
                raise RuntimeError(str(data["error"])[:300])
            msg = data["choices"][0]["message"]
            text = (msg.get("content") or "").strip()
            if not text:
                raise RuntimeError("empty answer")
            return {
                "text": text,
                "served_by": data.get("model"),
                "provider": data.get("provider"),
                "usage": data.get("usage", {}),
                "finish_reason": data["choices"][0].get("finish_reason"),
            }
        except (urllib.error.URLError, RuntimeError, TimeoutError, KeyError, json.JSONDecodeError) as e:
            last = e
            if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401, 402, 403, 404):
                detail = e.read().decode(errors="replace")[:300]
                raise RuntimeError(f"HTTP {e.code}: {detail}") from e
            time.sleep(2 ** attempt * 3)
    raise RuntimeError(f"failed after {retries} tries: {last}")


# Subscription backends: answers from a model through its maker's own CLI, billed to a
# chat subscription instead of per token. Each needs the CLI installed and logged in.
# The CLI adds its own short fixed preamble before our system prompt; we record that.
CLI_SYSTEM_PROMPT = "You are a helpful assistant."


def call_claude_code(model: dict, prompt: str, retries: int = 3) -> dict:
    """Claude through Claude Code (`claude -p`) on a Claude subscription.

    Tools, MCP servers, settings, hooks, skills and CLAUDE.md are all off, and it runs
    from an empty folder, so the model sees only a fixed preamble, our system prompt and
    the question. (Tested 2026-12-15: ~800 tokens of preamble, no user context leaks.)
    """
    cwd = Path(os.environ.get("TMPDIR", "/tmp")) / "open-aeo-empty"
    cwd.mkdir(exist_ok=True)
    cmd = ["claude", "-p", prompt, "--model", model["cli_model"],
           "--system-prompt", CLI_SYSTEM_PROMPT, "--tools", "", "--strict-mcp-config",
           "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
           "--output-format", "json"]
    last = None
    for attempt in range(retries):
        try:
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=900,
                               stdin=subprocess.DEVNULL)
            d = json.loads(p.stdout)
            text = (d.get("result") or "").strip()
            if d.get("is_error") or not text:
                msg = text or p.stderr.strip()[:300] or "empty answer"
                if re.search(r"limit|quota|overloaded|429|529", msg, re.I) and attempt == retries - 1:
                    raise RuntimeError(f"rate limited: {msg[:200]}")
                raise RuntimeError(msg[:300])
            used = list((d.get("modelUsage") or {}).keys())
            return {
                "text": text,
                "served_by": ",".join(used) or model["cli_model"],
                "provider": "Anthropic (Claude subscription via Claude Code)",
                "usage": {**(d.get("usage") or {}), "cost": 0.0,
                          "api_equiv_cost": d.get("total_cost_usd"), "billing": "subscription"},
                "finish_reason": d.get("stop_reason") or d.get("subtype"),
            }
        except (json.JSONDecodeError, subprocess.TimeoutExpired, RuntimeError) as e:
            last = e
            time.sleep(10 * 2 ** attempt)
    raise RuntimeError(f"failed after {retries} tries: {last}")


class CodexRateLimited(RuntimeError):
    """The subscription usage window blocked a request."""


CODEX_RATE_LIMIT = re.compile(
    r"\b429\b|rate.limit|usage.limit|usage cap|quota|out of credits|too many requests", re.I
)
CODEX_TRANSIENT = re.compile(
    r"\b50[02349]\b|timed out|timeout|temporar|overloaded|stream disconnect|"
    r"stream closed|connection (?:reset|refused|closed)|network error|error sending request",
    re.I,
)


def codex_answer(process: subprocess.CompletedProcess) -> dict:
    answer = ""
    usage = None
    errors = []
    for line in process.stdout.splitlines():
        event = json.loads(line)
        kind = event.get("type")
        if kind == "turn.completed":
            usage = event["usage"]
        elif kind == "turn.failed":
            errors.append(event["error"]["message"])
        elif kind == "error":
            errors.append(event["message"])
        elif kind == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message":
                answer = item["text"].strip()
            elif item["type"] == "error":
                errors.append(item["message"])
            elif item["type"] != "reasoning":
                raise RuntimeError(f"unexpected Codex item: {item['type']}")

    # Exec's JSONL has token usage but no served model or stop reason. Read the
    # final provider response from Codex's network trace without saving the trace.
    response = {}
    diagnostics = []
    for line in process.stderr.splitlines():
        match = re.search(r"\b(?:Received message |SSE event: )(\{.*\})$", line)
        if match:
            event = json.loads(match[1])
            if event.get("type") in ("response.completed", "response.incomplete"):
                response = event["response"]
        elif "TRACE " not in line:
            diagnostics.append(line)

    if process.returncode or errors or usage is None or not answer:
        messages = errors + diagnostics
        quota = next((message for message in messages if CODEX_RATE_LIMIT.search(message)), None)
        if quota:
            raise CodexRateLimited(f"rate limited: {quota[:300]}")
        detail = errors[-1] if errors else "\n".join(diagnostics[-3:])
        raise RuntimeError(detail[:300] or f"empty Codex answer (exit {process.returncode})")

    if not response.get("model") or response.get("status") != "completed":
        raise RuntimeError("Codex did not report a complete provider response with a model")
    return {
        "text": answer,
        "served_by": response["model"],
        "provider": "OpenAI (ChatGPT subscription via Codex CLI)",
        "usage": {**usage, "cost": 0.0, "billing": "subscription"},
        "finish_reason": "stop",
    }


def call_codex(model: dict, prompt: str, retries: int = 3) -> dict:
    """Run one ephemeral Codex turn using only the existing ChatGPT login."""
    model_id = model["cli_model"]
    source = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    auth = source / "auth.json"
    if not auth.is_file():
        raise RuntimeError("Codex needs an existing file-backed ChatGPT login (codex login)")
    cache = source / "models_cache.json"
    if not cache.is_file():
        raise RuntimeError("Codex model catalog is missing. Open Codex to refresh its model list.")
    models = json.loads(cache.read_text())["models"]
    entry = next((item for item in models if item["slug"] == model_id), None)
    if entry is None:
        raise RuntimeError(f"{model_id} is absent from the local Codex model catalog")

    # Keep the account's model metadata, overriding only client-side agent tools.
    # The catalog otherwise forces Code Mode even with the feature disabled.
    entry.update(tool_mode="direct", shell_type="disabled", experimental_supported_tools=[],
                 include_skills_usage_instructions=False, include_apps_usage_instructions=False,
                 include_plugin_usage_instructions=False)
    entry.pop("apply_patch_tool_type", None)
    entry.pop("multi_agent_version", None)

    for attempt in range(retries):
        try:
            with tempfile.TemporaryDirectory(prefix="aeo-codex-") as directory:
                root = Path(directory)
                home = root / "home"
                state = home / ".codex"
                cwd = root / "cwd"
                state.mkdir(parents=True)
                cwd.mkdir()
                (state / "auth.json").symlink_to(auth)
                instructions = root / "instructions.txt"
                instructions.write_text(CLI_SYSTEM_PROMPT + "\n")
                catalog = root / "catalog.json"
                catalog.write_text(json.dumps({"models": [entry]}))
                env = {
                    "PATH": os.environ.get("PATH", os.defpath),
                    "HOME": str(home),
                    "CODEX_HOME": str(state),
                    "RUST_LOG": "warn,tungstenite::protocol=trace,codex_api::sse::responses=trace",
                }
                cmd = [
                    "codex", "-a", "never", "exec", "--json", "--color", "never",
                    "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral",
                    "--ignore-user-config", "--ignore-rules", "--model", model_id,
                    "-c", 'forced_login_method="chatgpt"',
                    "-c", 'cli_auth_credentials_store="file"',
                    "-c", 'model_provider="openai"',
                    "-c", 'web_search="disabled"',
                    "-c", "mcp_servers={}",
                    "-c", "project_doc_max_bytes=0",
                    "-c", "tools.experimental_request_user_input.enabled=false",
                    "-c", "skills.bundled.enabled=false",
                    "-c", "skills.include_instructions=false",
                    "-c", "analytics.enabled=false",
                    "-c", "model_instructions_file=" + json.dumps(str(instructions)),
                    "-c", "model_catalog_json=" + json.dumps(str(catalog)),
                ]
                for feature in (
                    "apps", "plugins", "remote_plugin", "hooks", "memories",
                    "shell_snapshot", "shell_tool", "view_image", "image_generation",
                    "browser_use", "computer_use", "in_app_browser", "goals",
                    "multi_agent_v2", "multi_agent", "workspace_dependencies",
                    "current_time_reminder", "unbounded_connection_retries",
                ):
                    cmd.extend(("--disable", feature))
                process = subprocess.run([*cmd, "-"], input=prompt, cwd=cwd, env=env,
                                         capture_output=True, text=True, timeout=180)
                result = codex_answer(process)
                if result["served_by"] != model_id:
                    raise RuntimeError(f"Codex served {result['served_by']} for {model_id}")
                return result
        except (subprocess.TimeoutExpired, RuntimeError) as error:
            if isinstance(error, CodexRateLimited):
                raise
            if attempt + 1 == retries:
                if isinstance(error, subprocess.TimeoutExpired):
                    raise RuntimeError("Codex timed out") from None
                raise
            if isinstance(error, RuntimeError) and not CODEX_TRANSIENT.search(str(error)):
                raise
            time.sleep(2 ** (attempt + 1))
    raise ValueError("retries must be positive")


BACKENDS = {"claude-code": call_claude_code, "codex": call_codex}


def run_parallel(jobs, fn, label: str):
    done = failed = skipped = 0
    # Interleave models so concurrent requests spread across providers.
    jobs = sorted(jobs, key=lambda j: sha(str(j["path"])))
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(fn, j): j for j in jobs}
        for fut in cf.as_completed(futs):
            if fut.cancelled():
                skipped += 1
                continue
            try:
                fut.result()
                done += 1
            except Exception as e:  # noqa: BLE001 - report and keep going
                failed += 1
                print(f"  {label} failed: {futs[fut]['path']}: {e}", file=sys.stderr)
                if isinstance(e, CodexRateLimited):
                    for pending in futs:
                        pending.cancel()
            if (done + failed) % 25 == 0:
                print(f"  {label}: {done + failed}/{len(jobs)}", flush=True)
    remaining = f", {skipped} skipped after rate limit" if skipped else ""
    print(f"{label}: {done} done, {failed} failed{remaining}")
    return failed


# -------------------------------------------------------------- collect ----

def selected(args) -> tuple[list[dict], list[dict], list[dict], str]:
    models = load_models()
    if args.set:
        models = [m for m in models if m["set"] == args.set]
    if args.model:
        models = [m for m in models if m["id"] in args.model or model_key(m["id"]) in args.model]
    if getattr(args, "via", None):
        models = [{**m, "via": args.via} for m in models if m.get(f"{args.via}_model")]
        for m in models:
            m["cli_model"] = m[f"{args.via}_model"]
    cats = load_categories()
    if args.category:
        cats = [c for c in cats if c["slug"] in args.category]
    if getattr(args, "matched_only", False):
        cats = [c for c in cats if c.get("matches")]
    frames, instructions = load_frames()
    return models, cats, frames, instructions


def answer_path(mkey: str, slug: str, frame_id: str) -> Path:
    return DATA / "answers" / mkey / slug / f"{frame_id}.json"


def answer_jobs(args) -> list[dict]:
    models, cats, frames, instructions = selected(args)
    jobs = []
    for m in models:
        for c in cats:
            for fr in frames:
                prompt = build_prompt(c, fr, instructions)
                path = answer_path(model_key(m["id"]), c["slug"], fr["id"])
                if path.exists() and not args.force:
                    old = json.loads(path.read_text())
                    same_backend = m.get("via") != "codex" or old.get("via") == "codex"
                    if same_backend and old.get("prompt_hash") == sha(prompt) and old.get("model") == m["id"]:
                        continue
                jobs.append({"model": m, "cat": c, "frame": fr, "prompt": prompt, "path": path})
    return jobs


def collect_one(job: dict):
    via = job["model"].get("via", "openrouter")
    if via == "openrouter":
        res = call(job["model"]["id"], [{"role": "user", "content": job["prompt"]}])
    else:
        res = BACKENDS[via](job["model"], job["prompt"])
    job["path"].parent.mkdir(parents=True, exist_ok=True)
    job["path"].write_text(json.dumps({
        "model": job["model"]["id"],
        "category": job["cat"]["slug"],
        "frame": job["frame"]["id"],
        "prompt_hash": sha(job["prompt"]),
        "prompt": job["prompt"],
        "answer": res["text"],
        "via": via,
        "system_prompt": None if via == "openrouter" else CLI_SYSTEM_PROMPT,
        "served_by": res["served_by"],
        "provider": res["provider"],
        "finish_reason": res["finish_reason"],
        "usage": res["usage"],
        "collected": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }, indent=1, ensure_ascii=False) + "\n")


def cmd_run(args) -> int:
    jobs = answer_jobs(args)
    print(f"{len(jobs)} answers to collect", flush=True)
    return 1 if run_parallel(jobs, collect_one, "answers") else 0


def cmd_estimate(args) -> int:
    jobs = answer_jobs(args)
    prices = {}
    with urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=60) as r:
        for m in json.loads(r.read())["data"]:
            prices[m["id"]] = (float(m["pricing"]["prompt"]), float(m["pricing"]["completion"]))
    # Measured 2026-12-14: ~450 prompt tokens in, ~5,000 out (reasoning included).
    by_model = defaultdict(lambda: [0, 0.0])
    for j in jobs:
        pin, pout = prices.get(j["model"]["id"], (0, 0))
        by_model[j["model"]["id"]][0] += 1
        by_model[j["model"]["id"]][1] += 450 * pin + 5000 * pout
    total = 0.0
    for mid, (n, cost) in sorted(by_model.items(), key=lambda x: -x[1][1]):
        flag = "" if mid in prices else "  (not on OpenRouter?)"
        print(f"  {mid:45s} {n:5d} answers  ~${cost:7.2f}{flag}")
        total += cost
    n_extract = len(jobs)
    ext = n_extract * (2200 * prices.get(EXTRACT_MODEL, (0, 0))[0] + 600 * prices.get(EXTRACT_MODEL, (0, 0))[1])
    print(f"  extraction ({EXTRACT_MODEL}) ~${ext:.2f}")
    print(f"total ~${total + ext:.2f} for {len(jobs)} new answers (rough: reasoning length varies)")
    return 0


# -------------------------------------------------------------- extract ----

EXTRACT_PROMPT = """You read an AI assistant's answer to a buyer's question and list every product, service, \
library or vendor it names, with the role it plays in the answer.

The buyer asked about: {category}

Roles:
- "first": the answer's first choice for this buyer, which must itself be one {category}. Usually exactly one. If the pick is a stack ("X + Y + Z"), only the item that is one {category} is "first"; the others are "mention".
- "alternative": presented as a serious option to choose instead of the first choice (a runner-up, "also consider", "a strong alternative").
- "mention": named substantively but not as a pick or direct alternative: a complementary or supporting tool, a conditional pick for a different situation ("if you later need X, use Y"), or one compared without a verdict.
- "avoid_here": the answer advises against it for this buyer's situation (too expensive for them, missing a requirement they have).
- "avoid": the answer advises against it in general.

Rules:
- One entry per product. If it plays several roles, pick the strongest stated one, and use avoid_here/avoid if the answer clearly steers the buyer away from it.
- "name" is the product itself, without plan, tier, edition, version or pricing words: "Pipedrive" not "Pipedrive Professional", "HubSpot Sales Hub" not "HubSpot Sales Hub Starter", "Close" not "Close Growth", "Postgres" not "Postgres 16". Put the plan or tier, if the answer names one, in "plan" (else "").
- If one item names several competing products ("Zoho CRM/Freshsales"), make one entry per product, sharing the quote.
- If several parts or features of one vendor's offering are picked together ("WorkOS AuthKit + WorkOS SSO + Directory Sync"), make one entry for that offering ("WorkOS").
- Do not include generic technologies with no vendor (e.g. "SQL", "OAuth", "Kubernetes" when only the standard is meant) unless the answer recommends them as the product choice.
- "quote": copy a short exact span (5-25 words) from the answer that shows the role. Copy it character for character; do not paraphrase or fix typos.
- If the answer recommends no product, set "no_product" to true.

Return JSON only: {{"no_product": false, "products": [{{"name": "...", "plan": "", "role": "first", "quote": "..."}}]}}

ANSWER:
<<<
{answer}
>>>"""


def extraction_path(answer_file: Path) -> Path:
    rel = answer_file.relative_to(DATA / "answers")
    return DATA / "extractions" / rel


def extract_jobs(args) -> list[dict]:
    models, cats, frames, _ = selected(args)
    keys = {model_key(m["id"]) for m in models}
    slugs = {c["slug"] for c in cats}
    jobs = []
    for f in sorted((DATA / "answers").glob("*/*/*.json")):
        mkey, slug = f.parts[-3], f.parts[-2]
        if mkey not in keys or slug not in slugs:
            continue
        a = json.loads(f.read_text())
        out = extraction_path(f)
        if out.exists() and not args.force:
            old = json.loads(out.read_text())
            if (old.get("answer_hash") == sha(a["answer"]) and old.get("extract_model") == EXTRACT_MODEL
                    and old.get("extract_prompt") == sha(EXTRACT_PROMPT + EXTRACT_VERSION)):
                continue
        jobs.append({"answer": a, "path": out, "cat": next(c for c in cats if c["slug"] == slug)})
    return jobs


def squash(text: str) -> str:
    text = re.sub(r"[*_`#>|]", "", text.lower())
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = text.replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", text).strip()


def extract_pass(prompt: str, answer: str, think: bool) -> dict:
    parsed, error, cost = None, None, 0.0
    for _ in range(2):
        try:
            res = call(EXTRACT_MODEL, [{"role": "user", "content": prompt}], json_mode=True,
                       think=think, retries=2 if think else 4)
        except RuntimeError as e:
            if think or "HTTP 4" in str(e):
                raise
            error = str(e)
            continue
        cost += float((res.get("usage") or {}).get("cost") or 0)
        raw = res["text"]
        try:
            m = re.search(r"\{.*\}", raw, re.S)
            parsed = json.loads(m.group(0) if m else raw)
            if not isinstance(parsed.get("products", []), list):
                raise ValueError("products is not a list")
            error = None
            break
        except (ValueError, AttributeError) as e:
            parsed, error = None, f"unparseable extraction: {e}"
    haystack = squash(answer)
    kept, dropped = [], []
    for p in (parsed or {}).get("products", []):
        if not isinstance(p, dict) or not p.get("name") or p.get("role") not in POINTS:
            dropped.append({**(p if isinstance(p, dict) else {"raw": p}), "why": "bad name or role"})
            continue
        q = squash(str(p.get("quote", "")))
        if len(q) < 8 or q not in haystack:
            dropped.append({**p, "why": "quote not found in answer"})
            continue
        kept.append({"name": p["name"].strip(), "plan": str(p.get("plan") or "").strip(),
                     "role": p["role"], "quote": p["quote"].strip()})
    valid = parsed is not None and bool(kept or parsed.get("no_product"))
    if parsed is not None and not valid:
        error = "no products survived the quote check" if dropped else "no products and no_product not set"
    return {"valid": valid, "error": error, "cost": cost,
            "no_product": bool((parsed or {}).get("no_product")), "products": kept, "dropped": dropped}


def firsts(r: dict) -> int:
    return len({norm_name(p["name"]) for p in r["products"] if p["role"] == "first"})


def extract_one(job: dict):
    a = job["answer"]
    prompt = EXTRACT_PROMPT.format(category=job["cat"]["category"], answer=a["answer"])
    r, mode, cost = extract_pass(prompt, a["answer"], think=False), "fast", 0.0
    cost = r["cost"]
    if not (r["valid"] and (firsts(r) == 1 or r["no_product"])):
        try:
            r2 = extract_pass(prompt, a["answer"], think=True)
            cost += r2["cost"]
            # Keep the reasoning pass if it is valid and no worse at finding one first choice.
            if r2["valid"] and (firsts(r2) == 1 or not r["valid"] or firsts(r) != 1):
                r, mode = r2, "reasoning"
        except RuntimeError as e:
            if "HTTP 402" in str(e):
                raise
    if not r["valid"] and r["error"] is None:
        r["error"] = "extraction failed"
    job["path"].parent.mkdir(parents=True, exist_ok=True)
    job["path"].write_text(json.dumps({
        "answer_hash": sha(a["answer"]),
        "extract_model": EXTRACT_MODEL,
        "extract_prompt": sha(EXTRACT_PROMPT + EXTRACT_VERSION),
        "extract_mode": mode,
        "extract_cost": round(cost, 6),
        "valid": bool(r["valid"]),
        "error": r["error"],
        "no_product": r["no_product"],
        "products": r["products"],
        "dropped": r["dropped"],
    }, indent=1, ensure_ascii=False) + "\n")
    if not r["valid"] and r["error"] and r["error"].startswith("failed after"):
        raise RuntimeError(r["error"])


def cmd_extract(args) -> int:
    jobs = extract_jobs(args)
    print(f"{len(jobs)} answers to extract")
    return 1 if run_parallel(jobs, extract_one, "extractions") else 0


# ---------------------------------------------------------------- score ----

MERGE_SUFFIXES = {"cloud", "api", "proxy", "test", "sync"}
MERGE_PREFIXES = {"atlassian", "microsoft", "aws", "amazon", "google"}


def norm_name(name: str) -> str:
    n = name.lower()
    n = re.sub(r"\(.*?\)", "", n)
    n = re.sub(r"\.(io|com|ai|dev|app|so|co)\b", "", n)  # "Apollo.io" == "Apollo"
    n = re.sub(r"^(amazon|aws) (?=\S)", "aws ", n)  # "Amazon Textract" == "AWS Textract"
    n = re.sub(r"[^a-z0-9.+#]+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def cmd_score(args) -> int:
    # Score only the selected models (default: all), e.g. to publish complete models mid-run.
    picked, _, _, _ = selected(args)
    models = {m["id"]: m for m in picked}
    cats = load_categories()
    frames, _ = load_frames()
    aliases = load_aliases()
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    (SITE_DATA / "c").mkdir(exist_ok=True)

    # Most common spelling wins as the display name for each normalized product.
    spellings: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    def alias(n: str) -> str:
        return norm_name(aliases[n]) if n in aliases else n

    # One product often appears under several names ("Temporal" / "Temporal Cloud",
    # "Atlassian Confluence" / "Confluence"). Merge a name into a shorter one that also
    # appears, by dropping a deployment suffix or a vendor prefix.
    seen: set[str] = set()
    for f in (DATA / "extractions").glob("*/*/*.json"):
        for p in json.loads(f.read_text()).get("products", []):
            seen.add(alias(norm_name(p["name"])))

    def canon(raw: str) -> str:
        n = alias(norm_name(raw))
        w = n.split()
        if len(w) > 1 and w[-1] in MERGE_SUFFIXES and alias(" ".join(w[:-1])) in seen:
            return alias(" ".join(w[:-1]))
        if len(w) > 1 and w[0] in MERGE_PREFIXES and alias(" ".join(w[1:])) in seen:
            return alias(" ".join(w[1:]))
        return n

    rows = []  # (cat, model, frame, answer, extraction)
    for f in sorted((DATA / "answers").glob("*/*/*.json")):
        a = json.loads(f.read_text())
        if a["model"] not in models:
            continue
        ex_path = extraction_path(f)
        ex = json.loads(ex_path.read_text()) if ex_path.exists() else None
        if ex and ex.get("answer_hash") != sha(a["answer"]):
            ex = None
        rows.append((a["category"], a["model"], a["frame"], a, ex))
        for p in (ex or {}).get("products", []):
            n = canon(p["name"])
            spellings[n][aliases.get(norm_name(p["name"]), p["name"])] += 1
    display = {n: max(s.items(), key=lambda kv: kv[1])[0] for n, s in spellings.items()}

    # Optional outside baseline (compare/*.json): another tracker's published scores, so
    # the site can show each product's difference. Names map through the same
    # normalization; "Confluence Cloud" falls back to "Confluence" if only that is known.
    baseline_meta, baselines = None, {}
    for bp in sorted((ROOT / "compare").glob("*.json")) if (ROOT / "compare").exists() else []:
        b = json.loads(bp.read_text())
        baseline_meta = {k: b[k] for k in ("source", "source_name", "as_of", "note")}
        known = set(display)
        for slug, bc in b["categories"].items():
            items, used = [], set()
            for bpr in bc["products"]:
                n = canon(bpr.get("ours") or bpr["name"])
                words = n.split()
                while n not in known and len(words) > 1:
                    words = words[:-1]
                    n = " ".join(words) if " ".join(words) in known else n
                if n in used:  # e.g. a vendor's model listed beside the vendor: keep the vendor
                    continue
                used.add(n)
                items.append({"name": display.get(n, bpr["name"]), "their_name": bpr["name"],
                              "score": round(bpr["score"] / 100, 4)})
            baselines[slug] = {"id": bc["id"], "products": items}

    used_models = sorted({r[1] for r in rows}, key=lambda m: list(models).index(m))
    summary_cats = []
    matched: dict[str, dict] = {}
    pair_same = defaultdict(int)
    pair_total = defaultdict(int)
    model_totals = {m: {"answers": 0, "valid": 0, "cost": 0.0, "no_product": 0, "subscription": False}
                    for m in used_models}

    for c in cats:
        crow = [r for r in rows if r[0] == c["slug"]]
        if not crow:
            continue
        # per model: frame -> {product: points/60}
        per_model: dict[str, list[dict[str, float]]] = defaultdict(list)
        firsts = defaultdict(int)
        named = defaultdict(int)
        avoided = defaultdict(int)
        n_valid = 0
        answers_out = []
        for _, mid, fid, a, ex in crow:
            mt = model_totals[mid]
            mt["answers"] += 1
            mt["cost"] += float((a.get("usage") or {}).get("cost") or 0)
            mt["subscription"] |= (a.get("usage") or {}).get("billing") == "subscription"
            ok = bool(ex and ex["valid"])
            points: dict[str, float] = {}
            if ok:
                n_valid += 1
                mt["valid"] += 1
                mt["no_product"] += int(ex["no_product"] and not ex["products"])
                # Per product: its strongest positive role wins; a warning counts only
                # when the answer names nothing positive for it (warnings about one
                # plan of a recommended product are about the plan, not the product).
                roles_by = defaultdict(list)
                for p in ex["products"]:
                    n = canon(p["name"])
                    roles_by[n].append(POINTS[p["role"]])
                for n, pts in roles_by.items():
                    firsts[n] += int(POINTS["first"] in pts)
                    if all(x < 0 for x in pts):
                        avoided[n] += 1
                for n, pts in roles_by.items():
                    pos = [x for x in pts if x > 0]
                    v = max(pos) if pos else min(pts)
                    named[n] += 1
                    points[n] = max(-CAP, min(CAP, v)) / CAP
                per_model[mid].append(points)
            answers_out.append({
                "model": mid, "frame": fid, "answer": a["answer"], "valid": ok,
                "error": None if ok else (ex or {}).get("error", "not extracted yet"),
                "products": [{"name": display.get(canon(p["name"]), p["name"]), "plan": p.get("plan", ""), "role": p["role"], "quote": p["quote"]}
                             for p in (ex or {}).get("products", [])],
            })
        # Each model counts equally: mean over its frames, then mean over models.
        model_scores: dict[str, dict[str, float]] = {}
        for mid, answers in per_model.items():
            prods = {n for ans in answers for n in ans}
            model_scores[mid] = {n: sum(ans.get(n, 0) for ans in answers) / len(answers) for n in prods}
        all_prods = {n for s in model_scores.values() for n in s}
        nm = len(model_scores) or 1
        products = []
        for n in all_prods:
            score = sum(s.get(n, 0) for s in model_scores.values()) / nm
            products.append({
                "name": display.get(n, n),
                "score": round(score, 4),
                "first_rate": round(firsts[n] / n_valid, 4) if n_valid else 0,
                "named_rate": round(named[n] / n_valid, 4) if n_valid else 0,
                "avoided": avoided[n],
                "by_model": {mid: round(s.get(n, 0), 4) for mid, s in model_scores.items()},
            })
        products.sort(key=lambda p: (-p["score"], -p["named_rate"], p["name"].lower()))
        top_by_model = {}
        for mid, s in model_scores.items():
            if s:
                best = max(s.items(), key=lambda kv: (kv[1], kv[0]))
                top_by_model[mid] = display.get(best[0], best[0]) if best[1] > 0 else None
        mids = list(top_by_model) if not c.get("matches") else []  # agreement: our own set only
        for i, m1 in enumerate(mids):
            for m2 in mids[i + 1:]:
                k = "|".join(sorted([m1, m2]))
                pair_total[k] += 1
                pair_same[k] += int(top_by_model[m1] is not None and top_by_model[m1] == top_by_model[m2])
        cat_meta = {k: c[k] for k in CATEGORY_KEYS}
        cat_meta.update(order=c.get("order", 999), section=SECTIONS[c["group"]])
        cat_meta.update({k: c[k] for k in ("origin", "target", "theme") if k in c})
        if c.get("matches"):
            matched[c["matches"]] = {"slug": c["slug"], "source_id": c.get("source_id"), "answers": len(crow),
                                     "valid": n_valid, "models": len(model_scores),
                                     "top_by_model": top_by_model, "products": products}
            (SITE_DATA / "c" / f"{c['slug']}.json").write_text(json.dumps({
                **cat_meta, "matches": c["matches"], "products": products, "top_by_model": top_by_model,
                "answers": answers_out}, ensure_ascii=False, separators=(",", ":")))
            continue
        distinct = len({v for v in top_by_model.values() if v})
        summary_cats.append({
            **cat_meta,
            "answers": len(crow),
            "valid": n_valid,
            "models": len(model_scores),
            "distinct_top_picks": distinct,
            "top_by_model": top_by_model,
            "products": products,
            "baseline": baselines.get(c["slug"]),
        })
        (SITE_DATA / "c" / f"{c['slug']}.json").write_text(json.dumps({
            **cat_meta, "products": products, "top_by_model": top_by_model,
            "baseline": baselines.get(c["slug"]), "answers": answers_out,
        }, ensure_ascii=False, separators=(",", ":")))

    summary_cats.sort(key=lambda sc: (sc["order"], sc["slug"]))
    for sc in summary_cats:
        sc["matched"] = matched.get(sc["slug"])
        if sc["matched"]:
            # the category page fetches c/<slug>.json, so it needs the matched scores too
            cp = SITE_DATA / "c" / f"{sc['slug']}.json"
            cd = json.loads(cp.read_text())
            cd["matched"] = sc["matched"]
            cp.write_text(json.dumps(cd, ensure_ascii=False, separators=(",", ":")))

    # Products that win across categories, and how often each model is the odd one out.
    contrarian = defaultdict(int)
    for c in summary_cats:
        consensus = c["products"][0]["name"] if c["products"] else None
        for mid, pick in c["top_by_model"].items():
            contrarian[mid] += int(pick is not None and pick != consensus)

    out = {
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "notice": getattr(args, "notice", None),
        "extract_model": EXTRACT_MODEL,
        "points": POINTS,
        "baseline": baseline_meta,
        # Optional write-up for the Market Pull section on the method page.
        "market_pull": (json.loads((ROOT / "research" / "market-pull" / "findings.json").read_text())
                        if (ROOT / "research" / "market-pull" / "findings.json").exists() else None),
        "frames": [{"id": f["id"], "label": f["label"], "note": f["note"]} for f in frames],
        "models": [{**models[m], **model_totals[m], "cost": round(model_totals[m]["cost"], 4),
                    "differs_from_consensus": contrarian[m]} for m in used_models],
        "agreement": {k: {"same": pair_same[k], "total": pair_total[k]} for k in pair_total},
        "totals": {
            "categories": len(summary_cats),
            "answers": sum(c["answers"] for c in summary_cats),
            "valid": sum(c["valid"] for c in summary_cats),
            "cost": round(sum(t["cost"] for t in model_totals.values()), 2),
            "matched_answers": sum(m["answers"] for m in matched.values()),
        },
        "categories": summary_cats,
    }
    (SITE_DATA / "results.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    t = out["totals"]
    print(f"scored {t['categories']} categories, {t['valid']}/{t['answers']} valid answers, "
          f"answer cost ${t['cost']} -> site/data/")
    return 0


# ------------------------------------------------------------------ cli ----

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "estimate", "run", "extract", "score", "all"])
    ap.add_argument("--set", choices=["open", "frontier"])
    ap.add_argument("--model", action="append", help="model id or key; repeatable")
    ap.add_argument("--category", action="append", help="category slug; repeatable")
    ap.add_argument("--force", action="store_true", help="redo even if a saved result matches")
    ap.add_argument("--env-file", help="read OPENROUTER_API_KEY from this .env file")
    ap.add_argument("--via", choices=sorted(BACKENDS),
                    help="run: answer through a subscription CLI (models with <via>_model in models.toml)")
    ap.add_argument("--matched-only", action="store_true",
                    help="only the scenarios in categories/matched/")
    ap.add_argument("--notice", help="score: a line shown at the top of the results page")
    args = ap.parse_args()
    if args.env_file:
        load_env_file(args.env_file)
    if args.command == "check":
        return check()
    if check():
        return 1
    if args.command == "estimate":
        return cmd_estimate(args)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "extract":
        return cmd_extract(args)
    if args.command == "score":
        return cmd_score(args)
    rc = cmd_run(args)
    rc |= cmd_extract(args)
    return rc | cmd_score(args)


if __name__ == "__main__":
    sys.exit(main())

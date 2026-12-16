# Open AEO

**When you ask an AI what to buy, what does it recommend?**

Live results: **[ai.rhyslindmark.com/aeo](https://ai.rhyslindmark.com/aeo/)**. The site is for reading the findings; this repo is for checking or extending them.

AEO is *answer engine optimization*: how products show up in AI answers. This repo is an
open, rerunnable study of it. For each category we describe one realistic buyer situation
(no product named), ask it six different ways to a set of open-weight and frontier models,
and record which products each answer picks first, offers as alternatives, mentions, or warns
against. Every question, raw answer, extraction and score is in this repo.

It's an open take on the question Latent Space asked with its
[Frontier AEO tracker](https://aeo.latent.space/), built so anyone can add a category or a
model and rerun it.

## What's here

| Path | What it is |
| --- | --- |
| `categories/*.toml` | One buyer scenario per category. **The easiest place to contribute.** `order` sets its place on the home page; `archived = true` keeps a category and its answers in the repo but off the site and out of scoring. Market Pull categories also set `origin = "market-pull"`, the `target` startup they were written from, and a `theme`. |
| `research/market-pull/` | How the Market Pull questions were made: the startups and sources (`startups.json`), the blind reviewer's verdicts (`blind_review.json`), the cheap-model test (`cheap_test.json`) and the write-up shown on the method page (`findings.json`). |
| `frames.toml` | The six phrasings every scenario is asked in. |
| `models.toml` | Which models answer, by OpenRouter id, in two sets: `open` and `frontier`. |
| `aliases.toml` | Spelling variants merged into one product. |
| `aeo.py` | The whole pipeline: run, extract, score. Python 3.11+, standard library only. |
| `data/answers/` | Every raw answer, with its prompt, model, provider and cost. |
| `data/extractions/` | Products, roles and supporting quotes pulled from each answer. |
| `site/` | The static results page (plain HTML/JS/CSS). `site/data/` is generated. |
| `scripts/build_pages.py` | Writes one HTML file per clean path (`/aeo/<slug>`, `/aeo/method`, …) with its own title and social tags, plus `sitemap.xml`. `scripts/publish.sh` runs it. |
| `research/why.py` | The "why tools win" study behind [/aeo/why](https://ai.rhyslindmark.com/aeo/why): codes the reasons in every answer into themes, checks public product signals, and tests them on held-out categories. |
| `data/reasons/` | The coded reasons for each answer's picks, alternatives and warnings. |
| `research/why/` | Product facts with sources (`facts_*.json`), our script checks (`signals.json`), mover research and the write-up text. |

## Run it

```bash
python3 aeo.py check                 # validate scenarios, frames, models
python3 aeo.py estimate --set open   # what a run would cost
export OPENROUTER_API_KEY=...        # https://openrouter.ai/keys
python3 aeo.py all --set open        # ask, extract, score
```

The first open-weight run (1,871 answers) cost about $36 for answers, over half of it Kimi K3,
which writes long answers; `estimate` underestimates models like that. Extraction cost $0.59.

Answers and extractions are cached by prompt hash, so a rerun only pays for what is new:
add a category and only that category is asked; reword a frame and only that frame is re-asked.
Filter any command with `--set open|frontier`, `--model <id>` or `--category <slug>`.

Have a Claude subscription? `python3 aeo.py run --set frontier --via claude-code` answers the
Claude models through Claude Code (`claude -p`, tools and memory off) instead of paying per token.

`compare/` holds another tracker's published scores (Latent Space, Sep 2026) for the categories
both cover; the site shows each product's change from them. So that the comparison asks the same
question, `categories/matched/` restates each of their buyer scenarios in our format (their facts,
our words). Those are scored separately and used only for the comparison; run just them with
`--matched-only`.

View the page locally:

```bash
cd site && python3 -m http.server 8000   # then open http://localhost:8000
```

## How scoring works

1. A cheap open-weight model (`EXTRACT_MODEL` in `aeo.py`) lists each product an answer names,
   its role, and an exact quote supporting that role. It runs with reasoning off; answers where
   that pass doesn't find exactly one first choice get a second pass with reasoning on.
2. Each quote is checked against the answer text. Products whose quote isn't found are dropped,
   and an answer with nothing left isn't scored.
3. Points per role: first choice 60, alternative 25, mention 15, warned against for this buyer
   -25, warned against in general -60. A product's total in one answer is capped at ±60, then
   divided by 60.
4. A model's score for a product is its mean over that model's answers in the category. The
   overall score is the mean over models, so each model counts equally.

Models are called with default settings, no system prompt and no web search, so answers reflect
what each model knows rather than what it found that day.

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md). The short version: copy a file in `categories/`,
describe a real buying decision without naming any product, open a pull request. CI runs
`python3 aeo.py check` and the tests. A maintainer runs the models and publishes the results.

## License

Code: MIT. Scenarios, answers and results: CC BY 4.0. See [LICENSE](LICENSE).

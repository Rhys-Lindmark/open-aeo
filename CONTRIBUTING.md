# Contributing

Thanks for helping. Most useful contributions, roughly in order:

## 1. Add a category

Copy any file in `categories/` to `categories/<new-slug>.toml` and edit it:

```toml
slug = "new-slug"                 # same as the filename
name = "Short display name"
group = "Developer tools"         # Developer tools | AI infrastructure | Business software | Personal
category = "singular noun phrase" # used in "Which {category} should we use?"
headline = "Which X gets recommended?"
buyer = "Who is buying: team size, stage, stack."
need = "what they need to do, as a sentence fragment after 'They need to'."
requirements = ["3 to 5 concrete must-haves"]
constraints = ["1 to 3 limits: budget, compliance, hosting"]
```

Rules that keep the study fair:

- **Never name a product, vendor or brand** in a scenario. Generic tech is fine
  (Postgres-compatible, React, SOC 2). Naming products primes the models.
- Describe a decision a real buyer faces, where several products genuinely compete.
- Be concrete: team size, budget, stack. Vague scenarios get vague answers.

Run `python3 aeo.py check` before opening the pull request.

## 2. Add a model

Add an entry to `models.toml` with its [OpenRouter](https://openrouter.ai/models) id, a
display name, the maker, and `set = "open"` (open weights) or `"frontier"`.

## 3. Fix a merge or a mislabel

- Two spellings of one product showing as separate rows: add them to `aliases.toml`.
- An extracted role looks wrong: open an issue with the category, model and phrasing. Each
  answer on the site shows its extracted roles beside the highlighted quotes.

## 4. Improve the method

Changes to `frames.toml`, the extraction prompt or scoring in `aeo.py` change results for
everything, so open an issue first to discuss. Keep `aeo.py` standard-library only, and add a
test in `tests/` for scoring changes.

## Running the models

Running costs money, so maintainers run `python3 aeo.py all` and commit `data/` after
merging. You can run it yourself with your own OpenRouter key: `python3 aeo.py estimate`
first to see the cost.

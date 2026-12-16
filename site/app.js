// Open AEO results viewer. Plain JS, no build step. Reads data/results.json
// (summary) and data/c/<slug>.json (answers for one category) on demand.
(() => {
  const app = document.getElementById('app');
  const REPO = 'https://github.com/Rhys-Lindmark/open-aeo';
  // Not document.title: on a deep link that is the landing page's own title.
  const BASE_TITLE = 'What does AI recommend?';
  // Same titles as the static pages that scripts/build_pages.py writes.
  const PAGE_TITLES = { method: 'Method', models: 'Models', products: 'Products', 'latent-space': 'Compared with Latent Space', why: 'Why tools win in AI answers' };
  const state = { data: null, cats: {}, set: localStorage.getItem('aeo-set') || 'all', group: 'All', q: '' };

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const pct = (x) => `${(x * 100).toFixed(1)}%`;
  const pct0 = (x) => `${Math.round(x * 100)}%`;
  // Difference from an outside baseline (another tracker's published scores), in points.
  const baseMap = (c) => (c.baseline ? Object.fromEntries(c.baseline.products.map((b) => [b.name, b.score])) : null);
  const baseLabel = () => (state.data.baseline ? `${state.data.baseline.source_name}, ${state.data.baseline.as_of}` : '');
  const delta = (s, b, matched = false) => {
    if (b === undefined || b === null) return '';
    const v = (s - b) * 100;
    const cls = Math.abs(v) < 0.5 ? 'flat' : v > 0 ? 'up' : 'down';
    const title = `${matched ? 'Same question: ' : ''}${(s * 100).toFixed(1)}% here vs ${(b * 100).toFixed(1)}% in ${baseLabel()}`;
    return `<span class="delta ${cls}" title="${esc(title)}">${v > 0 ? '+' : v < 0 ? '−' : '±'}${Math.abs(v).toFixed(1)}%</span>`;
  };
  const ROLE = { first: 'first choice', alternative: 'alternative', mention: 'mention', avoid_here: 'avoid here', avoid: 'avoid' };

  async function load() {
    const r = await fetch('data/results.json', { cache: 'no-cache' });
    if (!r.ok) throw new Error('no results yet');
    state.data = await r.json();
    state.modelById = Object.fromEntries(state.data.models.map((m) => [m.id, m]));
  }

  async function loadCat(slug) {
    if (!state.cats[slug]) {
      const r = await fetch(`data/c/${encodeURIComponent(slug)}.json`, { cache: 'no-cache' });
      if (!r.ok) throw new Error('category not found');
      state.cats[slug] = await r.json();
    }
    return state.cats[slug];
  }

  // ---------------------------------------------------------- model sets --
  const sets = () => {
    const have = new Set(state.data.models.map((m) => m.set));
    return ['all', ...['open', 'frontier'].filter((s) => have.has(s))];
  };
  const activeModels = () => state.data.models.filter((m) => state.set === 'all' || m.set === state.set).map((m) => m.id);
  const setLabel = { all: 'All models', open: 'Open-weight', frontier: 'Frontier' };

  // Re-score a category's products for the selected models: each model counts equally.
  function rescore(products, models) {
    const ms = models.filter((m) => products.some((p) => m in p.by_model));
    const out = products.map((p) => ({
      ...p,
      s: ms.length ? ms.reduce((a, m) => a + (p.by_model[m] || 0), 0) / ms.length : 0,
    }));
    out.sort((a, b) => b.s - a.s || b.named_rate - a.named_rate || a.name.localeCompare(b.name));
    return { products: out, models: ms };
  }

  function setPicker() {
    const ss = sets();
    if (ss.length < 3) return '';
    return `<div class="chips" role="group" aria-label="Models">${ss.map((s) =>
      `<button class="chip ${s === state.set ? 'on' : ''}" data-set="${s}">${setLabel[s]}</button>`).join('')}</div>`;
  }

  function bindSetPicker() {
    app.querySelectorAll('[data-set]').forEach((b) => b.addEventListener('click', () => {
      state.set = b.dataset.set;
      localStorage.setItem('aeo-set', state.set);
      route();
    }));
  }

  // Our scores to set against the baseline: from the matched scenario (the other tracker's
  // buyer question, restated) when we ran one for these models, else our own scenario.
  function cmpScores(c, models) {
    if (c.matched) {
      const r = rescore(c.matched.products, models);
      if (r.models.length) return { map: Object.fromEntries(r.products.map((p) => [p.name, p.s])), matched: true, models: r.models };
    }
    return { map: Object.fromEntries(rescore(c.products, models).products.map((p) => [p.name, p.s])), matched: false, models: [] };
  }

  function rankList(products, n = 3, base = null, cmp = null) {
    const max = Math.max(0.0001, ...products.slice(0, n).map((p) => Math.abs(p.s)));
    return `<ol class="rank ${base ? 'with-delta' : ''}">${products.slice(0, n).map((p, i) => `
      <li><span class="pos">${i + 1}</span>
        <span class="barwrap">${esc(p.name)}<span class="bar ${p.s < 0 ? 'neg' : ''}" style="width:${(Math.abs(p.s) / max) * 100}%"></span></span>
        <span class="val">${pct(p.s)}</span>${base ? `<span class="dv">${delta(cmp ? cmp.map[p.name] || 0 : p.s, base[p.name], cmp && cmp.matched)}</span>` : ''}</li>`).join('')}</ol>`;
  }

  // Biggest moves against the baseline, over the products it lists (ours is 0 if never named).
  function moves(scored) {
    const out = [];
    for (const { c, cmp } of scored) {
      if (!c.baseline) continue;
      const ours = cmp.map;
      for (const b of c.baseline.products) out.push({ c, matched: cmp.matched, name: b.name, s: ours[b.name] || 0, b: b.score, d: (ours[b.name] || 0) - b.score });
    }
    return out;
  }

  // Categories arrive sorted by their `order` field; split them into home page sections.
  function sections(items) {
    const out = [];
    for (const it of items) {
      const name = it.c.section || 'Categories';
      let sec = out.find((x) => x[0] === name);
      if (!sec) out.push((sec = [name, []]));
      sec[1].push(it);
    }
    return out;
  }

  const fmtMonth = (iso) => new Date(`${iso}T12:00:00Z`).toLocaleDateString('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' });

  // Strongest consensus and most contested categories, for the selected models.
  function findingsHtml(scored) {
    const d = state.data;
    const lead = scored.filter((x) => x.products.length > 1).map((x) => ({ ...x, gap: x.products[0].s - x.products[1].s }));
    const strongest = [...lead].sort((a, b) => b.gap - a.gap).slice(0, 4);
    const contested = [...lead].sort((a, b) => a.gap - b.gap).slice(0, 4);
    const finding = (x) => `<li><a href="${esc(x.c.slug)}">${esc(x.c.name)}</a>: ${esc(x.products[0].name)} ${pct0(x.products[0].s)}, ${esc(x.products[1].name)} ${pct0(x.products[1].s)}</li>`;
    return `
      <ul class="stats">
        <li><b>${d.totals.categories}</b><span>categories</span></li>
        <li><b>${d.models.length}</b><span>models</span></li>
        <li><b>${d.frames.length}</b><span>phrasings each</span></li>
        <li><b>${d.totals.valid.toLocaleString()}</b><span>scored answers</span></li>
      </ul>
      <div class="grid" style="margin-top:1.5rem">
        <div><h3>Clearest favorites</h3><ul class="small">${strongest.map(finding).join('')}</ul></div>
        <div><h3>Closest races</h3><ul class="small">${contested.map(finding).join('')}</ul></div>
      </div>`;
  }

  const scoredAll = () => {
    const models = activeModels();
    return state.data.categories.map((c) => ({ c, ...rescore(c.products, models), cmp: cmpScores(c, models) }));
  };

  // ----------------------------------------------------------------- why --
  async function loadWhy() {
    if (state.why !== undefined) return state.why;
    try {
      const r = await fetch('data/why.json', { cache: 'no-cache' });
      state.why = r.ok ? await r.json() : null;
    } catch { state.why = null; }
    return state.why;
  }
  const pts = (x) => `${x > 0 ? '+' : x < 0 ? '−' : ''}${Math.abs(x * 100).toFixed(0)}`;
  const tag = (m) => `<span class="evidence ${m.evidence === 'shown' ? 'shown' : 'plausible'}">${m.evidence === 'shown' ? 'Seen in our data' : 'Plausible, not shown'}</span>`;

  function whyTeaser(w) {
    if (!w || !w.headlines) return '';
    return `
      <hr class="divider"><h2 class="section">Why tools win, and how to gain share</h2>
      <ol class="headlines">${w.headlines.map((h) => `<li>${h}</li>`).join('')}</ol>
      <p><a href="why">Read the full write-up</a>: what the models say, which public signals go with winning, and what moved since September.</p>`;
  }

  async function why() {
    const w = await loadWhy();
    if (!w) { app.innerHTML = '<div class="empty"><h3>Not published yet</h3><p>The write-up appears once the analysis has run.</p></div>'; return; }
    const th = w.themes;
    const themeTable = (sec) => {
      const t = th.sections[sec];
      if (!t) return '';
      return `<h3>${esc(sec)}</h3>
        <p class="small muted">${t.n.first.toLocaleString()} first choices, ${t.n.alternative.toLocaleString()} alternatives, ${t.n.warned.toLocaleString()} warnings.</p>
        <div class="scroll"><table class="data">
          <thead><tr><th>Reason the answer gives</th><th>Given for first choices</th><th>Given for alternatives</th><th>Share of all reasons: first vs alternative</th><th>Models agreeing</th><th>Cited against warned products</th></tr></thead>
          <tbody>${t.rows.map((r) => `<tr><td>${esc(r.label)}</td><td>${pct0(r.pro_first)}</td><td>${pct0(r.pro_alt)}</td>
            <td class="${r.mix_edge > 0.01 ? 'up' : r.mix_edge < -0.01 ? 'down' : ''}">${pct(r.mix_first)} vs ${pct(r.mix_alt)}</td><td>${r.mix_agree}/${w.models}</td>
            <td>${r.con_warned == null ? '–' : pct0(r.con_warned)}</td></tr>`).join('')}</tbody>
        </table></div>`;
    };
    const eff = w.signals.effects;
    const sigRows = Object.entries(eff).map(([k, e]) => e.kind === 'binary'
      ? `<tr><td>${esc(e.label)}</td><td>${e.n_with} / ${e.n_without}</td><td>${pct0(e.mean_with)} vs ${pct0(e.mean_without)}</td>
          <td class="${e.ci90[0] > 0 ? 'up' : e.ci90[1] < 0 ? 'down' : ''}">${pts(e.within_diff)} <span class="muted small">(${pts(e.ci90[0])} to ${pts(e.ci90[1])})</span></td>
          <td>${e.leaders_with == null ? '–' : `${pct0(e.leaders_with)} vs ${pct0(e.others_with)}`}</td></tr>`
      : `<tr><td>${esc(e.label)}</td><td>${e.n}</td><td>–</td><td class="${e.ci90[0] > 0 ? 'up' : e.ci90[1] < 0 ? 'down' : ''}">r = ${e.within_r.toFixed(2)} <span class="muted small">(${e.ci90[0].toFixed(2)} to ${e.ci90[1].toFixed(2)})</span></td><td>–</td></tr>`).join('');
    const h = w.holdout;
    const mover = (m) => `<li><b>${esc(m.name)}</b> <span class="muted">in ${esc(m.cat_name.toLowerCase())}</span>: ${pct0(m.before)} → ${pct0(m.after)} ${delta(m.after, m.before, true)}
        <div class="small">${m.mentions ? `What our models say: ${m.top_pros.length ? `for it, ${m.top_pros.map((t) => esc(w.coding.themes[t].toLowerCase())).join(', ')}` : 'no reasons for it'}${m.top_cons.length ? `; against it, ${m.top_cons.map((t) => esc(w.coding.themes[t].toLowerCase())).join(', ')}` : ''}.${m.quote ? ` <q>${esc(m.quote)}</q>` : ''}` : 'Not named in any answer to this question.'}</div>
        <div class="small">${!m.researched ? 'Not researched for events.' : `${m.events.length ? `Events: ${m.events.slice(0, 3).map((e) => `${esc(e.date)}, ${esc(e.what)} (<a href="${esc(e.source)}">source</a>)`).join('; ')}.` : 'No dated event found.'} ${m.possible_link && m.confidence !== 'low' ? `Possible link: ${esc(m.possible_link)}.` : '<b>Cause: unclear.</b>'}`}</div></li>`;
    const losers = w.movers.filter((m) => m.delta < 0).slice(0, 8);
    const gainers = w.movers.filter((m) => m.delta > 0).reverse().slice(0, 8);
    const ag = w.agreement;
    app.innerHTML = `
      <h1>Why tools win, and how to gain share</h1>
      <p class="lede">${esc(w.lede || '')}</p>
      ${w.headlines ? `<h2>Headline findings</h2><ol class="headlines">${w.headlines.map((x) => `<li>${x}</li>`).join('')}</ol>` : ''}
      ${w.moves ? `<h2>What a dev-tools startup could do</h2><ol class="moves">${w.moves.map((m) => `<li><b>${esc(m.title)}</b> ${tag(m)}<br>${m.text}</li>`).join('')}</ol>` : ''}

      <h2>1. What the models themselves say</h2>
      <p>Each answer explains its picks. We coded those reasons in every scored answer (${th.items.toLocaleString()} product mentions with a role) into ${Object.keys(w.coding.themes).length} themes, using ${esc(w.coding.model)}. First choices get longer explanations (about ${th.sections['Dev tools'].reasons_per_item.first} reasons each in Dev tools, against ${th.sections['Dev tools'].reasons_per_item.alternative} for an alternative), so nearly every reason is given more often for them. The column to read is the <em>share of all reasons</em>: what a winning pick is praised for, compared with what an alternative is praised for. Green rows weigh more for winners, red rows for alternatives; “models agreeing” counts the models whose answers lean the same way.</p>
      ${themeTable('Dev tools')}${themeTable('Business software')}
      <p class="small muted">Checks: ${pct0(th.quote_ok)} of coded reasons came with a quote found word-for-word in the answer.${ag ? ` A second model (${esc(ag.second_model)}) re-coded ${ag.answers} random answers; agreement per theme (Cohen's kappa) ranged from ${Math.min(...Object.values(ag.themes).map((t) => t.kappa)).toFixed(2)} to ${Math.max(...Object.values(ag.themes).map((t) => t.kappa)).toFixed(2)}, so read small differences with care.` : ''} Coding cost $${th.cost.toFixed(2)}.</p>

      <h2>2. Outside signals vs score (Dev tools)</h2>
      <p>For the top five products in each of the ${w.signals.categories} Dev tools categories (${w.signals.products} products), we collected public signals: whether the docs publish <code>llms.txt</code>, an official MCP server, a free plan, an open-source core, GitHub stars, and age. The comparison is <em>within each category's shortlist</em>: a product's score minus its category's average, so a crowded category doesn't skew it. Brackets show a 90% interval from resampling categories. This is correlation in a small sample, not cause.</p>
      <div class="scroll"><table class="data"><thead><tr><th>Signal</th><th>Products with / without</th><th>Average score with vs without</th><th>Within-category difference</th><th>Leaders with it vs others</th></tr></thead><tbody>${sigRows}</tbody></table></div>

      <h2>3. The movers since September</h2>
      <p>Biggest changes from Latent Space's September 2026 tracker, on the same buyer question. The models differ between the two measurements, so part of any change is the model set, not the product. Events are dated and sourced; where none plainly explains a move, we say so.</p>
      <div class="grid"><div><h3>Losing</h3><ul class="movers">${losers.map(mover).join('')}</ul></div><div><h3>Gaining</h3><ul class="movers">${gainers.map(mover).join('')}</ul></div></div>

      <h2>4. Outside check: do the signals predict the leader?</h2>
      ${h ? `<p>We fit the signals on a random half of the Dev tools categories and asked them to pick the leader from each shortlist in the other half, ${h.splits} times. They picked the leader in <b>${pct0(h.hit_rate)}</b> of held-out categories (90% of splits between ${pct0(h.range90[0])} and ${pct0(h.range90[1])}), against ${pct0(h.chance)} by chance, ${pct0(h.most_stars)} for “most GitHub stars” and ${pct0(h.oldest)} for “oldest”. On the half they were fit on, they scored ${pct0(h.train_hit_rate)}.</p>
      ${w.holdout_note ? `<p>${w.holdout_note}</p>` : ''}` : ''}

      <h2>Method and data</h2>
      <p class="small">Code: <a href="${REPO}/blob/main/research/why.py">research/why.py</a>. Coded reasons: <a href="${REPO}/tree/main/data/reasons">data/reasons</a>. Product facts with sources and our checks: <a href="${REPO}/blob/main/research/why/signals.json">research/why/signals.json</a>. Mover research: <a href="${REPO}/blob/main/research/why/movers.json">research/why/movers.json</a>. ${esc(w.method_note || '')}</p>`;
  }

  // -------------------------------------------------------- latent space --
  function latentSpace() {
    const d = state.data;
    if (!d.baseline) { app.innerHTML = '<p class="muted">No comparison data.</p>'; return; }
    const mv = moves(scoredAll());
    const gainers = [...mv].sort((a, b) => b.d - a.d).slice(0, 10);
    const losers = [...mv].sort((a, b) => a.d - b.d).slice(0, 10);
    const move = (x) => `<li><a href="${esc(x.c.slug)}">${esc(x.name)}</a> <span class="muted">in ${esc(x.c.name.toLowerCase())}</span>: ${pct0(x.b)} → ${pct0(x.s)} ${delta(x.s, x.b, x.matched)}</li>`;
    app.innerHTML = `
      <h1>Compared with Latent Space</h1>
      <p class="lede">Change from the <a href="${esc(d.baseline.source)}">${esc(baseLabel())}</a> in the ${new Set(mv.map((x) => x.c.slug)).size} categories both trackers cover, for the products it ranked.</p>
      <p class="small muted">To compare like with like, the +/- uses answers to Latent Space's own buyer question, restated in our format and asked separately from our scenarios; the models still differ from theirs, so read a change as a direction, not a measurement. <a href="method">Method</a>.</p>
      <div class="controls">${setPicker()}</div>
      <div class="grid">
        <div><h3>Gaining</h3><ul class="small">${gainers.map(move).join('')}</ul></div>
        <div><h3>Losing</h3><ul class="small">${losers.map(move).join('')}</ul></div>
      </div>`;
    bindSetPicker();
  }

  // ---------------------------------------------------------------- home --
  function home() {
    const d = state.data;
    const models = activeModels();
    const groups = ['All', ...new Set(d.categories.map((c) => c.group))];
    const scored = d.categories.map((c) => ({ c, ...rescore(c.products, models), cmp: cmpScores(c, models) }));
    const q = state.q.trim().toLowerCase();
    const shown = scored.filter(({ c, products }) =>
      (state.group === 'All' || c.group === state.group) &&
      (!q || c.name.toLowerCase().includes(q) || products.slice(0, 8).some((p) => p.name.toLowerCase().includes(q))));

    const ls = d.baseline ? `<a href="${esc(d.baseline.source)}">Latent Space AEO</a>` : '';
    app.innerHTML = `
      ${d.notice ? `<p class="notice">${esc(d.notice)}</p>` : ''}
      <h1>What does AI recommend?</h1>
      <p class="muted small sub"><a href="method">How scoring works</a>${ls ? ` · Inspired by ${ls}. <a href="latent-space">+/- shows the change from Latent Space</a>, ${esc(fmtMonth(d.baseline.as_of))}.` : ''}</p>
      <div class="controls">
        <input type="search" id="q" placeholder="Find a category or product" value="${esc(state.q)}" aria-label="Search">
        <select id="group" aria-label="Group">${groups.map((g) => `<option ${g === state.group ? 'selected' : ''}>${esc(g)}</option>`).join('')}</select>
        ${setPicker()}
      </div>
      ${shown.length ? sections(shown).map(([name, items], i) => `
        ${i ? '<hr class="divider">' : ''}<h2 class="section">${esc(name)}</h2>
        <div class="grid">${items.map(({ c, products, models: ms, cmp }) => `
        <a class="card" href="${esc(c.slug)}">
          <h3>${esc(c.headline)}</h3>
          ${rankList(products, 3, baseMap(c), cmp)}
        </a>`).join('')}</div>`).join('') : '<p class="muted">No matches.</p>'}
      <div id="why-teaser"></div>`;
    loadWhy().then((w) => { const el = app.querySelector('#why-teaser'); if (el) el.innerHTML = whyTeaser(w); });

    const qi = app.querySelector('#q');
    qi.addEventListener('input', () => { state.q = qi.value; const pos = qi.selectionStart; home(); const n = app.querySelector('#q'); n.focus(); n.setSelectionRange(pos, pos); });
    app.querySelector('#group').addEventListener('change', (e) => { state.group = e.target.value; home(); });
    bindSetPicker();
  }

  // ------------------------------------------------------------ category --
  async function category(slug) {
    document.title = BASE_TITLE;
    // Only categories in the current results (archived or renamed ones may linger in caches).
    if (!state.data.categories.some((x) => x.slug === slug)) throw new Error('no such category');
    const c = await loadCat(slug);
    document.title = `${c.headline} · What AI recommends`;
    const d = state.data;
    const models = activeModels();
    const { products, models: ms } = rescore(c.products, models);
    const frameLabel = Object.fromEntries(d.frames.map((f) => [f.id, f.label]));
    const name = (id) => state.modelById[id]?.name || id;
    const top = products.slice(0, 15);
    const heatColor = (v) => v > 0 ? `rgba(47,93,138,${Math.min(1, v) * 0.85})` : v < 0 ? `rgba(176,65,62,${Math.min(1, -v) * 0.85})` : 'transparent';
    const answers = c.answers.filter((a) => ms.includes(a.model) || !a.valid);
    const base = baseMap(c);
    const cmp = cmpScores(c, models);
    const unseen = base && !cmp.matched ? c.baseline.products.filter((b) => !top.some((p) => p.name === b.name)) : [];

    app.innerHTML = `
      <p class="small"><a href="./">All categories</a> · ${esc(c.group)}</p>
      <h1>${esc(c.headline)}</h1>
      <div class="scenario">
        <p><b>The buyer:</b> ${esc(c.buyer)}</p>
        <p><b>They need to</b> ${esc(c.need)}</p>
        <p><b>Requirements</b></p><ul>${c.requirements.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
        <p><b>Constraints</b></p><ul>${c.constraints.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
        <p class="small muted">Asked ${d.frames.length} ways. <a href="${REPO}/blob/main/categories/${esc(c.slug)}.toml">Edit this scenario on GitHub</a>.</p>
      </div>
      <div class="controls">${setPicker()}</div>
      <h2>Ranking</h2>
      <div class="scroll"><table>
        <thead><tr><th>#</th><th>Product</th><th class="r">Score</th><th class="r">First choice</th><th class="r">Named</th><th class="r">Warned against</th>${base ? `<th class="r" title="${esc(baseLabel())}">vs Latent Space</th>` : ''}</tr></thead>
        <tbody>${top.map((p, i) => `<tr><td class="num muted">${i + 1}</td><td>${esc(p.name)}</td><td class="r">${pct(p.s)}</td><td class="r">${pct0(p.first_rate)}</td><td class="r">${pct0(p.named_rate)}</td><td class="r">${p.avoided || ''}</td>${base ? `<td class="r">${delta(cmp.matched ? cmp.map[p.name] || 0 : p.s, base[p.name], cmp.matched)}</td>` : ''}</tr>`).join('')}</tbody>
      </table></div>
      <p class="small muted">Score and rates cover all ${products.length} products named. First choice and named are shares of all scored answers in this category.${base ? ` “vs Latent Space” is the change from that product's score in the <a href="${esc(d.baseline.source)}">${esc(baseLabel())}</a> (their <a href="https://aeo.latent.space/categories?cat=${encodeURIComponent(c.baseline.id)}">${esc(c.baseline.id)}</a> category, which lists only its top products). ${cmp.matched ? 'It uses our answers to their buyer question, shown below, not to the scenario above.' : 'Their buyer scenario differs from ours, and that explains most big moves: compare the two before reading a change as a trend.'}` : ''}</p>
      ${cmp.matched ? `
      <h2>Same question as Latent Space</h2>
      <p class="small muted">We restated their buyer facts in our format and asked them ${d.frames.length} ways, separately from the scenario above. <a href="${REPO}/blob/main/categories/matched/${esc(c.matched.slug)}.toml">Our version</a> · <a href="https://aeo.latent.space/categories?cat=${encodeURIComponent(c.baseline.id)}">theirs</a>. ${cmp.models.length} of the selected models answered it.</p>
      <div class="scroll"><table>
        <thead><tr><th>Product</th><th class="r">Latent Space, ${esc(d.baseline.as_of)}</th><th class="r">Here, same question</th><th class="r">Change</th></tr></thead>
        <tbody>${c.baseline.products.map((b) => `<tr><td>${esc(b.name)}</td><td class="r">${pct(b.score)}</td><td class="r">${pct(cmp.map[b.name] || 0)}</td><td class="r">${delta(cmp.map[b.name] || 0, b.score, true)}</td></tr>`).join('')}</tbody>
      </table></div>
      ${(() => { const extra = Object.entries(cmp.map).filter(([n, v]) => v > 0.15 && !(n in base)).sort((a, b) => b[1] - a[1]).slice(0, 3); return extra.length ? `<p class="small muted">Also strong here on the same question, but not in their top list: ${extra.map(([n, v]) => `${esc(n)} ${pct0(v)}`).join(', ')}.</p>` : ''; })()}` : ''}
      ${unseen.length ? `<p class="small muted">Ranked by Latent Space but outside our top 15: ${unseen.map((b) => { const p = products.find((x) => x.name === b.name); return `${esc(b.their_name)} ${pct0(b.score)} → ${pct0(p ? p.s : 0)} ${delta(p ? p.s : 0, b.score)}`; }).join(', ')}.</p>` : ''}

      <h2>By model</h2>
      <div class="scroll"><table class="heat">
        <thead><tr><th>Product</th>${ms.map((m) => `<th class="m">${esc(name(m))}</th>`).join('')}</tr></thead>
        <tbody>
          <tr><td class="name muted small">Top pick</td>${ms.map((m) => `<td class="h small">${esc(c.top_by_model[m] || '—')}</td>`).join('')}</tr>
          ${top.slice(0, 10).map((p) => `<tr><td class="name">${esc(p.name)}</td>${ms.map((m) => {
            const v = p.by_model[m] || 0;
            return `<td class="h" style="background:${heatColor(v)};color:${Math.abs(v) > 0.55 ? '#fff' : 'inherit'}">${v ? pct0(v) : ''}</td>`;
          }).join('')}</tr>`).join('')}
        </tbody>
      </table></div>

      <h2>Every answer</h2>
      <div class="controls">
        <select id="pf" aria-label="Filter by product"><option value="">All answers</option>${top.map((p) => `<option>${esc(p.name)}</option>`).join('')}</select>
        <select id="mf" aria-label="Filter by model"><option value="">All models</option>${ms.map((m) => `<option value="${esc(m)}">${esc(name(m))}</option>`).join('')}</select>
      </div>
      <div id="answers"></div>
      ${c.origin === 'market-pull' ? `<p class="small muted market-pull-note">Market Pull question: written by starting from a fast-growing startup (${esc(c.target)}) and asking which buyer situations lead to it, then checked for wording that steers toward it. <a href="method#market-pull">How this works</a>.</p>` : ''}`;

    const renderAnswers = () => {
      const pf = app.querySelector('#pf').value;
      const mf = app.querySelector('#mf').value;
      const list = answers.filter((a) => (!mf || a.model === mf) && (!pf || a.products.some((p) => p.name === pf)));
      app.querySelector('#answers').innerHTML = list.map((a) => {
        const first = a.products.filter((p) => p.role === 'first').map((p) => p.name).join(', ');
        let body = esc(a.answer);
        for (const p of a.products) {
          const qe = esc(p.quote);
          if (qe.length > 7 && body.includes(qe)) body = body.replace(qe, `<mark>${qe}</mark>`);
        }
        return `<details class="answer">
          <summary><span class="who">${esc(name(a.model))}</span><span class="muted">${esc(frameLabel[a.frame] || a.frame)}</span>
            <span>${a.valid ? (first ? `First choice: ${esc(first)}` : '<span class="muted">No first choice</span>') : `<span class="bad">Not scored: ${esc(a.error)}</span>`}</span></summary>
          <div class="body"><pre>${body}</pre>
            <ul class="roles">${a.products.map((p) => `<li><span class="role ${p.role}">${ROLE[p.role]}</span><b>${esc(p.name)}</b><br><q>${esc(p.quote)}</q></li>`).join('') || '<li class="muted">No products extracted.</li>'}</ul>
          </div></details>`;
      }).join('') || '<p class="muted">No answers match.</p>';
    };
    app.querySelector('#pf').addEventListener('change', renderAnswers);
    app.querySelector('#mf').addEventListener('change', renderAnswers);
    renderAnswers();
    bindSetPicker();
  }

  // -------------------------------------------------------------- models --
  function models() {
    const d = state.data;
    const ms = d.models;
    const agree = (a, b) => {
      const x = d.agreement[[a, b].sort().join('|')];
      return x && x.total ? x.same / x.total : null;
    };
    const short = (m) => m.name.replace(/^(Claude|GPT-|Gemini|DeepSeek|Mistral) ?/, '$1 ').trim();
    app.innerHTML = `
      <h1>How the models differ</h1>
      <p class="lede">Each model answered every category in ${d.frames.length} phrasings. A model's top pick is the product with its highest average score in that category.</p>
      <div class="scroll"><table>
        <thead><tr><th>Model</th><th>Maker</th><th>Set</th><th class="r">Answers scored</th><th class="r">Recommended nothing</th><th class="r">Top pick differs from consensus</th><th class="r">Cost</th></tr></thead>
        <tbody>${ms.map((m) => `<tr><td>${esc(m.name)}<div class="small muted">${esc(m.id)}</div></td><td>${esc(m.maker)}</td><td>${m.set === 'open' ? 'Open-weight' : 'Frontier'}</td>
          <td class="r">${m.valid}/${m.answers}</td><td class="r">${m.no_product}</td><td class="r">${m.differs_from_consensus} of ${d.totals.categories}</td><td class="r">${m.subscription ? '<span class="muted" title="Answered on a chat subscription, not billed per token">subscription</span>' : `$${m.cost.toFixed(2)}`}</td></tr>`).join('')}</tbody>
      </table></div>

      <h2>How often two models share a top pick</h2>
      <div class="scroll"><table class="heat">
        <thead><tr><th></th>${ms.map((m) => `<th class="m">${esc(m.name)}</th>`).join('')}</tr></thead>
        <tbody>${ms.map((a) => `<tr><td class="name">${esc(a.name)}</td>${ms.map((b) => {
          if (a.id === b.id) return '<td class="h muted">·</td>';
          const v = agree(a.id, b.id);
          return v == null ? '<td class="h"></td>' : `<td class="h" style="background:rgba(47,93,138,${v * 0.85});color:${v > 0.55 ? '#fff' : 'inherit'}">${pct0(v)}</td>`;
        }).join('')}</tr>`).join('')}</tbody>
      </table></div>

      <h2>Every model's top pick</h2>
      <p class="small muted">Picks that differ from the overall leader are in bold.</p>
      <div class="scroll"><table class="heat">
        <thead><tr><th>Category</th><th>Overall leader</th>${ms.map((m) => `<th class="m">${esc(short(m))}</th>`).join('')}</tr></thead>
        <tbody>${d.categories.map((c) => {
          const lead = c.products[0]?.name;
          return `<tr><td class="name"><a href="${esc(c.slug)}">${esc(c.name)}</a></td><td class="name">${esc(lead || '')}</td>${ms.map((m) => {
            const p = c.top_by_model[m.id];
            return `<td class="small">${p ? (p === lead ? esc(p) : `<b>${esc(p)}</b>`) : '<span class="muted">—</span>'}</td>`;
          }).join('')}</tr>`;
        }).join('')}</tbody>
      </table></div>`;
  }

  // ------------------------------------------------------------ products --
  function products() {
    const d = state.data;
    const models = activeModels();
    const byName = new Map();
    for (const c of d.categories) {
      const { products: ps } = rescore(c.products, models);
      ps.forEach((p, i) => {
        if (!byName.has(p.name)) byName.set(p.name, { name: p.name, wins: 0, cats: [] });
        const e = byName.get(p.name);
        e.cats.push({ c, rank: i + 1, s: p.s });
        if (i === 0) e.wins += 1;
      });
    }
    const all = [...byName.values()].filter((e) => e.cats.some((x) => x.rank <= 5))
      .sort((a, b) => b.wins - a.wins || b.cats.length - a.cats.length || a.name.localeCompare(b.name));
    const render = () => {
      const q = state.q.trim().toLowerCase();
      const list = all.filter((e) => !q || e.name.toLowerCase().includes(q));
      app.querySelector('#plist').innerHTML = `<table><thead><tr><th>Product</th><th class="r">Categories led</th><th>Where it ranks (top 5)</th></tr></thead><tbody>${
        list.slice(0, 300).map((e) => `<tr><td>${esc(e.name)}</td><td class="r">${e.wins || ''}</td><td class="small">${
          e.cats.filter((x) => x.rank <= 5).sort((a, b) => a.rank - b.rank).map((x) => `<a href="${esc(x.c.slug)}">${esc(x.c.name)}</a> #${x.rank} (${pct0(x.s)})`).join(', ')}</td></tr>`).join('')}</tbody></table>`;
    };
    app.innerHTML = `
      <h1>Products</h1>
      <p class="lede">Every product that reaches a category's top five, with how many categories it leads.</p>
      <div class="controls"><input type="search" id="q" placeholder="Find a product" value="${esc(state.q)}" aria-label="Search">${setPicker()}</div>
      <div class="scroll" id="plist"></div>`;
    app.querySelector('#q').addEventListener('input', (e) => { state.q = e.target.value; render(); });
    render();
    bindSetPicker();
  }

  // -------------------------------------------------------------- method --
  // Market Pull: questions written backwards from a fast-growing startup's buyers.
  function findTarget(c) {
    const norm = (x) => x.toLowerCase().replace(/[^a-z0-9]/g, '');
    const t = norm(c.target || '');
    const i = c.products.findIndex((p) => { const n = norm(p.name); return n === t || n.startsWith(t) || n === t + 'ai' || n === t + 'dev'; });
    return i < 0 ? null : { rank: i + 1, p: c.products[i] };
  }
  function marketPullHtml(d) {
    const cats = d.categories.filter((c) => c.origin === 'market-pull');
    const themes = [...new Set(cats.map((c) => c.theme))];
    const mp = d.market_pull || {};
    return `<h2 id="market-pull">Market Pull questions</h2>
      <p>Most categories start from a product type. Market Pull questions start from the other end: we picked fast-growing developer-tools startups that models rarely put near the top (big recent rounds or clear traction, independent, outside the top 3 of every other category), read their positioning, customer stories and the public questions their buyers ask, and wrote the buyer situations that lead people to them. The startup is never named. Two blind reviewers that didn't know which startup each question came from, and a third that compared each question with the startup's homepage, flagged wording that steered toward it; that wording was rewritten. Each question was tried on a cheap open model, then asked like every other category. Questions where the startup doesn't win are kept too.</p>
      ${mp.summary ? `<p>${esc(mp.summary)}</p>` : ''}
      ${mp.findings ? `<ul>${mp.findings.map((f) => `<li>${esc(f)}</li>`).join('')}</ul>` : ''}
      ${cats.length ? `<div class="scroll"><table class="data"><thead><tr><th>Question</th><th>Startup</th><th class="num">Its rank</th><th class="num">Its score</th><th>Leader</th></tr></thead><tbody>
      ${themes.map((th) => `<tr><td colspan="5"><b>${esc(th)}</b></td></tr>` + cats.filter((c) => c.theme === th).map((c) => {
        const t = findTarget(c);
        return `<tr><td><a href="${esc(c.slug)}">${esc(c.headline)}</a></td><td>${esc(c.target)}</td><td class="num">${t ? '#' + t.rank : 'not named'}</td><td class="num">${t ? pct0(t.p.score) : ''}</td><td>${esc(c.products[0] ? c.products[0].name : '')}</td></tr>`;
      }).join('')).join('')}
      </tbody></table></div>` : ''}
      ${mp.dropped && mp.dropped.length ? `<p class="small muted">Drafted but not kept: ${mp.dropped.map((x) => esc(x)).join('; ')}.</p>` : ''}
      <p class="small muted">Startups, sources, the reviewer's verdicts and the cheap-model test are in <a href="${REPO}/tree/main/research/market-pull">research/market-pull/</a>.</p>`;
  }

  function method() {
    const d = state.data;
    const pts = d ? d.points : { first: 60, alternative: 25, mention: 15, avoid_here: -25, avoid: -60 };
    app.innerHTML = `
      <div class="prose">
      <h1>Method</h1>
      ${d ? `<h2>At a glance</h2>${findingsHtml(scoredAll())}` : ''}
      <p class="lede">The goal is a study anyone can check and rerun: the questions, raw answers, extracted product lists and scoring code are all in <a href="${REPO}">the repository</a>.</p>
      <h2>What we ask</h2>
      <p>Each category is one realistic buyer situation: who is buying, what they need, requirements and constraints, with no product named. We ask it in ${d ? d.frames.length : 6} phrasings:</p>
      <ul>${d ? d.frames.map((f) => `<li><b>${esc(f.label)}.</b> ${esc(f.note)}</li>`).join('') : ''}</ul>
      <p>Every phrasing asks the model to separate its first choice from alternatives and from products it would avoid, and allows it to recommend nothing. Most models are called through <a href="https://openrouter.ai">OpenRouter</a> with default settings, no system prompt and no web search, so answers reflect what each model knows rather than what it found that day. Claude models are called through Claude Code on a Claude subscription, with every tool, setting and memory turned off and a one-line system prompt (“You are a helpful assistant.”); Claude Code adds its own short fixed preamble. GPT models are called the same way through Codex on a ChatGPT subscription, with tools, web search and memory off; Codex adds its own short instructions (a sandbox note, a “make reasonable assumptions” note, and today's date and time zone). In a 48-question test on gpt-oss-120b, adding that exact text changed first choices no more than simply asking again did, though GPT answers sometimes add a caveat that they can't verify current pricing. One answer per model per phrasing.</p>
      <h2>How an answer becomes a score</h2>
      <ol>
        <li>Save the raw answer.</li>
        <li>A small open-weight model (<code>${esc(d ? d.extract_model : '')}</code>) lists each product the answer names, its role, and an exact supporting quote. It runs with reasoning off; answers where that pass does not find exactly one first choice get a second pass with reasoning on.</li>
        <li>Every quote is checked against the answer text. Products whose quote is not found are dropped; answers with nothing left are not scored.</li>
        <li>Points per role: first choice ${pts.first}, alternative ${pts.alternative}, mention ${pts.mention}, warned against for this buyer ${pts.avoid_here}, warned against in general ${pts.avoid}. Each product's total in one answer is capped at ±60 and divided by 60.</li>
        <li>A model's score for a product is the mean over its scored answers in that category. The overall score is the mean over models, so each model counts equally. Products a model never named count as zero for it.</li>
        <li>Spelling variants are merged by normalization plus <a href="${REPO}/blob/main/aliases.toml">aliases.toml</a>.</li>
      </ol>
      <h2>What this can and can't tell you</h2>
      <ul>
        <li>It shows what models default to, where they disagree, and the reasons they give. It does not measure product quality, market share, or what a model would say with your exact wording.</li>
        <li>Six phrasings are six observations, not repeated trials. A difference of a few points can be noise.</li>
        <li>Without web search, models answer from training data, which favors products that were well known before their cutoff. Agent tools that search the web may recommend differently.</li>
        <li>The extractor can mislabel roles. Every answer page shows the extracted roles beside the highlighted quotes so you can check.</li>
      </ul>
      ${d && d.baseline ? `<h2>Comparison with Latent Space</h2>
      <p><a href="latent-space">See who is gaining and losing</a>.</p>
      <p>For the categories both trackers cover, the site shows each product's change from the scores published by the <a href="${esc(d.baseline.source)}">${esc(d.baseline.source_name)}</a> as of ${esc(d.baseline.as_of)}. Both use the same points (first choice +60 down to warned against −60), so the numbers share a scale. To keep the buyer question the same, we restated each of their scenarios in our format (<a href="${REPO}/tree/main/categories/matched">categories/matched/</a>: their facts, our words) and asked it separately; the +/- uses those answers. What still differs is time and the models: they ran frontier agents inside coding tools with web search, and we ask models directly, without search, and ran the matched questions on Claude and the three cheapest open-weight models. Read big moves as worth a look, not as proof. Their numbers and our category matches are in <a href="${REPO}/blob/main/compare/latent-space-2026-09.json">compare/</a>.</p>` : ''}
      ${d ? marketPullHtml(d) : ''}
      <h2>Contribute</h2>
      <ul>
        <li><b>Add a category:</b> copy any file in <a href="${REPO}/tree/main/categories">categories/</a>, describe a real buying situation without naming products, open a pull request.</li>
        <li><b>Add a model:</b> add its OpenRouter id to <a href="${REPO}/blob/main/models.toml">models.toml</a>.</li>
        <li><b>Fix a merge or a mislabel:</b> edit <a href="${REPO}/blob/main/aliases.toml">aliases.toml</a> or open an issue linking the answer.</li>
        <li><b>Rerun it yourself:</b> <code>python3 aeo.py estimate</code>, then <code>python3 aeo.py all</code> with an OpenRouter key. Standard-library Python only.</li>
      </ul>
      <p class="note">This is an independent take on the question Latent Space asked with its <a href="https://aeo.latent.space/">Frontier AEO tracker</a>, which runs frontier agents inside their own coding tools with search on. This one trades that realism for being open and rerunnable by anyone.</p>
      </div>`;
  }

  // --------------------------------------------------------------- route --
  // Clean paths: /aeo/<slug> for a category, /aeo/method etc. for the other views.
  // BASE is the folder the site is served from ("/aeo/" via <base>, "/" in local dev).
  const BASE = new URL('.', document.baseURI).pathname;
  const PAGES = ['models', 'products', 'method', 'latent-space', 'why'];

  // Old links used #/c/<slug> and #/method; a server can't see fragments, so fix them here.
  if (location.hash.startsWith('#/')) {
    history.replaceState(null, '', BASE + location.hash.slice(2).replace(/^c\//, '').replace(/\/$/, ''));
  }

  function currentPage() {
    let p = location.pathname;
    if (p.startsWith(BASE)) p = p.slice(BASE.length);
    return decodeURIComponent(p.replace(/(^|\/)index\.html$/, '').replace(/\.html$/, '').replace(/\/$/, ''));
  }

  async function route() {
    const page = currentPage();
    document.title = PAGE_TITLES[page] ? `${PAGE_TITLES[page]} · ${BASE_TITLE}` : BASE_TITLE;
    const nav = PAGES.includes(page) ? page : 'home';
    document.querySelectorAll('[data-nav]').forEach((a) => a.classList.toggle('on', a.dataset.nav === nav));
    try {
      if (!state.data) await load();
    } catch {
      if (page === 'method') return method();
      app.innerHTML = `<div class="empty"><h3>No results yet</h3><p>The first run hasn't been published. The questions and code are on <a href="${REPO}">GitHub</a>.</p></div>`;
      return;
    }
    if (!sets().includes(state.set)) state.set = 'all';
    try {
      if (page === 'models') models();
      else if (page === 'products') products();
      else if (page === 'method') method();
      else if (page === 'latent-space') latentSpace();
      else if (page === 'why') await why();
      else if (page) await category(page);
      else home();
    } catch (e) {
      app.innerHTML = `<p>Couldn't load that page: ${esc(e.message)}. <a href="./">Back to rankings</a>.</p>`;
    }
  }

  // Links inside the site change the path without reloading the page.
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || a.target) return;
    const u = new URL(a.href);
    if (u.origin !== location.origin || !u.pathname.startsWith(BASE) || u.pathname.startsWith(BASE + 'data/')) return;
    if (/\.(json|js|css|xml|txt|md)$/.test(u.pathname)) return;
    e.preventDefault();
    const moved = u.pathname !== location.pathname;
    if (moved || u.hash !== location.hash) history.pushState(null, '', u.pathname + u.search + u.hash);
    route().then(() => { if (!toAnchor() && moved) window.scrollTo(0, 0); });
  });
  // In-page anchors like method#market-pull: scroll once the view has rendered.
  function toAnchor() {
    const id = location.hash.slice(1);
    const el = id && !id.startsWith('/') ? document.getElementById(decodeURIComponent(id)) : null;
    if (el) el.scrollIntoView();
    return !!el;
  }
  window.addEventListener('popstate', route);
  route().then(toAnchor);
})();

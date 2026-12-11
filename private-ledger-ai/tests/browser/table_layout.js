// Measures the Review Queue and Posted Journal tables in a real browser (Chromium via Playwright):
//   node table_layout.js <url> <client name> <width> <light|dark>
// Prints one JSON line per table: clipped headers, values that wrap in a one-line column, amounts that are
// not right-aligned, horizontal scrolling. Used by tests/test_queue_table_layout.py.
const { chromium } = require('playwright');
const [url, client, width, mode] = process.argv.slice(2);
const wait = (p, ms) => p.waitForTimeout(ms);

async function measure(p, cls, nowrap, right) {
  return await p.evaluate(({ cls, nowrap, right }) => {
    const root = [...document.querySelectorAll('.' + cls)].find(e => e.offsetParent);
    if (!root) return { cls, missing: true };
    // the rendered text itself (a Range), not its element: text can spill out of a box that does not grow
    const text = el => { const r = document.createRange(); r.selectNodeContents(el); return r; };
    const lines = el => new Set([...text(el).getClientRects()].filter(r => r.width > 0).map(r => Math.round(r.top))).size;
    const inner = el => { const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
      return { left: r.left + parseFloat(cs.paddingLeft), right: r.right - parseFloat(cs.paddingRight) }; };
    const out = { cls, headers: [], clipped: [], wrapped: [], notRight: [], rows: 0, widths: {} };
    for (const th of root.querySelectorAll('th[data-heading]')) {
      const span = th.querySelector('.header-content span') || th, wrap = th.querySelector('.header-content') || th;
      const label = span.innerText.trim(); out.headers.push(label);
      const t = text(span).getBoundingClientRect(), box = inner(wrap);
      out.widths[label] = [Math.ceil(t.width), Math.round(th.getBoundingClientRect().width)];
      if (lines(span) > 1 || t.right > box.right + 0.5 || t.left < box.left - 0.5)
        out.clipped.push(`${label} (${Math.ceil(t.width)}px of text, ${Math.round(box.right - box.left)}px of room)`);
    }
    for (const cell of root.querySelectorAll('.virtual-body .body-cell')) {
      const col = +cell.dataset.col, span = cell.querySelector('.cell-wrap span') || cell, wrap = cell.querySelector('.cell-wrap') || cell;
      const value = span.innerText.trim(); if (col === 0) out.rows++;
      if (!value) continue;
      const t = text(span).getBoundingClientRect(), box = inner(wrap);
      if (nowrap.includes(col) && (lines(span) > 1 || t.right > box.right + 0.5 || t.left < box.left - 0.5))
        out.wrapped.push(`col ${col}: ${value} (${Math.ceil(t.width)}px of text, ${Math.round(box.right - box.left)}px of room)`);
      if (right.includes(col) && box.right - t.right > 2) out.notRight.push(`col ${col}: ${value} (${Math.round(box.right - t.right)}px short of the right edge)`);
    }
    const vp = root.querySelector('.virtual-table-viewport');
    out.hscroll = vp ? vp.scrollWidth > vp.clientWidth + 1 : null;
    out.pageHscroll = document.documentElement.scrollWidth > innerWidth + 1;
    return out;
  }, { cls, nowrap, right });
}

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: +width, height: 900 } });
  await ctx.addInitScript(m => localStorage.setItem('pla-theme', m), mode);
  const p = await ctx.newPage();
  const T = { timeout: 90000 };
  const shows = async (text) => p.waitForFunction(t => document.body.innerText.includes(t), text, T);
  await p.goto(url); await p.getByLabel('Client workspace').waitFor(T);
  if (mode === 'dark') await p.evaluate(() => document.body.classList.add('dark'));
  await p.getByLabel('Client workspace').click(); await wait(p, 300);
  await p.getByRole('option', { name: client }).first().click();
  // the client is shown in the header once the switch has run, and its queue filled the tab label
  await p.waitForFunction(c => [...document.querySelectorAll('.name')].some(e => e.innerText.includes(c))
    && [...document.querySelectorAll('[role=tab]')].some(e => /^Review Queue \(\d+\)/.test(e.innerText.trim())), client, T);
  await p.getByRole('tab', { name: /^Review Queue/ }).first().click();
  await p.locator('.pla-grid-queue .virtual-body .body-cell').first().waitFor(T);
  await p.getByRole('radio', { name: /^All$/ }).first().click();
  await p.waitForFunction(() => [...document.querySelectorAll('.pla-grid-queue .body-cell[data-col="3"]')]
    .some(c => c.innerText.trim() === 'approved'), null, T);
  await wait(p, 500);
  const queue = await measure(p, 'pla-grid-queue', [0, 3, 4, 5, 7], [7]);
  if (process.env.SHOT) await p.locator('.pla-grid-queue').first().screenshot({ path: `${process.env.SHOT}_queue.png` });
  // the detail view of the first row still says who proposed it and when
  await p.locator('.pla-grid-queue .virtual-body .body-cell[data-col="6"]').first().click();
  await shows('Proposed by');
  queue.detail = (await p.locator('body').innerText()).match(/Proposed by [^\n]*? on \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC/)?.[0] || '';
  console.log(JSON.stringify(queue));
  await p.getByRole('tab', { name: /^Journal Entries/ }).first().click();
  await p.getByRole('tab', { name: /^Posted Journal$/ }).first().click();
  await p.locator('.pla-grid-journal .virtual-body .body-cell').first().waitFor(T);
  await wait(p, 500);
  const journal = await measure(p, 'pla-grid-journal', [0, 1, 4, 5], [4, 5]);
  if (process.env.SHOT) await p.locator('.pla-grid-journal').first().screenshot({ path: `${process.env.SHOT}_journal.png` });
  await p.locator('.pla-grid-journal .virtual-body .body-cell[data-col="2"]').first().click();
  await shows('Approved and posted by');
  journal.detail = (await p.locator('body').innerText()).match(/Approved and posted by [^\n]*? on \d{4}-\d{2}-\d{2} \d{2}:\d{2}[^\n.]*/)?.[0] || '';
  console.log(JSON.stringify(journal));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });

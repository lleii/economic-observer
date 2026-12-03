import { rank } from './ranking.mjs';

const $ = id => document.getElementById(id);
const form = $('search-form'), question = $('policy-question'), status = $('search-status');
const mode = $('search-mode'), year = $('search-year'), publisher = $('search-publisher');
let corpusPromise, corpus, worker, requestId = 0, timer;

const make = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
};

async function loadCorpus() {
  if (!corpusPromise) corpusPromise = fetch(new URL('./policies.json', import.meta.url), { cache: 'no-cache' }).then(async response => {
    if (!response.ok) throw new Error('政策库暂时无法载入，请稍后重试');
    corpus = await response.json();
    for (const value of [...new Set(corpus.records.map(x => x.published.slice(0, 4)).filter(Boolean))].sort().reverse()) {
      year.add(new Option(value + ' 年', value));
    }
    for (const value of [...new Set([...corpus.records.flatMap(x => x.sources), ...(corpus.agencies || []).map(x => x.name)])].filter(Boolean).sort()) {
      publisher.add(new Option(value, value));
    }
    return corpus;
  }).catch(error => { corpusPromise = null; throw error; });
  return corpusPromise;
}

function display(results, semantic, message = '') {
  clearTimeout(timer);
  $('search-submit').disabled = false;
  $('search-kind').textContent = semantic ? '语义理解 + 文本匹配' : '关键词匹配';
  $('retry-semantic').hidden = semantic || mode.value !== 'semantic';
  status.textContent = message || `已在 ${corpus.count.toLocaleString()} 条历年政策档案中检索，展示相关性最高的 ${results.length} 条。`;
  const queryTerms = typeof Intl.Segmenter === 'function' ?
    [...new Intl.Segmenter('zh', { granularity: 'word' }).segment(question.value)].filter(x => x.isWordLike && x.segment.length > 1).map(x => x.segment) : [];
  const cards = results.map((result, index) => {
    const record = corpus.records[result.index];
    const article = make('article', null, 'result');
    const top = make('div', null, 'result-top');
    const title = make('a', record.title);
    title.href = record.url; title.target = '_blank'; title.rel = 'noopener';
    const heading = make('h3'); heading.append(title);
    top.append(make('span', String(index + 1).padStart(2, '0'), 'rank'), heading);
    article.append(top, make('p', [record.published || '发布日期待核', record.publisher, record.number].filter(Boolean).join(' · '), 'meta'));
    if (record.excerpt) article.append(make('p', '已存摘句 · ' + record.excerpt, 'excerpt'));
    const overlaps = queryTerms.filter(token => record.text.toLowerCase().includes(token)).slice(0, 5);
    const reason = semantic ? `语义模型将这份政策排为相关候选。匹配范围：${record.scope}。` : `标题或已存信息命中检索词。匹配范围：${record.scope}。`;
    article.append(make('p', reason + (overlaps.length ? ' 可核对的共同表述：' + overlaps.join('、') + '。' : ''), 'reason'));
    const links = make('div', null, 'result-links');
    const original = make('a', '查看官方原文 ↗'); original.href = record.url; original.target = '_blank'; original.rel = 'noopener'; links.append(original);
    if (record.editions.length) {
      const edition = record.editions.slice().sort().reverse()[0];
      const archive = make('a', '查看收录期刊 · ' + edition); archive.href = `issue-${edition}.html`; links.append(archive);
    }
    article.append(links);
    return article;
  });
  $('policy-results').replaceChildren(...(cards.length ? cards : [make('p', semantic ?
    '当前条件下没有找到关联足够明确的政策。可简化问题、放宽筛选，或切换关键词匹配。' :
    '当前条件下没有找到对应政策。可换一种描述，或放宽年份与机关筛选。', 'empty')]));
}

function fallback(message) {
  if (!corpus) return;
  const results = rank(question.value, corpus.records, { year: year.value, publisher: publisher.value });
  display(results, false, `${message} 当前显示关键词匹配结果，可点击重试语义检索。`);
}

function getWorker() {
  if (!worker) {
    worker = new Worker(new URL('./semantic-worker.js', import.meta.url), { type: 'module' });
    worker.onmessage = event => {
      const data = event.data;
      if (data.type === 'status') { if ($('search-submit').disabled) status.textContent = data.text; return; }
      if (data.id !== requestId) return;
      if (data.type === 'results') display(data.results, true);
      if (data.type === 'error') { worker.terminate(); worker = null; fallback('语义模块暂未就绪：' + data.message + '。'); }
    };
    worker.onerror = () => { worker.terminate(); worker = null; fallback('浏览器未能加载语义模块。'); };
  }
  return worker;
}

async function search() {
  const query = question.value.trim();
  if (!query) { question.focus(); return; }
  const id = ++requestId;
  clearTimeout(timer);
  $('search-submit').disabled = true;
  status.textContent = '正在载入政策库…';
  const address = new URL(location.href);
  address.searchParams.delete('q');
  address.hash = new URLSearchParams({ q: query }).toString();
  history.replaceState(null, '', address);
  try {
    await loadCorpus();
    if (id !== requestId) return;
    const filters = { year: year.value, publisher: publisher.value };
    if (mode.value === 'keyword') { display(rank(query, corpus.records, filters), false); return; }
    $('policy-results').replaceChildren();
    getWorker().postMessage({ type: 'search', id, query, filters });
    timer = setTimeout(() => {
      if (id !== requestId) return;
      worker?.terminate(); worker = null; fallback('语义模型加载超时。');
    }, 180000);
  } catch (error) {
    $('search-submit').disabled = false;
    status.textContent = error.message;
  }
}

form.addEventListener('submit', event => { event.preventDefault(); search(); });
$('retry-semantic').onclick = () => { mode.value = 'semantic'; search(); };
for (const select of [mode, year, publisher]) select.onchange = () => { if (question.value.trim()) search(); };
for (const example of document.querySelectorAll('[data-query]')) example.onclick = () => { question.value = example.dataset.query; search(); };
const query = new URLSearchParams(location.hash.slice(1)).get('q') || new URLSearchParams(location.search).get('q');
if (query) { question.value = query.slice(0, 400); search(); }

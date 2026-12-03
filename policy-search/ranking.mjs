export function terms(text) {
  const value = text.normalize('NFKC').toLowerCase();
  const result = new Set(value.match(/[a-z0-9]{2,}/g) || []);
  for (const run of value.match(/[\p{Script=Han}]+/gu) || []) {
    for (let i = 0; i + 1 < run.length; i++) result.add(run.slice(i, i + 2));
  }
  return [...result];
}

export function lexicalScore(query, record) {
  const tokens = terms(query);
  const title = record.title.normalize('NFKC').toLowerCase();
  const text = record.text.normalize('NFKC').toLowerCase();
  let score = title.includes(query.normalize('NFKC').toLowerCase()) ? 8 : 0;
  for (const token of tokens) score += title.includes(token) ? 3 : text.includes(token) ? 1 : 0;
  return score;
}

export function rank(query, records, options = {}) {
  const { vector, vectors, norms, dimensions, year = '', publisher = '', limit = 30, minSimilarity = 0 } = options;
  if (!query.trim()) return [];
  const matches = [];
  for (let index = 0; index < records.length; index++) {
    const record = records[index];
    if (year && !record.published.startsWith(year)) continue;
    if (publisher && record.publisher !== publisher && !record.sources.includes(publisher)) continue;
    const lexical = lexicalScore(query, record);
    let semantic = null;
    if (vector && vectors) {
      let dot = 0;
      for (let column = 0; column < dimensions; column++) dot += vectors[index * dimensions + column] * vector[column];
      semantic = dot / norms[index];
      if (semantic < minSimilarity) continue;
    }
    if (semantic === null && lexical === 0) continue;
    matches.push({ index, lexical, semantic });
  }
  const maximum = Math.max(1, ...matches.map(x => x.lexical));
  for (const match of matches) match.score = match.semantic === null ? match.lexical :
    .9 * match.semantic + .1 * Math.min(1, match.lexical / maximum);
  matches.sort((a, b) => b.score - a.score || records[b.index].published.localeCompare(records[a.index].published));
  return matches.slice(0, limit);
}

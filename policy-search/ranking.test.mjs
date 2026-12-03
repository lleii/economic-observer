import test from 'node:test';
import assert from 'node:assert/strict';
import { rank } from './ranking.mjs';

const records = [
  { title: '关于人工智能发展的指导意见', text: '机器人制造业智能改造', published: '2020-01-01', publisher: '国务院', sources: ['国务院'] },
  { title: '关于食品安全监管的通知', text: '食品监管', published: '2026-12-01', publisher: '市场监管总局', sources: ['市场监管总局'] }
];
test('semantic vectors can retrieve a policy without matching query words', () => {
  const result = rank('工厂要减少重复劳动', records, { vector: new Float32Array([1, 0]),
    vectors: new Int8Array([100, 0, 0, 100]), norms: new Float32Array([100, 100]), dimensions: 2 });
  assert.equal(result[0].index, 0);
  assert.equal(result[0].lexical, 0);
  assert.equal(result[0].semantic, 1);
});
test('keyword mode does not fabricate matches', () => {
  assert.deepEqual(rank('完全不相干的事情', records), []);
  assert.equal(rank('食品', records)[0].index, 1);
});
test('year and publisher filters apply before semantic ranking', () => {
  const result = rank('企业改造', records, { vector: [1, 0], vectors: [100, 0, 0, 100], norms: [100, 100],
    dimensions: 2, year: '2026', publisher: '市场监管总局' });
  assert.equal(result.length, 1);
  assert.equal(result[0].index, 1);
});
test('unrelated weak semantic matches are not presented as related policies', () => {
  const result = rank('午饭吃什么', records, { vector: [.1, .1], vectors: [100, 0, 0, 100],
    norms: [100, 100], dimensions: 2, minSimilarity: .54 });
  assert.deepEqual(result, []);
});

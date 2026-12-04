import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { readDtaVariables, excelHeaders, variableQuery } from './file-variables.mjs';
const XLSX = createRequire(import.meta.url)('./vendor/xlsx.full.min.js');
const fixture = name => new URL('../tests/fixtures/variable-upload/' + name, import.meta.url);

for (const version of [114,117,118,119]) for (const order of ['little','big']) {
  test(`Stata ${version} ${order}: real pandas file names and labels`, async () => {
    const bytes = await readFile(fixture(`stata-${version}-${order}.dta`));
    const result = await readDtaVariables(new Blob([bytes]));
    assert.deepEqual(result.variables.map(x => x.name), ['rd','patent']);
    assert.equal(result.variables[0].label, version >= 118 ? '企业研发投入' : 'R_and_D_spending');
  });
}
test('older Stata 113 and Chinese GBK labels', async () => {
  const old = await readDtaVariables(new Blob([await readFile(fixture('stata-113.dta'))]));
  assert.equal(old.variables[1].name, 'patent');
  const gbk = await readDtaVariables(new Blob([await readFile(fixture('stata-114-gbk.dta'))]));
  assert.equal(gbk.variables[0].label, '企业研发投入');
});
test('modern DTA seeks only header and variable sections, never observation data', async () => {
  const bytes = await readFile(fixture('stata-118-little.dta'));
  const start = bytes.indexOf(Buffer.from('<data>')), end = bytes.indexOf(Buffer.from('</data>'));
  const file = { size: bytes.length, slice(a,b) { assert.ok(b <= start || a >= end, 'read crossed the observation region'); return new Blob([bytes.subarray(a,b)]); } };
  assert.equal((await readDtaVariables(file)).variables.length, 2);
});
test('truncated or invalid DTA cannot return invented variables', async () => {
  const bytes = await readFile(fixture('stata-118-little.dta'));
  await assert.rejects(readDtaVariables(new Blob([bytes.subarray(0,200)])));
  await assert.rejects(readDtaVariables(new Blob(['not a stata file'])));
});
test('Excel reads exactly row one, keeps duplicate headers, ignores blanks and data rows', async () => {
  const book = XLSX.read(await readFile(fixture('headers.xlsx')), { type:'buffer', sheetRows:1 });
  const result = excelHeaders(book.Sheets['企业指标'], XLSX.utils);
  assert.deepEqual(result.variables.map(x => [x.name,x.column]), [['研发投入',1],['研发投入',3],['专利申请',4]]);
  assert.equal(result.blanks,1);
  assert.equal(book.SheetNames.length,2);
  assert.equal(book.Sheets['企业指标'].A2,undefined);
  const empty = XLSX.read(await readFile(fixture('empty-first-row.xlsx')), { type:'buffer', sheetRows:1 });
  assert.deepEqual(excelHeaders(empty.Sheets[empty.SheetNames[0]],XLSX.utils).variables,[]);
});
test('variable label or explicit meaning informs the query without guessing opaque codes', () => {
  assert.equal(variableQuery({ name:'x1',label:'' }), 'x1');
  assert.equal(variableQuery({ name:'rd',label:'企业研发投入' }), '企业研发投入');
  assert.equal(variableQuery({ name:'rd',label:'企业研发投入' },'绿色创新'), '绿色创新');
});

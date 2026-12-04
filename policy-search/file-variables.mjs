// Metadata-only Stata reader. Layouts: https://www.stata.com/help.cgi?dta_119
const same = (bytes, text) => bytes.length === text.length && bytes.every((b, i) => b === text.charCodeAt(i));
const MAX_METADATA = 64 * 1024 * 1024;

async function at(file, start, size) {
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(size) || start < 0 || size < 0 ||
      size > MAX_METADATA || start + size > file.size) throw new Error('DTA 文件不完整，或变量元数据超出可读取范围');
  return new Uint8Array(await file.slice(start, start + size).arrayBuffer());
}

function decode(bytes, encoding) {
  const zero = bytes.indexOf(0);
  const value = zero < 0 ? bytes : bytes.subarray(0, zero);
  if (encoding !== 'auto') return new TextDecoder(encoding, { fatal: true }).decode(value).trim();
  try { return new TextDecoder('utf-8', { fatal: true }).decode(value).trim(); }
  catch {
    try { return new TextDecoder('gb18030', { fatal: true }).decode(value).trim(); }
    catch { return new TextDecoder('windows-1252').decode(value).trim(); }
  }
}

function columns(names, labels, count, nameWidth, labelWidth, encoding) {
  return Array.from({ length: count }, (_, index) => {
    const name = decode(names.subarray(index * nameWidth, (index + 1) * nameWidth), encoding);
    const label = decode(labels.subarray(index * labelWidth, (index + 1) * labelWidth), encoding);
    if (!name) throw new Error(`DTA 第 ${index + 1} 个变量缺少名称，文件可能已损坏`);
    return { id: index, name, label, column: index + 1 };
  });
}

export async function readDtaVariables(file, legacyEncoding = 'auto') {
  const prefix = await at(file, 0, Math.min(11, file.size));
  if (same(prefix, '<stata_dta>')) {
    let offset = 0;
    async function read(size) { const bytes = await at(file, offset, size); offset += size; return bytes; }
    async function tag(value) { if (!same(await read(value.length), value)) throw new Error('DTA 文件头格式无效'); }
    const text = async size => new TextDecoder().decode(await read(size));
    await tag('<stata_dta><header><release>');
    const version = Number(await text(3));
    if (![117, 118, 119].includes(version)) throw new Error(`暂不支持 DTA 格式 ${version}，请另存为 Stata 14 格式后重试`);
    await tag('</release><byteorder>');
    const order = await text(3), little = order === 'LSF';
    if (!['LSF', 'MSF'].includes(order)) throw new Error('DTA 字节序无效');
    async function uint(size) {
      const bytes = await read(size), view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      return size === 1 ? view.getUint8(0) : size === 2 ? view.getUint16(0, little) : view.getUint32(0, little);
    }
    await tag('</byteorder><K>');
    const count = await uint(version === 119 ? 4 : 2);
    await tag('</K><N>'); offset += version === 117 ? 4 : 8;
    await tag('</N><label>'); const labelLength = await uint(version === 117 ? 1 : 2); offset += labelLength;
    await tag('</label><timestamp>'); const timeLength = await uint(1); offset += timeLength;
    await tag('</timestamp></header><map>');
    const map = [], mapBytes = await read(14 * 8), mapView = new DataView(mapBytes.buffer, mapBytes.byteOffset, mapBytes.byteLength);
    for (let i = 0; i < 14; i++) {
      const value = mapView.getBigUint64(i * 8, little);
      if (value > BigInt(Number.MAX_SAFE_INTEGER) || value > BigInt(file.size)) throw new Error('DTA 文件位置索引超出文件范围');
      map.push(Number(value));
    }
    await tag('</map>');
    const nameWidth = version === 117 ? 33 : 129, labelWidth = version === 117 ? 81 : 321;
    async function section(position, name, width) {
      const open = `<${name}>`, close = `</${name}>`;
      const block = await at(file, position, open.length + count * width + close.length);
      if (!same(block.subarray(0, open.length), open) || !same(block.subarray(open.length + count * width), close)) throw new Error('DTA 变量描述区长度不一致');
      return block.subarray(open.length, open.length + count * width);
    }
    const names = await section(map[3], 'varnames', nameWidth);
    const labels = await section(map[7], 'variable_labels', labelWidth);
    return { version, variables: columns(names, labels, count, nameWidth, labelWidth, version >= 118 ? 'utf-8' : legacyEncoding) };
  }
  const head = await at(file, 0, Math.min(109, file.size));
  const version = head[0];
  if (![113, 114, 115].includes(version)) throw new Error('无法识别此 DTA 格式。支持 Stata 8 及以后常用格式，请在 Stata 中另存为 Stata 14 格式后重试');
  if (![1, 2].includes(head[1]) || head[2] !== 1 || head.length < 109) throw new Error('DTA 文件头无效或不完整');
  const little = head[1] === 2;
  const count = new DataView(head.buffer, head.byteOffset, head.byteLength).getUint16(4, little);
  const names = await at(file, 109 + count, count * 33);
  const labelOffset = 109 + count + count * 33 + (count + 1) * 2 + count * (version === 113 ? 12 : 49) + count * 33;
  const labels = await at(file, labelOffset, count * 81);
  return { version, variables: columns(names, labels, count, 33, 81, legacyEncoding) };
}

export function excelHeaders(sheet, utils) {
  const range = sheet['!ref'] || sheet['!fullref'];
  if (!range) return { variables: [], blanks: 0 };
  const end = utils.decode_range(range).e.c;
  if (end > 16383) throw new Error('Excel 列数超出有效范围');
  const variables = [];
  let blanks = 0;
  for (let column = 0; column <= end; column++) {
    const cell = sheet[utils.encode_cell({ r: 0, c: column })];
    const name = String(cell?.w ?? cell?.v ?? '').trim();
    if (name) variables.push({ id: column, name, label: '', column: column + 1 });
    else blanks++;
  }
  return { variables, blanks };
}

export function variableQuery(variable, meaning = '') {
  const description = meaning.trim() || variable.label || variable.name;
  return description.slice(0, 400);
}

// File contents are handled here and are never transmitted by this worker.
self.onmessage = async event => {
  const { file, encoding, id } = event.data;
  try {
    const { readDtaVariables, excelHeaders } = await import('./file-variables.mjs');
    let result;
    if (/\.dta$/i.test(file.name)) {
      result = { type: 'dta', ...await readDtaVariables(file, encoding) };
    } else if (/\.xlsx?$/i.test(file.name)) {
      if (file.size > 25 * 1024 * 1024) throw new Error('Excel 文件请控制在 25 MB 以内；可先删除不需要的数据行，只保留表头');
      importScripts('./vendor/xlsx.full.min.js');
      const book = XLSX.read(await file.arrayBuffer(), { type: 'array', sheetRows: 1, cellFormula: false, cellHTML: false, cellStyles: false });
      result = { type: 'excel', sheets: book.SheetNames.map(name => ({ name, ...excelHeaders(book.Sheets[name], XLSX.utils) })) };
    } else throw new Error('请选择 .xlsx、.xls 或 .dta 文件');
    self.postMessage({ id, result });
  } catch (error) { self.postMessage({ id, error: error.message || '文件解析失败，请检查文件格式' }); }
};

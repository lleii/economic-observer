import { variableQuery } from './file-variables.mjs';

export function setupVariableUpload({ onSelect, onReset }) {
  const $ = id => document.getElementById(id);
  const fileInput = $('variable-file'), status = $('upload-status'), tablist = $('variable-tabs');
  const controls = $('variable-controls'), selection = $('variable-selection'), sheet = $('variable-sheet');
  let parser, timeout, revision = 0, selectedFile, data, variables = [], selected = null, page = 0, currentSheet = 0;
  const meanings = new Map(), pageSize = 100;
  const node = (tag, text) => { const element = document.createElement(tag); element.textContent = text; return element; };
  const filtered = () => {
    const q = $('variable-filter').value.trim().toLocaleLowerCase();
    return variables.filter(v => `${v.name} ${v.label}`.toLocaleLowerCase().includes(q));
  };
  function clearSelection() {
    selected = null;
    selection.hidden = true;
    $('selected-variable-name').textContent = ''; $('selected-variable-label').textContent = ''; $('variable-meaning').value = '';
    for (const button of tablist.children) { button.setAttribute('aria-selected', 'false'); button.tabIndex = -1; }
    if (tablist.firstChild) tablist.firstChild.tabIndex = 0;
  }
  function choose(variable, button) {
    selected = variable;
    selection.hidden = false;
    $('selected-variable-name').textContent = variable.name;
    $('selected-variable-label').textContent = variable.label ? `变量标签：${variable.label}` : `第 ${variable.column} 列`;
    $('variable-meaning').value = meanings.get(variable.id) ?? variable.label ?? '';
    for (const tab of tablist.children) { const active = tab === button; tab.setAttribute('aria-selected', String(active)); tab.tabIndex = active ? 0 : -1; }
    onSelect(variable, variableQuery(variable, $('variable-meaning').value));
  }
  function render() {
    const available = filtered(), pages = Math.max(1, Math.ceil(available.length / pageSize));
    page = Math.min(page, pages - 1);
    const buttons = available.slice(page * pageSize, (page + 1) * pageSize).map((variable, index) => {
      const button = node('button', variable.name);
      button.type = 'button'; button.setAttribute('role', 'tab'); button.id = `variable-tab-${revision}-${variable.id}`;
      button.setAttribute('aria-controls', 'variable-selection');
      const active = selected?.id === variable.id;
      button.setAttribute('aria-selected', String(active)); button.tabIndex = active || (!selected && index === 0) ? 0 : -1;
      button.title = `${variable.name}${variable.label ? ' · ' + variable.label : ''}（第 ${variable.column} 列）`;
      if (variable.label && variable.label !== variable.name) button.append(node('small', variable.label));
      button.onclick = () => choose(variable, button);
      return button;
    });
    tablist.replaceChildren(...buttons);
    if (buttons.length && !buttons.some(b => b.tabIndex === 0)) buttons[0].tabIndex = 0;
    $('variable-empty').hidden = available.length > 0;
    $('variable-page').textContent = available.length ? `共 ${available.length} 个变量` + (pages > 1 ? ` · ${page * pageSize + 1}–${Math.min((page + 1) * pageSize, available.length)}` : '') : '没有符合筛选的变量';
    $('variables-prev').hidden = pages <= 1; $('variables-next').hidden = pages <= 1;
    $('variables-prev').disabled = page === 0;
    $('variables-next').disabled = page + 1 >= pages;
  }
  function useSheet(index = 0) {
    if (data.type === 'excel') {
      index = Math.max(0, Math.min(index, data.sheets.length - 1));
      currentSheet = index; sheet.value = String(index);
      $('sheet-prev').disabled = index === 0;
      $('sheet-next').disabled = index === data.sheets.length - 1;
      $('sheet-position').textContent = `第 ${index + 1} / ${data.sheets.length} 张表`;
    }
    variables = data.type === 'excel' ? data.sheets[index].variables : data.variables;
    meanings.clear(); page = 0; $('variable-filter').value = ''; clearSelection(); onReset();
    controls.hidden = variables.length === 0;
    render();
    const blanks = data.type === 'excel' ? data.sheets[index].blanks : 0;
    const overview = data.type === 'excel' ? `${selectedFile.name} · 已读取全部 ${data.sheets.length} 张表，共 ${data.sheets.reduce((n,s) => n+s.variables.length,0)} 个变量；当前「${data.sheets[index].name}」` : selectedFile.name;
    status.textContent = variables.length ? `${overview} · 已提取 ${variables.length} 个变量${blanks ? `，忽略 ${blanks} 个空表头` : ''}。点击变量查看政策匹配。` :
      data.type === 'excel' ? '这个工作表的第一行没有可用表头。请切换工作表，或把变量名移到第一行后重试。' : 'DTA 文件中没有变量。';
  }
  function parse(file) {
    selectedFile = file; data = null; variables = []; meanings.clear(); revision++;
    parser?.terminate(); clearTimeout(timeout); clearSelection(); onReset(); controls.hidden = true;
    $('sheet-control').hidden = true; $('variable-remove').hidden = false;
    tablist.replaceChildren(); status.textContent = '正在读取文件中的变量…';
    $('encoding-control').hidden = !/\.dta$/i.test(file.name);
    const current = revision;
    parser = new Worker(new URL('./variables-worker.js', import.meta.url));
    const fail = message => {
      if (current !== revision) return;
      clearTimeout(timeout); parser?.terminate(); parser = null; fileInput.value = ''; status.textContent = message;
    };
    parser.onmessage = event => {
      if (event.data.id !== revision) return;
      if (event.data.error) { fail(event.data.error); return; }
      clearTimeout(timeout); parser.terminate(); parser = null; data = event.data.result;
      $('encoding-control').hidden = data.type !== 'dta' || data.version >= 118;
      if (data.type === 'excel') {
        sheet.replaceChildren(...data.sheets.map((s, index) => new Option(`${s.name}（${s.variables.length} 个变量）`, index)));
        $('sheet-control').hidden = data.sheets.length < 2;
        if (!data.sheets.length) { status.textContent = 'Excel 中没有可读取的工作表'; return; }
      }
      useSheet();
    };
    parser.onerror = () => fail('文件解析模块未能运行，请刷新页面后重试');
    parser.postMessage({ file, id: current, encoding: $('variable-encoding').value });
    timeout = setTimeout(() => fail('文件读取耗时过长。Excel 可只保留表头后重试；DTA 请检查文件是否完整。'), 45000);
  }
  fileInput.onchange = () => { const file = fileInput.files[0]; if (file) parse(file); };
  sheet.onchange = () => useSheet(Number(sheet.value));
  $('sheet-prev').onclick = () => useSheet(currentSheet - 1);
  $('sheet-next').onclick = () => useSheet(currentSheet + 1);
  $('variable-encoding').onchange = () => { if (selectedFile) parse(selectedFile); };
  $('variable-filter').oninput = () => { page = 0; render(); };
  $('variables-prev').onclick = () => { page--; render(); tablist.firstChild?.focus(); };
  $('variables-next').onclick = () => { page++; render(); tablist.firstChild?.focus(); };
  $('variable-match-form').onsubmit = event => {
    event.preventDefault();
    if (selected) { meanings.set(selected.id, $('variable-meaning').value); onSelect(selected, variableQuery(selected, $('variable-meaning').value)); }
  };
  $('variable-meaning').oninput = () => { if (selected) meanings.set(selected.id, $('variable-meaning').value); };
  $('variable-remove').onclick = () => {
    revision++; parser?.terminate(); parser = null; clearTimeout(timeout); selectedFile = null; data = null; variables = []; meanings.clear();
    clearSelection(); controls.hidden = true; fileInput.value = ''; $('sheet-control').hidden = true; $('encoding-control').hidden = true;
    $('variable-remove').hidden = true; tablist.replaceChildren(); status.textContent = '选择文件，提取变量后逐个匹配政策。'; onReset();
  };
  tablist.onkeydown = event => {
    const tabs = [...tablist.children], index = tabs.indexOf(document.activeElement);
    if (index < 0 || !['ArrowRight','ArrowLeft','Home','End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
    for (const tab of tabs) tab.tabIndex = -1;
    tabs[next].tabIndex = 0; tabs[next].focus();
  };
  return { clearSelection, hasSelection: () => Boolean(selected) };
}

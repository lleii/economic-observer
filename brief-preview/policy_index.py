"""Unify policy directories and dated editions without executing archived HTML."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
from html import escape
import json
from pathlib import Path
import re
import shutil
import unicodedata
from urllib.parse import urlsplit, urlunsplit


class Catalog(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inside = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and dict(attrs).get('id') == 'policy-catalog-data':
            self.inside = True

    def handle_endtag(self, tag):
        if tag == 'script':
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)


def official(url):
    try:
        p = urlsplit(url)
        return p.scheme in ('http', 'https') and not p.username and not p.password and (
            p.hostname == 'gov.cn' or (p.hostname or '').endswith('.gov.cn'))
    except ValueError:
        return False


def url_key(url):
    p = urlsplit(url)
    return p.hostname.lower(), p.path.rstrip('/'), p.query


def clean(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def collect(root):
    rows = []
    archive = root / 'site-archive/five-policy-coverage.html'
    if archive.exists():
        parser = Catalog()
        parser.feed(archive.read_text(encoding='utf-8'))
        rows.extend((x, '五机关历史政策档案', None) for x in json.loads(''.join(parser.parts))['documents'])
    for name in ('govcn-policy-index.json', 'miit-policy-additions.json', 'policy-history-index.json', 'policy-gov-gazette-index.json', 'candidates.json', 'items.json'):
        path = root / 'data' / name
        if path.exists():
            rows.extend((x, name, None) for x in read(path) if official(x.get('url', '')))
    for path in sorted((root / 'data/policy-web-records').glob('*.json')):
        rows.extend((x, '部门官网历史栏目', None) for x in read(path) if official(x.get('url', '')))
    for folder in ('reading-editions', 'editions'):
        for path in sorted((root / folder).glob('*.json')):
            issue = read(path)
            items = issue.get('items', issue.get('selected', []) + issue.get('support', []))
            rows.extend((x, '每日政策归档', issue.get('date')) for x in items if official(x.get('url', '')))

    records, urls, titles = [], {}, {}
    for row, origin, edition in rows:
        title, url = clean(row.get('title')), clean(row.get('url'))
        if not title or not official(url):
            continue
        day = clean(row.get('published'))
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
            day = ''
        normalized = re.sub(r'[\s《》「」“”"\u3000]+', '', unicodedata.normalize('NFKC', title))
        title_key = (normalized, day)
        is_pdf = urlsplit(url).path.lower().endswith('.pdf')
        key = url_key(url) + ((normalized,) if is_pdf else ())
        document_key = clean(row.get('document_key'))
        record = urls.get(key) or (titles.get(title_key) if not document_key else None)
        if record is None:
            record = dict(id=hashlib.sha256((normalized + '|' + day + ('|' + document_key if document_key else '')).encode()).hexdigest()[:20],
                          title=title, published=day, publisher='', number='', sources=[],
                          urls=[], excerpts=[], editions=[], origins=[], keywords=[])
            records.append(record)
        urls[key] = record
        if not document_key:
            titles[title_key] = record
        if url not in record['urls']:
            fragment = urlsplit(url).fragment
            fragment = fragment if is_pdf and re.fullmatch(r'page=[1-9]\d*', fragment) else ''
            record['urls'].append(urlunsplit(urlsplit(url)._replace(fragment=fragment)))
        publisher = clean(row.get('publisher') or row.get('byline'))
        if publisher and (not record['publisher'] or record['publisher'] == '中国政府网'):
            record['publisher'] = publisher
        number = clean(row.get('number') or row.get('document_number'))
        if number:
            record['number'] = number
        sources = row.get('sources') or [row.get('source', '')]
        for source in sources:
            source = clean(source)
            if source and source not in record['sources']:
                record['sources'].append(source)
        excerpt = clean(row.get('summary') or row.get('takeaway') or row.get('core'))
        if excerpt and excerpt != '暂未提取' and excerpt not in record['excerpts']:
            record['excerpts'].append(excerpt[:600])
        if edition and edition not in record['editions']:
            record['editions'].append(edition)
        if origin not in record['origins']:
            record['origins'].append(origin)
        for keyword in row.get('tags', row.get('keywords', [])):
            if keyword not in record['keywords']:
                record['keywords'].append(keyword)
    for record in records:
        record['publisher'] = record['publisher'] or '、'.join(record['sources']) or '发文机关待核'
        record['url'] = record['urls'][0]
        record['excerpt'] = max(record.pop('excerpts'), key=len, default='')
        record['scope'] = '标题、目录信息及已存摘句' if record['excerpt'] else '标题及目录信息'
        record['text'] = '。'.join(filter(None, [record['title'], record['publisher'], record['number'],
                                                ' '.join(record['keywords']), record['excerpt']]))[:1200]
        record['text_hash'] = hashlib.sha256(record['text'].encode()).hexdigest()
    records.sort(key=lambda x: (x['published'], x['title']), reverse=True)
    if len({x['id'] for x in records}) != len(records):
        raise ValueError('Duplicate policy identifiers')
    return records


def build(root, output):
    records = collect(root)
    registry = read(root / 'policy-agencies.json') if (root / 'policy-agencies.json').exists() else {'agencies': []}
    agencies = []
    progress_path = root / 'data/policy-history-progress.json'
    progress = read(progress_path) if progress_path.exists() else {'completed': {}, 'errors': {}}
    gazette_path = root / 'data/policy-gazette-progress.json'
    gazettes = read(gazette_path) if gazette_path.exists() else {}
    cards = []
    years = list(range(registry.get('from_year', 2015), datetime.now(timezone.utc).year + 1))
    coverage_rows = []
    for agency in registry['agencies']:
        name = agency['name']
        matches = [r for r in records if name in r['sources'] or name in r['publisher'] or agency['library_name'] in r['publisher']]
        completed = {k: v for k, v in progress['completed'].items() if k.startswith(name + '/')}
        failures = {k: v for k, v in progress['errors'].items() if k.startswith(name + '/')}
        empty = [k.split('/')[-1] for k, v in completed.items() if not v['records']]
        state = '有失败年份待重试' if failures else '已检查文件库目录' if completed else '尚未完成目录补录'
        year_counts = {str(year): sum(r['published'].startswith(str(year)) for r in matches) for year in years}
        agencies.append(dict(agency, records=len(matches), records_2015=year_counts.get('2015', 0),
                             year_counts=year_counts, historical_coverage_verified=False,
                             checked_years=len(completed), empty_years=empty, errors=failures))
        coverage_rows.append('<tr><th scope="row">' + escape(name) + '</th>' + ''.join(
            '<td>' + (str(year_counts[str(year)]) if year_counts[str(year)] else '0（待核）') + '</td>' for year in years) + '</tr>')
        web_path = root / 'data/policy-web-checkpoints' / f'{name}.json'
        web = read(web_path) if web_path.exists() else {}
        website_state = web.get('coverage_status', '官网历史栏目尚未完成检查')
        issue_counts = []
        gov_gazette_count=sum('policy-gov-gazette-index.json' in r['origins'] for r in matches)
        if gov_gazette_count:
            issue_counts.append(f'国务院公报收录 {gov_gazette_count} 条')
        gazette_matches = [g for g in gazettes.values() if g.get('agency') == name]
        if gazette_matches:
            issue_counts.append('官方公报：已核验 ' + str(sum(g.get('records', 0) for g in gazette_matches)) +
                                ' 篇；待定位或核验日期 ' + str(sum(len(g.get('unresolved', [])) for g in gazette_matches)) +
                                ' 项；公报访问失败 ' + str(sum(bool(g.get('error')) for g in gazette_matches)) + ' 项')
        if web.get('errors'):
            issue_counts.append(f"访问失败 {len(web['errors'])} 页")
        if web.get('requires_adapter'):
            issue_counts.append(f"动态栏目待适配 {len(web['requires_adapter'])} 页")
        archive = web.get('official_archive_years', {})
        if archive:
            issue_counts.append('官方文件库逐年分页：' + '；'.join(
                f'{part.get("year", year)}年' + ('（原国土资源部）' if part.get('channel') == '168669' else '') +
                f' {part.get("checked_pages", 0)}/{part.get("pages", "?")}页' +
                ('（目录已遍历）' if part.get('directory_checked') else '（未完成）') for year, part in sorted(archive.items())))
        if web.get('official_archive_error'):
            issue_counts.append('官方目录接口待重试：' + web['official_archive_error'][:160])
        website_summary = f'全库2015年本部门记录：{sum(r["published"].startswith("2015") for r in matches)} 条。官网补采：{web.get("records", 0)} 条；2015年：{web.get("year_2015", 0)} 条；待检查分页：{web.get("pending_count", 0)}；{website_state}'
        cards.append('<article class="result"><h2>' + escape(name) + '</h2><p>统一库记录：' + str(len(matches)) +
                     ' 条 · 已检查 ' + str(len(completed)) + ' 个年份 · ' + state + '</p><p>' + escape(website_summary + ('。未完成项：' + '；'.join(issue_counts) if issue_counts else '')) + '</p><p>目录返回零条的年份：' +
                     escape('、'.join(empty) or '无／尚未检查') + '</p>' +
                     ('<p>失败详情：' + escape(str(failures)) + '</p>' if failures else '') + '</article>')
    matrix = '<h2>各部门逐年入库数量</h2><p>下表仅统计已入库记录；有记录不代表该年收全，零条也不代表该年没有政策。目前26个部门均未完成历史完整性验收。</p><div style="overflow-x:auto"><table><thead><tr><th>部门</th>' + ''.join('<th>' + str(y) + '</th>' for y in years) + '</tr></thead><tbody>' + ''.join(coverage_rows) + '</tbody></table></div>'
    coverage = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>26个组成部门政策覆盖｜经济观察</title><link rel="stylesheet" href="policy-search/style.css"><main class="wrap"><a href="policy-search.html">返回智能政策搜索</a><h1>国务院26个组成部门</h1><p>验收目标：每个部门的政策追溯至2015年，并核查前身机构档案。文件库目录检查、官网补采和全文核验分别列示；文件库查完不等于官网历史覆盖完成。</p><p><a href="' + escape(registry.get('source', ''), quote=True) + '">部门名单依据：国发〔2023〕5号</a></p>' + matrix + ''.join(cards) + '</main></html>'
    (output / 'policy-agencies.html').write_text(coverage, encoding='utf-8')
    assets = output / 'policy-search'
    assets.mkdir(parents=True, exist_ok=True)
    corpus_hash = hashlib.sha256(json.dumps([(r['id'], r['text_hash']) for r in records]).encode()).hexdigest()
    payload = dict(version=1, corpus_hash=corpus_hash, updated=datetime.now(timezone.utc).isoformat(),
                   count=len(records), agencies=agencies, records=records)
    (assets / 'policies.json').write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    source = root / 'policy-search'
    for name in ('search.js', 'semantic-worker.js', 'ranking.mjs', 'style.css', 'file-variables.mjs', 'variable-upload.js', 'variables-worker.js'):
        shutil.copyfile(source / name, assets / name)
    shutil.copytree(source / 'vendor', assets / 'vendor', dirs_exist_ok=True)
    template = (source / 'index.html').read_text(encoding='utf-8')
    (output / 'policy-search.html').write_text(template.replace('__POLICY_COUNT__', f'{len(records):,}'), encoding='utf-8')
    print(f'Unified {len(records)} policies; {sum(bool(r["excerpt"]) for r in records)} with stored excerpts')
    return payload

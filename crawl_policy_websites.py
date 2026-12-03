"""Checkpointed official-site policy harvesting; directory checks never imply full coverage."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import argparse
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parent
POLICY = re.compile(r'政策|法规|规章|规范性文件|文件发布|公报|行政许可|政府信息公开|政务公开|通知公告|政策文件|^(?:通知|通报|决定|公告|函|意见|其他文件|总局令|白皮书|信息公开目录历史数据)$')
DOCUMENT = re.compile(r'关于|通知|办法|意见|规定|方案|条例|决定|细则|公告|令[（(第]|规划|指导|标准|批复|核准|名单|目录|清单|准则|规则|规程|制度|要点|计划|措施|指引|战略|白皮书')
STAMP = re.compile(r'(?<!\d)(20\d{2})[年./-](\d{1,2})[月./-](\d{1,2})(?:日)?')
FORMATS = ('.html', '.htm', '.shtml', '.shtm', '.jsp')


def stamp(text):
    match = STAMP.search(text or '')
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            pass
    return ''


def allowed(url, domains):
    try:
        p = urlsplit(url)
        return p.scheme in ('https', 'http') and not p.username and not p.password and any(
            p.hostname == domain or (p.hostname or '').endswith('.' + domain) for domain in domains)
    except ValueError:
        return False


def canonical(url):
    p = urlsplit(url)
    return urlunsplit(p._replace(fragment=''))


def pagination(soup, base):
    links = []
    for a in soup.select('a[href]'):
        if re.search(r'下一页|下页|尾页|末页|^\d+$', a.get_text(strip=True)):
            links.append(urljoin(base, a['href']))
    # TRS static archives disclose page count, basename and extension in this call.
    for total, name, extension in re.findall(
            r'createPageHTML\s*\(\s*(\d+)\s*,\s*\d+\s*,\s*[\'"]([^\'"]+)[\'"]\s*,\s*[\'"]([^\'"]+)[\'"]', str(soup)):
        for page in range(1, int(total)):
            links.append(urljoin(base, f'{name}_{page}.{extension}'))
    # MOT's public template emits the same static filenames with document.write.
    scripts = '\n'.join(node.get_text() for node in soup.select('script:not([src])'))
    count = re.search(r'\bvar\s+countPage\s*=\s*(\d+)', scripts)
    if count and re.search(r'document\.write\([^\n]*index', scripts) and ('prevPage' in scripts or 'nextPage' in scripts):
        for page in range(1, int(count.group(1))):
            links.append(urljoin(base, f'index_{page}.html'))
    return links


def article_date(soup, url, listed=''):
    for node in soup.select('meta[name], meta[property], time[datetime], .pubtime, .publish-time, #pubtime, .date'):
        key = (node.get('name') or node.get('property') or '').lower()
        if node.name == 'meta' and not any(word in key for word in ('date', 'time')):
            continue
        value = stamp(node.get('content') or node.get('datetime') or node.get_text(' ', strip=True))
        if value:
            return value, '正文日期字段'
    if listed:
        return listed, '官网目录日期'
    match = re.search(r'(20\d{2})[/-]?(\d{2})[/-]?(\d{2})', urlsplit(url).path)
    if match:
        try:
            return date(*map(int, match.groups())).isoformat(), '原文地址日期'
        except ValueError:
            pass
    return '', '缺少可核日期'


def document_link(path, host=''):
    # PBC uses /YYYYMMDD.../index.html for documents as well as index.html for channels.
    if re.search(r'/20\d{6}\d*/index\.html?$', path):
        return True
    if (host == 'pbc.gov.cn' or host.endswith('.pbc.gov.cn')) and re.search(r'/(?:\d{7,}|[a-f0-9]{32})/index\.html?$', path):
        return True
    return path.endswith(FORMATS + ('.pdf',)) and not re.search(r'index(?:_\d+)?\.', path)


def directory_date(anchor):
    row = anchor.find_parent('li') or anchor.find_parent('tr')
    if row is None:
        return ''
    text = row.get_text(' ', strip=True)
    # A navigation wrapper containing multiple documents is not a dated row.
    if len(STAMP.findall(text)) != 1:
        return ''
    return stamp(text)


def directory_record(agency, title, url, day):
    publisher = next((n for n in [agency['name']] + agency.get('predecessors', []) if n in title), '发文机关待核')
    return dict(title=title, published=day, url=url, source=agency['name'], sources=[agency['name']],
                publisher=publisher, type='政策解读' if re.search(r'解读|答记者问|问答', title) else '政策文件',
                source_rule='official_website', verification='官网目录日期；目录已索引，政策全文尚未读取')


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    temporary.replace(path)


def harvest(agency, seconds, page_budget, retry_network=False):
    name = agency['name']
    state_path = ROOT / 'data/policy-web-checkpoints' / f'{name}.json'
    records_path = ROOT / 'data/policy-web-records' / f'{name}.json'
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding='utf-8'))
    else:
        seeds = agency['website_seeds'] + [f'https://www.{d}/' for d in agency['domains'][1:]]
        state = dict(name=name, pending=[dict(url=u, kind='hub' if urlsplit(u).path in ('', '/') else 'list', depth=0) for u in seeds],
                     seen=[], errors={}, pages=0, channels=[], requires_adapter=[])
    records = {r.get('document_key', r['url']): r for r in json.loads(records_path.read_text(encoding='utf-8'))} if records_path.exists() else {}
    seen, queued = set(state['seen']), {x['url'] for x in state['pending']}
    if state.get('directory_parser_revision', 0) < 1:
        for channel in state['channels']:
            if not re.search(r'(?:index[^/]*\.(?:s?html?|jsp)|/)$', urlsplit(channel).path):
                continue
            seen.discard(channel)
            if channel not in queued:
                state['pending'].append(dict(url=channel, kind='list', depth=0))
                queued.add(channel)
        state['directory_parser_revision'] = 1
    if agency['domains'][0] == 'pbc.gov.cn' and state.get('link_parser_revision', 0) < 2:
        for channel in state['channels']:
            seen.discard(channel)
            if channel not in queued:
                state['pending'].append(dict(url=channel, kind='list', depth=0))
                queued.add(channel)
        state['link_parser_revision'] = 2
    # New archive entry points must be applied to existing checkpoints too.
    for seed in agency['website_seeds']:
        if seed not in seen and seed not in queued:
            state['pending'].append(dict(url=seed, kind='hub' if urlsplit(seed).path in ('', '/') else 'list', depth=0))
            queued.add(seed)
    if retry_network:
        for failed, reason in list(state['errors'].items()):
            if re.search(r'NameResolutionError|Read timed out|Network is unreachable|502|Temporary failure', reason):
                seen.discard(failed)
                if failed not in queued:
                    state['pending'].insert(0, dict(url=failed, kind='hub' if urlsplit(failed).path in ('', '/') else 'list', depth=0))
                    queued.add(failed)
                state['errors'].pop(failed)
    deadline = time.monotonic() + seconds
    processed = 0

    def enqueue(url, kind, depth=0, title='', listed=''):
        url = canonical(url)
        if (allowed(url, agency['domains']) and url not in seen and url not in queued
                and not re.search(r'\.(jpg|png|gif|css|js|zip|rar|mp4|docx?|xlsx?)($|\?)', url, re.I)):
            entry = dict(url=url, kind=kind, depth=depth, title=title, listed=listed)
            if listed.startswith('2015'):
                state['pending'].insert(0, entry)
            else:
                state['pending'].append(entry)
            queued.add(url)

    with requests.Session() as session:
        session.headers['User-Agent'] = 'Mozilla/5.0 (compatible; EconResearchDaily/1.0; public-policy-index)'
        session.mount('https://', HTTPAdapter(max_retries=Retry(total=1, backoff_factor=1, status_forcelist=[429,502,503,504])))
        while state['pending'] and time.monotonic() < deadline and processed < page_budget:
            state['pending'].sort(key=lambda t: (0 if t.get('listed', '').startswith('2015') or re.search(r'2015', t['url'])
                                                 else .5 if t['kind'] == 'hub' else 1 if t['kind'] == 'list' else 2))
            task = state['pending'].pop(0)
            url, kind, depth = task['url'], task['kind'], task['depth']
            queued.discard(url)
            if url in seen:
                continue
            seen.add(url)
            processed += 1
            try:
                time.sleep(.4)
                response = session.get(url, timeout=(6, 12), stream=True)
                response.raise_for_status()
                if not allowed(response.url, agency['domains']):
                    raise ValueError('跳转离开批准的官网域名')
                if 'application/pdf' in response.headers.get('Content-Type', ''):
                    # Upload paths often contain migration dates; PDF policy dates need a dated directory row.
                    published, basis = task.get('listed', ''), '官网目录日期'
                    if published >= '2015-01-01' and task.get('title'):
                        records[url] = dict(title=task['title'], published=published, url=url, source=name,
                                            sources=[name], publisher=name, type='政策文件', source_rule='official_website',
                                            verification=basis + '；PDF全文尚未提取')
                    response.close()
                    continue
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    raw.extend(chunk)
                    if len(raw) > 5 * 1024 * 1024:
                        response.close()
                        raise ValueError('页面超过大小限制，需单独处理')
                response.close()
                try:
                    text = raw.decode('utf-8-sig')
                except UnicodeDecodeError:
                    text = raw.decode('gb18030', errors='replace')
                soup = BeautifulSoup(text, 'html.parser')
                if re.search(r'验证码|访问验证|安全验证|访问过于频繁', soup.get_text(' ', strip=True)[:1800]):
                    raise ValueError('官网验证或访问限制，未绕过')
                state['pages'] += 1
                declared_title = soup.select_one('meta[name="ArticleTitle"], meta[name="articletitle"]')
                if declared_title and DOCUMENT.search(declared_title.get('content', '')):
                    kind = 'article'
                if kind == 'article':
                    title_node = soup.select_one('meta[name="ArticleTitle"], meta[name="articletitle"], h1, .article h2, #title')
                    title = (title_node.get('content') or title_node.get_text(' ', strip=True)) if title_node else task.get('title', '')
                    published, basis = article_date(soup, url, task.get('listed', ''))
                    if not published:
                        state['errors'][url] = basis
                    elif published >= '2015-01-01' and DOCUMENT.search(title):
                        host = urlsplit(url).hostname or ''
                        restricted = next((pattern for domain, pattern in agency.get('legacy_filters', {}).items() if host == domain or host.endswith('.' + domain)), None)
                        if restricted and not re.search(restricted, title):
                            continue
                        publisher = next((n for n in agency.get('predecessors', []) if n in title), '')
                        declared_source = soup.select_one('meta[name="ContentSource"], meta[name="contentsource"]')
                        if not publisher and declared_source and declared_source.get('content', '').strip() in [name] + agency.get('predecessors', []):
                            publisher = declared_source['content'].strip()
                        publisher = publisher or ('历史发文机关待核' if published < '2018-01-01' and agency.get('predecessors') else '发文机关待核')
                        records[url] = dict(title=title, published=published, url=url, source=name, sources=[name],
                                            publisher=publisher, type='政策解读' if re.search(r'解读|答记者问|问答', title) else '政策文件', source_rule='official_website',
                                            verification=basis + '；已读取官网页面，未声明全文或效力核验')
                    continue
                links = soup.select('a[href]')
                for frame in soup.select('iframe[src], frame[src]'):
                    if frame.get('src'):
                        enqueue(urljoin(response.url, frame['src']), 'list', depth + 1)
                if not links:
                    redirects = []
                    for meta in soup.select('meta[http-equiv]'):
                        if meta.get('http-equiv', '').lower() == 'refresh':
                            match = re.search(r'url\s*=\s*(.+)', meta.get('content', ''), re.I)
                            if match:
                                redirects.append(match[1].strip(' \"\''))
                    redirects += re.findall(r"(?:window\.)?location(?:\.href)?\s*=\s*['\"]([^'\"]+)['\"]", text)
                    redirects += re.findall(r"location\.(?:replace|assign)\(['\"]([^'\"]+)['\"]\)", text)
                    for target in sorted(set(redirects), key=lambda x: (not x.startswith('/'), 'm.' in x)):
                        enqueue(urljoin(response.url, target), 'list', depth + 1)
                    if not redirects and url not in state['requires_adapter']:
                        state['requires_adapter'].append(url)
                found_articles = 0
                for anchor in soup.select('a[href]'):
                    target = urljoin(response.url, anchor['href'])
                    label = (anchor.get('title') or anchor.get_text(' ', strip=True)).strip()
                    if not allowed(target, agency['domains']):
                        continue
                    path = urlsplit(target).path.lower()
                    listed = directory_date(anchor)
                    is_document = kind == 'list' and DOCUMENT.search(label) and len(label) >= 8 and document_link(path, urlsplit(target).hostname or '')
                    if is_document:
                        if not listed or listed >= '2015-01-01':
                            restricted = next((pattern for domain, pattern in agency.get('legacy_filters', {}).items()
                                               if urlsplit(target).hostname == domain or (urlsplit(target).hostname or '').endswith('.' + domain)), None)
                            if restricted and not re.search(restricted, label):
                                continue
                            if listed:
                                key = canonical(target)
                                records.setdefault(key, directory_record(agency, label, key, listed))
                            else:
                                enqueue(target, 'article', title=label, listed=listed)
                            found_articles += 1
                    elif (POLICY.search(label) or re.fullmatch(r'20\d{2}', label) and '2015' <= label <= str(datetime.now().year)) and len(label) <= 45 and depth < 4:
                        enqueue(target, 'list', depth + 1)
                        if target not in state['channels']:
                            state['channels'].append(target)
                for target in pagination(soup, response.url):
                    enqueue(target, 'list', depth)
                if not found_articles and re.search(r'ajax|createPage|pageSize|pageIndex', text) and kind == 'list':
                    if url not in state['requires_adapter']:
                        state['requires_adapter'].append(url)
            except (requests.RequestException, ValueError) as error:
                state['errors'][url] = str(error)
            if processed % 20 == 0:
                state['seen'] = list(seen)
                save(state_path, state)
                save(records_path, list(records.values()))
    state['seen'] = list(seen)
    state.update(updated=datetime.now().astimezone().isoformat(), records=len(records),
                 year_2015=sum(r['published'].startswith('2015') for r in records.values()),
                 pending_count=len(state['pending']),
                 coverage_status='仍有待检查分页' if state['pending'] else '需核查访问失败或动态接口' if state['errors'] or state['requires_adapter'] else '已遍历发现的静态栏目；完整性仍需核验')
    save(state_path, state)
    save(records_path, sorted(records.values(), key=lambda r: r['published'], reverse=True))
    print(json.dumps({k: state[k] for k in ('name','pages','records','year_2015','pending_count','coverage_status')}, ensure_ascii=False), flush=True)
    return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds-per-agency', type=int, default=180)
    parser.add_argument('--pages-per-agency', type=int, default=2000)
    parser.add_argument('--only', action='append')
    parser.add_argument('--retry-network-errors', action='store_true')
    args = parser.parse_args()
    agencies = json.loads((ROOT / 'policy-agencies.json').read_text(encoding='utf-8'))['agencies']
    selected = [a for a in agencies if not args.only or a['name'] in args.only]
    with ThreadPoolExecutor(max_workers=6) as pool:
        states = list(pool.map(lambda a: harvest(a, args.seconds_per_agency, args.pages_per_agency, args.retry_network_errors), selected))
    for agency in selected:
        if agency['domains'][0] == 'mohurd.gov.cn':
            from policy_website_adapters import harvest_mohurd
            adapted = harvest_mohurd(ROOT, agency, args.seconds_per_agency)
            states = [adapted if s['name'] == agency['name'] else s for s in states]
        if agency['domains'][0] == 'mnr.gov.cn':
            from policy_website_adapters import harvest_mnr
            adapted = harvest_mnr(ROOT, agency, args.seconds_per_agency)
            states = [adapted if s['name'] == agency['name'] else s for s in states]
        if agency['domains'][0] == 'miit.gov.cn':
            from policy_website_adapters import harvest_miit
            adapted = harvest_miit(ROOT, agency, args.seconds_per_agency)
            states = [adapted if s['name'] == agency['name'] else s for s in states]
    path = ROOT / 'data/policy-web-progress.json'
    previous = {x['name']: x for x in json.loads(path.read_text(encoding='utf-8'))} if path.exists() else {}
    previous.update({x['name']: x for x in states})
    fields = ('name','updated','pages','records','year_2015','pending_count','coverage_status','official_archive_years','official_archive_error')
    save(path, [{k: previous[a['name']][k] for k in fields if k in previous[a['name']]} for a in agencies if a['name'] in previous])


if __name__ == '__main__':
    main()

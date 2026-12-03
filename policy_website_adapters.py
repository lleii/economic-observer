"""Read official public archive APIs using the parameters published by their own pages."""
from datetime import datetime
import hashlib
import json
import math
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import requests


def unit_directory(html, year):
    from crawl_policy_websites import stamp, DOCUMENT
    soup = BeautifulSoup(html, 'html.parser')
    pager = soup.select_one('div[querydata]')
    if not pager:
        raise ValueError('官方目录未返回可核验的分页总数')
    paging = json.loads(pager['querydata'].replace("'", '"'))
    rows = []
    dated_rows = 0
    for tr in soup.select('tr'):
        anchor = tr.select_one('a[href]')
        if not anchor:
            continue
        cells = tr.select('td')
        day = stamp(cells[-1].get_text(' ', strip=True)) if cells else ''
        if not day.startswith(str(year)):
            raise ValueError('官网未应用年份过滤，停止本分区')
        dated_rows += 1
        title = anchor.get_text(' ', strip=True)
        if DOCUMENT.search(title):
            rows.append(dict(title=title, published=day, url=urljoin('https://www.mohurd.gov.cn/', anchor['href']),
                             number=cells[-2].get_text(' ', strip=True) if len(cells) > 2 else ''))
    total, size, page = int(paging['count']), int(paging['rows']), int(paging['pageNo'])
    expected = min(size, max(0, total - (page - 1) * size))
    if dated_rows != expected:
        raise ValueError(f'目录分页记录数量不完整：{dated_rows}/{expected}')
    return rows, total, size


def harvest_mohurd(root, agency, seconds):
    from crawl_policy_websites import save, allowed
    from govcn_policy import official_url
    name = agency['name']
    path = root / 'data/policy-web-checkpoints' / f'{name}.json'
    record_path = root / 'data/policy-web-records' / f'{name}.json'
    state = json.loads(path.read_text(encoding='utf-8'))
    rows = {r['url']: r for r in json.loads(record_path.read_text(encoding='utf-8'))}
    partitions = state.setdefault('official_archive_years', {})
    entry = 'https://www.mohurd.gov.cn/gongkai/zc/wjk/index.html'
    deadline = time.monotonic() + seconds
    try:
        with requests.Session() as session:
            session.headers['User-Agent'] = 'Mozilla/5.0 (compatible; EconResearchDaily/1.0; public-policy-index)'
            response = session.get(entry, timeout=(6, 15))
            response.raise_for_status()
            node = BeautifulSoup(response.content.decode('utf-8'), 'html.parser').select_one('script[querydata][url]')
            if not node:
                raise ValueError('官方目录接口声明缺失')
            query = json.loads(node['querydata'].replace("'", '"'))
            endpoint = urljoin(entry, node['url'])
            if not allowed(endpoint, agency['domains']):
                raise ValueError('接口超出批准域名')
            for year in range(2015, datetime.now().year + 1):
                part = partitions.setdefault(str(year), dict(next_page=1, checked_pages=0, records=0))
                today = datetime.now().date().isoformat()
                if year == datetime.now().year and part.get('directory_checked') and part.get('checked_at') != today:
                    part.update(next_page=1, checked_pages=0, records=0, directory_checked=False)
                if part.get('directory_checked'):
                    continue
                while time.monotonic() < deadline:
                    page = part['next_page']
                    search = dict(createDate=f'{year}-01-01 - {year}-12-31')
                    params = dict(query, paramJson=json.dumps(dict(pageNo=page, pageSize=30, loadEnabled=True,
                                                                  search=json.dumps(search))))
                    time.sleep(.4)
                    response = session.get(endpoint, params=params, timeout=(6, 15))
                    response.raise_for_status()
                    html = response.json()['data']['html']
                    docs, total, size = unit_directory(html, year)
                    digest = hashlib.sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest()
                    if page > 1 and docs and digest == part.get('last_page_digest'):
                        raise ValueError('官方接口重复返回同一页，未标记完成')
                    for doc in docs:
                        if not official_url(doc['url']):
                            state.setdefault('unresolved_archive_links', {})[doc['url']] = '目录原文不是可核验的政府站点'
                            continue
                        publisher = name if allowed(doc['url'], agency['domains']) else '官网转载，发文机关待核'
                        rows[doc['url']] = dict(doc, source=name, sources=[name], publisher=publisher,
                                              type='政策文件', source_rule='official_website',
                                              verification='官网文件库目录成文日期；已索引目录，未声明全文或效力核验')
                    part.update(total=total, pages=math.ceil(total / size), next_page=page + 1,
                                checked_pages=page, records=part['records'] + len(docs), last_page_digest=digest,
                                directory_checked=page >= math.ceil(total / size), checked_at=today)
                    part.pop('error', None)
                    save(path, state)
                    save(record_path, list(rows.values()))
                    if part['directory_checked']:
                        print(f'mohurd/{year}: checked {page} pages; {part["records"]} policy records', flush=True)
                        break
                if time.monotonic() >= deadline:
                    break
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        state['official_archive_error'] = str(error)
    else:
        state.pop('official_archive_error', None)
    state.update(records=len(rows), year_2015=sum(r['published'].startswith('2015') for r in rows.values()),
                 updated=datetime.now().astimezone().isoformat(), coverage_status='官方文件库逐年核查中；完整性仍需核验')
    save(path, state)
    save(record_path, sorted(rows.values(), key=lambda r: r['published'], reverse=True))
    return state

"""Read official public archive APIs using the parameters published by their own pages."""
from datetime import datetime
import hashlib
import json
import math
import re
import time
from urllib.parse import urljoin, urlsplit, parse_qs
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests


def miit_result(payload, year):
    from crawl_policy_websites import allowed
    if str(payload.get('code')) != '200' or payload.get('success') is not True:
        raise ValueError('工信部检索未返回成功结果')
    bucket = payload['data']['searchResult']
    groups = bucket.get('dataResults') or []
    records = []
    def day(value):
        if not value or int(value) <= 0:
            return ''
        return datetime.fromtimestamp(int(value)/1000, ZoneInfo('Asia/Shanghai')).date().isoformat()
    for group in groups:
        variants = group.get('groupData') or [group]
        for variant in variants:
            row = variant['data']
            publication = day(row.get('deploytime'))
            if not publication.startswith(str(year)):
                raise ValueError('工信部接口未应用请求年份过滤')
            title = BeautifulSoup(row.get('title') or row.get('title_text') or '', 'html.parser').get_text(' ', strip=True)
            url = urljoin('https://www.miit.gov.cn/', row['url'])
            if not title or not allowed(url, ['miit.gov.cn']):
                raise ValueError('工信部检索标题或原文域名无效')
            published = day(row.get('createdate')) or publication
            if published < '2015-01-01':
                continue
            key = 'miit-' + (variant.get('pkValue') or hashlib.sha256(url.encode()).hexdigest())
            records.append(dict(title=title, url=url, document_key=key, published=published,
                                publication_date=publication, number=row.get('filenumbername') or '',
                                publisher=row.get('publishgroupname') or '工业和信息化部',
                                source='工业和信息化部', sources=['工业和信息化部'], type='政策文件', source_rule='official_website',
                                verification='工信部官网文件发布检索：发文日期优先，缺失时采用官网发布日期；未逐篇核验全文或效力'))
    return records, int(bucket['total']), len(groups)


def harvest_miit(root, agency, seconds):
    from crawl_policy_websites import save
    name = agency['name']
    path = root / 'data/policy-web-checkpoints' / f'{name}.json'
    record_path = root / 'data/policy-web-records' / f'{name}.json'
    state = json.loads(path.read_text(encoding='utf-8'))
    rows = {r.get('document_key', r['url']): r for r in json.loads(record_path.read_text(encoding='utf-8'))}
    partitions = state.setdefault('official_archive_years', {})
    deadline = time.monotonic() + seconds
    base = 'https://www.miit.gov.cn/search-front-server/'
    try:
        with requests.Session() as session:
            session.headers.update({'User-Agent':'Mozilla/5.0 (compatible; EconResearchDaily/1.0; public-policy-index)',
                                    'Referer':'https://www.miit.gov.cn/search/zcwjk.html?category=183&websiteid=110000000000000'})
            response = session.get(base + 'api/structure/list-category', params=dict(websiteid='110000000000000', searchid=183), timeout=(6,20))
            response.raise_for_status()
            categories = response.json()['data']['categories']
            category = next(c['iid'] for c in categories if c['name'].strip() == '文件发布')
            for year in range(2015, datetime.now().year + 1):
                part = partitions.setdefault(str(year), dict(next_page=1, checked_pages=0, read_rows=0, records=0))
                today = datetime.now().date().isoformat()
                if year == datetime.now().year and part.get('directory_checked') and part.get('checked_at') != today:
                    part.update(next_page=1, checked_pages=0, read_rows=0, records=0, directory_checked=False)
                if part.get('directory_checked'):
                    continue
                while time.monotonic() < deadline:
                    page = part['next_page']
                    params = dict(websiteid='110000000000000', scope='basic', q='', pg=30, cateid=category,
                                  pos='title_text,infocontent,titlepy', begin=f'{year}-01-01', end=f'{year}-12-31',
                                  dateField='deploytime', group='distinct', level=6, p=page,
                                  sortFields='[{"name":"deploytime","type":"desc"}]',
                                  selectFields='title,title_text,url,deploytime,createdate,publishtime,filenumbername,publishgroupname')
                    time.sleep(.4)
                    response = session.get(base + 'api/search/info', params=params, timeout=(6,20))
                    response.raise_for_status()
                    docs, total, read_rows = miit_result(response.json(), year)
                    if total != part.get('total', total) or read_rows != min(30, max(0, total-(page-1)*30)):
                        raise ValueError('工信部目录总数变化或本页条数不完整')
                    digest = hashlib.sha256(json.dumps([d['document_key'] for d in docs]).encode()).hexdigest()
                    if page > 1 and docs and digest == part.get('last_page_digest'):
                        raise ValueError('工信部检索重复返回同一页')
                    rows.update({d['document_key']:d for d in docs})
                    pages = max(1, math.ceil(total/30))
                    part.update(total=total, pages=pages, checked_pages=page, next_page=page+1,
                                read_rows=part['read_rows']+read_rows, records=part['records']+len(docs),
                                last_page_digest=digest, checked_at=today, directory_checked=page>=pages)
                    save(path,state)
                    save(record_path,list(rows.values()))
                    if part['directory_checked']:
                        print(f'miit/{year}: checked {page} pages; {part["records"]} policy entries',flush=True)
                        break
                if time.monotonic() >= deadline:
                    break
    except (requests.RequestException, ValueError, KeyError, TypeError, StopIteration) as error:
        state['official_archive_error'] = str(error)
    else:
        state.pop('official_archive_error',None)
    state.update(records=len(rows),year_2015=sum(r['published'].startswith('2015') for r in rows.values()),
                 updated=datetime.now().astimezone().isoformat(),coverage_status='官网文件发布目录逐年核查中；完整性仍需核验')
    save(path,state)
    save(record_path,sorted(rows.values(),key=lambda r:r['published'],reverse=True))
    return state


def mnr_directory(html, year):
    from crawl_policy_websites import stamp, DOCUMENT, allowed
    soup = BeautifulSoup(html, 'html.parser')
    total_match = re.search(r'找到相关结果约\s*(\d+)\s*条', soup.get_text(' ', strip=True))
    if not total_match:
        raise ValueError('历史目录未声明结果数量')
    docs, read_rows = [], 0
    for tr in soup.select('tr'):
        cells = tr.find_all('td', recursive=False)
        if len(cells) != 4:
            continue
        day = stamp(cells[-1].get_text(' ', strip=True))
        anchor = next((a for a in cells[1].select('a[href]') if allowed(a['href'], ['mnr.gov.cn'])), None)
        if not day or anchor is None:
            continue
        if not day.startswith(str(year)):
            raise ValueError('历史目录返回的日期超出请求年份')
        read_rows += 1
        title = anchor.get_text(' ', strip=True)
        if not DOCUMENT.search(title):
            continue
        issuer = ''
        for cell in cells[1].select('td'):
            if cell.get_text(strip=True) == '发布机构':
                value = cell.find_next_sibling('td')
                issuer = value.get_text(' ', strip=True) if value else ''
        docs.append(dict(title=title, published=day, url=anchor['href'],
                         number=cells[2].get_text(' ', strip=True), publisher=issuer or '历史发文机关待核'))
    last = soup.select_one('a.last-page[href]')
    total = int(total_match.group(1))
    pages = max(1, math.ceil(total / 50))
    if last and int(parse_qs(urlsplit(last['href']).query)['page'][0]) != pages:
        raise ValueError('历史目录总数与尾页不一致')
    return docs, total, pages, read_rows


def harvest_mnr(root, agency, seconds):
    from crawl_policy_websites import save
    name = agency['name']
    path = root / 'data/policy-web-checkpoints' / f'{name}.json'
    record_path = root / 'data/policy-web-records' / f'{name}.json'
    state = json.loads(path.read_text(encoding='utf-8'))
    rows = {r.get('document_key', r['url']): r for r in json.loads(record_path.read_text(encoding='utf-8'))}
    partitions = state.setdefault('official_archive_years', {})
    deadline = time.monotonic() + seconds
    selections = [(year, '168669') for year in range(2015, 2019)] + [(year, '216640') for year in range(2018, datetime.now().year + 1)]
    try:
        with requests.Session() as session:
            session.headers['User-Agent'] = 'Mozilla/5.0 (compatible; EconResearchDaily/1.0; public-policy-index)'
            for year, channel in selections:
                part = partitions.setdefault(f'{year}@{channel}', dict(year=year, channel=channel, next_page=1, checked_pages=0, records=0, read_rows=0))
                today = datetime.now().date().isoformat()
                if year == datetime.now().year and part.get('directory_checked') and part.get('checked_at') != today:
                    part.update(next_page=1, checked_pages=0, records=0, read_rows=0, directory_checked=False)
                if part.get('directory_checked'):
                    continue
                while time.monotonic() < deadline:
                    page = part['next_page']
                    query = dict(channelid=channel, searchword=f"pubdate>='{year}-01-01' and pubdate<'{year+1}-01-01'", perpage=50, page=page)
                    time.sleep(.4)
                    response = session.get('https://search.mnr.gov.cn/was5/web/search', params=query, timeout=(6, 20))
                    response.raise_for_status()
                    docs, total, pages, read_rows = mnr_directory(response.content.decode('utf-8'), year)
                    if total != part.get('total', total):
                        raise ValueError('目录总数在遍历中变化，需重新核验')
                    digest = hashlib.sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest()
                    if page > 1 and docs and digest == part.get('last_page_digest'):
                        raise ValueError('历史检索重复返回同一页')
                    if read_rows != min(50, max(0, total - (page - 1) * 50)):
                        raise ValueError('历史检索分页条数不完整')
                    for doc in docs:
                        rows[doc['url']] = dict(doc, source=name, sources=[name], type='政策文件', source_rule='official_website',
                                              verification='官网历史信息公开检索日期；目录已索引，原文链接未逐条核验')
                    part.update(total=total, pages=pages, checked_pages=page, next_page=page + 1,
                                read_rows=part['read_rows'] + read_rows, records=part['records'] + len(docs),
                                last_page_digest=digest, checked_at=today,
                                directory_checked=page >= pages and part['read_rows'] + read_rows == total)
                    save(path, state)
                    save(record_path, list(rows.values()))
                    if part['directory_checked']:
                        print(f'mnr/{year}/{channel}: checked {page} pages; {part["records"]} policy records', flush=True)
                        break
                if time.monotonic() >= deadline:
                    break
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        state['official_archive_error'] = str(error)
    else:
        state.pop('official_archive_error', None)
    state.update(records=len(rows), year_2015=sum(r['published'].startswith('2015') for r in rows.values()),
                 updated=datetime.now().astimezone().isoformat(), coverage_status='官方历史检索逐年核查中；完整性仍需核验')
    save(path, state)
    save(record_path, sorted(rows.values(), key=lambda r: r['published'], reverse=True))
    return state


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
    rows = {r.get('document_key', r['url']): r for r in json.loads(record_path.read_text(encoding='utf-8'))}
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

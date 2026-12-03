"""Read the JSON feed that powers China Government Network's latest-policy list."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from html import unescape
import re
from threading import Lock, local
import time
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import requests


SOURCE = '中国政府网'
LIST_URL = 'https://www.gov.cn/zhengce/zuixin/'
FEED_URL = LIST_URL + 'ZUIXINZHENGCE.json'
BODY = '#UCAP-CONTENT, .pages_content, .article-content, .trs_editor_view, #zoom'


def official_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ''
    return parts.scheme in ('http', 'https') and not parts.username and (host == 'gov.cn' or host.endswith('.gov.cn'))


def plain(value):
    return ' '.join(unescape(value).split())


def read_index(session, feed_url=FEED_URL):
    response = session.get(feed_url, timeout=(10, 25))
    response.raise_for_status()
    if not official_url(response.url):
        raise ValueError('最新政策数据离开政府网站域名')
    payload = response.json()
    if not isinstance(payload, list) or not payload:
        raise ValueError('最新政策列表为空或结构发生变化')
    entries = {}
    for row in payload:
        title = plain(row['TITLE'])
        if '<' in title:
            title = BeautifulSoup(title, 'html.parser').get_text(' ', strip=True)
        url = row['URL'].strip()
        published = date.fromisoformat(row['DOCRELPUBTIME'].strip())
        if not title or not official_url(url):
            raise ValueError(f'最新政策数据出现无效条目：{url}')
        entries.setdefault(url, dict(title=title, published=published.isoformat(), url=url, source=SOURCE,
                                     type='政策文件', source_rule='govcn_latest'))
    return list(entries.values())


def summarize(paragraphs):
    sentences = (sentence.strip() for text in paragraphs for sentence in re.findall(r'[^。！？]+[。！？]', text))
    eligible = [sentence for sentence in sentences if 32 <= len(sentence) <= 80 and
                sentence.count('“') == sentence.count('”') and
                not sentence.startswith(('新华社', '本报讯', '近日', '第一章', '第二章', '第三章'))]
    return next(iter(eligible), '暂未提取')


def department_signature(body, agency):
    if body is None:
        return False
    signature = re.compile(rf'(?:中华人民共和国)?{re.escape(agency)}(?:办公厅)?')
    if any(signature.fullmatch(plain(value)) for value in body.stripped_strings):
        return True
    for paragraph in body.select('p[style], p[align], td[align]'):
        if paragraph.get('align') != 'right' and not re.search(r'text-align\s*:\s*right', paragraph.get('style', '')):
            continue
        line = plain(paragraph.get_text(' ', strip=True))
        if agency in line and not re.search(r'[。！？；]', line):
            return True
    return False


def inspect(session, item, tagging):
    enriched = dict(item, tags=[], summary='暂未提取', byline=item['source'],
                    detail_status='待核验', evidence_status='正文待核')
    time.sleep(.35)
    try:
        response = session.get(item['url'], timeout=(8, 14))
        response.raise_for_status()
        if not official_url(response.url):
            raise ValueError('原文跳转至非政府域名')
        text = response.content.decode('utf-8-sig', errors='replace')
        soup = BeautifulSoup(text, 'html.parser')
        body = soup.select_one(BODY)
        paragraphs = list(dict.fromkeys(plain(p.get_text(' ', strip=True)) for p in body.select('p'))) if body else []
        if body and not paragraphs:
            paragraphs = [plain(line) for line in body.get_text('\n', strip=True).splitlines()]
        paragraphs = [line for line in paragraphs if len(line) >= 20]
        if item.get('source_rule') in ('miit_library', 'department_library'):
            agency = item['source']
            aliases = {'人力资源和社会保障部': ('人力资源社会保障部',), '国家卫生健康委员会': ('国家卫生健康委', '国家卫健委'), '国家民族事务委员会': ('国家民委',)}
            names = (agency, *aliases.get(agency, ()))
            enriched['department_verified'] = any(name in item.get('publisher', '') or department_signature(body, name) for name in names)
        enriched.update(detail_status='原文已核验', tags=tagging(item['title'], paragraphs), summary=summarize(paragraphs),
                        evidence_status='正文已提取' if paragraphs else '正文待核')
    except (requests.RequestException, ValueError) as error:
        enriched.update(detail_status='原文暂未核验', diagnostic=str(error))
    return enriched


def inspect_index(entries, tagging, report=None, workers=5):
    if not entries:
        return []
    thread_data = local()
    lock = Lock()
    sessions = []
    finished = 0

    def find(entry):
        nonlocal finished
        if not hasattr(thread_data, 'session'):
            thread_data.session = requests.Session()
            with lock:
                sessions.append(thread_data.session)
        if report:
            with lock:
                report('核验政策原文', entry['title'], entry['url'], finished, len(entries))
        result = inspect(thread_data.session, entry, tagging)
        with lock:
            finished += 1
        return result

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(find, entries))
    finally:
        for session in sessions:
            session.close()

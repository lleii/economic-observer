"""Fetch the Industrial and Information Technology ministry's officially indexed files."""

from datetime import date
from math import ceil
import re

from bs4 import BeautifulSoup

from govcn_policy import official_url, plain


SOURCE = '工业和信息化部'
ALIASES = {'中央网信办': '国家互联网信息办公室', '国家发展改革委': '国家发展和改革委员会', '市场监管总局': '国家市场监督管理总局'}
API = 'https://sousuo.www.gov.cn/search-gov/data'
LIBRARY = 'https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?t=zhengcelibrary_bm'
PAGE_SIZE = 50
BOOK_TITLE = re.compile(r'《[^《》]+》')


def read_department_index(session, years, report=None, source=SOURCE):
    years = tuple(years)
    items = {}
    pages_read = 0
    indexed = {}
    for position, year in enumerate(years):
        page = 1
        pages = 1
        total = None
        rows_read = 0
        while page <= pages:
            params = dict(t='zhengcelibrary_bm', bmfl=ALIASES.get(source, source), bmpubyear=str(year), q='', p=page, n=PAGE_SIZE)
            if report:
                report('读取政策文件库分类', f'{year} 年第 {page} / {pages} 页', LIBRARY, position, len(years))
            response = session.get(API, params=params, timeout=(8, 20))
            response.raise_for_status()
            if not official_url(response.url):
                raise ValueError('工信部分类跳转至非政府网站')
            data = response.json()
            if str(data.get('code')) == '1001' and page == 1:
                indexed[year] = 0
                break
            if str(data.get('code')) != '200':
                raise ValueError(f'政策文件库没有返回 {year} 年第 {page} 页数据')
            bucket = data['searchVO']['catMap']['bumenfile']
            if page == 1:
                total = int(bucket['totalCount'])
                pages = max(1, ceil(total / int(data['searchVO']['pageSize'])))
                indexed[year] = total
            if int(bucket['totalCount']) != total:
                raise ValueError(f'{year} 年政策文件数量在翻页时发生变化')
            rows = bucket['listVO']
            rows_read += len(rows)
            for row in rows:
                title = plain(BeautifulSoup(row['title'], 'html.parser').get_text(' ', strip=True))
                published = date.fromisoformat(row['pubtimeStr'].replace('.', '-'))
                url = row['url']
                agency = plain(row.get('puborg') or '')
                if published.year != year or not title or not official_url(url):
                    raise ValueError(f'政策文件库工信部分类数据不一致：{url}')
                items.setdefault(url, dict(title=title, published=published.isoformat(), source=source, url=url,
                                           type='政策文件', source_rule='miit_library', publisher=agency,
                                           document_number=plain(row.get('pcode') or '')))
            pages_read += 1
            page += 1
        if total is not None and rows_read != total:
            raise ValueError(f'{year} 年页面只读取到 {rows_read} / {total} 条')
    return list(items.values()), dict(pages=pages_read, indexed=indexed)

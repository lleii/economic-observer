"""Index individually dated policies from reviewed official gazette layouts without an LLM."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

import requests

from crawl_policy_websites import allowed, save, stamp, DOCUMENT

ROOT = Path(__file__).resolve().parent
ISSUERS = ('水利部', '水利部办公厅', '全国节约用水办公室', '农业部', '农业部办公厅',
           '国务院办公厅', '财政部办公厅', '国家卫生计生委', '国家卫生计生委办公厅',
           '国家卫生和计划生育委员会', '食品药品监管总局', '国家食品药品监督管理总局')


def toc_entries(lines):
    entries, buffer = [], ''
    for line in lines:
        line = re.sub(r'\s+', '', line)
        if not buffer and not re.match(r'(?:中华人民共和国|水利部|农业部|国家卫生|国务院)', line):
            continue
        buffer += line
        match = re.search(r'(?:[.．·…／/]{1,}|(?<=\D))([1-9]\d{0,2})$', buffer)
        # Water's page numbers are separate spans and must be separate lines.
        if re.fullmatch(r'\d{1,3}', line) and len(buffer) > len(line):
            title, page = buffer[:-len(line)], int(line)
        elif match and re.search(r'[.．·…／/]', buffer[:match.end()]):
            title, page = buffer[:match.start()], int(match.group(1))
        else:
            continue
        title = re.sub(r'[.．·…]+$', '', title)
        if DOCUMENT.search(title):
            entries.append(dict(title=title, page=page))
        buffer = ''
    return entries


def signature_date(text):
    compact = re.sub(r'\s+', '', text)
    values = []
    for issuer in ISSUERS:
        for match in re.finditer(re.escape(issuer) + r'(20\d{2}年\d{1,2}月\d{1,2}日)', compact):
            day = stamp(match.group(1))
            if day:
                values.append(day)
    return values[0] if len(set(values)) == 1 else ''


def regulation_date(text, title, publisher):
    compact = re.sub(r'\s+', '', text)
    if re.sub(r'\s+', '', title) not in compact[:1000]:
        raise ValueError('规章正文标题与目录不一致')
    match = re.search(r'(20\d{2}年\d{1,2}月\d{1,2}日).{0,15}' + re.escape(publisher) + r'令.{0,15}公布', compact[:1500])
    return stamp(match.group(1)) if match else ''


def parse_gazette(data, source):
    import fitz
    records, unresolved, entries = [], [], []
    with fitz.open(stream=data, filetype='pdf') as pdf:
        if source['layout'] == 'regulation':
            body = '\n'.join(p.get_text() for p in pdf)
            day = regulation_date(body, source['title'], source['publisher'])
            if not day or day < '2015-01-01':
                return [], [dict(title=source['title'], reason='规章公布日期尚未核验')]
            key = hashlib.sha256((source['url']+source['title']+day).encode()).hexdigest()
            return [dict(title=source['title'], published=day, source=source['agency'], sources=[source['agency']],
                         publisher=source['publisher'], url=source['url']+'#page=1', document_key=key,
                         type='政策文件',source_rule='official_gazette',verification='机关发布的规章标准文本：公布日期；未核验现行效力',
                         summary=re.sub(r'\s+',' ',body)[:600])], []
        for page_index in source['toc_pages']:
            page = pdf[page_index]
            w, h = page.rect.width, page.rect.height
            if source['layout'] == 'water':
                rect = fitz.Rect(.34*w, .30*h, .92*w, .90*h)
            elif source['layout'] == 'agriculture':
                rect = fitz.Rect(.10*w, (.30 if page_index == 0 else .03)*h, .67*w, .91*h)
            else:
                rect = fitz.Rect(.40*w, .26*h, .92*w, .91*h)
            if source['layout'] == 'water':
                blocks = sorted(page.get_text('blocks', clip=rect), key=lambda b: (round(b[1]/4), b[0]))
                lines = [b[4].strip() for b in blocks]
            else:
                lines = page.get_text('text', clip=rect, sort=True).splitlines()
            entries.extend(toc_entries(lines))
        counts = Counter(e['page'] for e in entries)
        for i, entry in enumerate(entries):
            start = entry['page'] + source['page_offset']
            end = entries[i+1]['page'] + source['page_offset'] if i+1 < len(entries) else len(pdf)
            if counts[entry['page']] > 1 or not 0 <= start < end <= len(pdf):
                unresolved.append(dict(entry, reason='同页多篇文件或页码需单独定位'))
                continue
            body = '\n'.join(pdf[p].get_text() for p in range(start, end))
            day = signature_date(body)
            if not day:
                unresolved.append(dict(entry, reason='未找到唯一可核验的机关署名日期'))
                continue
            if day < '2015-01-01':
                continue
            compact = re.sub(r'\s+', '', body)
            number = re.search(r'[\u4e00-\u9fff]{1,12}〔20\d{2}〕\d+号', compact)
            issuer = '国务院办公厅' if entry['title'].startswith('国务院办公厅') else source['publisher']
            key = hashlib.sha256((source['url'] + entry['title'] + day).encode()).hexdigest()
            records.append(dict(title=entry['title'], published=day, source=source['agency'], sources=[source['agency']],
                                publisher=issuer, number=number.group() if number else '',
                                url=source['url'] + f'#page={start+1}', document_key=key,
                                type='政策文件', source_rule='official_gazette',
                                verification='官方公报目录、正文及唯一机关署名日期；未核验现行效力',
                                summary=re.sub(r'\s+', ' ', body)[:600]))
    return records, unresolved


def main():
    agencies = json.loads((ROOT / 'policy-agencies.json').read_text(encoding='utf-8'))['agencies']
    sources = json.loads((ROOT / 'policy-gazettes.json').read_text(encoding='utf-8'))
    progress_path = ROOT / 'data/policy-gazette-progress.json'
    progress = json.loads(progress_path.read_text(encoding='utf-8')) if progress_path.exists() else {}
    for source in sources:
        if progress.get(source['url'], {}).get('parsed'):
            continue
        agency = next(a for a in agencies if a['name'] == source['agency'])
        try:
            if not allowed(source['url'], agency['domains']):
                raise ValueError('公报来源超出批准的机关域名')
            with requests.get(source['url'], timeout=(6, 20), stream=True) as response:
                response.raise_for_status()
                if not allowed(response.url, agency['domains']):
                    raise ValueError('公报跳转离开批准域名')
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    raw.extend(chunk)
                    if len(raw) > 15 * 1024 * 1024:
                        raise ValueError('公报超过大小限制')
            records, unresolved = parse_gazette(bytes(raw), source)
            path = ROOT / 'data/policy-web-records' / f'{source["agency"]}.json'
            rows = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
            merged = {r.get('document_key', r['url']): r for r in rows}
            merged.update({r['document_key']: r for r in records})
            save(path, list(merged.values()))
            progress[source['url']] = dict(agency=source['agency'], records=len(records), unresolved=unresolved,
                                           parsed=True, scope='所列公报中的已核验文件；不表示该部门全年覆盖完成')
            print(source['agency'], len(records), 'dated policies;', len(unresolved), 'entries need review', flush=True)
        except (requests.RequestException, ValueError, RuntimeError) as error:
            progress[source['url']] = dict(agency=source['agency'], error=str(error), parsed=False)
        save(progress_path, progress)


if __name__ == '__main__':
    main()

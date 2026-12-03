"""Resume ministry policy indexing from the State Council Gazette's declared issue catalog."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
import requests

from crawl_policy_websites import save, stamp

ROOT = Path(__file__).resolve().parent
HEADERS = {'User-Agent':'Mozilla/5.0 (compatible; EconResearchDaily/1.0; public-policy-index)'}


def government_gazette(url):
    p = urlsplit(url)
    return p.scheme == 'https' and p.hostname == 'www.gov.cn' and p.path.startswith('/gongbao/') and not p.username


def title_agencies(title, agencies):
    prefix = re.split(r'关于|令[（(]|公告|通知', title, maxsplit=1)[0]
    matches, publishers = [], []
    for agency in agencies:
        aliases = [agency['name'],agency['library_name']] + agency.get('predecessors',[])
        if agency['domains'][0]=='mohrss.gov.cn':
            aliases.append('人力资源社会保障部')
        for alias in aliases:
            if alias in prefix:
                matches.append(agency['name'])
                publishers.append(alias)
                break
    return list(dict.fromkeys(matches)), list(dict.fromkeys(publishers))


def promulgation_date(body):
    for paragraph in body.select('p'):
        if 'right' not in (paragraph.get('align','')+' '+paragraph.get('style','')).lower():
            continue
        text = paragraph.get_text(' ',strip=True)
        day = stamp(re.sub(r'\s+','',text))
        if day and len(text)<180:
            return day
    raise ValueError('公报原文未找到可核验的署名日期')


def fetch(task):
    try:
        if not government_gazette(task['url']):
            raise ValueError('URL超出国务院公报域名和路径')
        time.sleep(.4)
        with requests.get(task['url'], headers=HEADERS, timeout=(6,18), stream=True) as response:
            response.raise_for_status()
            if not government_gazette(response.url):
                raise ValueError('跳转离开国务院公报')
            raw=bytearray()
            for chunk in response.iter_content(65536):
                raw.extend(chunk)
                if len(raw)>2*1024*1024:
                    raise ValueError('页面超过大小限制')
        try:
            html=raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            html=raw.decode('gb18030')
        return task,html,None
    except (requests.RequestException,ValueError) as error:
        return task,None,str(error)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--seconds',type=int,default=180)
    parser.add_argument('--retry-unresolved',action='store_true')
    args=parser.parse_args()
    agencies=json.loads((ROOT/'policy-agencies.json').read_text(encoding='utf-8'))['agencies']
    state_path=ROOT/'data/policy-gov-gazette-progress.json'
    record_path=ROOT/'data/policy-gov-gazette-index.json'
    state=json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else dict(issues_pending=[],issues_checked=[],documents_pending=[],documents_checked=[],errors={})
    records={r['url']:r for r in json.loads(record_path.read_text(encoding='utf-8'))} if record_path.exists() else {}
    deadline=time.monotonic()+args.seconds
    index_url='https://www.gov.cn/gongbao/gbgl.json'
    response=requests.get(index_url,headers=HEADERS,timeout=(6,20))
    response.raise_for_status()
    index=response.json()[0]['values']
    known={x['url'] for x in state['issues_pending']}|set(state['issues_checked'])
    for year,issues in index.items():
        year=int(year.replace('年',''))
        if year<2015:
            continue
        for issue in issues.values():
            url=issue['gname']
            if government_gazette(url) and url not in known:
                state['issues_pending'].append(dict(url=url,kind='issue',year=year))
                known.add(url)
    state['issues_pending'].sort(key=lambda t:(t['year'],t['url']))
    # Failed reads remain explicitly unresolved and are retried once per invocation.
    for url,error in list(state['errors'].items()):
        if not args.retry_unresolved and not re.search(r'timed out|Connection|502|503|504|NameResolution',error['error']):
            continue
        task=error['task']
        queue=state['issues_pending'] if task['kind']=='issue' else state['documents_pending']
        if not any(t['url']==url for t in queue):
            queue.append(task)
        state['errors'].pop(url)
    with ThreadPoolExecutor(max_workers=4) as pool:
        while time.monotonic()<deadline and (state['issues_pending'] or state['documents_pending']):
            queue=state['documents_pending'] if state['documents_pending'] else state['issues_pending']
            batch=queue[:4]
            del queue[:4]
            for task,html,error in pool.map(fetch,batch):
                if error:
                    state['errors'][task['url']]=dict(task=task,error=error)
                    continue
                soup=BeautifulSoup(html,'html.parser')
                if task['kind']=='issue':
                    queued={x['url'] for x in state['documents_pending']}|set(state['documents_checked'])
                    for a in soup.select('a[href]'):
                        url=urljoin(task['url'],a['href'])
                        title=a.get_text(' ',strip=True)
                        if not government_gazette(url) or not re.search(r'/content_\d+\.html?$',urlsplit(url).path) or url in queued:
                            continue
                        sources,publishers=title_agencies(title,agencies)
                        if sources:
                            state['documents_pending'].append(dict(url=url,title=title,sources=sources,publishers=publishers,kind='document',year=task['year']))
                            queued.add(url)
                    state['issues_checked'].append(task['url'])
                else:
                    body=soup.select_one('#UCAP-CONTENT, .pages_content, #zoom')
                    try:
                        if body is None:
                            raise ValueError('公报正文容器缺失')
                        day=promulgation_date(body)
                    except ValueError as error:
                        state['errors'][task['url']]=dict(task=task,error=str(error))
                        continue
                    if day>='2015-01-01':
                        records[task['url']]=dict(title=task['title'],published=day,url=task['url'],
                                                 source=task['sources'][0],sources=task['sources'],publisher='、'.join(task['publishers']),
                                                 document_key='gov-gazette-'+hashlib.sha256(task['url'].encode()).hexdigest(),
                                                 type='政策文件',source_rule='official_gazette',summary=body.get_text(' ',strip=True)[:600],
                                                 verification='国务院公报目录及原文署名日期；未核验现行效力')
                    state['documents_checked'].append(task['url'])
            state.update(records=len(records),scope='国务院公报中可识别发文机关的26部门文件；不等于部门全部政策覆盖')
            save(state_path,state)
            save(record_path,sorted(records.values(),key=lambda r:r['published'],reverse=True))
    print(json.dumps(dict(records=len(records),issues_checked=len(state['issues_checked']),issues_pending=len(state['issues_pending']),
                          documents_pending=len(state['documents_pending']),unresolved=len(state['errors'])),ensure_ascii=False))


if __name__=='__main__':
    main()

"""Resume directory backfill using the website's existing government-library crawler."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from miit_policy import read_department_index

ROOT = Path(__file__).resolve().parent
AGENCIES = tuple(dict.fromkeys([a['name'] for a in json.loads((ROOT / 'policy-agencies.json').read_text(encoding='utf-8'))['agencies']] + ['中央网信办', '市场监管总局', '国家知识产权局']))


def write(path, value):
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--from-year', type=int, default=2015)
    parser.add_argument('--refresh', action='store_true')
    args = parser.parse_args()
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    if not 1900 <= args.from_year <= now.year:
        parser.error('Invalid starting year')
    output = ROOT / 'data/policy-history-index.json'
    progress = ROOT / 'data/policy-history-progress.json'
    records = {r['url']: r for r in json.loads(output.read_text(encoding='utf-8'))} if output.exists() else {}
    state = json.loads(progress.read_text(encoding='utf-8')) if progress.exists() else {'completed': {}, 'errors': {}}
    state.update(updated=now.isoformat(), from_year=args.from_year, through_year=now.year, agencies=list(AGENCIES),
                 scope='国务院政策文件库机关分类目录；不表示已读取全部政策全文')
    with requests.Session() as session:
        session.headers['User-Agent'] = 'Mozilla/5.0 (compatible; EconResearchDaily/1.0)'
        session.mount('https://', HTTPAdapter(max_retries=Retry(total=3, backoff_factor=1, status_forcelist=[429,500,502,503,504])))
        for agency in AGENCIES:
            for year in range(args.from_year, now.year + 1):
                key = f'{agency}/{year}'
                if key in state['completed'] and year < now.year and not args.refresh:
                    continue
                try:
                    rows, scope = read_department_index(session, [year], source=agency)
                    for row in rows:
                        row['source_rule'] = 'department_library'
                        records[row['url']] = row
                    state['completed'][key] = dict(records=len(rows), pages=scope['pages'], updated=now.isoformat())
                    state['errors'].pop(key, None)
                    write(output, sorted(records.values(), key=lambda r: (r['published'],r['url']), reverse=True))
                    print(f'{key}: {len(rows)} records, {scope["pages"]} pages', flush=True)
                except (requests.RequestException, ValueError, KeyError, TypeError) as error:
                    state['errors'][key] = str(error)
                    print(f'{key}: failed: {error}', flush=True)
                write(progress, state)
                time.sleep(.4)
    state['total_records'] = len(records)
    write(progress, state)
    if state['errors']:
        raise SystemExit(f'Backfill incomplete: {len(state["errors"])} agency/year partitions need retry; progress saved')


if __name__ == '__main__':
    main()

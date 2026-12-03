"""Capture public archive entry pages for adapter development; never execute remote scripts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

from bs4 import BeautifulSoup
import requests

from crawl_policy_websites import allowed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    agencies = json.loads(Path('policy-agencies.json').read_text(encoding='utf-8'))['agencies']
    jobs = [(a, u) for a in agencies for u in dict.fromkeys(a['website_seeds'])]

    def inspect(job):
        agency, url = job
        item = dict(agency=agency['name'], url=url)
        try:
            response = requests.get(url, timeout=(6, 15), stream=True,
                                    headers={'User-Agent': 'Mozilla/5.0 (compatible; EconResearchDaily/1.0; public-policy-index)'})
            item.update(status=response.status_code, final_url=response.url)
            if not allowed(response.url, agency['domains']):
                raise ValueError('redirect left approved official domains')
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_content(65536):
                raw.extend(chunk)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError('page exceeded diagnostic size limit')
            filename = hashlib.sha256(url.encode()).hexdigest()[:16] + '.html'
            (args.output / filename).write_bytes(raw)
            soup = BeautifulSoup(bytes(raw), 'html.parser')
            item.update(file=filename, anchors=len(soup.select('a[href]')),
                        scripts=[s.get('src') for s in soup.select('script[src]')],
                        frames=[s.get('src') for s in soup.select('iframe[src]')])
            response.close()
        except (requests.RequestException, ValueError) as error:
            item['error'] = str(error)
        return item

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(inspect, jobs))
    (args.output / 'manifest.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'Checked {len(results)} public archive entries; {sum("error" not in r for r in results)} readable')


if __name__ == '__main__':
    main()

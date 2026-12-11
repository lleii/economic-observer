"""Fail the workflow when Pages has not published the expected reading edition."""
import argparse
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen


def verify(base, day):
    for page in ('', 'today.html', f'reading-{day}.html', 'archive.html'):
        request = Request(base.rstrip('/') + '/' + page + '?publication=' + day,
                          headers={'User-Agent': 'EconomicObservatory-PublicationCheck'})
        with urlopen(request, timeout=20) as response:
            text = response.read().decode('utf-8')
            if response.status != 200 or day not in text:
                raise ValueError(f'{page or "home"}: expected edition {day} is absent')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', required=True)
    parser.add_argument('--attempts', type=int, default=12)
    parser.add_argument('--delay', type=float, default=5)
    args = parser.parse_args()
    day = max(json.loads(p.read_text(encoding='utf-8-sig'))['date']
              for p in Path('reading-editions').glob('*.json'))
    for attempt in range(args.attempts):
        try:
            verify(args.base, day)
            print(f'Verified published edition {day}: homepage, today, issue, archive')
            return
        except Exception as error:
            if attempt + 1 == args.attempts:
                raise
            print(f'Pages pending: {type(error).__name__}; retrying', flush=True)
            time.sleep(args.delay)


if __name__ == '__main__':
    main()

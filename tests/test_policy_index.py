import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

SPEC = importlib.util.spec_from_file_location('policy_index', Path(__file__).resolve().parents[1] / 'brief-preview/policy_index.py')
index = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(index)


class PolicyIndexTests(unittest.TestCase):
    def test_distinct_official_identifiers_keep_generic_announcements_separate(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'data').mkdir()
            rows=[dict(title='中华人民共和国工业和信息化部公告',published='2015-01-02',url=f'https://www.miit.gov.cn/{n}.html',document_key=n) for n in ['a','b']]
            (root/'data/items.json').write_text(json.dumps(rows),encoding='utf-8')
            records=index.collect(root)
            self.assertEqual(len(records),2)
            self.assertEqual(len({r['id'] for r in records}),2)

    def test_different_documents_in_same_gazette_remain_separate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'data').mkdir()
            rows = [dict(title='水利部关于管理的通知', published='2015-01-02', url='https://www.mwr.gov.cn/gazette.pdf#page=3'),
                    dict(title='水利部关于建设的通知', published='2015-01-02', url='https://www.mwr.gov.cn/gazette.pdf#page=3')]
            (root / 'data/items.json').write_text(json.dumps(rows), encoding='utf-8')
            records = index.collect(root)
            self.assertEqual(len(records), 2)
            self.assertTrue(all(r['url'].endswith('#page=3') for r in records))

    def test_archive_and_new_dates_unified_and_metadata_enriched(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'site-archive').mkdir()
            (root / 'data').mkdir()
            (root / 'reading-editions').mkdir()
            (root / 'editions').mkdir()
            old = dict(title='数据流通管理办法', url='http://www.gov.cn/old.htm', published='2001-03-01',
                       publisher='国务院', number='国发〔2001〕1号', sources=['国务院'])
            script = '<script type="application/json" id="policy-catalog-data">' + json.dumps({'documents': [old]}) + '</script>'
            (root / 'site-archive/five-policy-coverage.html').write_text(script, encoding='utf-8')
            enriched = {**old, 'url': 'https://www.gov.cn/old.htm#section', 'summary': '数据流通应当保护合法权益。'}
            latest = dict(title='企业创新支持政策', url='https://www.miit.gov.cn/new.html', published='2026-12-02', source='工业和信息化部')
            (root / 'data/govcn-policy-index.json').write_text(json.dumps([enriched]), encoding='utf-8')
            (root / 'reading-editions/2026-12-03.json').write_text(json.dumps({'date': '2026-12-03', 'items': [latest]}), encoding='utf-8')
            records = index.collect(root)
            self.assertEqual(len(records), 2)
            previous = next(x for x in records if x['published'] == '2001-03-01')
            self.assertEqual(previous['excerpt'], enriched['summary'])
            self.assertIn('已存摘句', previous['scope'])
            self.assertEqual(records[0]['editions'], ['2026-12-03'])
            self.assertEqual(len({x['id'] for x in records}), 2)
            self.assertEqual([x['text_hash'] for x in records], [x['text_hash'] for x in index.collect(root)])

    def test_untrusted_links_excluded(self):
        for url in ['javascript:alert(1)', 'https://gov.cn.evil.test/policy', 'https://user@www.gov.cn/a', 'https://example.com/a']:
            self.assertFalse(index.official(url))
        self.assertTrue(index.official('https://www.ndrc.gov.cn/a'))

    def test_catalog_is_data_only(self):
        parser = index.Catalog()
        parser.feed('<script>throw new Error("not data")</script><script type="application/json" id="policy-catalog-data">{"documents": []}</script>')
        self.assertEqual(json.loads(''.join(parser.parts)), {'documents': []})


if __name__ == '__main__':
    unittest.main()

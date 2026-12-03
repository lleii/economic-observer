import unittest
from bs4 import BeautifulSoup
from crawl_policy_websites import allowed, article_date, pagination, document_link
from policy_website_adapters import unit_directory


class WebsiteArchiveTests(unittest.TestCase):
    def test_pbc_dated_index_is_document_but_channel_index_is_not(self):
        self.assertTrue(document_link('/zhengce/2026120308492568945/index.html'))
        self.assertFalse(document_link('/zhengce/125207/index.html'))
        self.assertFalse(document_link('/zhengce/index_12.html'))
        self.assertTrue(document_link('/tiaofasi/144941/144957/5916164/index.html', 'www.pbc.gov.cn'))
        self.assertFalse(document_link('/tiaofasi/144941/144957/index.html', 'www.pbc.gov.cn'))

    def test_official_directory_rejects_ignored_year_and_truncated_page(self):
        html = '''<table><tr><td>1</td><td><a href="/policy.html">关于建设管理的通知</a></td>
          <td>建办〔2015〕1号</td><td>2015-01-02</td></tr></table>
          <div queryData="{'rows':'30','count':'1','pageNo':'1'}"></div>'''
        rows, total, size = unit_directory(html, 2015)
        self.assertEqual((rows[0]['published'], total, size), ('2015-01-02', 1, 30))
        with self.assertRaises(ValueError):
            unit_directory(html, 2016)
        with self.assertRaises(ValueError):
            unit_directory(html.replace("'count':'1'", "'count':'2'"), 2015)

    def test_publication_metadata_wins_over_2015_mention(self):
        soup = BeautifulSoup('<meta name="PubDate" content="2026-12-03"><h1>回顾2015年政策</h1>', 'html.parser')
        self.assertEqual(article_date(soup, 'https://www.moe.gov.cn/a.html', '2015-01-01')[0], '2026-12-03')

    def test_real_2015_metadata_and_original_url(self):
        soup = BeautifulSoup('<h1>关于教育工作的通知</h1>', 'html.parser')
        self.assertEqual(article_date(soup, 'https://www.moe.gov.cn/srcsite/A02/s7049/201502/t20150212_189347.html')[0], '2015-02-12')

    def test_static_archive_pagination_uses_declared_page_count(self):
        soup = BeautifulSoup('<script>createPageHTML(3,0,"index","html")</script>', 'html.parser')
        self.assertEqual(pagination(soup, 'https://www.moe.gov.cn/policies/index.html'),
                         ['https://www.moe.gov.cn/policies/index_1.html', 'https://www.moe.gov.cn/policies/index_2.html'])

    def test_official_domain_boundaries(self):
        self.assertTrue(allowed('https://www.moe.gov.cn/a', ['moe.gov.cn']))
        self.assertFalse(allowed('https://moe.gov.cn.evil.test/a', ['moe.gov.cn']))
        self.assertFalse(allowed('https://user@www.moe.gov.cn/a', ['moe.gov.cn']))

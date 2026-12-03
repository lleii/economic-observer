import unittest
from bs4 import BeautifulSoup
from crawl_policy_websites import allowed, article_date, pagination


class WebsiteArchiveTests(unittest.TestCase):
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

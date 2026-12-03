import unittest
from bs4 import BeautifulSoup
from crawl_policy_websites import allowed, article_date, pagination, document_link, directory_date, directory_record
from policy_website_adapters import unit_directory, mnr_directory, miit_result
from collect_policy_gazettes import toc_entries, signature_date, regulation_date
from collect_gov_gazettes import promulgation_date, title_agencies


class WebsiteArchiveTests(unittest.TestCase):
    def test_gov_gazette_uses_signature_not_approval_or_effective_date(self):
        soup=BeautifulSoup('<div><p>2015年11月6日批准，自2016年3月1日起施行。</p><p style="text-align:right">部长 王毅 2015年11月19日</p></div>','html.parser')
        self.assertEqual(promulgation_date(soup.div),'2015-11-19')

    def test_gov_gazette_issuer_matches_title_prefix_not_policy_subject(self):
        a={'name':'人力资源和社会保障部','library_name':'人力资源和社会保障部','domains':['mohrss.gov.cn']}
        self.assertEqual(title_agencies('人力资源社会保障部关于管理的通知',[a])[0],[a['name']])
        self.assertEqual(title_agencies('财政部关于人力资源社会保障部预算的通知',[a])[0],[])

    def test_regulation_uses_promulgation_instead_of_effective_date(self):
        self.assertEqual(regulation_date('领事认证办法（2015年11月19日中华人民共和国外交部令第2号公布，自2016年3月1日起施行）', '领事认证办法','外交部'),'2015-11-19')

    def test_miit_timestamp_and_grouped_results_use_official_date(self):
        payload = {'code':'200','success':True,'data':{'searchResult':{'total':1,'dataResults':[
            {'groupData':[{'pkValue':'abc','data':{'title':'工业和信息化部关于管理的通知',
              'url':'/art/2020/policy.html','createdate':'0','deploytime':'1451552260000'}}]}]}}}
        rows,total,count=miit_result(payload,2015)
        self.assertEqual((total,count),(1,1))
        self.assertEqual(rows[0]['published'],'2015-12-31')
        with self.assertRaises(ValueError):
            miit_result(payload,2020)

    def test_gazette_date_requires_unique_issuer_signature(self):
        self.assertEqual(signature_date('正文提到2015年1月1日\n农业部\n2015年7月31日'), '2015-07-31')
        self.assertEqual(signature_date('农业部2015年7月31日\n农业部2015年8月1日'), '')
        self.assertEqual(signature_date('2015年1月1日'), '')

    def test_wrapped_gazette_toc_keeps_title_and_printed_page(self):
        rows = toc_entries(['农业部关于印发管理办法', '的通知 ／14'])
        self.assertEqual(rows, [{'title': '农业部关于印发管理办法的通知', 'page': 14}])

    def test_mnr_uses_directory_date_instead_of_migration_url_date(self):
        html = '''<p>找到相关结果约1条</p><table><tr><td>2015-001</td><td>
          <a href="http://g.mnr.gov.cn/201701/t20170123_1428943.html">国土资源部关于管理的通知</a>
          <table><tr><td>发布机构</td><td>国土资源部</td></tr></table></td>
          <td>国土资发〔2015〕1号</td><td>2015年05月15日</td></tr></table>'''
        rows, total, pages, count = mnr_directory(html, 2015)
        self.assertEqual((total, pages, count), (1, 1, 1))
        self.assertEqual(rows[0]['published'], '2015-05-15')
        self.assertEqual(rows[0]['publisher'], '国土资源部')
        with self.assertRaises(ValueError):
            mnr_directory(html, 2017)

    def test_dated_directory_does_not_borrow_other_documents_date(self):
        soup = BeautifulSoup('<li><a href="a.html">关于管理的通知</a><span>2015-03-01</span></li>', 'html.parser')
        self.assertEqual(directory_date(soup.a), '2015-03-01')
        soup = BeautifulSoup('<li><a href="a.html">关于管理的通知</a><span>2015-03-01</span><a href="b.html">其他通知</a><span>2026-03-01</span></li>', 'html.parser')
        self.assertEqual(directory_date(soup.a), '')

    def test_directory_keeps_historical_issuer_and_discloses_index_scope(self):
        row = directory_record({'name': '自然资源部', 'predecessors': ['国土资源部']}, '国土资源部关于管理的通知', 'https://g.mnr.gov.cn/a.html', '2015-03-01')
        self.assertEqual(row['publisher'], '国土资源部')
        self.assertIn('全文尚未读取', row['verification'])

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

    def test_mot_declared_static_pagination(self):
        soup = BeautifulSoup('<script>var countPage = 3; var prevPage=0; document.write("index" + "_" + prevPage + ".html");</script>', 'html.parser')
        self.assertEqual(pagination(soup, 'https://xxgk.mot.gov.cn/gz/'),
                         ['https://xxgk.mot.gov.cn/gz/index_1.html', 'https://xxgk.mot.gov.cn/gz/index_2.html'])

    def test_official_domain_boundaries(self):
        self.assertTrue(allowed('https://www.moe.gov.cn/a', ['moe.gov.cn']))
        self.assertFalse(allowed('https://moe.gov.cn.evil.test/a', ['moe.gov.cn']))
        self.assertFalse(allowed('https://user@www.moe.gov.cn/a', ['moe.gov.cn']))

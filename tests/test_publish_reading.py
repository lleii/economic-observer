from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from publish_reading import make_issue, publish, save_snapshot, SHANGHAI, write_json


DAY = date(2026, 12, 3)
POLICY = dict(minimum_articles_per_section=2, recent_supplement_window_days=7,
              exclude_publishers=["经济观察报"], exclusion_domains=["eeo.com.cn"])
SOURCES = {"人民日报": dict(domain="paper.people.com.cn"),
           "中国政府网": dict(domain="gov.cn", govcn_latest=True),
           "工业和信息化部": dict(domain="miit.gov.cn", miit_library=True)}


def row(key="one", **changes):
    data = dict(title=key, published="2026-12-02", source="人民日报",
                url=f"https://paper.people.com.cn/{key}.html", type="观点评论",
                tags=["人工智能"], summary="来源正文摘句。", evidence_status="正文已提取")
    return {**data, **changes}


class ReadingTests(unittest.TestCase):
    def test_previous_day_and_labeled_supplements(self):
        issue = make_issue([row(), row("older", published="2026-12-01"),
                            row("today", published="2026-12-03"),
                            row("too-old", published="2026-11-25")], DAY, POLICY, SOURCES)
        self.assertEqual(issue["material"], "2026-12-02")
        self.assertEqual([x["title"] for x in issue["items"]], ["one", "older"])
        self.assertNotIn("recent_supplement", issue["items"][0])
        self.assertTrue(issue["items"][1]["recent_supplement"])

    def test_pending_or_failed_fetches_are_not_published(self):
        issue = make_issue([row(), row("pending", evidence_status="正文待核"),
                            row("failed", detail_status="原文暂未核验")], DAY, POLICY, SOURCES)
        self.assertEqual(len(issue["items"]), 1)

    def test_only_configured_sources_and_official_hosts(self):
        issue = make_issue([row(), row("spoof", url="https://paper.people.com.cn.evil.example/a"),
                            row("unknown", source="其他来源"),
                            row("credentials", url="https://user@paper.people.com.cn/a"),
                            row("excluded", url="https://eeo.com.cn/a")], DAY, POLICY, SOURCES)
        self.assertEqual(len(issue["items"]), 1)

    def test_policy_without_tags_and_miit_verification(self):
        rows = [row("policy", source="中国政府网", url="https://www.gov.cn/a", type="政策文件", tags=[]),
                row("miit", source="工业和信息化部", url="https://www.gov.cn/b",
                    source_rule="miit_library", department_verified=False)]
        issue = make_issue(rows, DAY, POLICY, SOURCES)
        self.assertEqual(len(issue["items"]), 1)
        self.assertEqual(issue["items"][0]["section"], 1)
        self.assertEqual(issue["items"][0]["keywords"], [])

    def test_duplicate_links_and_titles(self):
        issue = make_issue([row(), row("alias", url="https://paper.people.com.cn/one.html#ref"),
                            row(url="http://paper.people.com.cn/mirror.html")], DAY, POLICY, SOURCES)
        self.assertEqual(len(issue["items"]), 1)

    def test_supplements_stop_at_section_target(self):
        issue = make_issue([row("a"), row("b"), row("older", published="2026-12-01")], DAY, POLICY, SOURCES)
        self.assertEqual(len(issue["items"]), 2)

    def test_no_empty_issue_or_faked_summary(self):
        with self.assertRaises(ValueError):
            make_issue([row(evidence_status="正文待核")], DAY, POLICY, SOURCES)
        issue = make_issue([row(summary="暂未提取")], DAY, POLICY, SOURCES)
        self.assertNotIn("takeaway_kind", issue["items"][0])

    def test_strict_previous_day_policy(self):
        issue = make_issue([row(), row("older", published="2026-12-01")], DAY,
                           {**POLICY, "strict_previous_day": True}, SOURCES)
        self.assertEqual(len(issue["items"]), 1)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        write_json(self.root / "source-policy.json", POLICY)
        write_json(self.root / "data/candidates.json", [row()])
        write_json(self.root / "data/candidate_run.json",
                   dict(updated="2026-12-03T07:00:00+08:00", sources=[dict(lists=1)]))
        (self.root / "sources.yaml").write_text('sources:\n  - name: 人民日报\n    domain: paper.people.com.cn\n', encoding="utf-8")
        self.now = datetime(2026, 12, 3, 7, 10, tzinfo=SHANGHAI)

    def test_create_and_retry_preserve_existing_edition(self):
        publish(self.root, DAY, self.now)
        path = self.root / "reading-editions/2026-12-03.json"
        original = path.read_bytes()
        write_json(self.root / "data/candidates.json", [row("different")])
        publish(self.root, DAY, self.now)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(json.loads((self.root / "data/publication_run.json").read_text(encoding="utf-8"))["outcome"], "already_published")

    def test_stale_collection_cannot_create_fresh_issue(self):
        write_json(self.root / "data/candidate_run.json",
                   dict(updated="2026-12-02T07:00:00+08:00", sources=[dict(lists=1)]))
        with self.assertRaises(ValueError):
            publish(self.root, DAY, self.now)
        self.assertFalse((self.root / "reading-editions/2026-12-03.json").exists())

    def test_total_collection_failure_preserves_previous_issue(self):
        write_json(self.root / "data/candidate_run.json",
                   dict(updated="2026-12-03T07:00:00+08:00", sources=[dict(lists=0)]))
        with self.assertRaises(ValueError):
            publish(self.root, DAY, self.now)

    def test_new_snapshot_only_never_overwrites_published_snapshot(self):
        output = self.root / "preview"
        output.mkdir()
        source = output / "reading-2026-12-03.html"
        source.write_text("first", encoding="utf-8")
        save_snapshot(self.root, DAY, output)
        source.write_text("replacement", encoding="utf-8")
        save_snapshot(self.root, DAY, output)
        self.assertEqual((self.root / "site-archive" / source.name).read_text(encoding="utf-8"), "first")


if __name__ == "__main__":
    unittest.main()

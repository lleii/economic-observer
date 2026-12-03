"""Publish source-checked reading data through the existing static-site builder."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parent
SHANGHAI = ZoneInfo("Asia/Shanghai")
MEDIA = {"人民日报", "经济日报", "光明日报", "求是", "新华社"}
TYPES = {"新闻动态", "观点评论", "政策解读", "政策文件"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def link_key(url):
    parts = urlsplit(url)
    return parts.hostname, parts.path.rstrip("/"), parts.query


def reading_item(row, day, policy, sources):
    """Only surface dated, fetched source text; never upgrade pending checks."""
    try:
        published = date.fromisoformat(row["published"])
        parts = urlsplit(row["url"])
        source = row["source"]
        title = row["title"].strip()
    except (KeyError, TypeError, ValueError):
        return None
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username
            or parts.password or not title or row.get("type") not in TYPES):
        return None
    if row.get("evidence_status") != "正文已提取":
        return None
    if row.get("detail_status") not in (None, "原文已核验"):
        return None
    if any(name in source for name in policy.get("exclude_publishers", [])):
        return None
    host = parts.hostname.lower()
    if any(host == domain or host.endswith("." + domain) for domain in policy.get("exclusion_domains", [])):
        return None
    configured = sources.get(source)
    if configured is None:
        return None
    domain = configured["domain"]
    allowed = host == domain or host.endswith("." + domain)
    if configured.get("govcn_latest") or configured.get("miit_library") or configured.get("ndrc_orders") or configured.get("department_library"):
        allowed = host == "gov.cn" or host.endswith(".gov.cn")
    if not allowed:
        return None
    if row.get("source_rule") in ("miit_library", "department_library") and row.get("department_verified") is not True:
        return None
    material = day - timedelta(days=1)
    window = max(1, int(policy.get("recent_supplement_window_days", 7)))
    if not material - timedelta(days=window - 1) <= published <= material:
        return None
    if policy.get("strict_previous_day") and published != material:
        return None
    summary = row.get("summary") or "暂未提取"
    item = dict(title=title, source=source, published=published.isoformat(),
                url=urlunsplit(parts._replace(fragment="")), type=row["type"],
                keywords=row.get("tags", []), section=0 if source in MEDIA else 1,
                takeaway=summary, verification="自动采集已读取来源正文并核对发布日期；未作人工编辑审阅。")
    if summary != "暂未提取":
        item["takeaway_kind"] = "正文摘句"
    if published < material:
        item["recent_supplement"] = True
    for key in ("source_rule", "publisher", "document_number"):
        if key in row:
            item[key] = row[key]
    return item


def make_issue(rows, day, policy, sources):
    eligible = [item for row in rows if (item := reading_item(row, day, policy, sources))]
    eligible.sort(key=lambda x: (x["published"], x["type"] == "政策文件", x["title"]), reverse=True)
    seen_urls, seen_titles, items = set(), set(), []
    minimum = int(policy.get("minimum_articles_per_section", 5))
    for supplement in (False, True):
        for item in eligible:
            if bool(item.get("recent_supplement")) != supplement:
                continue
            if supplement and sum(x["section"] == item["section"] for x in items) >= minimum:
                continue
            url = link_key(item["url"])
            title = (re.sub(r"\s+", "", item["title"]), item["source"], item["published"])
            if url in seen_urls or title in seen_titles:
                continue
            seen_urls.add(url)
            seen_titles.add(title)
            items.append(item)
    if not items:
        raise ValueError("没有可发布的已核验材料，保留线上上一期，不生成空期刊")
    items.sort(key=lambda x: (x["section"], -date.fromisoformat(x["published"]).toordinal(), x["title"]))
    return dict(date=day.isoformat(), material=(day - timedelta(days=1)).isoformat(),
                status="自动阅读", items=items)


def publish(root, day, now):
    path = root / "reading-editions" / f"{day}.json"
    snapshot = root / "site-archive" / f"reading-{day}.html"
    if path.exists():
        issue = read_json(path)
        if issue.get("date") != day.isoformat() or not issue.get("items"):
            raise ValueError("已有当日期刊无效，需要核对")
        outcome = "already_published"
    else:
        if snapshot.exists():
            raise ValueError("当日原刊已存在，拒绝重建或覆盖")
        run = read_json(root / "data" / "candidate_run.json")
        updated = datetime.fromisoformat(run["updated"])
        if updated.tzinfo is None or updated.astimezone(SHANGHAI).date() != day:
            raise ValueError("候选采集不是本期当天运行的结果，保留上一期")
        if not any(source.get("lists", 0) > 0 for source in run.get("sources", [])):
            raise ValueError("全部来源采集失败，保留上一期")
        import yaml
        config = yaml.safe_load((root / "sources.yaml").read_text(encoding="utf-8-sig"))
        sources = {source["name"]: source for source in config["sources"]}
        issue = make_issue(read_json(root / "data" / "candidates.json"), day,
                           read_json(root / "source-policy.json"), sources)
        write_json(path, issue)
        outcome = "created"
    report = dict(updated=now.isoformat(), issue=issue["date"], material=issue["material"],
                  outcome=outcome, articles=len(issue["items"]),
                  sections={str(section): sum(item["section"] == section for item in issue["items"])
                            for section in range(3)},
                  supplements=sum(bool(item.get("recent_supplement")) for item in issue["items"]))
    write_json(root / "data" / "publication_run.json", report)
    print(json.dumps(report, ensure_ascii=False))
    return issue


def save_snapshot(root, day, output):
    source = output / f"reading-{day}.html"
    destination = root / "site-archive" / source.name
    if not source.is_file():
        raise ValueError("构建未生成本期原刊快照")
    if not destination.exists():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    print(f"Preserved snapshot {destination.name}: {hashlib.sha256(destination.read_bytes()).hexdigest()}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--save-snapshot-from", type=Path)
    args = parser.parse_args()
    now = datetime.now(SHANGHAI)
    day = args.date or now.date()
    if args.save_snapshot_from:
        save_snapshot(args.root, day, args.save_snapshot_from)
    else:
        publish(args.root, day, now)


if __name__ == "__main__":
    main()

"""Build the public digest from the configured official sources."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import html
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests
import yaml

from crawler_progress import CrawlerProgress
from govcn_policy import inspect_index, official_url, read_index
from miit_policy import read_department_index

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SHANGHAI = ZoneInfo("Asia/Shanghai")
CATEGORIES = ("新闻动态", "观点评论", "政策解读", "政策文件")
DATE = re.compile(r"(?<!\d)(20\d\d)[./年-](0?[1-9]|1[0-2])[./月-](0?[1-9]|[12]\d|3[01])(?!\d)")
EDITION_DATE = re.compile(r"/(20\d\d)-?(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])/")
DATE_META = ('meta[name="publishdate"], meta[name="PubDate"], meta[name="pubdate"], '
             'meta[name="publishDate"], meta[name="publish_time"], meta[name="PubTime"], '
             'meta[property="article:published_time"]')
MISSING = "暂未提取"


def parse_date(pattern, value):
    match = pattern.search(value)
    if match:
        try:
            return date(*(int(part) for part in match.groups()))
        except ValueError:
            pass
    return None


def trusted(url, domain):
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme in ("http", "https") and (host == domain or host.endswith("." + domain))


def clean(text):
    return re.sub(r"\s+", " ", text).strip()


def fetch(session, url, domain):
    time.sleep(0.35)
    response = session.get(url, timeout=(8, 15))
    response.raise_for_status()
    if not trusted(response.url, domain):
        raise ValueError("重定向离开官方域名")
    try:
        text = response.content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = response.content.decode("gb18030", errors="replace")
    return BeautifulSoup(text, "html.parser"), response.url


def links(soup, base, source, pattern):
    for anchor in soup.select("a[href]"):
        link = urljoin(base, anchor["href"]).split("#", 1)[0].split("?", 1)[0]
        if trusted(link, source["domain"]) and re.fullmatch(pattern, urlsplit(link).path):
            yield link, anchor


def published(soup, link, edition, listed):
    if edition:
        return parse_date(EDITION_DATE, link)
    for node in soup.select(DATE_META + ', time[datetime], .pubtime, .pubTime, .article-time, '
                            '.time, #pubtime, .publish-time, .date, .source, .info, #source'):
        value = node.get("content") or node.get("datetime") or node.get_text(" ", strip=True)
        if stamp := parse_date(DATE, value):
            return stamp
    return listed


def keywords(title, paragraphs, topics):
    body = " ".join(paragraphs)
    scores = {
        topic: 12 * sum(word in title for word in words)
        + sum(min(body.count(word), 4) for word in words)
        for topic, words in topics.items()
    }
    ranked = sorted(scores, key=scores.get, reverse=True)
    tags = [name for name in ranked if scores[name]][:4]
    if len(tags) == 1:
        variants = sorted(
            (word for word in topics[tags[0]] if word != tags[0] and (word in title or word in body)),
            key=lambda word: (word in title, len(word)), reverse=True,
        )
        if variants:
            tags.append(variants[0])
    return tags


def core_view(title, paragraphs, tags, topics):
    terms = {word for tag in tags for word in topics.get(tag, [tag])}
    candidates = []
    for paragraph in paragraphs:
        for sentence in re.findall(r"[^。！？]+[。！？]", paragraph):
            sentence = sentence.strip()
            if not 40 <= len(sentence) <= 80 or sentence.count("“") != sentence.count("”"):
                continue
            if sentence.startswith(("本报讯", "新华社", "记者从", "图为", "如图", "同期举办")):
                continue
            matched = [term for term in terms if term in sentence]
            if matched:
                score = sum(3 if term in title else 1 for term in matched)
                score += 3 * int(any(word in sentence for word in
                                     ("推动", "应当", "关键", "需要", "明确", "提出", "有助于")))
                score -= 3 * int(bool(re.match(r"(近[日期]|[0-9]+月[0-9]+日)", sentence)))
                candidates.append((score, sentence))
    return max(candidates, key=lambda item: item[0])[1] if candidates else MISSING


def category(title, section, source):
    if re.search(r"政策解读|专家解读|一图读懂|答记者问", title):
        return "政策解读"
    if source.get("type"):
        return source["type"]
    if re.search(r"评论|理论|时评|人民观点|人民时评|钟声|金台论道|经济时评|光明论坛|光明时评|思想纵横|智库", title + section):
        return "观点评论"
    return "新闻动态"


def discover(session, source, today, days, warnings, report=None):
    entries = {}
    listing_count = 0
    domain = source["domain"]
    edition = source.get("edition")
    starts = [(source["url"], today - timedelta(days=offset))
              for offset in range(min(days + 1, 3) if edition else 1)]
    starts.extend((url, today) for url in source.get("extra_urls", []))
    for start, issue in starts:
        start = start.format(date=issue)
        if report:
            report("读取列表", source["name"], start)
        try:
            soup, base = fetch(session, start, domain)
        except (requests.RequestException, ValueError) as exc:
            warnings.append(str(exc))
            continue
        listing_count += 1
        pages = [(soup, base, "")]
        if edition:
            for link, section in dict(links(soup, base, source, edition)).items():
                if link == base or parse_date(EDITION_DATE, link) != issue:
                    continue
                try:
                    if report:
                        report("读取版面", clean(section.get_text(" ", strip=True)), link)
                    layout, layout_url = fetch(session, link, domain)
                    pages.append((layout, layout_url, clean(section.get_text(" ", strip=True))))
                except (requests.RequestException, ValueError) as exc:
                    warnings.append(str(exc))
        for page, page_url, section in pages:
            region = page
            if source.get("context"):
                region = BeautifulSoup("".join(map(str, page.select(source["context"]))), "html.parser")
            for link, anchor in links(region, page_url, source, source["article"]):
                title = clean(anchor.get_text(" ", strip=True) or anchor.get("title", ""))
                if edition and parse_date(EDITION_DATE, link) != issue:
                    continue
                if len(title) < 4 or link in entries:
                    continue
                stamp = issue if edition else None
                row = anchor.find_parent("li")
                if row and len(row.find_all("a", href=True)) == 1:
                    stamp = stamp or parse_date(DATE, row.get_text(" ", strip=True))
                entries[link] = (title, stamp, section)
    return entries, listing_count


LOW_SIGNAL_TITLE = re.compile(r"科技[“「]?八股文|"
                               r"(?:大会|论坛|活动).*(?:开幕|举行|圆满落幕)|"
                               r"(?:宣布|正式)?发布.{0,10}新品")
ORDER_TITLE = re.compile(r"《[^《》]+》")
ORDER_PAGE_COUNT = re.compile(r"createPageHTML\s*\(\s*(\d+)\s*,")
ORDER_URL_DATE = re.compile(r"(20\d{2})(\d{2})(\d{2})_")


def discover_orders(session, source, status, report):
    start = source["url"]
    domain = source["domain"]
    entries = {}
    page = 0
    total = 1
    while page < total:
        url = start if not page else urljoin(start, f"index_{page}.html")
        if report:
            report("读取委令列表", f"发展改革委令第 {page + 1} 页", url, page, total)
        try:
            soup, base = fetch(session, url, domain)
        except (requests.RequestException, ValueError) as exc:
            status["warnings"].append(str(exc))
            page += 1
            continue
        status["lists"] += 1
        if page == 0:
            pagination = ORDER_PAGE_COUNT.search(str(soup))
            if pagination:
                total = int(pagination[1])
            status["expected_lists"] = total
        for row in soup.select(".u-list > li"):
            anchor = row.find("a", href=True, recursive=False)
            if not anchor:
                continue
            title = clean(anchor.get("title") or anchor.get_text(" ", strip=True))
            order = urljoin(base, anchor["href"]).split("#", 1)[0]
            if not ORDER_TITLE.search(title) or not trusted(order, domain):
                continue
            stamp_node = row.find("span", recursive=False)
            listed = parse_date(DATE, stamp_node.get_text()) if stamp_node else None
            entries.setdefault(order, dict(title=title, listed=listed, type="政策文件", policies=[]))
            for related in row.select(".popbox a[href]"):
                link = urljoin(base, related["href"]).split("#", 1)[0]
                label = clean(related.get("title") or related.get_text(" ", strip=True))
                if not label or not trusted(link, "gov.cn") or link == order:
                    continue
                entry = entries.setdefault(link, dict(title=label, listed=None, type="政策解读", policies=[]))
                policy = {"title": title, "url": order}
                if policy not in entry["policies"]:
                    entry["policies"].append(policy)
        page += 1
    return entries


def collect_orders(session, source, topics, today, days, status, existing, candidate_pool, report):
    entries = discover_orders(session, source, status, report)
    status["links"] = len(entries)
    status["order_links"] = sum(entry["type"] == "政策文件" for entry in entries.values())
    status["related_links"] = status["links"] - status["order_links"]
    cutoff = today - timedelta(days=days)
    candidates = [(url, entry) for url, entry in entries.items()
                  if (entry["listed"] is None or cutoff <= entry["listed"] <= today)
                  and not (url in existing and existing[url].get("summary") != MISSING)]
    # Related explanations have their own publication date. Use URL dates only to order requests.
    candidates.sort(key=lambda pair: pair[1]["listed"] or
                    parse_date(ORDER_URL_DATE, pair[0]) or today, reverse=True)
    items = []
    for index, (url, entry) in enumerate(candidates):
        status["checked"] += 1
        if report:
            report("核验政策原文" if entry["type"] == "政策文件" else "核验相关解读",
                   entry["title"], url, index, len(candidates))
        title = entry["title"]
        stamp = entry["listed"]
        paragraphs = []
        try:
            soup, final_url = fetch(session, url, urlsplit(url).hostname)
            stamp = published(soup, final_url, None, stamp)
            paragraphs = list(dict.fromkeys(clean(p.get_text(" ", strip=True)) for p in soup.select(
                source["body"] + ', #zoom p, article p') if len(clean(p.get_text(" ", strip=True))) >= 20))
        except (requests.RequestException, ValueError) as exc:
            status["warnings"].append(str(exc))
            status.setdefault("failed_detail", []).append(url)
            continue
        status["body"] += bool(paragraphs)
        if stamp is None:
            status.setdefault("missing_date", []).append(url)
            continue
        status["dated"] += 1
        if not cutoff <= stamp <= today:
            continue
        tags = keywords(title, paragraphs, topics)
        summary = core_view(title, paragraphs, tags, topics)
        if summary == MISSING:
            sentences = (text.strip() for paragraph in paragraphs for text in re.findall(r"[^。！？]+[。！？]", paragraph))
            summary = next((text for text in sentences if 40 <= len(text) <= 80 and
                            text.count("“") == text.count("”") and not text.startswith(("近日", "本报讯"))), MISSING)
        item = dict(title=title, published=stamp.isoformat(), source=source["name"], byline=source["name"],
                    url=url, tags=tags, type=entry["type"], summary=summary, source_rule="ndrc_orders",
                    related_policies=entry["policies"])
        if candidate_pool:
            item.update(candidate_channel="政策文件待核" if entry["type"] == "政策文件" else "相关解读待核",
                        evidence_status="正文已提取" if paragraphs else "正文待核", editorial_status="待复核")
        items.append(item)
    status["accepted"] = len(items)
    return items, status


def collect_govcn(session, source, topics, today, days, status, existing, candidate_pool, report):
    if report:
        report("读取栏目全集", source["name"], source["feed_url"])
    try:
        index = read_index(session, source["feed_url"])
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        status["warnings"].append(str(error))
        return [], status
    status.update(lists=1, links=len(index), _policy_index=index)
    cutoff = today - timedelta(days=days)
    candidates = [item for item in index if cutoff <= date.fromisoformat(item["published"]) <= today
                  and not (item["url"] in existing and existing[item["url"]].get("evidence_status") == "正文已提取")]
    if candidate_pool:
        for item in candidates:
            item.update(candidate_channel="政策文件待核", editorial_status="待复核")
    items = inspect_index(candidates, lambda title, paragraphs: keywords(title, paragraphs, topics), report)
    status.update(checked=len(candidates), dated=len(items), accepted=len(items),
                  body=sum(item["evidence_status"] == "正文已提取" for item in items))
    status["unverified"] = sum(item["detail_status"] != "原文已核验" for item in items)
    status["warnings"].extend(item.pop("diagnostic") for item in items if "diagnostic" in item)
    return items, status


def collect_miit(source, topics, today, days, existing, limit, candidate_pool, report):
    items, status = collect(dict(source, miit_library=False), topics, today, days, existing, limit,
                            candidate_pool, report)
    cutoff = today - timedelta(days=days)
    try:
        with requests.Session() as session:
            index, scope = read_department_index(session, range(cutoff.year, today.year + 1), report)
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        status['warnings'].append(f'工信部政策文件库：{error}')
        return items, status
    status['library_pages'] = scope['pages']
    status['lists'] += scope['pages']
    status['links'] += len(index)
    already = {item['url'] for item in items}
    candidates = [row for row in index if cutoff <= date.fromisoformat(row['published']) <= today
                  and row['url'] not in already and not (row['url'] in existing and
                  existing[row['url']].get('evidence_status') == '正文已提取')]
    inspected = inspect_index(candidates, lambda title, body: keywords(title, body, topics), report)
    additional = [row for row in inspected if row.get('department_verified')]
    if candidate_pool:
        for row in additional:
            row.update(candidate_channel='政策文件待核', editorial_status='待复核')
    status['checked'] += len(candidates)
    status['dated'] += len(additional)
    status['body'] += sum(row['evidence_status'] == '正文已提取' for row in additional)
    status['warnings'].extend(row.pop('diagnostic') for row in inspected if 'diagnostic' in row)
    status['department_unverified'] = len(inspected) - len(additional)
    items.extend(additional)
    status['accepted'] = len(items)
    return items, status


def collect_department(source, topics, today, days, existing, candidate_pool, report):
    cutoff = today - timedelta(days=days)
    status = dict(source=source['name'], lists=0, links=0, checked=0, dated=0, body=0, accepted=0, warnings=[])
    try:
        with requests.Session() as session:
            rows, scope = read_department_index(session, range(cutoff.year, today.year + 1), report, source=source['name'])
        status.update(lists=scope['pages'], links=len(rows))
        selected = [{**row, 'source_rule': 'department_library'} for row in rows
                    if cutoff <= date.fromisoformat(row['published']) <= today and
                    not (row['url'] in existing and existing[row['url']].get('evidence_status') == '正文已提取')]
        inspected = inspect_index(selected, lambda title, body: keywords(title, body, topics), report)
        items = [row for row in inspected if row.get('department_verified')]
        status.update(checked=len(selected), dated=len(items), body=sum(row['evidence_status'] == '正文已提取' for row in items), accepted=len(items))
        status['warnings'].extend(row.pop('diagnostic') for row in inspected if 'diagnostic' in row)
        if candidate_pool:
            for row in items:
                row.update(candidate_channel='政策文件待核', editorial_status='待复核')
        return items, status
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        status['warnings'].append(str(error))
        return [], status


def collect(source, topics, today, days, existing, limit, candidate_pool=False, report=None):
    if source.get('department_library'):
        return collect_department(source, topics, today, days, existing, candidate_pool, report)
    if source.get('miit_library'):
        return collect_miit(source, topics, today, days, existing, limit, candidate_pool, report)
    status = {"source": source["name"], "lists": 0, "links": 0, "checked": 0,
              "dated": 0, "body": 0, "accepted": 0, "other_origin": 0, "warnings": []}
    warnings = status["warnings"]
    items = []
    with requests.Session() as session:
        session.headers["User-Agent"] = "Mozilla/5.0 (compatible; EconResearchDaily/1.0)"
        if source.get("govcn_latest"):
            return collect_govcn(session, source, topics, today, days, status, existing, candidate_pool, report)
        if source.get("ndrc_orders"):
            return collect_orders(session, source, topics, today, days, status, existing, candidate_pool, report)
        entries, status["lists"] = discover(session, source, today, days, warnings, report)
        status["links"] = len(entries)
        cutoff = today - timedelta(days=days)
        candidates = [(link, values) for link, values in entries.items()
                      if (not values[1] or cutoff <= values[1] <= today)
                      and not (link in existing and existing[link]["summary"] != MISSING)]
        def priority(pair):
            link, (title, stamp, section) = pair
            formal = source.get("policy_path") and re.search(source["policy_path"], urlsplit(link).path)
            commentary = category(title, section, source) == "观点评论"
            return (bool(formal) if candidate_pool else False,
                    bool(keywords(title, [], topics)),
                    commentary if candidate_pool else False, stamp or today)

        candidates.sort(key=priority, reverse=True)
        policy_path = source.get("policy_path")
        if policy_path:
            policy_entries = [item for item in candidates if re.search(policy_path, urlsplit(item[0]).path)]
            regular_entries = [item for item in candidates if not re.search(policy_path, urlsplit(item[0]).path)]
            candidates = policy_entries + regular_entries[:limit]
        else:
            candidates = candidates[:limit]
        for index, (link, (title, listed, section)) in enumerate(candidates):
            if report:
                report("核验文章", title, link, index, len(candidates))
            status["checked"] += 1
            paragraphs = []
            stamp = listed
            origin = source.get("origin")
            byline = source["name"]
            try:
                soup, final_url = fetch(session, link, source["domain"])
                if not re.fullmatch(source["article"], urlsplit(final_url).path):
                    raise ValueError("返回页面地址与正文规则不匹配")
                attribution = soup.select_one('meta[name="source"], meta[name="ContentSource"]')
                actual = clean(attribution.get("content", "")) if attribution else ""
                if source.get("attribution"):
                    visible = soup.select_one(source["attribution"])
                    actual = re.sub(r"^来源\s*[:：]\s*", "", clean(visible.get_text(" ", strip=True))) if visible else ""
                if origin and origin not in actual:
                    status["other_origin"] += 1
                    continue
                if origin and actual:
                    byline = actual
                elif actual and source.get("show_attribution") and actual != byline:
                    byline += "（原载" + actual + "）"
                headline = soup.select_one('meta[name="ArticleTitle"], meta[name="articletitle"], '
                                           'meta[property="og:title"], h1, #title, .article h2, .m-article-main h2')
                if headline:
                    title = clean(headline.get("content") or headline.get_text(" ", strip=True)) or title
                stamp = published(soup, final_url, source.get("edition"), listed) or listed
                paragraphs = list(dict.fromkeys(
                    clean(p.get_text(" ", strip=True))
                    for p in soup.select(source["body"])
                    if len(clean(p.get_text(" ", strip=True))) >= 20
                ))
            except (requests.RequestException, ValueError) as exc:
                warnings.append(str(exc))
                if origin:
                    continue
            status["body"] += bool(paragraphs)
            if not stamp:
                continue
            status["dated"] += 1
            if not cutoff <= stamp <= today:
                continue
            tags = keywords(title, paragraphs, topics)
            policy_entry = policy_path and re.search(policy_path, urlsplit(link).path)
            formal = bool(policy_entry and (not source.get('policy_requires_book_title', True) or ORDER_TITLE.search(title)))
            if policy_entry and not formal:
                continue
            if len(tags) < 2 and not formal:
                continue
            if candidate_pool and not formal and LOW_SIGNAL_TITLE.search(title):
                continue
            items.append(dict(title=title, published=stamp.isoformat(), source=source["name"], byline=byline,
                              url=link, tags=tags, type="政策文件" if formal else category(title, section, source),
                              summary=core_view(title, paragraphs, tags, topics)))
            if candidate_pool:
                items[-1].update(
                    candidate_channel="政策文件待核" if formal else "常规待评",
                    evidence_status="正文已提取" if paragraphs else "正文待核",
                    editorial_status="待复核",
                )
    status["accepted"] = len(items)
    return items, status


def write_file(path, content):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def render(items, statuses, now):
    cards = []
    for item in items:
        tags = "".join(f"<li>{html.escape(tag)}</li>" for tag in item["tags"])
        title, kind, source, stamp, summary, link = (
            html.escape(item.get("byline", item[key]) if key == "source" else item[key], quote=True) for key in ("title", "type", "source", "published", "summary", "url")
        )
        cards.append(
            f'<article data-kind="{kind}"><div class="meta">{kind} <span>·</span> {source}'
            f' <span>·</span> <time datetime="{stamp}">{stamp}</time></div>'
            f'<h2><a href="{link}" target="_blank" rel="noopener noreferrer">{title}</a></h2>'
            f'<p>{summary}</p><ul class="tags">{tags}</ul></article>'
        )
    problems = [s["source"] for s in statuses if not s["links"] or s["warnings"]
                or (s["checked"] and not s["body"] and not s["dated"])]
    status = f"更新于 {now:%Y-%m-%d %H:%M} · 北京时间"
    if problems:
        status += " · 部分来源采集异常"
    template = (ROOT / "page.html").read_text(encoding="utf-8-sig")
    for token, value in {"{{CARDS}}": "\n".join(cards), "{{STATUS}}": html.escape(status)}.items():
        template = template.replace(token, value, 1)
    if cards:
        template = template.replace('id="empty" role="status"', 'id="empty" role="status" hidden')
    write_file(ROOT / "index.html", template)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=45)
    parser.add_argument("--limit", type=int, default=75, help="每个来源的文章请求上限")
    parser.add_argument("--source", action="append", help="仅检查指定来源，可重复传入")
    parser.add_argument("--check", action="store_true", help="打印诊断，不写入归档")
    parser.add_argument("--candidate-pool", action="store_true", help="更新独立候选池，无网页输出")
    monitor_default = None if os.getenv("GITHUB_ACTIONS") == "true" else ROOT / ".crawler-progress.json"
    parser.add_argument("--progress-file", type=Path, default=monitor_default, help="输出本地监控用的进度 JSON")
    args = parser.parse_args()
    config = yaml.safe_load((ROOT / "sources.yaml").read_text(encoding="utf-8-sig"))
    selected = [s for s in config["sources"] if not args.source or s["name"] in args.source]
    if not selected or args.days < 0 or args.limit < 1:
        parser.error("请检查来源名称、天数和请求上限")
    progress = CrawlerProgress(args.progress_file, [source["name"] for source in selected]) if args.progress_file else None
    try:
        run_collection(args, config, selected, progress)
    except BaseException:
        if progress:
            progress.finish(False, "采集已中断，请查看命令行输出。")
        raise
    if progress:
        progress.finish(True, "采集完成，结果已输出。")


def item_matches_source(item, source):
    if item["source"] != source["name"]:
        return False
    if source.get('department_library'):
        return item.get('source_rule') == 'department_library' and official_url(item['url'])
    if source.get("govcn_latest"):
        return item.get("source_rule") == "govcn_latest" and official_url(item["url"])
    if source.get('miit_library') and item.get('source_rule') == 'miit_library':
        return official_url(item['url'])
    if source.get("ndrc_orders"):
        return item.get("source_rule") == "ndrc_orders" and trusted(item["url"], "gov.cn")
    policy_path = source.get("policy_path")
    if (policy_path and source.get('policy_requires_book_title', True) and
            re.search(policy_path, urlsplit(item["url"]).path) and not ORDER_TITLE.search(item["title"])):
        return False
    return trusted(item["url"], source["domain"])


def save_govcn_index(index, items):
    path = DATA / "govcn-policy-index.json"
    previous = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else []
    details = {item["url"]: item for item in [*previous, *items] if item.get("detail_status") == "原文已核验"}
    output = []
    for item in index:
        detail = details.get(item["url"], {})
        if detail.get("title") != item["title"] or detail.get("published") != item["published"]:
            detail = {}
        output.append({**detail, **item})
    write_file(path, json.dumps(output, ensure_ascii=False, indent=2) + "\n")


def run_collection(args, config, selected, progress):
    now = datetime.now(SHANGHAI)
    archive = DATA / ("candidates.json" if args.candidate_pool else "items.json")
    existing = {}
    if archive.exists() and not args.check:
        for item in json.loads(archive.read_text(encoding="utf-8-sig")):
            if item.get("type") in CATEGORIES and item.get("summary") and any(
                item_matches_source(item, source) for source in config["sources"]
            ):
                existing[item["url"]] = item
    statuses = []
    def collect_source(source):
        name = source["name"]

        def report(*entry):
            progress.report(name, *entry)

        try:
            items, status = collect(source, config["topics"], now.date(), args.days, existing,
                                    args.limit, args.candidate_pool, report if progress else None)
        except BaseException:
            if progress:
                progress.report(name, "失败")
            raise
        if progress:
            warning_count = len(status["warnings"])
            detail = f'入池 {status["accepted"]} 条，核验 {status["checked"]} 条'
            if warning_count:
                detail += f"，记录 {warning_count} 条访问提示"
            progress.report(name, "完成", detail)
        return items, status

    with ThreadPoolExecutor(max_workers=7) as executor:
        results = list(executor.map(collect_source, selected))
    for items, status in results:
        policy_index = status.pop("_policy_index", None)
        if policy_index is not None and not args.check:
            save_govcn_index(policy_index, items)
        existing.update((item["url"], item) for item in items)
        statuses.append(status)
        print(json.dumps(status, ensure_ascii=False), flush=True)
        if args.check:
            for item in items[:2]:
                print(json.dumps(item, ensure_ascii=False), flush=True)
    if not args.check:
        items = sorted(existing.values(), key=lambda x: (x["published"], x["title"]), reverse=True)[:1000]
        write_file(archive, json.dumps(items, ensure_ascii=False, indent=2) + "\n")
        status_path = DATA / ("candidate_run.json" if args.candidate_pool else "last_run.json")
        write_file(status_path, json.dumps(
            {"updated": now.isoformat(), "total": len(items), "sources": statuses},
            ensure_ascii=False, indent=2,
        ) + "\n")
        if not args.candidate_pool:
            render(items, statuses, now)


if __name__ == "__main__":
    main()

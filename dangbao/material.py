#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""抓取选题素材：微博热搜实时榜 + RSS 信号清单。

只做"素材收集"，不做判断。输出一份 markdown 清单，供后续过闸门使用。

用法：
    python fetch_material.py                        # 默认近 48 小时，输出到 stdout
    python fetch_material.py --hours 24 --out material.md
    python fetch_material.py --no-weibo             # 跳过微博
    python fetch_material.py --feeds my_feeds.json  # 自定义 RSS 源（JSON 数组，元素含 name/url）
    python fetch_material.py --weibo-only

设计原则：
- 每个源独立失败，不影响其他源；失败原因逐条列出，不静默吞掉
- 时间解析失败或缺失的条目保留，但标注"时间未知"
- 仅用标准库，Python 3.8+ 可直接运行
"""
import argparse
import datetime
import email.utils
import json
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

WEIBO_HOT_URL = "https://weibo.com/ajax/side/hotSearch"

# 默认 RSS 源：走 Google News 检索（海外网络可用；国内网络可能不通，脚本会逐源报错）
GN = "https://news.google.com/rss/search?q={q}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"

DEFAULT_FEEDS = [
    # ---- 国内直连源（网络稳定，优先用）----
    {"name": "中新网·滚动新闻", "url": "https://www.chinanews.com.cn/rss/scroll-news.xml"},
    {"name": "中新网·国内", "url": "https://www.chinanews.com.cn/rss/china.xml"},
    {"name": "人民网·时政", "url": "http://www.people.com.cn/rss/politics.xml"},
    # ---- 检索源（需海外网络；不通时看失败清单，改用检索工具补齐）----
    {"name": "时政·中央会议与文件", "url": GN.format(q="%E4%B8%AD%E5%A4%AE%E6%94%BF%E6%B2%BB%E5%B1%80%E4%BC%9A%E8%AE%AE+OR+%E5%9B%BD%E5%8A%A1%E9%99%A2%E5%B8%B8%E5%8A%A1%E4%BC%9A%E8%AE%AE+OR+%E4%B8%AD%E5%A4%AE%E5%85%A8%E4%BC%9A")},
    {"name": "时政·重要讲话与部署", "url": GN.format(q="%E4%B9%A0%E8%BF%91%E5%B9%B3+%E8%AE%B2%E8%AF%9D+OR+%E9%87%8D%E8%A6%81%E6%8C%87%E7%A4%BA")},
    {"name": "政策·部委发布与新规", "url": GN.format(q="%E9%83%A8%E5%A7%94+%E5%8F%91%E5%B8%83+OR+%E6%96%B0%E8%A7%84+%E6%96%BD%E8%A1%8C")},
    {"name": "民生·医保与医疗", "url": GN.format(q="%E5%8C%BB%E4%BF%9D+OR+%E5%88%86%E5%A8%A9+OR+%E5%8C%BB%E7%96%97%E8%B4%B9%E7%94%A8")},
    {"name": "民生·教育与就业", "url": GN.format(q="%E6%95%99%E8%82%B2+OR+%E5%B0%B1%E4%B8%9A+OR+%E6%8B%9B%E8%81%98")},
    {"name": "民生·养老与住房", "url": GN.format(q="%E5%85%BB%E8%80%81+OR+%E4%BD%8F%E6%88%BF+%E4%BF%9D%E9%9A%9C")},
    {"name": "民生·消费与食品安全", "url": GN.format(q="%E6%B6%88%E8%B4%B9%E7%BB%B4%E6%9D%83+OR+%E9%A3%9F%E5%93%81%E5%AE%89%E5%85%A8")},
    {"name": "治理·地方创新", "url": GN.format(q="%E5%9C%B0%E6%96%B9%E6%B2%BB%E7%90%86+OR+%E5%88%9B%E6%96%B0%E4%B8%BE%E6%8E%AA")},
    {"name": "评论·党媒言论", "url": GN.format(q="%E4%BA%BA%E6%B0%91%E6%97%A5%E6%8A%A5%E8%AF%84%E8%AE%BA+OR+%E6%96%B0%E5%8D%8E%E6%97%B6%E8%AF%84+OR+%E5%85%89%E6%98%8E%E6%97%A5%E6%8A%A5%E8%AF%84%E8%AE%BA")},
    {"name": "热点·网络舆情", "url": GN.format(q="%E7%83%AD%E6%90%9C+OR+%E5%BC%95%E5%8F%91%E7%BD%91%E5%8F%8B%E7%83%AD%E8%AE%AE")},
]


def http_get(url, timeout=20, headers=None):
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def now_bj():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def fetch_weibo_hot(limit=50, timeout=20):
    """返回 (items, error)。items 为 dict 列表。"""
    try:
        raw = http_get(WEIBO_HOT_URL, timeout=timeout,
                       headers={"Referer": "https://weibo.com/"})
        data = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return [], "HTTP %s" % e.code
    except Exception as e:  # noqa: BLE001
        return [], "%s: %s" % (type(e).__name__, str(e)[:120])

    realtime = (data.get("data") or {}).get("realtime") or []
    items = []
    for i, it in enumerate(realtime[:limit], 1):
        word = (it.get("word") or "").strip()
        if not word:
            continue
        items.append({
            "rank": it.get("rank", i - 1) + 1,
            "word": word,
            "label": it.get("label_name") or "",
            "heat": it.get("num") or it.get("raw_hot") or 0,
            "note": it.get("note") or "",
        })
    return items, None


def _text(el, tag):
    found = el.find(tag)
    if found is not None and found.text:
        return found.text.strip()
    # Google News 把来源放在 <source> 里，也可能是 <source url=...>名称</source>
    return ""


def parse_rss(raw, since, max_age_unknown_days=30):
    """解析 RSS/Atom，返回 (items, error)。items: dict(title, source, dt, link, time_unknown)"""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        return [], "XML 解析失败: %s" % e

    nodes = root.findall(".//item") or root.findall(
        ".//{http://www.w3.org/2005/Atom}entry")
    items = []
    for node in nodes:
        title = _text(node, "title")
        if not title:
            continue
        source = _text(node, "source")
        pub = _text(node, "pubDate") or _text(
            node, "{http://www.w3.org/2005/Atom}updated")
        link = _text(node, "link") or _text(
            node, "{http://www.w3.org/2005/Atom}link")

        dt = None
        if pub:
            try:
                dt = email.utils.parsedate_to_datetime(pub)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
            except (TypeError, ValueError):
                dt = None

        if dt is not None:
            if dt < since:
                continue
            items.append({"title": title, "source": source, "dt": dt,
                          "link": link, "time_unknown": False})
        else:
            # 时间缺失：保留但标注，交由使用者判断
            items.append({"title": title, "source": source, "dt": None,
                          "link": link, "time_unknown": True})
    return items, None


def load_feeds(path):
    if not path:
        return DEFAULT_FEEDS
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    feeds = []
    for x in data:
        if isinstance(x, str):
            feeds.append({"name": x, "url": x})
        elif isinstance(x, dict) and x.get("url"):
            feeds.append({"name": x.get("name") or x["url"], "url": x["url"]})
    return feeds


def fmt_heat(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "-"
    if n >= 10000:
        return "%.1f万" % (n / 10000.0)
    return str(n)


def build_markdown(weibo, weibo_err, feed_results, hours, limit):
    t = now_bj()
    out = []
    out.append("# 素材清单 · %s（近 %d 小时）" % (t.strftime("%Y-%m-%d %H:%M"), hours))
    out.append("")
    out.append("> 本清单只做素材收集，不含判断。热搜仅用于判断舆情温度，**不得作为事实来源**；")
    out.append("> 所有进入选题卡的事实，须另找官方或党媒报道核实，并注明媒体与日期。")
    out.append("")

    if weibo is not None:
        out.append("## 一、微博热搜实时榜（%d 条，抓取于 %s）"
                   % (len(weibo), t.strftime("%H:%M")))
        out.append("")
        if weibo_err:
            out.append("抓取失败：%s" % weibo_err)
        elif not weibo:
            out.append("（空）")
        else:
            out.append("| 位次 | 词条 | 标签 | 热度 |")
            out.append("|---|---|---|---|")
            for it in weibo:
                out.append("| %d | %s | %s | %s |" % (
                    it["rank"], it["word"], it["label"] or "-",
                    fmt_heat(it["heat"])))
        out.append("")

    total = sum(len(r["items"]) for r in feed_results)
    out.append("## 二、RSS 信号（共 %d 条，按源分组）" % total)
    out.append("")
    for r in feed_results:
        out.append("### %s（%d 条）" % (r["name"], len(r["items"])))
        if r["error"]:
            out.append("- 抓取失败：%s" % r["error"])
            out.append("")
            continue
        if not r["items"]:
            out.append("- （窗口内无条目）")
            out.append("")
            continue
        for it in r["items"][:limit]:
            when = (it["dt"].astimezone(
                datetime.timezone(datetime.timedelta(hours=8))
            ).strftime("%m-%d %H:%M") if it["dt"] else "时间未知")
            src = it["source"] or "-"
            out.append("- %s | %s | 来源：%s" % (when, it["title"], src))
        if len(r["items"]) > limit:
            out.append("- …… 另有 %d 条未列" % (len(r["items"]) - limit))
        out.append("")

    failed = [r for r in feed_results if r["error"]]
    if failed or weibo_err:
        out.append("## 三、抓取失败清单（需人工检索补齐）")
        out.append("")
        if weibo_err:
            out.append("- 微博热搜：%s" % weibo_err)
        for r in failed:
            out.append("- %s：%s" % (r["name"], r["error"]))
        out.append("")

    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="抓取选题素材（微博热搜 + RSS）")
    ap.add_argument("--hours", type=int, default=48, help="时间窗口小时数，默认 48")
    ap.add_argument("--out", help="输出文件路径；缺省打印到 stdout")
    ap.add_argument("--feeds", help="自定义 RSS 源 JSON 文件")
    ap.add_argument("--no-weibo", action="store_true", help="跳过微博热搜")
    ap.add_argument("--weibo-only", action="store_true", help="只抓微博热搜")
    ap.add_argument("--limit", type=int, default=15,
                    help="每个 RSS 源最多列出的条数，默认 15")
    ap.add_argument("--timeout", type=int, default=20, help="单次请求超时秒数")
    args = ap.parse_args()

    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        hours=args.hours)

    weibo, weibo_err = None, None
    if not args.no_weibo:
        weibo, weibo_err = fetch_weibo_hot(timeout=args.timeout)

    feed_results = []
    if not args.weibo_only:
        for feed in load_feeds(args.feeds):
            try:
                raw = http_get(feed["url"], timeout=args.timeout)
                items, err = parse_rss(raw, since)
            except urllib.error.HTTPError as e:
                items, err = [], "HTTP %s" % e.code
            except Exception as e:  # noqa: BLE001
                items, err = [], "%s: %s" % (type(e).__name__, str(e)[:120])
            feed_results.append({"name": feed["name"], "items": items,
                                 "error": err})

    md = build_markdown(weibo, weibo_err, feed_results, args.hours, args.limit)

    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        if out_dir and not os.path.isdir(out_dir):
            os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md)
        n_weibo = len(weibo or [])
        n_rss = sum(len(r["items"]) for r in feed_results)
        print("[ok] 已写入 %s（微博 %d 条 / RSS %d 条 / 失败源 %d 个）" % (
            args.out, n_weibo, n_rss,
            sum(1 for r in feed_results if r["error"]) + (1 if weibo_err else 0)))
    else:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
        print(md)

    # RSS 全部失败时提示改用检索补齐；连微博都拿不到才算全源不可用
    rss_all_failed = bool(feed_results) and all(r["error"] for r in feed_results)
    if rss_all_failed:
        print("[warn] 全部 RSS 源抓取失败（多为网络限制）。请用检索工具补齐时政与"
              "民生素材，原因见清单第三节。")
    if not args.weibo_only and not args.no_weibo:
        if rss_all_failed and (weibo_err or not weibo):
            print("[error] 所有素材源均不可用。")
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

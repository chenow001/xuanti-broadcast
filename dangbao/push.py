#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""推送选题日报到微信（Server酱）。云端版：Key 只从环境变量读取，永不打印。"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

MAX_LEN = 30000          # Server酱 desp 上限约 32KB，留余量
API = "https://sctapi.ftqq.com/%s.send"
UA = "dangbao-topic-mining/1.0"


def truncate(body):
    if len(body) <= MAX_LEN:
        return body, False
    tail = "\n\n---\n\n> 内容超长已截断，完整日报见仓库 outputs/dangbao/。"
    return body[:MAX_LEN] + tail, True


def send(md_path, title):
    """返回 0 成功 / 2 无 Key 或文件问题 / 3 推送失败。"""
    try:
        with open(md_path, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError as e:
        print("[error] 读取日报失败：%s" % e)
        return 2

    if not content.strip():
        print("[error] 日报为空，不推送")
        return 2

    key = (os.environ.get("SERVERCHAN_SENDKEY") or "").strip()
    if not key:
        print("[skip] 未配置 SERVERCHAN_SENDKEY，仅在仓库存档不推送")
        return 2

    body, cut = truncate(content)
    print("[push] 标题：%s ｜ 正文 %d 字符%s" % (title, len(body), "（已截断）" if cut else ""))

    data = urllib.parse.urlencode({"title": title, "desp": body}).encode("utf-8")
    req = urllib.request.Request(
        API % key, data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA})

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        print("[error] 推送失败：HTTP %s" % e.code)
        return 3
    except urllib.error.URLError as e:
        print("[error] 推送失败：网络不可达（%s）" % getattr(e, "reason", e))
        return 3
    except Exception as e:  # noqa: BLE001
        print("[error] 推送失败：%s: %s" % (type(e).__name__, str(e)[:120]))
        return 3

    try:
        result = json.loads(raw)
    except ValueError:
        print("[warn] 返回非 JSON：%s" % raw[:200])
        return 3

    if result.get("code") == 0:
        pushid = (result.get("data") or {}).get("pushid", "-")
        print("[ok] 推送成功 pushid=%s" % pushid)
        return 0

    print("[error] 推送失败：code=%s message=%s"
          % (result.get("code"), result.get("message") or result.get("errno") or "-"))
    return 3

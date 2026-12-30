#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""评论选题日报 · 云端主流程：抓素材 → 调 LLM → 存档 → 刷新播报接口 → 推微信。

退出码：0 成功 / 1 素材不可用 / 2 模型输出异常 / 3 推送失败（文件已落盘）
"""
import datetime
from difflib import SequenceMatcher
import json
import os
import re
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import push  # noqa: E402
from prompt import build_system_prompt, build_user_prompt  # noqa: E402

OUT_DIR = os.path.join(ROOT, "outputs", "dangbao")
API_DIR = ROOT                     # 公开库固定名播报文件直接放根目录
RECENT_FILE = os.path.join(ROOT, "recent_titles.json")  # 仅存近 7 天标题，用于跨天去重

# 兼容两种选题标题：云端模板 "## 一、某选题（时政）" 与本地模板 "### 选题 1｜某选题"
CARD_HEAD = re.compile(
    r"^(?:##\s*([一二三四五])、(.+?)|###\s*选题\s*([1-5])\s*[｜|]\s*(.+?))\s*$", re.M)
TYPE_TAIL = re.compile(r"[（(](时政|民生|社会话题热点)[^）)]*[）)]\s*$")
SECTION_TITLE = re.compile(r"(?:（\d+\s*条）|^(?:时政|民生|社会话题热点|风险提示|备选池|弃用说明|当日总结))")


def card_title(match):
    """返回 (标题, 是否为选题卡)；分节标题返回 None。"""
    raw = (match.group(2) or match.group(4) or "").strip()
    if SECTION_TITLE.search(raw) or not raw:
        return None
    return raw


def now_bj():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def load_llm_cfg():
    """优先读仓库 config.yaml 的 llm 段（与雷达共用），缺省用 DeepSeek 默认值。"""
    cfg = {}
    try:
        import yaml  # noqa: PLC0415
        with open(os.path.join(ROOT, "config.yaml"), "r", encoding="utf-8") as f:
            cfg = (yaml.safe_load(f) or {}).get("llm", {}) or {}
    except Exception:  # noqa: BLE001
        pass
    return {
        "base_url": os.environ.get("LLM_BASE_URL", cfg.get("base_url", "https://api.deepseek.com/v1")),
        "model": os.environ.get("LLM_MODEL", cfg.get("model", "deepseek-chat")),
        "temperature": float(cfg.get("temperature", 0.6)),
        "max_tokens": int(os.environ.get("LLM_MAX_TOKENS", cfg.get("max_tokens", 10000))),
    }


def chat(messages, base_url, model, temperature, max_tokens):
    key = os.environ.get("LLM_API_KEY", "")
    if not key:
        raise RuntimeError("缺少环境变量 LLM_API_KEY")
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    with urllib.request.urlopen(req, timeout=600) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def collect_recent(out_dir, today, days=7, limit=4000):
    """从近 N 天已用标题清单（及本地历史稿）抽取去重清单。"""
    today_date = datetime.datetime.strptime(today, "%Y-%m-%d").date()
    blocks = []
    if os.path.isfile(RECENT_FILE):
        try:
            with open(RECENT_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for day, titles in sorted(data.items(), reverse=True):
                d = datetime.datetime.strptime(day, "%Y-%m-%d").date()
                if d <= today_date and (today_date - d).days <= days and titles:
                    blocks.append(day + "：\n" + "\n".join(
                        "  %d) %s" % (i, t) for i, t in enumerate(titles, 1)))
        except Exception:  # noqa: BLE001
            pass
    if not os.path.isdir(out_dir):
        return "\n".join(blocks)[:limit]
    for name in sorted(os.listdir(out_dir), reverse=True):
        if not name.endswith(".md") or not re.match(r"\d{4}-\d{2}-\d{2}", name):
            continue
        m = re.match(r"(\d{4}-\d{2}-\d{2})", name)
        day = datetime.datetime.strptime(m.group(1), "%Y-%m-%d").date()
        if day >= today_date or (today_date - day).days > days:
            continue
        try:
            with open(os.path.join(out_dir, name), "r", encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        topics = [t for m in CARD_HEAD.finditer(text) if (t := card_title(m))]
        if not topics:
            continue
        lines = [day.isoformat() + "："]
        for i, topic in enumerate(topics):
            lines.append("  %d) %s" % (i + 1, topic))
        blocks.append("\n".join(lines))
    if not blocks:
        return ""
    return "\n".join(blocks)[:limit]


def run_material(material_path):
    """调用 material.py 抓取素材，返回 (ok, 信号条数)。"""
    cmd = [sys.executable, os.path.join(HERE, "material.py"),
           "--hours", "48", "--out", material_path]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)
    for line in (proc.stdout or "").strip().splitlines():
        print("  " + line)
    for line in (proc.stderr or "").strip().splitlines()[-5:]:
        print("  [stderr] " + line)
    if not os.path.isfile(material_path):
        return False, 0
    with open(material_path, "r", encoding="utf-8") as f:
        text = f.read()
    if len(text.strip()) < 200:
        return False, 0
    n = sum(1 for line in text.splitlines() if line.startswith("- "))
    return n > 0, n


def _pick_field(block, label):
    """从选题卡片段里取 **label**：后面的正文，遇到下一段标记或分隔线停止。"""
    m = re.search(r"\*\*" + re.escape(label) + r"\*\*\s*[：:]\s*", block)
    if not m:
        return ""
    tail = block[m.end():]
    stop = re.search(r"\n\s*(?:---|\*\*[^*]+\*\*\s*[：:]|#\s)", tail)
    if stop:
        tail = tail[:stop.start()]
    return " ".join(line.strip().lstrip("- ").strip() for line in tail.splitlines() if line.strip()).strip()


def parse_cards(content):
    """交稿前硬校验用：抽取 (类型, 标题, 卡片正文) 列表。"""
    heads = [(m, card_title(m)) for m in CARD_HEAD.finditer(content)]
    cards = [(m, t) for m, t in heads if t]
    out = []
    for i, (m, raw) in enumerate(cards):
        t = TYPE_TAIL.search(raw)
        field = t.group(1) if t else ""
        end = cards[i + 1][0].start() if i + 1 < len(cards) else len(content)
        out.append((field, TYPE_TAIL.sub("", raw).strip(), content[m.end():end]))
    return out


def load_recent_titles():
    """读取近 7 天已推送标题，用于交稿前硬去重。"""
    try:
        with open(RECENT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [t for titles in data.values() for t in titles if isinstance(t, str)]
    except Exception:  # noqa: BLE001
        return []


BANNED_CARD_PHRASES = ("待核实", "据网络反映", "据公开报道", "未获官方通报", "按兼属性计入")


def validate_draft(content, recent_titles, min_ratio=0.55):
    """返回问题列表；空列表表示通过 1+2+2、去重与事实表述硬校验。"""
    issues = []
    cards = parse_cards(content)
    fields = [c[0] for c in cards]
    wanted = {"时政": 1, "民生": 2, "社会话题热点": 2}
    got = {k: fields.count(k) for k in wanted}
    if len(cards) != 5 or got != wanted:
        issues.append("类型配比不符：要求 1 时政 + 2 民生 + 2 社会话题热点，实际 %s（共 %d 张卡）" % (got, len(cards)))
    for field, title, block in cards:
        if not field:
            issues.append("标题未标注合法类型：%s" % title)
        for old in recent_titles:
            if SequenceMatcher(None, title, old).ratio() >= min_ratio:
                issues.append("与已推送标题撞车：新「%s」≈ 旧「%s」" % (title, old))
                break
        for phrase in BANNED_CARD_PHRASES:
            if phrase in block:
                issues.append("卡片正文出现禁用语「%s」：%s" % (phrase, title))
    return issues


def build_broadcast(content, today, now):
    """从当日日报解析机器狗播报 JSON + 固定名日报，覆盖写入 api/。"""
    os.makedirs(API_DIR, exist_ok=True)
    all_heads = [(m, card_title(m)) for m in CARD_HEAD.finditer(content)]
    cards = [(m, t) for m, t in all_heads if t]
    current_field = ""
    topics = []
    for i, (m, raw) in enumerate(cards):
        # 追踪分节标题（## 一、时政（1 条） / ## 二、民生（2 条） ...）以补全类型
        seg_start = cards[i - 1][0].end() if i > 0 else 0
        prefix = content[seg_start:m.start()]
        for sm in re.finditer(r"^##\s*[一二三四五]、(时政|民生|社会话题热点)\b", prefix, re.M):
            current_field = sm.group(1)
        t = TYPE_TAIL.search(raw)
        field = t.group(1) if t else current_field
        title = TYPE_TAIL.sub("", raw).strip()
        end = cards[i + 1][0].start() if i + 1 < len(cards) else len(content)
        block = content[m.end():end]
        for marker in ("## 六、", "## 备选池", "## 弃用说明", "## 当日总结", "---\n"):
            if marker in block:
                block = block.split(marker)[0]
        summary = _pick_field(block, "核心新闻摘要")
        angle = _pick_field(block, "评论角度")
        if not angle:
            angle = _pick_field(block, "判断句")
        judgement = ""
        jm = re.search(r"本质上\s*([^。；]+)", angle)
        if jm:
            judgement = jm.group(1).strip()
        tts = (title + "。" + (judgement or summary))[:110]
        topics.append({
            "index": str(len(topics) + 1),
            "field": field,
            "title": title,
            "summary": summary,
            "angle": angle,
            "tts": tts,
        })
    tts_text = ("今日评论选题：" + "；".join(t["title"] for t in topics) + "。")[:200]
    payload = {
        "version": "1.0",
        "date": today,
        "generated_at": now.isoformat(timespec="seconds"),
        "source": "评论选题日报",
        "tts_text": tts_text,
        "topics": topics,
    }
    with open(os.path.join(API_DIR, "latest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open(os.path.join(API_DIR, "评论选题日报.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(content.strip() + "\n")
    # 仅维护近 7 天标题清单用于去重，不公开历史稿正文
    data = {}
    if os.path.isfile(RECENT_FILE):
        try:
            with open(RECENT_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:  # noqa: BLE001
            data = {}
    today_date = datetime.datetime.strptime(today, "%Y-%m-%d").date()
    data = {k: v for k, v in data.items()
            if 0 < (today_date - datetime.datetime.strptime(k, "%Y-%m-%d").date()).days <= 7}
    data[today] = [t["title"] for t in topics]
    with open(RECENT_FILE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("[api] 已刷新 latest.json 与 评论选题日报.md（%d 条），去重清单 %d 天" % (len(topics), len(data)))


def scheduled_ok(now):
    """定时触发的北京时间窗口 + 当日去重；手动触发由 MANUAL_RUN 绕过。"""
    if os.environ.get("MANUAL_RUN") == "1":
        return True
    minutes = now.hour * 60 + now.minute
    if not (6 * 60 <= minutes <= 8 * 60 + 30):
        print("[skip] 北京时间 %s 不在 06:00–08:30 出稿窗口，跳过" % now.strftime("%H:%M"))
        return False
    path = os.path.join(API_DIR, "latest.json")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("date") == now.strftime("%Y-%m-%d"):
                print("[skip] 今日 %s 已生成并推送，跳过" % data["date"])
                return False
        except Exception:  # noqa: BLE001
            pass
    return True


def main():
    now = now_bj()
    today = now.strftime("%Y-%m-%d")
    if not scheduled_ok(now):
        return 0
    start = now - datetime.timedelta(hours=48)
    window = "%s — %s（北京时间，近 48 小时）" % (
        start.strftime("%m-%d %H:%M"), now.strftime("%m-%d %H:%M"))

    assets = os.path.join(OUT_DIR, "assets")
    os.makedirs(assets, exist_ok=True)
    material_path = os.path.join(assets, "material-%s.md" % today)

    print("[1/4] 抓取素材 ...")
    ok, n_signals = run_material(material_path)
    if not ok:
        print("[abort] 素材不可用（所有源均失败），宁缺勿编，退出")
        return 1
    with open(material_path, "r", encoding="utf-8") as f:
        fact_sheet = f.read().strip()
    print("[1/4] 素材就绪：%d 条信号，%d 字" % (n_signals, len(fact_sheet)))

    recent = collect_recent(OUT_DIR, today)
    print("[2/4] 去重清单：%d 字" % len(recent))

    cfg = load_llm_cfg()
    recent_titles = load_recent_titles()
    sys_msg = build_system_prompt(today, window)
    user_msg = build_user_prompt(fact_sheet, today, n_signals, recent)
    content = ""
    issues = []
    for attempt in range(1, 4):
        print("[3/4] 调用模型 %s（第 %d 次）..." % (cfg["model"], attempt))
        content = chat(
            [{"role": "system", "content": sys_msg},
             {"role": "user", "content": user_msg}],
            **cfg)
        if "评论选题日报" not in content or content.count("**核心新闻摘要**") < 3:
            print("[abort] 模型输出不符合格式，不推送、不存档")
            print(content[:600])
            return 2
        issues = validate_draft(content, recent_titles)
        if not issues:
            break
        print("[guard] 第 %d 次交稿未过硬校验，要求重写：\n  - %s" % (attempt, "\n  - ".join(issues)))
        user_msg = (build_user_prompt(fact_sheet, today, n_signals, recent)
                    + "\n\n# 四、上一版未通过硬校验，必须全部修正后重写\n"
                    + "\n".join("- " + x for x in issues)
                    + "\n撞车的题直接换不同事件，不得改几个字复用；未核实材料一律移出卡片。"
                    + "\n只输出修正后的完整日报，不要解释。")
    else:
        print("[abort] 连续 3 次未通过配比/去重/事实硬校验，拒绝发布，保留上一版")
        return 2
    n_cards = content.count("**核心新闻摘要**")
    print("[3/4] 生成完成：%d 张选题卡，%d 字，硬校验通过" % (n_cards, len(content)))

    if n_cards < 5:
        print("[warn] 选题卡不足 5 张（可能因闸门淘汰），按实际数量推送")

    out_path = os.path.join(OUT_DIR, "%s.md" % today)
    if os.path.exists(out_path):
        arc = os.path.join(OUT_DIR, "archive")
        os.makedirs(arc, exist_ok=True)
        seq = 1
        while os.path.exists(os.path.join(arc, "%s-%d.md" % (today, seq))):
            seq += 1
        import shutil
        shutil.copy2(out_path, os.path.join(arc, "%s-%d.md" % (today, seq)))
        print("[archive] 当日旧版已归档：%s-%d.md" % (today, seq))

    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content.strip() + "\n")
    print("[4/4] 已保存：%s" % out_path)

    build_broadcast(content.strip() + "\n", today, now)

    rc = push.send(out_path, "评论选题日报 %s" % today[5:])
    if rc != 0:
        print("[warn] 推送未成功（退出码 %s），日报已落盘。完整路径：%s" % (rc, out_path))
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

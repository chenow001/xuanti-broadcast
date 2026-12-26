# 评论选题日报 · 机器狗播报接口（公开）

本仓库由 GitHub Actions 云端自跑，**电脑关机不影响、无需任何 PAT**。北京时间每天 **07:00**（UTC 23:00）生成当日 5 条选题（1 时政 + 2 民生 + 2 社会话题热点），覆盖写入固定名文件，并推送微信。

## 固件接口

```
https://raw.githubusercontent.com/chenow001/xuanti-broadcast/main/latest.json
```

免 token、免参数，建议每天 08:30 后拉一次并带超时与本地缓存兜底。

| 文件 | 说明 |
|---|---|
| `latest.json` | UTF-8 合法 JSON，固定名覆盖；字段 `version / date / generated_at / source / tts_text / topics[]`（每项 `index / field / title / summary / angle / tts`） |
| `评论选题日报.md` | 当日完整选题日报，固定名覆盖前一天、不带日期 |
| `recent_titles.json` | 仅存近 7 天选题标题，用于跨天去重，不含稿件正文 |

本仓库不保存历史日报正文，历史存档留在私有库 `xuanti-radar`。

## Secrets（本仓库 → Settings → Secrets and variables → Actions）

| Secret 名 | 用途 |
|---|---|
| `LLM_API_KEY` | DeepSeek API Key |
| `SERVERCHAN_SENDKEY` | Server酱微信推送 |

## 手动测试
Actions → 选「评论选题日报·云端自跑（机器狗播报）」→ **Run workflow**。

## 口径
标题即选题句（≤40 字），卡片内只写「核心新闻摘要」（150 字内、注明媒体与日期），卡外写评论角度、五问闸门与风险提示。所有事实来自公开报道，不做成稿、不代行口径审批。

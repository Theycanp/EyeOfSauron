# EyeOfSauron documentation map

This directory is the operational handoff for EyeOfSauron (EOS). A maintainer
should be able to understand, rebuild, operate, and recover the service from the
repository plus separately supplied secrets and production data.

Start here:

1. [ARCHITECTURE.md](ARCHITECTURE.md): what the system is for, how a report becomes a
   notification, the rules that hold everywhere, and which module does what.
2. [REQUIREMENTS.md](REQUIREMENTS.md): 历次提出的需求、现在的实现状态和实测效果。改功能前先看。
3. [ROADMAP.md](ROADMAP.md): 还没做、值得做的事，以及考虑过但不做的事。

By subject:

- [NEWS_QUALITY.md](NEWS_QUALITY.md) 重要性判断、推送决策、评测方法
- [EVENTS.md](EVENTS.md) 事件归并、续报与时间线
- [DIGESTS.md](DIGESTS.md) 日报
- [SOCIAL_TOPICS.md](SOCIAL_TOPICS.md) 社会热点
- [WEATHER.md](WEATHER.md) 天气
- [NOTIFICATIONS.md](NOTIFICATIONS.md) 通知的分类、补发、夜间规则与主题路由
- [AI_MODELS.md](AI_MODELS.md) 模型选择、备用链、失败与费用
- [SOURCES.md](SOURCES.md) 来源目录、评估与启用；[PROVIDERS.md](PROVIDERS.md) 采集器接口
- [CONTENT.md](CONTENT.md) 正文抓取与版权边界；[TIBO_RESETS.md](TIBO_RESETS.md) 重置公告订阅

Running it:

- [CONFIGURATION.md](CONFIGURATION.md), [DATA.md](DATA.md), [OPERATIONS.md](OPERATIONS.md)
- [RELEASES.md](RELEASES.md), [WORKFLOW.md](WORKFLOW.md), [REPRODUCTION.md](REPRODUCTION.md),
  [COMPATIBILITY.md](COMPATIBILITY.md)

`evidence/` keeps the measurements behind each large change.

Secrets are intentionally absent. The authoritative production configuration is
the active SQLite configuration revision plus `/etc/argus/config.toml`; the docs
describe locations and variable names only.

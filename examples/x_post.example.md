# 从热榜到 X 帖 / 每日选题 — 示例工作流

这份示例展示 Agent 拿到 `trends.json`（或 `new_trends.json`）之后，如何把它变成：
1. 一份 **每日选题简报**（给团队 / 自己看）
2. 几条 **可直接发布的 X 帖**（单帖或 thread）

> 下面引用的条目都来自 `examples/trends.example.md` 的真实抓取结果（2026-12-20 01:34 CST，
> 48 小时窗口，7 个源里 6 个正常，arXiv 当日无更新）。
> 文案里的数字只用了抓取结果里已有的数据（分数、来源数、摘要里的数字）；**发布前仍然必须打开原文核对**。

---

## 0. 开工前先读什么

| 字段 | 用途 |
|---|---|
| `items[].title` / `url` | 选题标题与原文链接（帖子里必须引用） |
| `items[].score` | 热度分，帮你排序和决定投入多少时间核实 |
| `items[].source_count` / `sources` | 跨源出现次数（≥2 说明多个独立源都在讲，可信度和热度更高） |
| `items[].published_at` / `age_hours` | 时效性：<6h 适合快讯，>24h 适合深度解读 |
| `items[].summary` | 摘要，写帖子的素材；注意它不是原文全文，引用数字前要回原文 |
| `items[].extra` | HN `points`/`comments`、GitHub `stars`/`stars_period` 等互动数据 |
| `source_health[]` | 哪些源挂了（哪些话题可能没覆盖到）——写进简报的“盲区” |

**三步分层（1 分钟做完）：**

1. **快讯层**：`age_hours < 6` 且分数靠前 → 今天就能发的短帖。
2. **深度层**：`source_count ≥ 2` 或 `points` 高 → 值得核实后写解读 / thread。
3. **工具/项目层**：`source == "github_trending"` 且 `stars_period` 高 → 工具推荐帖。
4. **中文/本地化层**：来源是 `RSSHub · 36氪快讯` 等中文源 → 国内读者更关心的选题。
5. **盲区**：`source_health` 里状态为 error 的源（例如当天 arXiv cs.AI 无更新），在简报里注明。

---

## 1. 每日选题简报模板

```markdown
# 📡 选题雷达 · YYYY-MM-DD（窗口 48h）

- 抓取：N 个源 / 正常 M 个 · 返回 K 条 · 关键词：AI, agent, LLM, 开源
- 今日主线：<用一句话概括 2-3 条高分条目共同指向什么>
- 源盲区：<error 的源，例如 arXiv 当日无更新；RSSHub 公共实例限流等>

## 候选选题（按优先级）

| 优先级 | 选题 | 分数 | 来源数 | 时效 | 可写角度 | 发布前核实 |
|---|---|---:|---:|---|---|---|
| P0 | <标题> | 64.7 | ×2 | 12h | <为什么值得写 / 读者关心什么> | <要打开的原文链接> |
| P1 | ... | | | | | |

## 今日可发帖子草稿

### 1) <标题>
- 类型：快讯 / 解读 / 工具推荐
- 草稿：<见下方模板>
- 来源：<url>

## 待核实 / 风险
- [ ] <数字来源核对>
- [ ] <是否有利益相关 / 付费墙>
```

### 本次真实数据填出来的例子

```markdown
# 📡 选题雷达 · 2026-12-20（窗口 48h）

- 抓取：7 个源 / 正常 6 个 · 返回 30 条（raw 104 → 去重 95）· 关键词：AI, agent, LLM, 开源
- 今日主线：AI 行业治理与安全争议（Anthropic 相关 3 条）+ AI 编程工具/Agent 技能仓库刷榜
- 源盲区：arXiv cs.AI 当日无新条目（周末更新空档）；RSSHub 走公共镜像 rsshub.rssforever.com

## 候选选题（按优先级）

| 优先级 | 选题 | 分数 | 来源数 | 时效 | 可写角度 | 发布前核实 |
|---|---|---:|---:|---|---|---|
| P0 | Anthropic is becoming one of the greatest threats to scientific freedom | 64.7 | ×2 | 12h | AI 公司与学术自由争议，HN + HN Best 双源上榜 | 原帖是 X 推文（twitter.com/mark_k）——先读原推和引用 |
| P0 | Wix refunded my com domain transfer, locked my account, and now claims ownership | 61.6 | ×2 | 18h | 域名商封号/索要证件，独立开发者人人自危 | 打开 HN 帖读当事人原文，核对时间线 |
| P1 | 韩国将把AI补贴与用户数量挂钩，三家企业角逐市场份额 | 46.4 | ×1 | 13h | 政府 AI 服务按日活分配预算，120 万下载/203 万日活 | 36氪快讯原文（转自新浪财经），找韩国官方预算文件二次核对 |
| P1 | sickn33/agentic-awesome-skills | 49.3 | ×1 | fresh | 3,800+ Agent Skills 仓库，Claude Code / Codex / Cursor 通吃 | 打开 GitHub README 看 license 与最近更新时间 |
| P2 | Git prepares for its 3.0 release | 46.3 | ×1 | <1h | Git 3.0 路线图，开发者基础工具大新闻（LWN 付费墙链接） | 注意 LWN SubscriberLink，别全文搬运 |

## 待核实 / 风险
- [ ] P0 第 1 条原始内容是一条推文，注意区分观点与事实
- [ ] P1 韩国补贴数字（120 万下载、203 万日活、1700 亿韩元）转自新浪财经快讯，发布前找第二来源
- [ ] 工具推荐帖须注明 star 数为抓取时（GitHub Trending 当日 +stars）数据
```

---

## 2. X 帖模板

### 模板 A — 快讯单帖（中文，≤140 字 + 1 链接）

```text
<一句话事实/事件>。
<关键数字或影响，1 句>。
<一句点评或“为什么现在值得看”>。
来源：<url>
#<标签>
```

### 模板 B — 快讯单帖（English, ≤280 chars）

```text
<Hook: what happened, in one line>
<Detail: one concrete number or consequence>
<So what: why builders should care>
Link: <url>
```

### 模板 C — 解读 / Thread 开头

```text
1/ <反常识结论或最尖锐的问题>
<一条证据：数据或事实，标来源>
2/ <背景>
3/ <为什么现在发生>
4/ <对开发者的实际影响>
5/ <你可以怎么做 / 延伸阅读> <url>
```

### 模板 D — 工具 / 开源项目推荐

```text
🔥 <repo 名> — <一句话它做什么>
· <亮点 1，带数字>
· <亮点 2>
· <适合谁 / 怎么用>
<url>  (今日 GitHub Trending +1.2k stars)
```

---

## 3. 两条完整示例（基于本次抓取的真实条目）

### 示例 1：Wix 域名事件（rank 2，分数 61.6，HN Top + HN Best 双源 ×2）

**中文单帖：**

```text
一个开发者把持有多年的 .com 域名转到 Wix，转账被退款、账号直接被封，
现在 Wix 反过来声称拥有这个域名，还通过不安全的方式索要身份证和银行卡照片。
HN 上已经吵翻了（双榜上榜）。独立开发者转域名前，先看完这条：
https://news.ycombinator.com/item?id=50962809
```

**English version：**

```text
A developer transferred a .com domain they'd owned for years to Wix.
Wix refunded the transfer, locked their account, and now claims ownership —
and asked for photos of their ID and bank card over an insecure channel.
Front page twice today. Worth reading before your next registrar move:
https://news.ycombinator.com/item?id=50962809
```

**发布前核对：** 打开 HN 帖读当事人自述原文；"Wix claims ownership" 是帖子标题的说法，
帖内如有 Wix 回应要一并呈现。不引用帖子里没给出的数字。

### 示例 2：韩国 AI 补贴按用户数分配（rank 27，分数 46.4，36氪快讯）

**中文单帖：**

```text
韩国把 AI 补贴和用户数量挂钩了。
三大财团（SK电讯、KT、Kakao）共建的公共 AI 服务“AI for All”上线三天：
下载 120 万、日活 203 万。
明年 1700 亿韩元的 GPU 租赁预算，将按各家服务数据差异化分配。
（36氪快讯 / 新浪财经）
https://www.36kr.com/newsflashes/4118562511704065
#AI #韩国
```

**Thread 拆法：**

```text
1/ 政府 AI 服务最怕什么？烧完补贴没人用。韩国想了个直接的办法：按用户数分钱。
2/ “AI for All”上线 3 天：累计下载 120 万次，日均活跃 203 万。
3/ 明年用于 GPU 租赁的 1700 亿韩元预算，将依据各服务的用量和表现，在三家财团之间差异化分配。
4/ 对做 AI 产品的启发：<你的观点>
原文：https://www.36kr.com/newsflashes/4118562511704065
```

**发布前核对：** 36氪快讯转自新浪财经，属于二手来源；数字在使用前尽量找韩国政府/韩媒原始报道二次确认。

### 示例 3：工具推荐 — sickn33/agentic-awesome-skills（rank 21，GitHub Trending）

```text
📦 sickn33/agentic-awesome-skills — 3,823+ 个可复用的 AI Agent Skills
· 兼容 Claude Code / Codex / Cursor / Gemini CLI
· 带本地目录检索、Agent 自选 Skill、执行前 plan 预览
· 想给自己的 Agent 装一整套技能库的可以去看
https://github.com/sickn33/agentic-awesome-skills
```

---

## 4. 选题判断清单（发之前过一遍）

- [ ] **时效**：`age_hours` 超过 24h 的条目，加一句“发生了什么变化/现在为什么还值得看”
- [ ] **热度不是质量**：高分里也有标题党/争议帖；HN points 高 ≠ 事实准确
- [ ] **双源优先**：`source_count ≥ 2` 的条目先写；单源爆款先找第二来源
- [ ] **数字有出处**：帖子/简报里的每个数字都要能指回原文摘要或原文；没有就写“据报道”或删掉
- [ ] **区分事实与评论**：HN 评论、推文观点要标“有评论认为”，不能写成事实
- [ ] **付费墙**：FT、LWN SubscriberLink 等只做摘要和链接，不整段搬运
- [ ] **时间与时区**：帖子写“今天/昨天”时换算成读者时区（`trends.json` 里同时有 UTC 和配置时区）
- [ ] **平台规则**：英文单帖 ≤280 字符；话题标签 ≤2 个；图片卡如果用了 `render_card.py`，注明数据时间
- [ ] **图片卡**：`render_card.py` 生成的卡片分数/标题来自当次抓取，发布前对照最新 `trends.json`

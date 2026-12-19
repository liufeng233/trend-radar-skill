# trend-radar-skill — 情报与选题监控（RSSHub + 每日热榜雷达）

每天早上刷一遍 HN、GitHub Trending、arXiv、36氪……复制链接、排先后、写选题，
半小时就过去了，还经常漏掉真正值得写的那一条？

这个 Skill 把「情报监控」做成一条能自动跑的雷达流水线：
**配置信息源 → 多源抓取 / 去重 / 加权打分 → 增量对比（只报新出现的）→ 出每日选题简报 + X 帖草稿 + 可发布的分辨率卡片**。
每一步都有脚本和过检条件，Agent 可以直接定时跑，也可以随时手动跑。

## 它解决什么

- 信息源太多太散：HN、GitHub Trending、arXiv、Hugging Face Blog、RSSHub 中文快讯，一个个点开太慢
- 同一件事在多个榜单重复出现，手动去重全靠眼睛
- 只会按时间排，不知道「哪条更值得写」：需要来源权重 + 跨源确认 + 关键词 + 时效 + 互动的综合评分
- 定时监控每次把昨天看过的又推一遍：没有 `state.json` 增量对比，旧闻反复刷屏
- 摘要里全是 HTML 标签 / RSSHub 的「Comments on Hacker News | Source」垃圾文本
- 一个源挂掉（arXiv 周末空档、RSSHub 公共实例 403）整个脚本就报错退出
- 中文标题在 Pillow 卡片里变成 `□□□` 豆腐块，长标题和分数标签互相重叠
- 拿到热榜还是不知道怎么写：缺「热榜 → 每日选题简报 → X 帖」的模板和红线清单

## 安装

把下面这句发给你的 Agent（Claude Code / Codex / Antigravity 等支持 Skill 的工具）：

```text
帮我安装这个 Skill：https://github.com/liufeng233/trend-radar-skill
装到你的 skills 目录，装完告诉我它会在什么情况下被触发，并跑一遍 scripts/install.sh。
```

或手动克隆到 skills 目录（文件夹名必须与 Skill 名一致），然后重启工具让它重新扫描：

```bash
git clone https://github.com/liufeng233/trend-radar-skill \
  ~/.agents/skills/trend-radar-skill
cd ~/.agents/skills/trend-radar-skill
bash scripts/install.sh
```

`install.sh` 会检查 / 做的事：

1. `python3`（≥ 3.9）
2. 在仓库内创建 `.venv` 并安装 `scripts/requirements.txt`：
   `feedparser`、`beautifulsoup4`、`requests`、`Pillow`（纯 Python，无需 ffmpeg 等系统二进制）
3. 验证 import 并打印版本号

也支持 `--system-pip`（用 `pip --user` 安装）、`--skip-python-deps` 和 `--help`。

装完后用 venv 里的 Python 运行脚本即可：

```bash
source .venv/bin/activate          # 或者直接写 .venv/bin/python
python scripts/fetch_trends.py --help
python scripts/watch_diff.py --help
python scripts/render_card.py --help
```

> 零配置也能先跑起来：当目录下没有 `sources.json` 时，`fetch_trends.py` 会自动改用仓库自带的
> `examples/sources.example.json`（HN Top / HN New / arXiv cs.AI / Hugging Face Blog /
> GitHub Trending / RSSHub HN Best / RSSHub 36氪快讯）。想长期使用就复制一份再改：
> `cp examples/sources.example.json sources.json`。
>
> RSSHub 公共实例 `rsshub.app` 经常限流（403 / 超时）。示例配置里 `rsshub_base` 已指向可用的社区镜像
> `https://rsshub.rssforever.com`，保证零配置也能跑通；镜像变慢或失效时，用 `--rsshub-url`（或环境变量
> `RSSHUB_URL`、配置里的 `rsshub_base`）换成自建实例或别的镜像即可。单个源失败不会中断整次抓取，
> 会记录在 `source_health` 里。

## 五步流水线（SKILL.md 有完整 Agent 指令）

1. **信息源配置（`sources.json`）**：支持 5 种源——
   `rss` / `atom`（feedparser）、`rsshub`（填 `route` 即可，基础地址可覆盖）、
   `hackernews`（Firebase API，`topstories` / `newstories` / `beststories` 等 6 种列表）、
   `github_trending`（`language` + `since=daily|weekly|monthly`）。
   每个源可配 `weight` 权重、`limit`、`timeout`、`tags`、`enabled`。
2. **多源抓取、去重、打分（`fetch_trends.py`）**：并发抓取、单源超时与容错；
   URL 规范化（去 `utm_*` 等追踪参数）+ 标题规范化双键去重；合并跨源条目；
   综合评分公式：
   `10 + 10×来源权重 + 15×(跨源数−1) + 关键词加分(标题+8/摘要+3，上限30) + 时效(最高25) + 互动(最高10)`；
   支持 `--since-hours`、`--keywords`、`--only-keywords`、`--exclude`、`--top`、`--rsshub-url`；
   输出 `trends.json`（含每条的 `score_breakdown` 与 `source_health`）和 `trends.md`。
3. **增量对比监控（`watch_diff.py`）**：用 `state.json` 记录已见过的条目 id，
   只把新出现的条目写到 `new_trends.json` / `new_trends.md`；
   状态文件用「临时文件 + fsync + `os.replace`」原子更新；
   支持 `--dry-run`、`--reset`、`--max-age-days`、`--exit-nonempty`（无新增时退出码 3）。
4. **可视化摘要卡（`render_card.py`）**：Pillow 渲染，
   `--theme dark|light`、`--aspect 9:16|16:9`（1080×1920 / 1920×1080）、`--top`、`--title`；
   2× 超采样 + LANCZOS 缩放；自动探测 CJK 字体并逐字符字体回退（中文 / 英文 / 拉丁扩展字符都不出豆腐块），
   emoji 等无字形符号自动丢弃；统一字号自动收缩，文字永不重叠。
5. **热榜 → X 帖 / 每日选题**：读 `trends.json`（不只看 md），按快讯 / 深度 / 工具 / 本地化 / 盲区分层，
   用 `examples/x_post.example.md` 的模板产出每日选题简报和 X 单帖 / Thread 草稿；
   红线：数字必须有出处、引用原文链接、区分事实与评论、不搬运付费墙内容。

## 复制即用的 CLI 示例

### 1) 抓取并排名

```bash
# 零配置试跑（自动用 examples/sources.example.json）
python scripts/fetch_trends.py -o out/trends.json

# 用自己的配置 + 24 小时窗口 + 只要前 20 条 + 可用的 RSSHub 镜像
python scripts/fetch_trends.py --sources sources.json \
  --since-hours 24 --top 20 \
  --rsshub-url https://rsshub.rssforever.com \
  -o out/trends.json

# 关键词聚焦：只留匹配项（AI / agent / 开源），并排除噪音词
python scripts/fetch_trends.py --keywords "AI,agent,开源" --only-keywords
python scripts/fetch_trends.py --exclude "crypto,空投,抽奖"

# 不截断，保留全部条目
python scripts/fetch_trends.py --top 0
```

产出：

```text
out/
├── trends.json     # 机读：排名、分数拆解、来源健康、每条 summary/extra
└── trends.md       # 人读：排名表 + 摘要 + 源健康表
```

### 2) 增量监控（只报新出现的）

```bash
# 第一次跑：全部条目都算新增，并创建 out/state.json
python scripts/watch_diff.py --current out/trends.json

# 之后的定时任务：同一个 trends.json 再跑一次 → 0 条新增
python scripts/watch_diff.py --current out/trends.json

# 预览但不更新 state.json
python scripts/watch_diff.py --current out/trends.json --dry-run

# 无新增时退出码 3（适合 cron / 定时动作做闸门）
python scripts/watch_diff.py --current out/trends.json --exit-nonempty

# 重建状态（把当前条目全部视为新增）
python scripts/watch_diff.py --current out/trends.json --reset
```

产出：`new_trends.json`、`new_trends.md`、`state.json`（默认都在 `trends.json` 同目录）。
定时任务可以这样写：

```bash
0 8 * * * cd /path/to/trend-radar-skill && \
  .venv/bin/python scripts/fetch_trends.py --sources sources.json -o out/trends.json --quiet && \
  .venv/bin/python scripts/watch_diff.py --current out/trends.json --quiet
```

### 3) 渲染摘要卡片

```bash
# 默认：深色主题 + 9:16（1080×1920）+ Top 10
python scripts/render_card.py out/trends.json -o out/trends_card.png

# 浅色主题 + 16:9（1920×1080）+ Top 8
python scripts/render_card.py out/trends.json -o out/trends_card_16x9.png \
  --theme light --aspect 16:9 --top 8

# 自定义标题 / 副标题 / 顶部小字
python scripts/render_card.py out/trends.json -o out/ai_daily.png \
  --title "AI 日报 · 12/20" --subtitle "Top 10 · 6/7 sources ok" --kicker "DAILY AI BRIEF"

# 查看系统里检测到的字体及其 CJK/拉丁覆盖率
python scripts/render_card.py --list-fonts

# 手动指定字体（排在最前）
python scripts/render_card.py out/trends.json --font /path/to/NotoSansCJK-Regular.ttc
```

字体自动查找顺序覆盖 macOS（PingFang / Hiragino / STHeiti）、Windows（微软雅黑 / 黑体 / 等线）、
Linux（Noto Sans CJK / 思源黑体 / 文泉驿 / Droid Sans Fallback），并支持环境变量 `TREND_RADAR_FONT`。
都没有时脚本会警告提示安装 CJK 字体，不会悄悄画出一堆方块。

### 4) 从热榜到帖子

把 `out/trends.json` / `out/new_trends.json` 交给 Agent，按 `SKILL.md` 第 5 阶段和
`examples/x_post.example.md` 的模板产出：

- 每日选题简报（主线、候选选题表、可写角度、待核实清单、源盲区）
- X 单帖（中 / 英）、Thread 拆法、开源项目推荐帖
- 发布前三步核实：打开原文、看时间、交叉比对第二来源

## 信息源配置速查（`sources.json`）

```json
{
  "rsshub_base": "https://rsshub.app",
  "timezone": "Asia/Shanghai",
  "keywords": ["AI", "agent", "LLM", "开源"],
  "exclude": [],
  "defaults": { "timeout": 15, "max_items_per_source": 30, "since_hours": 48 },
  "sources": [
    { "id": "hn-top", "name": "Hacker News Top", "type": "hackernews",
      "list": "topstories", "limit": 25, "weight": 1.2, "tags": ["tech"] },
    { "id": "arxiv-cs-ai", "name": "arXiv cs.AI", "type": "rss",
      "url": "https://rss.arxiv.org/rss/cs.AI", "limit": 20, "weight": 1.0 },
    { "id": "gh-trending", "name": "GitHub Trending", "type": "github_trending",
      "language": "any", "since": "daily", "limit": 15, "weight": 1.1 },
    { "id": "rsshub-36kr", "name": "RSSHub · 36氪快讯", "type": "rsshub",
      "route": "/36kr/newsflashes", "limit": 15, "weight": 1.0 }
  ]
}
```

完整字段表、去重规则、评分细节、`state.json` 结构、`render_card.py` 版式逻辑与排障表都在 `SKILL.md`。
`examples/sources.example.json` 是一份可直接运行的完整示例（7 个免费源）。

## 排障速查（完整表见 `SKILL.md`）

| 现象 | 原因 / 处理 |
|---|---|
| `No module named 'feedparser'` / `'PIL'` | 没用 venv：先 `bash scripts/install.sh`，再 `.venv/bin/python scripts/…` |
| RSSHub 源 403 / 超时 | 公共实例限流：用 `--rsshub-url` 或 `rsshub_base` 换自建 / 可用镜像；失败的源只记录不中断 |
| `arXiv cs.AI` 报 `contained no entries` | arXiv 周末无更新，属正常空档，已在 `source_health` 中如实报告 |
| `watch_diff` 每次都说全是新的 | `state.json` 被删或路径变了：保持 `--state` 路径固定，不要随意 `--reset` |
| 卡片中文变方块 | 运行 `--list-fonts`；装 Noto Sans CJK / 文泉驿，或用 `--font` / `TREND_RADAR_FONT` 指定字体 |

## 姐妹仓库

- [anchor-drift-check](https://github.com/liufeng233/anchor-drift-check) — AI 生图/视频查漂移：
  逐帧对锚点验脸，比例先于五官。
- [video-remix-pipeline](https://github.com/liufeng233/video-remix-pipeline) — 视频二创流水线：
  拆参考片节奏、抠图、锚点验脸、多片段合成与成片质检。
  在 `trend-radar-skill` 里选中的选题，可以直接交给它做成短视频。

## 目录结构

```text
trend-radar-skill/
├── LICENSE
├── README.md
├── SKILL.md
├── examples/
│   ├── sources.example.json
│   ├── trends.example.md
│   └── x_post.example.md
└── scripts/
    ├── fetch_trends.py
    ├── watch_diff.py
    ├── render_card.py
    ├── install.sh
    └── requirements.txt
```

## 来历

做选题监控时，每天都在重复同一套动作：把 HN、GitHub Trending、arXiv、36氪挨个刷一遍，
把重复的链接挑出来，凭感觉排个先后，再想「这条能不能写成帖子」。
后来把「多源抓取 → 去重打分 → 增量对比 → 出卡片 → 写简报」做成了这条可复现的流水线，
顺手把每个坑（RSSHub 限流、空 feed、中文豆腐块、卡片文字重叠、state 重复推送）都写进了容错和测试里。

## License

MIT。随便用，欢迎提 issue 说说你的信息源踩坑经历。

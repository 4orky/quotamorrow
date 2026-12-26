# 额度明日账本（QuotaMorrow）

[English](README.md) | **简体中文**

> **知道还剩多少，也知道下一次何时重置。**

QuotaMorrow（额度明日账本）是一个本地优先的命令行账本，帮助开发者统一管理 AI API
订阅、预付或赠送额度、免费配额和 API Key 到期日。它把四个问题放在一起回答：还剩多少、
什么时候重置、什么时候续费或到期、是否接近预算。

- **本地优先。** 所有数据保存在用户数据目录下的一个 SQLite 文件中。
- **零凭证。** QuotaMorrow 不索取、不保存、也不使用任何 API Key。`api_key` 类型只记录标签和到期日。
- **零网络请求。** 命令行工具不包含网络代码，不会连接任何服务商。
- **绝不自动消耗付费额度。** 不会替你发起任何探测或调用；用量由你手动记录，或从你自己导出的文件导入。
- **Linux 和 macOS 上零第三方运行时依赖**（Windows 会额外安装官方 `tzdata` 数据包以支持 IANA 时区）。

**当前状态：v0.1.1 已在 GitHub 公开发布**（尚未发布到 PyPI，请先从源码安装）。

## 演示

下面两张截图均由真实命令
`quotamorrow --now 2026-12-26T03:00:00+08:00 demo` 的输出渲染而成。**图中全部为内置的虚拟演示数据**，
服务商名称仅作示例。

![QuotaMorrow 演示：status 总览，包含用量、剩余额度和月度预算（虚拟数据）](docs/assets/demo-status.png)

*status 总览：已过期事项排在最前，显示本周期已用和剩余额度、按各条目时区显示的下一次重置/续费/到期，
以及月度预算。虚拟演示数据。*

![QuotaMorrow 演示：check 告警、check --include-resets 和幂等 CSV 导入（虚拟数据）](docs/assets/demo-check.png)

*默认 `check`（不含常规重置）、`check --include-resets`，以及同一份 CSV 导入两次且不产生重复记录。虚拟演示数据。*

亲自试一下（使用临时账本，不会碰你的真实账本）：

```bash
quotamorrow demo
```

## 已实现（v0.1.1）

**账本**

- 四类账目：`subscription`（订阅）、`credit`（预付或赠送额度）、`free_quota`（免费配额）、
  `api_key`（仅标签和到期日）。
- 增删改查命令：`add`、`list`、`show`、`edit`、`remove`。
- SQLite 存储并带结构版本管理；v1 账本会原地升级到 v2。

**重置周期与时区**

- `daily`（每日）、`weekly`（每周）、`monthly`（每月，处理月末和闰年）、`interval`
  （从锚点起每 N 小时/天）和 `rolling` 滚动窗口（如 5h、7d）。
- 每个条目可单独设置 IANA 时区，并处理夏令时。

**用量与预算**

- `usage add` 和 `usage list`（支持 `--item`、`--since`、`--until`、`--json` 过滤）。
- `usage import` 导入本地 CSV/JSON 文件，支持列映射（`--map 字段=列名`）、
  `--dry-run` 预览和确定性去重。
- `budget set|list|remove`：按币种设置月度总预算，或为单个条目设置月度预算，
  支持警告阈值（默认 80%）和严重阈值（默认 100%）。

**视图、提醒与导出**

- `status`：列出每个条目的已用/剩余、下一事项和预算状态，并附预算表。
- `upcoming --days N`：未来 N 天内的事项，以及已过期的一次性事项。
- `check [--days N] [--include-resets] [--json]`：无需处理时不输出并返回 0；
  否则输出提醒并返回 1，方便接入 cron。使用 `--json` 时始终输出 JSON：无需处理时为 `needs_attention: false`、`alerts: []`。默认不把常规免费配额重置算作提醒，
  加上 `--include-resets` 才会列出。
- `export --format json|csv|markdown [--output 路径]`。
- `demo`：使用内置虚拟数据的完整演示。

**安全**

- 名称、标签和备注中如果出现疑似密钥的文本（如 `sk-`、`AIza`、`ghp_`、`xai-`），会被拒绝写入。
- `scripts/check_secrets.py` 会扫描已跟踪文件中疑似密钥的字符串和账本数据库文件。

## 计划中（路线图）

以下功能**尚未实现**，会根据真实 Issue 和用户反馈调整。

- 可选的只读同步：读取服务商的免费余额接口（绝不发起会产生费用的调用）。
- 从本地编程 Agent 日志导入用量。
- 本地网页面板或终端界面。
- 桌面或推送通知。
- 服务商免费额度预设库。

QuotaMorrow 永远不会发送会消耗付费额度的请求。

## 安装

需要 Python 3.11 或更高版本。**目前尚未发布到 PyPI**，请先从源码安装：

```bash
git clone https://github.com/4orky/quotamorrow.git   # 仓库公开发布后可用
cd quotamorrow
pipx install .          # 或：uv tool install .
# 或在虚拟环境中：
python -m pip install .
```

也可以直接对下载的源码目录安装：

```bash
pipx install /path/to/quotamorrow
```

等 PyPI 发布后，才能使用 `pipx install quotamorrow`、`uv tool install quotamorrow`
或 `pip install quotamorrow`。在那之前这些命令会失败。

检查安装：

```bash
quotamorrow --version   # quotamorrow 0.1.1
```

## 快速上手

```bash
# 用虚拟数据查看完整演示
quotamorrow demo

# 添加账目
quotamorrow add subscription --provider OpenAI --name "ChatGPT Plus" --price 20 --currency USD \
  --cycle monthly --day 31 --timezone Asia/Shanghai
quotamorrow add credit --provider Anthropic --name "Promo credit" --amount 25 --unit USD \
  --expires 2027-01-15 --timezone Asia/Shanghai
quotamorrow add free-quota --provider Google --name "Gemini free tier" --limit 1500 --unit requests \
  --cycle daily --at 00:00 --timezone America/Los_Angeles
quotamorrow add free-quota --provider Anthropic --name "Rolling window" --limit 50 --unit messages \
  --cycle rolling --window 5h --timezone UTC
quotamorrow add api-key --provider xAI --name "laptop label" --expires 2027-01-10

# 总览与近期事项
quotamorrow status
quotamorrow upcoming --days 30

# 手动记录用量（--item 可以是编号、唯一名称或 服务商/名称）
quotamorrow usage add --item "Gemini free tier" --amount 120
quotamorrow usage add --item 1 --amount 1 --unit month --cost 20 --currency USD
quotamorrow usage list --item "Gemini free tier"

# 从本地 CSV/JSON 文件导入用量（先预览再导入；重复导入不会产生重复记录）
quotamorrow usage import usage.csv --dry-run
quotamorrow usage import usage.csv
quotamorrow usage import export.json --map item=model --map amount=tokens

# 月度预算
quotamorrow budget set --overall --amount 30 --currency USD
quotamorrow budget set --item "Gemini free tier" --amount 5 --currency USD --warn 80 --critical 100
quotamorrow budget list

# 提醒（有需要处理的事项时退出码为 1）
quotamorrow check --days 7
quotamorrow check --days 7 --include-resets

# 导出
quotamorrow export --format markdown --output ledger.md
quotamorrow export --format csv
quotamorrow export --format json
```

CSV 导入文件可以使用以下列名（能识别常见别名，也可以用 `--map` 映射）：

```csv
item,amount,unit,at,cost,currency,notes
Gemini free tier,40,requests,2026-12-25T11:00,0.10,USD,example
```

用 cron 每天早上运行 `check`，只有在有需要处理的事项时才会有输出：

```cron
0 9 * * * quotamorrow check --days 7
```

`check` 退出码：`0` 表示无需处理；`1` 表示发现提醒（或输入无效，例如 `--days` 为负数）。

## 数据存放位置

账本是一个 SQLite 文件。可以用 `--db 路径` 或环境变量 `QUOTAMORROW_DB` 指定位置。默认位置：

| 平台 | 默认路径 |
|---|---|
| Linux / BSD | `${XDG_DATA_HOME:-~/.local/share}/quotamorrow/ledger.db` |
| macOS | `~/Library/Application Support/quotamorrow/ledger.db` |
| Windows | `%LOCALAPPDATA%\quotamorrow\ledger.db` |

## 隐私与安全

- **默认离线。** 软件包不包含网络客户端代码，不发起任何请求。
- **不保存凭证。** 没有存放 API Key、Token 或密码的字段。疑似密钥检测会拒绝粘贴到文本字段中的常见密钥格式；
  它用于防止误操作，并不是完整的密钥扫描器。
- **数据留在本地。** 数据库位于用户数据目录，不在任何代码仓库内。项目的 `.gitignore` 会排除
  `*.db`、`*.sqlite*` 和 `.env` 文件。
- **不会自动花钱。** 用量只来自你的记录或导入，不会调用任何付费 API。
- **演示相互隔离。** `quotamorrow demo` 只在临时账本中使用虚拟数据。

## 开发

```bash
git clone https://github.com/4orky/quotamorrow.git
cd quotamorrow
python -m pip install -e ".[dev]"
python -m pytest
python scripts/check_secrets.py
```

参见 [CONTRIBUTING.md](CONTRIBUTING.md) 和 [CHANGELOG.md](CHANGELOG.md)。

## 许可证

[MIT](LICENSE) © 2026 4orky / QuotaMorrow Contributors

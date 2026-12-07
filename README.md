# 适配小游戏（AstrBot 插件合集）

两款专为 **AstrBot（>= 4.29.0 + OneBot/aiocqhttp）** 设计的轻量化中文互动小游戏插件：**本地离线索引驱动核心判定**，零复杂依赖、防作弊/防篡改、自带完整单元测试与独立配置。

---

## 插件一览

| 插件目录 | 适用场景 | 核心机制 | 版本 |
| --- | --- | --- | --- |
| `astrbot_plugin_shana_feihualing` | **QQ 私聊** | 本地 8 万句古诗词库校验 + 物理隔离防篡改接诗 + 严格/休闲双模式 + 赛后点评 | `0.3.0` |
| `astrbot_plugin_shana_group_guessr` | **QQ 群聊** | 本地 Bangumi 角色索引 + 10 次机会多人合作猜角色 + 多维线索计分 + 赛后点评 | `0.1.1` |

---

## 一、私聊飞花令 (`astrbot_plugin_shana_feihualing`)

### 特点
- **局内防篡改物理拼接**：若配置了 `turn_provider_id`（推荐轻量低档 Flash），模型仅生成 10–25 字过渡语，程序直接在其后物理拼接数据库原诗与出处，**诗句与作者 100% 不被篡改**；留空或超时则自动回退纯程序秒回。
- **严格 / 休闲双模式**：
  - **严格模式（默认）**：必须命中本地古诗词库（自动拆句并标注诗名与作者）；
  - **休闲模式**：只要包含令字、本局未重复、且为 4–16 个中文汉字即判通过（命中词库亦附出处）。
- **赛后点评与私聊感知**：完成至少 1 回合后结束对局，程序先结算战绩，再可选调用 `review_provider_id` 发一条赛后短评，并在后续 2 小时内的私聊通过临时块自然感知刚才的对局。
- **安全不串戏**：支持 `300` 秒无操作自动超时失效，后续消息直接放行回正常私聊。

### 常用指令
- **非对局时**：`飞花令`（随机令字）/ `飞花令 月` / `飞花令 花 休闲` / `飞花令 战绩` / `飞花令 帮助`
- **对局中直接发诗句**：如 `床前明月光，疑是地上霜`
- **局内控制词**：`提示`（每局 3 次）/ `切换休闲` / `切换严格` / `状态` / `认输` / `结束`

---

## 二、QQ 群聊猜角色 (`astrbot_plugin_shana_group_guessr`)

### 特点
- **多人合作 10 次机会**：所有群成员共享 10 次有效猜测，重名、仅查到前缀、重复猜过和查无此人均不扣次数。
- **多维本地线索锁定**：基于 [Bangumi Archive](https://github.com/bangumi/Archive) 离线索引，自动对比男女、动画作品数、热度、最高评分、早晚登场与共同标签。
- **程序计分 + 可选赛后点评**：猜中加 3 分，每个维度首次锁定加 1 分；结算后可由 `review_provider_id` 补充一条简短评语。

### 常用指令
- `来局猜角色` / `@机器人 我想玩猜角色`：开局
- `猜 御坂美琴` / `猜 #编号`：猜角色或从候选中选择
- `猜角色 状态` / `猜角色 结束`：查看剩余次数或关闭当前局

---

## 三、离线索引构建与部署

两个插件均采用**纯 Python 标准库**运行，首次部署前需各自构建一次离线 SQLite 索引：

```powershell
# 1. 构建飞花令诗词库（chinese-poetry 开源语料）
cd shana_feihualing
python build_corpus.py --download --output plugin/poetry.sqlite3
python -B -m unittest discover -s .

# 2. 构建猜角色索引（先从 Bangumi Archive 下载归档 zip）
cd ../shana_group_guessr
python build_catalog.py <Bangumi归档.zip> plugin/catalog.sqlite3
python -B -m unittest discover -s .
```

### 安装到 AstrBot
1. 将两款插件各自的 `plugin/` 目录内容分别复制到：
   - `AstrBot/data/plugins/astrbot_plugin_shana_feihualing/`
   - `AstrBot/data/plugins/astrbot_plugin_shana_group_guessr/`
2. 在 AstrBot 插件管理页重载插件：
   - **飞花令**：按需配置 `allowed_users`（留空则允许所有私聊）、`default_mode`、`turn_provider_id`、`review_provider_id`，开启 `enabled`。
   - **猜角色**：填写允许开局的 `allowed_groups` 群号列表，按需配置 `review_provider_id`，开启 `enabled`。

---

## 致谢与数据来源
- 古诗词数据源：[chinese-poetry/chinese-poetry](https://github.com/chinese-poetry/chinese-poetry)
- 二次元角色数据源：[bangumi/Archive](https://github.com/bangumi/Archive)

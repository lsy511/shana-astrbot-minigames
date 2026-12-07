# QQ 私聊飞花令 (`astrbot_plugin_shana_feihualing`)

本地古诗词库驱动的 QQ 私聊飞花令小游戏，**防篡改物理拼接**（数据库原诗 + 可选夏娜过渡语），支持严格/休闲双模式、赛后夏娜锐评与近期对局感知。

## 玩法与指令

### 1. 开局与战绩（非对局状态）
- `飞花令` / `/飞花令` / `来局飞花令`：从高频令字池（花、月、春、风、雪、山、水、云、酒、梦、夜、秋、雨、江等）随机抽字开局。
- `飞花令 月` / `飞花令 花 休闲`：指定令字与校验模式开局。
- `飞花令 战绩`：查看本私聊的历史局数、胜负与单局最高回合。
- `飞花令 帮助`：查看简明规则与指令。

### 2. 对局中直接发诗句（无前缀）
开局后插件会接管该私聊会话，直接发送诗句即可接招（支持发送带标点的上下句，程序会自动拆分校验含令字的那句）：
- **严格模式（默认）**：必须命中本地古诗词库（`poetry.sqlite3`），自动标注诗名与作者。
- **休闲模式**：只要包含令字、本局未重复、且为 4–16 个中文汉字即判通过（若命中词库也会标注出处）。
- **零篡改夏娜口吻接诗**：若配置了 `turn_provider_id`（默认 `shana-gemini-3.8-flash-group-low`），每回合由模型仅生成一句 10–25 字过渡语，程序直接物理拼接数据库原诗与出处；超时或失败自动回退纯程序回复。
- **赛后锐评与记忆**：完成至少 1 回合后结束对局，程序先结算战绩，随后由 `review_provider_id` 补发一条「夏娜点评」，并在后续 2 小时内的私聊对话中通过临时块自然感知刚才的对局。
- 局内控制词：
  - `提示`：每局最多 3 次，给出带 `□` 遮挡的备用诗句与出处。
  - `切换休闲` / `切换严格`：局内随时切换校验模式。
  - `状态`：查看当前令字、模式、回合数与剩余提示次数。
  - `认输` / `结束` / `退出`：立即结算本局并恢复正常私聊。
- **超时保护**：默认 `300` 秒无操作自动失效，后续消息直接放行给夏娜正常聊天。

## 离线构建词库

```powershell
# 从开源 chinese-poetry 源下载并生成 plugin/poetry.sqlite3
python build_corpus.py --download --output plugin/poetry.sqlite3

# 运行单元测试
python -B -m unittest discover -s .
```

## AstrBot 部署与回滚

1. 运行 `build_corpus.py` 生成 `plugin/poetry.sqlite3`（或放到 `data/plugin_data/astrbot_plugin_shana_feihualing/poetry.sqlite3`，数据目录优先加载）。
2. 将 `plugin/` 目录下的全部文件复制为 `C:\AstrBot\data\plugins\astrbot_plugin_shana_feihualing\`。
3. 在 AstrBot 插件管理页重载插件，按需配置 `allowed_users`、`default_mode`、`timeout_seconds`、`turn_provider_id`、`review_provider_id`，开启 `enabled`。
4. **回滚**：在插件页关闭 `enabled` 并重载，或将 `astrbot_plugin_shana_feihualing` 目录移出 `data\plugins\` 即可。对局记录保存在对应插件数据目录的 `rounds.sqlite3`。

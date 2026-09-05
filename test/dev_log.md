## 开发日志

这段按天记录每个模块从设计到踩坑的过程——作者的学习笔记。

### Day 1
- 完成模块 1（`WorkspaceContext`），跑通 git/非 git 两类目录。
- 修复bug：① `subprocess.run` 误传非法 `cmd=` 参数导致所有 git 调用静默失败（最危险：不报错但数据全假）；② `clip()` 误用模块常量判断而非形参 `limit`。

### Day 2
- 确认后端走 **DeepSeek API + function calling**（而非文本协议）。省掉 parse/retry 整层，但把心智模型从"一坨 prompt 文本"换成"messages 数组"。
- 完成模块 2 骨架：`build_prefix_prompt`（删格式规则/示例段）+ `build_messages` + 四种角色数据格式注释。

### Day 3
- 完成模块 3 工具管线，修复 4 个关键 bug：`name["run"]` 应为 `registry[name]["run"]`（字符串不能下标）；unknown 判空错误；`validate_tool` 契约自相矛盾（docstring 说返回字符串、实现却 raise）；参数硬编码 + 幽灵工具 `search`。改为 spec 驱动 + `_safe_path` 路径穿越防护。
- 收获：**"名字 → 查注册表 → 拿 spec → 调 run"** 是工具调用的中间层；错误以字符串返回（错误是反馈不是终点）。

### Day 4
- 完成模块 2 的 `validate_messages`（配对校验：错配/缺 id/孤儿/重复回填 4 类违规）+ 手工构造四种角色验证。
- 完成模块 4 上下文压缩：轮边界切点 + `compress_messages`。踩了 off-by-one：`boundaries[-N]` 是轮**结束**，要保住 N 轮完整必须从"前一轮结束 +1"（= 新一轮 user）开始切。
- 完成模块 5 记忆持久化。自己尝试 `save()` 时犯了 4 个错：在 save 里**新建 session**（职责混淆）、f-string 漏 `f` 前缀、`open` 漏 `"w"` 模式、键名 `history` 应为 `messages`。
- 完成模块 6 子代理 + `MiniAgent.ask()` 整合：四道有界闸（注册期隐藏 → 运行时检查 → 纵深防御权限 → 小步数+独立 session）。
- 补上被忽略的关键一环：`memory_text()` 注入 system——模块 5 蒸馏了 memory 但 ask 从未读它（白蒸馏），修复后每轮 system 带 `## Working Memory`。
- 收获：**压缩是"视图"操作不是"销毁"**（磁盘 session 永不丢）；depth 当时只在内存（from_session 恢复后重置为 0），这一隐患在 Day 6 通过 session meta 持久化修复。

### Day 5
- **接入真实 DeepSeek API**：新增 `DeepSeekModelClient`——`complete(messages, tools)` 返回与 FakeModelClient **同构**的 dict，`MiniAgent.ask()` **零改动**从假数据切到真实 API。设计要点：openai 延迟导入（隔离环境没装也不崩）、API 失败返回 None 而非抛异常（ask 有兜底）、key 从 `.env`/环境变量读。
- 踩了 3 个真实环境的坑：
  ① `.env` 里 key 被**单引号包裹**（`'sk-xxx'`）→ 原样发给 API → 401。写了 `load_env_file()` 自动剥引号 + 剥 BOM（Windows 记事本/Set-Content 会写 UTF-8 BOM，让首行 key 名变成 `\ufeffDEEPSEEK_API_KEY` 匹配不上）。
  ② **GBK 编码崩溃**：`_run_shell`/`_run_git` 的 `subprocess.run` 没指定 encoding，Windows 默认 GBK，输出含中文/UTF-8 字节就 `UnicodeDecodeError` 崩在线程里。修复：两处都加 `encoding="utf-8", errors="replace"`。
  ③ **max steps reached**：工具结果崩了 → agent 拿不到反馈 → 反复试工具耗尽预算。加了一条行为规则"能直接回答就别调工具"，闲聊型问题不再被过度工具化。
- 收获：**"client 接口同构"是接真实 API 的关键抽象**——只要 mock 和真实实现返回相同 dict 结构，整个 agent 主循环无需改动即可切换；真实环境的坑（编码/引号/BOM）只有真跑一次才会暴露，mock 测试测不到。

### Day 6
- **depth 持久化优化**：session 加 `meta.depth`，`from_session` 恢复时读回——恢复的若是曾经的子/孙 agent 仍保持原深度，不会"重置为顶层"重新获得 delegate 权限（防越权，对齐 DSH 的 `delegationDepth`）。验证：depth=2 的孙存档恢复后 delegate 不可见 ✅。
- **澄清概念**：多轮会话 ≠ from_session。进程内多轮是 `while` 循环连续 `ask()`（内存 session 累积）；`from_session` 是跨进程恢复。"Working Memory 跨轮注入"是**每一轮 `ask()` 都把当前累积的 task/files/notes 拼进 system 消息**（代码 `:804-807`），与 session 新旧无关。
- **`note_tool` 语义修正**：files 只记真正读写过的文件（read/write/patch），`list_files` 的目录坐标（`.`）不再污染 files——目录内容本来就在 result→notes 里。

### Day 7
- **流式输出**：`ask(user_message, on_delta=..., on_tool=...)` 加两个可选回调——`on_delta` 模型生成答复时逐 chunk 实时回调（DeepSeek `stream=True`），`on_tool` 工具执行前回调进度。**设计要点：完整状态照存（record 不变），增量只是投影给 UI**（DSH 事件溯源思维）。默认 None 时行为与旧版完全一致（隔离测试零改动）；子代理内部静默（不打扰用户，延续"子不污染父"）。
- **实现细节**：真实 client 的流式轮若返回 tool_calls，arguments 是**分片到达**的，必须累积拼装（`_collect_stream`）；工具轮 content 为 None 无增量，正常返回 dict。
- 收获：**"旁路回调"让 UI 体验与核心逻辑解耦**——agent 主循环不知道也不关心输出是不是流式的；fake 无流式（on_delta 不触发），真实流式只有真调 API 才能验证。
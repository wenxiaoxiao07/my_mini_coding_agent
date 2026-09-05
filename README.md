# my_mini_agent

一个正在学习中的迷你编码 Agent，基于 **DeepSeek API + function calling** 重新实现。
本项目是 [mini-coding-agent](https://github.com/) 的学习重写版——不是抄源码，而是按模块隔离、逐个吃透数据格式与流转后，自己动手写出来的实现。

> 这份 README 同时是给未来自己的学习记录，也是给同样在学 Agent 开发的同学的一份参考。等项目成型后会正式开源，希望能帮到更多人。

**License: MIT** · 纯学习项目，欢迎 Fork / PR / 提 Issue 一起改进。

---

## 为什么有这个项目

学一个编码 Agent，最容易卡的不是"某个函数怎么写"，而是**整个数据流转的思路**——消息怎么从用户流向模型、工具调用怎么从模型流向执行、结果怎么回流、历史怎么压缩、记忆怎么持久化、子代理怎么有界。

直接读成熟项目（如 DSH）工程量太大，直接抄又学不透。本项目采取**折中路线**：以一个精简的 mini-coding-agent 为骨架，按六大模块**隔离学习**，每个模块先独立吃透它的输入/输出数据格式与内部流转，最后再整合接线。后端选 DeepSeek API 的 function calling，省掉文本协议的 parse/retry 整层，把精力放在真正值得学的地方。

---

## 学习方法论

本项目遵循三条原则：

1. **模块隔离**——每个模块先独立跑通，用假数据驱动，不依赖其他模块、不碰真 API。先看清"数据长什么样"，再谈"怎么连起来"。
2. **数据契约优先**——每个模块都钉死自己的输入/输出数据格式（字段、类型、结构）。整合时只要格式对齐就能接线。
3. **维持源项目风格**——单文件主实现 + 测试分离，简洁可对照，便于和 mini-coding 源码一一对应。

---

## 六大模块路线图（全部闭环 ✅）

按实现顺序（依赖关系）排序：

| 顺序 | 模块 | 解决什么 | 主要产出 | 状态 |
|------|------|----------|----------|------|
| 1 | 工作环境提取 | 启动期采集 git/文档快照 | `WorkspaceContext` | ✅ 完成 |
| 2 | 消息构造与校验 | 钉死 messages 四种角色 + 配对铁律 | `build_messages` / `validate_messages` | ✅ 完成 |
| 3 | 工具调用管线 | 校验→防重复→授权→执行→clip | `build_tools` / `to_api_tools` / `run_tool` | ✅ 完成 |
| 5 | 记忆持久化 | session 落盘 + 崩溃恢复 + 蒸馏摘要 | `SessionStore` / `record` / `note_tool` / `remember` | ✅ 完成 |
| 4 | 上下文压缩 | messages 膨胀后压缩（保配对） | `_round_boundaries` / `compress_messages` | ✅ 完成 |
| 6 | 子代理与整合 | 有界子代理 + 主循环接线 | `MiniAgent.ask()` / `tool_delegate` / `from_session` | ✅ 完成 |

> 注：模块 5 排在模块 4 之前实现，因为压缩的对象是已持久化的历史——先有持久化再压缩更顺。

---

## 整合层：MiniAgent.ask() 主循环

六大模块最终在 `MiniAgent.ask()` 里接线，构成 function calling 的心脏：

```
用户输入
  → ① memory.task 只设一次 + record(user) 立即落盘
  → ② 循环:
       messages = [system] + session["messages"]        ← 模块2/4：完整历史（含配对）
       system  = 身份+规则+workspace快照 + Working Memory ← 模块1+5：memory 摘要注入
       response = client.complete(messages, tools=...)   ← 模块3：to_api_tools 生成 tools=
        ├─ 无 tool_calls → record(assistant) → 返回（最终答复）
        └─ 有 tool_calls → record(assistant带tool_calls)
             for call: run_tool(name, args, approve=...)  ← 模块3 管线
                       note_tool(...)                      ← 模块5 蒸馏
                       record(to_tool_message(call.id, ...)) ← 模块2 配对回填
       budget: tool_steps < max_steps, attempts < max_attempts  ← 双预算防摆烂
  → ③ tool_delegate: 递归构造只读子 agent（独立 session），有界执行子任务
```

**流式输出**：`ask(user_message, on_delta=..., on_tool=...)` —— `on_delta` 在模型生成答复时逐 chunk 实时回调（`DeepSeekModelClient` 内部 `stream=True`），`on_tool` 在工具执行前回调进度。完整状态照存（record 不变），增量只是投影给 UI；默认 None 行为与无流式一致。

**给模型的上下文是三层**：稳定槽位（Working Memory: task/files/notes）+ 流动历史（messages 数组，超长由 `compress_messages` 摘要）+ 当前指令（本轮 user）。

---

## 已掌握的数据契约（学习记录）

### 模块 1：WorkspaceContext

工作区快照对象，启动期采集，带全量兜底与 clip。

```python
WorkspaceContext(
    cwd,              # 当前工作目录
    repo_root,        # git 仓库根
    branch,           # 当前分支，非 git 则 "-"
    default_branch,   # 默认分支（去掉 origin/ 前缀）
    status,           # git status --short，clip 1500
    recent_commits,   # 最近 5 条 oneline，空则 ["- none"]
    project_docs,     # {相对路径: 文档内容 clip 1200}
)
```

关键设计：`_run_git(args, fallback)` 全量兜底（非 git 目录不崩）；`docs` 用 `relative_to(repo_root)` 去重；`clip(text, limit)` 全局截断。

### 模块 2：消息格式（DeepSeek function calling）

function calling 下"提示词"是结构化 `messages` 数组，四种角色：

```
system:    {"role":"system",    "content":"<身份+规则+workspace快照+Working Memory>"}
user:      {"role":"user",      "content":"<用户本次输入>"}
assistant: {"role":"assistant", "content":"<文本或null>",
            "tool_calls":[{"id":"call_xxx","type":"function",
                           "function":{"name":"read_file","arguments":"{\"path\":\"x\"}"}}]}
tool:      {"role":"tool",      "tool_call_id":"call_xxx", "content":"<结果或error>"}
```

**铁律**：每个 `role:tool` 的 `tool_call_id` **必须**对应前面某条 `assistant.tool_calls` 里的 `id`，配对断了 API 直接报错。`validate_messages(messages) -> list[str]` 负责结构校验（模块 4 压缩后必查）。

关键设计：system prompt **不带工具定义**（走 API 的 `tools=` 参数）、**不带格式规则**（API 自己管格式）；`memory_text(session)` 把蒸馏记忆渲染进 system。

### 模块 3：工具注册表与管线

```python
# 注册表（模块3核心数据契约）
{name: {"description": str,
        "parameters": {"path": "str='.'", ...},   # 人话签名："str"/"int"，'=' 后有默认值=可选
        "risky": bool,
        "run": callable(args) -> str}}            # 闭包捕获 root → 路径安全

# 转换层：人话签名 → JSON Schema（给 API）
to_api_tools(registry) -> [{"type":"function","function":{name,description,parameters}}]

# 管线（错误以字符串返回，不抛异常——错误是反馈，模型下一轮看到并纠正）
run_tool: unknown? → validate(必填+路径安全) → repeated? → approve → run → clip
```

关键设计：`_safe_path(root, value)` 路径穿越防护；`approve` 是注入的策略回调（隔离阶段传 lambda，整合阶段传 `MiniAgent.approve`）。

### 模块 4：上下文压缩

```python
_round_boundaries(messages) -> list[int]   # 安全切点：assistant 且无 tool_calls（轮结束）
compress_messages(messages, recent_rounds=3, max_chars, summarize) -> list
# 超预算才触发 → 保留最近 N 轮原文 → 旧轮切块逐块摘要 → 摘要拼成 user 消息放最前 → validate_messages 保险栓
```

关键设计：**切点必须在轮边界**（不能切断 tool 配对）；`summarize` 注入（隔离阶段用 clip 降级，整合阶段换真实 LLM）；压缩是"视图"操作——session 文件里完整历史永不销毁。

### 模块 5：记忆持久化

```python
session = {"id", "created_at", "workspace_root",
           "messages": [...],                       # DeepSeek 消息数组（原文）
           "memory": {"task", "files"[8], "notes"[5]}}  # 蒸馏摘要（LRU 截断）

SessionStore: save(全量覆盖写) / load / list_sessions(mtime倒序) / latest
record(session, store, message)   # append + 立即 save（崩溃可恢复的关键）
remember(bucket, item, max_len)   # 去重(先remove) → 追加末尾 → 超长截头部（LRU）
note_tool(...)                    # files 记碰过的文件(8)，notes 记 clip(result,220) 摘要(5)
```

关键设计：memory 只存摘要，**原文在 messages 里**；`new_session` 是唯一造新会话的地方，`save` 从不新建。

### 模块 6：子代理与有界性

```python
tool_delegate(args):  # 四道有界闸
  ① depth >= max_depth → delegate 根本不注册（不可见=无法发起）   ← 第一道
  ② tool_delegate 内运行时 depth 检查                            ← 第二道
  ③ approval_policy="never" + read_only=True（纵深防御）          ← 第三道
  ④ max_steps 更小（默认 3）+ 独立 session（子历史不污染父）        ← 第四道
  child.session["memory"]["notes"] = [父历史 300 字符摘要]         ← 上下文传递
```

---

## 项目结构

```
my_mini_agent/
├── my_mini_agent.py        # 主实现（单文件：六模块 + MiniAgent + 双 model client）
├── test/                   # 每个模块一个独立验证脚本（离线，FakeModelClient）
│   ├── test_workspace.py   # 模块 1：git/非 git 目录 + 快照
│   ├── test_messages.py    # 模块 2：四种角色构造 + 配对校验 5 用例
│   ├── test_tools.py       # 模块 3：管线 8 项（未知工具/路径穿越/重复/拒绝）
│   ├── test_context.py     # 模块 4：轮边界 + 压缩后配对完整
│   ├── test_memory.py      # 模块 5：落盘/恢复/LRU/蒸馏 7 项
│   └── test_subagent.py    # 模块 6：委派/只读/depth防递归/resume
├── examples/
│   └── run_real.py         # 接真实 DeepSeek API 的交互式运行脚本
├── diagrams/               # 结构图（archify）
├── .env                    # DEEPSEEK_API_KEY=...（不入库，key 可不带引号）
├── .gitignore
├── LICENSE                 # MIT License
└── README.md               # 本文件
```

## 运行

### 隔离验证（不需要 key，离线跑）

```bash
# 环境（示例，按你自己实际情况；openai 包所在环境均可）
conda activate langgraph

# 跑全部模块验证（Windows 控制台中文乱码时先设 UTF-8）
$env:PYTHONIOENCODING='utf-8'
python test/test_workspace.py
python test/test_messages.py
python test/test_tools.py
python test/test_context.py
python test/test_memory.py
python test/test_subagent.py
```

### 接真实 DeepSeek API

1. 在 [DeepSeek 开放平台](https://platform.deepseek.com/) 创建 API key，填入 `.env`：
   ```
   DEEPSEEK_API_KEY=sk-xxxx
   ```
   （key 可不带引号——`load_env_file()` 会自动剥离引号和 BOM，两种写法都行）
2. 跑交互式真实测试：
   ```bash
   conda activate langgraph
   $env:PYTHONIOENCODING='utf-8'
   python examples/run_real.py
   ```

> 安全提醒：`approval_policy="auto"` 下 agent 会真执行 `run_shell`/`write_file`，建议先在临时目录里试。

## 依赖

- Python 3.13+
- `openai` 2.x（DeepSeek API 兼容 OpenAI SDK 调用方式；隔离测试阶段可选，接真实 API 时需要）
- `rich`（测试输出美化，可选）

---

## 学习日志

### Day 1
- 完成模块 1（`WorkspaceContext`），跑通 git/非 git 两类目录。
- 复盘修了两个 bug：① `subprocess.run` 误传非法 `cmd=` 参数导致所有 git 调用静默失败（最危险：不报错但数据全假）；② `clip()` 误用模块常量判断而非形参 `limit`。
- 收获：git 采集的"兜底"不仅是命令失败要兜底，**自己写错了也要能被测试发现**——测试不能只看"跑没跑通"，要看"数据是不是真的采到了"。

### Day 2
- 确认后端走 **DeepSeek API + function calling**（而非文本协议）。省掉 parse/retry 整层，但把心智模型从"一坨 prompt 文本"换成"messages 数组"。
- 完成模块 2 骨架：`build_prefix_prompt`（删格式规则/示例段）+ `build_messages` + 四种角色数据格式注释。

### Day 3
- 修复模块 1 遗留 bug：`openai` 未装导致 import 失败（模块 3 不需要它，移除 import）。
- 完成模块 3 工具管线，修复 4 个关键 bug：`name["run"]` 应为 `registry[name]["run"]`（字符串不能下标）；unknown 判空错误；`validate_tool` 契约自相矛盾（docstring 说返回字符串、实现却 raise）；参数硬编码 + 幽灵工具 `search`。改为 spec 驱动 + `_safe_path` 路径穿越防护。
- 收获：**"名字 → 查注册表 → 拿 spec → 调 run"** 是工具调用的中间层；错误以字符串返回（错误是反馈不是终点）。

### Day 4
- 完成模块 2 的 `validate_messages`（配对校验：错配/缺 id/孤儿/重复回填 4 类违规）+ 手工构造四种角色验证。
- 完成模块 4 上下文压缩：轮边界切点 + `compress_messages`。踩了 off-by-one：`boundaries[-N]` 是轮**结束**，要保住 N 轮完整必须从"前一轮结束 +1"（= 新一轮 user）开始切。
- 完成模块 5 记忆持久化。自己尝试 `save()` 时犯了 4 个错：在 save 里**新建 session**（职责混淆）、f-string 漏 `f` 前缀、`open` 漏 `"w"` 模式、键名 `history` 应为 `messages`。
- 完成模块 6 子代理 + `MiniAgent.ask()` 整合：四道有界闸（注册期隐藏 → 运行时检查 → 纵深防御权限 → 小步数+独立 session）。
- 补上被忽略的关键一环：`memory_text()` 注入 system——模块 5 蒸馏了 memory 但 ask 从未读它（白蒸馏），修复后每轮 system 带 `## Working Memory`。
- 收获：**压缩是"视图"操作不是"销毁"**（磁盘 session 永不丢）；depth 只在内存是已知短板（from_session 恢复后重置为 0，DSH 持久化到 meta）。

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
- **开源准备**：补 MIT LICENSE + 已知限制章节（如实列出字符数近似/摘要降级/auto 授权等简化点）。

### Day 7
- **流式输出**：`ask(user_message, on_delta=..., on_tool=...)` 加两个可选回调——`on_delta` 模型生成答复时逐 chunk 实时回调（DeepSeek `stream=True`），`on_tool` 工具执行前回调进度。**设计要点：完整状态照存（record 不变），增量只是投影给 UI**（DSH 事件溯源思维）。默认 None 时行为与旧版完全一致（隔离测试零改动）；子代理内部静默（不打扰用户，延续"子不污染父"）。
- **实现细节**：真实 client 的流式轮若返回 tool_calls，arguments 是**分片到达**的，必须累积拼装（`_collect_stream`）；工具轮 content 为 None 无增量，正常返回 dict。
- 收获：**"旁路回调"让 UI 体验与核心逻辑解耦**——agent 主循环不知道也不关心输出是不是流式的；fake 无流式（on_delta 不触发），真实流式只有真调 API 才能验证。

---

## 已知限制（如实说明，欢迎 PR）

这是一个**学习驱动**的项目，功能完整但刻意保持简单。当前已知的简化点：

1. **字符数近似，非 token 计量**——`compress_messages` 的预算用字符数估算，中英混合/代码密集时会偏离真实 token 数。DSH 用真实 token 计量。
2. **压缩摘要用 clip 降级**——`compress_messages` 的 `summarize` 参数默认是文本截断，未接真实 LLM 做语义摘要（接口已留好，注入即可）。
3. **`approval_policy="auto"` 自动放行危险操作**——真实使用建议加人工确认或限制工作区。
4. **单文件结构**——六模块都在 `my_mini_agent.py`，利于学习对照；工程化（拆包、类型标注、文档字符串）留待后续。
5. **`run_shell` 用 `shell=True`**——简单但对命令注入不设防；只应在可信工作区使用。

---

## 后续计划

- [x] 接真实 DeepSeek API（`DeepSeekModelClient` 已实现，真实任务跑通）
- [x] 修 `note_tool` 小瑕疵：`list_files` 的目录路径不再记进 `memory.files`（只记 read/write/patch 的真实文件）
- [x] depth 持久化优化（depth 写入 session meta，`from_session` 恢复不越权——DSH 做法）
- [ ] `compress_messages` 的 `summarize` 换成真实 LLM（当前是 clip 降级）
- [ ] 字符数计量升级为 token 计量（`tiktoken`/DeepSeek tokenizer）
- [ ] 补 pytest 测试套件（当前是脚本式验证，pytest 可做断言回归）
- [ ] 正式发布（填源项目真实链接、写 CHANGELOG、发首个 release）

---

## 致谢

- [mini-coding-agent](https://github.com/) —— 本项目的学习原型，简洁到适合逐模块精读。（*待填：源项目真实仓库地址*）
- DeepSeek —— 提供低成本高质量的 API 后端。

# my_mini_agent

一个基于 **DeepSeek API + function calling** 的迷你编码 Agent，六大模块（工作区感知 / 消息构造 / 工具调用 / 上下文压缩 / 记忆持久化 / 有界子代理）全部实现并整合为一个可运行、可对话的智能体。
本项目是 [mini-coding-agent](https://github.com/rasbt/mini-coding-agent) 的学习重写版——不是抄源码，而是按模块隔离、逐个吃透数据格式与流转后，自己动手写出来的实现。

> 这份 README 既是一份完整的使用文档，也是作者的学习记录，希望同样在学 Agent 开发的同学能从中获得参考。


---

## 功能特性

- **完整的 function calling 主循环**——`MiniAgent.ask()` 统一处理消息拼接、工具调用、配对回填、双预算防摆烂
- **流式输出**——`on_delta` 逐字实时回显最终答复，`on_tool` 实时显示工具调用进度，体验不再是"干等"
- **六种内置工具**——`list_files` / `read_file` / `write_file` / `patch_file` / `run_shell` / `delegate`，带路径穿越防护与授权策略
- **会话级记忆**——每轮自动落盘（崩溃可恢复），`memory{task, files, notes}` 蒸馏摘要跨轮注入 system
- **上下文压缩**——超长历史按"轮边界"摘要，绝不切断 tool 配对（`validate_messages` 保险栓）
- **有界子代理**——委派只读子 agent 调研子任务，深度持久化防 resume 越权
- **双运行模式**——`FakeModelClient` 离线验证（零成本）+ `DeepSeekModelClient` 接真实 API
- **六套独立验证**——每个模块一个测试脚本，覆盖正常路径与异常路径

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

## 六大模块（按实现顺序）

| 顺序 | 模块 | 解决什么 | 主要产出 |
|------|------|----------|----------|
| 1 | 工作环境提取 | 启动期采集 git/文档快照 | `WorkspaceContext` |
| 2 | 消息构造与校验 | 钉死 messages 四种角色 + 配对铁律 | `build_messages` / `validate_messages` |
| 3 | 工具调用管线 | 校验→防重复→授权→执行→clip | `build_tools` / `to_api_tools` / `run_tool` |
| 5 | 记忆持久化 | session 落盘 + 崩溃恢复 + 蒸馏摘要 | `SessionStore` / `record` / `note_tool` / `remember` |
| 4 | 上下文压缩 | messages 膨胀后压缩（保配对） | `_round_boundaries` / `compress_messages` |
| 6 | 子代理与整合 | 有界子代理 + 主循环接线 | `MiniAgent.ask()` / `tool_delegate` / `from_session` |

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

## 数据契约与关键设计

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

## 设计说明与使用注意

本项目以**学习清晰度为优先**，在可读性与工程化之间做了取舍，使用前请知悉：

1. **字符数近似预算**——`compress_messages` 用字符数估算上下文大小，中英混合/代码密集时会偏离真实 token 数；如需精确控制可替换 `_message_len` 为 token 计量。
2. **压缩摘要默认截断**——`compress_messages` 的 `summarize` 参数默认是文本截断；想用语义摘要时，把该参数替换为真实 LLM 调用即可（接口已预留）。
3. **`approval_policy="auto"` 自动放行危险操作**——`write_file` / `run_shell` 会直接执行；生产使用建议加人工确认或限定工作区。
4. **单文件结构**——六模块都在 `my_mini_agent.py`，便于对照阅读，未拆包。
5. **`run_shell` 使用 `shell=True`**——不对命令注入设防，仅应在可信工作区内运行。

---

## 致谢

- [mini-coding-agent](https://github.com/rasbt/mini-coding-agent) —— 本项目的学习原型，简洁到适合逐模块精读。
- DeepSeek —— 提供低成本高质量的 API 后端。

# my_mini_agent

一个正在学习中的迷你编码 Agent，基于 **DeepSeek API + function calling** 重新实现。
本项目是 [mini-coding-agent](https://github.com/) 的学习重写版——不是抄源码，而是按模块隔离、逐个吃透数据格式与流转后，自己动手写出来的实现。

> 这份 README 同时是给未来自己的学习记录，也是给同样在学 Agent 开发的同学的一份参考。等项目成型后会正式开源，希望能帮到更多人。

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

## 六大模块路线图

按依赖关系排序，当前进度标注如下：

| 顺序 | 模块 | 解决什么 | 数据契约核心 | 状态 |
|------|------|----------|--------------|------|
| 1 | 工作环境提取 (`WorkspaceContext`) | 启动期采集 git/文档快照 | `{cwd, repo_root, branch, default_branch, status, recent_commits, project_docs}` | ✅ 完成 |
| 2 | 消息格式与提示词构造 | 钉死 DeepSeek messages 四种角色 | `system / user / assistant(tool_calls) / tool(tool_call_id)` | 🔧 骨架完成 |
| 3 | 工具调用管线 | 校验→防重复→授权→执行→clip | 工具注册表 + `tools=` API 格式 + `run_tool` | ⏳ 待开始 |
| 5 | 记忆持久化 | session 落盘 + 崩溃恢复 + 蒸馏摘要 | `session{messages[], memory{task,files,notes}}` | ⏳ 待开始 |
| 4 | 上下文压缩 | messages 数组膨胀后压缩（保配对） | `compress_messages(messages, max_tokens)` | ⏳ 待开始 |
| 6 | 子代理 | 有界、权限收窄、独立的助手 | 递归构造 + `depth` 防递归 + 独立 session | ⏳ 待开始 |

> 注：模块 5 排在模块 4 之前实现，因为压缩的对象是已持久化的历史——先有持久化再压缩更顺。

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

关键设计：
- `_run_git(args, fallback)` —— 每个 git 调用都带兜底，非 git 目录不崩。
- `docs` 用 `relative_to(repo_root)` 做去重 key，repo_root 和 cwd 两处扫文档不重复。
- `clip(text, limit)` —— 全局截断工具，用于控制每个字段的大小。

### 模块 2：消息格式（DeepSeek function calling）

function calling 下，"提示词"不再是"一坨文本"，而是 `messages` 数组。四种角色：

```
system:    {"role":"system",    "content":"<身份+规则+workspace快照>"}
user:      {"role":"user",      "content":"<用户本次输入>"}
assistant: {"role":"assistant", "content":"<文本或null>",
            "tool_calls":[{"id":"call_xxx","type":"function",
                           "function":{"name":"read_file","arguments":"{\"path\":\"x\"}"}}]}
tool:      {"role":"tool",      "tool_call_id":"call_xxx", "content":"<结果或error>"}
```

**铁律**：每个 `role:tool` 消息的 `tool_call_id` **必须**对应前面某个 `assistant.tool_calls` 里的 `id`，配对断了 API 直接报错。这条规则在模块 4 压缩 messages 时是核心约束——不能切散配对。

关键设计：
- system prompt **不带工具定义**——工具定义走 API 的 `tools=` 参数。
- system prompt **不带格式规则**——`<tool>`/`<final>` 那套是文本协议的产物，function calling 下 API 自己管格式。
- `build_messages(workspace, user_message)` 返回 `[system, user]`，后续在 MiniAgent 里拼上历史。

---

## 项目结构

```
my_mini_agent/
├── my_mini_agent.py        # 主实现（单文件，仿 mini-coding 风格）
├── test/
│   └── test_workspace.py   # 模块 1 验证脚本
├── .env                    # DEEPSEEK_API_KEY=...（不入库）
├── .gitignore
└── README.md               # 本文件
```

## 运行

```bash
# 环境（示例，按你自己实际情况）
conda activate langgraph

# 跑模块 1 验证
python test/test_workspace.py
```

## 依赖

- Python 3.13+
- `openai`（DeepSeek API 兼容 OpenAI SDK 调用方式）
- `rich`（测试输出美化，可选）

---

## 学习日志

### Day 1
- 完成模块 1（`WorkspaceContext`），跑通 git/非 git 两类目录。
- 复盘修了两个 bug：① `subprocess.run` 误传非法 `cmd=` 参数导致所有 git 调用静默失败（最危险：不报错但数据全假）；② `clip()` 误用模块常量判断而非形参 `limit`，导致文档/状态实际生效上限是 4000 而非传入的 1200/1500。
- 收获：git 采集的"兜底"不仅是命令失败要兜底，**自己写错了也要能被测试发现**——所以测试不能只看"跑没跑通"，要看"数据是不是真的采到了"。

### Day 2
- 确认后端走 **DeepSeek API + function calling**（而非文本协议）。这条路线省掉 parse/retry 整层，但把模块 2 的心智模型从"一坨 prompt 文本"换成"messages 数组"。
- 完成模块 2 骨架：`build_prefix_prompt`（删掉格式规则/示例段）+ `build_messages`（返回数组）+ 四种角色数据格式注释。
- 收获：function calling 下"提示词工程"的重点从"教模型格式"变成"定义好工具的 JSON Schema + 写清楚行为规则"。工具定义不进 system prompt，走 API 的 `tools=` 参数。

---

## 后续计划

- [ ] 模块 3：工具注册表 + `to_api_tools` + `run_tool` 管线 + `to_tool_message`
- [ ] 模块 5：`SessionStore` + `record` + `note_tool` + `from_session`
- [ ] 模块 4：`compress_messages`（保 tool 配对平衡的切点）
- [ ] 模块 6：`tool_delegate`（递归构造 + 权限收窄 + depth 防递归）
- [ ] 整合：把模块级函数改成 `MiniAgent` 方法，接线跑通端到端
- [ ] 接入真实 DeepSeek API 跑一个完整任务
- [ ] 补全 pytest 测试套件
- [ ] 正式开源（补 LICENSE、完善文档、加示例）

---

## 致谢

- [mini-coding-agent](https://github.com/) —— 本项目的学习原型，简洁到适合逐模块精读。
- DeepSeek —— 提供低成本高质量的 API 后端。


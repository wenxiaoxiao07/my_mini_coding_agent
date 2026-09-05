import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

DOC_NAMES = ("AGENTS.md", "README.md", "pyproject.toml", "package.json")
HELP_TEXT = "/help, /memory, /session, /reset, /exit"
HELP_DETAILS = "\n".join(
    [
        "Commands:",
        "/help    Show this help message.",
        "/memory  Show the agent's distilled working memory.",
        "/session Show the path to the saved session file.",
        "/reset   Clear the current session history and memory.",
        "/exit    Exit the agent.",
    ]
)
MAX_TOOL_OUTPUT = 4000
MAX_HISTORY = 12000
IGNORED_PATH_NAMES = {".git", ".mini-coding-agent", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "venv"}

def now():
    return datetime.now(timezone.utc).isoformat()

def load_env_file(env_path: Path) -> None:
    """把 .env 文件读进 os.environ（setdefault：不覆盖已存在的环境变量）。
    健壮性：容忍值两侧空白、单引号/双引号包裹、UTF-8 BOM（Windows 记事本/Set-Content 会写）。
    典型坑：DEEPSEEK_API_KEY='sk-xxx' 带引号会被原样传给 API → 401；
    BOM 会让首行 key 名变成 '\\ufeffDEEPSEEK_API_KEY' 而匹配不上 → key 读不到。
    这里统一剥引号 + 剥 BOM 再写入，避免这类手滑。"""
    import os
    if not env_path.exists():
        return
    text = env_path.read_text(encoding="utf-8-sig")   # utf-8-sig 自动剥 BOM
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        # 剥掉成对的引号（'xxx' 或 "xxx"）
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)

# support helper for component 4
def clip(text, limit=MAX_TOOL_OUTPUT):
    text = str(text)
    if len(text) < limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text)-limit} chars]"

def middle(text,limit):
    text = str(text).replace("\n",'')
    if len(text) < limit:
        return text
    if limit < 3:
        return text[:limit]
    left = (limit - 3) // 2
    right = limit - 3 - left
    return text[:left] + "..." + text[-right:]

##############################
#### 1) Live Repo Context ####
##############################
class WorkspaceContext:
    def __init__(self, cwd, repo_root, branch, default_branch, status, recent_commits, project_docs):
        self.cwd = cwd
        self.repo_root = repo_root
        self.branch = branch
        self.default_branch = default_branch
        self.status = status
        self.recent_commits = recent_commits
        self.project_docs = project_docs

    @classmethod
    def build(cls,cwd):
        cwd = Path(cwd).resolve()

        def _run_git(args, fallback: str = "") -> str:
            try:
                result = subprocess.run(
                    ['git',*args],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",          # 中文文件名/提交信息在 GBK 下会崩
                    errors="replace",
                    check=True,
                    timeout=5
                )   # type:ignore
                return result.stdout.strip() or fallback
            except Exception:
                return fallback
        repo_root = Path(_run_git(["rev-parse", "--show-toplevel"], str(cwd))).resolve()
        docs = {}
        for base in (repo_root,cwd):
            for name in DOC_NAMES:
                path = base / name
                if not path.exists():
                    continue
                key = str(path.relative_to(repo_root))
                if key in docs:
                    continue
                docs[key] = clip(path.read_text(encoding="utf-8", errors="replace"), 1200)
        return cls(
            cwd=str(cwd),
            repo_root=str(repo_root),
            branch=_run_git(["branch", "--show-current"], "-") or "-",
            default_branch=(_run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], "origin/main") or "origin/main").removeprefix("origin/"),
            status=clip(_run_git(["status", "--short"], "clean") or "clean", 1500),
            recent_commits=[line for line in _run_git(["log", "--oneline", "-5"]).splitlines() if line],
            project_docs=docs,
        )

    def text(self):
        commits = "\n".join(f"- {line}" for line in self.recent_commits) or "- none"
        docs = "\n".join(f"- {path}\n{snippet}" for path, snippet in self.project_docs.items()) or "- none"
        return "\n".join([
            "Workspace:",
            f"- cwd: {self.cwd}",
            f"- repo_root: {self.repo_root}",
            f"- branch: {self.branch}",
            f"- default_branch: {self.default_branch}",
            "- status:",
            self.status,
            "- recent_commits:",
            commits,
            "- project_docs:",
            docs,
        ])

############################################
#### 2) Prompt Shape And Cache Reuse #######
############################################
def build_prefix_prompt(workspace) -> str:
    """静态前缀：身份 + 行为规则 + 工作区快照。
    注意(function calling)：工具定义走 API 的 tools= 参数，不进这里；
    也不需要 <tool>/<final> 格式规则和示例——API 自己管格式。"""
    # 1、系统身份
    system_prompt = "You are Mini-Coding-Agent, a small coding agent running through the DeepSeek API."

    # 2、行为规则（只留行为约束，删掉所有格式规则）
    rules = "\n".join([
        "- Use tools instead of guessing about the workspace.",
        "- Never invent tool results.",
        "- Keep answers concise and concrete.",
        "- If you can answer the user's question directly from what you already know, answer it — do not call tools unnecessarily.",
        "- If the user asks you to create or update a specific file and the path is clear, use write_file or patch_file instead of repeatedly listing files.",
        "- Before writing tests for existing code, read the implementation first.",
        "- When writing tests, match the current implementation unless the user explicitly asked you to change the code.",
        "- New files should be complete and runnable, including obvious imports.",
        "- Do not repeat the same tool call with the same arguments if it did not help.",
        "- Required tool arguments must not be empty.",
    ])

    # 3、工作区快照（来自模块1）
    return "\n\n".join([
        system_prompt,
        "Rules:\n" + rules,
        workspace.text(),
    ])
# ---- function calling 下的消息构造 ----
# 和 mini-coding 的根本区别：不再拼一坨文本 prompt，而是构造 messages 数组。
#
# 四种角色（模块2核心数据格式，务必钉死）：
#   system:    {"role":"system",    "content":<build_prefix_prompt 的输出>}
#   user:      {"role":"user",      "content":<用户本次输入>}
#   assistant: {"role":"assistant", "content":<文本或None>,
#               "tool_calls":[{"id":"call_xxx","type":"function",
#                              "function":{"name":..,"arguments":"<json str>"}}]}
#   tool:      {"role":"tool",      "tool_call_id":"call_xxx", "content":<结果或error>}
#
# 铁律：每个 role:tool 的 tool_call_id 必须对应前面某条 assistant.tool_calls 里的 id。
#       配对断了 API 直接报错。模块4 压缩 messages 时绝不能切散这种配对。
def build_messages(workspace, user_message) -> list:
    """构造本次请求的初始 messages 数组。
    注意：history(过去轮的 messages) 由模块4 压缩、memory(蒸馏摘要) 由模块5 持久化，
    这里先返回最小可用的 [system, user]，后续在 MiniAgent 里拼上历史。"""
    return [
        {"role": "system", "content": build_prefix_prompt(workspace)},
        {"role": "user", "content": user_message},
    ]

def validate_messages(messages) -> list[str]:
    """检查 messages 数组的配对完整性，返回违规列表（空列表 = 通过）。
    这是模块4 压缩前的保险栓——压缩绝不能切散 tool 配对，靠它事后检查。
    规则：
    1) 每个 role:tool 的 tool_call_id 必须对应前面某条 assistant.tool_calls 里的 id
    2) 每个 assistant.tool_calls 的 id 必须在它后面有 tool 消息回填（不能有孤儿 tool_call）
    3) 同一个 call_id 只能回填一次
    """
    errors = []
    seen_call_ids = set()      # 出现过（被 assistant 声明）的 tool_call id
    answered_call_ids = set()  # 已被 tool 消息回填的 id
    for index, message in enumerate(messages):
        role = message.get("role")
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                call_id = call.get("id")
                if call_id:
                    seen_call_ids.add(call_id)
        elif role == "tool":
            call_id = message.get("tool_call_id")
            if not call_id:
                errors.append(f"[{index}] tool message missing tool_call_id")
                continue
            if call_id not in seen_call_ids:
                errors.append(f"[{index}] tool_call_id '{call_id}' does not match any earlier assistant tool_call")
            elif call_id in answered_call_ids:
                errors.append(f"[{index}] tool_call_id '{call_id}' answered twice")
            else:
                answered_call_ids.add(call_id)
    # 2) 孤儿 tool_call：声明了但到数组末尾都没被回填
    for call_id in sorted(seen_call_ids - answered_call_ids):
        errors.append(f"assistant tool_call '{call_id}' has no matching tool response")
    return errors

def memory_text(session: dict) -> str:
    """把 session 的 memory 蒸馏摘要渲染成文本，注入 system 消息。
    输入: session["memory"] = {task, files[], notes[]}
    输出: 一段结构化文本（task=会话核心任务，files=碰过的文件，notes=最近工具结果摘要）
    这是模块5"蒸馏"动作的消费端——蒸馏了就要给模型看，否则白蒸馏。"""
    memory = session.get("memory", {})
    lines = ["## Working Memory"]
    task = memory.get("task", "")
    if task:
        lines.append(f"- task: {task}")
    files = memory.get("files", [])
    if files:
        lines.append(f"- files: {', '.join(files)}")
    notes = memory.get("notes", [])
    for note in notes:
        lines.append(f"- note: {note}")
    return "\n".join(lines)



############################################
#### 3) Tool Calling Pipeline ##############
############################################
def build_tools(root:Path) -> dict:
    """为某个工作区构建工具注册表。工具函数闭包捕获 root，路径安全由它保证。"""

    def _list_files(args):
        path = root / args.get('path','.')
        if not path.is_dir():
            raise ValueError("path is not a directory")
        entries = [
            item for item in sorted(path.iterdir(), key=lambda item: (item.is_file(), item.name.lower()))
            if item.name not in IGNORED_PATH_NAMES
        ]
        lines = []
        for entry in entries[:200]:
            kind = "[D]" if entry.is_dir() else "[F]"
            lines.append(f"{kind} {entry.relative_to(root)}")
        return "\n".join(lines) or "(empty)"
    
    def _read_file(args):
        path = root / args['path']
        if not path.is_file():
            raise ValueError("path is not a file")
        start = int(args.get("start", 1))
        end = int(args.get("end", 200))
        if start < 1 or end < start:
            raise ValueError("invalid line range")
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        body = "\n".join(f"{number:>4}: {line}" for number, line in enumerate(lines[start - 1:end], start=start))
        return f"# {path.relative_to(root)}\n{body}"

    def _write_file(args):
        path = root / args['path']
        content = str(args['content'])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return f"wrote {path.relative_to(root)} ({len(content)} chars)"

    def _patch_file(args):
        path = root / args['path']
        if not path.is_file():
            raise ValueError("path is not a file")
        old_text = str(args.get("old_text", ""))
        if not old_text:
            raise ValueError("old_text must not be empty")
        if "new_text" not in args:
            raise ValueError("missing new_text")
        text = path.read_text(encoding="utf-8")
        count = text.count(old_text)
        if count != 1:
            raise ValueError(f"old_text must occur exactly once, found {count}")
        path.write_text(text.replace(old_text, str(args["new_text"]), 1), encoding="utf-8")
        return f"patched {path.relative_to(root)}"

    def _run_shell(args):
        command = str(args.get("command", "")).strip()
        if not command:
            raise ValueError("command must not be empty")
        timeout = int(args.get("timeout", 20))
        if timeout < 1 or timeout > 120:
            raise ValueError("timeout must be in [1, 120]")
        result = subprocess.run(
            command,
            cwd=root,
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",          # Windows 默认 GBK，输出含中文/二进制会崩；强制 UTF-8
            errors="replace",          # 解码失败用替换符兜底，不抛异常
            timeout=timeout,
        )
        return "\n".join(
            [
                f"exit_code: {result.returncode}",
                "stdout:",
                result.stdout.strip() or "(empty)",
                "stderr:",
                result.stderr.strip() or "(empty)",
            ]
        )
    return {
        "list_files": {
            "description": "List files in the workspace.",
            "parameters": {"path": "str='.'"},
            "risky": False, 
            "run": _list_files},
        "read_file":  {
            "description": "Read a UTF-8 file by line range.",
            "parameters": {"path": "str", "start": "int=1", "end": "int=200"},
            "risky": False, 
            "run": _read_file},
        "write_file": {
            "description": "Write a text file.",
            "parameters": {"path": "str", "content": "str"},
            "risky": True,  
            "run": _write_file},
        "patch_file": {
            "description": "Replace one exact text block in a file.",
            "parameters": {"path": "str", "old_text": "str", "new_text": "str"},
            "risky": True,  
            "run": _patch_file},
        "run_shell":  {
            "description": "Run a shell command in the repo root.", 
            "parameters": {"command": "str", "timeout": "int=20"},
            "risky": True,  
            "run": _run_shell},
    }

def _human_to_json_schema(params: dict) -> dict:
    """人话签名 → JSON Schema（API tools= 参数用）。
    签名格式: {"path": "str='.'"}  →  "str" 或 "int"，'=' 后是默认值（可选参数）。"""
    properties = {}
    required = []
    for key, sig in params.items():
        sig = str(sig)
        if "=" in sig:
            ptype, default = sig.split("=", 1)
            ptype = ptype.strip()
            default = default.strip().strip("'\"")
        else:
            ptype = sig.strip()
            required.append(key)
            default = None
        properties[key] = {
            "type": "string" if ptype == "str" else "integer",
            "description": key,
            **({"default": default} if default is not None else {}),
        }
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }

def to_api_tools(registry) -> list:
    """注册表 → API tools= 参数。[{"type":"function","function":{...}}]"""

    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": spec["description"],
                "parameters": _human_to_json_schema(spec["parameters"]),
            }
        }
        for name, spec in registry.items()
    ]

def _safe_path(root, value) -> Path:
    """把 path 参数解析成 root 内的绝对路径；越界抛 ValueError（路径穿越防护）。"""
    p = Path(str(value)).expanduser()
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"path outside workspace: {value}")
    return p

def validate_tool(name, args, spec, root) -> str | None:
    """契约检查：返回错误信息字符串，或 None（通过）。由 spec 驱动，不按工具名硬编码。
    1) 必填字段检查（人话签名里没有 '=' 的是必填）
    2) path 参数路径穿越防护（必须在 root 内）"""
    args = args or {}
    # 1. 必填字段：签名 "str"（无 '='）→ 必填；"str='.'"（有 '='）→ 可选
    for key, sig in spec["parameters"].items():
        if "=" not in str(sig) and key not in args:
            return f"missing required argument '{key}' for {name}"
    # 2. 路径安全：所有名为 path 的参数都要检查
    if root is not None and "path" in args:
        try:
            _safe_path(root, args["path"])
        except ValueError as exc:
            return str(exc)
    return None

def to_tool_message(call_id, result) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": result}

def run_tool(name, args, registry, root=None, recent_calls=None, approve=None) -> str:
    """工具管线：unknown? → validate → repeated? → approve → run → clip → str
    错误以字符串返回，不抛异常——错误是反馈，模型下一轮能看到并纠正。"""
    args = args or {}
    # 1、工具存在？
    if name not in registry:
        return f"error: unknown tool '{name}'. Available: {', '.join(sorted(registry))}"
    spec = registry[name]

    # 2、参数契约（必填 + 路径安全）
    validation = validate_tool(name, args, spec, root)
    if validation:
        return f"error: {validation}"

    # 3、防重复
    if recent_calls and (name, args) in recent_calls:
        return f"error: repeated call to {name} with identical arguments was already made. Choose a different action."

    # 4、授权（risky 工具走 approve；approve=None 表示隔离阶段不设闸）
    if approve is not None and not approve(name, args):
        return f"error: approval denied for {name}"

    # 5、执行 + 6、clip
    try:
        return clip(spec["run"](args))
    except Exception as exc:
        return f"error: tool {name} failed: {type(exc).__name__}: {exc}"

############################################
#### 5) Memory Persistence #################
############################################
# 数据契约（本模块核心，务必钉死）：
#   session = {
#     "id": str,                    # uuid 短串
#     "created_at": str,            # now() ISO 时间
#     "workspace_root": str,        # 工作区根
#     "messages": [                 # DeepSeek 格式消息数组（模块2/3的产物）
#       {"role": ...}, ...
#     ],
#     "memory": {                   # 从 messages 蒸馏的轻量摘要
#       "task": str,                # 首个 user 消息（只设一次）
#       "files": [str],             # 读写过的文件路径（不含 list 的目录坐标），保留最近 8 个
#       "notes": [str],             # 工具结果一句话摘要，保留最近 5 条
#     },
#     "meta": {                     # 安全关键状态持久化位（resume 时读回，防越权）
#       "depth": int,               # 委派深度——from_session 恢复后保持原深度，不重置为顶层
#     },
#   }

class SessionStore:
    """持久化层：一个目录，一个 session 一个 JSON 文件，全量覆盖写，按 mtime 找最新。
    简单到极致：不需要数据库，不需要增量。"""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, session: dict) -> None:
        """把传入的 session 全量覆盖写进 <root>/<id>.json。
        关键：不要在这里新建 session！你收到的 session 就是要存的 session。"""
        path = self.root / f"{session['id']}.json"
        with open(path, "w", encoding="utf-8") as f:   # "w"=覆盖写；ensure_ascii=False 保中文
            json.dump(session, f, ensure_ascii=False, indent=2)

    def load(self, session_id: str) -> dict:
        """按 id 读回 session dict。
        不需要 try/except：文件不存在时 open() 自己会抛 FileNotFoundError，直接让它冒泡。"""
        path = self.root / f"{session_id}.json"
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def list_sessions(self) -> list:
        """按 mtime 倒序列出所有 session id（去掉 .json 后缀）。
        p.stem 就是文件名去后缀；mtime 排序用每个文件的 stat().st_mtime。"""
        return sorted(
            (p.stem for p in self.root.glob("*.json")),
            key=lambda sid: (self.root / f"{sid}.json").stat().st_mtime,
            reverse=True,
        )

    def latest(self) -> dict | None:
        """mtime 最新的 session；目录为空返回 None。复用 list_sessions 取第一个。"""
        sessions = self.list_sessions()
        if not sessions:
            return None
        return self.load(sessions[0])


def new_session(workspace_root: str) -> dict:
    """新建 session 结构。id 用 uuid4 的 hex 前 12 位，created_at 用 now()。
    这是唯一的"造新会话"的地方；save 永远不干这事。
    meta: 安全关键状态的持久化位（如 delegation depth）——resume 时从中读回，
    避免"恢复的父/子 agent 以为自己是顶层"的越权（DSH 的 delegationDepth 做法）。"""
    return {
        "id": uuid.uuid4().hex[:12],
        "created_at": now(),
        "workspace_root": workspace_root,
        "messages": [],
        "memory": {"task": "", "files": [], "notes": []},
        "meta": {"depth": 0},
    }


def record(session: dict, store: SessionStore, message: dict) -> None:
    """每次 append 消息后立即 save——崩溃可恢复的关键。
    两步：消息进内存 → 立刻全量落盘。别攒批，别延迟。"""
    session["messages"].append(message)
    store.save(session)


def remember(bucket: list, item: str, max_len: int) -> None:
    """LRU 记忆：已在列表则先移除（去重），追加到末尾，超长从头部截断。
    bucket=['a','b']，remember(bucket,'a',8) → ['b','a']（a 移到最新）。"""
    if item in bucket:
        bucket.remove(item)          # 1) 去重：旧的先拿走
    bucket.append(item)              # 2) 追加到末尾 = 最新
    if len(bucket) > max_len:
        del bucket[: len(bucket) - max_len]   # 3) 超长从头部删（最旧的下岗）


def note_tool(session: dict, name: str, args: dict, result: str) -> None:
    """从工具调用提炼两条记忆（memory 只存摘要，原文留在 messages 里）：
    1) files：本会话真正"读写过"的文件——只记 read_file/write_file/patch_file 的 path。
       不记 list_files：它只是浏览目录，参数 path 是 '.' 之类的坐标，不是文件；
       目录内容已经通过 result → messages/notes 给模型看过了，不必占用 files 槽位。
       files 的语义是"我改过/读过哪些文件"（模型可能接着动它们），
       而不是"项目里有哪些文件"（数据/配置文件模型多半不需要接触，不记）。
       remember(..., max_len=8)
    2) notes：结果一句话摘要 clip(result, 220)，remember(..., max_len=5)
    调用方(MiniAgent)在 run_tool 返回后调用。"""
    if name in ("read_file", "write_file", "patch_file"):
        path = str(args.get("path", ""))
        if path:
            remember(session["memory"]["files"], path, 8)
    remember(session["memory"]["notes"], clip(result, 220), 5)

############################################
#### 4) Context Compression ################
############################################
# 数据流总览（本模块核心）：
#
#   完整 messages（来自 session["messages"]，可能几十轮，会膨胀）
#        │
#        ▼
#   _round_boundaries(messages) ──► 找到所有"轮结束"的安全切点索引
#        │   切点 = 一条 assistant 且没有 tool_calls 的消息
#        │   （此时它之前的所有 tool 配对必然已完成 → 在这里切不会断配对）
#        ▼
#   compress_messages(messages, recent_rounds, max_chars, summarize)
#        │   ① 定保留起点：最近 recent_rounds 轮的起点
#        │   ② 起点之前 = "旧轮区"（切块 → 逐块摘要）
#        │   ③ 起点之后 = "新轮区"（原文完整保留）
#        │   ④ 摘要拼成一条 user 消息放最前 + 新轮原文 → 输出
#        ▼
#   压缩后的 messages（[摘要user, ...新轮原文]）→ 直接发给 API
#        │
#        ▼
#   validate_messages(压缩结果) ──► 保险栓：压缩绝不能切散 tool 配对

def _round_boundaries(messages) -> list[int]:
    """返回所有安全切点索引：messages[i] 是 assistant 且没有 tool_calls。
    为什么这是安全切点：assistant 不带 tool_calls 说明这一轮的工具调用
    已经全部回填完毕（没有悬挂配对），从这里切不会违反配对铁律。"""
    return [
        i for i, m in enumerate(messages)
        if m.get("role") == "assistant" and not m.get("tool_calls")
    ]

def _message_len(messages) -> int:
    """估算 messages 数组的字符总量（用于预算判断，token 近似）。"""
    return sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)

def _default_summarize(block: list) -> str:
    """降级摘要：没有真实 LLM 时的兜底——把整块内容 clip 成一段。
    整合阶段会换成真实 DeepSeek 调用（注入 summarize 参数）。"""
    return f"[summary] {clip(json.dumps(block, ensure_ascii=False), 800)}"

def compress_messages(
    messages: list,
    recent_rounds: int = 3,
    max_chars: int = MAX_HISTORY,
    summarize=None,
) -> list:
    """压缩 messages：旧轮 → 摘要，最近 N 轮原文保留。
    输入: 完整 messages（list[dict]，DeepSeek 格式）
    输出: 压缩后的 messages（list[dict]），validate_messages 必须通过
    summarize: callable(list[dict]) -> str，把一块旧轮消息变成摘要文本；
              None 时用 _default_summarize 降级。"""

    # 1、预算判断：没超预算就不动（压缩有 LLM 成本，能省则省）
    if _message_len(messages) <= max_chars:
        return messages

    # 2、找轮边界
    boundaries = _round_boundaries(messages)
    if not boundaries:
        return messages  # 连一个完整轮都没有，无从压缩

    # 3、定保留起点：★ 之前留给你填的关键行，现已修正 ★
    #    目标：保留最近 recent_rounds 轮**完整**原文。
    #    关键洞察：boundaries[-recent_rounds] 是倒数第 N 轮的"结束"位置，
    #    从那里切只保住 N-1 轮完整 + 1 个回答。要保住 N 轮完整，
    #    必须从倒数第 N 轮的"开始"切 = 它前一轮的结束位置 + 1
    #    （前一轮结束的 assistant 之后，正是新一轮的 user，天然轮起点）。
    #    轮数不够 recent_rounds 时，干脆全部保留（keep_start=0，压缩退化为无操作）。
    if len(boundaries) > recent_rounds:
        keep_start = boundaries[-recent_rounds - 1] + 1
    else:
        keep_start = 0
    kept = messages[keep_start:]
    old = messages[:keep_start]

    # 4、旧轮区切块：按轮边界把 old 切成若干"完整轮"块
    old_boundaries = [b for b in boundaries if b < keep_start]
    blocks = []
    for start, end in zip([0] + old_boundaries, old_boundaries + [keep_start]):
        block = old[start:end]
        if block:
            blocks.append(block)

    # 5、逐块摘要（真实场景这里是 LLM 调用；隔离阶段用降级版）
    summarizer = summarize or _default_summarize
    summaries = [summarizer(block) for block in blocks]

    # 6、摘要合成一条 user 消息，放最前（不带 tool_calls，不会破坏配对）
    summary_text = "\n\n".join(f"- {s}" for s in summaries)
    result = [
        {"role": "user", "content": f"[previous conversation summary]\n{summary_text}"},
    ] + kept

    # 7、保险栓：压缩后配对必须完整，断了直接报错（绝不给 API 发坏消息）
    errors = validate_messages(result)
    if errors:
        raise RuntimeError(f"compress_messages broke tool pairing: {errors}")
    return result

class FakeModelClient:
    """模拟 DeepSeek API（隔离测试用，不真联网）。
    输入: outputs 队列，每个元素是一个 dict = 一次 complete() 的返回。
    返回: {content: 文本} 或 {content: None, tool_calls: [...]}，与 OpenAI/DeepSeek 兼容。"""

    def __init__(self, outputs):
        self.outputs = list(outputs)

    def complete(self, messages, tools=None, on_delta=None):
        """签名与真实 client 一致（messages + tools + on_delta）。
        fake 无流式：on_delta 忽略（隔离测试不依赖逐字输出）。
        真实 API 由 OpenAI SDK 调用；这里直接从队列弹出预排的响应。"""
        if not self.outputs:
            raise RuntimeError("fake model ran out of outputs")
        return self.outputs.pop(0)


class DeepSeekModelClient:
    """真实 DeepSeek API 客户端（function calling）。
    complete(messages, tools) 返回与 FakeModelClient 同构的 dict：
      {content: str|None}
      {content: None, tool_calls: [{id, type, function:{name, arguments}}]}
    MiniAgent.ask() 因此零改动即可从 Fake 切到真实 API。
    注意：openai 在 __init__ 里延迟导入——隔离测试环境没装 openai 也能 import 本模块。"""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "deepseek-chat",
        base_url: str = "https://api.deepseek.com",
        max_new_tokens: int = 2048,
    ):
        import os

        from openai import OpenAI  # 延迟导入：只有真接 API 才需要 openai

        self.api_key = api_key or os.environ.get("DEEPSEEK_API_KEY")
        if not self.api_key:
            raise ValueError(
                "DEEPSEEK_API_KEY 未设置：传入 api_key 参数，或设置环境变量 / .env 文件"
            )
        self.model = model
        self.max_new_tokens = max_new_tokens
        self._client = OpenAI(api_key=self.api_key, base_url=base_url)

    def complete(self, messages, tools=None, on_delta=None) -> dict | None:
        """调 DeepSeek chat.completions，把 SDK 响应转成同构 dict。
        API 失败返回 None（ask() 会兜底为 error 消息），不抛异常打断主循环。
        on_delta: 可选回调 on_delta(text片段)——模型生成 content 时实时回调，
        用于流式输出；tool_calls 轮没有 content（无增量），正常累积返回。"""
        kwargs = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_new_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        try:
            if on_delta is not None:
                kwargs["stream"] = True
                response = self._client.chat.completions.create(**kwargs)
                return self._collect_stream(response, on_delta)
            response = self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            print(f"[DeepSeekModelClient] API 调用失败: {type(exc).__name__}: {exc}")
            return None
        msg = response.choices[0].message
        result = {"content": msg.content}
        if msg.tool_calls:
            result["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments,  # JSON 字符串，ask 里 json.loads
                    },
                }
                for call in msg.tool_calls
            ]
        return result

    def _collect_stream(self, stream, on_delta) -> dict | None:
        """把流式响应收集成同构 dict（与流式关闭时返回结构一致）。
        content：逐 chunk 累积，同时实时回调 on_delta（流式输出的关键）。
        tool_calls：DeepSeek 流式下 arguments 是分片到达的，必须累积拼装，
        且流式轮 content 为 None（工具轮没有要显示的文本）。"""
        content_parts = []
        tool_call_builders = {}   # index -> {"id","name","arguments"}

        def _flush_tool_calls():
            if not tool_call_builders:
                return []
            return [
                {
                    "id": builder["id"],
                    "type": "function",
                    "function": {"name": builder["name"], "arguments": builder["arguments"]},
                }
                for _, builder in sorted(tool_call_builders.items())
            ]

        try:
            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if getattr(delta, "content", None):
                    content_parts.append(delta.content)
                    on_delta(delta.content)
                for tc in getattr(delta, "tool_calls", None) or []:
                    idx = tc.index
                    builder = tool_call_builders.setdefault(
                        idx, {"id": "", "name": "", "arguments": ""}
                    )
                    if tc.id:
                        builder["id"] = tc.id
                    if tc.function and tc.function.name:
                        builder["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        builder["arguments"] += tc.function.arguments
        except Exception as exc:
            print(f"[DeepSeekModelClient] 流式读取失败: {type(exc).__name__}: {exc}")
            return None
        result = {"content": "".join(content_parts) or None}
        tool_calls = _flush_tool_calls()
        if tool_calls:
            result["tool_calls"] = tool_calls
        return result


class MiniAgent:
    """function calling 版迷你编码 agent（综合模块1-5）"""

    def __init__(
        self,
        model_client,
        workspace,
        session_store=None,
        approval_policy="auto",      # auto=自动放行 / never=全拒
        read_only=False,             # True=子代理只读
        max_steps=6,                 # 有效工具步数上限
        max_attempts=18,             # 总调用上限（含 retry，防摆烂）
        max_new_tokens=512,
        depth=0,                     # 当前委派深度（内存态，模块6优化点：应持久化）
        max_depth=1,                 # 允许的最大委派深度
    ):
        self.model_client = model_client
        self.workspace = workspace
        self.root = Path(workspace.repo_root)
        self.session_store = session_store
        self.approval_policy = approval_policy
        self.read_only = read_only
        self.max_steps = max_steps
        self.max_attempts = max_attempts
        self.max_new_tokens = max_new_tokens
        self.depth = depth
        self.max_depth = max_depth

        # 新建独立 session（模块5）——每个 agent 实例（含子代理）都有自己的一份
        self.session = new_session(str(self.root))
        # 把 depth 持久化进 session meta——resume 时读回，权限边界不随进程重启丢失
        self.session["meta"]["depth"] = depth
        # 工具注册表（模块3）
        self.tools = build_tools(self.root)
        # delegate 工具：只在还有委派余量时注册（depth < max_depth）——
        # "让可用的可见、不可用的不可见"：子 agent 物理上看不到 delegate，无法派孙。
        # 这是防无限递归的第一道闸（运行时检查是第二道）。
        if self.depth < self.max_depth:
            self.tools["delegate"] = {
                "description": "Ask a bounded read-only child agent to investigate a subtask.",
                "parameters": {"task": "str", "max_steps": "int=3"},
                "risky": False,
                "run": self.tool_delegate,
            }
        self.recent_calls = []   # 模块3防重复：本次 ask 内已调过的 (name, args)

    # ---------- 授权（模块3管线的 approve 回调） ----------
    def approve(self, name, args) -> bool:
        """授权策略。read_only 子代理：一切写/跑命令操作被拒；其余按 policy。"""
        spec = self.tools.get(name)
        risky = spec.get("risky", True) if spec else True
        if not risky:
            return True                              # 读类工具永远放行
        if self.read_only:
            return False                             # 子代理只读：危险操作全拒
        if self.approval_policy == "never":
            return False
        return True                                  # auto：自动放行

    # ---------- 主循环（function calling 心脏） ----------
    def ask(self, user_message, on_delta=None, on_tool=None) -> str:
        """一轮用户请求的主循环。
        on_delta: 可选回调 on_delta(text片段)——模型生成最终答复文本时实时回调（流式输出）。
        on_tool:  可选回调 on_tool(name, args)——工具执行前回调（进度可见）。
        两者默认 None 时不回调，行为与无流式完全一致（隔离测试零改动）。
        数据流: record(user) → 循环{ complete → 有tool_calls则逐个run_tool+record → 无则返回 }"""
        if not self.session["memory"]["task"]:
            self.session["memory"]["task"] = clip(user_message, 300)
        record(self.session, self.session_store, {"role": "user", "content": user_message})

        tool_steps = 0
        attempts = 0
        while tool_steps < self.max_steps and attempts < self.max_attempts:
            attempts += 1
            # 拼 messages：system 前缀（含 memory 摘要）+ 本 session 全部历史（含配对）
            system_content = build_prefix_prompt(self.workspace)
            memory_summary = memory_text(self.session)
            if memory_summary:
                system_content += "\n\n" + memory_summary
            messages = [
                {"role": "system", "content": system_content},
            ] + self.session["messages"]

            response = self.model_client.complete(
                messages, to_api_tools(self.tools), on_delta=on_delta
            )
            if response is None:
                return "error: model returned empty response"

            if not response.get("tool_calls"):
                # ① 无工具调用 = 最终答复
                content = response.get("content") or ""
                record(self.session, self.session_store, {"role": "assistant", "content": content})
                return content

            # ② 有工具调用：先 record assistant 消息（带 tool_calls），再逐个执行
            record(self.session, self.session_store, {
                "role": "assistant",
                "content": response.get("content"),
                "tool_calls": response["tool_calls"],
            })
            for call in response["tool_calls"]:
                tool_steps += 1
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                if on_tool is not None:
                    on_tool(name, args)
                result = run_tool(name, args, self.tools, root=self.root,
                                  recent_calls=self.recent_calls, approve=self.approve)
                self.recent_calls.append((name, args))     # 防重复记录
                note_tool(self.session, name, args, result)  # 模块5蒸馏
                record(self.session, self.session_store,
                       to_tool_message(call["id"], result))  # 配对回填

        return f"error: max steps ({self.max_steps}) or attempts ({self.max_attempts}) reached"

    # ---------- 子代理（模块6核心） ----------
    def tool_delegate(self, args) -> str:
        """递归构造一个权限更小、有界的子 agent 去干子任务。
        有界性四道闸: ① depth 运行时检查  ② approval=never + read_only
                      ③ max_steps 更小   ④ 子因 depth 满注册不到 delegate，不能派孙"""
        if self.depth >= self.max_depth:
            raise ValueError("delegate depth exceeded")
        task = str(args.get("task", "")).strip()
        if not task:
            raise ValueError("task must not be empty")

        child = MiniAgent(
            model_client=self.model_client,       # 共享 model client（省连接）
            workspace=self.workspace,             # 共享工作区
            session_store=self.session_store,     # 共享存储
            approval_policy="never",              # ① 无权限
            read_only=True,                       # ① 双保险
            max_steps=int(args.get("max_steps", 3)),  # ③ 更小步数
            max_new_tokens=self.max_new_tokens,
            depth=self.depth + 1,                 # ④ 深度+1
            max_depth=self.max_depth,
        )
        # 独立 session 已被 __init__ 创建；给孩子一点父的上下文摘要
        child.session["memory"]["task"] = task
        child.session["memory"]["notes"] = [clip(str(self.session["messages"]), 300)]

        result = child.ask(task)      # 同步阻塞：父等孩子跑完
        return "delegate_result:\n" + result

    @classmethod
    def from_session(cls, model_client, workspace, session_store, session_id, **kwargs):
        """从存档恢复 agent（模块5持久化的意义）。
        depth 从 session meta 读回——恢复的若是曾经的子/孙 agent，仍保持原深度，
        不会因进程重启"重置为顶层"而重新获得 delegate 权限（防越权，DSH 做法）。"""
        loaded = session_store.load(session_id)
        # meta 里的 depth 是持久化的真相；kwargs 里若传了 depth 则被它覆盖
        kwargs["depth"] = loaded.get("meta", {}).get("depth", 0)
        agent = cls(model_client, workspace, session_store, **kwargs)
        agent.session = loaded
        return agent

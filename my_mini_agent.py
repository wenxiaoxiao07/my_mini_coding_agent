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

# 占位：模块5 实现。当前会话记忆的蒸馏摘要(task/files/notes)，
# 在 function calling 下作为 system 消息的一部分注入（而非单独文本段）。
def memory_text() -> str:
    return ""

# 占位：模块4 实现。function calling 下"历史"就是 messages 数组本身，
# 这里只在数组过长需要压缩时，把旧消息蒸馏成摘要文本塞回 system 段。
def history_text() -> str:
    return ""



class MiniAgent:
    def __init__(
        self,
        model_client,
        workspace,
        max_new_tokens=512,
        depth=0,
        max_depth=1,
    ):
        self.model_client = model_client
        self.workspace = workspace
        self.root = Path(workspace.repo_root)
        self.max_new_tokens = max_new_tokens
        self.depth = depth
        self.max_depth = max_depth

    

import json
import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

from pathlib import Path

from my_mini_agent import load_env_file
load_env_file(Path(project_root) / ".env")

from my_mini_agent import (WorkspaceContext, MiniAgent, DeepSeekModelClient, SessionStore)

def _on_tool(name, args):
    """工具执行前的进度提示（流式 UI 的一部分：让用户看到 agent 在干嘛）。"""
    args_str = json.dumps(args, ensure_ascii=False)
    if len(args_str) > 120:
        args_str = args_str[:120] + "..."
    print(f"\n  \u2699\ufe0f [{name}] {args_str}", flush=True)

def _on_delta(text):
    """模型生成文本的实时回调——逐字/逐段打印，流式输出的核心。"""
    print(text, end="", flush=True)

def main():
    cwd = input("工作目录（回车默认本仓库）: ").strip() or str(project_root)
    ws = WorkspaceContext.build(cwd)

    # 会话库放工作区外（避免 git status 噪声）；也可放 .mini-agent-sessions
    store_root = Path(project_root) / ".real_sessions"
    store = SessionStore(store_root)

    client = DeepSeekModelClient()   # key 从 .env / 环境变量读
    agent = MiniAgent(
        client,
        ws,
        session_store=store,
        approval_policy="auto",      # 真实测试：risky 工具（write/run_shell）自动放行
        max_steps=8,
        max_new_tokens=2048,
    )
    print(f"\n会话 id: {agent.session['id']}")
    print("输入问题（exit 退出）\n")

    while True:
        try:
            user_input = input("你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye")
            break
        if not user_input:
            continue
        if user_input in ("exit", "quit", "/exit"):
            print("bye")
            break
        print("\nagent > ", end="", flush=True)
        try:
            # 流式：工具进度用 on_tool，答复逐字用 on_delta
            answer = agent.ask(user_input, on_delta=_on_delta, on_tool=_on_tool)
        except Exception as exc:
            print(f"[运行错误] {type(exc).__name__}: {exc}")
            continue
        print()
        print()

if __name__ == "__main__":
    main()

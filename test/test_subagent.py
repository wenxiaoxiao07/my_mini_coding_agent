# 模块6验证：子代理 delegate（独立session + 只读 + depth防递归）
import os
import sys
import shutil

project_root = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, project_root)

from pathlib import Path
from my_mini_agent import (WorkspaceContext, MiniAgent, FakeModelClient,
                           SessionStore, build_tools, run_tool)

# 临时工作区建在项目内
ws_root = Path(project_root) / ".test_ws6"
shutil.rmtree(ws_root, ignore_errors=True)
ws_root.mkdir(parents=True)
(ws_root / "README.md").write_text("hi", encoding="utf-8")
ws = WorkspaceContext.build(str(ws_root))

store_root = Path(project_root) / ".test_sessions6"
shutil.rmtree(store_root, ignore_errors=True)
store = SessionStore(store_root)

print("== 1. 父 agent 委派子 agent ==")
# 共享 FakeModelClient：输出按 complete 的全局调用顺序排列：
#   父第1轮 → delegate工具调用;  子第1轮 → 子最终答复;  父第2轮 → 父最终答复
outputs = [
    {"content": None, "tool_calls": [{
        "id": "call_p1", "type": "function",
        "function": {"name": "delegate", "arguments": '{"task": "inspect README", "max_steps": 2}'},
    }]},
    {"content": "子agent调研结果"},      # 给子 agent
    {"content": "父agent拿到结果"},       # 给父第2轮
]
parent = MiniAgent(FakeModelClient(outputs), ws, session_store=store, approval_policy="auto")
print("   父agent回答:", parent.ask("用委派调研一下 README"))
print("   session文件数:", len(list(store_root.glob("*.json"))), "（期望 2 = 父+子）")

print("== 2. 子 agent 是只读的 ==")
child = MiniAgent(FakeModelClient([]), ws, session_store=store,
                  approval_policy="never", max_steps=3, depth=1, max_depth=1, read_only=True)
print("   子agent能写文件吗:", run_tool("write_file", {"path": "x.txt", "content": "y"},
                                     child.tools, root=child.root, approve=child.approve))
print("   子agent能读文件吗:", run_tool("read_file", {"path": "README.md", "start": 1, "end": 2},
                                     child.tools, root=child.root, approve=child.approve))

print("== 3. depth 满 → delegate 不可见（不能派孙）==")
print("   depth=1 子agent 能看到 delegate 吗:", "delegate" in child.tools)
print("   depth=0 父agent 能看到 delegate 吗:", "delegate" in parent.tools)

print("== 3.5 流式回调：带 on_tool/on_delta 的 ask ==")
outputs3 = [
    {"content": None, "tool_calls": [{
        "id": "call_x", "type": "function",
        "function": {"name": "read_file", "arguments": '{"path": "README.md"}'},
    }]},
    {"content": "流式答复测试"},
]
events = []
stream_agent = MiniAgent(FakeModelClient(outputs3), ws, session_store=store, approval_policy="auto")
answer = stream_agent.ask(
    "读一下 README",
    on_delta=lambda t: events.append(("delta", t)),
    on_tool=lambda n, a: events.append(("tool", n)),
)
print("   tool 事件:", [e for e in events if e[0] == "tool"])
print("   delta 事件数:", len([e for e in events if e[0] == "delta"]), "（fake 无流式→0 属预期）")
print("   回答:", answer)
assert any(e[0] == "tool" and e[1] == "read_file" for e in events), "应有工具进度回调"
assert answer == "流式答复测试", "ask 返回完整答复"

print("== 4. resume 恢复 ==")
agent2 = MiniAgent.from_session(FakeModelClient([]), ws, store, parent.session["id"], approval_policy="auto")
print("   恢复后 messages 数:", len(agent2.session["messages"]), "| task:", agent2.session["memory"]["task"])
print("   meta.depth:", agent2.session["meta"]["depth"])

shutil.rmtree(ws_root, ignore_errors=True)
shutil.rmtree(store_root, ignore_errors=True)

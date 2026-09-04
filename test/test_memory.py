# 模块5验证：SessionStore 持久化 + record + remember + note_tool
import os
import sys
import shutil

project_root = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, project_root)

from pathlib import Path
from my_mini_agent import SessionStore, new_session, record, remember, note_tool

# 临时会话库建在项目内（系统 Temp 会被沙箱拦）
store_root = Path(project_root) / ".test_sessions"
shutil.rmtree(store_root, ignore_errors=True)

store = SessionStore(store_root)
session = new_session("E:/my_mini_agent")

print("== 1. record 落盘 ==")
record(session, store, {"role": "user", "content": "hello"})
record(session, store, {"role": "assistant", "content": "hi"})
files = list(store_root.glob("*.json"))
print("   session文件数:", len(files), "（期望 1）")

print("== 2. 模拟进程重启：从磁盘读回 ==")
loaded = store.load(session["id"])
print("   恢复 messages 数:", len(loaded["messages"]), "（期望 2）")
print("   memory:", loaded["memory"])
print("   meta.depth 存在:", "meta" in loaded and "depth" in loaded["meta"])

print("== 3. note_tool 提炼记忆 ==")
note_tool(loaded, "read_file", {"path": "a.py"}, "1: hello\n2: world")
note_tool(loaded, "write_file", {"path": "b.py"}, "wrote b.py (10 chars)")
note_tool(loaded, "list_files", {"path": "."}, "[F] a.py\n[F] b.py")
print("   files:", loaded["memory"]["files"], "（期望 ['a.py','b.py']——list_files 不记 files）")
print("   notes:", loaded["memory"]["notes"], "（list_files 的结果进 notes）")

print("== 4. remember 去重（a.py 已在 → 移到末尾，不重复）==")
remember(loaded["memory"]["files"], "a.py", 8)
print("   去重后 files:", loaded["memory"]["files"], "（期望 ['b.py', 'a.py']）")

print("== 5. notes 超长截断（保留最近 5 条）==")
for i in range(8):
    note_tool(loaded, "run_shell", {"command": f"echo {i}"}, f"exit_code: 0, out {i}")
print("   notes 数:", len(loaded["memory"]["notes"]), "（期望 5）")
print("   最新一条:", loaded["memory"]["notes"][-1])

print("== 6. latest 找最新 session ==")
print("   latest id == 本 session id:", store.latest()["id"] == session["id"])

print("== 7. save 后再 load 一致性（内存 dict 与磁盘一致）==")
store.save(loaded)
again = store.load(session["id"])
print("   两次 load 的 messages 数一致:", len(again["messages"]) == len(loaded["messages"]))

shutil.rmtree(store_root, ignore_errors=True)

# 脚本开头
import os
import sys
import shutil

project_root = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, project_root)

import tempfile
from pathlib import Path
from my_mini_agent import build_tools, to_api_tools, run_tool, to_tool_message

# 临时工作区建在项目内（系统 Temp 会被沙箱拦，且贴近真实用法）
root = Path(project_root) / ".test_tmp"
shutil.rmtree(root, ignore_errors=True)
root.mkdir(parents=True)
(root / "a.txt").write_text("hello\nworld\nline3", encoding="utf-8")
tools = build_tools(root)

print("1. API tools:", [t["function"]["name"] for t in to_api_tools(tools)])
print("2. list:", run_tool("list_files", {"path": "."}, tools, root=root))
print("3. read:", run_tool("read_file", {"path": "a.txt", "start": 1, "end": 2}, tools, root=root))
print("4. unknown:", run_tool("nope", {}, tools, root=root))
print("5. escape:", run_tool("read_file", {"path": "..\\..\\Windows\\win.ini"}, tools, root=root))
print("6. repeated:", run_tool("list_files", {"path": "."}, tools, root=root, recent_calls=[("list_files", {"path": "."})]))
print("7. denied:", run_tool("write_file", {"path": "b.txt", "content": "x"}, tools, root=root, approve=lambda n, a: False))
print("8. msg:", to_tool_message("call_123", "ok"))

shutil.rmtree(root, ignore_errors=True)

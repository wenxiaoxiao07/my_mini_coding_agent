# 脚本开头
import os
import sys

project_root = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, project_root)

# 然后正常导入
from my_mini_agent import WorkspaceContext

from rich import print as rprint

ws = WorkspaceContext.build("E://my_mini_agent")
rprint(ws.text())
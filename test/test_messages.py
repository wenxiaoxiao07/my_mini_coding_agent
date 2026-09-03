# 模块2验证：手工构造四种角色的完整 messages + 配对校验
# 联动模块3的 to_tool_message 构造 tool 消息
import os
import sys

project_root = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, project_root)

from my_mini_agent import WorkspaceContext, build_messages, to_tool_message, validate_messages

ws = WorkspaceContext.build("E:/my_mini_agent")

# ============ 构造一个完整、配对正确的 messages 数组 ============
messages = build_messages(ws, "看一下 a.txt")           # [system, user]

# 模拟 API 返回的 assistant 消息（带 tool_calls，arguments 是 JSON 字符串）
messages.append({
    "role": "assistant",
    "content": None,
    "tool_calls": [{
        "id": "call_001", "type": "function",
        "function": {"name": "read_file", "arguments": "{\"path\": \"a.txt\"}"},
    }],
})
# 用模块3的产出回填 tool 消息（配对！）
messages.append(to_tool_message("call_001", "1: hello\n2: world"))
# 模型最终答复
messages.append({"role": "assistant", "content": "文件内容如上。"})

print("== 完整数组的角色序列 ==")
for m in messages:
    print(" ", m["role"], "→", list(m.keys()))

print("\n== 验证1：配对正确 → 应通过 ==")
print(validate_messages(messages), "（空列表=通过）")

# ============ 故意破坏配对 ============
print("\n== 验证2：tool 消息的 call_id 找不到对应 assistant → 应报错 ==")
bad1 = messages[:-1] + [to_tool_message("call_999", "配不上")]
print(validate_messages(bad1))

print("\n== 验证3：缺 tool_call_id → 应报错 ==")
bad2 = [{"role": "tool", "content": "没有id"}]
print(validate_messages(bad2))

print("\n== 验证4：assistant 声明了 tool_call 但没回填（孤儿）→ 应报错 ==")
bad3 = [
    {"role": "assistant", "content": None,
     "tool_calls": [{"id": "call_007", "type": "function",
                     "function": {"name": "read_file", "arguments": "{}"}}]},
]
print(validate_messages(bad3))

print("\n== 验证5：同一 call_id 回填两次 → 应报错 ==")
bad4 = messages[:-1] + [to_tool_message("call_001", "重复回填")]
print(validate_messages(bad4))

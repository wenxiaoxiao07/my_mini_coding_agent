# 模块4验证：上下文压缩（compress_messages + 配对保险栓）
import os
import sys

project_root = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, project_root)

from my_mini_agent import compress_messages, validate_messages

def make_round(n: int) -> list:
    """构造一轮完整的 function-calling 对话（user → assistant(tool) → tool → assistant 回答）。
    这 4 条消息构成一个"轮"，轮结束于不含 tool_calls 的 assistant。"""
    return [
        {"role": "user", "content": f"user round {n}"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": f"call_{n}", "type": "function",
                         "function": {"name": "read_file", "arguments": "{\"path\": \"a.txt\"}"}}]},
        {"role": "tool", "tool_call_id": f"call_{n}", "content": f"result of round {n}"},
        {"role": "assistant", "content": f"answer round {n}"},
    ]

# 构造 8 轮对话 = 32 条消息
messages = []
for n in range(8):
    messages += make_round(n)

print("== 1. 原始数组 ==")
print("   消息数:", len(messages), "| 轮边界:", [i for i, m in enumerate(messages) if m.get("role") == "assistant" and not m.get("tool_calls")])

print("== 2. 不超预算 → 原样返回 ==")
# max_chars 给很大，不应触发压缩
out = compress_messages(messages, recent_rounds=3, max_chars=10**9)
print("   消息数不变:", len(out) == len(messages))

print("== 3. 超预算 → 压缩后配对完整 ==")
out = compress_messages(messages, recent_rounds=3, max_chars=1000)
print("   压缩后消息数:", len(out), "（应远小于 32）")
print("   配对校验通过:", validate_messages(out) == [], "| 错误:", validate_messages(out))

print("== 4. 最近 N 轮原文保留 ==")
# 保留 3 轮 = 12 条原文 + 1 条摘要 = 13 条
out = compress_messages(messages, recent_rounds=3, max_chars=1000)
roles = [m["role"] for m in out]
print("   消息数:", len(out), "（期望 13 = 1 摘要 + 3 轮×4）")
print("   第一条是摘要 user:", out[0]["content"].startswith("[previous conversation summary]"))
print("   最后 3 轮原文在:", out[-1]["content"] == "answer round 7" and out[-12]["content"] == "user round 5")

print("== 5. 旧轮进摘要、新轮原文不重复 ==")
out = compress_messages(messages, recent_rounds=3, max_chars=1000)
summ = out[0]["content"]
print("   摘要含第 0 轮:", "user round 0" in summ)
print("   摘要不含第 7 轮:", "user round 7" not in summ)

print("== 6. 摘要里的 tool 配对结果也被 summarize（降级版）==")
print("   摘要含 call_0 相关信息:", "call_0" in out[0]["content"])

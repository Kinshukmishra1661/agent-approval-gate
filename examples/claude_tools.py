"""Wiring the gate into a Claude tool-use loop (sketch).

Not run in CI: it needs an Anthropic API key. The point is the shape:
Claude asks for a tool, your code sends it through gate.submit(), and Claude
gets back the gate's answer ("pending approval", "denied", or the result).

    pip install anthropic
    export ANTHROPIC_API_KEY=...
"""
import json
import os

import anthropic

from approvalgate import Gate, Rule

gate = Gate(
    actions={"refund": lambda order_id, amount: {"refunded": amount}},
    rules=[Rule("allow", "refund", lambda a, p: p["amount"] <= 20), Rule("ask", "refund")],
)

tools = [{
    "name": "refund",
    "description": "Refund part or all of an order. Large refunds wait for a person to approve.",
    "input_schema": {"type": "object", "properties": {
        "order_id": {"type": "integer"}, "amount": {"type": "number"}, "reason": {"type": "string"}},
        "required": ["order_id", "amount", "reason"]},
}]

client = anthropic.Anthropic()
messages = [{"role": "user", "content": "Order 102 arrived damaged, it cost $80. Please refund it."}]
while True:
    resp = client.messages.create(model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
                                  max_tokens=1024, tools=tools, messages=messages)
    messages.append({"role": "assistant", "content": resp.content})
    if resp.stop_reason != "tool_use":
        print("".join(b.text for b in resp.content if b.type == "text"))
        break
    results = []
    for block in resp.content:
        if block.type == "tool_use":
            args = dict(block.input)
            why = args.pop("reason", "")
            req = gate.submit(block.name, args, why=why)
            answer = {"status": req.status, "request_id": req.id, "result": req.result, "error": req.error}
            if req.status == "pending":
                answer["note"] = "Waiting for a person to approve. Tell the user it's pending."
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(answer)})
    messages.append({"role": "user", "content": results})

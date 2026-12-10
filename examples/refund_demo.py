"""Run the gate with a real Telegram bot.

    export TELEGRAM_BOT_TOKEN=...      # from @BotFather
    export APPROVER_CHAT_ID=...        # your chat id (message the bot, then check getUpdates)
    export GATE_SECRET=$(python -c "import secrets;print(secrets.token_hex(32))")
    python examples/refund_demo.py

The "agent" here is a script that asks for three refunds. In a real system the
agent is an LLM whose tools call gate.submit() instead of doing the work itself
(see claude_tools.py).
"""
import os
import time

from approvalgate import Gate, Rule, TelegramApprover, urllib_transport


def refund(order_id: int, amount: float) -> dict:
    print(f"  -> refunding ${amount} on order {order_id}")   # call your payment API here
    return {"refunded": amount}


approver = TelegramApprover(
    transport=urllib_transport(os.environ["TELEGRAM_BOT_TOKEN"]),
    approver_chat_ids={int(os.environ["APPROVER_CHAT_ID"])},
    secret=os.environ["GATE_SECRET"].encode(),
)
gate = Gate(
    actions={"refund": refund},
    rules=[
        Rule("deny", "refund", lambda a, p: p["amount"] > 500, "over the hard limit"),
        Rule("allow", "refund", lambda a, p: p["amount"] <= 20, "small refund"),
        Rule("ask", "refund", reason="needs a person"),
    ],
    notifier=approver,
    db_path="gate.db",
)
approver.gate = gate

for order, amount, why in [(101, 15, "late delivery"), (102, 80, "damaged item"), (103, 900, "bulk return")]:
    r = gate.submit("refund", {"order_id": order, "amount": amount}, why=why)
    print(f"order {order} ${amount}: {r.status}")

print("Waiting for your answer in Telegram (Ctrl+C to stop)...")
while True:
    approver.poll_once(timeout=25)
    gate.expire_old()
    time.sleep(1)

# agent-approval-gate

Let an AI agent do real work without letting it do anything risky on its own.

The agent never calls a risky function directly. It asks the gate, and the gate:

1. **applies your policy:** allow (low risk), deny (never), or ask a person;
2. **asks a person** on Telegram, with Approve / Reject buttons;
3. **runs the action only after an approval, and at most once**, even if someone taps twice;
4. **records every step** in an audit table: submitted, asked, approved by whom, executed or failed.

```
agent ──submit("refund", {order_id: 102, amount: 80})──▶ gate
                                                          │  rule: refunds > $20 → ask
                                                          ▼
                                     Telegram: "Approval needed … [Approve] [Reject]"
                                                          │  you tap Approve
                                                          ▼
                                          refund() runs once → message updated "Approved by …"
```

No dependencies beyond the Python standard library.

## Policy

```python
gate = Gate(
    actions={"refund": refund, "lookup": lookup},
    rules=[
        Rule("allow", "lookup", reason="read-only"),
        Rule("deny",  "refund", lambda a, p: p["amount"] > 500, "over the hard limit"),
        Rule("allow", "refund", lambda a, p: p["amount"] <= 20, "small refund"),
        Rule("ask",   "refund", reason="needs a person"),
    ],
    notifier=TelegramApprover(...),
)
```

The first matching rule wins. With no matching rule the gate asks, so new actions are never silently allowed. Unknown action names are refused.

## Safety details

| Concern | Handling |
|---|---|
| Someone else presses the button | Only chats in `approver_chat_ids` count. Everyone else gets "Not allowed." |
| A forged button press | Button data is HMAC-signed with your secret. A wrong signature is ignored |
| Double tap, or two approvers at once | The first answer decides. Later answers are logged and ignored, and the action runs once |
| Approval days later | Requests expire (default 15 minutes) and a late "Approve" does nothing |
| The action fails | The error is stored and shown in Telegram. The gate keeps running |
| "Who approved that?" | `gate.audit_trail(request_id)` gives the full history with timestamps and approver |

## Tests

`python -m pytest -q tests` runs 9 tests against a fake Telegram API:
- allow, deny and ask rules
- approve runs exactly once
- reject runs nothing
- a stranger's tap is refused
- a forged button is ignored
- a late answer expires
- action failures are recorded
- the audit trail is in the right order
- unknown actions are refused

CI runs them on Python 3.10, 3.12 and 3.13.

## Try it with a real bot

```bash
export TELEGRAM_BOT_TOKEN=...        # from @BotFather
export APPROVER_CHAT_ID=...          # your chat id
export GATE_SECRET=$(python -c "import secrets;print(secrets.token_hex(32))")
python examples/refund_demo.py
```

It asks for three refunds: $15 runs straight away, $900 is denied, and $80 waits for your tap.

`examples/claude_tools.py` shows how to put the gate behind Claude's tool use, so the model's tool calls go through `gate.submit()`. It's a sketch and isn't run in CI, because it needs an API key.

## Limits

- Polling (`getUpdates`) suits one process. For several workers, use a Telegram webhook and a shared database.
- `TelegramApprover` is one notifier. Slack, email or a web page can implement the same two methods (`send_request`, `send_result`).
- Store the bot token and `GATE_SECRET` in environment variables or a secret manager.

## License

MIT

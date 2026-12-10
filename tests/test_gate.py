import pytest

from approvalgate import Gate, Rule, TelegramApprover

APPROVER = 111
STRANGER = 999


class FakeTelegram:
    """Records what the bot sends and lets a test queue button presses."""

    def __init__(self):
        self.sent, self.edited, self.answers, self.queue = [], [], [], []
        self._mid = 0

    def __call__(self, method, payload):
        if method == "sendMessage":
            self._mid += 1
            self.sent.append(payload)
            return {"message_id": self._mid}
        if method == "editMessageText":
            self.edited.append(payload)
            return {}
        if method == "answerCallbackQuery":
            self.answers.append(payload["text"])
            return True
        if method == "getUpdates":
            out = [u for u in self.queue if u["update_id"] >= payload["offset"]]
            self.queue = []
            return out
        raise AssertionError(method)

    def press(self, data, chat=APPROVER, update_id=1):
        self.queue.append({"update_id": update_id, "callback_query": {
            "id": f"cq{update_id}", "data": data, "from": {"id": chat, "username": "kinshuk"},
            "message": {"chat": {"id": chat}}}})


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def setup():
    refunds = []

    def refund(order_id: int, amount: float):
        refunds.append((order_id, amount))
        return {"refunded": amount}

    def lookup(order_id: int):
        return {"order_id": order_id, "amount": 80}

    tg = FakeTelegram()
    clock = Clock()
    approver = TelegramApprover(tg, {APPROVER}, secret=b"test-secret")
    gate = Gate(
        actions={"refund": refund, "lookup": lookup},
        rules=[
            Rule("allow", "lookup", reason="read-only"),
            Rule("deny", "refund", lambda a, p: p["amount"] > 500, "over the hard limit"),
            Rule("allow", "refund", lambda a, p: p["amount"] <= 20, "small refund"),
            Rule("ask", "refund", reason="needs a person"),
        ],
        notifier=approver, clock=clock, ttl_seconds=600,
    )
    approver.gate = gate
    return gate, approver, tg, refunds, clock


def buttons(tg, i=-1):
    row = tg.sent[i]["reply_markup"]["inline_keyboard"][0]
    return row[0]["callback_data"], row[1]["callback_data"]


def test_policy_allow_deny_ask(setup):
    gate, _, tg, refunds, _ = setup
    assert gate.submit("lookup", {"order_id": 1}).status == "allowed"
    assert gate.submit("refund", {"order_id": 1, "amount": 10}).status == "allowed"
    assert gate.submit("refund", {"order_id": 1, "amount": 900}).status == "denied"
    asked = gate.submit("refund", {"order_id": 1, "amount": 80}, why="damaged item")
    assert asked.status == "pending"
    assert refunds == [(1, 10)]                  # only the small one ran
    assert len(tg.sent) == 1 and "damaged item" in tg.sent[0]["text"]


def test_approve_runs_once(setup):
    gate, approver, tg, refunds, _ = setup
    req = gate.submit("refund", {"order_id": 7, "amount": 80})
    approve, _ = buttons(tg)
    tg.press(approve, update_id=1)
    tg.press(approve, update_id=2)               # double tap
    assert approver.poll_once() == 2
    assert refunds == [(7, 80)]                  # ran exactly once
    final = gate.get(req.id)
    assert final.status == "approved" and final.decided_by == "telegram:kinshuk"
    assert "Approved" in tg.edited[0]["text"]


def test_reject_does_not_run(setup):
    gate, approver, tg, refunds, _ = setup
    req = gate.submit("refund", {"order_id": 7, "amount": 80})
    _, reject = buttons(tg)
    tg.press(reject)
    approver.poll_once()
    assert gate.get(req.id).status == "rejected" and refunds == []


def test_stranger_cannot_approve(setup):
    gate, approver, tg, refunds, _ = setup
    req = gate.submit("refund", {"order_id": 7, "amount": 80})
    approve, _ = buttons(tg)
    tg.press(approve, chat=STRANGER)
    assert approver.poll_once() == 0
    assert gate.get(req.id).status == "pending" and refunds == []
    assert tg.answers == ["Not allowed."]


def test_forged_button_is_ignored(setup):
    gate, approver, tg, refunds, _ = setup
    req = gate.submit("refund", {"order_id": 7, "amount": 80})
    tg.press(f"a:{req.id}:0000000000000000")     # right id, wrong signature
    assert approver.poll_once() == 0
    assert gate.get(req.id).status == "pending" and refunds == []


def test_late_answer_expires(setup):
    gate, approver, tg, refunds, clock = setup
    req = gate.submit("refund", {"order_id": 7, "amount": 80})
    approve, _ = buttons(tg)
    clock.t += 601
    tg.press(approve)
    approver.poll_once()
    assert gate.get(req.id).status == "expired" and refunds == []


def test_action_failure_is_recorded(setup):
    gate, approver, tg, _, _ = setup
    gate.actions["refund"] = lambda **kw: (_ for _ in ()).throw(RuntimeError("payment API down"))
    req = gate.submit("refund", {"order_id": 7, "amount": 80})
    tg.press(buttons(tg)[0])
    approver.poll_once()
    got = gate.get(req.id)
    assert got.status == "approved" and "payment API down" in got.error


def test_audit_trail(setup):
    gate, approver, tg, _, _ = setup
    req = gate.submit("refund", {"order_id": 7, "amount": 80})
    tg.press(buttons(tg)[0])
    approver.poll_once()
    events = [e["event"] for e in gate.audit_trail(req.id)]
    assert events == ["submitted", "asked", "approved", "executed"]


def test_unknown_action_rejected(setup):
    gate, *_ = setup
    with pytest.raises(ValueError):
        gate.submit("drop_database", {})

"""Telegram approver: sends each request with Approve / Reject buttons and
turns button presses into gate decisions.

Only chats listed in `approver_chat_ids` can decide. Button data is signed
with HMAC, so a forged callback can't approve anything.
Standard library only (urllib). `transport` can be swapped out in tests.
"""
import hashlib
import hmac
import json
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from .gate import Gate, Request

Transport = Callable[[str, dict], dict]


def urllib_transport(token: str) -> Transport:
    base = f"https://api.telegram.org/bot{token}/"

    def call(method: str, payload: dict) -> dict:
        req = urllib.request.Request(base + method, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=35) as r:
            body = json.load(r)
        if not body.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {body}")
        return body["result"]
    return call


@dataclass
class TelegramApprover:
    transport: Transport
    approver_chat_ids: set[int]
    secret: bytes                         # signs button data; keep it out of the code
    gate: Gate | None = None
    _offset: int = 0
    _messages: dict = field(default_factory=dict)   # request id -> [(chat_id, message_id)]

    # --- notifier interface used by the gate ---------------------------------
    def send_request(self, req: Request) -> None:
        text = (f"Approval needed\n\nAction: {req.action}\n"
                f"Details: {json.dumps(req.params, ensure_ascii=False)}\n"
                f"Why: {req.why or '-'}\nRequest: {req.id}")
        buttons = {"inline_keyboard": [[
            {"text": "Approve", "callback_data": self._sign("a", req.id)},
            {"text": "Reject", "callback_data": self._sign("r", req.id)},
        ]]}
        for chat in self.approver_chat_ids:
            msg = self.transport("sendMessage", {"chat_id": chat, "text": text, "reply_markup": buttons})
            self._messages.setdefault(req.id, []).append((chat, msg["message_id"]))

    def send_result(self, req: Request) -> None:
        outcome = {"approved": "Approved", "rejected": "Rejected", "expired": "Expired"}.get(req.status, req.status)
        who = f" by {req.decided_by}" if req.decided_by else ""
        tail = f"\nResult: {req.error}" if req.error else ("\nDone." if req.status == "approved" else "")
        for chat, mid in self._messages.get(req.id, []):
            self.transport("editMessageText", {"chat_id": chat, "message_id": mid,
                                               "text": f"{outcome}{who}: {req.action} ({req.id}){tail}"})

    # --- polling --------------------------------------------------------------
    def poll_once(self, timeout: int = 0) -> int:
        """Fetch button presses and apply them. Returns how many were applied."""
        updates = self.transport("getUpdates", {"offset": self._offset, "timeout": timeout,
                                                "allowed_updates": ["callback_query"]})
        applied = 0
        for u in updates:
            self._offset = max(self._offset, u["update_id"] + 1)
            cq = u.get("callback_query")
            if not cq:
                continue
            chat_id = cq.get("message", {}).get("chat", {}).get("id")
            user = cq.get("from", {})
            note = "Not allowed."
            if chat_id in self.approver_chat_ids:
                parsed = self._verify(cq.get("data", ""))
                if parsed and self.gate:
                    verb, req_id = parsed
                    who = user.get("username") or str(user.get("id"))
                    self.gate.decide(req_id, approve=(verb == "a"), approver=f"telegram:{who}")
                    applied += 1
                    note = "Recorded."
                else:
                    note = "Invalid or tampered button."
            self.transport("answerCallbackQuery", {"callback_query_id": cq["id"], "text": note})
        return applied

    # --- signing --------------------------------------------------------------
    def _sign(self, verb: str, req_id: str) -> str:
        mac = hmac.new(self.secret, f"{verb}:{req_id}".encode(), hashlib.sha256).hexdigest()[:16]
        return f"{verb}:{req_id}:{mac}"   # stays under Telegram's 64-byte limit

    def _verify(self, data: str) -> tuple[str, str] | None:
        try:
            verb, req_id, mac = data.split(":")
        except ValueError:
            return None
        if verb not in ("a", "r"):
            return None
        good = hmac.new(self.secret, f"{verb}:{req_id}".encode(), hashlib.sha256).hexdigest()[:16]
        return (verb, req_id) if hmac.compare_digest(good, mac) else None

"""An approval gate for AI agent actions.

The agent never calls a risky function directly. It asks the gate. The gate:
  1. applies policy: allow (low risk), deny (never), or ask a person;
  2. when asking, sends the request to approvers (e.g. Telegram) and waits;
  3. runs the action only after an approval, at most once;
  4. records every step in an append-only audit table.
"""
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


class Notifier(Protocol):
    def send_request(self, req: "Request") -> None: ...
    def send_result(self, req: "Request") -> None: ...


@dataclass
class Rule:
    """First matching rule wins. `when` gets (action, params) and returns True to match."""
    decision: str                       # "allow" | "ask" | "deny"
    action: str = "*"
    when: Callable[[str, dict], bool] = lambda a, p: True
    reason: str = ""

    def matches(self, action: str, params: dict) -> bool:
        return (self.action in ("*", action)) and self.when(action, params)


@dataclass
class Request:
    id: str
    action: str
    params: dict
    why: str
    status: str                          # pending | approved | rejected | expired | denied | allowed
    created: float
    decided_by: str | None = None
    result: Any = None
    error: str | None = None


@dataclass
class Gate:
    actions: dict[str, Callable[..., Any]]
    rules: list[Rule]
    notifier: Notifier | None = None
    db_path: str = ":memory:"
    ttl_seconds: int = 900
    clock: Callable[[], float] = time.time
    _db: sqlite3.Connection = field(init=False)

    def __post_init__(self):
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.executescript("""
            create table if not exists requests (
              id text primary key, action text, params text, why text, status text,
              created real, decided_by text, result text, error text);
            create table if not exists audit (
              at real, request_id text, event text, actor text, detail text);
        """)

    # ----------------------------------------------------------------- api
    def submit(self, action: str, params: dict, why: str = "") -> Request:
        """Called by the agent. Returns the request; check .status."""
        if action not in self.actions:
            raise ValueError(f"Unknown action {action!r}")
        req = Request(uuid.uuid4().hex[:12], action, params, why, "pending", self.clock())
        decision, rule_reason = self._policy(action, params)
        self._save(req)
        self._audit(req.id, "submitted", "agent", {"action": action, "params": params, "why": why})
        if decision == "deny":
            req.status = "denied"
            req.error = rule_reason or "Not allowed by policy."
            self._save(req)
            self._audit(req.id, "denied", "policy", rule_reason)
        elif decision == "allow":
            req.status = "allowed"
            self._audit(req.id, "allowed", "policy", rule_reason)
            self._run(req)
        else:
            self._audit(req.id, "asked", "policy", rule_reason)
            if self.notifier:
                self.notifier.send_request(req)
        return req

    def decide(self, request_id: str, approve: bool, approver: str) -> Request:
        """Called when a person answers. Idempotent: a second answer changes nothing."""
        req = self.get(request_id)
        if req is None:
            raise KeyError(request_id)
        if req.status != "pending":
            self._audit(req.id, "ignored", approver, f"already {req.status}")
            return req
        if self.clock() - req.created > self.ttl_seconds:
            req.status = "expired"
            self._save(req)
            self._audit(req.id, "expired", approver, "answered too late")
        else:
            req.status = "approved" if approve else "rejected"
            req.decided_by = approver
            self._save(req)
            self._audit(req.id, req.status, approver, "")
            if approve:
                self._run(req)
        if self.notifier:
            self.notifier.send_result(req)
        return req

    def expire_old(self) -> int:
        n = 0
        for row in self._db.execute("select id from requests where status = 'pending'").fetchall():
            req = self.get(row[0])
            if self.clock() - req.created > self.ttl_seconds:
                req.status = "expired"
                self._save(req)
                self._audit(req.id, "expired", "system", "")
                n += 1
        return n

    def get(self, request_id: str) -> Request | None:
        r = self._db.execute("select * from requests where id = ?", (request_id,)).fetchone()
        if r is None:
            return None
        return Request(r[0], r[1], json.loads(r[2]), r[3], r[4], r[5], r[6],
                       json.loads(r[7]) if r[7] else None, r[8])

    def audit_trail(self, request_id: str | None = None) -> list[dict]:
        sql = "select at, request_id, event, actor, detail from audit"
        rows = (self._db.execute(sql + " where request_id = ? order by rowid", (request_id,))
                if request_id else self._db.execute(sql + " order by rowid"))
        return [dict(zip(("at", "request_id", "event", "actor", "detail"), r)) for r in rows]

    # ------------------------------------------------------------ internals
    def _policy(self, action: str, params: dict) -> tuple[str, str]:
        for rule in self.rules:
            if rule.matches(action, params):
                return rule.decision, rule.reason
        return "ask", "no rule matched (default: ask)"

    def _run(self, req: Request) -> None:
        try:
            req.result = self.actions[req.action](**req.params)
            self._audit(req.id, "executed", "gate", "")
        except Exception as e:  # the action failed; record it, don't crash the gate
            req.error = f"{type(e).__name__}: {e}"
            self._audit(req.id, "failed", "gate", req.error)
        self._save(req)

    def _save(self, req: Request) -> None:
        self._db.execute(
            "insert into requests values (?,?,?,?,?,?,?,?,?) on conflict(id) do update set "
            "status=excluded.status, decided_by=excluded.decided_by, result=excluded.result, error=excluded.error",
            (req.id, req.action, json.dumps(req.params), req.why, req.status, req.created,
             req.decided_by, json.dumps(req.result) if req.result is not None else None, req.error))
        self._db.commit()

    def _audit(self, request_id: str, event: str, actor: str, detail: Any) -> None:
        self._db.execute("insert into audit values (?,?,?,?,?)",
                         (self.clock(), request_id, event, actor,
                          detail if isinstance(detail, str) else json.dumps(detail)))
        self._db.commit()

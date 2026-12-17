"""Orca adapter. Reads Orca only: hook-reported terminal agents, their open terminals, and a state fingerprint.

Nothing here types into a terminal, focuses anything, or changes Orca state.
"""
import hashlib
import json
import math
import subprocess

SELF_VAR = "ORCA_TERMINAL_HANDLE"
RUNNING = {"working"}
NEEDS_USER = {"blocked", "waiting"}
STATES = RUNNING | NEEDS_USER | {"done"}
ERRORS = (RuntimeError, ValueError, KeyError, TypeError, OSError, OverflowError, subprocess.TimeoutExpired)


def orca(*args):
    """Run one read of the Orca runtime and return the `result` of its JSON envelope."""
    result = subprocess.run(["orca", *args, "--json"], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f"orca {' '.join(args)} failed (exit {result.returncode})")
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict) or payload.get("ok") is not True or not isinstance(payload.get("result"), dict):
        raise ValueError(f"orca {' '.join(args)} did not return a result")
    return payload["result"]


def text_field(value, key, source):
    if not isinstance(value.get(key), str) or not value[key]:
        raise ValueError(f"{source} is missing a valid {key}")
    return value[key]


def terminals(payload):
    """Map open terminal pane keys (tab:leaf, as `agent list` reports them) to their handle and workspace."""
    items = payload.get("terminals") if isinstance(payload, dict) else None
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError("orca terminal list did not return terminals")
    live = {}
    for terminal in items:
        pane = f"{text_field(terminal, 'tabId', 'orca terminal')}:{text_field(terminal, 'leafId', 'orca terminal')}"
        live[pane] = {"handle": text_field(terminal, "handle", "orca terminal"),
                      "project": terminal.get("worktreePath"), "exited": terminal.get("exitCause") is not None}
    return live


def status(agent, terminal):
    # An exited PTY can leave the agent's last hook state behind; the terminal is the better witness.
    return "exited" if terminal["exited"] else agent["state"]


def state(agent, terminal):
    value = [status(agent, terminal), agent["orcaSessionId"], agent["updatedAt"], agent.get("lastAssistantMessage")]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def row(agent, terminal, now):
    message = (agent.get("lastAssistantMessage") or "").strip()
    current = status(agent, terminal)
    return {
        "id": terminal["handle"], "review_key": f"orca:{agent['agent']}:{agent['orcaSessionId']}",
        "title": " · ".join(part for part in (agent.get("repo"), agent["workspace"], agent["agent"]) if part),
        "project": terminal["project"], "provider": agent["agent"], "status": current,
        "workspace": agent["worktreeId"], "session": agent["orcaSessionId"], "pane": agent["paneKey"],
        "idle_min": round((now * 1000 - agent["updatedAt"]) / 60_000),
        "pending_interaction": current in NEEDS_USER, "parent": None, "recent_error": None,
        "ends_with_question": message.endswith("?"), "last_agent_msg": message[-400:].strip(),
        # Orca's CLI does not expose keystroke times. A submitted prompt or answered prompt changes
        # the agent's state, so its last status update is an upper bound on submitted input.
        "input_history_known": True, "input_bound_ms": agent["updatedAt"],
        "user_at_ms": None, "user_min_ago": None, "state": state(agent, terminal),
    }


def validate(agent):
    if not isinstance(agent, dict):
        raise ValueError("orca agent must be an object")
    for key in ("kind", "state", "paneKey", "worktreeId", "workspace"):
        text_field(agent, key, "orca agent")
    if agent["state"] not in STATES:
        raise ValueError(f"orca agent has an unknown state {agent['state']!r}")
    updated = agent.get("updatedAt")
    if type(updated) not in (int, float) or not math.isfinite(updated):
        raise ValueError("orca agent has an invalid updatedAt")
    for key in ("orcaSessionId", "agent", "repo", "lastAssistantMessage"):
        if agent.get(key) is not None and not isinstance(agent[key], str):
            raise ValueError(f"orca agent has an invalid {key}")


def collect(agents, live, self_handle, now, hours=None, recent_user_seconds=180):
    """Stopped terminal agents with an open terminal. `live` comes from `terminals`."""
    if not isinstance(agents, list):
        raise ValueError("orca agent list did not return agents")
    dropped = {"chat": 0, "unnamed": 0, "self": 0, "closed": 0, "running": 0, "old": 0}
    candidates, skipped, errors = [], [], []
    for agent in agents:
        pane = agent.get("paneKey") if isinstance(agent, dict) else None
        try:
            validate(agent)
            if agent["kind"] != "terminal":
                dropped["chat"] += 1  # Chats are read and messaged differently; not supported yet.
                continue
            if not agent.get("orcaSessionId") or not agent.get("agent"):
                dropped["unnamed"] += 1  # No review identity until the agent first reports to Orca.
                continue
            terminal = live.get(pane)
            if terminal is None:
                dropped["closed"] += 1  # Asleep or closed: Orca can't deliver input to it.
                continue
            if terminal["handle"] == self_handle:
                dropped["self"] += 1
                continue
            if status(agent, terminal) in RUNNING:
                dropped["running"] += 1
                continue
            if hours is not None and now * 1000 - agent["updatedAt"] > hours * 3600_000:
                dropped["old"] += 1
                continue
            entry = row(agent, terminal, now)
            recent = now * 1000 - entry["input_bound_ms"] < recent_user_seconds * 1000
            (skipped if recent else candidates).append(entry)
        except ERRORS as error:
            errors.append({"id": pane, "error": type(error).__name__, "detail": str(error)})
    return candidates, [entry["id"] for entry in skipped], errors, dropped


def scan(self_handle, now, hours=None, recent_user_seconds=180):
    listed = orca("agent", "list")
    agents = listed.get("agents")
    open_terminals = orca("terminal", "list")
    live = terminals(open_terminals)
    candidates, skipped, errors, dropped = collect(agents, live, self_handle, now, hours, recent_user_seconds)
    for name, payload in (("agent", listed), ("terminal", open_terminals)):
        if payload.get("truncated"):
            errors.append({"id": None, "error": "Truncated", "detail": f"orca {name} list is incomplete"})
    return candidates, skipped, errors, {"terminals": len(live), "listed": len(agents), "dropped": dropped}

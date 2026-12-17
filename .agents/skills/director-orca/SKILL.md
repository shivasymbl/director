---
name: director-orca
description: 'Orca mechanics for the Director: identify itself, scan, read a stopped terminal agent, re-check it, type a message or answer a prompt, and log. Read only when the Director was launched inside an Orca terminal (ORCA_TERMINAL_HANDLE is set). Differentiator: the Director subset of the orca-cli skill; no worktree, layout, browser, orchestration, or settings commands.'
---

# Director in Orca

## Startup

Your own terminal is `$ORCA_TERMINAL_HANDLE`; `orca terminal show --terminal "$ORCA_TERMINAL_HANDLE" --json` confirms it. Before the first scan, rename your own tab to `DIRECTOR` (all caps) yourself, without asking the operator:

```bash
orca terminal rename --terminal "${ORCA_TERMINAL_HANDLE:?}" --title "DIRECTOR" --json   # verify the returned title is DIRECTOR
```

Rename only your own terminal, using its explicit handle rather than the active terminal. If it is already named `DIRECTOR`, skip the rename. If the command fails, report the error and continue the review. The scan excludes your terminal.

## Ref rules

- Address terminals by handle (the scan's `id`, `term_…`). Handles belong to the running Orca; after a restart, take the current handle from a fresh scan.
- Always pass `--terminal <handle>`. Without it, Orca targets the active terminal, which may be the operator's.
- Only hook-reported agents are visible. If the operator's agents do not show up, ask them to check `orca agent hooks status --json`; do not turn hooks on yourself.
- Chats (Orca's Chat UI) are not supported yet. The scan counts them in `dropped.chat`; mention them to the operator rather than acting.

## Scan (read-only)

```bash
python3 director/scan.py            # stopped terminal agents with open terminals, ranked; saves state/scans/<time>.json
python3 director/scan.py --hours 6  # only agents whose status changed in the last 6 hours
```

Sources: `orca agent list --json` (hook-reported agents, their state and last reply) and `orca terminal list --json` (open terminals and their handles). Per candidate: `id` (terminal handle), `title` (repo, workspace and agent), `project` (worktree path), `provider` (agent), `status` (`done`, `waiting`, `blocked`, `exited`), `idle_min`, `pending_interaction` (`waiting` or `blocked`), `last_agent_msg` (the agent's last reply), `session` (Orca session ID), and the review fields. `dropped` counts what was excluded and why: `closed` covers sleeping agents, which Orca cannot deliver input to until their workspace is reopened. `coverage: partial` means a listing was incomplete or an agent row was malformed, with details in `errors`.

Memory follows `review_key` (provider and Orca session ID), while `id` remains the current terminal handle for commands and `--picked`. A terminal agent gets a new session ID after `/clear`, so a new conversation gets fresh history.

Orca's CLI does not report keystroke times. A submitted prompt or an answered permission prompt changes the agent's status, so the scan treats the last status change as the latest possible human input: agents whose status changed within the profile's recent-human-input window land in `skipped_user_recent`. Unsubmitted typing is not visible to the scan; check the input line before acting.

## Read one agent

```bash
orca agent read orca_session_id:<session> --limit 20 --json   # the conversation, including pending approvals and questions
orca terminal read --terminal <handle> --screen --json         # the rendered screen; `draft` is text in Orca's composer
orca agent show orca_session_id:<session> --json               # last known state and where it is open
```

Read the agent's repo (`project`): its `AGENTS.md` and `docs/adr/` before deciding.

## Re-check right before acting

```bash
orca terminal read --terminal <handle> --screen --json   # still stopped, same prompt, empty input line and draft?
python3 director/scan.py                                  # the terminal must not be in skipped_user_recent
```

Confirm the candidate still has the same `session` and the same prompt; use its current handle. If it is working, absent, recently contacted, unreadable, or changed, do nothing and append `outcome --status skipped` to the original review. Keep its run number; the recheck scan may no longer contain the target.

## Act (only after explicit approval)

You act as the operator's hands, so type the approved text into the agent's input. Orca mail (`orca orchestration send`) is never typed into a terminal agent's input, so it cannot unblock an idle or waiting agent.

For `exited`, inspect the terminal and propose the exact resume command for approval. Do not send a chat message into its shell. Confirm the agent has resumed before sending it instructions.

```bash
orca terminal send --terminal <handle> --text "<approved message in the profile’s style>" --enter --wait-submit 30 --json
orca terminal read --terminal <handle> --screen --json   # confirm the agent picked it up
```

- Look at the input line and `draft` first. Claude Code may prefill a predicted draft; that draft is the agent, not the operator. Clear it with `orca terminal send --terminal <handle> --text $'\x15' --json` (Ctrl+U), then read the screen again. Text in Orca's `draft` is the operator's: leave it and report it.
- Permission or choice prompts: answer with exactly what the screen offers, for example `orca terminal send --terminal <handle> --enter --json` for the highlighted default, or `--text "2"` for option 2, then read the screen to see whether it still waits for Enter. To deny, choose the "No" option, then send a message telling it to stay on mission.
- `--wait-submit` reports whether the prompt was submitted; a timeout returns the accepted receipt and never resends. Record what it reports. If the screen did not change, read it again and report; do not resend.
- If Orca refuses `--wait-submit` because the host is too old, nothing was sent. Record `failed` and tell the operator; do not retry without it on your own.

## Never

- `terminal create`, `split`, `switch`, `close`, `focus`, `worktree`, `orchestration`, `agent launch`, `agent hooks on|off`, `plugin`, `browser`, or anything that changes layout, focus, or settings.
- Pass `--interrupt`, or send Escape or Ctrl+C, or anything that could interrupt a running agent.
- Omit `--terminal`, or send to `$ORCA_TERMINAL_HANDLE`.
- Touch bb or cmux. You watch Orca only.
- Type into a terminal the operator used within the profile’s recent-human-input window.

## Record the proposal and outcome

Before asking for approval, save the review and exact proposed message, prompt response, or resume command. For `leave`, omit `--proposed-action`.

```bash
python3 director/log.py run --picked <handle> --title "..." --decision unblock|leave|wait_for_david|deny \
  --seen "..." --reason "..." [--proposed-action "<exact unsent action>"] [--rule Qnn] \
  --candidates N --skipped N --scan <scan path from scan.py>
```

Keep the returned run number. After approval and recheck, append what actually happened:

```bash
python3 director/log.py outcome --run N --status sent --detail "<actual input result>"
# Use failed or skipped when appropriate. --action records approved text that changed.
python3 director/log.py outcome --run N --status skipped --detail "<why>" --scan <recheck scan path>
python3 director/log.py confirm --run N   # once after sending; reads Orca, never types
```

Accepted input is only `sent`. `confirm` counts a resume only when the same agent session is observed `working` in an open terminal. A done, waiting, exited, sleeping, or unreadable session stays unconfirmed; do not poll or resend to force confirmation. New attempts need a new review. Then one short line with the actual outcome.

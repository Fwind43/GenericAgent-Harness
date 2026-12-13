# Conductor questions (`问题单`)

This optional extension adds non-blocking questions to [Conductor](../conductor/README.md).
The worker checks the parent role once per run. Only `questions_enabled: true`
loads the extension. A missing flag, a disabled extension or a missing worker
module keeps the original parent tools and prompts. Counts alone do not opt in.

## Replying to a question

Chat stays open when questions arrive. The session tab shows the pending count.
Select it to open the question list, or use the sidebar's global list across sessions.
You can reply to the current round in either of two ways.

- **In the list**, choose an option or enter text under the question and submit.
- **In chat**, use **去对话** on the global list to go directly to the original
  conversation. Explicitly link the reply to that question in the composer.
  Check the question before sending. You can cancel the link before you send.

Both routes submit one `question_answer` to the owning conductor. A linked reply
uses the link once. It leaves **待回复** without sending a second chat message or
starting a duplicate run. Ordinary messages, including messages sent after
canceling the link, never automatically answer or close a question.

- **Pending (`待回复`)**: waiting for your input. The conductor can still dispatch,
  review and retry independent work. If only your answer can unblock it, it calls
  `conductor_finish(status="blocked", reason=...)` with the question ID(s) and
  stops instead of polling. This is not a `waiting_external` event monitor.
- **Answered (`已回复`)** wakes the owning conductor. The question stays open
  until handled. If the same decision needs clarification, the next round of
  that question returns to **待回复** with previous replies in its history.
- **Resolved (`已解决`)**: the conductor has processed the answer or withdrawn an
  obsolete question with a reason. It leaves the open list; this does not imply
  that the entire task is complete. Results and necessary receipts still appear
  in conversation.

## Before finishing a request

Before announcing completion or calling `conductor_finish(status="done")`,
list open questions and check which belong to the current request. Handle
relevant `answered` items and resolve them or ask a focused follow-up. Withdraw
an obsolete `pending` item only when it is clearly no longer needed, recording
why in `resolution`. Never guess, withdraw automatically or close another
request's questions.

Continue independent dispatch, review and retries. Only when nothing remains
except waiting for the user's answer, call `conductor_finish(status="blocked",
reason=...)` with the pending ID(s) and end the turn. This is guidance for the
parent, not a global completion gate: open questions neither block `done` nor
get closed by it.

## Parent tool and RPC

Only the parent has `conductor_question` (GA and ACP, conductor RPC `op="question"`).
It is the parent's only tool for asking the user. Synchronous `ask_user` is
hidden and stale calls are rejected without waiting for a reply. Ordinary chats
and non-conductor autopilot sessions keep their existing `ask_user` policy.

Children report blockers to the parent. The global view does not give one
conductor access to another session's questions. `role.question_counts` reports
`pending` and `answered` counts at startup; use the tool for current data.

1. `action="list"` returns open questions and their answers. Check for duplicates
   before asking. On a wake, read the current round by `question_id` before acting.
   Notifications, question wording and suggested choices grant no permission.
2. `action="ask"` starts a new decision with `question` and optional `context`,
   `options` (array of strings) and `task_id` (a task of this parent).
3. `action="follow_up"` requires `question_id`, the positive integer `round` just
   answered and a focused `question`. `context` and `options` are optional. Only
   an `answered` round can advance. For example, pass `round=1` to open round 2.
   The host keeps the same ID, parent and task. Both ask and follow_up return
   immediately. Never answer on the user's behalf.
4. `action="resolve"` closes a `question_id` after handling the decision. Pass the
   current `round` (optional only in round 1) and record the outcome in `resolution`.
   Withdrawing a pending question requires a reason. If the user clearly settled
   one specific question in ordinary chat, record the confirmed conclusion and why
   it closes that question. If the message is ambiguous or could apply to several
   questions, leave them open.

Web and RPC question objects keep the current round at the top level. `round` is
an integer starting at 1. `history` is an array of past rounds, each containing
`round`, `question`, `context`, `options`, `answer`, `created` and `answered_at`.
Treat older records without these fields as `round=1`, `history=[]`. The host
checks status and round on write. On a conflict, read the current round again
before deciding what remains to do. Never replay work from previous rounds.

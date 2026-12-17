---
name: Google Meet join verification
description: Verify that a Google Meet join actually happened by taking and inspecting a screenshot of the call screen, checking for blocking dialogs or waiting-for-host screens, before reporting success. Use after any automated or manual Meet join.
---

## Procedure: verify a Meet join

1. After the join routine reports the call state, do not report success yet. A program status like `"in_call"` is not proof, because a confirmation popup can make the join look complete when it is not.
2. Take a screenshot of the window or browser tab holding the meeting and inspect the actual image, not only DOM or status endpoints.
3. Check the screenshot for:
   - a confirmation or permission dialog over the call view,
   - a waiting-for-host or "ask to join" screen instead of the call grid,
   - any overlay, banner, or modal covering the meeting or chat panel,
   - the meeting code in the address bar matching the target meeting.
4. Confirm that the call grid or participant tiles are visible and participant count is greater than zero.
5. If blocked, do not claim success; report the exact blocker observed and stop.
6. If clear, report success with meeting URL, account used, observer version, and explicit confirmation that the screenshot was verified.

## Pitfalls
- Never treat `"in_call"` status alone as proof of joining.
- Do not dismiss an unexpected dialog on your own unless explicitly authorized.
- Never claim joined when a screenshot could not be taken; state the check was not performed.

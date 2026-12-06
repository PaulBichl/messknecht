---
name: lab-review
description: Sign off the webcam checks of messknecht lab runs (photos of the instrument under test). Use when asked to review the lab results or webcam checks, or after a `hatch run lab --camera` run.
---

# Lab review

A quick sign-off: does the photo show the feature working? The lab test
itself already passed; you confirm what only a look can tell.

1. `hatch run lab-review` lists the pending checks: `<instrument> <test> <number>`,
   the question and the photo path.
2. For each: read the photo, then
   `hatch run lab-review record <instrument> <test> <number> yes|no`.
   **yes** if the photo shows what the question asks (roughly the expected
   values); **no** if it shows something else or can't be judged (out of
   frame, glare).
3. Tell the user the verdicts, the *no*s with what you saw. Done when
   `hatch run lab-review` prints "No pending webcam checks."

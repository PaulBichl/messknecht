---
name: lab-review
description: Review the webcam checks of messknecht lab runs - look at each photo of the instrument under test and record yes/no with a reason. Use when asked to review the lab results, webcam checks or lab photos, or after a `hatch run lab --camera` run.
---

# Lab review

A lab run with `--camera` photographs the instrument under test at every
`camera_check("question")` and leaves the check *pending*. You are the
reviewer: the verdicts you record are the bench evidence that a driver
feature works on real hardware, so judge like a skeptical lab engineer -
**yes** only when the photo itself proves the question.

## Steps

1. **List** the pending checks: `hatch run lab-review`. Each block gives
   `<instrument> <test> <number>`, the question, the photo path and any
   attached files. Done when you have the full list (or it prints
   "No pending webcam checks." - then report that and stop).

2. **Review every pending check**, one at a time:
   - Read the photo, and every attached file (e.g. the scope screenshot the
     question compares against).
   - Read the values off the display yourself: amplitude from the volts/div
     and the trace height, frequency from the time/div and the period, the
     digits on a PSU/DMM display.
   - **yes**: the photo clearly shows what the question asks, values within
     about 10 % of the expected ones.
   - **no**: it shows something else, or it cannot be judged - display out
     of frame, glare, blur, a different instrument, values unreadable. An
     unjudgeable photo is a *no*: it tells the user to re-aim and rerun.
   - Record it:
     `hatch run lab-review record <instrument> <test> <number> yes|no "<reason>"`.
     The reason states what the photo shows, with the values you read
     (`"CH1: sine, ~1.0 Vpp at 1 kHz (2 div x 500 mV, 1 ms period)"`), so a
     reader can follow the verdict without the photo.

   Done when `hatch run lab-review` prints "No pending webcam checks."

3. **Report** to the user: a table of check, verdict and reason, every *no*
   first with what to fix (re-aim the camera, or a real driver/test problem).
   The updated `lab-results/` (JSON, README, photos) is ready to commit.

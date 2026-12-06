---
name: lab-signoff
description: Sign off a messknecht instrument driver on real hardware - run its lab tests, check the instrument by webcam, and record what was tested in lab-results/. Use when asked to test an instrument in the lab, do a lab run or sign-off, or update lab-results.
---

# Lab sign-off

A simple sign-off: does each driver feature work on the real instrument?
Trust the lab tests for what they assert; the webcam covers what only a look
can tell. Run on the lab laptop, its webcam pointed at the instrument under test.

## Steps

1. **Setup.** Get the instrument (`psu`, `scope`, `wfg`, `dmm`) and its VISA
   resource from the user. Take an aiming photo,
   `hatch run lab-camera --out .lab-photos/aim.jpg`, and read it; if the
   instrument's display isn't readable, ask the user to re-aim (or try
   `--camera 1`) until it is.

2. **Lab tests.**
   `hatch run test tests/integration/test_<instrument>_lab.py --<instrument> "<resource>" -s`.
   Note every test's pass/fail, the printed values and the `*IDN?`.

3. **Webcam checks.** Every lab test that prints "confirm" or "check" (e.g.
   "confirm on the scope") needs a look. For each: recreate the state from
   the test body in a short Python script using messknecht (written to
   `.lab-photos/`, run with `hatch run python`), take a photo with
   `hatch run lab-camera --out .lab-photos/<instrument>/<test>.jpg`, read it
   and judge: **yes** if it shows what the test describes (values roughly as
   expected), **no** otherwise. Retake a blurry or badly framed photo before
   saying no. Leave the instrument safe afterwards (outputs off).

4. **Record** in `lab-results/<instrument>.md` (create it if missing): update
   the header and one row per test you ran; keep the rows of tests you
   didn't run.

   ```markdown
   # scope

   Last sign-off: 2026-12-06, commit `f1ea587` (`-dirty` if uncommitted changes), messknecht 0.3.0
   Instrument: `KEYSIGHT TECHNOLOGIES,DSO-X 3014T,MY12345678,07.60.2024`

   | Lab test | Feature | Result | Webcam | Date |
   |---|---|---|---|---|
   | `test_channel_label` | `setup_channel(label=)` | ✅ | ✅ | 2026-12-06 |
   | `test_waveform_to_csv` | `save_waveform_csv` | ✅ | | 2026-12-06 |
   ```

   *Feature* names the driver method(s) the test exercises. *Webcam* is ✅/❌
   for tests from step 3, empty otherwise.

5. **Report** each ❌ with what you saw. The photos in `.lab-photos/` stay
   local (git-ignored); only `lab-results/` gets committed, when the user asks.

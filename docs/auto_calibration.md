# Auto calibration

Open **Advanced → Calibrate → Auto calibration** in expert view. One job
measures the installed objective and camera. The setup tables share their
saved positions with the individual calibration pages. Recheck the positions
after moving the slide, changing the objective or changing the stage origin.

1. Select the installed objective and intended camera resolution. Set stable
   illumination, fixed gain and manual white balance. Ensure the stage is
   homed and the path between targets is clear. Allow 5 mm of travel around
   the fiducial, backlash take-up and focus travel.
2. Teach both corners of the neutral white area as image centers. Leave
   enough room for the whole sensor at every corner. On the Auto calibration
   page the last corner also sets the white height for the selected objective.
   **Set current Z** replaces just this height. **Clear Z** restores use of
   the starting height. Editing corners on the standalone flat-field page
   clears the height. **Go to XY** never changes Z.
3. Register the MR400. Center and focus the 70 µm dot, 150 µm dot and
   fine division and save XYZ for each. For the comprehensive 20× test
   place the dots toward positive X with the slide aligned to the stage.
   A single dot supports the motion checks and optical field grid.
   White and MR400 focus heights can differ. Once both heights are taught,
   retract to a safe clearance Z before starting. Between targets the stage
   travels at the highest of the starting, current and destination Z positions.
   Check clearance above clamps and along the slide. If a height is missing,
   the job uses starting Z as the fallback focus for that target.
4. Select **quick** or **full**. Quick uses a 5 × 5 white grid and normally
   eleven focus planes per field position. The comprehensive 20× test
   uses a sweep of at least ±24 µm, normally 17 planes in quick mode.
   Allow for two extra steps of Z travel below the first plane and
   backlash take-up. Full uses a 10 × 10 white grid,
   more repetitions and the objective evaluation preset's fine Z spacing.
   Dot sweeps retain the measured region at native resolution. Fixed
   frames retain the full sensor. Images and the objective report archive can consume
   tens of gigabytes. Check available storage first. If a second copy of
   the objective PNGs would leave less than 1 GiB free, packaging logs
   a warning. The original frames, graphs and PDF stay in the run folder.
5. Choose **Test only** to collect and analyze or **Test + update** to also
   save passing measurements after capture. Teaching positions always
   saves the setup immediately. Use the main Stop button to interrupt motion.
   After a stop verify the stage position before moving again.

## MR400 orientation

![MR400 slide with both division patterns on the left and the dots on the right](mr400.svg)

The [editable drawing](mr400.svg) follows the supplied slide photo with
increased contrast. The coarse ruler at left has schematic ticks.
The large circle surrounds the fine division pattern.
The two broken crosses point to the dots. The tiny graduations were
unresolved in the photo and are omitted. Use this as a visual guide only.
The same drawing appears above the MR400 registration table on the
Fiducial and Auto calibration pages. For complete round dots, the center
estimate fits the outer edge and excludes debris inside the dot.
For measured offsets see [the MR400 definition](../uscope/cal/target.py).

## Measurements

The white rectangle supplies the exposure response, flat field, usable
sensor crop and white balance. If exposure consistency fails, the job
repeats the sweep once with eight-frame averages. If only two to five
settings are well exposed, the retry halves the logarithmic spacing.
The first attempt stays in a separate folder. Both attempts use the same
pass criteria. If any channel never reaches a plateau, the automatic job
withholds the response curve. An estimated ceiling can clip highlights.
The flat field uses a compatible measured response when available and
otherwise uses the camera values directly.

A grid frame that differs substantially from
the other sites is excluded before median stacking. The log lists excluded
files and the measured shading spread on held-out sites. A persistent
defect in the same sensor location is retained. White balance uses the
accepted site nearest the center, including on even grids. If fewer than
60% of sites or fewer than six sites survive, the job skips white balance.

The job tunes a registered dot, measures objective scale, XY and Z backlash,
repeatability, Z alignment, settling and pushbroom performance and runs
objective evaluation. For scale, each pair of images uses the same
approach direction at both endpoints, with a 0.1 mm run-in. Successive
pairs alternate direction. It uses the comprehensive preset for compatible
20× registrations and a tracked dot grid otherwise. At 20×, the Z alignment
test reuses the fiducial focus and limits the sweep to ±25 µm even if the
new crop increases the field of view. The Z backlash
measurement is withheld when a peak hits a sweep boundary or the proposed
compensation reverses the configured Z approach. XY backlash
requires a fitted travel slope within 20% of unity on both axes. A scale
that disagrees with a measured nominal dot diameter by more than 5% is
flagged for review. For a passing stage scale, the comprehensive test
prefers the mean of the two 10 µm rulers when all four targets have
three valid samples at interior focus peaks and pass the objective
report's consistency checks. A discrepancy above 5% between the stage
and checked rulers blocks the scale update. The stage measurements stay
in `scale/processed.json`, with the ruler comparison in
`scale/ruler_check.json`. Settling requires a stable tail on every repeat.
Auto calibration measures this on uncorrected sensor frames, saving
grayscale TIFFs so image correction time does not inflate the result.
Pushbroom needs conclusive readout timing. Both axes must agree on field width within 10%
and be within 20% of the configured objective field width.
Scale and crop
updates are specific to the installed objective. Camera response, software
white balance and motion compensation can affect other objectives.

Missing targets skip their dependent tests. Blocked-light dark frames
and multi-objective parfocal measurements remain manual. Review results
after a run, especially if the illumination, white reference or registration
was uncertain. A repeatable image alone cannot verify a neutral target.

## Files

**Open run folder** opens the session under the configured data directory
in `cal/<microscope>/<timestamp>_auto/`. The run log and `summary.json`
show progress, skipped steps, review flags and applied keys. Each acquired
test has a folder containing its manifest and measurements. See
`report.pdf` and `report.json` for calibration results and the separate
[objective evaluation](objective_eval.md) report inside `objective_eval/`.
For experimental runs supply a new folder under `archive/` as the
`path` argument of `uscope.cal.automatic.AutoCalibrationJob`.

## Pushbroom recovery

Each pass records commanded speed, acceleration, timestamped controller
positions, and a cruise speed if enough positions remain between ramps.
A measured speed more than 15% off command disqualifies the rate from
Auto. When the readout measurement is conclusive, the speed calculation
uses the same sensor timing as scan rendering. Single-frame dot width
can also change with blur.

If the initial pushbroom test fails or needs review, a compatible 20×
ToupCam can retry at 1824 × 1216 with 8 ms exposure and gain 3000
(30×). The original attempt remains in `pushbroom_initial/`. The retry
tests 0.5–3 fields/s and restores camera controls and resolution on exit.
A successful profile applies to that camera mode. When scanning, check
the tested exposure and gain shown in Pushbroom Auto. Set those manually
and check brightness on the actual sample. The scan selects resolution
and timing but leaves exposure and gain under operator control.

## Optional native RGB registration

A completed full-sensor dot evaluation with enough usable field sites
writes `objective_eval/registration.json`. Both calibration buttons
leave registration opt-in. For an older unpacked evaluation, generate
the profile once with the first command below. Run from the repository
in the pyuscope environment.

```sh
utils/objective_eval_compensate.py fit RUN_DIRECTORY profile.json
utils/objective_eval_compensate.py apply profile.json raw.png aligned.png
utils/objective_eval_compensate.py apply profile.json plane.tif aligned.tif \
    --origin 8 8 --dz-um 6 --reference center.tif
utils/objective_eval_compensate.py focus profile.json 3000 1800
utils/objective_eval_compensate.py shift profile.json 0.1 0
```

Use single 8- or 16-bit RGB frames from the same microscope, objective,
orientation and sensor mode. A crop needs its original top-left pixel.
Resized, binned and flipped inputs invalidate the map. The example
assumes eight pixels removed on each side. The output is a new PNG or
TIFF. Acquisition metadata is retained only in the original.

The correction aligns red and blue to green and optionally translates
a stationary stack by signed stage Z minus reference Z in micrometers.
Use `--no-color` for translation alone. For textured stationary specimens,
`--reference` refines translation against the same green-channel scene
and crop, rejecting poor correlation or a shift over six pixels from the
prediction. Inspect alignment if the specimen changes with depth. Exclude
replicated border pixels from measurements. Neither procedure recovers
detail lost to defocus. The focus command estimates the relative stage
Z of best focus for a flat subject at native X and Y within the grid.
It does not move the microscope.

The shift command predicts feature displacement in native pixels from
signed stage travel in millimeters. Use it as an initial estimate for
image matching. It includes stage errors and depends on the approach
direction. Keep the independently measured ruler scale for metrology.

For pushbroom, the measured delay may include a fixed distance offset
that takes longer to traverse at low speed. A fit against reciprocal
speed needs at least four opposing pairs at distinct speeds, at least
10 ms of variation and at least 90% of variance explained. Each
qualifying tested mode then carries a delay in seconds. Otherwise the
scan uses the axis estimate when available.

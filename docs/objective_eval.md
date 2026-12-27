# Objective evaluation

Argus tab (Expert view => "Objective eval", GUI plugin
`uscope/gui_plugins/objective_eval/`) that captures a standardized set of
images of a stage micrometer slide through **one** objective so objectives
can be compared later on optical quality:

| Quality                             | Evidence captured                                              |
|-------------------------------------|----------------------------------------------------------------|
| Flatness of field (plan)            | Target moved to a grid of field positions, imaged at the center focus and swept through Z: best focus Z and sharpness per field position |
| Axial chromatic (apo)               | Per channel (R, G, B) best focus Z from the same Z sweeps       |
| Lateral chromatic (apo)             | R / B vs G sub pixel offset of the target at each field position (fixed Z) |
| Resolution / MTF                    | Slanted edge MTF50 on chrome edges of the centered target        |
| Depth of field                      | Width of the focus curve at the center                         |
| Light gathering / vignetting        | Clear glass frames at a fixed exposure: center brightness and radial falloff |
| Distortion                          | Target pixel position vs commanded stage offset over the grid, ruler tick pitch vs position |

One run = one objective. Run the tab once per objective (same slide, same
camera settings, same exposure), then compare the run directories with
`utils/objective_eval_compare.py`.

## Live setup in Advanced → Fiducial

Use **Fiducial check** to teach or revisit the MR400 positions.
**Track XYZ** is checked by default in Alignment. Click **Start tracking**
to move the stage. For a stationary view, uncheck **Track XYZ** and click
**Start capture**. Grid, Auto and MTF always use stationary capture.

The frame count and measurements update continuously. If the target leaves
the frame, stationary capture retries automatically. **Stop capture** freezes the
readings. Changing views stops capture. No images are saved by this preview.

* **Alignment** defaults to **Fiducial** for a bright dot. Select **Grid**
  for the fine MR400 grid or **Auto** to recognize either target.
  In stationary mode, hold focus and illumination steady while adjusting
  the hardware. Cyan shows the fitted reference
  geometry. Amber exaggerates the measured deviation 30×. The bullseye
  shows the median of up to five recent vectors in camera coordinates
  (+X right, +Y down). **Set zero** subtracts a reference from the
  bullseye and X/Y readout. The overlay always shows the raw deviation.
  * Grid mode fits an ideal square grid to 16 locally measured crossings,
    removing translation, rotation and uniform magnification. RMS and max
    show residual errors in camera pixels. X taper is the fitted percent
    change in column height from left to right. Y taper is the analogous
    change in row width from top to bottom.
  * Dot mode measures the radial distance from 50% to 10% of local contrast
    along 144 rays. The first angular harmonic estimates how far and in
    which direction the outer halo is displaced, in pixels. Reduce exposure
    if the dot is clipped.
  * In **Fiducial** mode, roughly center a visible bright dot and use
    manual exposure. **Z ±** sets the normal sweep amplitude in microns
    (default 6 µm). **Limit ±** sets the maximum travel in **millimeters**
    from the starting Z, including the sweep. It defaults to 0.100 mm
    and can be set up to 5 mm. For a 2 mm adjustment, allow more than
    2 mm of travel on each side. Check physical clearance over the whole
    interval before clicking **Start tracking**. The stage soft limits
    cannot sense the slide, objective or tilt table.

    The tracker measures sharpness during each upward and downward pass.
    It subtracts camera latency from frame arrival times and interpolates
    stage position. At each turnaround it allows delayed frames to arrive.
    A local quadratic fit estimates the sharpest Z. The next pass follows
    that peak, averaging nearby opposite-direction peaks to reduce timing
    and backlash errors. The live view goes in and out of focus by design.
    Sweep moves omit backlash take-up to stay inside the requested range.

    If sharpness is still increasing at an endpoint, the sweep can extend
    in that direction. Without a clear peak the sweep widens, up to the
    limit. With no visible dot it keeps sweeping the interval until stopped.
    Speed adapts from 1 to 10 mm/min. A single recognizable frame on a
    fast pass can steer the next pass but cannot establish a halo reading.

    The display shows the current Z move, the previous pass's best sharpness
    and the next half-amplitude. Each reliable peak updates the halo score
    and direction arrow. The bullseye uses up to three recent peak vectors.
    A pass without a peak or below 65% of the best sharpness clears the
    halo history. Motion blur, frame timing and backlash affect this relative
    alignment cue. The log records endpoints, valid frames and center updates.

    Each moving frame updates a filtered XY velocity request. Corrections
    start beyond 4% of the shorter image dimension and stop inside 3%,
    subject to stage resolution. The requested velocity ramps at up to
    6 µm/s² toward a maximum of 4 µm/s. The stage interpolates XY and Z
    together over the next pass, with no separate calibration moves or
    backlash take-up. Stage steps and the pause at each Z reversal can
    still be visible. The controller starts from the configured image scale
    and stage origin and estimates camera rotation from the corrections.
    If the dot disappears, the controller clears the XY request. Passes
    longer than 1.8 seconds hold XY fixed to avoid continuing on stale
    measurements. XY travel is limited to the smaller of 100 µm or 20% of
    the short image dimension per axis from the start. If observed dot
    motion disagrees with the expected XY response, **XY paused** appears
    and Z autofocus continues. A centered dot at a verified focus peak
    re-enables XY. You can also stop, recenter and restart tracking.

    **Stop capture** finishes short passes and returns to the last valid
    center when available. On long traverses it interrupts motion. Changing
    tabs, a microscope stop or a tracking fault cancels without a return move.
  * These are relative cues. A telecentric system can show little taper
    even with substantial tilt. Target errors, focus, illumination and
    aberrations can all affect the display. Compare the same feature at
    the same framing. A centered indicator alone cannot establish level.
* **MTF** measures a bright circular fiducial at current focus. Leave dark
  background around the entire dot. Fiducial check can saturate the dot
  for tracking. **Auto setup** starts capture and adjusts exposure once
  using the brightest channel inside the dot. Select **Continuous auto
  exposure** to keep adjusting as the iris changes. Both modes leave gain
  alone and exclude settling frames from the scores. Stopping capture or
  unchecking continuous mode restores the prior exposure settings. For a
  fixed-exposure comparison, use the one-time setup. **Set reference**
  takes the median of up to five recent valid frames for each channel.
  Min and Max track valid MTF50 readings per channel since **Start capture**
  or **Reset min/max**. Resetting the range keeps the reference and leaves
  capture running. **Stop capture** freezes the range. The graph shows
  normalized contrast versus cycles per camera pixel. Live measurements
  use the current streaming camera geometry before software gain, software
  white balance or flat-field correction. Check resolution and crop when
  comparing with a full-sensor objective evaluation.
* **Reflections** records a Z series at fixed XY. Focus the MR400 dot,
  disable auto exposure and select the desired planes. The six editable
  offsets (−1.500 to +2.500 mm) are examples from OBJ-035 on the VMU.
  For an iris comparison, select only +2.500 mm and record the iris
  setting in Notes. Use a second run over a blank reflective patch to
  distinguish target features from marks that stay in the camera frame.
  * Confirm physical clearance across the entire selected range before
    starting. The job checks the configured Z limits, captures a reference,
    visits offsets in increasing Z order and records a final reference at
    the original Z. Recheck focus after the return. Stopping, leaving
    the tab or a fault cancels further moves, including the return.
  * Each run creates a timestamped folder under the chosen output folder
    (default `data/reflections/` under the configured data root). It contains full-sensor
    PNGs before application processing, `manifest.json` with actual positions
    and camera settings, and a locally enhanced `contrast-preview.png`.
    Use the original PNGs for measurements. Stage offsets cannot identify
    the physical locations of internal optical surfaces.

Argus saves exposure mode, manual exposure and camera gain for the
microscope periodically and on exit. The same settings apply across tabs.
Temporary overrides during camera operations and changing readings under
auto exposure are excluded. Software gain changes the preview but cannot recover clipped camera
data.

## Comprehensive 20× test and PDF reports

In **Expert → Objective eval**, enter the installed objective's label, serial,
magnification and rated NA. Use **Run notes** for optional setup details,
observations or deviations. Review the remembered text before starting.
Notes are saved in the manifest under objective.notes, printed with each
run in both PDFs and exported as run_notes in CSV and JSON.

Select the matching 20× motion profile. For the
**Comprehensive MR400 test (20×)** use the locked slide, nominally aligned
with the stage, with the small dot toward positive X. Teach the fine division
and both dot centers on the MR400 panel. Keep the same registration when
swapping objectives. Verify XY clearance over the slide and focus the 70 µm
dot manually before starting. Verify the displayed Z range including the
two-step preload below the sweep. By default the preset ignores saved Z.

On a tilted fixture, **Use taught relative Z for MR400 rulers and large dot**
shifts the auxiliary sweeps by the saved focus differences from the small dot.
Focus and teach all three points with one lens. Re-teach after moving or
leveling the slide. Confirm the displayed offsets and clearance along the
entire travel path before enabling this option each session. Stage travel
limits cannot detect collisions. The current small-dot focus anchors every
run, so changing objectives does not reuse an absolute focus height.

**Unprocessed full sensor (maximum resolution)** is on by default. The job
requests the largest advertised mode, temporarily disables the normal crop,
checks incoming dimensions and saves complete frames, including Z sweeps.
It bypasses pyuscope scaling, gain, white balance and flat-field correction.
The camera may still demosaic, sharpen or change tone and color. RGB capture
does not imply Bayer data. Check brightness and fix camera exposure and
white balance at the intended resolution. Uncheck to use the normal processed
path. The job restores the previous resolution and crop on exit.
Use the same camera mode, exposure, white balance, illumination and stage
reference across runs. Keep the 70 µm dot entirely in view.

The preset combines these steps in one run directory.

1. Capture reference frames, probe stage direction, center the small dot, then
   sweep a 3 × 3 field with a repeat center visit and motion-gated triplets.
2. Transfer the measured XY correction to the other targets. The MR400
   offsets in `suite.locations` assume a nearly aligned slide at 20×.
   On a wide sensor the stationary stack looks for four lines per axis
   near DIV 0.01 mm in a roughly 200 µm window, shifting it to isolate four
   of five lines when needed. Ruler analysis uses a roughly 210 µm window. Failed geometry or insufficient
   coverage leaves this check unavailable without discarding the dot results.
   The comprehensive preset allows four attempts at a given Z. The standalone
   stationary preset defaults to two. Scripts may set `stationary_attempts`
   from one to five. Rejected frames remain in the acquisition manifest.
3. Visit both fine rulers and both dots. Record three frames at seven
   levels spanning the configured Z range per target. Fit nominal 10 µm
   divisions, check both nominal diameters and use the grid pitch as a
   consistency check. The report flags best levels at a sweep boundary.
4. Where available, capture three triplets at 0.6×, 1× and 1.5× the starting
   exposure at the small dot. Restore the original exposure. The exposure
   controls are diagnostic and do not replace primary MTF measurements.
5. Optionally enable **Include 5 × 5 saved flat-field rectangle** after
   teaching both image-center corners in Calibrate → Flat field. Check the
   complete travel path at the reference Z. The test samples this rectangle
   at the run camera settings and crop. It measures shading repeatability
   and screens for persistent dips. It does not install a flat-field table.

Successful capture returns to the origin at the reference Z. Stop never
issues a return move. The stationary-only preset remains Z-only. Allow
extra time at the end for image analysis, PDF creation and XZ compression.

### Outputs

Each job that creates a run directory writes **report.pdf**. A failed or
stopped acquisition gets a status page. A successful analysis also writes
`report.csv`, `report.json`, `report-graphs/`, `analysis.json` and
`diagnostics.json`. Check the warnings and frame counts. The CSV uses one
row per run. Full curves and controls are in JSON. Existing captures stay
unchanged when regenerating reports. Use `--force` if images were replaced.

Each individual or comparison PDF export also writes a sibling archive
named `<output-directory>.tar.xz`. It contains the complete output directory
under its original name. The default individual archive includes all
acquisitions, including rejected frames. A comparison archive includes the
comparison outputs only. Source runs remain separate. With `-o`, choose a
dedicated directory because everything already in it will also be archived.
Rebuilding replaces the archive only after compression succeeds. Failed and
stopped runs include their status PDF and any partial data. Allow space for
roughly another copy of the run because the PNGs are already compressed.
Use a trailing slash in shell globs to select directories only.

The first comparison page groups field medians, center and repeat results,
the lowest measured site, available corner median, and NA estimates. For
each run, check **Measurement conditions** for recorded settings and the
full warnings. **Resolution** shows the center response and MTF50 through
focus where available. Response plots use the median of accepted sector
curves through Nyquist. The numerical MTF50 is the median of the sector
crossings. The methods appendix describes the calculations and limitations.

```sh
# Compare finished directories with the reference first
utils/objective_eval_report.py REF_RUN OTHER_RUN THIRD_RUN

# Generate or rebuild an individual PDF from a run on disk
utils/objective_eval_report.py --individual RUN

# Earlier acquisitions with separate stationary and scale data
utils/objective_eval_report.py REF_RUN OTHER_RUN --supplements runs.json
```

The comparison directory contains `comparison.pdf`, `comparison-graphs/` with PNG
figures, `comparison.csv` and `comparison.json`. The comparison table, charts and image
evidence show the complete input set together. Numbers follow input order,
with 01 as the reference. The key under the table and charts maps numbers
to objectives. Comparison pages widen as needed. Individual pages stay A4.
Each dot report has a **Measurement coverage** page with counts by metric
and reasons for missing or partial fits. In the comparison, XY means a
different starting position, REG a setup mismatch, REF insufficient reference
or paired data, MOT unstable captures, Z inadequate focus coverage and FIT
a failed fit. A dash or N/A means unavailable. See `field_issues` in the
CSV and JSON exports for the site details.

Links in the optional supplements file use the campaign schema
below. Only exact run paths with a matching serial can be linked. An
unserialized repeat grid must record the same objective label and
`config.parent_run_id` equal to the source run ID. A
supplemental `rated_na` can record a rating disclosed after a blind run.
A conflicting rating is rejected. Prior manually linked ruler scales must
be checked for camera compatibility. Current comprehensive runs need no
supplements. The original `objective_eval_compare.py` still produces the
plain-text and CSV tables.

### Diagnostic interpretation

- Circular MTF50 uses the selected focus frame at each accepted site.
  Peak MTF50 maximizes over Z as a sensitivity check. A difference may
  indicate focus-selection bias. The latter measurement can favor noise.
- Red, green and blue circular MTF50 use the same gray-selected frame
  at each site. Each channel gets its own dot fit. The run summary gives
  the center and the median across available sites for each channel,
  excluding the return visit. Missing fits are omitted per channel. The
  comparison table lists field medians in cycles/pixel. Physical values
  require a validated scale. Per-site values are in diagnostics.json.
  These are camera channels with overlapping spectral responses. They
  are not monochromatic measurements or independently refocused results.
- Opposing dot arcs measure focus in X and Y using second differences.
  Each fit needs adequate Z coverage and samples on both sides of
  its peak. The coverage page flags splits based on partial curves. The independent green-channel result reduces sensitivity to
  interchannel registration. Crosshair split is the difference of the
  vertical and horizontal line medians after fitting and removing a plane.
- Red minus blue shifts come from fitting the first angular harmonic to
  the dot's half-height contours. Ruler phase gives a separate estimate.
  These differ from the radial phase-correlation statistic in the older
  field table. Check color stability across the exposure bracket.
- The texture test compares each dot interior with the median of the other
  aligned sites, then with a 40 px displaced control. It needs four
  sufficiently large dots. It cannot assign dirt to a specific surface.
- Estimated NA is the arithmetic mean of the unrounded MTF and focus-width
  proxies from matched 3 × 3 field sites. Both proxies must be available.
  NA error equals estimated NA minus rated NA. Percentage error divides
  this difference by the rating and multiplies by 100. Without a rating,
  both error fields stay blank. The reference sets the scale. Its NA error is N/A in the PDF,
  blank in CSV and null in JSON. These estimates describe system performance.
  They do not directly measure aperture. Effective magnification assumes the
  reference magnification. The camera footprint is not a field number.
  Missing distortion fits stay blank. Directional splits and color shifts
  warrant a reseating or controlled rotation test before blaming the lens.

## Locked MR400 campaign

### Stationary grid for 20× objectives

Start here if XY motion is unreliable. Use the square grid beside the fine
divisions. Keep the slide fixed. Set the active objective, identity, manual
exposure and gain. Use the same camera processing and exposure for all
comparisons. Changing exposure alone can change both measured edge sharpness
and apparent dot size.

1. With MR400 selected, focus by hand and frame four complete bright vertical
   lines crossed by four horizontal lines. Leave about one fifth of a grid
   interval as margin around them. Fine ruler marks outside the grid are OK.
   This detector targets a nearly axis-aligned, high contrast lattice.
2. Select **MR400 stationary grid**. Check the displayed Z step, range and
   working clearance, including the stage's backlash travel. Select **Start**.
   The job checks the visible grid before any move. It ignores taught XYZ
   positions and does one ascending Z sweep at the current XY. It returns to
   the starting Z on normal completion. Stop does not request a return move.
3. Use `utils/objective_eval_compare.py RUN --out DIR --plot` for a map
   of best focus in camera coordinates and residuals after plane removal.
   Repeat without moving XY to estimate repeatability. Reframe by one grid
   interval and repeat to see whether anomalies follow the slide.

At each Z, the job waits at least 1.5 s after the move and records a
triplet. It refits all 16 intersections on every frame. If detection fails,
any intersection moves beyond the chosen limit, or the median edge energy
varies by more than 50% of its median, the job retries the triplet once.
Rejected images stay in the run. The job needs at least five and at least
75% of the planned Z levels. Check the failure reason and recenter the
sweep if the peak is unbracketed or a neighbor is missing.

Each of the 24 line segments supplies two local measurements. The score is
the squared first difference summed across a smoothed mean line profile.
A three-point quadratic estimates each local peak. The report requires
at least 36 of 48 local fits and retains the measured focus range, plane
slopes in µm per grid interval and residuals. These local estimates share
frames. Sub-step fit precision does not establish the accuracy of the Z
axis. The plane includes slide, sensor and objective alignment. Inspect it
before using the detrended map. A stationary stack gives relative focus
across the field. Use a dot run separately for circular-edge MTF50.

### Cross-check scale without changing calibration

Capture full-resolution, similarly focused frames of each fine ruler and
each complete dot at the same settings. Use at least ten consecutive bright
ticks across the middle third of each ruler image. X means the ticks are
spaced along image X (vertical lines). Use the Y ruler only when it also
has 10 µm divisions. Avoid averaging across objectives or different crops
that have been resized.

```sh
python utils/objective_eval_scale.py --ruler-x x*.png --ruler-y y*.png \
    --grid grid.png --dot70 small.png --dot150 large.png > scale.json
```

The utility measures pitch perpendicular to the ticks and gives each axis
equal weight after taking the median per target. It reports an inferred grid
pitch in µm, assuming the two 10 µm rulers. Nominal dot diameters test
consistency. The utility withholds the checked scalar and exits nonzero on
missing checks, failed detections or disagreements above 1%. This is a
screening threshold. It does not establish traceability or the manufacturer's
tolerance. Use images from the same camera and objective and inspect the
individual fits before changing any calibration manually.

### Circular fiducial campaign

Leave the slide square to the stage. For an initial comparison of 20× objectives:

1. Enable **File → Expert view** and open **Advanced → Objective eval**.
   Select the installed objective in Argus. Use **Fill from Argus objective**,
   check NA and magnification, and enter a unique label and serial. Recheck
   these after each swap. The job uses the selected objective for field size
   and autofocus. It cannot identify a physically installed objective.
2. Select MR400 and use **MR400 dot preset** in Sequence. It selects the
   70 µm bright dot, manual focus, center frames and a 3×3 grid. Other slide
   features and clear glass are off. For a quick repeatability check use
   Grid 1 for two sweeps at the same XY. A 150 µm dot also works if fully
   visible. With tracking on, **Go to** beside Primary feature and the job
   use saved XY and current Z. The individual calibration table row buttons
   still move all saved axes including Z.
3. Check clearance after each objective change. Center and focus the dot by
   hand and teach it with **Set to current** if needed. Leave dark background
   around the whole disk. Turn off auto exposure and avoid saturated pixels.
   Keep resolution, processing, gain and illumination consistent. Confirm the
   planned travel including two extra Z steps below the sweep for approach.
4. Press **Start**. After moving to the taught XY the job checks the observed
   diameter against the selected dot and the configured field of view. A gross
   mismatch stops the run before autofocus or stage probes. Saturation produces
   a warning. For a grid larger than 1×1 the job probes local X and Y
   motion, recenters the dot and reduces the requested extent if needed to
   keep the disk and its measurement margin within the frame and observed
   illumination boundary. The fitted ellipse centers determine stage direction
   and the per-run scale used for positioning. The reported probe scales are
   checks only. The comprehensive report uses independently checked rulers for lp/mm.
   Neither taught positions nor calibration values are updated.
5. Compare runs with the command below. Check the center focus shift, failed
   retries and missing sites before interpreting field curvature. Repeat weak
   sites or runs when the shifts are comparable to the differences of interest.

```sh
uv run python utils/objective_eval_compare.py RUN1 RUN2 --detail --plot --out comparison
```

The preset respects the stage Z increment. At NA 0.42 with 1.25 µm steps it
requests ±10 µm and estimates 543 saved frames before retries. An odd grid
starts at center and ends with an independent center sweep. Fixed and sweep
images are taken in triplets. The maximum pairwise displacement of fitted
centers must be at most **Max motion** (default 5 pixels). A lost dot,
excess motion or a focus score span above 50% of the triplet median
triggers a retry after a half-second pause. **Stability timeout (s)**
(`stability_timeout_s`, default 30, range 0–300) gives each grid visit
an extra retry budget after those two attempts. It is shared by the fixed
frame, all Z levels and any repeat sweep at that site. The return to center
is a separate visit. Zero restores the original two attempts per capture.
Extra waits increase from one second to three seconds. The budget counts
extra waits, capture and saving time. A triplet already underway can finish.
The stopwatch does not limit the normal acquisition or full sweep retry.
The median focus frame from a passing triplet enters the analysis. All triplet frames are saved, including rejected
ones (`step=burst` for unselected frames, `source_step` identifies the visit).
A failed Z retry omits that sample. A usable sweep needs at least five
distinct positions, at least 75% of the planned positions (13 of 17 in
the preset) and both immediate Z neighbors of the sampled maximum. Width
requires both half-height crossings. If a crossing is missing, a strict
local peak with a fitted vertex between its neighbors can still support
focus position, MTF, drift and directional split. Width stays blank. Check
the coverage page and the curves before interpreting partial results.
Verify Z clearance before widening a sweep. The job never extends travel
in response to a partial fit.

**Reacquire incomplete sweeps once** is enabled by the dot preset. Reselect
the preset or check the box when loading an older configuration. If the
fixed frame exhausts its retries, the focus peak fails review or its width
is missing, the stage returns to the starting Z, waits one second and
repeats the entire site once at the same XY. If the first pass had a usable
peak and the repeat still lacks a width, the first pass stays selected.
Frames from the unused pass stay on disk as `step=superseded`. Analysis
never combines samples across passes.
The return visit uses `step=center_repeat` and never counts twice in field
statistics. If either center sweep fails review, the drift estimate is
omitted. Motion checks can miss blur within an exposure or gradual drift.

The grid in this preset describes stage positions of a single dot. The
MR400's etched grid and ruler are separate features. The general sequence
can check ruler spacing in other-target frames. It does not yet fit 2D grid
intersections or measure focus at several intersections in one Z stack.

**Circular MTF50** is experimental. It uses the fitted ellipse to assign
native pixels to quarter-pixel radial distance bins in 16 sectors. The
reported median needs a diameter of at least 80 pixels and at least eight
usable sectors. Compare like targets and camera modes. Start-frame values
are separate from the circular estimate on the strongest sampled focus frame
and its repeat. In the detail table, Circ50 is in cycles/pixel and Excluded
counts omitted Z steps. A dash indicates missing data.

## General sequence

1. File => Expert view, open the Advanced => Objective eval tab.
2. Select the objective in Argus as usual (the run records the pyuscope
   objective config). Fill in the identity box: label (free text, ex
   "Mitutoyo M Plan Apo 5x"), optional serial, NA, magnification, notes.
   NA / magnification default from the pyuscope objective when it has them.
3. Camera: turn auto exposure off and pick an exposure that doesn't clip on
   chrome / glass. **Use the same exposure for every objective you want to
   compare on brightness.** The tab shows the current exposure; the job also
   holds the camera's own auto exposure off while it runs.
4. Slide: the MR400 style slide features are the calibration target
   positions already used by the Calibrate tab (`uscope/cal/target.py`,
   stored per unit in the calibration store). Jog to each feature, click
   "Set to current". Only the primary target is required. For straight-edge MTF
   use an edge 3 to 8° off the camera axes.
   For a fixed square slide use circular MTF as described above.
5. Pick the primary target (default: DIV 0.01 mm, the small scale in the
   circle: dense edges over a small area, so it fits in the field at every
   grid position). Go to it, focus (Autofocus button or jog Z).
6. Configure the sequence if needed (grid, Z sweep range / step, steps to
   run) and Start. The job runs in the background (ScriptJob); the main STOP
   button or the tab's Stop button aborts it. Progress, the job log and live
   metrics show in the tab, summaries also go to the main log.
7. Change objective, re-select it in Argus, repeat from step 2. Check the saved
   Z and clearance before using the general sequence.
   It can move to the saved Z before autofocus.

The job refuses to start while a panorama scan runs or Argus is busy
(snapshot / minimap explore), like Calibrate.

## Capture sequence

The following describes the general sequence with dot tracking off.
Steps are individually selectable. All stage moves go through
`ScriptJob.move_absolute()` (motion checks, soft limits) and images through
`ScriptJob.image_captured()` (settling via kinematics). Order:

1. **setup**: go to the primary target (saved XY, current Z if the target
   has no Z), autofocus with the existing autofocus, record the reference
   focus `z0` and the origin. Captures: none.
2. **center**: `center_n` frames (default 3) at the center, z0. Full frame,
   lossless. Used for MTF, lateral color at the center, repeatability.
3. **targets**: for every other feature with a saved XY: move there,
   autofocus, one full frame. Gives the ruler (distortion along a line, scale
   check), fiducials (dot size / shape), each at its own best focus.
   Returns to the primary target afterwards.
4. **grid** (field flatness, curvature, lateral / axial color, distortion):
   a `grid_n x grid_n` grid (default 3) of field positions spanning
   `grid_extent` (default 0.8) of the half field, i.e. the target feature is
   moved by the stage to the center, the four edges and the four corners
   of the frame. Keep `grid_n` odd so the grid has a center position: the
   center vs corner and depth of field summaries need it. Field position (fx, fy) in [-1, 1] maps to a stage offset of
   (fx * grid_extent * x_view / 2, fy * grid_extent * y_view / 2) mm using
   the objective's field of view. Per position:
   * one full frame at z0 (fixed focus: field flatness, lateral color,
     distortion). The feature's pixel location is found (highest local
     contrast block) and recorded; the first grid move also establishes the
     stage to image direction sign, recorded in the manifest.
   * **z sweep**: z0 ± `z_range_um` in `z_step_um` steps (default ±60 µm,
     6 µm: ~21 frames, sized for a 5x / 0.14 NA objective whose depth of
     field is ~30 µm). Moves always run from low to high Z after a
     pre-move below the range so backlash is taken up in one direction.
     Sweep ROI (`sweep_crop`) limits the focus calculation around the
     located feature. In processed mode it also limits stored sweep images.
     The manifest records the analysis rectangle.
   A live focus score per frame and the fitted best Z / curve width per
   position show in the tab.
5. **clear** (brightness / vignetting): move to clear glass: a taught
   "clear" position (tab, cached per microscope serial) or the primary
   target plus `clear_offset_mm` (default 0, +3 mm: off the row of
   features). `clear_n` full frames (default 3) at z0 and the fixed
   exposure. The job warns if the frame doesn't look featureless.
6. Return to the origin, restore the camera's auto exposure state.

Full-sensor mode stores lossless PNGs. Reserve space for every frame plus
the sibling archive. On the LIP-X1 with a BigEye10000KPA and OBJ-035,
a trial used 3704 × 2778 RGB, 76 ms exposure, minimum gain, fixed camera
white balance, 0.78 grid extent, 0.18 sweep ROI, ±12 µm at 1.5 µm steps and
0.55 s extra settling. This took about 16 minutes for 688 frames before
report generation and about 5.8 GiB plus the archive. Check the histogram, burst motion and focus curves before
reusing these settings on another system.

### Reading the usable field

The first dot frame provides a background signal reference just outside the
dot. Across 360 directions the estimator requires three adjacent radial samples
below half that level in three neighboring directions. The reported diameter
is twice the shortest observed crossing radius. Directions ending at the
sensor remain unmeasured. With no crossing the diameter stays unavailable.
At preflight the job checks for saturated pixels within the disk. Even a
small saturated target can occupy little of the sensor. The grid keeps the dot radius, centering error and a 28 px margin inside the
observed limit. The rectangular frame can restrict the grid further.

The report separates illuminated area, the largest centered circle within the
frame and observed boundary, and the distance between the most widely
separated accepted MTF sites. The projected diameter at the sensor requires a
known pixel pitch at native resolution. Object-space field sizes can be
provisional if both rulers agree but a separate scale check fails. Such a
result still withholds calibrated MTF and derived NA. Background signal
includes illumination, camera response and the target. Inspect the outer
MTF values at local focus before deciding how much field to use. Compare
with the center-focus series, which shows the same sampled Z across sites.
A missing or rejected level is never interpolated to fill that series.

## Combined acquisitions

For a combined run, use the top-level directory for both individual and
comparison reports. Its manifest lists all frames, including frames in
`crosshair/images/`. The nested `crosshair/manifest.json` and
`original-manifest.json` record the two original acquisitions. The active
crosshair sweep uses its own `stationary_config` for Z coverage and motion
limits. A rejected earlier sweep stays in the capture list under
`superseded_stationary` and `superseded_reference`.

For older objectives, `imported_measurements` holds the previously linked
scale results and rated NA with the objective serial. The combined runs
can be compared directly without `--supplements`.

## Output

Runs and comparisons share `<data dir>/objective_eval/`.

- `<UTC timestamp>_objective-eval_<label slug>/` for GUI runs
- `<UTC timestamp>_objective-compare_<flavor>/` for multi-run PDF exports
- `experiments/` for manually organized acquisition trials and supporting files

Directory timestamps use UTC `YYYY-MM-DD_HH-MM-SS`, matching calibration
sessions. Log entries use local `YYYY-MM-DD HH:MM:SS.sss`, matching the
Argus console.

Each run stores the microscope model and serial in `manifest.json` under
`microscope.model` and `microscope.serial`. The comparison CLI uses the
reference run's data directory for this layout.
For other input layouts it uses `PYUSCOPE_DATA_DIR` (default `data`).
The comparison flavor defaults to objective serials or labels. Use
`--flavor NAME` to choose a suffix or `-o DIR` to override the comparison destination. Individual reports
default to the run directory. A typical run contains these files.

```
report.pdf         individual objective report
manifest.json      run metadata and capture records, updated after each capture
log.txt            job log
images/            center_00.png, target_div_0p1mm.png,
                   grid_x0y2_fixed.png, grid_x0y2_z07.png, clear_00.png
analysis.json      written by the compare script (cached per run analysis)
```

`manifest.json` (schema_version 1):

```
kind: "objective_eval", run_id, status: ok | aborted | failed, started_at,
finished_at, seconds (UTC ISO times)
pyuscope: version.get_meta() (tag, githash, dirty, description)
microscope: {model, serial}
objective:
  label, serial, na, magnification, notes          user entered
  pyuscope: {name, vendor, model, series, magnification, na, um_per_pixel,
             x_view, y_view}                        active Argus objective
imager: width, height, native_width, native_height, crop, pixel_format,
  videoflip_method, frames_flip_method, capture_format, bit_depth,
  bayer_pattern, exposure (camera units, usually µs), auto_exposure,
  camera_auto_exposure (held off), properties (all display properties),
  white_balance_gains, software_gain
motion: backlash, backlash_compensation, epsilon
slide: {target, label, points: {point: {label, pitch_mm, diameter_mm}},
        positions: {point: {x, y, z}}}             taught positions
config: the sequence configuration (sequence.DEFAULT_CONFIG plus
  autofocus: bool)
origin: stage position at start
z0: reference focus (mm)
field: {image_dx_per_stage_dx, image_dy_per_stage_dy}  ±1, from the grid
captures: [ {fn, step, when, pos: {x, y, z}, dz, exposure,
             target, field: [fx, fy], grid: [ix, iy], sweep_i,
             roi: [x, y, w, h] | null, feature_px: [x, y] | null,
             focus_score, focus_score_norm} ]
results: live metrics: per grid position {best_z, best_dz, peak, width_um},
  center_vs_corners_um, ...
```

Everything a post processing script needs is in the manifest: no file name
parsing. Positions are stage mm, dz is relative to z0 (µm are only used
in the UI).

## Live (tab) vs post processing

The tab computes only what's cheap on the capture thread:
focus score (normalized Laplacian variance) per frame, best Z / curve width
per grid position by quadratic peak fit, center vs corner Δz. Everything
else (MTF, lateral color, vignetting, distortion, per channel focus, run to
run comparison) is `utils/objective_eval_compare.py run1 run2 ...`, which
uses the same Qt free modules in `uscope/objective_eval/`:

* `analysis.py`: focus score, focus curve fit (peak, width), feature
  location, channel offsets (phase correlation), vignetting profile,
  slanted edge MTF50, distortion fit
* `run.py`: run directory / manifest reader and writer
* `sequence.py`: capture plan from a config (grid positions, Z list)
* `job.py`: the ScriptJob
* `compare.py`: per run analysis and the N run comparison tables

## Lensfun considerations

lensfun models a lens with a distortion model (ptlens / poly3), TCA (per
channel linear scale) and vignetting (pa: 1 + k1 r² + k2 r⁴ + k3 r⁶)
against the image half diagonal. Everything needed to fit those is in a
run: clear glass frames (vignetting), the grid with located feature
positions vs commanded stage offsets and the ruler frame (distortion), and
the per field position channel offsets (TCA). `compare.py` fits the three
models per run and writes them to `analysis.json` under `lensfun` in
lensfun's parameterization (poly3 k1, tca kr / kb, vignetting k1..k3) with
the sensor geometry (pixel size from um_per_pixel / magnification, image
size), so a lensfun XML `<lens>` entry can be generated. No correction is
applied anywhere in pyuscope by this work: the imagep pipeline would be the
place for that later (a flat field from the clear frames is already covered
by the flat field calibration).

## Registering a uniform target

In **Calibrate → Flat field**, jog to the lower left and upper right of the
usable area. Choose **Set to current** for each. Each recorded XY is the
center of a valid full image, including at the corners. Allow enough margin
for the largest uncropped field you intend to use. The full sensor can see
beyond the normal preview crop. Registration is per microscope, independent
of the MR400 and the objective. Recheck it after moving the target, changing
the coordinate system or switching to a wider field. **Go to XY** leaves Z
unchanged. **Clear** removes one point.

Select **Use saved rectangle** for a 5 × 5 Quick or 10 × 10 Full grid
including those centers. The upper right must have larger X and Y. Check
the path to the target and the current focus height before running. If
enabled, exposure adjustment is made at the center. The run records the
bounds and each commanded XY. Without this option, the usual grid starts
from the current position with 70% field steps.

In **Objective eval**, enable the clear step and choose **Use flat-field
center** to use the midpoint for the brightness and vignetting frames.
This is an explicit choice for that step. Confirm that the midpoint is
uniform and safe at the primary target's focus Z. For comparison of
illumination across objectives, hold exposure, gain and lamp output fixed
and record whether correction was enabled. Preserve uncorrected frames
before applying any gain map.

## Measurement coverage and next experiments

| Quantity | Interpretation |
|---|---|
| NA | A known reference and comparable lighting allow an approximate inference from relative MTF and focus width. Direct measurement would require calibrated pupil or angular data. |
| Magnification | Rulers measure object-space µm per output pixel. Magnification ratios follow from inverse scale ratios with identical imaging geometry. Absolute optical magnification needs the sensor sampling and relay geometry. |
| Distortion | The moving grid supports a radial fit and the rulers measure pitch variation. Stage errors bias the former. Stationary grid residuals test local geometry but do not give a full distortion map. |
| Field number | The measured field is limited by the imaged crop. Establish an acceptable sharpness and illumination threshold and image far enough out to see the usable image-circle boundary, with calibrated relay magnification. |
| MTF | Slanted edges and circular edge MTF50 characterize the imaging chain. A flat-field image alone has no suitable edge. |
| Parfocality | Calibrate → Parfocality measures Z offsets relative to the active reference. For a drifting rig, repeat the reference after the test and interpolate the reference Z in time. Absolute working distance also needs a mechanical datum. |
| Defects | The gain map and raw frames can expose nonuniformity. Automated scratch, dust and occlusion classification is not implemented. |

### Reflective target diagnostic

Start with a uniform flat and a clean, unpatterned reflective patch on the
MR400 under reflected illumination. Use unsaturated manual exposures and
record the illumination settings separately for the two surfaces. At three
or more separated XY positions, keep the same camera geometry, record a
focus bracket within verified clearance and repeat a reference position.
Compare the frames both in sensor coordinates and registered to the target.

* Target marks move with XY and usually peak near the target's plane.
* Features fixed in camera coordinates across XY may arise in the optics,
  sensor, illumination or processing. Repeat with a reference objective.
  If the feature changes with the objective, test repeatability after
  remounting before attributing it to that lens.
* Compare specular reflections with the diffuse flat. A reflective surface
  can reveal illumination structure, flare and ghosts. Vary the lighting
  direction or aperture, if available, to test which features follow the
  illumination. A bright reflection alone cannot identify a damaged surface.
* Compare contrast versus Z for candidate marks. A focus peak localizes a
  conjugate plane in the image. It does not uniquely identify an internal
  optical surface. Keep raw frames and matched dark frames for this work.

### Comparing multiple objectives offline

Use one row per acquisition in a JSON file. Paths are relative to that
file. The first dot run supplies the reference magnification and NA.
Both the stationary grid directory and the scale report are optional.

```json
[
  {"serial":"OBJ-035","dot":"ref-dot","grid":"ref-grid","scale":"ref-scale.json"},
  {"serial":"OBJ-041","dot":"test-dot","grid":"test-grid","scale":"test-scale.json"}
]
```

```sh
utils/objective_eval_campaign.py runs.json --csv > comparison.csv
utils/objective_eval_campaign.py runs.json > comparison.json
```

Use `--serial OBJ-035` with `utils/objective_eval_scale.py` when creating
the scale report. Older reports without a serial require manual association.
Make sure the ruler images used the same camera mode as the dot capture.
A report with scale warnings cannot supply physical MTF or magnification.
Field width and height use the two individual ruler scales and the saved
crop. These describe camera coverage only.

Use matched 3×3 dot acquisitions with locked exposure. The campaign
checks the microscope, motion settings, imager, target, grid extent and
sampling step. Different starting XY coordinates are permitted for NA
only when both MR400 runs have a measured 70 µm dot check, a center and
a successful XY probe. A shifted start still withholds the provisional
parfocal delta. Each column reports its own valid-site medians. Each NA
proxy independently requires five shared measurements including center.
The MTF proxy requires both ruler scales. The combined estimate and
error require both proxies. Multiply the reference NA by the median paired ratio
of physical MTF50, or by the median square root of the reference/test
focus-width ratio. Optical transfer, motion and processing all affect these
estimates. They are diagnostic and never written to the objective database.

The provisional parfocal delta subtracts the reference mean center Z from
the test mean center Z, averaging the first and return visits in each run.
Missing visits leave the cell empty. The separate stationary-grid delta
requires starting positions less than 25 µm apart. Keep stage coordinates
and target mounting unchanged. Bracket a swap with a second reference run
to check for slow drift. A return visit alone cannot measure drift between
objectives.

During initial dot probing a quiet triplet can pass immediately. Following
motion, two consecutive triplets must pass together within five attempts
at the same position. A second missing-dot attempt stops probing. The
individual measurement bursts retain their original retry limits.

### Flat-field repeatability

The flat-field result includes a shading check for grids with at least
three sites per checkerboard half. Each frame is reduced to roughly
16-pixel cells, normalized by its median and divided by the median field
from the opposite half. Reported spread is the median across frames of
100 × (P90 − P10) / P50. This checks broad shading before dark subtraction
or camera response correction. Validate an actual gain table on fresh
positions when possible.

The local dip screen searches the interior of the median flat, excluding
a 60-pixel border. It compares a 7-pixel-radius disk with a 15–25 pixel
annulus on each frame. A median dip of at least 2% present in at least
90% of captures is reported with full-frame XY pixels. This is an exploratory
screen for one candidate. Confirm at the same pixels on an independent grid
and with a different objective before assigning a cause. Subtract the crop
offset when comparing to cropped captures in the same orientation.

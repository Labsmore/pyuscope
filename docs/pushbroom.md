# Pushbroom panoramas

In **Panorama → Scan options**, turn on **Pushbroom** to image while
moving along a row or column. Leave it off for stop-and-snap.
The Wafer page shares these options with XY2P and XY3P. Batch jobs keep
the settings in effect when added.

1. Check the objective, field of view, focus and camera resolution.
   Placement depends on the field width being accurate.
2. Turn off HDR, focus stacking and image stabilization. Use processed
   8-bit RGB. Set a short exposure and keep it fixed across the scan.
3. Start at **0.5 fields/s**. Compare a small region against a stationary
   capture at full zoom before scanning a large area. Faster sweeps can
   smear features and make consecutive frames harder to register. Approximate
   blur in pixels is exposure in seconds times fields per second times
   the cropped width for X or height for Y.
4. Choose **Y · Columns** to take narrow horizontal strips or **X · Rows**
   to take vertical strips. Y is the LIP-VM2 default. For Y, the lower
   left and upper left corners must have equal X and Z. For X, the lower
   left and lower right must have equal Y and Z. Focus can vary between
   passes.
   Corner autofocus is disabled. Focus the sample before starting.
5. Use the ordinary scan and post-processing controls. Check the scan log
   for frame counts and placement warnings. If coverage has a gap or
   too many frame shifts disagree with the stage, the scanner repeats that
   section once at half speed. If placement fails twice, a wafer scan
   recaptures the section as stationary tiles. Other scans stop. Camera
   and motion errors always stop the scan.

## Calibrating Auto with an MR400

1. Select the installed objective and the camera mode you plan to scan
   with. Verify field of view first. Set a short manual exposure and
   focus on the center of an isolated MR400 disk. Prefer the 0.15 mm
   disk. The 0.07 mm disk also works if it is large enough to resolve.
2. Leave at least 5 mm of clear travel in each direction along X and Y,
   plus room for backlash compensation. The stage will move at scan speed.
3. Open **Advanced → Calibrate → Pushbroom performance**. Quick tests
   each speed in both directions on each axis. The longer test repeats
   this three times. The routine compares the shape of the dot at rest
   and in motion, then returns to the starting point.
4. Review the results and choose **Apply results**. Under **Panorama →
   Scan options**, enable **Pushbroom** and **Auto**. Uncheck Auto
   for manual axis, speed and direction controls.

| Level | Target |
| --- | --- |
| 1 | Fastest measured usable speed |
| 2 | Fast, with more margin for tracking errors |
| 3 | Balanced speed and detail, the initial setting |
| 4 | Fine detail, one direction |
| 5 | High quality, one direction and longer continuous swaths |

Auto selects a calibrated camera resolution and stream encoding as well
as sweep settings. To add choices, turn Auto off, select another camera
resolution and stream in **Video**, then run and apply the calibration
again. Auto prefers profiles for the active objective. Levels 1–3 favor
measured speed, level 4 favors more pixels and then speed, and level 5
favors more pixels and then uncompressed input. With the measured HY-800B
5X profiles this gives 720p MJPEG, 1080p MJPEG and 1080p YUYV respectively.
The existing crop still applies. With one compatible profile, all five
levels use its stream.

Release the slider to switch the live preview. Turning Auto or Pushbroom
off restores the previous stream. Selecting another camera mode manually
leaves Auto. Each queued scan recalls its own stream and timing.

The first three levels alternate directions when the reverse passes
also track well. The slider uses tested speeds, so a limited camera or
stage may give the same speed at adjacent levels. Longer swaths reduce
the number of independently positioned sections on hard-to-stitch
samples. Memory, stage alignment and the scan shape limit their length.

The yellow message identifies a borrowed objective profile. You may
still scan, but recalibrate for best results. Changing sensor resolution,
stream encoding (YUYV or MJPEG), pixel format or image flip requires a
compatible calibration. Each
queued scan records the resolved settings. Recheck the result if you
change exposure, focus or lighting significantly.

Calibration checks the frame rate before it picks a test range. On the
HY-800B, uncompressed 1080p delivered only 5 frames/s in one test.
Its measured readout took about 190 ms. At 720p MJPEG the readout took
about 16 ms. In that setup, MJPEG is preferable for fast sweeps. A short
exposure limits blur but does not eliminate rolling distortion.

Calibration times the dot crossing its original position in both
directions relative to stage feedback. This estimates frame arrival
delay separately from the time to read the sensor. On a mostly blank
field, expect more placement uncertainty because stage feedback must
bridge the gaps between visible features.

The reference image and per-frame measurements are in the calibration
session under `data/cal`. The processed results include tracking residuals,
edge broadening and signed readout timing in displayed image coordinates.
“Global-like” means no measurable rolling distortion at these speeds.
A fast rolling shutter can give the same result. An inconclusive
measurement leaves the configured timing in effect. Confirm performance
on a small patterned scan before relying on the presets for a large job.

## Faster bidirectional scans

Enable **Bidirectional** to alternate direction after each row or column.
The first pass follows the configured backlash direction. A sweep ends
without overshooting and reversing. The next positioning move takes up
backlash normally. This setting is opt-in because some stages give
different registration in opposite directions. Test both directions
on a patterned region before committing to a large scan.

Y columns offer 4, 6, 8 and 12 fields/s in addition to the lower speeds.
The actual speed is limited by the axis maximum and available acceleration
distance. Use a camera mode that delivers several frames per field.
A fast setting on a slow camera can cause gaps and retries. Reducing the
exposure alone does not increase the frame rate of every camera.

On the LIP-VM2 with the HY-800B at 1280 × 720 MJPEG and a 0.894 mm
vertical field, try **8 fields/s** for about 7.15 mm/s, or **12 fields/s**
to reach the stage limit of 10 mm/s on long passes. At 0.3 ms exposure,
these correspond to about 1.7 and 2.4 pixels of motion during exposure.
Keep the light bright enough for short exposures. Refocus after opening
the iris and verify several parts of the sample. A wider aperture reduces
depth of field. The GUI holds Z constant along each pass and does not
automatically map the surface.

A programmatic fast sweep can use
`"pushbroom": {"axis": "y", "fovs": 8, "bidirectional": true}`.
Batch jobs retain direction, speed and bidirectional mode.

## Rolling shutter

A rolling shutter reads sensor rows at different times. With an X sweep,
each vertical strip spans the entire readout and straight lines can lean.
A Y sweep uses only a small range of row times at each join. Motion
changes the scale along Y, with much less shear across the strip.

The HY-800B on the LIP-VM2 measured about 15.6 ms per raw frame from
first row to last in 1280 × 720 and 1920 × 1080 MJPEG. For faster Y passes the planner uses stage velocity to rectify the
previews before matching. This avoids mistaking the change in image scale
for a disagreement between commanded and observed travel. The optional
`pushbroom_latency_ms` table supplies the initial camera delay relative
to stage reports for each raw size. The planner then uses
the frame timestamps and local motion to correct shear or scale. Stationary
end frames get no readout correction. Other resolutions have no timing
correction unless calibrated. This does not undo exposure blur, vibration,
sample slip or corrupt frames.

For the LIP-VM2 with VMU optics, start with 1280 × 720 MJPEG, Y columns
and 0.5 fields/s. The 720p wafer test used a 3.8 ms exposure and a
0.894 mm vertical field. That gives 0.447 mm/s and about 1.37 pixels
of exposure blur. Check brightness and adjust illumination for the
current sample. Use 1 field/s for a faster survey if the extra blur
is acceptable. Changing the sweep axis does not change camera resolution.

In the microscope imager configuration, `pushbroom_axis` sets the GUI
default. `rolling_shutter_ms` maps raw sizes such as `1280x720` to signed
top-to-bottom durations in milliseconds, before cropping and rotation.
Use a negative value for a bottom-first sensor. The saved scan records
the effective signed `pushbroom.readout_ms` after image transformations.
For a programmatic scan, set `pushbroom.axis` to `"y"` for columns
(omitting it preserves X) and override `readout_ms` with zero to disable
timing correction.

## Wafer setup

Center a curved rim with bare stage outside. Choose the corresponding
starting edge, preferably Left. Leave the diameter on Auto or choose a
nominal size to shorten the search. The finder verifies the size on the
diagonals away from common flats. It uses the measured diameter and
rejects discrepancies above 2% from a hint. The reported maximum rim
error is the largest radial residual of the sampled points. The scan
margin includes this uncertainty in addition to the requested border.
The default wafer border is 0.9 of the shorter field dimension. This
allows for drift over multi-hour scans. Re-run Find before a new scan
if the stage or sample might have shifted.

Select a flat to trim coverage against that side, or leave it at None
to cover the whole disk. Orient the flat parallel to a stage axis.
Check clearance across the entire wafer before finding it. Start on a
different side from the flat. Scan from Wafer to retain the circular mask.
XY3P alone scans the bounding rectangle.

## Capture and output

The panorama uses the minimap sweeper in the backlash compensation
direction for the selected axis.
The panorama planner keeps the selected camera resolution and applies
normal image corrections. It combines timestamped stage positions with
frame correlation. Distinct optical matches that agree with endpoint
travel can refine placement along and across the sweep. When a complete
chain of matches is unavailable, the planner checks multiple patches
at predicted strip joins. Center strips fill a pass, with stationary
frames at the ends. Long passes run in sections to bound frame memory.
For calibrated rolling shutters, the planner also limits the length
of a section to keep sideways motion within the sensor footprint.
Masked Y sweeps visit adjacent columns in order.
Single-tile sections use a stationary capture. Pause takes effect at a
section boundary during motion. Stop interrupts the sweep.

The resulting overlapping tiles use the ordinary scan names and
`uscan.json`. Tile positions describe the planned centers. Overlaps along
the sweep within a section share the same pixels. Matching those overlaps
cannot independently verify strip alignment. Inspect within tiles too,
especially for vibration perpendicular to motion and rolling shutter
distortion. Use stop-and-snap when fine detail or metrology is critical.

## Large scans

Select **Pushbroom stitch (local BigTIFF)** in the processing options.
Disable other stitch engines if you only want this output. The following
command runs it directly on a finished scan.

```sh
./utils/pprocess.py --stitch-only --engine pushbroom SCAN
```

Open the result in the Stitching tab or run `./utils/view_pano.py SCAN`.
Scroll to zoom, drag to pan, press 1 for actual pixels or 0 to fit.
The viewer reads just the visible tiles from `pushbroom/panorama.tif`.
This BigTIFF contains the full-resolution image with JPEG compression and
progressively smaller zoom levels. For a quick preview in a standard image
viewer, open `pushbroom/overview.jpg`. Keep the original scan tiles.
The renderer writes compressed tiles to temporary storage for the reduced
levels. Allow additional free disk space for the output and its pyramid.

The engine checks for a complete scan and reads the original image positions.
It estimates translations between horizontal and vertical neighbours from
three patches in each overlap. Blank or ambiguous matches use the stage grid
and the pitch measured elsewhere. A sparse fit limits the influence of
inconsistent measurements. The renderer blends the seams in horizontal bands.

Review `pushbroom/registration.json` for fitted tile origins in pixels, measured
pair counts, fit errors and the number of tiles without accepted matches.
These can include blank background tiles outside the wafer. Overlaps between
tiles from the same sweep contain shared pixels and cannot validate motion
within a strip. Full resolution here refers to pixel sampling. Motion blur
and stage vibration still limit the detail in a moving capture.

# Pushbroom panoramas

In **Panorama → Scan options**, turn on **Pushbroom** to image while
moving across each horizontal row. Leave it off for stop-and-snap.
The Wafer page shares these options with XY2P and XY3P. Batch jobs keep
the settings in effect when added.

1. Check the objective, field of view, focus and camera resolution.
   Placement depends on the field width being accurate.
2. Turn off HDR, focus stacking and image stabilization. Use processed
   8-bit RGB. Set a short exposure and keep it fixed across the scan.
3. Start at **0.5 fields/s**. Compare a small region against a stationary
   capture at full zoom before scanning a large area. Faster sweeps can
   smear features and make consecutive frames harder to register. Approximate
   horizontal blur in pixels is exposure in seconds times fields per second
   times the cropped image width in pixels.
4. Set horizontal rows. The lower left and lower right positions must
   have equal Y and equal Z when tracking focus. Z can change between rows.
   Corner autofocus is disabled. Focus the sample before starting.
5. Use the ordinary scan and post-processing controls. Check the scan log
   for frame counts and placement warnings. If coverage has a gap or
   too many frame shifts disagree with the stage, the scanner repeats that
   section once at half speed. If placement fails twice, a wafer scan
   recaptures the section as stationary tiles. Other scans stop. Camera
   and motion errors always stop the scan.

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

The minimap sweeper moves along X in the backlash compensation direction.
The panorama planner keeps the selected camera resolution and applies
normal image corrections. It combines timestamped stage positions with
frame correlation. Distinct optical matches that agree with endpoint
travel can refine placement. Center strips fill a row, with stationary
frames at the ends. Long rows run in sections to bound frame memory.
Single-tile sections use a stationary capture. Pause takes effect at a
section boundary during motion. Stop interrupts the sweep.

The resulting overlapping tiles use the ordinary scan names and
`uscan.json`. Tile positions describe the planned centers. Horizontal
overlaps within a section share the same pixels. Matching those overlaps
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

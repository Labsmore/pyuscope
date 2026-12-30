# IR die snapshots and panoramas

Use an ILR-USB ring and an IR-sensitive camera. In Argus, open **Imager → IR ring light**. The RGB ring has independent controls. The IR tab starts with illumination off. Leave other lights off.

## Choose an angle and exposure

1. Select 8-bit RGB capture, fix exposure and gain, and disable automatic white balance. Set **Scale** under **Lighting**. Check both opposing pairs individually for clipping on the circuit pattern. Begin near the patterned layer of interest.
2. Under **Die snapshot** set the first LED to 1 for 1 + 13 and 7 + 19. Settings 2 through 6 rotate both axes in 15° increments. Start with four frames per pair. The optional 24 mA setting temporarily changes the ring current. Check exposure again if changing current.
3. Choose **Capture die** and compare detail, common and reference. The snapshot also saves `axis_1.png` and `axis_2.png` with independent local contrast and no glare mask. Compare these when polishing streaks dominate one angle. On a P100, 7 + 19 revealed memory arrays while 1 + 13 highlighted streaks that carried into the difference. Rotate the axes if traces disappear. The difference is signed, so swapping the illumination axes reverses contrast. The files are in the snapshot directory under an ir_die folder with a timestamp.

The ring is stationary during each burst. The capture code stamps illumination changes after the device replies and runs the planner's settling and frame synchronization before each exposure. The raw RGB image is averaged over red and blue, then binned 2 × 2. This recipe was tested on the unfiltered M2 camera. The two independent means are stored as 16-bit PNG with values scaled by 257. They preserve fractional averages of 8-bit samples.

## Scan a die

Enable **Use IR pairs for XY panoramas** in the same tab. This applies to subsequent XY scans in this session until unchecked. Horizontal mirroring is on by default for the bench orientation. Verify with an overlapping two-tile scan after changing the optics or camera orientation. The mirror only applies to derived panorama tiles.

Set two or three corners in Panorama. Use about 30% overlap as a starting point. Disable corner autofocus, HDR, stacking, stabilization and pushbroom. Use local xystitch in the post-processing options. If processing is deferred, run from pyuscope with the pyuscope environment active and the updated xystitch commands on PATH.

```sh
python utils/pprocess.py --engine xystitch-local --no-best-effort SCAN
python utils/ir_die_views.py SCAN reference common mask
```

The focus map is off by default. A nonzero radius in µm commands physical Z travel above and below the starting Z or the three-corner plane. Check clearance across the entire range first. Smaller scans use up to nine tile centers. Grids with at least nine distinct row and column indices use up to 13 sites inset by one tile to reduce background at die edges. Each site is sampled at nine heights, from high to low, with two independent frames per height under the second LED pair. The score uses cross-frame texture in the same unmarked cells at every height. Unbracketed peaks are discarded. The fit uses a plane or, with enough sites, a quadratic. A weak or inconsistent fit or a prediction outside the selected radius stops the scan. Review the focus samples in uscan.json before changing the range. A texture maximum alone cannot identify the transistor plane. On a GK110 sample the surface peak was much stronger than the deeper circuit peak. Center the search on visible traces and keep the surface outside the search range. Never reuse Z coordinates from another mounting.

## Interpret the results

- `ir_pairs/cNNN_rNNN/` contains both means and a capture manifest. These survive intermediate cleanup.
- `ir_detail/` contains the differential TIFF tiles supplied to xystitch. `xystitch/out/` contains the accepted panorama and solved project.
- `ir_views/` holds the arithmetic reference, common contrast and glare mask tiles. The second command reuses the local solution for these views. Keep the original tiles and project together. It currently expects a single JPEG output from xy-ts.
- `ir_views/processing.json` records the scan brightness baseline (null when broad mark suppression is off), the mean intensity under each pair, the fraction of each tile with mask value at least 128, and the average attenuation on a 0–1 scale. Overlaps count in both tiles. These are filter diagnostics, not measurements of damage. Processing checks the planner counts and compares each available capture position with the scan manifest.
- White mask pixels flag uncertain regions. Detail and common contrast fade to gray there. **Suppress broad bright marks** adds a threshold relative to a shared brightness reference. A scan uses the upper quartile of sampled mean intensities, capped at twice the median to limit the effect of broad engravings. This helps preserve brighter perimeter circuitry on dies with dark cores. A single snapshot uses its own median. It can suppress real bright circuitry. Inspect reference and pair means alongside any filtered result. Opaque defects still obscure the sample.

A planner image counts one tile. Each tile requires twice the selected frame count, plus any camera flush frames. The focus map can add 234 exposures. Each completed focus site updates `ir_pairs/focus.json` with the positions, offsets in mm, number of usable cells and texture percentiles. Each finished tile records its actual position in its manifest. A stop during capture leaves partial data, which the IR processor rejects. The planner shuts the ring off and restores any temporary current change on completion or cancellation. A helper process watches for an unexpected disconnect from the capture process. When the pipe closes without a normal shutdown message it attempts to turn off that ILR by serial number and restore the previous current. Power loss, USB loss or termination of both processes can prevent recovery. Check the ring after any abnormal exit.

## Native pixel rendering

The updated xystitch job runner selects feather blending for IR scans using the translation solver and JPEG output. It preserves the native binned sampling and writes a single quality-90 JPEG. Each tile is resampled once with subpixel translation and bicubic interpolation. Overlap contributions taper toward the tile edges. The output includes the full bounding rectangle, so rotation or skew may leave black outer edges. The renderer does not correct lens distortion, rotation between images or large exposure changes. Use the job option `"blend": "enblend"` for the general renderer. Alternate IR views follow the recorded blend selection so that their dimensions and coordinates match the primary image.

## Automatic texture thumbnails

**Capture die** writes `texture.jpg` and `texture-small.jpg` next to `detail.png`. For a panorama these files appear in `xystitch/out/` after a successful stitch with the updated xy-job worker. Deferred processing produces them when stitching runs. Remote jobs require the updated worker on the server. The regular preview remains available.

Each pixel in the larger overview represents the RMS distance from gray 128 over an 8 × 8 detail block, multiplied by 2.25. The smaller image fits within 960 × 760 pixels. The worker measures texture before blending and reuses the solved translations. Both bright and dark traces contribute, so dense patterns remain visible when zoomed out. Defects and noise can also appear bright. Inspect the full detail image for individual features.

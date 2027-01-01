# Whole-wafer capture

In **Panorama → Wafer**, select the installed objective, check scale at the
actual camera resolution and focus on a curved edge. For a left edge, show
bare stage on the left and wafer on the right. Avoid notches and flats.
Set exposure and gain on the brightest patterned area first. Leave the
illumination and iris alone for the entire scan. A clipped test image needs
a lower exposure before proceeding.

* **Find wafer** follows the rim and verifies distant points on the circle.
  The diameter menu is a search hint, including a 2.25 inch option.
  Partially visible chords may require a second, centered image. A marginal
  circle fit triggers four independent checks. The measured error is added
  to the requested border. A large error still stops setup.
* **Scan found wafer** uses the measured disk. The ordinary XY3P rectangle
  includes its empty corners. Select a flat if you want to trim one side.
* Allow clearance for the full disk, the verification moves, border and
  mechanical backlash take-up. Identify a new center and rim for each wafer.
  Check that the objective, view size and camera crop still match.

## Optional focus map

For a tilted or bowed wafer choose stationary capture and a nonzero
**Focus map ±µm**. The default 0 keeps focus fixed. The value is the
maximum search distance on either side of the starting Z after any optional
start autofocus. Check physical clearance before enabling it. Set the
step to resolve the through-focus peak with the current objective. For
example, ±240 µm with a 15 µm step worked on a 5× HR with patterned wafers.
Use a narrower sweep or a finer step as appropriate for the sample.

The finder evaluates 17 sites on the wafer instead of focusing on the
empty corners. It expands a short sweep when a peak is missing. At least
14 sites need bracketed peaks. The planner interpolates the measured
surface and clamps it to the observed Z range. Measurements in stage mm
are stored as XYZ triples in `pconfig.points-xy3p.wafer.focus_samples`.
This follows gradual changes in height. Check unused locations when a
wafer has sharp steps, little texture or substantial curvature. Pushbroom
and corner refocusing cannot follow this map.

## Stitching

Ordinary xystitch jobs allow the missing corners automatically when all
planned wafer tiles are present and the scan is complete. Explicit job
options take precedence.

For a large stationary RGB grid choose **xystitch grid (local BigTIFF)**.
This engine needs the Python package providing `xystitch.solver.solve_grid`
in pyuscope's interpreter. An installation of `xy-job` in a separate
environment alone does not enable it. With a sibling xystitch checkout,
from the pyuscope repository and its activated environment, use

```sh
PYTHONPATH=.:../xystitch python utils/pprocess.py --stitch-only --engine xystitch-grid /path/to/scan
```

This reads the final uscan.json and one original tile at each site. It
measures translation from independent patches, fits camera rotation and
scale from image overlaps, uses the xystitch global solver, and streams
bands into a tiled JPEG-compressed pyramid. A smooth multiplicative
illumination field is estimated from matching patches. It is applied to
the panorama only when it improves a held-out subset and the gains stay
between 0.8 and 1.2. It is not a calibrated flat field. Use the source
frames for quantitative measurements.

Inspect `xystitch-grid/overview.jpg` for coverage and open
`xystitch-grid/panorama.tif` with a pyramidal BigTIFF viewer. Check
`xystitch-grid/registration.json` for match residuals, rejected pairs,
positions, illumination validation, and tiles positioned only by
prediction. Dark external tiles often have no matchable features. Check
predicted sites inside the wafer at full zoom. RMS is calculated over
accepted links and does not bound the error of unmatched sites.

### JPEG XL

In the panorama stitching options, select **Local** or **Remote** for
xystitch, then **JPEG XL (lossless)**. This requests out.jxl from xy-job.
The capture format is independent. With the default output setting, updated
xy-job workers with the JPEG XL helper installed automatically switch from
JPEG to JPEG XL if either dimension exceeds 65,500 px.

For a stationary wafer grid the **xystitch grid (local JPEG XL, lossless)**
engine can be chosen in the Stitching tab or at capture. It directly
encodes the blended RGB bands and writes panorama.jxl, overview.jpg and
registration.json under xystitch-grid-jxl/. It does not require a prior
TIFF stitch. Use the BigTIFF engine for pyramidal zoom in Argus. The JPEG XL
file is a single full-resolution image for external viewers.

Both paths require the optional xy-jxl helper on the stitch host. See
jxl.md in the xystitch checkout for build instructions. The grid engine
also needs the updated xystitch package in the pyuscope environment.
Allow 3 bytes per pixel of temporary disk space plus the output file.

```sh
PYTHONPATH=.:../xystitch python utils/pprocess.py --stitch-only --engine xystitch-grid-jxl /path/to/scan
```

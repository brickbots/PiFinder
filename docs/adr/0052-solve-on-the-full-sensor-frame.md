# Solve on the full sensor frame

**Status: accepted.**

The camera cropped each exposure to a centred square before the solve. On the
imx462 the crop is 980×980 of 1920×1080 pixels, so the solver did not see about
half of the sensor. The solver now uses the whole sensor. The rest of the
system still sees the 512×512 square. Port of brickbots/PiFinder#554.

## Decision

1. **Two frames for each exposure.** The **display frame** is the 512×512
   square crop, as before. The UI, focus, the radiometer and SQM use it. The
   **solve frame** is the whole sensor at native scale, with no bin and no
   resize. Only the solver uses it. The camera publishes the solve frame in a
   shared image that has the size of the largest sensor.

2. **One map between the two frames.** `SolveGeometry` maps display-frame
   pixels to solve-frame pixels. `build_geometry` composes it from the affine
   map of each pipeline stage: crop, profile turn, resize and final turn for
   the display frame, profile turn and final turn for the solve frame.

3. **Pixel-edge coordinates everywhere.** `(0, 0)` is the top-left corner of
   the top-left pixel, and the centre of pixel `(r, c)` is `(r + 0.5, c + 0.5)`.
   tetra3 and cedar-detect use this convention. In it a resize is a pure scale
   and a quarter turn of a `W`-wide frame is `x' = y`, `y' = W - x`. A turn in
   the pixel-centre convention (`W - 1`) gave a bias of about half a display
   pixel (35 arcsec) on each axis that the turn flips.

4. **Project the solution back onto the display frame, once.** The solver
   maps the matched centroids, the alignment pixel and the FOV onto the display
   frame (`project_solution_to_display`). Matched stars outside the crop are
   dropped, with their stars and catalogue IDs. The target pixel goes the
   other way, onto the solve frame, before the solve. RA, Dec and Roll do not
   change, because the two frames are concentric and have the same "up".

5. **The camera chooses the frame for each exposure.** The frame metadata
   field `solve_full_frame` tells the solver which frame to read. Test Mode
   frames, frames from a camera with no sensor profile, and frames with the
   option off are display frames. The full frame is also off when the rotation
   is not a quarter turn, because a turn by another angle clips the corners.

6. **Keep the measured optics for the session.** The first good solve gives
   the FOV and the lens distortion. Later solves get a FOV gate of ±0.5° and
   that distortion. After 20 failures in a row, the solver discards them. Each
   frame size has its own calibration, because tetra3 states both values
   against the image width. The FOV gate of the optical train (ADR 0027,
   ADR 0029) is projected onto the solve frame before the first good solve.

7. **An option, on by default.** `solver_full_frame` in the config. Tools >
   Experimental > Dev Tools > Full Frame changes it while the PiFinder runs,
   so a user can compare the two on a device.

## Considered options

- **Keep the square crop (rejected).** On 160 real imx462 frames the full
  frame solved 150, the crop 138. The median of matched stars went from 28 to
  78.
- **Bin the solve frame 2×2 (rejected).** Measured on real sky, the bin lost
  matches and gave the same angular residuals.
- **Move the consumers to the solve frame (rejected).** SQM, the preview and
  the alignment pixel all work in display-frame pixels. One projection in the
  solver keeps all of them unchanged.

## Consequences

- On an x86 dev box, extraction and solve take about 1.5 times as long:
  12 ms against 8 ms for each frame. The Pi 4 time is not yet measured.
- The camera sends a second image through the state manager on each frame,
  about 2 MB on the imx462.
- `Matches` counts the stars of the whole frame, about 2.8 times the crop's
  count. Solver-driven auto-exposure aims at a fixed match count, so it
  chooses shorter exposures with the full frame.
- The full frame and the crop agree on the pointing to a median of 9 arcsec
  (max 46) on real frames. The difference comes from lens distortion near the
  corners.

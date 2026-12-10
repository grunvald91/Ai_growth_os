# Motion Lite phase 6 — bounded regional layer animation

The director can choose layer for an isolated icon or self-contained diagram.
The existing image request asks for white gutters and the existing detected beat
regions supply geometry. A renderer moves the region independently of the rest
of the canvas, with measured narration timing, by compositing the existing
visible pixels. No extra image/vision request, segmentation model, inpainting,
GPU or dependency. Only one active region, up to 50% of the canvas, can be
resampled. It must not overlap any other region in output pixels and must have
a near-white perimeter; otherwise use the ordinary fade. The white background
and previously revealed artwork stay stationary. Full image at scene boundaries.

This is regional compositing, not general-purpose foreground/background
segmentation, physical motion or true depth parallax. It cannot safely extract
objects from complex photographs or connected diagrams. Separate transparent
assets, rotation and parallax require resource and cost validation before any
further expansion. Production remains disabled pending baseline and end-to-end
quality review. Tests include synthetic actual MP4 and independent region motion.

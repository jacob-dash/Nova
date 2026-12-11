Nova Fox editable artwork and rig

Artwork is adapted from seagetch's Aka under CC BY 4.0; see
../../web/model/nova-fox/CREDITS.txt for the original author and license.

November 26, second refinement
- Six broad, overlapping side-hair tiers (four newly articulated meshes).
- Cleaner fringe edges, buoyant swept bangs, larger curled forelock,
  dimensional honey-blonde highlights and dusty-rose undersides.
- Plush curved ear-fur bundles with rose contact shadows and fine wisps.
- Rounded sailor collar with double binding and fine stitching, folded bow
  and metallic clasp, shaped blouse seams and compression folds.
- Richer skirt pleats, stitched waistband, turned hem and cuff piping.
- Same 31 runtime parameters and all existing motion/physics references.

Native artwork modules
  hair_v2.py: tier silhouettes, shading and rest-space volume warps.
  ears_v2.py: ear cavity and hand-shaped layered fur.
  clothes_v2.py: tailored cloth, ribbons, piping and stitching.
  refine.py: final per-layer dispatch.
  paint.py: layered source painting and three-page atlas packing.
  rig.py: compiled Cubism rig with 87 art meshes.
  layers/ and aka.json: original layered source and pose data.
  gold.py, revision.py, source.py: base painting, geometry and source reader.

Python dependencies: numpy pillow opencv-python scipy rectpack.
Optional preview dependency: playwright (uses installed Chrome).
The small moc3 build library is included in builddeps.

Run from this directory:
  python paint.py
  python rig.py

Before previewing, copy NovaFox.model3.json, NovaFox.physics3.json and motions/
from ../../web/model/nova-fox into export/, then run:
  python render_qa.py --portrait
  python render_qa.py --range
  python render_qa.py --arms
  python render_qa.py --wave-preview

Copy only texture_00.png, texture_01.png, texture_02.png and NovaFox.moc3 from
export/ to ../../web/model/nova-fox. portrait.png and wave-preview.gif (shipped
as wave-preview.webp, animated WebP q85) are
previews; they are not animation inputs.

Validation: Cubism native consistency passed; all 31 controls responded at
minimum/maximum with finite geometry. Inspected head turns, ear positions,
and both arms across waving poses. Export still uses three texture pages.

Natural-waist refinement
The final dispatch now uses clothes_v3.py for matte fabric, softer asymmetric
folds and subdued seams, and clothes_fit.py for clothing proportions. The skirt
waist moves from the ribcage down to the natural waist; the broad obi becomes a
slim 51-unit band, and the flare is narrowed. The hem also falls lower. The old
wrap-blouse tails tuck inside the band. Hidden upper-leg geometry fits beneath
the skirt, with original leg width restored completely below the hem.
Cloth sway stays anchored at the new waist. Hair and ear design is preserved.
Validated native MOC consistency, all 31 parameter extrema, the waist join,
head turns, arm poses and wave clip. Same three referenced texture pages.


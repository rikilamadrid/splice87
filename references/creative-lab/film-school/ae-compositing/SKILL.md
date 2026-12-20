---
name: ae-compositing
description: "Plan an editable After Effects matte, registered composite or text-linked expression and diagnose drift, fringing or failed dependencies."
---

# Make depth explain the relationship

**Experimental** · [Phase 2 conditions and evidence](../motion-lab.md#native-validation) apply before any host work.

## Principle and decision

Ask which edge needs to pass *in front* of which word, and why. Use native Premiere Crop for a straight edge that follows an edit. Choose an AE mask for a local contour, an alpha matte for a separate silhouette or a luma matte when brightness intentionally controls transparency. Use PH6 only when separating planes clarifies the subject. Keep an unaltered reference underneath.

## Native recipe

In Photoshop duplicate the source into a Smart Object, refine a layer mask against black and white, keep a clean plate and retain full-canvas registration. Bring aligned versions into AE as a composition with document-sized layers. If layers retain different bounds, establish a shared pivot explicitly. Check start and end under Difference before moving them. Use `registered_pair` for the registered plate and same-size cutout. Leave fine hair and translucent edges for manual inspection.

For the title proof, inspect the expression on the **Scale** of the unparented 2D rule in `departure_title`. Its original path is one comp width. The title is unscaled. The underlying X keys still control entry.

```js
var r = thisComp.layer("Title / editable").sourceRectAtTime(time, false);
[value[0] * r.width / thisComp.width, 100]
```

Keep the layer name stable. If the title is scaled or parented, measure endpoints in comp space before applying this technique. If copy changes, regenerate the mask with the new measured bounds. The rule alone is responsive. Never paste user text into an expression.

## Use the material as the matte

For the fictional [Carbon copy](../storyboards.md#carbon-copy) isolate the turning corner in Photoshop. Retain the uncut page and a registered reference. In After Effects make the paper edge the only reveal boundary. Give the pale duplicate a separate position control. Put the pressure slip on that layer over f040–044 and leave the main word locked. Step the overlap and final hold against the clean page. A crawling baseline or displaced folio breaks the distinction between the clerk's mark and the title.

## Reference and traps

[School of Motion at 06:26](../casebook.md#spacing) and [the map window at 00:14](../casebook.md#archive). A changing boundary can carry the eye while the field holds. Avoid double-premultiplication, multiplying by scale twice, expression loops, fake cutout edges and hidden substitutions for a missing font.

## Vector study

Follow the [single-board Illustrator transfer](../motion-lab.md#transfer-one-board-at-a-time). Name the matte and its subject separately. Inspect frame zero, maximum scale and the first visible frame of an occluded edge with continuous rasterization both ways. Record the switch decision with the source hash.

## Exercise and acceptance

In [the title plate](../motion-lab.md#six-plates) test “LAST CROSSING” and “LATE” in fresh packages. Verify text and font readback, four mask keys, no expression error, rule width within 1 px of the unscaled title bounds during hold, and a clean alpha edge over dark and light Premiere mattes. Reopen the AEP. Check that the mark still follows an edit and the mask still covers the copy. A saved expression alone proves none of this.

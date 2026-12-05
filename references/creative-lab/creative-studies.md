# Creative studies

Use a study when a film's opening, recurring graphic language, movement through photographs and footage, or relationship
between music and picture will determine how the full edit is built. It can cover one representative scene or a short
opening. A straightforward edit can move from treatment to paper edit.

1. Propose treatments with genuinely different story and visual ideas. Base them on a gesture, moment, relationship or
   place that belongs to the material. Frame a clear opening promise and describe a possible payoff. Recommend one
   direction and explain how its rhythm, sound and image choices serve the film.
2. Make representative style frames for the directions under consideration. Show the opening and one typical use of the
   language, such as a character introduction, a photograph beside moving footage, or an annotated map. Use the same
   story moment across options where possible, and compose a portrait frame when there is a separate portrait edition.
   Use `creative_styles.py frames` as a starting point and compose in the actual context of the film.
3. Animate the selected direction at normal delivery speed. Keep it short enough to iterate and long enough for an
   entrance, readable hold, visual or emotional change, and exit. Give the sound a job. Record the art direction, source
   clips and ranges, keyframes, cues, and fonts or licences alongside the versioned export in the production's
   `graphics/` directory. Keep the spec or editable project and each asset needed to reproduce it. Use Motion Kit or
   the procedural web backend for a standalone study. Use the selected timeline editor when the question depends on
   its editable timeline. A rendered overlay carries its editable source with it.
4. Review the rendered result at the intended aspect ratios. Check the first readable frame of a caption against its
   box entrance, title safe area and readable holds, action anchors and phrase starts. Use
   [the audiovisual timeline](timeline.md) and existing audio QA for measured timing and levels. Ask the director
   to judge the timing, humour and musical impact in playback when that review is part of the selected mode.
5. In Director mode use the animated export for the creative-direction approval. In Expert mode also bring the concepts
   and frames to review. In Autopilot carry forward the result of internal QA. Keep the export version and decision in
   `editing/decisions.md` with the scope, such as an opening or a recurring graphics treatment. Study approval covers
   the version reviewed and that scope. Rough cut and final film approval follow their own review points. When the director approves
   it, record the exact bytes with `story_review.py approve-artifact` and each source as a `--dependency`
   ([exact creative artifact approvals](../creative-review.md#exact-creative-artifact-approvals)), so cleanup, retention
   and portability protect the study. In Autopilot there is no director decision to record.
6. Carry the approved language into the paper edit and rough cut. Note the recurring elements and successful moments
   in `editing/creative-continuity.md`. Review again if a change affects a consequential approved choice. Use the
   original study sources for revisions, and keep the approved export available for comparison.

For a character introduction, set up an expectation and let a real action or expression pay it off. A change in scale,
format or texture can give the payoff room. Reuse an underlying rhythm across introductions and give each person a
different entrance, gesture or sound detail grounded in the footage. Teach the viewer the recurring visual grammar
early so it can return with more meaning. Land action graphics on the action frame. Shape music around phrases and
give important impacts contrast through a brief hold, a drop in density or silence. The study answers which of these
choices belong to this film.

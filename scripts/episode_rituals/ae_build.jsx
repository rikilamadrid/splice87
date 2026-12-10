// episode_rituals · ae_build.jsx — rebuild an ae_outlines scene as native After Effects shape layers.
// The caller prepends:  var SCENE_PATH = "...json"; var OUT_AEP = "...aep"; var OUT_MOV = "...mov";
//                       var STATUS_PATH = "...txt"; var OM_TEMPLATE = "High Quality with Alpha";
// Safety: refuses to run unless the open project is empty, untitled and unchanged (a shared instance must
// never lose somebody's work), and leaves After Effects with a fresh empty project when it is done.
(function () {
    var status = new File(STATUS_PATH);
    function log(s) { status.open("a"); status.writeln(s); status.close(); }
    status.open("w"); status.close();
    if (app.project.file !== null || app.project.numItems > 0 || app.project.dirty) {
        log("REFUSED: the open project is not empty/untitled/clean");
        return;
    }
    var f = new File(SCENE_PATH);
    f.encoding = "UTF-8";
    f.open("r");
    var sc = eval("(" + f.read() + ")");
    f.close();
    app.beginSuppressDialogs();
    app.newProject();
    var c = sc.comp;
    var comp = app.project.items.addComp(c.name, c.width, c.height, 1.0, c.duration, c.fps);
    function rgb(hex) {
        hex = hex.replace("#", "");
        return [parseInt(hex.substr(0, 2), 16) / 255, parseInt(hex.substr(2, 2), 16) / 255, parseInt(hex.substr(4, 2), 16) / 255];
    }
    if (c.bg) {
        var bg = comp.layers.addSolid(rgb(c.bg), "background", c.width, c.height, 1.0, c.duration);
        bg.locked = true;
    }
    function ease(prop, n, infl) {
        var e = new KeyframeEase(0, infl || 66);
        var dims = prop.value instanceof Array ? prop.value.length : 1;
        if (prop.propertyValueType === PropertyValueType.TwoD_SPATIAL || prop.propertyValueType === PropertyValueType.ThreeD_SPATIAL) dims = 1;
        var arr = [];
        for (var d = 0; d < dims; d++) arr.push(e);
        prop.setTemporalEaseAtKey(n, arr, arr);
    }
    // layers are listed top to bottom: add bottom first
    for (var li = sc.layers.length - 1; li >= 0; li--) {
        var L = sc.layers[li];
        var layer = comp.layers.addShape();
        layer.name = L.name;
        layer.property("ADBE Transform Group").property("ADBE Anchor Point").setValue([0, 0]);
        layer.property("ADBE Transform Group").property("ADBE Position").setValue([0, 0]);
        var root = layer.property("ADBE Root Vectors Group");
        for (var gi = 0; gi < L.groups.length; gi++) {
            var G = L.groups[gi];
            var grp = root.addProperty("ADBE Vector Group");
            grp.name = G.name;
            var contents = grp.property("ADBE Vectors Group");
            var minx = 1e9, miny = 1e9, maxx = -1e9, maxy = -1e9;
            for (var ci = 0; ci < G.contours.length; ci++) {
                var C = G.contours[ci];
                var sh = new Shape();
                sh.vertices = C.v;
                sh.inTangents = C.i;
                sh.outTangents = C.o;
                sh.closed = C.closed;
                var pp = contents.addProperty("ADBE Vector Shape - Group");
                pp.property("ADBE Vector Shape").setValue(sh);
                for (var vi = 0; vi < C.v.length; vi++) {
                    minx = Math.min(minx, C.v[vi][0]); maxx = Math.max(maxx, C.v[vi][0]);
                    miny = Math.min(miny, C.v[vi][1]); maxy = Math.max(maxy, C.v[vi][1]);
                }
            }
            var fill = contents.addProperty("ADBE Vector Graphic - Fill");
            fill.property("ADBE Vector Fill Color").setValue(rgb(G.fill));
            fill.property("ADBE Vector Fill Opacity").setValue(100 * (G.opacity === undefined ? 1 : G.opacity));
            fill.property("ADBE Vector Fill Rule").setValue(1);   // non-zero: glyph overlaps stay solid
            // pivot every group on its own centre, so glyphs can be animated one by one
            var tr = grp.property("ADBE Vector Transform Group");
            var cx = (minx + maxx) / 2, cy = (miny + maxy) / 2;
            tr.property("ADBE Vector Anchor").setValue([cx, cy]);
            tr.property("ADBE Vector Position").setValue([cx, cy]);
            var A = L.anim;
            if (A && A.type === "rise") {
                var t0 = A.start + gi * (A.stagger || 0.03), t1 = t0 + (A.dur || 0.45);
                var pos = tr.property("ADBE Vector Position");
                pos.setValueAtTime(t0, [cx, cy + (A.dy || 30)]);
                pos.setValueAtTime(t1, [cx, cy]);
                var sc2 = tr.property("ADBE Vector Scale");
                sc2.setValueAtTime(t0, [70, 70]);
                sc2.setValueAtTime(t1, [100, 100]);
                var op = tr.property("ADBE Vector Group Opacity");
                op.setValueAtTime(t0, 0);
                op.setValueAtTime(t0 + 0.12, 100);
                ease(pos, 2, 80); ease(sc2, 2, 80);
            } else if (A && A.type === "fade") {
                var op2 = tr.property("ADBE Vector Group Opacity");
                op2.setValueAtTime(A.start, 0);
                op2.setValueAtTime(A.start + (A.dur || 0.4), 100);
            }
        }
    }
    var rq = app.project.renderQueue.items.add(comp);
    var om = rq.outputModule(1);
    try { om.applyTemplate(OM_TEMPLATE); } catch (e) { log("template " + OM_TEMPLATE + " missing: " + e + " · have: " + om.templates.join(" | ")); }
    om.file = new File(OUT_MOV);
    app.project.save(new File(OUT_AEP));
    log("OK " + OUT_AEP + " layers " + comp.numLayers + " ae " + app.version);
    app.project.close(CloseOptions.DO_NOT_SAVE_CHANGES);
    app.newProject();
    app.endSuppressDialogs(false);
})();

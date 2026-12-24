// Called only by the typed Illustrator runner. No target directive, imports, UI suppression or preferences.
(function (job) {
    var spec = job.art, doc, paints = {}, definitions = {}, fonts = {};
    var i, j, obj, layer, origin, options, report;
    var nativeFile = new File(job.folder + "/artwork.ai");
    var preview = new File(job.folder + "/board.png");
    var receipt = new File(job.folder + "/illustrator-report.json");
    function check(ok, why) { if (!ok) { throw new Error(why); } }
    function near(a, b) { return Math.abs(a - b) < 0.12; }
    function own() {
        check(app.documents.length === 1 && app.activeDocument === doc, "Workspace changed");
    }
    function saved() {
        own();
        check(doc.saved && doc.fullName.fsName === nativeFile.fsName, "Unconfirmed saved document");
    }
    function available() {
        check(!nativeFile.exists && !preview.exists && !receipt.exists, "Use a fresh package");
    }
    function each(map, fn) {
        for (var key in map) { if (Object.prototype.hasOwnProperty.call(map, key)) { fn(key, map[key]); } }
    }
    function rgb(hex) {
        var c = new RGBColor();
        c.red = parseInt(hex.slice(0, 2), 16);
        c.green = parseInt(hex.slice(2, 4), 16);
        c.blue = parseInt(hex.slice(4, 6), 16);
        return c;
    }
    function point(rect, node, n) { return [rect[0] + node[n], rect[1] - node[n + 1]]; }
    function comparePoint(actual, expected) {
        check(near(actual[0], expected[0]) && near(actual[1], expected[1]), "Control point changed");
    }
    function paint(key, hex) {
        var swatch = doc.spots.add();
        swatch.name = "Lab." + key;
        swatch.colorType = ColorModel.PROCESS;
        swatch.color = rgb(hex);
        var ink = new SpotColor();
        ink.spot = swatch;
        ink.tint = 100;
        paints["_" + key] = ink;
    }
    function path(parent, part, rect) {
        var p = parent.pathItems.add(), anchors = [], k, a, pt;
        for (k = 0; k < part.nodes.length; k++) { anchors.push(point(rect, part.nodes[k], 0)); }
        p.setEntirePath(anchors);
        p.closed = part.closed;
        for (k = 0; k < part.nodes.length; k++) {
            a = part.nodes[k];
            if (a.length === 6) {
                pt = p.pathPoints[k];
                pt.leftDirection = point(rect, a, 2);
                pt.rightDirection = point(rect, a, 4);
            }
        }
        p.filled = !!part.fill;
        if (part.fill) { p.fillColor = paints["_" + part.fill]; }
        p.stroked = !!part.stroke;
        if (part.stroke) {
            p.strokeColor = paints["_" + part.stroke];
            p.strokeWidth = part.weight;
            p.strokeCap = StrokeCap.ROUNDENDCAP;
            p.strokeJoin = StrokeJoin.ROUNDENDJOIN;
        }
        p.opacity = part.opacity || 100;
        p.name = part.name;
        return p;
    }
    function typeFrame(parent, part, rect) {
        var frame = parent.textFrames.add();
        frame.contents = part.text;
        var style = frame.textRange.characterAttributes;
        style.textFont = fonts["_" + part.font];
        style.size = part.size;
        style.fillColor = paints["_" + part.fill];
        // Some builds reject TextFrame.anchor writes. Measure a disposable duplicate only.
        var outline = frame.duplicate().createOutline();
        var box = outline.geometricBounds;
        outline.remove();
        check(box[2] > box[0] && box[1] > box[3], "No visible glyphs");
        frame.translate(rect[0] + part.x - box[0], rect[1] - part.y - box[1]);
        frame.name = part.name;
        return frame;
    }
    function instance(part, rect) {
        var copy = doc.symbolItems.add(definitions["_" + part.symbol]);
        var box = copy.geometricBounds;
        copy.translate(rect[0] + part.x - (box[0] + box[2]) / 2,
                       rect[1] - part.y - (box[1] + box[3]) / 2);
        copy.name = part.name;
        return copy;
    }
    function link(color, key) {
        check(color.typename === "SpotColor" && color.spot.name === "Lab." + key &&
              near(color.tint, 100), "Global process link lost");
    }
    function verifyPath(value, part, rect) {
        var k, n, pt;
        check(value.typename === "PathItem" && value.closed === part.closed &&
              value.pathPoints.length === part.nodes.length && near(value.opacity, part.opacity || 100),
              "Path structure changed");
        check(value.filled === !!part.fill && value.stroked === !!part.stroke, "Unexpected appearance");
        if (part.fill) { link(value.fillColor, part.fill); }
        if (part.stroke) {
            link(value.strokeColor, part.stroke);
            check(near(value.strokeWidth, part.weight), "Stroke changed");
        }
        for (k = 0; k < part.nodes.length; k++) {
            n = part.nodes[k];
            pt = value.pathPoints[k];
            comparePoint(pt.anchor, point(rect, n, 0));
            comparePoint(pt.leftDirection, point(rect, n, n.length === 6 ? 2 : 0));
            comparePoint(pt.rightDirection, point(rect, n, n.length === 6 ? 4 : 0));
        }
    }
    function examine() {
        var l, k, row, part, current, value, rect, a, b, style;
        var proof = {paths:0, live_text:0, instances:0, globals:0, definitions:0, boards:[], layers:[]};
        saved();
        check(doc.documentColorSpace === DocumentColorSpace.RGB && !doc.placedItems.length &&
              !doc.rasterItems.length, "Expected editable RGB vectors");
        check(doc.artboards.length === spec.boards.length && doc.layers.length === spec.layers.length,
              "Wrong board or layer count");
        for (l = 0; l < spec.boards.length; l++) {
            a = doc.artboards[l];
            b = a.artboardRect;
            check(a.name === spec.boards[l] && near(b[2] - b[0], spec.width) &&
                  near(b[1] - b[3], spec.height), "Artboard lost");
            proof.boards.push(a.name);
        }
        each(spec.palette, function (key, hex) {
            var sw = doc.spots.getByName("Lab." + key), expected = rgb(hex), c = sw.color;
            check(sw.colorType === ColorModel.PROCESS && c.typename === "RGBColor" &&
                  near(c.red, expected.red) && near(c.green, expected.green) && near(c.blue, expected.blue),
                  "Wrong global color");
            proof.globals++;
        });
        each(spec.symbols, function (key) {
            check(doc.symbols.getByName("Lab." + key).name === "Lab." + key, "Symbol lost");
            proof.definitions++;
        });
        for (l = 0; l < spec.layers.length; l++) {
            current = doc.layers[l];
            row = spec.layers[spec.layers.length - 1 - l];
            check(current.name === row.name && current.visible && !current.locked &&
                  current.pageItems.length === row.items.length, "Layer changed: " + row.name);
            proof.layers.push(current.name);
            rect = doc.artboards.getByName(row.board).artboardRect;
            for (k = 0; k < row.items.length; k++) {
                part = row.items[k];
                value = current.pageItems.getByName(part.name);
                check(value.name === part.name && value.layer.name === row.name, "Component moved");
                if (part.kind === "path") {
                    verifyPath(value, part, rect);
                    proof.paths++;
                } else if (part.kind === "type") {
                    check(value.typename === "TextFrame" && value.contents === part.text, "Text no longer live");
                    style = value.textRange.characterAttributes;
                    check(style.textFont.name === part.font && near(style.size, part.size), "Type changed");
                    link(style.fillColor, part.fill);
                    proof.live_text++;
                } else {
                    check(value.typename === "SymbolItem" && value.symbol.name === "Lab." + part.symbol,
                          "Instance unlinked");
                    b = value.geometricBounds;
                    comparePoint([(b[0]+b[2])/2, (b[1]+b[3])/2], [rect[0]+part.x, rect[1]-part.y]);
                    proof.instances++;
                }
            }
        }
        return proof;
    }
    // Only restricted ASCII labels and the numeric host version enter this fixed receipt.
    function names(values) { return '["' + values.join('","') + '"]'; }
    function summary(p) {
        return '{"schema":1,"app":"illustrator","version":"' + app.version +
            '","status":"reopened","artboards":' + names(p.boards) + ',"layers":' + names(p.layers) +
            ',"paths":' + p.paths + ',"live_text":' + p.live_text + ',"instances":' + p.instances +
            ',"globals":' + p.globals + ',"definitions":' + p.definitions + ',"documents_after":0}';
    }

    check(/illustrator/i.test(String(app.name)) && String(app.version) === job.host, "Unexpected host");
    check(app.documents.length === 0, "Other documents open");
    available();
    for (i = 0; i < spec.layers.length; i++) {
        for (j = 0; j < spec.layers[i].items.length; j++) {
            obj = spec.layers[i].items[j];
            if (obj.kind === "type") {
                var font = app.textFonts.getByName(obj.font);
                check(font.name === obj.font, "Missing exact font");
                fonts["_" + obj.font] = font;
            }
        }
    }
    check(app.documents.length === 0, "Workspace changed");
    doc = app.documents.add(DocumentColorSpace.RGB, spec.width, spec.height);
    own();
    var first = doc.artboards[0].artboardRect;
    for (i = 0; i < spec.boards.length; i++) {
        var x = first[0] + i * (spec.width + 32);
        var board = i ? doc.artboards.add([x, first[1], x + spec.width, first[1] - spec.height]) : doc.artboards[0];
        board.name = spec.boards[i];
    }
    each(spec.palette, paint);
    var initial = doc.layers[0];
    each(spec.symbols, function (key, parts) {
        var group = initial.groupItems.add(), k;
        for (k = 0; k < parts.length; k++) { path(group, parts[k], first); }
        var def = doc.symbols.add(group);
        def.name = "Lab." + key;
        definitions["_" + key] = def;
        // Illustrator versions may retain the seed as an instance. This layer is ours and still empty otherwise.
        if (initial.pageItems.length) { initial.pageItems[0].remove(); }
        check(!initial.pageItems.length, "Unexpected symbol residue");
    });
    for (i = 0; i < spec.layers.length; i++) {
        own();
        var row = spec.layers[i];
        layer = i ? doc.layers.add() : initial;
        layer.name = row.name;
        doc.activeLayer = layer;
        origin = doc.artboards.getByName(row.board).artboardRect;
        for (j = 0; j < row.items.length; j++) {
            obj = row.items[j];
            if (obj.kind === "path") { path(layer, obj, origin); }
            else if (obj.kind === "type") { typeFrame(layer, obj, origin); }
            else { instance(obj, origin); }
        }
        if (i < 5 || i === spec.layers.length-1) { app.redraw(); }
    }
    own();
    doc.artboards.setActiveArtboardIndex(0);
    options = new IllustratorSaveOptions();
    options.pdfCompatible = true;
    options.compressed = true;
    available();
    doc.saveAs(nativeFile, options);
    var before = summary(examine());
    saved();
    doc.close(SaveOptions.DONOTSAVECHANGES);
    check(app.documents.length === 0 && nativeFile.exists, "Cannot reopen safely");
    doc = app.open(nativeFile);
    report = summary(examine());
    check(report === before, "Reopen changed the plate");
    doc.artboards.setActiveArtboardIndex(0);
    options = new ExportOptionsPNG24();
    options.artBoardClipping = true;
    options.transparency = true;
    options.antiAliasing = true;
    options.horizontalScale = options.verticalScale = Math.min(100, 96000 / Math.max(spec.width, spec.height));
    check(!preview.exists && !receipt.exists, "Output collision");
    doc.exportFile(new File(job.folder + "/board"), ExportType.PNG24, options);
    check(preview.exists && preview.length > 40, "Preview missing");
    saved();
    doc.close(SaveOptions.DONOTSAVECHANGES);
    check(!app.documents.length && !receipt.exists, "Unexpected remaining document or receipt");
    receipt.encoding = "UTF-8";
    check(receipt.open("w"), "Cannot write receipt");
    check(receipt.write(report) && receipt.close(), "Cannot finish receipt");
    return "illustrator-reopened";
})

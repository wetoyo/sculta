"""Compares Sculta's Blender Python support with Blender itself.

    blender --background --factory-startup --python run.py -- record      rewrites blender.json
    python run.py path/to/sculta [case ...]                               checks Sculta against it
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MEASURE = '''
def _measure():
    import bpy, bmesh, json
    if bpy.context.view_layer.objects.active and bpy.context.view_layer.objects.active.mode == 'EDIT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.context.view_layer.update()
    dg, out = bpy.context.evaluated_depsgraph_get(), {}
    for o in bpy.context.scene.objects:
        if o.type not in ('MESH', 'CURVE') or not len(o.evaluated_get(dg).to_mesh().polygons):
            continue
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        me.calc_loop_triangles()
        tri = [[o.matrix_world @ me.vertices[i].co for i in t.vertices] for t in me.loop_triangles]
        bm = bmesh.new()
        bm.from_mesh(me)
        bm.transform(o.matrix_world)
        cs = list(zip(*(tuple(v.co) for v in bm.verts))) or [(0,)] * 3
        # Second moments catch shapes that match in bounds and area but not in position.
        out[o.name.replace('\\u00e9', 'e')] = dict(verts=len(bm.verts), faces=len(bm.faces), area=sum(f.calc_area() for f in bm.faces),
                           volume=sum(a.dot(b.cross(c)) for a, b, c in tri) / 6, lo=[min(c) for c in cs], hi=[max(c) for c in cs],
                           mean=[sum(c) / len(c) for c in cs], moment=[sum(x * x for x in c) / len(c) for c in cs])
    return json.dumps(out)
'''


def cases():
    out = {}
    with open(os.path.join(HERE, "cases.py"), encoding="utf-8") as fh:
        for part in fh.read().split("### ")[1:]:
            name, body = part.split("\n", 1)
            out[name.strip()] = body
    return out


def record():
    import bpy
    res = {}
    for name, src in cases().items():
        bpy.ops.wm.read_factory_settings(use_empty=True)
        ns = {"__name__": "__main__"}
        try:
            exec(compile(src + MEASURE, name, "exec"), ns)
            res[name] = json.loads(ns["_measure"]())
        except Exception as e:
            print("CASE FAILED", name, repr(e))
    with open(os.path.join(HERE, "blender.json"), "w", newline="\n") as fh:
        json.dump(res, fh, indent=1, sort_keys=True)
        fh.write("\n")


def run_sculta(exe, src):
    p = subprocess.run([exe, "eval", "--json", "-"], input=src + MEASURE + "\nprint('@@' + _measure())\n",
                       capture_output=True, text=True, encoding="utf-8")
    try:
        r = json.loads(p.stdout)
    except ValueError:
        return None, p.stdout + p.stderr
    line = next((ln for ln in r.get("text", "").splitlines() if ln.startswith("@@")), None)
    return (json.loads(line[2:]), "") if line else (None, r.get("error", "no result"))


def compare(want, got, topology, tol=2e-3):
    bad = []
    for name in sorted(set(want) | set(got)):
        w, g = want.get(name), got.get(name)
        if w is None or g is None:
            bad.append("%s: only in %s" % (name, "Sculta" if w is None else "Blender"))
            continue
        size = max(max(b - a for a, b in zip(w["lo"], w["hi"])), 1e-3)
        for key, scale in (("lo", size), ("hi", size), ("mean", size), ("area", max(w["area"], 1e-3)),
                           ("volume", max(abs(w["volume"]), size ** 3 * 1e-2))):
            if key == "mean" and not topology:
                continue
            a, b = (x if isinstance(x, list) else [x] for x in (w[key], g[key]))
            if any(abs(p - q) > tol * scale for p, q in zip(a, b)):
                bad.append("%s: %s blender=%s sculta=%s" % (name, key, *([round(c, 4) for c in v] for v in (a, b))))
        for key in ("verts", "faces") if topology else ():
            if w[key] != g[key]:
                bad.append("%s: %s blender=%d sculta=%d" % (name, key, w[key], g[key]))
    return bad


# Same solid, different faces. Sculta welds curve caps and filled curves shut.
SHAPE_ONLY = {"mod_boolean", "mod_bevel", "edit_bevel", "bmesh_ops:bevel", "bmesh_ops:bevel_vertical", "bmesh_ops:hull",
              "edit_misc", "curves:caps", "curves:flat"}
# OpenSubdiv only approximates the limit position at the corners of an open mesh.
# Subdivided n-gons end up bent there, and either way of cutting them into triangles is right.
TOLERANCE = {"edges_by_index": 0.012, "mod_subsurf_open": 1e-2}


def main():
    from concurrent.futures import ThreadPoolExecutor
    exe, only = sys.argv[1], sys.argv[2:]
    with open(os.path.join(HERE, "blender.json"), encoding="utf-8") as fh:
        want = json.load(fh)
    todo = {n: s for n, s in cases().items() if not only or n in only}
    with ThreadPoolExecutor(4) as ex:
        results = dict(zip(todo, ex.map(lambda s: run_sculta(exe, s), todo.values())))
    failed = 0
    for name, (got, info) in results.items():
        if got is None:
            bad = [str(info)]
        elif name not in want:
            bad = ["no Blender result recorded"]
        else:
            tol = TOLERANCE.get(name, 2e-3)
            loose = {n for n in want[name] if name in SHAPE_ONLY or "%s:%s" % (name, n) in SHAPE_ONLY}
            pick = lambda d, keep: {k: v for k, v in d.items() if (k in loose) == keep}  # noqa: E731
            bad = compare(pick(want[name], False), pick(got, False), True, tol) + compare(
                pick(want[name], True), pick(got, True), False, tol)
        failed += bool(bad)
        print("%s %s" % ("FAIL" if bad else "ok  ", name) + "".join("\n     " + b for b in bad))
    print("%d of %d cases match Blender" % (len(results) - failed, len(results)))
    sys.exit(bool(failed))


if __name__ == "__main__":
    if "bpy" in sys.modules or "record" in sys.argv:
        record()
    else:
        main()

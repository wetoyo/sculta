"""Blender modifiers evaluated on Geo."""
import math
import struct

import _sculta as S
import bmesh as B
from _sculta_search import shrinkwrap
from bmesh import Geo
from mathutils import Matrix, Vector

AX = {"X": 0, "Y": 1, "Z": 2}


def _edges_by_angle(g, limit, angle):
    """Edge pairs to bevel, leaving out flat ones."""
    n, out = g.normals(), []
    for k, fs in g.edges().items():
        if len(fs) != 2:
            continue
        a = math.acos(max(-1.0, min(1.0, sum(p * q for p, q in zip(n[fs[0]], n[fs[1]])))))
        if a <= 1e-3:
            continue
        x = g.e.get(k, {})
        if (limit == "ANGLE" and a <= angle) or (limit == "WEIGHT" and not x.get("bevel")):
            continue
        out.append(k)
    return out


def subsurf(g, m, obj):
    simple = m.subdivision_type == "SIMPLE"
    levels = int(m.levels)
    if levels <= 0:
        return g
    stored = g.ref()
    if stored:
        r = B._Ref()
        S.ask(struct.pack("<BIII2B", B._ASK_SUBSURF, stored.id, r.id, levels, simple, bool(m.use_limit_surface)))
        return Geo.of(r)
    creases = [(a, b, x["crease"]) for (a, b), x in g.e.items() if x.get("crease")] if m.use_creases else []
    return Geo.from_wire(S.call("subsurf", mesh=g.wire(), levels=levels, creases=creases, simple=simple,
                                limit=bool(m.use_limit_surface)))


def bevel(g, m, obj):
    verts = m.affect == "VERTICES"
    if m.limit_method == "VGROUP":
        if verts:
            S.unsupported("Vertex bevel limited by vertex group")
        w = weights(g, m, obj)
        elems = [k for k in _edges_by_angle(g, "NONE", 0) if w is None or min(w[k[0]], w[k[1]]) >= 0.5]
    elif verts:
        elems = sorted({i for k in _edges_by_angle(g, "NONE", 0) for i in k})
    else:
        elems = _edges_by_angle(g, m.limit_method, m.angle_limit)
    return B.bevel_geo(g, elems, m.width, m.segments, m.profile, m.offset_type, verts, m.use_clamp_overlap)


def boolean(g, m, obj):
    tools = [m.object] if m.operand_type == "OBJECT" else list(m.collection.all_objects if m.collection else [])
    inv = obj._world().inverted()
    for t in tools:
        if t is None:
            S.warn("Boolean '%s' on '%s' has no object" % (m.name, obj.name))
            continue
        tg = t._evaluated_geo().copy().transform(inv @ t._world())
        if not tg.f:
            continue
        for what, x in ((obj.name, g), (t.name, tg)):
            if x.f and not x.is_closed():
                raise RuntimeError("Boolean '%s': '%s' is an open mesh; both sides must be closed solids"
                                   % (m.name, what))
        r = S.call("bool", a=g.wire(), b=tg.wire(), kind=m.operation)
        if r.get("warn"):
            S.warn("Boolean '%s' on '%s': %s" % (m.name, obj.name, r["warn"]))
        g = Geo.from_wire(r)
    return g


def mirror(g, m, obj):
    basis = Matrix.Identity(4)
    if m.mirror_object is not None:
        basis = obj._world().inverted() @ m.mirror_object._world()
    inv = basis.inverted_safe()
    for ax in range(3):
        if not m.use_axis[ax]:
            continue
        if m.use_bisect_axis[ax]:
            bm = B.BMesh()
            bm._load(g)
            no = basis.to_3x3() @ Vector([float(i == ax) for i in range(3)])
            flip = m.use_bisect_flip_axis[ax]
            B.bisect_plane(bm, [*bm.verts, *bm.edges, *bm.faces], basis.translation, no, 1e-6,
                           clear_outer=flip, clear_inner=not flip)
            g = bm._geo()
        t = basis @ Matrix.Diagonal([-1.0 if i == ax else 1.0 for i in range(3)] + [1.0]) @ inv
        o, n = g.copy().transform(t), len(g.v)
        pairs = [math.dist(p, q) <= m.merge_threshold for p, q in zip(g.v, o.v)] if m.use_mirror_merge else [False] * n
        for i, near in enumerate(pairs):
            if near:
                g.v[i] = [(a + b) / 2 for a, b in zip(g.v[i], o.v[i])]
        g.append(o)
        g.remap(list(range(n)) + [i if near else i + n for i, near in enumerate(pairs)], True)
    return g


def _bounds(g):
    return g.bounds()


def array(g, m, obj):
    lo, hi = _bounds(g)
    step = Vector((0, 0, 0))
    if m.use_relative_offset:
        step += Vector([(b - a) * r for a, b, r in zip(lo, hi, m.relative_offset_displace)])
    if m.use_constant_offset:
        step += Vector(m.constant_offset_displace)
    t = Matrix.Translation(step)
    if m.use_object_offset and m.offset_object is not None:
        t = t @ (obj._world().inverted() @ m.offset_object._world())
    count = int(m.count)
    if m.fit_type != "FIXED_COUNT":
        length = m.fit_length
        if m.fit_type == "FIT_CURVE":
            length = m.curve.data._length() if m.curve else 0.0
        d = t.translation.length
        count = int((length + 1e-6) / d) + 1 if d > 1e-9 else 1
    n, faces = g.info()[:2]
    if faces * count > 200_000:
        raise RuntimeError("Array '%s' would make %d faces, over the 200000 limit" % (m.name, faces * count))
    out = g.copy()

    def copies(cur=Matrix.Identity(4)):
        for _ in range(1, max(1, count)):
            cur = t @ cur
            yield g.copy().transform(cur)
    out.extend(copies())
    if m.use_merge_vertices and count > 1:
        rep = list(range(len(out.v)))
        for c in range(1, count):
            prev = B.weld_map(out.v[(c - 1) * n:(c + 1) * n], m.merge_threshold, set(range(n, 2 * n)))
            for i in range(n):
                if prev[n + i] < n:
                    rep[c * n + i] = (c - 1) * n + prev[n + i]
        out.remap(rep, True)
    return out


def solidify(g, m, obj):
    if m.solidify_mode != "EXTRUDE":
        S.warn("Solidify '%s': Complex mode treated as Simple" % m.name)
    w, least = weights(g, m, obj), m.thickness_vertex_group
    shell = g.info()[:2] if m.use_rim and m.use_rim_only else None
    g = B.solidify_geo(g, m.thickness, m.offset, m.use_rim, m.use_even_offset, m.use_flip_normals,
                       m.material_offset_rim, w and [least + (1 - least) * x for x in w])
    return _rim_only(g, *shell) if shell else g


def _rim_only(g, nv, nf):
    """Drop the second shell, and those of its vertices the rim does not use."""
    keep = [*range(nf), *range(2 * nf, len(g.f))]
    out = Geo([], [g.f[i] for i in keep], [g.m[i] for i in keep], [g.s[i] for i in keep])
    used = {i for f in out.f for i in f}
    ids = [i for i in range(len(g.v)) if i < nv or i in used]
    at = {i: k for k, i in enumerate(ids)}
    out.v, out.f = [g.v[i] for i in ids], [[at[i] for i in f] for f in out.f]
    return out


def mask(g, m, obj):
    if m.mode != "VERTEX_GROUP":
        S.unsupported("Mask by armature")
    w = weights(g, m, obj, False)
    if w is None:
        return g
    ids = [i for i, x in enumerate(w) if (x > m.threshold) != m.invert_vertex_group]
    at = {i: k for k, i in enumerate(ids)}
    keep = [i for i, f in enumerate(g.f) if all(k in at for k in f)]
    out = Geo([g.v[i] for i in ids], [[at[k] for k in g.f[i]] for i in keep], [g.m[i] for i in keep],
              [g.s[i] for i in keep], uv=[g.uv[i] for i in keep] if g.uv else None)
    out.o = [(at[a], at[b]) for a, b in g.order() if a in at and b in at]
    used = out.edges()
    out.loose = [k for k in ((min(e), max(e)) for e in out.o) if k not in used]
    out.e = {(min(at[a], at[b]), max(at[a], at[b])): x for (a, b), x in g.e.items() if a in at and b in at}
    return out


def decimate(g, m, obj):
    if m.decimate_type == "COLLAPSE":
        return g if m.ratio >= 1 else Geo.from_wire(S.call("decimate", mesh=g.wire(), ratio=max(m.ratio, 1e-4)))
    if m.decimate_type == "DISSOLVE":
        bm = B.BMesh()
        bm._load(g)
        B.dissolve_limit(bm, m.angle_limit)
        return bm._geo()
    S.unsupported("Decimate 'Un-Subdivide'", "use COLLAPSE or DISSOLVE")


def remesh(g, m, obj):
    lo, hi = _bounds(g)
    if m.mode == "VOXEL":
        size = m.voxel_size
    else:
        size = max(b - a for a, b in zip(lo, hi)) / (m.scale * 2 ** m.octree_depth)
    r = Geo.from_wire(S.call("remesh", mesh=g.wire(), voxel=size))
    r.s = [bool(m.use_smooth_shade)] * len(r.f)
    return r


def weld(g, m, obj):
    return g.weld(m.merge_threshold)


def triangulate(g, m, obj):
    out = Geo(g.v, e=g.e, loose=g.loose)
    uv = [] if g.uv else None
    for i, f in enumerate(g.f):
        for t in B.ear_clip([g.v[k] for k in f]) if len(f) >= max(4, m.min_vertices) else [range(len(f))]:
            out.f.append([f[k] for k in t])
            out.m.append(g.m[i])
            out.s.append(g.s[i])
            if g.uv:
                uv.append([g.uv[i][k] for k in t])
    out.uv = uv
    return out


def screw(g, m, obj):
    axis = [float(i == AX[m.axis]) for i in range(3)]
    base = Matrix.Identity(4)
    if m.object is not None:
        base = obj._world().inverted() @ m.object._world()
    inv, turns = base.inverted_safe(), max(1, int(m.iterations))
    steps = max(1, int(m.steps)) * turns
    angle, lift = m.angle * turns, m.screw_offset * turns
    full = abs(abs(angle) - 2 * math.pi) < 1e-6 and abs(lift) < 1e-9
    edges = list(g.edges()) + g.loose if not g.f else [k for k, u in g.edges().items() if len(u) == 1]
    n, out = len(g.v), Geo()
    for s in range(steps if full else steps + 1):
        t = base @ Matrix.Translation([c * lift * s / steps for c in axis]) @ Matrix.Rotation(
            angle * s / steps, 4, axis) @ inv
        out.v += g.copy().transform(t).v
    rings = len(out.v) // n
    # Faces sweep their outline and are dropped, so a partial turn stays open as in Blender.
    ways = {}
    for f in g.f:
        for a, b in zip(f, f[1:] + f[:1]):
            ways[min(a, b), max(a, b)] = (a, b)
    ends = {}
    for k in edges:
        for v in k:
            ends.setdefault(v, []).append(k)
    for first in edges:  # a wire profile runs the way its first edge does
        if first in ways:
            continue
        ways[first] = first
        for back in (False, True):
            v = first[0] if back else first[1]
            while len(ends[v]) == 2:
                k = next((e for e in ends[v] if e not in ways), None)
                if k is None:
                    break
                w = k[0] + k[1] - v
                ways[k] = (w, v) if back else (v, w)
                v = w
    for a, b in (ways[k] for k in edges):
        for s in range(steps):
            a0, b0 = s * n, ((s + 1) % rings) * n
            out.f.append([a + a0, b + a0, b + b0, a + b0])
            out.m.append(0)
            out.s.append(bool(m.use_smooth_shade))
    if m.use_merge_vertices:
        out.weld(max(m.merge_threshold, 1e-7))
    if m.use_normal_calculate:
        for fi in B.consistent_winding(out):
            out.f[fi].reverse()
        o = Vector(base.translation)
        k = Vector(base.to_3x3() @ Vector(axis))
        side = 0.0
        for f, no in zip(out.f, out.normals()):
            r = Vector([sum(out.v[i][c] for i in f) / len(f) for c in range(3)]) - o
            side += (r - k * r.dot(k)).dot(Vector(no))
        if side < 0:
            out.flip()
    if m.use_normal_flip:
        out.flip()
    return out


def simple_deform(g, m, obj):
    ax, mode = AX[m.deform_axis], m.deform_method
    base = Matrix.Identity(4)
    if m.origin is not None:
        base = obj._world().inverted() @ m.origin._world()
        g.transform(base.inverted_safe())
    lo, hi = _bounds(g)
    along = (2 if ax < 2 else 0) if mode == "BEND" else ax
    size = hi[along] - lo[along]
    a, b = lo[along] + size * m.limits[0], lo[along] + size * m.limits[1]
    k = (m.angle if mode in ("TWIST", "BEND") else m.factor) / max(1e-9, b - a)
    if mode == "BEND" and abs(k) < 1e-7:
        return g
    u, v = [(1, 2), (2, 0), (0, 1)][ax]
    for p in g.v:
        t = min(max(p[along], a), b)
        d = p[along] - t
        if mode == "BEND":
            th = t * k
            s, c = math.sin(th), math.cos(th)
            if ax == 0:
                y = p[1]
                p[1], p[2] = (y - 1 / k) * c + 1 / k + s * d, -(y - 1 / k) * s + c * d
            elif ax == 1:
                x = p[0]
                p[0], p[2] = (x - 1 / k) * c + 1 / k + s * d, -(x - 1 / k) * s + c * d
            else:
                y = p[1]
                p[0], p[1] = -(y - 1 / k) * s + c * d, (y - 1 / k) * c + 1 / k + s * d
        elif mode == "TWIST":
            s, c = math.sin(t * k), math.cos(t * k)
            p[u], p[v] = p[u] * c - p[v] * s, p[u] * s + p[v] * c
        elif mode == "TAPER":
            p[u] += p[u] * t * k
            p[v] += p[v] * t * k
        else:
            f = t * t * k - k + 1
            p[u] *= f
            p[v] *= f
            p[ax] = t * (1 + k) + d
    if m.origin is not None:
        g.transform(base)
    return g


def displace(g, m, obj):
    if m.texture is not None:
        S.warn("Displace '%s': procedural texture replaced by similar noise" % m.name)
    d = m.direction
    vn = g.vert_normals() if d == "NORMAL" else None
    for i, p in enumerate(g.v):
        t = m.texture._sample(p) if m.texture is not None else 1.0
        amt = (t - m.mid_level) * m.strength
        n = vn[i] if vn else [float(k == AX.get(d, -1)) for k in range(3)]
        for k in range(3):
            p[k] += n[k] * amt
    return g


def smooth(g, m, obj):
    bm, w = B.BMesh(), weights(g, m, obj)
    vs, _ = bm._load(g)
    for _ in range(int(m.iterations)):
        was = w and [list(v._co._v) for v in vs]
        B.smooth_verts(vs, m.factor / 2, (m.use_x, m.use_y, m.use_z))
        if w:
            _blend([v._co._v for v in vs], was, w)
    return bm._geo()


def cast(g, m, obj):
    if m.object is not None:
        S.unsupported("Cast around another object")
    use = (m.use_x, m.use_y, m.use_z)
    flat = m.cast_type == "CYLINDER"
    lens = [math.sqrt(sum(c * c for c in p)) for p in g.v]
    size, reach = m.radius if m.use_radius_as_size else m.size, m.radius if m.radius > 1e-7 else math.inf
    if m.cast_type == "CUBOID":
        box = [size] * 3 if size > 0 else [max(map(abs, b)) for b in zip(*_bounds(g))]
        for p in g.v:
            most = max((abs(c) / b for c, b in zip(p, box) if b > 0), default=0.0)
            if most > 1e-9 and max(map(abs, p)) <= reach:
                for k in range(3):
                    if use[k]:
                        p[k] = p[k] * (1 - m.factor) + p[k] / most * m.factor
        return g
    r = size if size > 0 else sum(lens) / max(1, len(lens))
    for p, n in zip(g.v, lens):
        n = math.hypot(p[0], p[1]) if flat else n
        if 1e-9 < n <= reach:
            for k in range(2 if flat else 3):
                if use[k]:
                    p[k] = p[k] * (1 - m.factor) + p[k] / n * r * m.factor
    return g


def edge_split(g, m, obj):
    bm = B.BMesh()
    bm._load(g)
    edges = {e for e in bm.edges if len(e._faces) == 2 and (
        (m.use_edge_angle and e.calc_face_angle(0) > m.split_angle) or (m.use_edge_sharp and not e.smooth))}
    B.split_edges(bm, edges)
    return bm._geo()


def curve(g, m, obj):
    if m.object is None:
        return g
    rel = obj._world().inverted() @ m.object._world()
    pts, cyc, sp = m.object.data._paths()[0]
    path = [p[0] for p in pts]
    if len(path) < 2:
        return g
    dirs, ups = m.object.data._frames(path, cyc, sp)
    n = len(path)
    if cyc:
        path, dirs, ups, n = path + path[:1], dirs + dirs[:1], ups + ups[:1], n + 1
    acc = [0.0]
    for a, b in zip(path, path[1:]):
        acc.append(acc[-1] + (b - a).length)
    inv = rel.inverted_safe()
    for p in g.v:
        q = inv @ Vector(p)
        x, y, z = q
        # Along the curve, to its left and up, for each deform axis.
        t, a, b = {"POS_X": (x, y, z), "POS_Y": (y, z, x), "POS_Z": (z, x, y),
                   "NEG_X": (-x, -z, -y), "NEG_Y": (-y, -x, -z), "NEG_Z": (-z, -y, -x)}[m.deform_axis]
        if cyc:
            t %= acc[-1]
        i = 0
        while i < n - 2 and acc[i + 1] < t:
            i += 1
        w = (t - acc[i]) / ((acc[i + 1] - acc[i]) or 1.0)
        f = min(1.0, max(0.0, w))
        c = path[i].lerp(path[i + 1], w)
        d, u = dirs[i].lerp(dirs[i + 1], f).normalized(), ups[i].lerp(ups[i + 1], f)
        side = u.cross(d).normalized()
        p[:] = rel @ (c + side * a + d.cross(side) * b)
    return g


_whole = True  # whether the modifier being run gets the vertices of the object's own mesh


def weights(g, m, obj, may_invert=True):
    """Weight of every vertex in the modifier's vertex group, or None without one."""
    group = obj.vertex_groups.get(m.vertex_group) if m.vertex_group else None
    if group is None:
        return None
    if not _whole:
        S.unsupported("A vertex group on '%s' after a modifier that changes the vertices" % m.name,
                      "move it up, or apply the ones before it")
    w = [group._w.get(i, 0.0) for i in range(g.info()[0])]
    return [1 - x for x in w] if may_invert and m.invert_vertex_group else w


def _blend(pts, was, w):
    """Move points back towards where they were."""
    for p, q, k in zip(pts, was, w):
        for c in range(3):
            p[c] = q[c] + (p[c] - q[c]) * k


def run(g, m, obj, whole):
    global _whole
    before, _whole = _whole, whole
    try:
        w = weights(g, m, obj) if m.type in _WEIGHTED else None
        was = w and [list(p) for p in g.v]
        g = D[m.type][0](g, m, obj)
        if w:
            _blend(g.v, was, w)
        elif m.type in _IGNORES_WEIGHTS and m.vertex_group:
            S.warn("%s modifier '%s': its vertex group is ignored" % (m.type.title(), m.name))
        return g
    finally:
        _whole = before


_WEIGHTED = {"DISPLACE", "CAST", "SIMPLE_DEFORM", "CURVE", "SHRINKWRAP"}
_IGNORES_WEIGHTS = {"WELD", "DECIMATE", "WEIGHTED_NORMAL"}
KEEPS_VERTS = _WEIGHTED | {"SMOOTH", "WEIGHTED_NORMAL", "TRIANGULATE"}


def keep(g, m, obj):
    """Shading-only modifiers."""
    return g


D = {
    "SUBSURF": (subsurf, dict(levels=1, render_levels=2, subdivision_type="CATMULL_CLARK", use_limit_surface=True,
                              use_creases=True, quality=3, uv_smooth="", boundary_smooth="ALL", use_custom_normals=False,
                              show_only_control_edges=True, use_adaptive_subdivision=False)),
    "BEVEL": (bevel, dict(width=0.1, segments=1, profile=0.5, limit_method="ANGLE", angle_limit=math.radians(30),
                          affect="EDGES", offset_type="OFFSET", use_clamp_overlap=True, harden_normals=False,
                          miter_outer="", miter_inner="", loop_slide=True, material=-1, mark_seam=False, width_pct=0.0,
                          mark_sharp=False, spread=0.1, profile_type="", vmesh_method="", face_strength_mode="",
                          vertex_group="", invert_vertex_group=False)),
    "BOOLEAN": (boolean, dict(operation="DIFFERENCE", object=None, collection=None, operand_type="OBJECT",
                              solver="EXACT", use_self=False, use_hole_tolerant=False, double_threshold=1e-6,
                              material_mode="INDEX")),
    "MIRROR": (mirror, dict(use_axis=[True, False, False], use_bisect_axis=[False] * 3,
                            use_bisect_flip_axis=[False] * 3, mirror_object=None, use_mirror_merge=True, use_clip=False,
                            merge_threshold=0.001, bisect_threshold=0.001, use_mirror_u=False, use_mirror_v=False,
                            use_mirror_vertex_groups=True)),
    "ARRAY": (array, dict(count=2, fit_type="FIXED_COUNT", fit_length=0.0, curve=None, use_relative_offset=True,
                          relative_offset_displace=[1.0, 0.0, 0.0], use_constant_offset=False,
                          constant_offset_displace=[1.0, 0.0, 0.0], use_object_offset=False, offset_object=None,
                          use_merge_vertices=False, use_merge_vertices_cap=False, merge_threshold=0.01, offset_u=0.0,
                          offset_v=0.0)),
    "SOLIDIFY": (solidify, dict(thickness=0.01, offset=-1.0, use_rim=True, use_rim_only=False, use_even_offset=False,
                                use_flip_normals=False, solidify_mode="EXTRUDE", material_offset=0,
                                material_offset_rim=0, use_quality_normals=False, thickness_clamp=0.0,
                                nonmanifold_thickness_mode="", nonmanifold_boundary_mode="", vertex_group="",
                                thickness_vertex_group=0.0)),
    "DECIMATE": (decimate, dict(decimate_type="COLLAPSE", ratio=1.0, angle_limit=math.radians(5), iterations=0,
                                use_collapse_triangulate=False, use_symmetry=False, symmetry_axis="X",
                                use_dissolve_boundaries=False, delimit=None, vertex_group="")),
    "REMESH": (remesh, dict(mode="VOXEL", voxel_size=0.1, octree_depth=4, scale=0.9, adaptivity=0.0, sharpness=1.0,
                            use_remove_disconnected=True, threshold=1.0, use_smooth_shade=False)),
    "WELD": (weld, dict(merge_threshold=0.001, mode="ALL", loose_edges=False, vertex_group="")),
    "TRIANGULATE": (triangulate, dict(quad_method="", ngon_method="", min_vertices=4, keep_custom_normals=False)),
    "SCREW": (screw, dict(angle=2 * math.pi, steps=16, render_steps=16, screw_offset=0.0, iterations=1, axis="Z",
                          object=None, use_merge_vertices=False, merge_threshold=0.01, use_smooth_shade=True,
                          use_normal_flip=False, use_normal_calculate=False, use_object_screw_offset=False,
                          use_stretch_u=False, use_stretch_v=False)),
    "SIMPLE_DEFORM": (simple_deform, dict(deform_method="TWIST", deform_axis="X", angle=math.radians(45),
                                          factor=math.radians(45), limits=[0.0, 1.0], origin=None, lock_x=False,
                                          lock_y=False, lock_z=False, vertex_group="")),
    "DISPLACE": (displace, dict(strength=1.0, mid_level=0.5, direction="NORMAL", texture=None, texture_coords="LOCAL",
                                texture_coords_object=None, space="LOCAL", vertex_group="")),
    "SMOOTH": (smooth, dict(factor=0.5, iterations=1, use_x=True, use_y=True, use_z=True, vertex_group="")),
    "CAST": (cast, dict(cast_type="SPHERE", factor=0.5, radius=0.0, size=0.0, use_x=True, use_y=True, use_z=True,
                        use_radius_as_size=True, object=None, vertex_group="")),
    "EDGE_SPLIT": (edge_split, dict(split_angle=math.radians(30), use_edge_angle=True, use_edge_sharp=True)),
    "MASK": (mask, dict(mode="VERTEX_GROUP", armature=None, vertex_group="", threshold=0.0, use_smooth=False)),
    "SHRINKWRAP": (shrinkwrap, dict(target=None, auxiliary_target=None, wrap_method="NEAREST_SURFACEPOINT",
                                    wrap_mode="ON_SURFACE", cull_face="OFF", offset=0.0, project_limit=0.0,
                                    use_project_x=False, use_project_y=False, use_project_z=False,
                                    use_positive_direction=True, use_negative_direction=False, use_invert_cull=False,
                                    subsurf_levels=0, vertex_group="")),
    "CURVE": (curve, dict(object=None, deform_axis="POS_X", vertex_group="")),
    "WEIGHTED_NORMAL": (keep, dict(weight=50, keep_sharp=False, mode="", thresh=0.01, use_face_influence=False, vertex_group="")),
}
for _, _d in D.values():
    if "vertex_group" in _d:
        _d.setdefault("invert_vertex_group", False)

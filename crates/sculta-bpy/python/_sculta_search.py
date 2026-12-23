"""Rays, nearest points and overlaps: mathutils.bvhtree, Object.ray_cast, Scene.ray_cast and Shrinkwrap.
The search itself runs in the kernel."""
import bisect
import itertools
import math
import struct
import sys
import types
from array import array

import _sculta as S
import mathutils
from bmesh import _ASK_SEARCH, Geo
from mathutils import Matrix, Vector

RAY, NEAREST, SMOOTH, VERTEX, WITHIN, _OVERLAP = range(6)  # kept in step with store.rs
FAR = 1.7e38


class Tree:
    """A mesh ready to be searched."""

    def __init__(self, g):
        self._ref = g.ref(True)

    def find(self, kind, pts, limit=FAR):
        """One tuple (face, x, y, z, nx, ny, nz, distance) per point, or per [origin, direction] for rays.
        A miss has face -1."""
        flat = array("d", itertools.chain.from_iterable(pts))
        n = len(flat) // (6 if kind == RAY else 3)
        out = array("d")
        out.frombytes(S.ask(struct.pack("<BIBdI", _ASK_SEARCH, self._ref.id, kind, limit, n) + flat.tobytes()))
        return list(zip(*[iter(out)] * 8))

    def one(self, kind, *vecs, limit=FAR):
        for v in vecs:
            if len(v) != 3:
                raise ValueError("expected a vector of 3 numbers, got %d" % len(v))
        h = self.find(kind, vecs, max(0.0, float(limit)))[0]
        return h if h[0] >= 0 else None


class BVHTree:
    def __init__(self, size=0):
        self._t = Tree(Geo())

    @classmethod
    def _of(cls, g):
        self = cls.__new__(cls)
        self._t = Tree(g)
        return self

    @classmethod
    def FromPolygons(cls, vertices, polygons, all_triangles=False, epsilon=0.0):
        g = Geo()
        g.v, g.f, g.m, g.s = list(vertices), list(polygons), [0], [0]
        n = len(g.v)
        for f in g.f:
            if min(f, default=0) < 0 or max(f, default=0) >= n:
                raise ValueError("BVHTree.FromPolygons: polygon %r uses a vertex that does not exist" % (tuple(f),))
        return cls._of(g)

    @classmethod
    def FromObject(cls, object, depsgraph=None, deform=True, render=False, cage=False, epsilon=0.0):
        return cls._of(object._evaluated_geo())

    @classmethod
    def FromBMesh(cls, bmesh, epsilon=0.0):
        return cls._of(bmesh._geo())

    @staticmethod
    def _tell(h):
        return (Vector(h[1:4]), Vector(h[4:7]), int(h[0]), h[7]) if h else (None, None, None, None)

    def ray_cast(self, origin, direction, distance=FAR):
        return self._tell(self._t.one(RAY, origin, direction, limit=distance))

    def find_nearest(self, origin, distance=FAR):
        return self._tell(self._t.one(NEAREST, origin, limit=distance))

    def find_nearest_range(self, origin, distance=FAR):
        return [self._tell(h) for h in self._t.find(WITHIN, [origin], distance)]

    def overlap(self, other_tree):
        out = array("I")
        out.frombytes(S.ask(struct.pack("<BIBI", _ASK_SEARCH, self._t._ref.id, _OVERLAP, other_tree._t._ref.id)))
        return list(zip(out[::2], out[1::2]))


mathutils.bvhtree = sys.modules["mathutils.bvhtree"] = types.ModuleType("mathutils.bvhtree")
mathutils.bvhtree.BVHTree = BVHTree

# Like Blender, objects are searched as they were at the last update of the scene.
_seen = {}
stale = _seen.clear


def _shape(o):
    """Evaluated mesh, with only what a search needs."""
    return Geo.of(o._evaluated_geo().ref(True))


def _tree(o):
    if id(o) not in _seen:
        _seen[id(o)] = o, Tree(_shape(o))
    return _seen[id(o)][1]


def _on_object(o, kind, vecs, limit):
    h = _tree(o).one(kind, *vecs, limit=limit)
    return (True, Vector(h[1:4]), Vector(h[4:7]), int(h[0])) if h else (False, Vector(), Vector(), -1)


def object_ray(o, origin, direction, distance=FAR, depsgraph=None):
    return _on_object(o, RAY, (origin, direction), distance)


def object_nearest(o, origin, distance=FAR, depsgraph=None):
    return _on_object(o, NEAREST, (origin,), distance)


def _whole_scene(placed):
    """All objects as one mesh in the world, with the first face of each."""
    whole, parts, first, n = Geo(), [], [], 0
    for o, mw in placed():
        g = _shape(o)
        faces = g.info()[1]
        if faces:
            first.append(n)
            n += faces
            parts.append((o, mw, g.transform(mw)))
    whole.extend(g for _, _, g in parts)
    return Tree(whole), first, parts


def scene_ray(placed, origin, direction, distance=FAR):
    """`placed()` lists (object, world matrix)."""
    if None not in _seen:
        _seen[None] = _whole_scene(placed)
    tree, first, parts = _seen[None]
    h = tree.one(RAY, origin, direction, limit=distance)
    if not h:
        return False, Vector(), Vector(), 0, None, Matrix.Identity(4)
    k = bisect.bisect_right(first, h[0]) - 1
    o, mw, _ = parts[k]
    return True, Vector(h[1:4]), Vector(h[4:7]), int(h[0]) - first[k], o, mw.copy()


def _snap(p, at, no, goal, mode):
    """Blender's placement of a point relative to the surface point found for it."""
    if mode == "ABOVE_SURFACE":
        return [a + n * goal for a, n in zip(at, no)]
    if goal == 0 and mode in ("ON_SURFACE", "OUTSIDE_SURFACE"):
        return list(at)
    away = [a - b for a, b in zip(p, at)]
    dist = math.sqrt(sum(c * c for c in away))
    side = 1.0 if sum(a * n for a, n in zip(away, no)) >= 0 else -1.0
    want = {"ON_SURFACE": side, "INSIDE": -1.0}.get(mode, 1.0)
    side *= want
    if mode in ("INSIDE", "OUTSIDE") and side * dist >= goal:
        return list(p)
    if dist > 1e-7:
        return [a + c * side * goal / dist for a, c in zip(at, away)]
    return [a + n * goal * want for a, n in zip(at, no)]


def shrinkwrap(g, m, obj):
    if m.target is None or not g.v:
        return g
    if m.wrap_method == "TARGET_PROJECT":
        S.unsupported("Shrinkwrap 'Target Normal Project'", "use NEAREST_SURFACEPOINT")
    if m.auxiliary_target is not None or m.cull_face != "OFF" or m.subsurf_levels:
        S.unsupported("Shrinkwrap with a second target, face culling or subdivision levels")
    target = m.target._evaluated_geo().copy()
    if not target.info()[0]:
        return g
    into = m.target._world().inverted_safe() @ obj._world()
    back, tree = into.inverted_safe(), Tree(target)
    pts = [into @ Vector(p) for p in g.v]
    if m.wrap_method == "PROJECT":
        axis = Vector([float(u) for u in (m.use_project_x, m.use_project_y, m.use_project_z)])
        dirs = [axis] * len(g.v) if axis.length else [Vector(n) for n in g.vert_normals()]
        best = [None] * len(g.v)
        turn, unturn = into.to_3x3(), into.to_3x3().transposed()
        for on, sign in ((m.use_positive_direction, 1.0), (m.use_negative_direction, -1.0)):
            rays = ((*p, *(turn @ (d * sign))) for p, d in zip(pts, dirs)) if on else ()
            for i, h in enumerate(tree.find(RAY, rays)):
                if h[0] >= 0:
                    at = back @ Vector(h[1:4])
                    d = math.dist(at, g.v[i])
                    if (not m.project_limit or d < m.project_limit) and (best[i] is None or d < best[i][0]):
                        best[i] = d, at, (unturn @ Vector(h[4:7])).normalized()
        for p, b in zip(g.v, best):
            if b:
                p[:] = _snap(p, b[1], b[2], m.offset, m.wrap_mode)
        return g
    vertex = m.wrap_method == "NEAREST_VERTEX"
    kind = VERTEX if vertex else SMOOTH if m.wrap_mode == "ABOVE_SURFACE" else NEAREST
    for p, q, h in zip(g.v, pts, tree.find(kind, pts)):
        if h[0] < 0:
            continue
        if vertex:
            k = (h[7] - m.offset) / h[7] if h[7] > 1e-7 else 1.0
            p[:] = [a + (b - a) * k for a, b in zip(p, back @ Vector(h[1:4]))]
        else:
            p[:] = back @ Vector(_snap(q, h[1:4], h[4:7], m.offset, m.wrap_mode))
    return g

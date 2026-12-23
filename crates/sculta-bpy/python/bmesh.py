"""bmesh: editable linked mesh, `bmesh.ops`, and the same operators as used by bpy.ops.mesh."""
import itertools
import math
import operator
import struct
import sys
import types as _pytypes
import weakref
from array import array

import _sculta as S
from mathutils import Matrix, Vector

# ---------------------------------------------------------------- plain geometry


def newell(pts):
    x = y = z = 0.0
    ax, ay, az = pts[-1]
    for bx, by, bz in pts:
        x += (ay - by) * (az + bz)
        y += (az - bz) * (ax + bx)
        z += (ax - bx) * (ay + by)
        ax, ay, az = bx, by, bz
    return x, y, z


def unit(v):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-30 else (0.0, 0.0, 0.0)


def ear_clip(pts):
    """Triangulate one polygon; returns index triples."""
    n = len(pts)
    if n == 3:
        return [(0, 1, 2)]
    if n == 4:
        p, q = newell([pts[0], pts[1], pts[2]]), newell([pts[0], pts[2], pts[3]])
        # Blender's fixed diagonal, unless the quad folds over it.
        return [(0, 1, 2), (0, 2, 3)] if sum(a * b for a, b in zip(p, q)) >= 0 else [(0, 1, 3), (1, 2, 3)]
    nx, ny, nz = newell(pts)
    drop = max(range(3), key=lambda i: abs((nx, ny, nz)[i]))
    sgn = 1.0 if (nx, ny, nz)[drop] > 0 else -1.0
    u, v = (drop + 1) % 3, (drop + 2) % 3
    P = [(p[u] * sgn, p[v]) for p in pts]

    def area(a, b, c):
        return (P[b][0] - P[a][0]) * (P[c][1] - P[a][1]) - (P[b][1] - P[a][1]) * (P[c][0] - P[a][0])
    idx, out, k = list(range(n)), [], 0

    def ear(k, least):
        a, b, c = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
        return area(a, b, c) > least and not any(
            area(a, b, p) >= 0 and area(b, c, p) >= 0 and area(c, a, p) >= 0
            for p in idx if p not in (a, b, c) and P[p] not in (P[a], P[b], P[c]))
    while len(idx) > 3:  # skip a corner after each ear, which avoids slivers
        order = [(k + i) % len(idx) for i in range(len(idx))]
        k = next((i for i in order if ear(i, 1e-14)), None)
        if k is None:
            k = next((i for i in order if ear(i, -1e-14)), order[0])
        out.append((idx[k - 1], idx[k], idx[(k + 1) % len(idx)]))
        del idx[k]
        k = (k + 1) % len(idx)
    out.append(tuple(idx))
    return out


def weld_map(pts, dist, movable=None):
    """Map each point index to its representative; nearest earlier point within `dist`."""
    cell = max(dist, 1e-9)
    grid, rep = {}, list(range(len(pts)))
    r2 = dist * dist + 1e-24
    order = range(len(pts)) if movable is None else sorted(range(len(pts)), key=lambda i: i in movable)
    for i in order:
        p = pts[i]
        c = [math.floor(x / cell) for x in p]
        if movable is None or i in movable:
            best = None
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        for j in grid.get((c[0] + dx, c[1] + dy, c[2] + dz), ()):
                            d = sum((a - b) ** 2 for a, b in zip(p, pts[j]))
                            if d <= r2 and (best is None or d < best[0]):
                                best = (d, j)
            if best:
                rep[i] = best[1]
                continue
        grid.setdefault(tuple(c), []).append(i)
    return rep


# Commands of the kernel's mesh store; kept in step with store.rs.
(_FREE, _NEW, _WELD, _NORMALS, _SOLIDIFY, _ATTRS, _COORDS, _DELETE, _JOIN, _TRANSFORM, _BALL) = range(1, 12)
(_ASK_INFO, _ASK_COORDS, _ASK_FACES, _ASK_ATTRS, _ASK_ALL, _ASK_BOUNDS, _ASK_SUBSURF,
 _ASK_SEARCH) = range(128, 136)
_MIXED = 0xFFFFFFFF
_u32s, _head = struct.Struct("<I").pack, struct.Struct("<BII").pack
#: Off, every operation runs in Python. The tests compare both.
STORE = sys.byteorder == "little" and array("I").itemsize == 4


class _Ref:
    """A mesh in the kernel's store. It never changes, so any number of Geo may share it."""
    __slots__ = ("id", "info", "points")
    _ids = itertools.count(1)

    def __init__(self, info=None):
        self.id, self.info = next(self._ids), info  # (verts, faces, corners, slot, smooth) once known
        self.points = None  # kept only for the shared icospheres

    def __del__(self):
        try:
            S.send(struct.pack("<BI", _FREE, self.id))
        except Exception:  # the interpreter is shutting down
            pass


def _per_face(vals):
    """One value for all faces, or a list."""
    if not vals or vals.count(vals[0]) == len(vals):
        return b"\1" + _u32s(int(vals[0]) if vals else 0)
    return b"\2" + array("I", vals).tobytes()


def _points(flat):
    """[x, y, z, x, ...] as a list of [x, y, z]."""
    it = iter(flat)
    return list(map(list, zip(it, it, it)))


def _split(corners, counts):
    """Cut a flat list into one tuple per face."""
    it = iter(corners)
    for n, run in itertools.groupby(counts):
        yield from itertools.islice(zip(*[it] * n), len(list(run))) if n else (() for _ in run)


def _place(rows, mirrored=False):
    return struct.pack("<B12d", mirrored, *rows[0], *rows[1], *rows[2])


class Geo:
    """Indexed mesh used between Mesh, BMesh, the modifiers and the kernel.

    With `_r` set the mesh is in the kernel's store and operations run there. Looking at a field copies the
    mesh here, after which it is an ordinary Python one again."""
    __slots__ = ("v", "f", "m", "s", "e", "loose", "uv", "o", "_r")
    _FIELDS = __slots__[:-1]

    def __init__(self, v=(), f=(), m=None, s=None, e=None, loose=None, uv=None, o=None):
        self._r = None
        self.v = [list(map(float, p)) for p in v]
        self.f = [list(p) for p in f]
        self.m = list(m) if m is not None else [0] * len(self.f)
        self.s = list(s) if s is not None else [False] * len(self.f)
        self.e = dict(e or {})          # (a, b) -> {"crease":, "bevel":, "sharp":, "seam":}
        self.loose = list(loose or [])  # edges without faces
        self.uv = uv                    # per face corner, or None
        self.o = o                      # edges in Blender's order and direction, or None

    def copy(self):
        if self._r:
            return Geo.of(self._r)
        return Geo(self.v, self.f, self.m, self.s, self.e, self.loose, self.uv, self.o)

    @classmethod
    def of(cls, ref):
        g = cls.__new__(cls)
        g._r = ref
        return g

    def __getattr__(self, name):
        if name not in Geo._FIELDS or self._r is None:
            raise AttributeError(name)
        self.peek()
        self._r = None  # the caller may change the lists
        return getattr(self, name)

    def __reduce__(self):
        g = self.copy().peek() if self._r else self
        return Geo, tuple(getattr(g, k) for k in Geo._FIELDS)

    def _has(self, name):
        """Whether a field is here already."""
        try:
            Geo.__dict__[name].__get__(self)
        except AttributeError:
            return False
        return True

    def peek(self, points_only=False):
        """Copy a stored mesh here and keep it in the store as well. For callers that only read."""
        if self._r is None:
            return self
        if self._has("f") or (points_only and self._has("v")):
            return self
        if points_only:
            self.v = _points(self.points())
            return self
        raw = S.ask(struct.pack("<BI", _ASK_ALL, self._r.id))
        nv, nf, nc, nl, no = struct.unpack_from("<5I", raw)
        pts, ints = array("d"), array("I")
        pts.frombytes(raw[20:20 + nv * 24])
        ints.frombytes(raw[20 + nv * 24:])
        at = nf + nc
        self.v, self.f = _points(pts), list(map(list, _split(ints[nf:at], ints[:nf])))
        self.m, self.s = ints[at:at + nf].tolist(), list(map(bool, ints[at + nf:at + 2 * nf]))
        at += 2 * nf
        pairs = ints[at:].tolist()
        pairs = list(zip(pairs[::2], pairs[1::2]))
        self.loose, self.o, self.e, self.uv = pairs[:nl], pairs[nl:], {}, None
        return self

    def ref(self, shape_only=False):
        """The stored mesh, sending it over first if need be. None if it has data the store lacks, unless only
        the shape matters."""
        if self._r or not shape_only and (not STORE or self.e or self.uv):
            return self._r
        chain = itertools.chain.from_iterable
        try:
            corners, flat = array("I", chain(self.f)), array("d", chain(self.v))
            if len(flat) != 3 * len(self.v):
                return None
            r = _Ref()
            S.send(b"".join((
                struct.pack("<BI5I", _NEW, r.id, len(self.v), len(self.f), len(corners), len(self.loose),
                            len(self.o or ())),
                flat.tobytes(), array("I", map(len, self.f)).tobytes(), corners.tobytes(), _per_face(self.m),
                _per_face(self.s), array("I", chain(self.loose)).tobytes(),
                array("I", chain(self.o or ())).tobytes())))
        except (OverflowError, TypeError):
            if shape_only:
                raise
            return None
        return r

    def _store(self, ref):
        for k in Geo._FIELDS:
            try:
                delattr(self, k)
            except AttributeError:
                pass
        self._r = ref
        return self

    def _do(self, op, data=b"", info=None):
        """New stored mesh made from this one, or None without the store."""
        src = self.ref()
        if src is None:
            return None
        r = _Ref(info and src.info)
        S.send(_head(op, r.id, src.id) + data)
        return Geo.of(r)

    def info(self):
        """(verts, faces, corners, slot, smooth); the last two are _MIXED when faces differ."""
        r = self._r
        if r is None:
            return len(self.v), len(self.f), 0, _MIXED, _MIXED
        if r.info is None:
            r.info = struct.unpack("<5I", S.ask(struct.pack("<BI", _ASK_INFO, r.id)))
        return r.info

    def attrs(self):
        """Material slot and smooth flag per face."""
        if self._r is None:
            return self.m, self.s
        _, n, _, slot, smooth = self.info()
        if slot != _MIXED and smooth != _MIXED:
            return [slot] * n, [bool(smooth)] * n
        raw = array("I")
        raw.frombytes(S.ask(struct.pack("<BI", _ASK_ATTRS, self._r.id)))
        return raw[:n].tolist(), list(map(bool, raw[n:]))

    def corners(self):
        """Vertices of each face, for reading."""
        if self._r is None or self._has("f"):
            return map(tuple, self.f)
        n, ints = self.info()[1], array("I")
        ints.frombytes(S.ask(struct.pack("<BI", _ASK_FACES, self._r.id)))
        return _split(ints[n:], ints[:n])

    def points(self):
        """Flat coordinates."""
        if self._r.points is not None:
            return self._r.points
        out = array("d")
        out.frombytes(S.ask(struct.pack("<BI", _ASK_COORDS, self._r.id)))
        return out

    def bounds(self):
        if self._r:
            b = struct.unpack("<6d", S.ask(struct.pack("<BI", _ASK_BOUNDS, self._r.id)))
            return list(b[:3]), list(b[3:])
        cs = list(zip(*self.v)) or [(0,), (0,), (0,)]
        return [min(c) for c in cs], [max(c) for c in cs]

    def with_points(self, flat):
        return self._do(_COORDS, flat.tobytes(), True)

    def with_attrs(self, m, s):
        return self._do(_ATTRS, _per_face(m) + _per_face(s))

    def edges(self):
        """edge -> faces, in first-use order."""
        out = {}
        for fi, f in enumerate(self.f):
            a = f[-1]
            for b in f:
                out.setdefault((a, b) if a < b else (b, a), []).append(fi)
                a = b
        return out

    def order(self):
        """Every edge once, as Blender would list it."""
        have, out = {}, {}
        for f in self.f:
            a = f[-1]
            for b in f:
                have[(a, b) if a < b else (b, a)] = None
                a = b
        have.update(dict.fromkeys(self.loose))
        if not self.o:
            return list(have)
        for a, b in self.o:
            k = (a, b) if a < b else (b, a)
            if k in have and k not in out:
                out[k] = (a, b)
        if len(out) < len(have):
            for k in have:
                out.setdefault(k, k)
        return list(out.values())

    def directed(self):
        """Order edges as a BMesh does when it is built face by face."""
        self.o = [(f[i - 1], f[i]) for f in self.f for i in range(len(f))]
        return self

    def normals(self):
        return [unit(newell([self.v[i] for i in f])) for f in self.f]

    def vert_normals(self):
        """Corner-angle weighted, as Blender computes them."""
        acc = [[0.0, 0.0, 0.0] for _ in self.v]
        for f, n in zip(self.f, self.normals()):
            k = len(f)
            for i in range(k):
                p = self.v[f[i]]
                a = unit([q - r for q, r in zip(self.v[f[i - 1]], p)])
                b = unit([q - r for q, r in zip(self.v[f[(i + 1) % k]], p)])
                w = math.acos(max(-1.0, min(1.0, a[0] * b[0] + a[1] * b[1] + a[2] * b[2])))
                t = acc[f[i]]
                t[0] += n[0] * w
                t[1] += n[1] * w
                t[2] += n[2] * w
        return [unit(t) for t in acc]

    def transform(self, mat):
        m = mat._m
        if self._r:
            return self._store(self._do(_TRANSFORM, _place(m, mat.is_negative), True)._r)
        self.v = [[r[0] * x + r[1] * y + r[2] * z + r[3] for r in m[:3]] for x, y, z in self.v]
        if mat.is_negative:
            self.flip()
        return self

    def flip(self):
        self.f = [f[::-1] for f in self.f]
        if self.uv:
            self.uv = [u[::-1] for u in self.uv]

    def append(self, o):
        self.extend((o,))

    def extend(self, others):
        """Append many meshes, each a Geo or (Geo, slots) to renumber its material slots. Work is proportional
        to what is added, not to the size of the result."""
        first, parts, others = self.ref(), [], iter(others)
        if first:
            parts.append(struct.pack("<IBI", first.id, 2, 0))
            held, held_slots = [first], []
            for o in others:
                g, slots = o if isinstance(o, tuple) else (o, ())
                r = g.ref()
                if r is None:  # start over in Python
                    others = itertools.chain([(Geo.of(h), s) for h, s in zip(held[1:], held_slots)], [o], others)
                    break
                held.append(r)
                held_slots.append(slots)
                parts.append(struct.pack("<IBI%dI" % len(slots), r.id, 2, len(slots), *slots))
            else:
                r = _Ref()
                S.send(struct.pack("<BII", _JOIN, r.id, len(parts)) + b"".join(parts))
                self._store(r)
                return
        listed = False  # self.o already names every edge, so it only needs the new ones
        self.uv = list(self.uv) if self.uv else None  # copies share the list
        for o in others:
            o, slots = o if isinstance(o, tuple) else (o, ())
            n = len(self.v)
            if self.o or o.o:
                if not listed:
                    self.o, listed = self.order(), True
                self.o += [(a + n, b + n) for a, b in o.order()]
            else:
                listed = False
            if self.uv and o.uv:
                self.uv += o.uv
            else:
                self.uv = None
            self.v += [list(p) for p in o.v]
            self.f += [[i + n for i in f] for f in o.f]
            self.m += [slots[min(m, len(slots) - 1)] for m in o.m] if slots else o.m
            self.s += o.s
            self.e.update({(a + n, b + n): dict(x) for (a, b), x in o.e.items()})
            self.loose += [(a + n, b + n) for a, b in o.loose]

    def remap(self, rep, keep_unused=False):
        """Merge vertices by representative, dropping collapsed and duplicate faces."""
        used, new, verts = {}, [], []
        if keep_unused:
            for i, r in enumerate(rep):
                if r == i:
                    used[i] = len(verts)
                    verts.append(self.v[i])

        def at(i):
            r = i
            while rep[r] != r:
                r = rep[r]
            if r not in used:
                used[r] = len(verts)
                verts.append(self.v[r])
            return used[r]
        m, s, seen, uv = [], [], set(), []
        for fi, f in enumerate(self.f):
            g, c = [], []
            for k, i in enumerate(f):
                j = at(i)
                if not g or g[-1] != j:
                    g.append(j)
                    c.append(k)
            while len(g) > 1 and g[0] == g[-1]:
                g.pop()
                c.pop()
            key = frozenset(g)
            if len(g) < 3 or len(key) < len(g) or key in seen:
                continue
            seen.add(key)
            new.append(g)
            m.append(self.m[fi])
            s.append(self.s[fi])
            if self.uv:
                uv.append([self.uv[fi][k] for k in c])

        def edge(a, b):
            a, b = at(a), at(b)
            return (a, b) if a < b else (b, a)
        e = {edge(*k): x for k, x in self.e.items()}
        loose = list(dict.fromkeys(x for x in (edge(*k) for k in self.loose) if x[0] != x[1]))
        if self.o:
            self.o = [(at(a), at(b)) for a, b in self.order()]
        self.v, self.f, self.m, self.s, self.loose = verts, new, m, s, loose
        self.e = {k: x for k, x in e.items() if k[0] != k[1]}
        self.uv = uv if self.uv else None
        return self

    def weld(self, dist, movable=None):
        return self.remap(weld_map(self.v, dist, movable), True)

    # kernel channel: the attribute id packs material slot and smooth flag
    def wire(self):
        return {"v": [c for p in self.v for c in p], "f": self.f,
                "m": [m * 2 + bool(s) for m, s in zip(self.m, self.s)]}

    @classmethod
    def from_wire(cls, w):
        v = w["v"]
        return cls([v[i:i + 3] for i in range(0, len(v), 3)], w["f"],
                   [a // 2 for a in w["m"]], [bool(a % 2) for a in w["m"]])

    def is_closed(self):
        return bool(self.f) and all(len(u) == 2 for u in self.edges().values())


def consistent_winding(g):
    """Make neighbouring faces agree, then point each connected piece outwards."""
    edges = {}
    for fi, f in enumerate(g.f):
        for i, b in enumerate(f):
            a = f[i - 1]
            edges.setdefault((a, b) if a < b else (b, a), []).append((fi, a < b))
    flip, seen = {}, set()
    for start in range(len(g.f)):
        if start in seen:
            continue
        flip[start], comp, stack = False, [start], [start]
        seen.add(start)
        while stack:
            fi = stack.pop()
            f = g.f[fi]
            for i, b in enumerate(f):
                a = f[i - 1]
                users = edges[(a, b) if a < b else (b, a)]
                if len(users) != 2:
                    continue
                o, fwd = users[0] if users[1][0] == fi else users[1]
                if o not in seen:
                    seen.add(o)
                    flip[o] = flip[fi] ^ (fwd == (a < b))
                    comp.append(o)
                    stack.append(o)
        pts = [g.v[i] for fi in comp for i in g.f[fi]]
        c = [sum(p[k] for p in pts) / len(pts) for k in range(3)]
        cs = set(comp)
        closed = all(len(edges[(a, b) if a < b else (b, a)]) == 2 for fi in comp
                     for a, b in zip(g.f[fi], g.f[fi][1:] + g.f[fi][:1]))
        score, far = 0.0, -1.0
        for fi in cs:
            fp = [[x - y for x, y in zip(g.v[i], c)] for i in g.f[fi]]
            n, sg = newell(fp), -1.0 if flip[fi] else 1.0
            mid = [sum(p[k] for p in fp) / len(fp) for k in range(3)]
            d = sum(x * y for x, y in zip(n, mid)) * sg
            if closed:
                score += d
            else:
                r = sum(x * x for x in mid)
                if r > far + 1e-9:
                    far, score = r, d
        if score < 0:
            for fi in comp:
                flip[fi] = not flip[fi]
    return [fi for fi, x in flip.items() if x]


# ---------------------------------------------------------------- linked elements

class _Elem:
    __slots__ = ("_bm", "_s", "index", "tag", "hide", "_ld")

    def __init__(self, bm):
        self._bm, self._s, self.index, self.tag, self.hide, self._ld = bm, False, -1, False, False, None

    @property
    def is_valid(self):
        return self._bm is not None

    def __getitem__(self, layer):
        if self._ld is None:
            self._ld = {}
        if layer not in self._ld:
            self._ld[layer] = layer.default()
        return self._ld[layer]

    def __setitem__(self, layer, val):
        if self._ld is None:
            self._ld = {}
        self._ld[layer] = val

    select = property(lambda s: s._s, lambda s, v: s.select_set(v))

    def select_set(self, val):
        self._s = bool(val)

    def hide_set(self, val):
        self.hide = bool(val)


class BMVert(_Elem):
    __slots__ = ("_co", "_edges", "_n", "_i")
    _LATER = {"tag": False, "hide": False, "_ld": None, "_n": None}

    def __init__(self, bm, co):
        super().__init__(bm)
        self._co, self._edges, self._n = Vector(co), {}, None

    def __getattr__(self, name):
        """Slots BMesh._points left out."""
        if name in BMVert._LATER:
            return BMVert._LATER[name]
        if name != "_edges":
            raise AttributeError("'BMVert' object has no attribute %r" % name)
        if self._bm is None:
            return {}
        self._bm._open()
        return self._edges

    co = property(operator.attrgetter("_co"), lambda s, v: s._co._set(v))
    link_edges = property(lambda s: list(s._edges))
    link_faces = property(lambda s: list(dict.fromkeys(f for e in s._edges for f in e._faces)))
    link_loops = property(lambda s: [lp for f in s.link_faces for lp in f.loops if lp.vert is s])
    is_wire = property(lambda s: not s.link_faces)
    is_boundary = property(lambda s: any(e.is_boundary for e in s._edges))
    is_manifold = property(lambda s: bool(s._edges) and all(e.is_manifold for e in s._edges))

    @property
    def normal(self):
        acc = Vector((0, 0, 0))
        for f in self.link_faces:
            vs = f._verts
            i = vs.index(self)
            a = vs[i - 1]._co - self._co
            b = vs[(i + 1) % len(vs)]._co - self._co
            acc += f.normal * a.angle(b, 0.0)
        return self._n.copy() if self._n is not None and acc.length < 1e-9 else acc.normalized()

    @normal.setter
    def normal(self, v):
        pass

    def normal_update(self):
        pass

    def calc_shell_factor(self):
        n, fs = self.normal, self.link_faces
        return 1.0 if not fs else sum(1 / max(1e-3, abs(f.normal.dot(n))) for f in fs) / len(fs)

    def calc_edge_angle(self, fallback=None):
        es = self.link_edges
        if len(es) != 2:
            return fallback
        return math.pi - (es[0].other_vert(self)._co - self._co).angle(es[1].other_vert(self)._co - self._co)

    def copy_from(self, o):
        self._s = o._s

    def __repr__(self):
        return "<BMVert index=%d>" % self.index


class BMEdge(_Elem):
    __slots__ = ("verts", "_faces", "seam", "smooth")

    def __init__(self, bm, a, b):
        super().__init__(bm)
        self.verts, self._faces, self.seam, self.smooth = (a, b), {}, False, True

    def select_set(self, val):
        self._s = bool(val)
        for v in self.verts:
            if val or "VERT" in self._bm.select_mode or not any(e._s for e in v._edges):
                v._s = self._s

    link_faces = property(lambda s: list(s._faces))
    link_loops = property(lambda s: [lp for f in s._faces for lp in f.loops if lp.edge is s])
    is_boundary = property(lambda s: len(s._faces) == 1)
    is_wire = property(lambda s: not s._faces)
    is_manifold = property(lambda s: len(s._faces) == 2)

    @property
    def is_contiguous(self):
        return len(self._faces) == 2 and self._fwd(0) != self._fwd(1)

    def _fwd(self, k):
        vs = list(self._faces)[k]._verts
        return vs[(vs.index(self.verts[0]) + 1) % len(vs)] is self.verts[1]

    def other_vert(self, v):
        a, b = self.verts
        return b if v is a else (a if v is b else None)

    def calc_length(self):
        return (self.verts[0]._co - self.verts[1]._co).length

    def calc_face_angle(self, fallback=None):
        fs = list(self._faces)
        if len(fs) != 2:
            if fallback is None:
                raise ValueError("BMEdge.calc_face_angle(): edge doesn't use 2 faces")
            return fallback
        return fs[0].normal.angle(fs[1].normal, 0.0)

    def calc_face_angle_signed(self, fallback=None):
        a = self.calc_face_angle(fallback)
        return a if self.is_convex else -a

    @property
    def is_convex(self):
        fs = list(self._faces)
        return len(fs) == 2 and fs[0].normal.dot(fs[1].calc_center_median() - fs[0].calc_center_median()) < 0

    def __repr__(self):
        return "<BMEdge index=%d>" % self.index


class BMLoop(_Elem):
    __slots__ = ("face", "vert")

    def __init__(self, bm, face, vert):
        super().__init__(bm)
        self.face, self.vert = face, vert

    @property
    def index(self):
        return self.face.loops.index(self)

    @index.setter
    def index(self, v):
        pass

    @property
    def link_loop_next(self):
        ls = self.face.loops
        return ls[(ls.index(self) + 1) % len(ls)]

    @property
    def link_loop_prev(self):
        ls = self.face.loops
        return ls[ls.index(self) - 1]

    @property
    def edge(self):
        return _find_edge(self.vert, self.link_loop_next.vert)

    def calc_angle(self):
        c = self.vert._co
        return (self.link_loop_prev.vert._co - c).angle(self.link_loop_next.vert._co - c, 0.0)


class BMFace(_Elem):
    __slots__ = ("_verts", "loops", "material_index", "smooth")

    def select_set(self, val):
        self._s = bool(val)
        mode = self._bm.select_mode
        faces_only = "VERT" not in mode and "EDGE" not in mode
        for e in self.edges:
            if val or not faces_only or not any(f._s for f in e._faces):
                e._s = self._s
        for v in self._verts:
            if val or "VERT" in mode or not any(e._s for e in v._edges):
                v._s = self._s

    def __init__(self, bm, verts):
        super().__init__(bm)
        self._verts = list(verts)
        self.loops = [BMLoop(bm, self, v) for v in self._verts]
        self.material_index, self.smooth = 0, False

    verts = property(lambda s: list(s._verts))

    @property
    def edges(self):
        vs = self._verts
        return [_find_edge(v, vs[(i + 1) % len(vs)]) for i, v in enumerate(vs)]

    @property
    def normal(self):
        return Vector(unit(newell([v._co._v for v in self._verts])))

    @normal.setter
    def normal(self, v):
        pass

    def normal_update(self):
        pass

    def normal_flip(self):
        self._verts.reverse()
        self.loops.reverse()

    def calc_area(self):
        return Vector(newell([v._co._v for v in self._verts])).length / 2

    def calc_perimeter(self):
        return sum(e.calc_length() for e in self.edges)

    def calc_center_median(self):
        n = len(self._verts)
        return Vector([sum(v._co._v[k] for v in self._verts) / n for k in range(3)])

    def calc_center_bounds(self):
        cs = list(zip(*(v._co._v for v in self._verts)))
        return Vector([(min(c) + max(c)) / 2 for c in cs])

    def calc_center_median_weighted(self):
        ws = [(self._verts[i - 1]._co - v._co).length + (self._verts[(i + 1) % len(self._verts)]._co - v._co).length
              for i, v in enumerate(self._verts)]
        t = sum(ws) or 1.0
        return Vector([sum(v._co._v[k] * w for v, w in zip(self._verts, ws)) / t for k in range(3)])

    def calc_tangent_edge(self):
        return max((e.verts[1]._co - e.verts[0]._co for e in self.edges), key=lambda d: d.length).normalized()

    def copy_from(self, o):
        self.material_index, self.smooth = o.material_index, o.smooth

    def copy(self, verts=True, edges=True):
        vs = [self._bm.verts.new(v._co) for v in self._verts] if verts else self._verts
        return self._bm.faces.new(vs, self)

    def __repr__(self):
        return "<BMFace index=%d, totverts=%d>" % (self.index, len(self._verts))


def _find_edge(a, b):
    for e in a._edges:
        if b in e.verts:
            return e
    return None


class _LoopUV:
    __slots__ = ("_uv", "select", "pin_uv")

    def __init__(self):
        self._uv, self.select, self.pin_uv = Vector((0, 0)), False, False

    uv = property(lambda s: s._uv, lambda s, v: s._uv._v.__setitem__(slice(None), [float(c) for c in v]))


class _Layer:
    def __init__(self, kind, name):
        self.kind, self.name = kind, name

    def default(self):
        return {"uv": _LoopUV, "float": float, "int": int, "string": bytes, "bool": bool,
                "color": lambda: Vector((1, 1, 1, 1)), "float_color": lambda: Vector((1, 1, 1, 1)),
                "float_vector": lambda: Vector((0, 0, 0)), "deform": dict}.get(self.kind, float)()


class _LayerSet:
    def __init__(self, kind):
        self._kind, self._l = kind, []

    def new(self, name="Layer"):
        self._l.append(_Layer(self._kind, name))
        return self._l[-1]

    def verify(self):
        return self._l[0] if self._l else self.new(
            {"uv": "UVMap"}.get(self._kind, self._kind))

    @property
    def active(self):
        return self._l[0] if self._l else None

    def get(self, name, default=None):
        return next((x for x in self._l if x.name == name), default)

    def __getitem__(self, k):
        return self._l[k] if isinstance(k, int) else self.get(k)

    def remove(self, layer):
        self._l.remove(layer)

    def __len__(self):
        return len(self._l)

    def __iter__(self):
        return iter(self._l)

    def __contains__(self, k):
        return self.get(k) is not None

    def keys(self):
        return [x.name for x in self._l]


class _Layers:
    def __init__(self):
        self._s = {}

    def __getattr__(self, kind):
        if kind.startswith("__"):
            raise AttributeError(kind)
        return self._s.setdefault(kind, _LayerSet(kind))


class _ElemSeq:
    def __init__(self, bm):
        self._bm, self._d, self._cache, self.layers, self.active = bm, {}, None, _Layers(), None

    def __getattr__(self, name):
        if name != "_d":
            raise AttributeError(name)
        self._bm._open()
        return self.__dict__["_d"]

    def _list(self):
        if self._cache is None:
            self._cache = list(self._d)
        return self._cache

    def _add(self, x):
        x.index = -1
        self._d[x] = None
        self._cache = None
        return x

    def _drop(self, x):
        del self._d[x]
        self._cache = None
        x._bm = None

    def __len__(self):
        return len(self._d)

    def __iter__(self):
        return iter(list(self._d))

    def __getitem__(self, i):
        return self._list()[i]

    def __contains__(self, x):
        return x in self._d

    def ensure_lookup_table(self):
        self.index_update()

    def index_update(self):
        for i, x in enumerate(self._list()):
            x.index = i

    def sort(self, key=None, reverse=False):
        self._d = dict.fromkeys(sorted(self._d, key=key or (lambda x: x.index), reverse=reverse))
        self._cache = None

    @property
    def is_dirty(self):
        return False


class BMVertSeq(_ElemSeq):
    def _list(self):
        return super()._list() if self._bm._later is None else self._bm._points()

    def __len__(self):
        bm = self._bm
        return len(self._d) if bm._later is None else len(bm._light) if bm._light else bm._later.info()[0]

    def __iter__(self):
        return iter(list(self._list()))

    def new(self, co=(0.0, 0.0, 0.0), example=None):
        return self._add(BMVert(self._bm, co))

    def remove(self, v):
        for e in v.link_edges:
            self._bm.edges.remove(e)
        self._drop(v)
        self._bm._cut = True


class BMEdgeSeq(_ElemSeq):
    def _ensure(self, a, b):
        return _find_edge(a, b) or self._link(a, b)

    def _link(self, a, b):
        e = self._add(BMEdge(self._bm, a, b))
        a._edges[e] = b._edges[e] = None
        return e

    def new(self, verts, example=None):
        a, b = verts
        if a is b:
            raise ValueError("edges.new(): BMEdge.verts: found the same (BMVert) used multiple times")
        if _find_edge(a, b):
            raise ValueError("edges.new(): this edge exists")
        return self._ensure(a, b)

    def get(self, verts, fallback=None):
        return _find_edge(*verts) or fallback

    def remove(self, e):
        for f in e.link_faces:
            self._bm.faces.remove(f)
        for v in e.verts:
            v._edges.pop(e, None)
        self._drop(e)


class BMFaceSeq(_ElemSeq):
    def new(self, verts, example=None):
        vs = list(verts)
        if len(vs) < 3:
            raise ValueError("faces.new(verts): expected 3 or more verts, not %d" % len(vs))
        if len(set(vs)) != len(vs):
            raise ValueError("faces.new(verts): found the same (BMVert) used multiple times")
        if self.get(vs):
            raise ValueError("faces.new(verts): face already exists")
        return self._make(vs, example)

    def _make(self, vs, example=None):
        f = self._add(BMFace(self._bm, vs))
        for i, v in enumerate(vs):
            self._bm.edges._ensure(vs[i - 1], v)._faces[f] = None
        if example is not None:
            f.copy_from(example)
        return f

    def get(self, verts, fallback=None):
        vs = set(verts)
        for f in next(iter(vs)).link_faces if vs else ():
            if len(f._verts) == len(vs) and vs == set(f._verts):
                return f
        return fallback

    def remove(self, f):
        for e in f.edges:
            if e:
                e._faces.pop(f, None)
        self._drop(f)


class BMesh:
    is_valid = True
    is_wrapped = False

    def __init__(self):
        self.verts, self.edges, self.faces = BMVertSeq(self), BMEdgeSeq(self), BMFaceSeq(self)
        self.loops = _pytypes.SimpleNamespace(layers=_Layers())
        self.select_mode, self.select_history = {"VERT"}, []
        self._mesh = None
        # A mesh nobody has looked into stays a Geo: elements are made when a script asks for them.
        self._later = None      # the Geo, or None once there are elements
        self._light = None      # its vertices, when only those have been asked for
        self._lent = None       # weak: result of the operator that made it, not read yet
        self._picked, self._numbered = (False,) * 3, False
        self._cut = False       # vertices were removed, so numbers no longer match the mesh it came from

    def _defer(self, g, picked=(False,) * 3, numbered=False):
        """Take over a Geo without making elements; False if this mesh is not empty or `g` cannot wait."""
        if not STORE or self._later is not None or self.verts._d or (g._r is None and (g.e or g.uv)):
            return False
        for s in (self.faces, self.edges, self.verts):
            del s._d
            s._cache = None
        self._later, self._light, self._lent, self._picked, self._numbered = g, None, None, picked, numbered
        return True

    def _settle(self):
        """Fill in an unread operator result before its elements change."""
        lent, self._lent = self._lent and self._lent(), None
        if lent is not None:
            lent.fill()

    def _points(self):
        """Vertices without their edges. Touching an edge opens the mesh."""
        if self._light is None:
            g, make, vec = self._later, BMVert.__new__, Vector.__new__
            picked, numbered, self._light = self._picked[0], self._numbered, []
            for i, p in enumerate(g.v if g._r is None else _points(g.points())):
                v = make(BMVert)
                v._bm, v._s, v._i, v.index = self, picked, i, i if numbered else -1
                co = v._co = vec(Vector)
                co._v = p if g._r else list(p)
                self._light.append(v)
        return self._light

    def _now(self):
        """The waiting Geo with any vertex a script moved."""
        if self._light:
            flat = array("d", itertools.chain.from_iterable([v._co._v for v in self._light]))
            g = self._later.with_points(flat)
            if g is None:
                g = self._later.copy()
                g.v = _points(flat)
            self._later = g
        return self._later

    def _open(self):
        """Make every element."""
        if self._later is None:
            return
        self._settle()
        g, light, picked = self._now(), self._light, self._picked
        self._later = self._light = None
        for s in (self.faces, self.edges, self.verts):
            s._d, s._cache = {}, None
        self._load(g.copy(), light)
        for s, on in zip((self.verts, self.edges, self.faces), picked):
            if on and not (light and s is self.verts):
                for x in s._d:
                    x._s = True
            if self._numbered:
                s.index_update()

    def _whole(self, seq, items):
        """Whether an operator got every element of a mesh that is still waiting."""
        return self._later is not None and items is seq

    def clear(self):
        self._later, self._light, self._lent, self._cut = None, None, None, True
        for s in (self.faces, self.edges, self.verts):
            s._d, s._cache = {}, None

    def free(self):
        self.clear()

    def copy(self):
        bm = BMesh()
        bm._load(self._geo())
        return bm

    def normal_update(self):
        pass

    def select_flush(self, val):
        for e in self.edges:
            e._s = all(v.select for v in e.verts)
        for f in self.faces:
            f._s = all(v.select for v in f._verts)

    def select_flush_mode(self):
        if "VERT" in self.select_mode:
            self.select_flush(True)
        elif "EDGE" in self.select_mode:
            for f in self.faces:
                f._s = all(e.select for e in f.edges)

    def calc_volume(self, signed=False):
        t = 0.0
        for f in self.faces:
            p = [v._co._v for v in f._verts]
            for a, b, c in ear_clip(p):
                (ax, ay, az), (bx, by, bz), (cx, cy, cz) = p[a], p[b], p[c]
                t += ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
        return t / 6 if signed else abs(t / 6)

    def calc_loop_triangles(self):
        return [tuple(f.loops[i] for i in t) for f in self.faces for t in ear_clip([v._co._v for v in f._verts])]

    def transform(self, matrix, filter=None):
        _affine(self, self.verts, matrix.to_4x4()._m)

    def _load(self, g, verts=None):
        """Append a Geo; returns its new (verts, faces). `verts` are vertices already made for it."""
        if verts is None:
            vs = [self.verts.new(p) for p in g.v]
        else:
            vs = verts
            for v in vs:
                v._edges = {}
            self.verts._d.update(dict.fromkeys(vs))
            self.verts._cache = None
        fs, edges = [], {}

        def edge(a, b):
            """Edge between two of the new vertices, looked up by index instead of searched for."""
            k = (a, b) if a < b else (b, a)
            e = edges.get(k)
            if e is None:
                e = edges[k] = self.edges._ensure(vs[a], vs[b]) if a == b else self.edges._link(vs[a], vs[b])
            return e
        for a, b in g.order() if g.o else ():
            edge(a, b)
        uv_layer = self.loops.layers.uv.verify() if g.uv else None
        for i, f in enumerate(g.f):
            nf = self.faces._add(BMFace(self, [vs[k] for k in f]))
            a = f[-1]
            for b in f:
                edge(a, b)._faces[nf] = None
                a = b
            nf.material_index, nf.smooth = g.m[i], bool(g.s[i])
            if uv_layer:
                for lp, uv in zip(nf.loops, g.uv[i]):
                    lp[uv_layer].uv = uv
            fs.append(nf)
        for a, b in g.loose:
            edge(a, b)
        crease = self.edges.layers.float
        for (a, b), x in g.e.items():
            e = _find_edge(vs[a], vs[b])
            if e is None:
                continue
            e.seam, e.smooth = x.get("seam", False), not x.get("sharp", False)
            for key, name in (("crease", "crease_edge"), ("bevel", "bevel_weight_edge")):
                if x.get(key):
                    layer = crease.get(name) or crease.new(name)
                    e[layer] = x[key]
        return vs, fs

    def _geo(self):
        if self._later is not None and not self.loops.layers.uv.active:
            return self._now().copy()
        ids = {v: i for i, v in enumerate(self.verts._d)}
        fs = list(self.faces)
        g = Geo([v._co._v for v in ids], [[ids[v] for v in f._verts] for f in fs],
                [f.material_index for f in fs], [f.smooth for f in fs])
        fl = self.edges.layers.float
        cl, bl = fl.get("crease_edge"), fl.get("bevel_weight_edge")
        g.o = order = []
        for e in self.edges:
            a, b = (ids[v] for v in e.verts)
            order.append((a, b))
            k = (a, b) if a < b else (b, a)
            if not e._faces:
                g.loose.append(k)
            x = {}
            if e.seam:
                x["seam"] = True
            if not e.smooth:
                x["sharp"] = True
            if cl and e[cl]:
                x["crease"] = e[cl]
            if bl and e[bl]:
                x["bevel"] = e[bl]
            if x:
                g.e[k] = x
        uv = self.loops.layers.uv.active
        if uv:
            g.uv = [[list(lp[uv].uv) for lp in f.loops] for f in fs]
        return g

    def _reload(self, g):
        self.clear()
        return self._load(g)

    def from_mesh(self, mesh, face_normals=True, vertex_normals=True, use_shape_key=False, shape_key_index=0):
        g, picked = mesh._geo(), [mesh._selected(k) for k in ("_v", "_e", "_p")]
        picked = [True if p is None or p and p.count(True) == len(p) else p for p in picked]
        if all(p is True or p is False for p in picked) and self._defer(g, tuple(picked), True):
            return
        empty = not self.verts
        self._cut = self._cut or not empty
        vs, fs = self._load(g)
        for new, picked in zip((vs, fs), (mesh._selected("_v"), mesh._selected("_p"))):
            for x, s in zip(new, [picked is None] * len(new) if picked in (None, False) else picked):
                x._s = s
        picked = mesh._selected("_e")
        if picked is None and empty:
            for e in self.edges:
                e._s = True
        elif picked is None or picked and any(picked):
            for me in mesh.edges:
                if me.select:
                    _find_edge(vs[me.vertices[0]], vs[me.vertices[1]])._s = True
        for s in (self.verts, self.edges, self.faces):
            s.index_update()

    def from_object(self, obj, depsgraph=None, cage=False, face_normals=True, vertex_normals=True):
        self._load(obj._evaluated_geo())

    def to_mesh(self, mesh):
        if self._later is not None:
            g, (v, e, f) = self._geo(), self._picked
            if self._later is not None:
                mesh._set_geo(g, {"_v": [x._s for x in self._light] if self._light else v, "_e": e, "_p": f},
                              not self._cut)
                return
        mesh._set_geo(self._geo(), {"_v": [v._s for v in self.verts], "_e": [e._s for e in self.edges],
                                    "_p": [f._s for f in self.faces]}, not self._cut)


def new(use_operators=True):
    return BMesh()


def from_edit_mesh(mesh):
    if mesh._edit is None:
        raise ValueError("bmesh.from_edit_mesh(): the mesh must be in edit mode")
    return mesh._edit


def update_edit_mesh(mesh, loop_triangles=True, destructive=True):
    pass


# ---------------------------------------------------------------- operators

def _split_geom(geom):
    vs, es, fs = [], [], []
    for x in geom:
        (vs if isinstance(x, BMVert) else es if isinstance(x, BMEdge) else fs).append(x)
    return vs, es, fs


def _all_verts(geom):
    vs, es, fs = _split_geom(geom)
    return list(dict.fromkeys(vs + [v for e in es for v in e.verts] + [v for f in fs for v in f._verts]))


def _move(verts, fn):
    for v in verts:
        v.co = fn(v._co)


def _affine(bm, verts, *steps):
    """Move vertices by each matrix (rows) in turn."""
    if bm._whole(bm.verts, verts) and bm._light is None:
        g = bm._later
        for m in steps:
            g = g and g._do(_TRANSFORM, _place(m), True)
        if g:
            bm._later = g
            return
    points = [v._co._v for v in verts]
    for (a, b, c, d), (e, f, g, h), (i, j, k, n) in (m[:3] for m in steps):
        for p in points:
            x, y, z = p
            p[0], p[1], p[2] = a * x + b * y + c * z + d, e * x + f * y + g * z + h, i * x + j * y + k * z + n


def _shift(t, sign=1.0):
    x, y, z = t
    return (1.0, 0.0, 0.0, sign * x + 0.0), (0.0, 1.0, 0.0, sign * y + 0.0), (0.0, 0.0, 1.0, sign * z + 0.0)


def _region_boundary(faces):
    """Directed boundary edges (a, b, face) of a set of faces."""
    sel, out = set(faces), []
    for f in faces:
        vs = f._verts
        for i, a in enumerate(vs):
            b = vs[(i + 1) % len(vs)]
            if sum(1 for o in _find_edge(a, b)._faces if o in sel) == 1:
                out.append((a, b, f))
    return out


def extrude_region(bm, geom, keep_orig=False):
    """Returns (new_verts, new_faces, side_faces, new_edges)."""
    vs, es, fs = _split_geom(geom)
    if not fs:
        ev = list(dict.fromkeys(v for e in es for v in e.verts))
        lone = [v for v in vs if v not in set(ev)]
        dup = {v: bm.verts.new(v._co) for v in ev + lone}
        for v, d in dup.items():
            d._n = v.normal
        sides, new_edges = [], []
        for e in es:
            a, b = e.verts
            if e._faces:  # continue the winding of the face the edge belongs to
                fv = next(iter(e._faces))._verts
                if fv[(fv.index(a) + 1) % len(fv)] is b:
                    a, b = b, a
            sides.append(bm.faces._make([a, b, dup[b], dup[a]], next(iter(e._faces), None)))
            new_edges.append(_find_edge(dup[a], dup[b]))
        for v in lone:
            new_edges.append(bm.edges._ensure(v, dup[v]))
        return list(dup.values()), [], sides, new_edges
    boundary = _region_boundary(fs)
    attached = any(len(_find_edge(a, b)._faces) > 1 for a, b, _ in boundary)
    sel = set(fs)
    dup = {v: bm.verts.new(v._co) for v in dict.fromkeys(v for f in fs for v in f._verts)}
    sides = []
    top = [bm.faces._make([dup[v] for v in f._verts], f) for f in fs]
    for a, b, f in boundary:
        sides.append(bm.faces._make([a, b, dup[b], dup[a]], f))
    if attached and not keep_orig:
        for f in fs:
            bm.faces.remove(f)
        for v in dup:
            for e in v.link_edges:
                if not e._faces:
                    bm.edges.remove(e)
            if not v._edges:
                bm.verts.remove(v)
    else:
        for f in sel:
            f.normal_flip()
    return list(dup.values()), top, sides, list(dict.fromkeys(e for f in top for e in f.edges))


def _inset_dirs(corners, even):
    """corners: vert -> list of inward in-plane unit vectors of its boundary edges."""
    out = {}
    for v, ts in corners.items():
        s = Vector((0, 0, 0))
        for t in ts:
            s += t
        if len(ts) >= 2 and even:
            d = 1 + ts[0].dot(ts[1])
            s = s / d if d > 1e-3 else ts[0]
        elif s.length > 1e-9:
            s = s.normalized()
        out[v] = s
    return out


def inset(bm, faces, thickness, depth=0.0, individual=False, even=True, use_boundary=True, outset=False,
          relative=False):
    """Returns the ring faces; the inset faces keep their identity."""
    ring, groups = [], [[f] for f in faces] if individual else [list(faces)]
    if outset:
        thickness = -thickness
    for group in groups:
        corners, edges = {}, []
        for a, b, f in _region_boundary(group):
            if not individual and not use_boundary and len(_find_edge(a, b)._faces) == 1:
                continue
            t = f.normal.cross(b._co - a._co).normalized()
            corners.setdefault(a, []).append(t)
            corners.setdefault(b, []).append(t)
            edges.append((a, b, f))
        dirs = _inset_dirs(corners, even)
        normals = {}
        if depth:
            for f in group:
                for v in f._verts:
                    normals[v] = normals.get(v, Vector((0, 0, 0))) + f.normal
        dup = {v: bm.verts.new(v._co + d * thickness) for v, d in dirs.items()}
        exemplars = {}
        for f in group:
            nv = [dup.get(v, v) for v in f._verts]
            if nv != f._verts:
                exemplars[f] = nv
        old = {f: f._verts for f in exemplars}
        for f, nv in exemplars.items():
            for e in f.edges:
                e._faces.pop(f, None)
            f._verts = nv
            for lp, v in zip(f.loops, nv):
                lp.vert = v
            for i, v in enumerate(nv):
                bm.edges._ensure(v, nv[(i + 1) % len(nv)])._faces[f] = None
        for vs in old.values():
            for i, v in enumerate(vs):
                e = _find_edge(v, vs[(i + 1) % len(vs)])
                if e and not e._faces and not any(x is v and y is vs[(i + 1) % len(vs)] for x, y, _ in edges):
                    v._edges.pop(e, None)
                    e.other_vert(v)._edges.pop(e, None)
                    bm.edges._drop(e)
        for a, b, f in edges:
            ring.append(bm.faces._make([a, b, dup[b], dup[a]], f))
        for v, n in normals.items():
            nv = dup.get(v, v)
            nv.co = nv._co + n.normalized() * depth
    return ring


def delete(bm, geom, context="VERTS"):
    if bm._light and context in ("VERTS", "VERT") and all(type(x) is BMVert and x._bm is bm for x in geom):
        bm._settle()
        g = bm._now()._do(_DELETE, _u32s(len(geom)) + array("I", [v._i for v in geom]).tobytes()) if geom else None
        if g:
            for v in geom:
                v._bm = None
            bm._later, bm._light, bm._cut = g, [v for v in bm._light if v._bm], True
            for i, v in enumerate(bm._light):
                v._i = i
        if g or not geom:
            return
    vs, es, fs = _split_geom(geom)
    context = {"VERT": "VERTS", "EDGE": "EDGES", "FACE": "FACES", "ONLY_FACE": "FACES_ONLY",
               "EDGE_FACE": "EDGES_FACES"}.get(context, context)
    if context == "VERTS":
        for v in vs:
            if v._bm:
                bm.verts.remove(v)
        return
    if context == "FACES_ONLY":
        for f in fs:
            bm.faces.remove(f)
        return
    around = set(_all_verts(es if context == "EDGES" else fs if context.startswith("FACES") else es + fs))
    if context in ("EDGES", "EDGES_FACES"):
        edges = es
    else:
        edges = []
        cand = dict.fromkeys(e for f in fs for e in f.edges)
        for f in fs:
            bm.faces.remove(f)
        edges = [e for e in cand if not e._faces]
    for e in edges:
        if e._bm:
            bm.edges.remove(e)
    for v in around:
        if v._bm and not v._edges:
            bm.verts.remove(v)


def merge_verts(bm, targetmap):
    """Move every key onto its value."""
    def root(v):
        while v in targetmap and targetmap[v] is not v:
            v = targetmap[v]
        return v
    faces = dict.fromkeys(f for v in targetmap for f in v.link_faces)
    wires = [e.verts for v in targetmap for e in v.link_edges if not e._faces]
    for f in faces:
        nv = []
        for v in f._verts:
            r = root(v)
            if not nv or nv[-1] is not r:
                nv.append(r)
        while len(nv) > 1 and nv[0] is nv[-1]:
            nv.pop()
        bm.faces.remove(f)
        if len(nv) >= 3 and len(set(nv)) == len(nv) and not bm.faces.get(nv):
            bm.faces._make(nv, f)
        elif len(nv) == 2:
            bm.edges._ensure(*nv)
    for a, b in wires:
        a, b = root(a), root(b)
        if a is not b:
            bm.edges._ensure(a, b)
    for v in targetmap:
        if v._bm and root(v) is not v:
            bm.verts.remove(v)


def remove_doubles(bm, verts, dist):
    if bm._whole(bm.verts, verts):
        bm._settle()
        if bm._light is None:
            n, g = len(verts), bm._later._do(_WELD, struct.pack("<d", dist))
            if g:
                bm._later = g
                bm._cut = bm._cut or len(verts) != n
                return n - len(verts)
    verts = list(verts)
    rep = weld_map([v._co._v for v in verts], dist)
    tm = {verts[i]: verts[r] for i, r in enumerate(rep) if r != i}
    if tm:
        merge_verts(bm, tm)
    return len(tm)


def recalc_normals(bm, faces=None):
    if bm._later is not None and (faces is None or faces is bm.faces):
        g = bm._now()._do(_NORMALS, info=True)
        if g:
            bm._later = g
            return
    faces = list(bm.faces if faces is None else faces)
    ids = {}
    g = Geo()
    for f in faces:
        g.f.append([ids.setdefault(v, len(ids)) for v in f._verts])
    g.v = [v._co._v for v in ids]
    for fi in consistent_winding(g):
        faces[fi].normal_flip()


def triangulate(bm, faces):
    out = []
    for f in list(faces):
        if len(f._verts) == 3:
            out.append(f)
            continue
        vs = f._verts
        tris = ear_clip([v._co._v for v in vs])
        bm.faces.remove(f)
        for t in tris:
            tv = [vs[i] for i in t]
            if not bm.faces.get(tv):
                out.append(bm.faces._make(tv, f))
    return out


def join_faces(bm, faces):
    """Merge a connected set of faces into one polygon, or None if its outline is not a single loop."""
    nxt = {}
    for a, b, _ in _region_boundary(faces):
        if a in nxt:
            return None
        nxt[a] = b
    if len(nxt) < 3:
        return None
    start = next(iter(nxt))
    loop, v = [start], nxt[start]
    while v is not start:
        loop.append(v)
        v = nxt.get(v)
        if v is None or len(loop) > len(nxt):
            return None
    if len(loop) != len(nxt):
        return None
    inner = [e for e in dict.fromkeys(e for f in faces for e in f.edges)
             if len(e._faces) > 1 and all(f in faces for f in e._faces)]
    area = max(faces, key=lambda f: f.calc_area())
    around = {v for f in faces for v in f._verts}
    for f in faces:
        bm.faces.remove(f)
    for e in inner:
        bm.edges.remove(e)
    for v in around:
        if not v._edges:
            bm.verts.remove(v)
    return bm.faces._make(loop, area)


def collapse(bm, edges):
    """Shrink each connected run of edges to a point."""
    group = {}
    for e in edges:
        a, b = (group.setdefault(v, [v]) for v in e.verts)
        if a is not b:
            a += b
            for v in b:
                group[v] = a
    ends = {}
    for e in edges:  # every edge counts both its ends
        for v in e.verts:
            ends.setdefault(id(group[v]), []).append(tuple(v._co._v))
    for vs in {id(g): g for g in group.values()}.values():
        pts = ends[id(vs)]
        vs[0].co = [sum(c) / len(pts) for c in zip(*pts)]
        merge_verts(bm, {v: vs[0] for v in vs[1:]})


def dissolve_degenerate(bm, edges, dist):
    """Remove edges without length and corners or faces without area, leaving no gaps."""
    edges, dist = list(edges), max(dist, 1e-12)
    ends = dict.fromkeys(v for e in edges for v in e.verts)
    collapse(bm, [e for e in edges if e.calc_length() < dist])
    todo = list(dict.fromkeys(f for v in ends for f in v.link_faces))
    for _ in range(20 * len(todo) + 20):  # each step normally settles a face; never go round in circles
        if not todo:
            break
        f = todo.pop()
        vs = f._verts if f._bm else ()
        for i, v in enumerate(vs):
            near, far = sorted((vs[i - 1], vs[(i + 1) % len(vs)]), key=lambda x: (x._co - v._co).length)
            u, w = near._co - v._co, far._co - v._co
            if u.dot(w) <= 0 or (u - w * (u.dot(w) / w.dot(w))).length >= dist \
                    or not (v in ends and near in ends and far in ends):
                continue
            spike = (near._co - far._co).length < dist  # cut it off where its sides meet
            long = _find_edge(v, far)
            others = [] if spike else [x for x in long._faces if x is not f]
            if any(near in x._verts for x in others):
                continue
            for x in others:  # the long side gains the corner that lies on it
                ring = list(x._verts)
                k = ring.index(v)
                ring.insert(k + 1 if ring[(k + 1) % len(ring)] is far else k, near)
                bm.faces.remove(x)
                todo.append(bm.faces._make(ring, x))
            rest = [x for x in vs if x is not v]
            bm.faces.remove(f)
            if len(rest) > 2 and not bm.faces.get(rest):
                todo.append(bm.faces._make(rest, f))
            if spike:
                merge_verts(bm, {far: near})
                todo += near.link_faces
            elif not long._faces:
                bm.edges.remove(long)
            break


def _dissolve_two_edge_verts(bm, verts, angle=None):
    for v in verts:
        if not v._bm or len(v._edges) != 2:
            continue
        a, b = (e.other_vert(v) for e in v._edges)
        if angle is not None and (v._co - a._co).angle(b._co - v._co, 0.0) > angle:
            continue
        faces = v.link_faces
        if any(len(f._verts) <= 3 for f in faces) or _find_edge(a, b):
            continue
        new = [([x for x in f._verts if x is not v], f) for f in faces]
        for _, f in new:
            bm.faces.remove(f)
        for nv, f in new:
            bm.faces._make(nv, f)
        if not faces:
            bm.edges._ensure(a, b)
        bm.verts.remove(v)


def dissolve_edges(bm, edges, use_verts=True):
    ends = set()
    for e in list(edges):
        if e._bm and len(e._faces) == 2:
            ends.update(e.verts)
            join_faces(bm, list(e._faces))
    if use_verts:
        _dissolve_two_edge_verts(bm, ends)


def dissolve_verts(bm, verts):
    for v in list(verts):
        if not v._bm:
            continue
        fs = v.link_faces
        if len(v._edges) == 2:
            _dissolve_two_edge_verts(bm, [v])
        elif fs and v.is_manifold and join_faces(bm, fs):
            pass
        elif v._bm:
            bm.verts.remove(v)


def dissolve_limit(bm, angle, verts=None, edges=None):
    edges = list(bm.edges if edges is None else edges)
    for e in sorted((e for e in edges if len(e._faces) == 2), key=lambda e: e.calc_face_angle(0.0)):
        if e._bm and len(e._faces) == 2:
            fs = list(e._faces)
            if fs[0].material_index == fs[1].material_index and e.calc_face_angle(0.0) <= angle + 1e-6:
                join_faces(bm, fs)
    _dissolve_two_edge_verts(bm, list(bm.verts if verts is None else verts), angle)


def edge_chains(edges):
    """Split edges into (verts, closed) chains, each running the way its first listed edge does."""
    rank = {e: i for i, e in enumerate(edges)}
    link = {}
    for e in edges:
        for v in e.verts:
            link.setdefault(v, []).append(e)
    left, out = dict.fromkeys(edges), []
    starts = [v for v, es in link.items() if len(es) == 1] + list(link)
    for s in starts:
        e = next((e for e in link[s] if e in left), None)
        if e is None:
            continue
        chain, v, used = [s], s, []
        while e is not None:
            used.append((e, v))
            del left[e]
            v = e.other_vert(v)
            if v is s:
                break
            chain.append(v)
            e = next((x for x in link[v] if x in left), None)
        e, a = min(used, key=lambda x: rank[x[0]])
        if e.verts[0] is not a:
            chain = [s] + chain[:0:-1] if v is s else chain[::-1]
        out.append((chain, v is s))
    return out


def bridge(bm, edges, cuts=0):
    edges = list(dict.fromkeys(edges))
    whole = [f for f in dict.fromkeys(f for e in edges for f in e._faces) if all(e in edges for e in f.edges)]
    for f in whole:  # selected caps open up so the tunnel connects
        bm.faces.remove(f)
    loops = edge_chains(edges)
    if len(loops) < 2:
        raise RuntimeError("Select at least two edge loops")
    if len(loops) > 2:  # nearest-neighbour order
        order, rest = [loops[0]], loops[1:]

        def mid(c):
            return [sum(v._co._v[k] for v in c[0]) / len(c[0]) for k in range(3)]
        while rest:
            m = mid(order[-1])
            rest.sort(key=lambda c: math.dist(m, mid(c)))
            order.append(rest.pop(0))
        loops = order
    out = []
    for (a, ca), (b, cb) in zip(loops, loops[1:]):
        if ca != cb:
            raise RuntimeError("bridge: cannot join an open loop to a closed one")
        swapped = len(a) < len(b)
        if swapped:
            a, b = b, a

        def centred(c):
            m = [sum(v._co._v[k] for v in c) / len(c) for k in range(3)]
            return [[x - y for x, y in zip(v._co._v, m)] for v in c]
        n, m = len(a), len(b)
        pa, best = centred(a), None
        for cand in (b, b[::-1]):
            pb = centred(cand)
            for r in range(m if ca else 1):
                if ca:
                    d = sum(math.dist(pa[i], pb[(i * m // n + r) % m]) for i in range(n))
                else:
                    d = sum(math.dist(a[i]._co._v, cand[i * (m - 1) // max(1, n - 1)]._co._v) for i in range(n))
                if best is None or d < best[0] - 1e-9:
                    best = (d, cand[r:] + cand[:r])
        b = best[1]
        # Wind the strip against a neighbouring face, if there is one.
        e = _find_edge(a[0], a[1])
        nb = next(iter(e._faces), None)
        rev = bool(nb) and nb._verts[(nb._verts.index(a[0]) + 1) % len(nb._verts)] is a[1]

        if nb is None:
            rev = swapped
            if ca:  # a free tunnel faces outward
                c, d = _mean(a), _mean(b)
                turn = sum(((u._co - c).cross(w._co - c) for u, w in zip(a, a[1:] + a[:1])), Vector((0, 0, 0)))
                rev = turn.dot(d - c) < 0

        def at(i):
            return b[(i * m // n) % m] if ca else b[i * (m - 1) // max(1, n - 1)]
        for i in range(n if ca else n - 1):
            j = (i + 1) % n
            q = [a[i], a[j], at(i + 1 if ca else j), at(i)]
            q = list(dict.fromkeys(q))
            if len(q) >= 3:
                out.append(bm.faces._make(q[::-1] if rev else q, nb))
    if cuts:
        cross = [e for f in out for e in f.edges if len(e._faces) >= 1 and e not in edges]
        subdivide(bm, list(dict.fromkeys(cross)), cuts)
    return out


def fill_loops(bm, edges, along="most", closed_only=True):
    """Free loops wind against most of their edges, or along (1) or against (-1) the first one."""
    out = []
    for chain, closed in edge_chains([e for e in edges if len(e._faces) < 2]):
        if len(chain) < 3 or bm.faces.get(chain) or closed_only and not closed:
            continue
        e = _find_edge(chain[0], chain[1])
        nb = next(iter(e._faces), None) if e else None
        if nb is None and closed:
            ring = [_find_edge(chain[i - 1], v).verts[1] is v for i, v in enumerate(chain)]
            if along == -1 or along == "most" and 2 * sum(ring) >= len(ring):
                chain = [chain[0]] + chain[:0:-1]
        elif nb is None and next(v for v in bm.verts if v is chain[0] or v is chain[-1]) is chain[-1]:
            chain = chain[::-1]
        if nb and nb._verts[(nb._verts.index(chain[0]) + 1) % len(nb._verts)] is chain[1]:
            chain = chain[::-1]
        out.append(bm.faces._make(chain, nb))
    return out


def fill_holes(bm, edges, sides=0):
    out = []
    for chain, closed in edge_chains([e for e in edges if len(e._faces) < 2]):
        if closed and len(chain) >= 3 and (not sides or len(chain) <= sides):
            out += fill_loops(bm, [_find_edge(v, chain[(i + 1) % len(chain)]) for i, v in enumerate(chain)])
    return out


def _cut_across(corners, full):
    """Faces for a polygon with two cut edges, or a quad with three. corners: [(vert, cuts on the edge after it)]."""
    n = len(corners)
    if sum(full) == 3:
        i = full.index(False) + 1
    else:
        i = next(k for k in range(n) if full[k] and (full[(k + 1) % n] or not full[k - 1]))
    corners = corners[i % n:] + corners[:i % n]
    vs, p = [v for v, _ in corners], corners[0][1]
    j = 2 if sum(full) == 3 else next(k for k in range(1, n) if corners[k][1])
    q = corners[j][1][::-1]
    out = [[vs[0], p[0], q[0], *vs[j + 1:]]]
    out += [[p[k], p[k + 1], q[k + 1], q[k]] for k in range(len(p) - 1)]
    if sum(full) == 3:
        m = corners[1][1]
        return out + [[p[-1], vs[1], m[0]], [p[-1], *m, q[-1]], [m[-1], vs[2], q[-1]]]
    return out + [[p[-1], *vs[1:j + 1], q[-1]]]


def subdivide(bm, edges, cuts=1, grid=True):
    cuts, sel = int(cuts), dict.fromkeys(edges)
    if cuts < 1 or not sel:
        return
    n = cuts + 1
    faces = dict.fromkeys(f for e in sel for f in e._faces)
    pts = {}
    for e in sel:
        a, b = e.verts
        mids = [bm.verts.new(a._co.lerp(b._co, k / n)) for k in range(1, n)]
        for v in mids:
            v._s = e.select
        pts[(a, b)], pts[(b, a)] = mids, mids[::-1]
    plans = [(f, [(v, pts.get((v, f._verts[(i + 1) % len(f._verts)]), [])) for i, v in enumerate(f._verts)])
             for f in faces]
    wires = [e for e in sel if not e._faces]
    chains = [[e.verts[0], *pts[e.verts], e.verts[1]] for e in wires]
    for f in faces:
        bm.faces.remove(f)
    for e in sel:
        bm.edges.remove(e)
    for c in chains:
        for a, b in zip(c, c[1:]):
            bm.edges._ensure(a, b)._s = True
    for f, corners in plans:
        full = [bool(m) for _, m in corners]
        made = []
        if grid and len(corners) == 4 and all(full):
            (a, ab), (b, bc), (c, cd), (d, da) = corners
            left, right = [a, *da[::-1], d], [b, *bc, c]
            rows = [[a, *ab, b]]
            for r in range(1, n):
                p, q = left[r], right[r]
                bottom, top = [a, *ab, b], [d, *cd[::-1], c]
                row = [p]
                for k in range(1, n):  # Coons patch, so uneven quads stay smooth
                    u, w = k / n, r / n
                    lin = bottom[k]._co.lerp(top[k]._co, w) + p._co.lerp(q._co, u) - a._co.lerp(
                        b._co, u).lerp(d._co.lerp(c._co, u), w)
                    row.append(bm.verts.new(lin))
                rows.append(row + [q])
            rows.append([d, *cd[::-1], c])
            for r0, r1 in zip(rows, rows[1:]):
                for k in range(n):
                    made.append([r0[k], r0[k + 1], r1[k + 1], r1[k]])
        elif grid and len(corners) == 3 and all(full):
            (a, ab), (b, bc), (c, ca) = corners
            left, right, rows = [a, *ca[::-1], c], [b, *bc, c], [[a, *ab, b]]
            for r in range(1, n):
                w = n - r
                rows.append([left[r]] + [bm.verts.new(left[r]._co.lerp(right[r]._co, k / w)) for k in range(1, w)]
                            + [right[r]])
            rows.append([c])
            for r0, r1 in zip(rows, rows[1:]):
                for k in range(len(r1)):
                    made.append([r0[k], r0[k + 1], r1[k]])
                    if k + 1 < len(r1):
                        made.append([r0[k + 1], r1[k + 1], r1[k]])
        elif sum(full) == 2 or (sum(full) == 3 and len(corners) == 4):
            made = _cut_across(corners, full)
        else:
            made = [[x for v, mids in corners for x in (v, *mids)]]
        for vs in made:
            nf = bm.faces._make(vs, f)
            nf._s = f.select
            for e in nf.edges:
                e._s = e.select or f.select


def _mean(verts):
    return Vector([sum(v._co._v[k] for v in verts) / len(verts) for k in range(3)])


def duplicate(bm, geom):
    vs, es, fs = _split_geom(geom)
    vmap = {v: bm.verts.new(v._co) for v in _all_verts(geom)}
    ne = [bm.edges._ensure(vmap[e.verts[0]], vmap[e.verts[1]]) for e in es]
    nf = [bm.faces._make([vmap[v] for v in f._verts], f) for f in fs]
    return vmap, ne, nf


def bisect_plane(bm, geom, co, no, dist=1e-6, clear_outer=False, clear_inner=False):
    """Split along a plane; returns the edges lying on it."""
    no = Vector(no).normalized()
    co = Vector(co)
    vs, es, fs = _split_geom(geom)
    side = {}
    for v in _all_verts(geom):
        d = (v._co - co).dot(no)
        side[v] = 0.0 if abs(d) <= max(dist, 1e-7) else d
    fs = list(dict.fromkeys(fs))
    es = list(dict.fromkeys(es + [e for f in fs for e in f.edges]))
    cut = {}
    for e in es:
        a, b = e.verts
        if side[a] * side[b] < 0:
            v = bm.verts.new(a._co.lerp(b._co, side[a] / (side[a] - side[b])))
            side[v] = 0.0
            cut[e] = v
    touched = dict.fromkeys(f for e in cut for f in e._faces)
    for f in fs:
        if any(side[v] > 0 for v in f._verts) and any(side[v] < 0 for v in f._verts):
            touched[f] = None
    for f in touched:
        loop = []
        for i, v in enumerate(f._verts):
            loop.append(v)
            e = _find_edge(v, f._verts[(i + 1) % len(f._verts)])
            if e in cut:
                loop.append(cut[e])
        n = f.normal
        bm.faces.remove(f)
        if f not in fs:
            bm.faces._make(loop, f)
            continue
        # Pair the crossing points in order along the cut line, as for a scanline fill.
        line = no.cross(n)
        on = [i for i, v in enumerate(loop) if side.get(v) == 0.0]
        cross = [i for i in on if side[loop[i - 1]] * side[loop[(i + 1) % len(loop)]] < 0]
        cross.sort(key=lambda i: loop[i]._co.dot(line))
        pieces = [loop]
        for i, j in zip(cross[::2], cross[1::2]):
            a, b = loop[i], loop[j]
            for k, p in enumerate(pieces):
                if a in p and b in p:
                    x, y = sorted((p.index(a), p.index(b)))
                    pieces[k:k + 1] = [p[x:y + 1], p[y:] + p[:x + 1]]
                    break
        for p in pieces:
            if len(p) >= 3:
                bm.faces._make(p, f)
    for e, v in cut.items():
        a, b = e.verts
        if not e._faces:
            wire = e in es and e not in touched
            bm.edges.remove(e)
            if wire:
                bm.edges._ensure(a, v)
                bm.edges._ensure(v, b)
    if clear_outer or clear_inner:
        dead = [v for v, d in side.items() if v._bm and ((d > 0 and clear_outer) or (d < 0 and clear_inner))]
        delete(bm, dead, "VERTS")
    on = {v for v, d in side.items() if d == 0.0 and v._bm}
    for v in list(on):
        if not v._edges:
            bm.verts.remove(v)
            on.discard(v)
    return [e for e in bm.edges if e.verts[0] in on and e.verts[1] in on]


def convex_hull(points):
    """Outward triangles (index triples) around `points`."""
    P = [tuple(p) for p in points]
    n = len(P)

    def sub(a, b):
        return (a[0] - b[0], a[1] - b[1], a[2] - b[2])

    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])

    def dot(a, b):
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    if n < 4:
        raise RuntimeError("convex hull needs at least 4 points")
    i0 = min(range(n), key=lambda i: P[i])
    i1 = max(range(n), key=lambda i: math.dist(P[i], P[i0]))
    ax = sub(P[i1], P[i0])
    size = math.sqrt(dot(ax, ax))
    i2 = max(range(n), key=lambda i: dot(*[cross(ax, sub(P[i], P[i0]))] * 2))
    nn = cross(ax, sub(P[i2], P[i0]))
    i3 = max(range(n), key=lambda i: abs(dot(nn, sub(P[i], P[i0]))))
    if size < 1e-12 or abs(dot(nn, sub(P[i3], P[i0]))) < 1e-12 * size ** 3:
        raise RuntimeError("convex hull: points are flat")
    eps = 1e-9 * size
    faces = {}

    def add(a, b, c):
        m = unit(cross(sub(P[b], P[a]), sub(P[c], P[a])))
        faces[(a, b, c)] = (m, dot(m, P[a]))
    if dot(nn, sub(P[i3], P[i0])) > 0:
        i1, i2 = i2, i1
    for t in ((i0, i1, i2), (i0, i3, i1), (i1, i3, i2), (i2, i3, i0)):
        add(*t)
    for i in range(n):
        if i in (i0, i1, i2, i3):
            continue
        vis = [t for t, (m, d) in faces.items() if dot(m, P[i]) - d > eps]
        if not vis:
            continue
        he = {(t[k], t[(k + 1) % 3]) for t in vis for k in range(3)}
        for t in vis:
            del faces[t]
        for a, b in he:
            if (b, a) not in he:
                add(a, b, i)
    return list(faces)


def solidify_geo(g, thickness, offset=-1.0, rim=True, even=False, flip=False, rim_mat=0, weights=None):
    """Blender's simple solidify: shells at (offset -+ 1) / 2 of the thickness along vertex normals."""
    stored = weights is None and g._do(
        _SOLIDIFY, struct.pack("<2d3Bd", thickness, offset, bool(rim), bool(even), bool(flip), rim_mat))
    if stored:
        return stored
    vn = g.vert_normals()
    scale = [1.0] * len(g.v)
    if even:
        fn, acc = g.normals(), [[] for _ in g.v]
        for f, n in zip(g.f, fn):
            for i in f:
                acc[i].append(sum(a * b for a, b in zip(n, vn[i])))
        scale = [1.0 / max(0.1, sum(c) / len(c)) if c else 1.0 for c in acc]
    if weights:
        scale = [a * b for a, b in zip(scale, weights)]
    outer, inner = (offset + 1) * thickness / 2, (offset - 1) * thickness / 2
    edges, nv, nf = g.edges(), len(g.v), len(g.f)

    def shell(d):
        return [[c + m * d * k for c, m in zip(p, n)] for p, n, k in zip(g.v, vn, scale)]
    out = Geo(shell(outer) + shell(inner), g.f, g.m, g.s)
    out.f += [[i + nv for i in reversed(f)] for f in g.f]
    out.m, out.s = g.m * 2, g.s * 2
    if rim:
        for fi in range(nf):
            f = g.f[fi]
            for i, a in enumerate(f):
                b = f[(i + 1) % len(f)]
                if len(edges[(min(a, b), max(a, b))]) == 1:
                    out.f.append([b, a, a + nv, b + nv])
                    out.m.append(g.m[fi] + rim_mat)
                    out.s.append(g.s[fi])
    if (thickness < 0) != flip:
        out.flip()
    return out


def bevel_geo(g, elems, width, segments=1, profile=0.5, measure="OFFSET", vertices=False, clamp=True):
    """Kernel bevel; `elems` are edge pairs, or vertex indices with `vertices`."""
    if width <= 0 or not elems:
        return g
    if not g.is_closed():
        S.unsupported("Bevel on an open mesh", "close it first, or build the rounded shape directly")
    shape = profile if segments > 1 else 0.25
    return Geo.from_wire(S.call("bevel", mesh=g.wire(), elems=elems, width=width, segments=max(1, int(segments)),
                                profile=shape, measure=measure, vertices=vertices, clamp=clamp))


def bevel(bm, geom, width, segments=1, profile=0.5, measure="OFFSET", affect="EDGES", clamp=False):
    vs, es, fs = _split_geom(geom)
    g = bm._geo()
    ids = {v: i for i, v in enumerate(bm.verts)}
    if affect == "VERTICES":
        elems = [ids[v] for v in vs]
    else:
        # Flat edges have nothing to round and would only add slivers.
        es = dict.fromkeys(es + [e for f in fs for e in f.edges])
        elems = [tuple(ids[v] for v in e.verts) for e in es if len(e._faces) == 2 and e.calc_face_angle(0.0) > 1e-3]
    old = {tuple(p) for p in g.v}
    before = {frozenset(tuple(g.v[i]) for i in f) for f in g.f}
    ng = bevel_geo(g, elems, width, segments, profile, measure, affect == "VERTICES", clamp)
    if ng is g:
        return [], [], []
    nv, nf = bm._reload(ng)
    verts = [v for v in nv if v._co.to_tuple() not in old]
    fresh = set(verts)
    faces = [f for f in nf if all(v in fresh for v in f._verts)
             and frozenset(v._co.to_tuple() for v in f._verts) not in before]
    return verts, [e for e in bm.edges if e.verts[0] in fresh and e.verts[1] in fresh], faces


# ---------------------------------------------------------------- primitives (Blender's vertex layout)

def circle_pts(n, r, z=0.0):
    return [(r * math.sin(2 * math.pi * i / n), r * math.cos(2 * math.pi * i / n), z) for i in range(n)]


def geo_cube(size=2.0):
    h = size / 2
    v = [(x * h, y * h, z * h) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    return Geo(v, [(0, 1, 3, 2), (2, 3, 7, 6), (6, 7, 5, 4), (4, 5, 1, 0), (2, 6, 4, 0), (7, 3, 1, 5)]).directed()


def geo_grid(xs=10, ys=10, size=2.0):
    """`xs` by `ys` faces."""
    h = size / 2
    v = [(-h + size * x / xs, -h + size * y / ys, 0) for y in range(ys + 1) for x in range(xs + 1)]
    w = xs + 1
    return Geo(v, [(y * w + x, y * w + x + 1, (y + 1) * w + x + 1, (y + 1) * w + x)
                   for y in range(ys) for x in range(xs)]).directed()


def geo_circle(n=32, r=1.0, fill="NOTHING"):
    v = [(-x, y, z) for x, y, z in circle_pts(n, r)]
    rim = [((i + 1) % n, i) for i in range(n)]
    if fill == "NGON":
        return Geo(v, [tuple(range(n))], o=rim)
    if fill == "TRIFAN":
        o = [e for i, (b, a) in enumerate(rim) for e in ((b + 1, a + 1), (b + 1, 0), (0, a + 1))]
        return Geo([(0, 0, 0)] + v, [(0, 1 + i, 1 + (i + 1) % n) for i in range(n)], o=o)
    return Geo(v, loose=[tuple(sorted(e)) for e in rim], o=rim)


def geo_cone(n=32, r1=1.0, r2=0.0, depth=2.0, fill="NGON"):
    """Cylinder, cone or frustum. `r1` is the bottom radius."""
    h = depth / 2
    if r1 <= 0 and r2 <= 0:
        raise RuntimeError("cone: both radii are zero")
    v, f, fan = [], [], fill == "TRIFAN"
    hubs = {}
    if fan:  # cap centres come first
        for key, r, z in (("b", r1, -h), ("t", r2, h)):
            if r > 0:
                hubs[key] = len(v)
                v.append((0, 0, z))
    o = len(v)
    if r1 > 0 and r2 > 0:
        v += [p for a, b in zip(circle_pts(n, r1, -h), circle_pts(n, r2, h)) for p in (a, b)]
        bottom, top = [o + 2 * i for i in range(n)], [o + 2 * i + 1 for i in range(n)]
    else:
        base, z, apex = (r1, -h, h) if r1 > 0 else (r2, h, -h)
        v += circle_pts(n, base, z) + [(0, 0, apex)]
        bottom, top = (list(range(o, o + n)), []) if r1 > 0 else ([], list(range(o, o + n)))
    for i in range(n):
        k = (i + 1) % n
        if fan and bottom:
            f.append((hubs["b"], bottom[i], bottom[k]))
        if fan and top:
            f.append((hubs["t"], top[k], top[i]))
        if bottom and top:
            f.append((bottom[i], top[i], top[k], bottom[k]))
        else:
            f.append((bottom[i], o + n, bottom[k]) if bottom else (top[k], o + n, top[i]))
    if fill == "NGON":
        if top:
            f.insert(max(0, n - 2) if bottom else len(f), (top[1], top[0], *top[:1:-1]))
        if bottom:
            f.insert(len(f) if top else max(0, n - 2), tuple(bottom))
        g = Geo(v, f, o=[])
        for i in range(n):
            k = (i + 1) % n
            if bottom and top:
                g.o += [(2 * i, 2 * k), (2 * k + 1, 2 * i + 1)] + [(0, 1)] * (i == 0) + [(2 * k + 1, 2 * k)]
            else:
                g.o += [(i, k), (n, i), (n, k)] if i else [(0, 1), (0, n), (n, 1)]
        return g
    return Geo(v, f).directed()


def geo_uv_sphere(us=32, vs=16, r=1.0):
    """Meridians from pole to pole, starting at +Y."""
    n, v = vs - 1, [(0, 0, r)]
    ids = []
    for i in range(us):
        a, col = 2 * math.pi * i / us, []
        for j in range(1, vs):
            t = math.pi * j / vs
            col.append(len(v))
            v.append((r * math.sin(t) * math.sin(a), r * math.sin(t) * math.cos(a), r * math.cos(t)))
            if i == 0 and j == vs - 1:
                v.append((0, 0, -r))
        ids.append(col)
    south, f = vs, []
    for i in range(us):
        a, b = ids[i], ids[(i + 1) % us]
        f += [(a[0], 0, b[0]), (south, a[-1], b[-1])]
        f += [(a[j + 1], a[j], b[j], b[j + 1]) for j in range(n - 1)]
    return Geo(v, f)


_ICO = [(0, 1, 2), (1, 0, 5), (0, 2, 3), (0, 3, 4), (0, 4, 5), (1, 5, 10), (2, 1, 6), (3, 2, 7), (4, 3, 8), (5, 4, 9),
        (1, 10, 6), (2, 6, 7), (3, 7, 8), (4, 8, 9), (5, 9, 10), (6, 10, 11), (7, 6, 11), (8, 7, 11), (9, 8, 11),
        (10, 9, 11)]


def geo_ico_sphere(subdiv=2, r=1.0):
    s, c = 2 / math.sqrt(5), 1 / math.sqrt(5)

    def ring(first, z):
        return [(s * math.cos(math.radians(first - 72 * i)), s * math.sin(math.radians(first - 72 * i)), z)
                for i in range(5)]
    v = [unit(p) for p in [(0, 0, -1), *ring(-36, -c), *ring(-72, c), (0, 0, 1)]]
    f = _ICO
    for _ in range(max(1, int(subdiv)) - 1):
        mid, nf = {}, []

        def m(a, b):
            k = (min(a, b), max(a, b))
            if k not in mid:
                mid[k] = len(v)
                v.append(unit([(x + y) / 2 for x, y in zip(v[a], v[b])]))
            return mid[k]
        for a, b, d in f:
            x, y, z = m(a, b), m(b, d), m(d, a)
            nf += [(a, x, z), (x, b, y), (z, y, d), (x, y, z)]
        f = nf
    return Geo([[k * r for k in p] for p in v], f).directed()


def geo_torus(R=1.0, r=0.25, major=48, minor=12):
    v, f = [], []
    for i in range(major):
        a = 2 * math.pi * i / major
        for j in range(minor):
            b = 2 * math.pi * j / minor
            d = R + r * math.cos(b)
            v.append((d * math.cos(a), d * math.sin(a), r * math.sin(b)))
    for i in range(major):
        k = (i + 1) % major
        for j in range(minor):
            n = (j + 1) % minor
            f.append((i * minor + j, k * minor + j, k * minor + n, i * minor + n))
    return Geo(v, f)


# ---------------------------------------------------------------- bmesh.ops

ops = _pytypes.ModuleType("bmesh.ops")


def _op(fn):
    def run(bm, **kw):
        known = fn.__code__.co_varnames[1:fn.__code__.co_argcount]
        for k in list(kw):
            if k not in known:
                S.warn("bmesh.ops.%s: ignored %s" % (fn.__name__[3:], k))
                del kw[k]
        return fn(bm, **kw) or {}
    setattr(ops, fn.__name__[3:], run)
    return run


def _ops_getattr(name):
    if name.startswith("__"):
        raise AttributeError(name)
    S.unsupported("bmesh.ops.%s" % name)


ops.__getattr__ = _ops_getattr


class _Lent(dict):
    """An operator result whose vertices are only made if somebody reads it."""

    def __init__(self, bm):
        super().__init__(verts=())
        self._bm = bm

    def fill(self):
        bm, self._bm = self._bm, None
        if bm is not None and bm._later is not None:
            bm._lent = None
            dict.__setitem__(self, "verts", list(bm._points()))

    def _reader(name):  # noqa: N805
        read = getattr(dict, name)

        def run(self, *a):
            self.fill()
            return read(self, *a)
        return run

    for _k in ("__getitem__", "get", "values", "items", "pop", "copy", "keys", "__iter__", "__repr__", "__eq__"):
        locals()[_k] = _reader(_k)
    del _k, _reader
    __hash__ = None


def _prim(bm, g, matrix):
    if matrix is not None:
        g.transform(matrix.to_4x4())
    if bm._defer(g):
        out = _Lent(bm)
        bm._lent = weakref.ref(out)
        return out
    vs, fs = bm._load(g)
    es = list(dict.fromkeys(e for v in vs for e in v._edges))
    return {"verts": vs, "edges": es, "faces": fs}


def _verts_out(d):
    return d if isinstance(d, _Lent) else {"verts": d["verts"]}


@_op
def op_create_cube(bm, size=1.0, matrix=None, calc_uvs=False):
    return _verts_out(_prim(bm, geo_cube(size), matrix))


@_op
def op_create_grid(bm, x_segments=1, y_segments=1, size=1.0, matrix=None, calc_uvs=False):
    return _verts_out(_prim(bm, geo_grid(max(1, x_segments), max(1, y_segments), size * 2), matrix))


@_op
def op_create_circle(bm, cap_ends=False, cap_tris=False, segments=32, radius=1.0, matrix=None, calc_uvs=False):
    fill = "NOTHING" if not cap_ends else "TRIFAN" if cap_tris else "NGON"
    return _verts_out(_prim(bm, geo_circle(segments, radius, fill), matrix))


@_op
def op_create_cone(bm, cap_ends=False, cap_tris=False, segments=32, radius1=1.0, radius2=0.0, depth=2.0, matrix=None,
                   calc_uvs=False):
    fill = "NOTHING" if not cap_ends else "TRIFAN" if cap_tris else "NGON"
    return _verts_out(_prim(bm, geo_cone(segments, radius1, radius2, depth, fill), matrix))


@_op
def op_create_uvsphere(bm, u_segments=32, v_segments=16, radius=1.0, matrix=None, calc_uvs=False):
    return _verts_out(_prim(bm, geo_uv_sphere(u_segments, v_segments, radius), matrix))


@_op
def op_create_icosphere(bm, subdivisions=1, radius=1.0, matrix=None, calc_uvs=False):
    return _verts_out(_prim(bm, _stored_ico(max(1, int(subdivisions)), radius), matrix))


_icos = {}


def _stored_ico(subdiv, r):
    """An icosphere made in the store, once for each size."""
    if not STORE or subdiv > 9:
        return geo_ico_sphere(subdiv, r)
    if (subdiv, r) not in _icos:
        if len(_icos) > 32:
            _icos.clear()
        base, faces = geo_ico_sphere(1, 1.0), 20 * 4 ** (subdiv - 1)
        ref = _icos[subdiv, r] = _Ref((faces // 2 + 2, faces, faces * 3, 0, 0))
        S.send(struct.pack("<BI36d60IId", _BALL, ref.id, *[c for p in base.v for c in p],
                           *[i for f in base.f for i in f], subdiv, r))
        if subdiv < 6:
            ref.points = Geo.of(ref).points()
    return Geo.of(_icos[subdiv, r])


@_op
def op_create_vert(bm, co=(0, 0, 0)):
    return {"vert": [bm.verts.new(co)]}


def _in_space(space, *steps):
    if space is None:
        return steps
    m = space.to_4x4()
    return (m._m, *steps, m.inverted_safe()._m)


@_op
def op_translate(bm, vec=(0, 0, 0), space=None, verts=()):
    _affine(bm, verts, *_in_space(space, _shift(vec)))


@_op
def op_scale(bm, vec=(1, 1, 1), space=None, verts=()):
    x, y, z = vec
    _affine(bm, verts, *_in_space(space, ((x, 0.0, 0.0, 0.0), (0.0, y, 0.0, 0.0), (0.0, 0.0, z, 0.0))))


@_op
def op_rotate(bm, cent=(0, 0, 0), matrix=None, verts=(), space=None):
    from mathutils import _to_mat3
    turn = [(*r, 0.0) for r in _to_mat3(matrix)._m]
    steps = (_shift(cent, -1.0), turn, _shift(cent)) if any(cent) else (turn,)
    _affine(bm, verts, *_in_space(space, *steps))


@_op
def op_transform(bm, matrix=None, space=None, verts=()):
    _affine(bm, verts, *_in_space(space, matrix.to_4x4()._m))


@_op
def op_extrude_face_region(bm, geom=(), use_keep_orig=False, use_normal_flip=False, edges_exclude=(),
                           use_normal_from_adjacent=False, use_dissolve_ortho_edges=False, skip_input_flip=False):
    nv, nf, sides, ne = extrude_region(bm, geom, use_keep_orig)
    return {"geom": nv + ne + nf}


@_op
def op_extrude_edge_only(bm, edges=(), use_normal_flip=False, use_select_history=False):
    nv, _, sides, ne = extrude_region(bm, list(edges))
    return {"geom": nv + ne + sides}


@_op
def op_extrude_vert_indiv(bm, verts=(), use_select_history=False):
    nv, _, _, ne = extrude_region(bm, list(verts))
    return {"verts": nv, "edges": ne}


@_op
def op_extrude_discrete_faces(bm, faces=(), use_normal_flip=False, use_select_history=False):
    out = []
    for f in list(faces):
        out += extrude_region(bm, [f])[1]
    return {"faces": out}


@_op
def op_inset_region(bm, faces=(), faces_exclude=(), use_boundary=False, use_even_offset=False, use_interpolate=False,
                    use_relative_offset=False, use_edge_rail=False, thickness=0.0, depth=0.0, use_outset=False):
    return {"faces": inset(bm, list(faces), thickness, depth, False, use_even_offset, use_boundary, use_outset)}


@_op
def op_inset_individual(bm, faces=(), thickness=0.0, depth=0.0, use_even_offset=False, use_interpolate=False,
                        use_relative_offset=False):
    return {"faces": inset(bm, list(faces), thickness, depth, True, use_even_offset)}


@_op
def op_bevel(bm, geom=(), offset=0.0, offset_type="OFFSET", profile_type="SUPERELLIPSE", segments=1, profile=0.0,
             affect="VERTICES", clamp_overlap=False, material=-1, loop_slide=False, mark_seam=False, mark_sharp=False,
             harden_normals=False, miter_outer="SHARP", miter_inner="SHARP", spread=0.0,
             vmesh_method="ADJ", face_strength_mode="NONE", custom_profile=None):
    vs, es, fs = bevel(bm, list(geom), offset, segments, profile, offset_type, affect, clamp_overlap)
    return {"verts": vs, "edges": es, "faces": fs}


@_op
def op_subdivide_edges(bm, edges=(), cuts=1, use_grid_fill=False, use_single_edge=False, use_only_quads=False):
    old = set(bm.verts), set(bm.edges), set(bm.faces)
    subdivide(bm, list(edges), cuts, use_grid_fill)
    inner = [x for x in bm.verts if x not in old[0]] + [x for x in bm.edges if x not in old[1]] \
        + [x for x in bm.faces if x not in old[2]]
    return {"geom_inner": inner, "geom_split": inner, "geom": inner}


@_op
def op_remove_doubles(bm, verts=(), dist=0.0, use_connected=False):
    if bm._whole(bm.verts, verts) and bm._light is None and bm._lent is None:
        g = bm._later._do(_WELD, struct.pack("<d", dist))  # nobody asks how many merged
        if g:
            bm._later = g
            return
    remove_doubles(bm, verts, dist)


@_op
def op_find_doubles(bm, verts=(), keep_verts=(), dist=0.0):
    vs = list(verts)
    return {"targetmap": {vs[i]: vs[r] for i, r in enumerate(weld_map([v._co._v for v in vs], dist)) if r != i}}


@_op
def op_weld_verts(bm, targetmap=None, use_centroid=False):
    merge_verts(bm, targetmap or {})


@_op
def op_pointmerge(bm, verts=(), merge_co=(0, 0, 0)):
    vs = list(verts)
    vs[0].co = merge_co
    merge_verts(bm, {v: vs[0] for v in vs[1:]})


@_op
def op_delete(bm, geom=(), context="VERTS"):
    delete(bm, list(geom), context)


@_op
def op_dissolve_faces(bm, faces=(), use_verts=False):
    r = join_faces(bm, list(dict.fromkeys(faces)))
    return {"region": [r] if r else []}


@_op
def op_dissolve_edges(bm, edges=(), use_verts=False, use_face_split=False, angle_threshold=0.0):
    dissolve_edges(bm, edges, use_verts)
    return {"region": []}


@_op
def op_dissolve_verts(bm, verts=(), use_face_split=False, use_boundary_tear=False):
    dissolve_verts(bm, verts)


@_op
def op_dissolve_limit(bm, angle_limit=0.0, use_dissolve_boundaries=False, verts=(), edges=(), delimit=None):
    dissolve_limit(bm, angle_limit, list(verts), list(edges))
    return {"region": []}


@_op
def op_dissolve_degenerate(bm, dist=0.0, edges=()):
    dissolve_degenerate(bm, edges, dist)


@_op
def op_collapse(bm, edges=(), uvs=False):
    collapse(bm, list(edges))


@_op
def op_triangulate(bm, faces=(), quad_method="BEAUTY", ngon_method="BEAUTY"):
    return {"faces": triangulate(bm, faces), "edges": []}


@_op
def op_join_triangles(bm, faces=(), angle_face_threshold=0.7, angle_shape_threshold=0.7, cmp_seam=False,
                      cmp_sharp=False, cmp_uvs=False, cmp_vcols=False, cmp_materials=False, topology_influence=0.0,
                      deselect_joined=False):
    return {"faces": tris_to_quads(bm, faces, angle_face_threshold)}


def tris_to_quads(bm, faces, angle):
    tris, out, cand = set(f for f in faces if len(f._verts) == 3), [], []
    for e in dict.fromkeys(e for f in tris for e in f.edges):
        if len(e._faces) == 2 and all(f in tris for f in e._faces):
            a = e.calc_face_angle(0.0)
            if a <= angle:
                p, q = e.verts
                r, s = (next(v for v in f._verts if v not in e.verts) for f in e._faces)
                vs = [p._co, r._co, q._co, s._co]
                skew = sum(abs(math.pi / 2 - (vs[i - 1] - vs[i]).angle(vs[(i + 1) % 4] - vs[i], 0)) for i in range(4))
                cand.append((a + skew, len(cand), e))
    for _, _, e in sorted(cand):
        fs = list(e._faces) if e._bm else []
        if len(fs) == 2 and all(f in tris for f in fs):
            out.append(join_faces(bm, fs))
    return out


@_op
def op_recalc_face_normals(bm, faces=()):
    recalc_normals(bm, faces)


@_op
def op_reverse_faces(bm, faces=(), flip_multires=False):
    for f in faces:
        f.normal_flip()


@_op
def op_bridge_loops(bm, edges=(), use_pairs=False, use_cyclic=False, use_merge=False, merge_factor=0.5, twist_offset=0):
    fs = bridge(bm, list(edges))
    return {"faces": fs, "edges": []}


@_op
def op_holes_fill(bm, edges=(), sides=0):
    return {"faces": fill_holes(bm, list(edges), sides)}


@_op
def op_edgeloop_fill(bm, edges=(), mat_nr=0, use_smooth=False):
    return {"faces": fill_loops(bm, list(edges), 1)}


@_op
def op_edgenet_fill(bm, edges=(), mat_nr=0, use_smooth=False, sides=0):
    return {"faces": fill_loops(bm, list(edges))}


@_op
def op_triangle_fill(bm, use_beauty=False, use_dissolve=False, edges=(), normal=None):
    return {"geom": triangulate(bm, fill_loops(bm, list(edges), -1))}


@_op
def op_contextual_create(bm, geom=(), mat_nr=0, use_smooth=False):
    return dict(zip(("faces", "edges"), contextual_create(bm, list(geom))))


def contextual_create(bm, geom):
    vs, es, fs = _split_geom(geom)
    if len(fs) > 1:
        r = join_faces(bm, fs)
        return [r] if r else [], []
    chains = edge_chains(es) if es else []
    if len(chains) == 1 and len(chains[0][0]) >= 3:
        return fill_loops(bm, es, closed_only=False), []
    if len(chains) == 2 and not any(c for _, c in chains):
        a, b = chains[0][0], chains[1][0]
        if (a[-1]._co - b[0]._co).length > (a[-1]._co - b[-1]._co).length:
            b = b[::-1]
        return [bm.faces._make(a + b)], []
    vs = _all_verts(geom)
    if len(vs) == 2:
        return [], [bm.edges._ensure(*vs)]
    if len(vs) >= 3:  # loose points: order them around their centre
        c = _mean(vs)
        n = Vector((0, 0, 0))
        for a, b in zip(vs, vs[1:]):
            k = (a._co - c).cross(b._co - c)
            n += k if k.dot(n) >= 0 else -k
        x = (vs[0]._co - c).normalized()
        y = n.normalized().cross(x)
        vs.sort(key=lambda v: math.atan2((v._co - c).dot(y), (v._co - c).dot(x)))
        return [bm.faces._make(vs)], []
    return [], []


@_op
def op_spin(bm, geom=(), cent=(0, 0, 0), axis=(0, 0, 1), dvec=(0, 0, 0), angle=0.0, space=None, steps=1,
            use_merge=False, use_normal_flip=False, use_duplicate=False):
    return {"geom_last": spin(bm, list(geom), cent, axis, dvec, angle, steps, use_merge, use_duplicate)}


def spin(bm, geom, cent, axis, dvec, angle, steps, merge=False, dupli=False):
    c, last = Vector(cent), geom
    first = _all_verts(geom)
    r = Matrix.Rotation(angle / steps, 3, axis)
    for _ in range(int(steps)):
        if dupli:
            vmap, ne, nf = duplicate(bm, last)
            nv = list(vmap.values())
        else:
            nv, nf, _, ne = extrude_region(bm, last)
        _move(nv, lambda p: r @ (p - c) + c + Vector(dvec))
        last = nv + ne + nf
    if merge and abs(abs(angle) - 2 * math.pi) < 1e-5 and not dupli:
        remove_doubles(bm, [v for v in first + _all_verts(last) if v._bm], 1e-5)
        last = [x for x in last if x._bm]
    return last


@_op
def op_mirror(bm, geom=(), matrix=None, merge_dist=0.0, axis="X", mirror_u=False, mirror_v=False, mirror_udim=False,
              use_shapekey=False):
    # The copied faces point inward, as in Blender.
    return {"geom": _mirror(bm, geom, matrix, merge_dist, axis, False)}


def _mirror(bm, geom, matrix, merge_dist, axis, flip):
    vmap, ne, nf = duplicate(bm, list(geom))
    m = matrix.to_4x4() if matrix is not None else Matrix.Identity(4)
    s = [1.0, 1.0, 1.0, 1.0]
    s["XYZ".index(axis)] = -1.0
    t = m @ Matrix.Diagonal(s) @ m.inverted_safe()
    _move(vmap.values(), lambda p: t @ p)
    if flip:
        for f in nf:
            f.normal_flip()
    if merge_dist > 0:
        merge_verts(bm, {b: a for a, b in vmap.items() if (a._co - b._co).length <= merge_dist})
    return [x for x in [*vmap.values(), *ne, *nf] if x._bm]


def symmetrize(bm, geom, direction="NEGATIVE_X", dist=1e-4):
    d = direction.replace("-", "NEGATIVE_").replace("POSITIVE_", "")
    d = d if d.startswith("NEGATIVE_") or len(d) == 1 else d
    axis, neg = "XYZ".index(d[-1]), d.startswith("NEGATIVE")
    n = [0.0, 0.0, 0.0]
    n[axis] = 1.0  # NEGATIVE_X copies the -X half onto +X
    bisect_plane(bm, [*bm.verts, *bm.edges, *bm.faces], (0, 0, 0), n, dist, clear_outer=neg, clear_inner=not neg)
    _mirror(bm, [*bm.verts, *bm.edges, *bm.faces], None, dist, "XYZ"[axis], True)


@_op
def op_symmetrize(bm, input=(), direction="-X", dist=1e-4, use_shapekey=False):
    symmetrize(bm, input, direction, dist)
    return {"geom": [*bm.verts, *bm.edges, *bm.faces]}


@_op
def op_duplicate(bm, geom=(), dest=None, use_select_history=False, use_edge_flip_from_face=False):
    vmap, ne, nf = duplicate(dest or bm, list(geom))
    return {"geom": [*vmap.values(), *ne, *nf], "vert_map": vmap}


@_op
def op_split(bm, geom=(), dest=None, use_only_faces=False):
    geom = list(geom)
    vmap, ne, nf = duplicate(bm, geom)
    delete(bm, geom, "FACES")
    return {"geom": [*vmap.values(), *ne, *nf]}


@_op
def op_split_edges(bm, edges=(), verts=(), use_verts=False):
    split_edges(bm, set(edges))
    return {"edges": list(edges)}


def split_edges(bm, edges):
    """Tear faces apart along `edges`."""
    for v in dict.fromkeys(v for e in edges for v in e.verts):
        left, fans = dict.fromkeys(v.link_faces), []
        while left:
            f = next(iter(left))
            del left[f]
            fan, stack = [f], [f]
            while stack:
                for e in stack.pop().edges:
                    if v in e.verts and e not in edges:
                        for o in e._faces:
                            if o in left:
                                del left[o]
                                fan.append(o)
                                stack.append(o)
            fans.append(fan)
        for fan in fans[1:]:
            nv = bm.verts.new(v._co)
            for f in fan:
                vs = [nv if x is v else x for x in f._verts]
                keep = {e for e in f.edges if e in edges}
                bm.faces.remove(f)
                bm.faces._make(vs, f)
                edges |= {_find_edge(*(nv if x is v else x for x in e.verts)) for e in keep}
    for e in list(bm.edges):
        if e in edges and not e._faces:
            bm.edges.remove(e)


@_op
def op_convex_hull(bm, input=(), use_existing_faces=False):
    vs = _all_verts(input)
    made = []
    for t in convex_hull([v._co._v for v in vs]):
        tv = [vs[i] for i in t]
        made.append(bm.faces.get(tv) or bm.faces._make(tv))
    used = {v for f in made for v in f._verts}
    inner = [v for v in vs if v not in used]
    es = list(dict.fromkeys(e for f in made for e in f.edges))
    return {"geom": [*used, *es, *made], "geom_interior": inner, "geom_unused": [], "geom_holes": []}


@_op
def op_solidify(bm, geom=(), thickness=0.0):
    _, _, fs = _split_geom(geom)
    if len(fs) != len(bm.faces):
        S.unsupported("bmesh.ops.solidify on part of a mesh")
    nv, nf = bm._reload(solidify_geo(bm._geo(), thickness, -1.0))
    return {"geom": nv + nf}


def smooth_verts(verts, factor, use=(True, True, True)):
    new = {}
    for v in verts:
        es = v._edges
        if es:
            m = _mean([e.other_vert(v) for e in es])
            new[v] = v._co.lerp(m, factor)
    for v, p in new.items():
        v.co = [b if u else a for a, b, u in zip(v._co, p, use)]


@_op
def op_smooth_vert(bm, verts=(), factor=0.5, mirror_clip_x=False, mirror_clip_y=False, mirror_clip_z=False,
                   clip_dist=0.0, use_axis_x=False, use_axis_y=False, use_axis_z=False):
    smooth_verts(list(verts), factor, (use_axis_x, use_axis_y, use_axis_z))


@_op
def op_bisect_plane(bm, geom=(), dist=0.0, plane_co=(0, 0, 0), plane_no=(0, 0, 1), use_snap_center=False,
                    clear_outer=False, clear_inner=False):
    es = bisect_plane(bm, list(geom), plane_co, plane_no, dist, clear_outer, clear_inner)
    vs = list(dict.fromkeys(v for e in es for v in e.verts))
    return {"geom_cut": vs + es, "geom": [*bm.verts, *bm.edges, *bm.faces]}


def poke(bm, faces, offset=0.0):
    out = []
    for f in list(faces):
        c = bm.verts.new(f.calc_center_median_weighted() + f.normal * offset)
        vs = f._verts
        bm.faces.remove(f)
        out += [bm.faces._make([v, vs[(i + 1) % len(vs)], c], f) for i, v in enumerate(vs)]
    return out


@_op
def op_poke(bm, faces=(), offset=0.0, center_mode="MEDIAN_WEIGHTED", use_relative_offset=False):
    return {"faces": poke(bm, faces, offset), "verts": []}


@_op
def op_beautify_fill(bm, faces=(), edges=(), use_restrict_tag=False, method="AREA"):
    return {"geom": list(faces)}


@_op
def op_planar_faces(bm, faces=(), iterations=1, factor=1.0):
    return {"geom": list(faces)}


@_op
def op_connect_verts(bm, verts=(), faces_exclude=(), check_degenerate=False):
    sel, out = set(verts), []
    for f in list(bm.faces):
        on = [i for i, v in enumerate(f._verts) if v in sel]
        if len(on) == 2 and (on[1] - on[0]) not in (1, len(f._verts) - 1):
            vs, (i, j) = f._verts, on
            bm.faces.remove(f)
            bm.faces._make(vs[i:j + 1], f)
            bm.faces._make(vs[j:] + vs[:i + 1], f)
            out.append(_find_edge(vs[i], vs[j]))
    return {"edges": out}


types = _pytypes.ModuleType("bmesh.types")
for _c in (BMesh, BMVert, BMEdge, BMFace, BMLoop, BMVertSeq, BMEdgeSeq, BMFaceSeq):
    setattr(types, _c.__name__, _c)
utils = _pytypes.ModuleType("bmesh.utils")
utils.face_split = lambda face, va, vb, **k: ops.connect_verts(face._bm, verts=[va, vb])
utils.face_flip = lambda face: face.normal_flip()
utils.vert_dissolve = lambda v: dissolve_verts(v._bm, [v])
sys.modules.update({"bmesh.ops": ops, "bmesh.types": types, "bmesh.utils": utils})

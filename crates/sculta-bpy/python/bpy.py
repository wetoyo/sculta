"""bpy: Blender's data model on top of Sculta. Operators are in _sculta_ops.py."""
import contextlib
import itertools
import math
import operator
import os
import re
import sys
import types as _pytypes
from array import array

import _sculta as S
import _sculta_modifiers as M
import _sculta_search as _search
import bmesh as B
from bmesh import Geo
from mathutils import Color, Euler, Matrix, Quaternion, Vector, linear_to_srgb


def _mod(name):
    m = _pytypes.ModuleType("bpy." + name)
    sys.modules["bpy." + name] = m
    return m


# ---------------------------------------------------------------- helpers

class Loose:
    """Settings with no effect on geometry (render, world, viewport): any attribute may be read or set."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        v = self.__dict__[name] = Loose()
        return v

    def __call__(self, *a, **k):
        return Loose()

    def __getitem__(self, k):
        return self.__dict__.setdefault("[%r]" % (k,), Loose())

    def __setitem__(self, k, v):
        self.__dict__["[%r]" % (k,)] = v

    def __iter__(self):
        return iter(())

    def __len__(self):
        return 0

    def __bool__(self):
        return False

    def __contains__(self, k):
        return False

    def __float__(self):
        return 0.0

    def __int__(self):
        return 0


class Record(Loose):
    """A real object (light, node, constraint) with open-ended settings."""

    def __bool__(self):
        return True


class ToolSettings(Record):
    vertex_group_weight = 1.0

    @property
    def mesh_select_mode(self):
        return [context._selmode == t for t in ("VERT", "EDGE", "FACE")]

    @mesh_select_mode.setter
    def mesh_select_mode(self, on):
        # With several modes on, the finest one decides what a selection means.
        context._selmode = next((t for t, x in zip(("VERT", "EDGE", "FACE"), on) if x), "VERT")
        for m in data.meshes:
            if m._edit is not None:
                m._edit.select_mode = {context._selmode}
                m._edit.select_flush_mode()


class Named(list):
    """Ordered collection with access by index or name."""

    def __getitem__(self, k):
        if isinstance(k, str):
            for x in self:
                if x.name == k:
                    return x
            raise KeyError('bpy_prop_collection[key]: key "%s" not found' % k)
        return list.__getitem__(self, k)

    def get(self, k, default=None):
        return next((x for x in self if x.name == k), default)

    def __contains__(self, k):
        return any(x.name == k for x in self) if isinstance(k, str) else any(x is k for x in self)

    def find(self, k):
        return next((i for i, x in enumerate(self) if x.name == k), -1)

    def keys(self):
        return [x.name for x in self]

    def values(self):
        return list(self)

    def items(self):
        return [(x.name, x) for x in self]

    def foreach_get(self, attr, seq):
        out = []
        for x in self:
            v = getattr(x, attr)
            out.extend(v) if hasattr(v, "__len__") else out.append(v)
        seq[:] = out

    def foreach_set(self, attr, seq):
        seq, i = list(seq), 0
        for x in self:
            v = getattr(x, attr)
            n = len(v) if hasattr(v, "__len__") else 0
            setattr(x, attr, seq[i:i + n] if n else type(v)(seq[i]))
            i += n or 1


class Strict:
    """Accepts only declared attributes. Blender would raise for the rest; here they are reported and skipped,
    since versions differ in which settings exist."""

    def __setattr__(self, k, v):
        if k.startswith("_") or k in self.__dict__ or hasattr(type(self), k):
            object.__setattr__(self, k, v)
        else:
            S.warn("ignored %s.%s" % (type(self).__name__, k))

    def _init(self, **kw):
        self.__dict__.update(kw)


def _vecprop(slot, cls=Vector):
    def get(self):
        return self.__dict__[slot]

    def put(self, val):
        cur = self.__dict__[slot]
        if isinstance(val, Euler) and cls is Euler:
            cur.order = val.order
        cur[:] = list(val) if hasattr(val, "__len__") else [val] * len(cur)
    return property(get, put)


class ID(Strict):
    _coll = None

    def __init__(self, name):
        self._init(_name=name, _listed=False, _props={}, users=1, use_fake_user=False, library=None, tag=False, asset_data=None)

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, val):
        c = getattr(data, self._coll, None) if self._coll else None
        if c is None:
            self._name = val
        else:
            c._rename(self, str(val))

    name_full = name
    is_evaluated = False
    original = property(lambda s: s)

    def __getitem__(self, k):
        return self._props[k]

    def __setitem__(self, k, v):
        self._props[k] = v

    def __contains__(self, k):
        return k in self._props

    def __delitem__(self, k):
        del self._props[k]

    def get(self, k, default=None):
        return self._props.get(k, default)

    def keys(self):
        return self._props.keys()

    def __repr__(self):
        return "bpy.data.%s['%s']" % (self._coll, self._name)

    def animation_data_create(self):
        return Loose()

    def animation_data_clear(self):
        pass

    animation_data = None

    def keyframe_insert(self, *a, **k):
        S.warn("animation is ignored: Sculta keeps the pose at the end of the script")
        return True

    def update_tag(self, **k):
        pass

    def id_type_unsupported(self):
        pass


class DataColl:
    """bpy.data.<kind>"""

    def __init__(self, cls, make=None):
        self._cls, self._make, self._items = cls, make, []
        self._names, self._next = set(), {}  # names in use; base name -> first number that may be free

    def _unique(self, name):
        if name not in self._names:
            return name
        base = re.sub(r"\.\d{3,}$", "", name)
        i = self._next.get(base, 1)
        while "%s.%03d" % (base, i) in self._names:
            i += 1
        self._next[base] = i
        return "%s.%03d" % (base, i)

    def _release(self, name):
        self._names.discard(name)
        base, dot, number = name.rpartition(".")
        if dot and number.isdigit() and base in self._next:
            self._next[base] = max(1, min(self._next[base], int(number)))

    def _rename(self, x, name):
        if x._listed:
            self._release(x._name)
        x._name = self._unique(name)
        if x._listed:
            self._names.add(x._name)

    def _add(self, x):
        x._name, x._listed = self._unique(x._name), True
        self._names.add(x._name)
        self._items.append(x)
        return x

    def new(self, name="", *a, **k):
        return self._add((self._make or self._cls)(name or self._cls.__name__, *a, **k))

    def remove(self, x, do_unlink=True, **k):
        if x in self._items:
            self._items.remove(x)
            if getattr(x, "_listed", False):
                self._release(x._name)
                x._listed = False
        if isinstance(x, Object):
            for c in data.collections._items + [context.scene.collection]:
                if x in c._objects:
                    c._objects.remove(x)
            for o in [o for o in self._items if o._parent is x] if Object._any_parent else ():
                o.parent = None
            if context._active is x:
                context._active = None
        elif isinstance(x, Mesh):
            for o in [o for o in data.objects._items if o._data is x]:
                data.objects.remove(o)
        elif isinstance(x, Collection):
            for c in data.collections._items + [context.scene.collection]:
                c._children[:] = [i for i in c._children if i is not x]

    def _default(self, k):
        """Startup-file objects appear when a script addresses them by name (usually to delete them)."""
        if self._cls is Object and k in _startup:
            kind = _startup.pop(k)
            o = Object(k, Mesh("Cube") if kind == "MESH" else (Camera if kind == "CAMERA" else Light)(k))
            if kind == "MESH":
                o.data._set_geo(B.geo_cube(2.0))
            elif kind == "CAMERA":
                o.location, o.rotation_euler = (7.3589, -6.9258, 4.9583), (1.1093, 0, 0.8149)
            else:
                o.location = (4.0762, 1.0055, 5.9039)
            self._add(o)
            context.scene.collection.objects.link(o)
            return o
        return None

    def __getitem__(self, k):
        if isinstance(k, str):
            k = k.replace("B\u00e9zier", "Bezier")  # Blender 5's default names
            x = next((x for x in self._items if x._name == k), None) or self._default(k)
            if x is None:
                raise KeyError('bpy_prop_collection[key]: key "%s" not found' % k)
            return x
        return self._items[k]

    def get(self, k, default=None):
        return next((x for x in self._items if x._name == k), default)

    def __iter__(self):
        return iter(list(self._items))

    def __len__(self):
        return len(self._items)

    def __contains__(self, k):
        return any(x._name == k or x is k for x in self._items)

    def keys(self):
        return [x._name for x in self._items]

    def values(self):
        return list(self._items)

    def items(self):
        return [(x._name, x) for x in self._items]


# ---------------------------------------------------------------- mesh

class MeshVertex:
    __slots__ = ("_co", "select", "index", "_mesh", "hide", "bevel_weight")

    def __init__(self, mesh, i, co):
        self._mesh, self.index, self._co = mesh, i, Vector(co)
        self.select, self.hide, self.bevel_weight = True, False, 0.0

    co = property(operator.attrgetter("_co"), lambda s, v: s._co._set(v))
    undeformed_co = co

    @property
    def groups(self):
        return Named(_Weight(g, k, self.index) for k, g in enumerate(self._mesh._groups) if self.index in g._w)

    @property
    def normal(self):
        return Vector(self._mesh._geo().vert_normals()[self.index])


class _Weight:
    """MeshVertex.groups[i]"""
    __slots__ = ("_g", "group", "_i")

    def __init__(self, g, k, i):
        self._g, self.group, self._i = g, k, i

    weight = property(lambda s: s._g._w[s._i], lambda s, w: s._g.add([s._i], w, "REPLACE"))


class VertexGroup:
    lock_weight = False

    def __init__(self, name):
        self._own, self._name, self._w = None, name, {}  # vertex index -> weight

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, val):
        self._name = _free_name(val, [g._name for g in self._own if g is not self])

    index = property(lambda s: next(i for i, g in enumerate(s._own) if g is s))

    def add(self, index, weight, type="REPLACE"):
        have, n = self._w, self._own._mesh._count()
        for i in index:
            i = int(i)
            if not 0 <= i < n or type == "SUBTRACT" and i not in have:
                continue
            w = have.get(i, 0.0) + weight if type == "ADD" else have[i] - weight if type == "SUBTRACT" else weight
            have[i] = min(1.0, max(0.0, float(w)))
            if type == "SUBTRACT" and w <= 0:
                del have[i]

    def remove(self, index):
        for i in index:
            self._w.pop(int(i), None)

    def weight(self, index):
        if index not in self._w:
            raise RuntimeError("Error: Vertex not in group")
        return self._w[index]


class _VGroups(Named):
    """Object.vertex_groups, kept with the mesh."""
    active_index, _mesh = 0, None

    @property
    def active(self):
        return self[min(self.active_index, len(self) - 1)] if self else None

    @active.setter
    def active(self, g):
        self.active_index = g.index

    def new(self, name="Group"):
        if self._mesh is None:
            raise RuntimeError("Error: only a mesh can have vertex groups")
        g = VertexGroup(_free_name(name, self.keys()))
        g._own, self.active_index = self, len(self)
        self.append(g)
        return g

    def remove(self, g):
        self[:] = [x for x in self if x is not g]
        self.active_index = max(0, min(self.active_index, len(self) - 1))

    def _take(self, others):
        """Copy of another mesh's groups."""
        self.clear()
        for g in others:
            self.new(g._name)._w = dict(g._w)


def _free_name(name, used):
    base, i = name, 1
    while name in used:
        name, i = "%s.%03d" % (base, i), i + 1
    return name


class _KeyPoint:
    __slots__ = ("_co",)

    def __init__(self, p):
        self._co = Vector(p)

    co = property(operator.attrgetter("_co"), lambda s, v: s._co._set(v))


class ShapeKey(Strict):
    def __init__(self, own, name, pts):
        self._init(_own=own, _name=name, _pts=pts, _data=None, _value=1.0, slider_min=0.0, slider_max=1.0, mute=False,
                   relative_key=None, vertex_group="", interpolation="KEY_LINEAR", lock_shape=False)

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, val):
        self._name = _free_name(val, [k._name for k in self._own.key_blocks if k is not self])

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, v):
        self._value = min(self.slider_max, max(self.slider_min, float(v)))

    @property
    def data(self):
        if self._data is None:
            self._data = Named(map(_KeyPoint, self._pts))
        return self._data

    points = data

    keyframe_insert = ID.keyframe_insert

    def _co(self):
        return self._pts if self._data is None else [p._co._v for p in self._data]


class ShapeKeys(ID):
    """Mesh.shape_keys"""

    def __init__(self, mesh):
        super().__init__("Key")
        self._init(user=mesh, key_blocks=Named(), use_relative=True, eval_time=0.0)

    reference_key = property(lambda s: s.key_blocks[0] if s.key_blocks else None)

    def _add(self, name, pts):
        k = ShapeKey(self, _free_name(name, self.key_blocks.keys()), [list(p) for p in pts])
        self.key_blocks.append(k)
        k.relative_key = self.key_blocks[0]
        return k

    def _mix(self, only=None):
        """Points of the mesh with the keys applied, or of one key at full strength."""
        blocks = self.key_blocks
        if only is not None:
            return blocks[only]._co()
        out = [list(p) for p in blocks[0]._co()]
        for k in blocks[1:]:
            if k.mute or not k._value or k.relative_key is k:
                continue
            group = self.user._groups.get(k.vertex_group) if k.vertex_group else None
            for i, (p, a, b) in enumerate(zip(out, k._co(), k.relative_key._co())):
                w = k._value if group is None else k._value * group._w.get(i, 0.0)
                p[0] += (a[0] - b[0]) * w
                p[1] += (a[1] - b[1]) * w
                p[2] += (a[2] - b[2]) * w
        return out

    def _bake(self, m):
        for k in self.key_blocks:
            k._pts, k._data = [(m @ Vector(p))._v for p in k._co()], None

    def _copy(self, mesh):
        new = ShapeKeys(mesh)
        for k in self.key_blocks:
            new._add(k._name, k._co())
        return new._like(self)

    def _like(self, other):
        """Take over the settings of keys with the same names."""
        for k in other.key_blocks:
            n = self.key_blocks[k._name]
            for f in ("_value", "slider_min", "slider_max", "mute", "vertex_group"):
                n.__dict__[f] = k.__dict__[f]
            n.relative_key = self.key_blocks[k.relative_key._name]
        return self


def _edge_data(x):
    return {k: x[k] for k in ("crease", "bevel", "seam", "sharp") if x.get(k)}


class MeshEdge:
    __slots__ = ("vertices", "select", "index", "crease", "bevel_weight", "use_seam", "use_edge_sharp", "hide",
                 "is_loose")

    def __init__(self, i, k, x, loose=False):
        self.index, self.vertices, self.select, self.hide, self.is_loose = i, tuple(k), True, False, loose
        self.crease, self.bevel_weight = x.get("crease", 0.0), x.get("bevel", 0.0)
        self.use_seam, self.use_edge_sharp = x.get("seam", False), x.get("sharp", False)

    @property
    def key(self):
        return tuple(sorted(self.vertices))

    def _x(self):
        return _edge_data({"crease": self.crease, "bevel": self.bevel_weight, "seam": self.use_seam,
                           "sharp": self.use_edge_sharp})


class MeshPolygon:
    __slots__ = ("_vs", "material_index", "use_smooth", "select", "index", "loop_start", "_mesh", "hide")

    def __init__(self, mesh, i, mat, smooth):
        self._mesh, self.index, self.material_index, self.use_smooth, self.select = mesh, i, mat, smooth, True

    def __getattr__(self, name):
        if name == "hide":
            return False
        if name not in ("_vs", "loop_start"):
            raise AttributeError("'MeshPolygon' object has no attribute %r" % name)
        start = 0
        for p, f in zip(self._mesh._p, self._mesh._g.corners()):
            p._vs, p.loop_start = f, start
            start += len(f)
        return getattr(self, name)

    def _set_vertices(self, vs):
        self._vs  # read the others first
        self._vs, self._mesh._rewired = tuple(vs), True

    vertices = property(operator.attrgetter("_vs"), _set_vertices)

    loop_total = property(lambda s: len(s.vertices))
    loop_indices = property(lambda s: range(s.loop_start, s.loop_start + len(s.vertices)))
    _pts = property(lambda s: [s._mesh.vertices[i]._co._v for i in s.vertices])
    normal = property(lambda s: Vector(B.unit(B.newell(s._pts))))
    area = property(lambda s: Vector(B.newell(s._pts)).length / 2)
    edge_keys = property(lambda s: [tuple(sorted((a, b))) for a, b in zip(s.vertices, s.vertices[1:] + s.vertices[:1])])

    @property
    def center(self):
        p = self._pts
        return Vector([sum(c) / len(p) for c in zip(*p)])

    def flip(self):
        self.vertices = self.vertices[::-1]


class _UV:
    __slots__ = ("_uv", "select")

    def __init__(self, uv=(0.0, 0.0)):
        self._uv, self.select = Vector(uv), False

    uv = property(lambda s: s._uv, lambda s, v: s._uv._v.__setitem__(slice(None), [float(c) for c in v]))
    vector = uv


class _UVLayer:
    def __init__(self, name, n):
        self.name, self.data, self.active, self.active_render = name, Named(_UV() for _ in range(n)), True, True

    uv = property(lambda s: s.data)


class _UVLayers(Named):
    _mesh = None
    active = property(lambda s: s[0] if s else None, lambda s, v: None)
    active_index = 0

    def new(self, name="UVMap", do_init=True):
        n = sum(len(p.vertices) for p in self._mesh.polygons)
        self.append(_UVLayer(name, n))
        return self[-1]


class _Attribute:
    def __init__(self, name, kind, domain, data):
        self.name, self.data_type, self.domain, self.data = name, kind, domain, data


class _EdgeValue:
    def __init__(self, e, field):
        self.__dict__.update(_e=e, _f=field)

    value = property(lambda s: getattr(s._e, s._f), lambda s, v: setattr(s._e, s._f, float(v)))


class _Value:
    def __init__(self):
        self.value, self.color, self.vector = 0.0, [1.0] * 4, Vector((0, 0, 0))


class _Attributes(Named):
    _mesh = None
    active_color = active = property(lambda s: s[-1] if s else None, lambda s, v: None)

    def new(self, name="Attribute", type="FLOAT", domain="POINT", **k):
        me = self._mesh
        field = {"crease_edge": "crease", "bevel_weight_edge": "bevel_weight"}.get(name)
        if field and domain == "EDGE":
            vals = Named(_EdgeValue(e, field) for e in me.edges)
        else:
            n = {"POINT": len(me.vertices), "EDGE": len(me.edges), "FACE": len(me.polygons)}.get(
                domain, sum(len(p.vertices) for p in me.polygons))
            vals = Named(_Value() for _ in range(n))
            S.warn("mesh attribute '%s' is not exported" % name)
        self.append(_Attribute(name, type, domain, vals))
        return self[-1]


class _Materials(list):
    """Material slots; index 0 fills in when a script assigns before appending."""

    def append(self, m):
        list.append(self, m)

    def pop(self, index=-1, **k):
        return list.pop(self, index)

    def get(self, name, default=None):
        return next((m for m in self if m and m.name == name), default)

    def __contains__(self, k):
        return any(m is k or (m and m.name == k) for m in self)

    def __getitem__(self, k):
        if isinstance(k, str):
            m = self.get(k)
            if m is None:
                raise KeyError(k)
            return m
        return list.__getitem__(self, k)

    def find(self, name):
        return next((i for i, m in enumerate(self) if m and m.name == name), -1)


class Mesh(ID):
    _coll = "meshes"

    def __init__(self, name):
        super().__init__(name)
        self._init(_edit=None, _lazy=None, _unwrap=False, _angle=None, _mats=_Materials(), auto_texspace=True,
                   _groups=_VGroups(), shape_keys=None)
        self._groups._mesh = self
        self._set_geo(Geo())

    def _need(self):
        if self._lazy:
            part, self._lazy = self._lazy, None
            r = S.call("part", name=part)
            _fill_from_part(self, r)

    def _view(slot):  # noqa: N805
        def get(self):
            self._need()
            return self.__dict__[slot]
        return property(get)

    def _elems(slot):  # noqa: N805
        def get(self):
            self._need()
            x = self.__dict__[slot]
            if x is None:
                x = self.__dict__[slot] = Named(getattr(self, "_make" + slot)(self._g))
                picked = self._picked.get(slot, True)
                if picked is not True:
                    for e, s in zip(x, picked or [False] * len(x)):
                        e.select = s
            return x
        return property(get)

    vertices, edges, polygons = _elems("_v"), _elems("_e"), _elems("_p")
    uv_layers, attributes, materials = _view("_uvs"), _view("_attrs"), _view("_mats")
    color_attributes = vertex_colors = attributes
    del _view, _elems
    is_editmode = property(lambda s: s._edit is not None)

    # Blender < 4.1
    use_auto_smooth = property(lambda s: s._angle is not None,
                               lambda s, v: s.__dict__.update(_angle=(s._angle or math.radians(30)) if v else None))
    auto_smooth_angle = property(lambda s: s._angle or math.radians(30), lambda s, v: s.__dict__.update(_angle=v))

    @property
    def loops(self):
        out, k = Named(), 0
        for p in self.polygons:
            for v in p.vertices:
                out.append(_pytypes.SimpleNamespace(vertex_index=v, index=k, name=""))
                k += 1
        return out

    def _count(self):
        """Number of vertices."""
        self._need()
        return self._g.info()[0]

    def _set_geo(self, g, picked=None, same=True):
        """Keep `g`; vertex, edge and polygon objects are made when a script first looks at them.
        `picked` holds their selection by slot: a list, or one value for all. Without it all are selected.
        Vertex weights and shape keys go by vertex number, so they stay only if `same` and none came or went."""
        if (self.shape_keys or any(x._w for x in self._groups)) and not (same and g.info()[0] == self._count()):
            S.warn("the vertices of '%s' changed, so its vertex weights and shape keys were dropped" % self.name)
            self.shape_keys = None
            for x in self._groups:
                x._w = {}
        self._lazy, self._rewired = None, False
        stored = g._r or (g.v and g.ref())
        g = Geo.of(stored) if stored else g.copy()
        if not stored:
            g.o = g.order()
        if not stored and (g.e or g.loose):
            keys, loose = [(a, b) if a < b else (b, a) for a, b in g.o], set(g.loose)
            g.e = {k: x for k, x in ((k, _edge_data(g.e.get(k, {}))) for k in keys) if x}
            g.loose = [k for k in keys if k in loose]
        self._g, self._picked = g, picked or {}
        self._v = self._e = self._p = None
        self._uvs, self._attrs = _UVLayers(), _Attributes()
        self._uvs._mesh = self._attrs._mesh = self
        if not stored and g.uv:
            for d, uv in zip(self._uvs.new().data, [c for f in g.uv for c in f]):
                d.uv = uv

    def _make_v(self, g):
        return (MeshVertex(self, i, p) for i, p in enumerate(g.peek(True).v))

    def _make_e(self, g):
        loose = set(g.peek().loose)
        for i, (a, b) in enumerate(g.o):
            k = (a, b) if a < b else (b, a)
            yield MeshEdge(i, (a, b), g.e.get(k, {}), k in loose)

    def _make_p(self, g):
        m, s = g.attrs()
        return map(MeshPolygon, itertools.repeat(self), range(len(m)), m, map(bool, s))

    def _selected(self, slot):
        """Selection of the elements in a slot, or None when all are selected and False when none are."""
        self._need()
        x = self.__dict__[slot]
        if x is None:
            picked = self._picked.get(slot, True)
            return None if picked is True else picked
        return [e.select for e in x]

    def _geo(self):
        self._need()
        uv, g, vs, es, ps = None, self._g, self._v, self._e, self._p
        if g._r and not self._uvs and not self._rewired and not (es and any(e._x() for e in es)):
            if vs:
                g = g.with_points(array("d", itertools.chain.from_iterable([v._co._v for v in vs])))
            if ps:
                m, s = [p.material_index for p in ps], [p.use_smooth for p in ps]
                try:
                    g = g.with_attrs(m, s)
                except (OverflowError, TypeError):
                    g = None
            if g:
                return g.copy()
            g = self._g
        g.peek()
        if self._uvs:
            ps = self.polygons
            flat = [list(d.uv) for d in self._uvs[0].data]
            if len(flat) == sum(len(p.vertices) for p in ps):
                uv = [flat[p.loop_start:p.loop_start + len(p.vertices)] for p in ps]
        v = g.v if vs is None else [v._co._v for v in vs]
        f, m, s = (g.f, g.m, g.s) if ps is None else (
            [p.vertices for p in ps], [p.material_index for p in ps], [p.use_smooth for p in ps])
        if es is None:
            return Geo(v, f, m, s, {k: dict(x) for k, x in g.e.items()}, g.loose, uv, list(g.o))
        return Geo(v, f, m, s, {e.key: x for e, x in ((e, e._x()) for e in es) if x},
                   [e.key for e in es if e.is_loose], uv, [e.vertices for e in es])

    def from_pydata(self, vertices, edges, faces, shade_flat=True):
        vertices, edges, faces = list(vertices), list(edges), list(faces)
        if not edges and vertices and faces:
            try:
                corners = list(itertools.chain.from_iterable(faces))
                if min(map(len, faces)) > 2 and set(map(len, vertices)) == {3} \
                        and set(map(type, corners)) == {int} and 0 <= min(corners) and max(corners) < len(vertices):
                    g = Geo()
                    g.v, g.f, g.m, g.s = vertices, faces, [0], [0]  # sent as they are
                    stored = g.ref()
                    if stored:
                        self._set_geo(Geo.of(stored))
                        return
            except TypeError:
                pass
        vs = [tuple(float(c) for c in v) for v in vertices]
        fs = [[int(i) for i in f] for f in faces]
        for f in fs:
            if any(i < 0 or i >= len(vs) for i in f):
                raise IndexError("from_pydata: face %r uses a vertex that does not exist" % (f,))
        g = Geo(vs, [f for f in fs if len(f) >= 3])
        have = g.edges()
        g.o = [tuple(int(i) for i in e) for e in edges]
        g.loose = list(dict.fromkeys(k for k in map(tuple, map(sorted, g.o)) if k not in have))
        self._set_geo(g)

    def clear_geometry(self):
        self._set_geo(Geo())

    def update(self, *a, **k):
        pass

    calc_normals = calc_normals_split = update_gpu_tag = calc_tangents = update

    def validate(self, *a, **k):
        g = self._geo()
        n = len(g.f)
        g.remap(list(range(len(g.v))), True)
        if len(g.f) != n:
            self._set_geo(g)
        return len(g.f) != n

    def _bake(self, m):
        """Move the vertices and shape keys, turning faces over if `m` mirrors."""
        self._set_geo(self._geo().transform(m))
        if self.shape_keys:
            self.shape_keys._bake(m)

    def transform(self, m, shape_keys=False):
        if shape_keys and self.shape_keys:
            self.shape_keys._bake(m.to_4x4())
        if self._v is None and not self._uvs:
            self._need()
            g = self._g._do(B._TRANSFORM, B._place(m.to_4x4()._m), True) if self._g._r else None
            if g:
                self._g = g
                return
        for v in self.vertices:
            v.co = m @ v._co

    def flip_normals(self):
        for p in self.polygons:
            p.flip()

    def shade_smooth(self):
        for p in self.polygons:
            p.use_smooth = True

    def shade_flat(self):
        for p in self.polygons:
            p.use_smooth = False

    def set_sharp_from_angle(self, angle=math.pi):
        self._angle = angle

    @property
    def loop_triangles(self):
        out = Named()
        for p in self.polygons:
            for t in B.ear_clip(p._pts):
                out.append(_pytypes.SimpleNamespace(vertices=tuple(p.vertices[i] for i in t), polygon_index=p.index,
                                                    loops=tuple(p.loop_start + i for i in t), normal=p.normal,
                                                    material_index=p.material_index, name="", index=len(out)))
        return out

    def calc_loop_triangles(self):
        pass

    def count_selected_items(self):
        return tuple(sum(1 for x in s if x.select) for s in (self.vertices, self.edges, self.polygons))

    def copy(self):
        m = data.meshes.new(self.name)
        m._set_geo(self._geo())
        m._mats, m._angle, m._unwrap = _Materials(self._mats), self._angle, self._unwrap
        m._groups._take(self._groups)
        m.shape_keys = self.shape_keys and self.shape_keys._copy(m)
        return m


def _fill_from_part(mesh, r):
    g = Geo.from_wire({"v": r["mesh"]["v"], "f": r["mesh"]["f"], "m": [m * 2 for m in r["mesh"]["m"]]})
    g.s = [bool(r["smooth"])] * len(g.f)
    mesh._set_geo(g)
    mesh._mats = _Materials(Material._from_kernel(m) for m in r["mats"])


# ---------------------------------------------------------------- curves

def _handle(slot, side):
    raw = _vecprop(slot)

    def get(self):
        kind = getattr(self, "handle_%s_type" % ("right" if side else "left"))
        if self._spline is not None and kind not in ("FREE", "ALIGNED"):
            i = next(i for i, p in enumerate(self._spline.bezier_points) if p is self)
            return self._spline._handles()[i][side]
        return raw.fget(self)
    return property(get, raw.fset)


class BezierPoint(Strict):
    co, handle_left, handle_right = _vecprop("_c"), _handle("_l", 0), _handle("_r", 1)

    def __init__(self):
        self._init(_spline=None, _c=Vector(), _l=Vector(), _r=Vector(), handle_left_type="FREE", handle_right_type="FREE", radius=1.0,
                   tilt=0.0, select_control_point=False, select_left_handle=False, select_right_handle=False, name="",
                   weight_softbody=0.0, hide=False)


class SplinePoint(Strict):
    co = _vecprop("_c")

    def __init__(self):
        self._init(_c=Vector((0, 0, 0, 1)), radius=1.0, tilt=0.0, weight=1.0, select=False, name="", hide=False,
                   weight_softbody=0.0)


class _Points(Named):
    _make = _spline = None

    def add(self, count=1):
        for _ in range(count):
            p = self._make()
            if "_spline" in p.__dict__:
                p._spline = self._spline
            self.append(p)


class Spline(Strict):
    def __init__(self, kind):
        b, p = _Points(), _Points()
        b._make, p._make, b._spline = BezierPoint, SplinePoint, self
        if kind == "BEZIER":
            b.add(1)
        else:
            p.add(1)
        self._init(type=kind, bezier_points=b, points=p, use_cyclic_u=False, resolution_u=12, order_u=4,
                   use_endpoint_u=False, use_bezier_u=False, use_smooth=True, material_index=0, tilt_interpolation="",
                   radius_interpolation="", name="", resolution_v=12, order_v=4, use_cyclic_v=False,
                   use_endpoint_v=False, hide=False)

    def _handles(self):
        ps, n = self.bezier_points, len(self.bezier_points)
        out = []
        for i, p in enumerate(ps):
            prev = ps[i - 1] if i or self.use_cyclic_u else None
            nxt = ps[(i + 1) % n] if i < n - 1 or self.use_cyclic_u else None
            c = p.co
            a = prev.co if prev else c * 2 - nxt.co if nxt else c
            b = nxt.co if nxt else c * 2 - prev.co if prev else c
            la, lb = (c - a).length, (b - c).length
            t = (c - a) / (la or 1) + (b - c) / (lb or 1)
            tl = t.length * 2.5614
            hs = []
            for kind, own, end, ln, sg in ((p.handle_left_type, p._l, a, la, -1),
                                           (p.handle_right_type, p._r, b, lb, 1)):
                if kind in ("AUTO", "AUTO_CLAMPED") and tl > 1e-9:
                    hs.append(c + t * (sg * ln / tl))
                elif kind == "VECTOR":
                    hs.append(c.lerp(end, 1 / 3))
                else:
                    hs.append(own.copy())
            out.append(hs)
        return out

    def _sample(self, res):
        """[(point, radius, tilt)]"""
        res, cyc = max(1, int(res)), self.use_cyclic_u
        if self.type == "BEZIER":
            ps, hs, out = self.bezier_points, self._handles(), []
            # A closed curve starts at its last point, as in Blender.
            for i in range(-1, len(ps) - 1) if cyc else range(len(ps) - 1):
                p, q, h1, h2 = ps[i], ps[(i + 1) % len(ps)], hs[i][1], hs[(i + 1) % len(ps)][0]
                straight = p.handle_right_type == "VECTOR" and q.handle_left_type == "VECTOR"
                n = 1 if straight else res
                for k in range(n):
                    t = k / n
                    s = 1 - t
                    out.append((p.co * s ** 3 + h1 * (3 * s * s * t) + h2 * (3 * s * t * t) + q.co * t ** 3,
                                p.radius * s + q.radius * t, p.tilt * s + q.tilt * t))
            if not cyc and ps:
                out.append((ps[-1].co.copy(), ps[-1].radius, ps[-1].tilt))
            return out
        ps = self.points
        if self.type == "POLY" or len(ps) < 2:
            return [(p.co.to_3d(), p.radius, p.tilt) for p in ps]
        k, pts = min(self.order_u, len(ps)), list(ps)
        if cyc:
            pts += pts[:k - 1]
        n = len(pts)
        if self.use_bezier_u and k in (3, 4) and cyc:
            step = k - 1
            knots = [float((i + step - 1) // step) for i in range(n + k)]
        elif self.use_endpoint_u and not cyc:
            knots = [0.0] * k + [float(i) for i in range(1, n - k + 1)] + [float(n - k + 1)] * k
        else:
            knots = [float(i) for i in range(n + k)]
        t0, t1 = knots[k - 1], knots[n]
        total = res * (len(ps) if cyc else len(ps) - 1)
        out = []
        for i in range(total):
            t = min(t0 + (t1 - t0) * i / (total if cyc else max(1, total - 1)), t1 - 1e-9)
            bas = [1.0 if knots[j] <= t < knots[j + 1] else 0.0 for j in range(n + k - 1)]
            for d in range(2, k + 1):
                bas = [((t - knots[j]) / (knots[j + d - 1] - knots[j]) * bas[j] if bas[j] else 0.0)
                       + ((knots[j + d] - t) / (knots[j + d] - knots[j + 1]) * bas[j + 1] if bas[j + 1] else 0.0)
                       for j in range(n + k - d)]
            w = [b * p.co[3] for b, p in zip(bas, pts)]
            sw = sum(w) or 1.0
            out.append((Vector([sum(a * p.co[c] for a, p in zip(w, pts)) / sw for c in range(3)]),
                        sum(a * p.radius for a, p in zip(w, pts)) / sw, sum(a * p.tilt for a, p in zip(w, pts)) / sw))
        return out


class _Splines(Named):
    active = property(lambda s: s[-1] if s else None)

    def new(self, type="POLY"):
        if type not in ("POLY", "BEZIER", "NURBS"):
            raise TypeError("splines.new(type): %r not found in ('POLY', 'BEZIER', 'NURBS')" % type)
        self.append(Spline(type))
        return self[-1]


class Curve(ID):
    _coll = "curves"

    def __init__(self, name, type="CURVE"):
        super().__init__(name)
        if type == "SURFACE":
            S.unsupported("NURBS surfaces")
        self._init(splines=_Splines(), dimensions="2D", bevel_depth=0.0, bevel_resolution=4, extrude=0.0, offset=0.0,
                   resolution_u=12, render_resolution_u=0, fill_mode="HALF", use_fill_caps=False, bevel_mode="ROUND",
                   bevel_object=None, taper_object=None, twist_mode="MINIMUM", twist_smooth=0.0, use_path=False,
                   path_duration=100, bevel_factor_start=0.0, bevel_factor_end=1.0, use_radius=True, use_stretch=False,
                   materials=_Materials(), resolution_v=12, use_deform_bounds=True, use_path_follow=False, eval_time=0.0)

    def copy(self):
        import copy
        c = copy.copy(self)
        c.__dict__["splines"] = copy.deepcopy(self.splines)
        c.__dict__["materials"] = _Materials(self.materials)
        getattr(data, self._coll)._add(c)
        return c

    def _paths(self):
        return [(s._sample(s.resolution_u if s.resolution_u != 12 else self.resolution_u), s.use_cyclic_u, s)
                for s in self.splines]

    def _length(self):
        return sum((b[0] - a[0]).length for p, _, _ in self._paths() for a, b in zip(p, p[1:]))

    def _section(self):
        """2D cross-section [(side, up)] and whether it is a loop."""
        if self.bevel_object is not None:
            pts, cyc, _ = self.bevel_object.data._paths()[0]
            return [(p[0][0], p[0][1]) for p in pts], cyc
        r, e = self.bevel_depth, self.extrude
        if r <= 0:
            return [(0.0, e), (0.0, -e)], False
        half = self.bevel_resolution + 2
        if e <= 0:
            n = 4 + 2 * self.bevel_resolution
            # The profile has a point on each side and is symmetric about the up axis.
            return [(-r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)], True
        out = []
        for top in (1, -1):
            for i in range(2 * half - 1):
                a = math.pi * i / (2 * half - 2) + (0 if top > 0 else math.pi)
                out.append((r * math.cos(a), top * e + r * math.sin(a)))
        return out[::-1], True

    def _build(self):
        for name, off in (("bevel_factor_start", 0), ("bevel_factor_end", 1), ("offset", 0), ("bevel_mode", "ROUND")):
            if getattr(self, name) not in (off, "OBJECT"):
                S.unsupported("Curve setting %s=%r" % (name, getattr(self, name)))
        g = Geo()
        filled = []
        for path, cyc, sp in self._paths():
            clean = []
            for p in path:
                if not clean or (p[0] - clean[-1][0]).length > 1e-9:
                    clean.append(p)
            if cyc and len(clean) > 1 and (clean[0][0] - clean[-1][0]).length < 1e-9:
                clean.pop()
            if len(clean) < 2:
                continue
            if self.dimensions == "2D" and cyc and self.fill_mode != "NONE" and self.bevel_object is None:
                filled.append(([(p[0][0], p[0][1]) for p in clean], sp))
            elif self.bevel_depth > 0 or self.extrude > 0 or self.bevel_object is not None:
                self._tube(g, clean, cyc, sp)
            else:
                n = len(g.v)
                g.v += [list(p[0]) for p in clean]
                m = len(clean)
                g.loose += [tuple(sorted((n + i, n + (i + 1) % m))) for i in range(m if cyc else m - 1)]
        if filled:
            self._fill(g, filled)
        return g

    def _fill(self, g, loops):
        def inside(p, poly):
            c = False
            for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]):
                if (y0 > p[1]) != (y1 > p[1]) and p[0] < (x1 - x0) * (p[1] - y0) / (y1 - y0) + x0:
                    c = not c
            return c
        depth = [sum(inside(a[0], b) for b, _ in loops if b is not a) for a, _ in loops]
        for (outer, sp), d in zip(loops, depth):
            if d % 2:
                continue
            holes = [h for (h, _), k in zip(loops, depth) if k == d + 1 and inside(h[0], outer)]
            if self.extrude <= 0 and self.bevel_depth <= 0:
                if holes:
                    S.unsupported("A flat filled curve with holes", "give it some extrude")
                area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(outer, outer[1:] + outer[:1]))
                n = len(g.v)
                g.v += [[x, y, 0.0] for x, y in outer]
                f = list(range(n, n + len(outer)))
                g.f.append(f if area > 0 else f[::-1])
                g.m.append(sp.material_index)
                g.s.append(False)
                continue
            h = self.extrude + self.bevel_depth
            r = Geo.from_wire(S.call("extrude2d", outer=outer, holes=holes, z0=-h, z1=h))
            if self.bevel_depth > 0:
                S.warn("curve '%s': bevel on a filled shape adds thickness but no rounding" % self.name)
            r.m = [sp.material_index] * len(r.f)
            g.append(r)

    def _frames(self, pts, cyc, sp=None):
        """Unit tangent and up vector at every path point."""
        n, tan = len(pts), []
        for i in range(n):
            a = (pts[i] - pts[i - 1]).normalized() if i or cyc else None
            b = (pts[(i + 1) % n] - pts[i]).normalized() if i < n - 1 or cyc else None
            t = a + b if a is not None and b is not None else a if b is None else b
            tan.append(t.normalized() if t.length > 1e-9 else a)
        if sp is not None and sp.type == "BEZIER" and not cyc:  # the ends follow their handles
            hs, ps = sp._handles(), sp.bezier_points
            for i, d in ((0, hs[0][1] - ps[0].co), (-1, ps[-1].co - hs[-1][0])):
                if d.length > 1e-9:
                    tan[i] = d.normalized()
        if sp is not None and sp.type == "NURBS" and not cyc and sp.use_endpoint_u and len(sp.points) > 1:
            q = [c.co.to_3d() for c in sp.points]
            tan[0], tan[-1] = (q[1] - q[0]).normalized(), (q[-1] - q[-2]).normalized()

        def track(t):
            return t.to_track_quat("Z", "Y") @ Vector((0, 1, 0))
        flat = self.dimensions == "2D" or self.twist_mode == "Z_UP"
        if flat:
            return tan, [Vector((0, 0, 1)) if abs(t.z) < 0.999 else track(t) for t in tan]
        order = [(n - 1 + i) % n for i in range(n)] if cyc else list(range(n))
        ups = [None] * n
        for step, i in enumerate(order):
            j = order[step - 1]
            if step == 0:
                ups[i] = track(tan[i])
            else:
                ups[i] = (tan[j].rotation_difference(tan[i]) @ ups[j]).normalized()
        if cyc and n > 1:  # spread the leftover twist
            last, prev = order[0], order[-1]
            end = tan[prev].rotation_difference(tan[last]) @ ups[prev]
            left = math.atan2(ups[last].cross(end).dot(tan[last]), ups[last].dot(end))
            for step, i in enumerate(order):
                ups[i] = Quaternion(tan[i], -left * (step + 1) / n) @ ups[i]
        return tan, ups

    def _tube(self, g, path, cyc, sp):
        section, ring = self._section()
        pts, n, k = [p[0] for p in path], len(path), len(section)
        tan, ups = self._frames(pts, cyc, sp)
        base = len(g.v)
        taper = None
        if self.taper_object is not None:  # its height along X replaces the radius
            line = [p[0] for p in self.taper_object.data._paths()[0][0]]
            x0, span = line[0].x, (line[-1].x - line[0].x) or 1.0

            def taper(f):
                x = x0 + span * f
                for a, b in zip(line, line[1:]):
                    if min(a.x, b.x) - 1e-9 <= x <= max(a.x, b.x) + 1e-9:
                        return a.y + (b.y - a.y) * ((x - a.x) / (b.x - a.x) if b.x != a.x else 0.0)
                return line[-1].y
        for i, ((p, r, tilt), t, u) in enumerate(zip(path, tan, ups)):
            if taper:
                r = taper(i / (n - 1))
            if tilt:
                u = Quaternion(t, tilt) @ u
            side, r = u.cross(t), r if self.use_radius else 1.0
            g.v += [list(p + side * (x * r) + u * (y * r)) for x, y in section]
        smooth = sp.use_smooth and self.bevel_depth > 0
        for i in range(n if cyc else n - 1):
            a, b = base + i * k, base + (i + 1) % n * k
            for j in range(k if ring else k - 1):
                q = (j + 1) % k
                g.f.append([a + j, b + j, b + q, a + q])
                g.m.append(sp.material_index)
                g.s.append(smooth)
        if self.use_fill_caps and ring and not cyc:
            last = base + (n - 1) * k
            g.f += [list(range(base, base + k)), list(range(last, last + k))[::-1]]
            g.m += [sp.material_index] * 2
            g.s += [False, False]


class TextCurve(Curve):
    def __init__(self, name):
        super().__init__(name)
        self._init(body="Text", size=1.0, align_x="LEFT", align_y="TOP_BASELINE", font=None, space_character=1.0,
                   space_word=1.0, space_line=1.0, shear=0.0, offset_x=0.0, offset_y=0.0, font_bold=None,
                   font_italic=None, follow_curve=None, text_boxes=Loose(), small_caps_scale=0.75)

    def _build(self):
        g, cap = Geo(), 0.7 * self.size
        if self.body != self.body.upper():
            S.warn("text is drawn in capitals: Sculta's built-in font has no lowercase")
        if self.font is not None:
            S.warn("text uses Sculta's built-in font")
        depth = 2 * (self.extrude + self.bevel_depth)
        if depth <= 0:
            depth = 0.002 * self.size
            S.warn("flat text gets a tiny thickness")
        lines = self.body.split("\n")
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            r = Geo.from_wire(S.call("text", text=line, height=cap, depth=depth))
            lo, hi = M._bounds(r)
            dx = {"CENTER": -(lo[0] + hi[0]) / 2, "RIGHT": -hi[0]}.get(self.align_x, -lo[0])
            r.transform(Matrix.Translation((dx, -lo[1] - i * self.size * self.space_line, -(lo[2] + hi[2]) / 2)))
            g.append(r)
        if g.v:
            lo, hi = M._bounds(g)
            dy = {"CENTER": -(lo[1] + hi[1]) / 2, "TOP": -hi[1], "BOTTOM": -lo[1]}.get(self.align_y, 0.0)
            g.transform(Matrix.Translation((self.offset_x, dy + self.offset_y, 0)))
        return g


def _new_curve(name, type="CURVE"):
    return TextCurve(name) if type == "FONT" else Curve(name, type)


# ---------------------------------------------------------------- shading

class Socket:
    def __init__(self, node, name, value=None):
        self.node, self.name, self.identifier, self._val, self.links = node, name, name, value, []
        self.hide_value, self.enabled, self.type = False, True, "VALUE"

    is_linked = property(lambda s: bool(s.links))

    @property
    def default_value(self):
        return self._val

    @default_value.setter
    def default_value(self, v):
        if isinstance(self._val, _Seq4):
            v = [v] * 3 if not hasattr(v, "__len__") else list(v)
            self._val[:] = (v + [1.0])[:4] if len(v) < 4 else v[:4]
        else:
            self._val = v


class _Seq4(list):
    pass


_OLD_INPUTS = {"Transmission": "Transmission Weight", "Emission": "Emission Color", "Specular": "Specular IOR Level",
               "Clearcoat": "Coat Weight", "Clearcoat Roughness": "Coat Roughness", "Sheen": "Sheen Weight",
               "Subsurface": "Subsurface Weight"}


class _Sockets(Named):
    _node, _open = None, False

    def _make(self, k):
        self.append(Socket(self._node, k if isinstance(k, str) else str(k), 0.0))
        return self[-1]

    def __getitem__(self, k):
        if isinstance(k, str):
            x = self.get(k) or self.get(_OLD_INPUTS.get(k, k))
            if x is not None:
                return x
            if self._open:
                return self._make(k)
        elif self._open:
            while len(self) <= k:
                self._make(len(self))
        return Named.__getitem__(self, k)


def _rgba(r, g, b, a=1.0):
    return _Seq4([r, g, b, a])


_NODES = {
    "ShaderNodeBsdfPrincipled": ("BSDF_PRINCIPLED", "Principled BSDF", [
        ("Base Color", (0.8, 0.8, 0.8)), ("Metallic", 0.0), ("Roughness", 0.5), ("IOR", 1.5), ("Alpha", 1.0),
        ("Normal", None), ("Weight", 0.0), ("Diffuse Roughness", 0.0), ("Subsurface Weight", 0.0),
        ("Subsurface Radius", None), ("Subsurface Scale", 0.05), ("Subsurface IOR", 1.4), ("Subsurface Anisotropy", 0.0),
        ("Specular IOR Level", 0.5), ("Specular Tint", (1, 1, 1)), ("Anisotropic", 0.0), ("Anisotropic Rotation", 0.0),
        ("Tangent", None), ("Transmission Weight", 0.0), ("Coat Weight", 0.0), ("Coat Roughness", 0.03),
        ("Coat IOR", 1.5), ("Coat Tint", (1, 1, 1)), ("Coat Normal", None), ("Sheen Weight", 0.0),
        ("Sheen Roughness", 0.5), ("Sheen Tint", (1, 1, 1)), ("Emission Color", (1, 1, 1)), ("Emission Strength", 0.0),
        ("Thin Film Thickness", 0.0), ("Thin Film IOR", 1.33)], ["BSDF"]),
    "ShaderNodeOutputMaterial": ("OUTPUT_MATERIAL", "Material Output",
                                 [("Surface", None), ("Volume", None), ("Displacement", None)], []),
    "ShaderNodeEmission": ("EMISSION", "Emission", [("Color", (1, 1, 1)), ("Strength", 1.0)], ["Emission"]),
    "ShaderNodeBsdfDiffuse": ("BSDF_DIFFUSE", "Diffuse BSDF", [("Color", (0.8, 0.8, 0.8)), ("Roughness", 0.0)], ["BSDF"]),
    "ShaderNodeBsdfGlossy": ("BSDF_GLOSSY", "Glossy BSDF", [("Color", (0.8, 0.8, 0.8)), ("Roughness", 0.5)], ["BSDF"]),
    "ShaderNodeBsdfGlass": ("BSDF_GLASS", "Glass BSDF", [("Color", (1, 1, 1)), ("Roughness", 0.0), ("IOR", 1.5)],
                            ["BSDF"]),
    "ShaderNodeBsdfTransparent": ("BSDF_TRANSPARENT", "Transparent BSDF", [("Color", (1, 1, 1))], ["BSDF"]),
    "ShaderNodeMixShader": ("MIX_SHADER", "Mix Shader", [("Fac", 0.5), ("Shader", None), ("Shader", None)], ["Shader"]),
    "ShaderNodeRGB": ("RGB", "RGB", [], ["Color"]),
    "ShaderNodeValue": ("VALUE", "Value", [], ["Value"]),
    "ShaderNodeValToRGB": ("VALTORGB", "Color Ramp", [("Fac", 0.5)], ["Color", "Alpha"]),
}


class _RampElement:
    def __init__(self, pos, color):
        self.position, self.color, self.alpha = pos, _rgba(*color), 1.0


class _Ramp:
    def __init__(self):
        self.interpolation, self.color_mode = "LINEAR", "RGB"
        self.elements = _RampElements([_RampElement(0.0, (0, 0, 0)), _RampElement(1.0, (1, 1, 1))])


class _RampElements(list):
    def new(self, position):
        self.append(_RampElement(position, (0, 0, 0)))
        self.sort(key=lambda e: e.position)
        return next(e for e in self if e.position == position)


class Node(Record):
    def __init__(self, idname, name):
        kind, label, ins, outs = _NODES.get(idname, (idname.replace("ShaderNode", "").upper(), idname, None, None))
        i, o = _Sockets(), _Sockets()
        i._node = o._node = self
        i._open, o._open = ins is None, outs is None
        for n, v in ins or ():
            i.append(Socket(self, n, _rgba(*v) if isinstance(v, tuple) else v))
        for n in outs or ():
            o.append(Socket(self, n, _rgba(0.5, 0.5, 0.5) if n == "Color" else 0.5))
        self.__dict__.update(bl_idname=idname, type=kind, name=name or label, label="", location=Vector((0, 0)),
                             inputs=i, outputs=o, select=False, mute=False, hide=False, width=140.0)
        if kind == "VALTORGB":
            self.color_ramp = _Ramp()


class _Nodes(Named):
    active = None

    def new(self, type):
        n = Node(type, None)
        base, i = n.name, 1
        while any(x.name == n.name for x in self):
            n.name, i = "%s.%03d" % (base, i), i + 1
        self.append(n)
        return n

    def remove(self, n):
        self[:] = [x for x in self if x is not n]
        for s in [*n.inputs, *n.outputs]:
            for ln in list(s.links):
                _unlink(ln)

    def clear(self):
        for n in list(self):
            self.remove(n)


def _unlink(ln):
    for s in (ln.from_socket, ln.to_socket):
        s.links[:] = [x for x in s.links if x is not ln]


class _Link:
    def __init__(self, a, b):
        self.from_socket, self.to_socket, self.from_node, self.to_node, self.name = a, b, a.node, b.node, ""
        self.is_valid = True


class _Links(Named):
    def new(self, input, output, verify_limits=True):
        a, b = input, output
        if any(s is a for s in a.node.inputs) and any(s is b for s in b.node.outputs):
            a, b = b, a
        for old in list(b.links):
            self.remove(old)
        ln = _Link(a, b)
        a.links.append(ln)
        b.links.append(ln)
        self.append(ln)
        return ln

    def remove(self, ln):
        _unlink(ln)
        self[:] = [x for x in self if x is not ln]

    def clear(self):
        for ln in list(self):
            self.remove(ln)


class NodeTree:
    def __init__(self, default=True):
        self.nodes, self.links, self.name = _Nodes(), _Links(), "Shader Nodetree"
        if default:
            b = self.nodes.new("ShaderNodeBsdfPrincipled")
            o = self.nodes.new("ShaderNodeOutputMaterial")
            self.links.new(b.outputs[0], o.inputs[0])


def _color_of(sock, mat):
    """Constant value of a color socket; textures are reduced to one color."""
    if not sock.links:
        return list(sock.default_value)[:3]
    src = sock.links[0].from_socket
    n = src.node
    if n.type == "RGB":
        return list(src.default_value)[:3]
    if n.type == "VALTORGB":
        es = n.color_ramp.elements
        S.warn("material '%s': procedural color reduced to its average" % mat)
        return [sum(e.color[k] for e in es) / len(es) for k in range(3)]
    colors = [s for s in n.inputs if s.links or isinstance(s.default_value, (list, tuple)) and len(s.default_value) >= 3]
    S.warn("material '%s': texture reduced to one color" % mat)
    for s in colors:
        return _color_of(s, mat)
    return [0.8, 0.8, 0.8]


def _num_of(sock):
    if sock.links:
        src = sock.links[0].from_socket
        if src.node.type == "VALUE":
            return float(src.default_value)
    v = sock.default_value
    return float(v) if isinstance(v, (int, float)) else 0.0


class Material(ID):
    _coll = "materials"
    diffuse_color = _vecprop("_dc", list)

    def __init__(self, name):
        super().__init__(name)
        self._init(_dc=[0.8, 0.8, 0.8, 1.0], node_tree=NodeTree(), metallic=0.0, roughness=0.4, blend_method="HASHED",
                   use_backface_culling=False, shadow_method="", use_nodes=True, show_transparent_back=True,
                   use_screen_refraction=False, refraction_depth=0.0, alpha_threshold=0.5, pass_index=0,
                   specular_intensity=0.5, specular_color=[1, 1, 1], surface_render_method="DITHERED", cycles=Loose(),
                   displacement_method="", use_transparent_shadow=True, line_color=[0, 0, 0, 1], preview_type="",
                   use_raytrace_refraction=False, thickness_mode="", volume_intersection_method="")

    def copy(self):
        import copy
        m = copy.deepcopy(self)
        data.materials._add(m)
        return m

    @classmethod
    def _from_kernel(cls, k):
        old = data.materials.get(k["name"])
        if old is not None:
            return old
        m = data.materials.new(k["name"])
        p = m.node_tree.nodes[0].inputs
        from mathutils import srgb_to_linear
        p["Base Color"].default_value = [srgb_to_linear(c) for c in k["color"][:3]]
        p["Alpha"].default_value = k["color"][3]
        p["Metallic"].default_value, p["Roughness"].default_value = k["metallic"], k["roughness"]
        p["Transmission Weight"].default_value, p["IOR"].default_value = k["transmission"], k["ior"]
        if any(k["emissive"]):
            p["Emission Color"].default_value = [srgb_to_linear(c) for c in k["emissive"]]
            p["Emission Strength"].default_value = k["emissive_strength"]
        return m

    def _shader(self, sock):
        """(principled-like dict) for whatever feeds a shader socket."""
        if not sock.links:
            return None
        n = sock.links[0].from_node
        i = n.inputs
        r = dict(color=[0.8] * 3, metallic=0.0, roughness=0.5, alpha=1.0, emissive=[0.0] * 3, emissive_strength=1.0,
                 transmission=0.0, ior=1.5)
        if n.type == "BSDF_PRINCIPLED":
            r.update(color=_color_of(i["Base Color"], self.name), metallic=_num_of(i["Metallic"]),
                     roughness=_num_of(i["Roughness"]), alpha=_num_of(i["Alpha"]), ior=_num_of(i["IOR"]),
                     transmission=_num_of(i["Transmission Weight"]))
            s = _num_of(i["Emission Strength"])
            if s > 0:
                r.update(emissive=_color_of(i["Emission Color"], self.name), emissive_strength=s)
        elif n.type == "EMISSION":
            c = _color_of(i["Color"], self.name)
            r.update(color=c, emissive=c, emissive_strength=_num_of(i["Strength"]))
        elif n.type in ("BSDF_DIFFUSE", "BSDF_GLOSSY", "BSDF_GLASS", "BSDF_TRANSPARENT"):
            r["color"] = _color_of(i["Color"], self.name)
            if n.type == "BSDF_DIFFUSE":
                r["roughness"] = 1.0
            elif n.type == "BSDF_TRANSPARENT":
                r["alpha"] = 0.0
            else:
                r["roughness"] = _num_of(i["Roughness"])
                r["metallic" if n.type == "BSDF_GLOSSY" else "transmission"] = 1.0
        elif n.type == "MIX_SHADER":
            a, b, f = self._shader(i[1]), self._shader(i[2]), 0.5 if i[0].links else _num_of(i[0])
            if a is None or b is None:
                return a or b
            for k in r:
                r[k] = [x + (y - x) * f for x, y in zip(a[k], b[k])] if isinstance(r[k], list) else a[k] + (b[k] - a[k]) * f
        else:
            for s in i:
                got = self._shader(s) if s.links else None
                if got:
                    return got
            S.warn("material '%s': %s has no equivalent" % (self.name, n.bl_idname))
        return r

    def _kernel(self):
        out = next((n for n in self.node_tree.nodes if n.type == "OUTPUT_MATERIAL"), None)
        r = self._shader(out.inputs["Surface"]) if out else None
        p = next((n for n in self.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        untouched = p is not None and p.inputs["Base Color"].default_value == [0.8, 0.8, 0.8, 1.0] \
            and not p.inputs["Base Color"].links
        if r is None or (untouched and self._dc[:3] != [0.8, 0.8, 0.8] and r["color"] == [0.8] * 3):
            r = dict(r or dict(alpha=1.0, emissive=[0.0] * 3, emissive_strength=1.0, transmission=0.0, ior=1.5,
                               metallic=self.metallic, roughness=self.roughness), color=self._dc[:3])

        def c01(x):
            return min(1.0, max(0.0, float(x)))
        return dict(name=self.name, color=[linear_to_srgb(c01(c)) for c in r["color"]] + [c01(r["alpha"])],
                    metallic=c01(r["metallic"]), roughness=c01(r["roughness"]),
                    emissive=[linear_to_srgb(c01(c)) for c in r["emissive"]],
                    emissive_strength=max(0.0, r["emissive_strength"]), transmission=c01(r["transmission"]),
                    ior=min(3.0, max(1.0, r["ior"])), double_sided=not self.use_backface_culling)


class Texture(ID):
    _coll = "textures"

    def __init__(self, name, type="CLOUDS"):
        super().__init__(name)
        self._init(type=type, noise_scale=0.25, noise_depth=2, noise_basis="", noise_type="", intensity=1.0, contrast=1.0,
                   turbulence=5.0, distortion=1.0, image=None, use_color_ramp=False, noise_intensity=1.0,
                   weight_1=1.0, distance_metric="", cloud_type="", color_ramp=Loose(), saturation=1.0,
                   musgrave_type="", octaves=2.0, lacunarity=2.0, dimension_max=1.0, extension="")

    def _sample(self, p):
        from mathutils import noise
        q = Vector(p) / (self.noise_scale or 1.0)
        v = 0.5 + 0.5 * noise.turbulence(q, self.noise_depth + 1, False)
        return min(1.0, max(0.0, (v - 0.5) * self.contrast + self.intensity - 0.5))


# ---------------------------------------------------------------- objects

class Camera(ID):
    _coll = "cameras"

    def __init__(self, name):
        super().__init__(name)
        self._init(type="PERSP", lens=50.0, sensor_width=36.0, sensor_height=24.0, sensor_fit="AUTO", ortho_scale=6.0,
                   clip_start=0.1, clip_end=100.0, shift_x=0.0, shift_y=0.0, dof=Loose(), lens_unit="MILLIMETERS",
                   display_size=1.0, passepartout_alpha=0.5, show_passepartout=True, background_images=Loose())

    @property
    def angle(self):
        return 2 * math.atan(self.sensor_width / 2 / self.lens)

    @angle.setter
    def angle(self, a):
        self.lens = self.sensor_width / 2 / math.tan(a / 2)

    angle_x = angle


class Light(Record):
    _coll = "lights"

    def __init__(self, name, type="POINT"):
        self.__dict__.update(_name=name, name=name, type=type, energy=10.0, color=[1.0, 1.0, 1.0])


class Modifier(Strict):
    def __init__(self, name, kind):
        if kind not in M.D:
            S.unsupported("%s modifier" % kind.replace("_", " ").title())
        import copy
        self._init(_obj=None, name=name, type=kind, show_viewport=True, show_render=True, show_in_editmode=True, show_expanded=True,
                   show_on_cage=False, use_pin_to_last=False, **copy.deepcopy(M.D[kind][1]))

    def __repr__(self):
        return '<bpy_struct, %sModifier("%s")>' % (self.type.title().replace("_", ""), self.name)

    def __setattr__(self, k, v):
        cur = self.__dict__.get(k)
        if isinstance(cur, list) and hasattr(v, "__len__"):
            v = list(v)
        elif cur is not None and isinstance(cur, (int, float)) and not isinstance(cur, bool) and hasattr(v, "__len__"):
            raise TypeError("%s.%s expected a number" % (self.type, k))
        elif k == "vertex_group" and self._obj is not None and v not in self._obj.vertex_groups:
            v = ""  # Blender clears a name the object does not have
        super().__setattr__(k, v)


class _Modifiers(Named):
    _obj = None

    def new(self, name, type):
        m = Modifier(name or type.title(), type)
        base, i = m.name, 1
        while m.name in self:
            m.name, i = "%s.%03d" % (base, i), i + 1
        m._obj = self._obj
        self.append(m)
        return m

    def remove(self, m):
        self[:] = [x for x in self if x is not m]

    def move(self, a, b):
        self.insert(b, self.pop(a))

    active = property(lambda s: s[-1] if s else None, lambda s, v: None)


class Constraint(Record):
    def __init__(self, type):
        self.__dict__.update(type=type, name=type.title().replace("_", " "), target=None, track_axis="TRACK_NEGATIVE_Z",
                             up_axis="UP_Y", influence=1.0, mute=False)


class _Constraints(Named):
    def new(self, type):
        if type not in ("TRACK_TO", "DAMPED_TRACK", "LOCKED_TRACK"):
            S.warn("%s constraint is ignored" % type)
        self.append(Constraint(type))
        return self[-1]

    def remove(self, c):
        self[:] = [x for x in self if x is not c]


class _Slot:
    link = "DATA"

    def __init__(self, mats, i):
        self._m, self._i = mats, i
        self.slot_index = i

    @property
    def material(self):
        return self._m[self._i]

    @material.setter
    def material(self, m):
        self._m[self._i] = m

    name = property(lambda s: s.material.name if s.material else "")


class Object(ID):
    _coll = "objects"
    _any_parent = False  # until one is set, removing an object need not look for its children
    location, scale = _vecprop("_loc"), _vecprop("_scl")
    delta_location = _vecprop("_dloc")

    def __init__(self, name, object_data=None):
        super().__init__(name)
        mods = _Modifiers()
        mods._obj = self
        self._init(_data=object_data, _loc=Vector(), _rot=Euler(), _quat=Quaternion(), _aa=[0.0, 0.0, 1.0, 0.0],
                   _scl=Vector((1, 1, 1)), _dloc=Vector(), _mode="XYZ", _parent=None,
                   matrix_parent_inverse=Matrix.Identity(4), modifiers=mods, constraints=_Constraints(), _sel=False,
                   hide_render=False, hide_viewport=False, _hide=False, display_type="TEXTURED", empty_display_type="",
                   empty_display_size=1.0, show_name=False, show_wire=False, show_in_front=False, color=[1, 1, 1, 1],
                   pass_index=0, hide_select=False, mode="OBJECT", parent_type="OBJECT", active_material_index=0,
                   instance_type="NONE", _icoll=None, active_shape_key_index=0, show_only_shape_key=False, lock_location=[False] * 3,
                   lock_rotation=[False] * 3, lock_scale=[False] * 3, cycles=Loose(), show_bounds=False, rigid_body=None,
                   track_axis="", visible_shadow=True, visible_camera=True, show_all_edges=False, up_axis="",
                   is_shadow_catcher=False, use_auto_smooth=False, display=Loose(), show_transparent=False,
                   show_texture_space=False, light_linking=Loose(), show_axis=False, is_holdout=False)

    @property
    def data(self):
        return self._data

    @data.setter
    def data(self, d):
        self._data = d

    vertex_groups = property(lambda s: s._data._groups if isinstance(s._data, Mesh) else _VGroups())

    @property
    def type(self):
        d = self._data
        return ("EMPTY" if d is None else "MESH" if isinstance(d, Mesh) else "FONT" if isinstance(d, TextCurve)
                else "CURVE" if isinstance(d, Curve) else "CAMERA" if isinstance(d, Camera) else "LIGHT")

    # rotation modes
    rotation_euler = _vecprop("_rot", Euler)
    rotation_quaternion = _vecprop("_quat")
    rotation_axis_angle = _vecprop("_aa")

    @property
    def rotation_mode(self):
        return self._mode

    @rotation_mode.setter
    def rotation_mode(self, m):
        r = self._rot3()
        self._mode = m
        self._set_rot(r)

    def _rot3(self):
        if self._mode == "QUATERNION":
            return self._quat.to_matrix()
        if self._mode == "AXIS_ANGLE":
            return Quaternion(self._aa[1:], self._aa[0]).to_matrix()
        return Euler(self._rot, self._mode).to_matrix()

    def _set_rot(self, r):
        if self._mode == "QUATERNION":
            self._quat[:] = r.to_quaternion()
        elif self._mode == "AXIS_ANGLE":
            q = r.to_quaternion()
            self._aa = [q.angle, *q.axis]
        else:
            self._rot = r.to_euler(self._mode)

    @property
    def matrix_basis(self):
        return self._basis()._tell(self._put_basis)

    def _basis(self):
        return Matrix.LocRotScale(self._loc + self._dloc, self._rot3(), self._scl)

    @matrix_basis.setter
    def matrix_basis(self, m):
        self._put_basis(m)

    def _put_basis(self, m):
        self._loc[:], self._scl[:] = m.translation - self._dloc, m.to_scale()
        r = m.normalized().to_3x3()
        x, y, z = r.col
        if max(abs(x.dot(y)), abs(y.dot(z)), abs(z.dot(x))) > 1e-6:
            r = r.to_quaternion().to_matrix()  # a skewed matrix has no exact rotation; this is Blender's pick
        self._set_rot(r)

    @property
    def matrix_local(self):
        m = self.matrix_parent_inverse @ self._basis() if self._parent else self._basis()
        return m._tell(lambda m: setattr(self, "matrix_local", m))

    @matrix_local.setter
    def matrix_local(self, m):
        self.matrix_basis = self.matrix_parent_inverse.inverted_safe() @ m if self._parent else m

    @property
    def matrix_world(self):
        return self._world()._tell(lambda m: setattr(self, "matrix_world", m))

    def _world(self):
        m = self._basis()
        if self._parent is not None:
            m = self._parent._world() @ self.matrix_parent_inverse @ m
        for c in self.constraints:
            if c.type in ("TRACK_TO", "DAMPED_TRACK", "LOCKED_TRACK") and c.target is not None and not c.mute:
                d = c.target._world().translation - m.translation
                if d.length > 1e-9:
                    up = c.up_axis if c.up_axis[-1] != c.track_axis[-1] else ("UP_Y" if c.track_axis[-1] != "Y" else "UP_Z")
                    m = Matrix.LocRotScale(m.translation, d.to_track_quat(c.track_axis, up), m.to_scale())
        return m

    @matrix_world.setter
    def matrix_world(self, m):
        m = m.to_4x4()
        if self._parent is not None:
            m = (self._parent._world() @ self.matrix_parent_inverse).inverted_safe() @ m
        self.matrix_basis = m

    @property
    def parent(self):
        return self._parent

    @parent.setter
    def parent(self, p):
        self._parent = p
        Object._any_parent = True
        self.matrix_parent_inverse = Matrix.Identity(4)

    children = property(lambda s: [o for o in data.objects if o._parent is s])

    @property
    def children_recursive(self):
        out = []
        for c in self.children:
            out += [c, *c.children_recursive]
        return out

    # selection and visibility
    def select_set(self, state, view_layer=None):
        self._sel = bool(state)

    def select_get(self, view_layer=None):
        return self._sel

    def hide_set(self, state, view_layer=None):
        self._hide = bool(state)

    def hide_get(self, view_layer=None):
        return self._hide

    def visible_get(self, **k):
        return not (self._hide or self.hide_viewport)

    instance_collection = property(lambda s: s._icoll)

    @instance_collection.setter
    def instance_collection(self, c):
        self._icoll = c

    # materials
    @property
    def material_slots(self):
        mats = getattr(self._data, "materials", [])
        return Named(_Slot(mats, i) for i in range(len(mats)))

    @property
    def active_material(self):
        mats = getattr(self._data, "materials", [])
        return mats[min(self.active_material_index, len(mats) - 1)] if len(mats) else None

    @active_material.setter
    def active_material(self, m):
        mats = self._data.materials
        if len(mats):
            mats[min(self.active_material_index, len(mats) - 1)] = m
        else:
            mats.append(m)

    # geometry
    def _base_geo(self):
        d = self._data
        if isinstance(d, Mesh):
            return (d._edit._geo() if d._edit else d._geo())
        return d._build() if isinstance(d, Curve) else Geo()

    def _keyed_geo(self):
        """The mesh in the shape its keys give it."""
        g = self._base_geo()
        keys = getattr(self._data, "shape_keys", None)
        if not keys or self._data._edit:
            return g
        pts = keys._mix(min(self.active_shape_key_index, len(keys.key_blocks) - 1) if self.show_only_shape_key else None)
        moved = g.with_points(array("d", itertools.chain.from_iterable(pts))) if g._r else None
        if moved is None:
            moved, g.v = g, [list(p) for p in pts]
        return moved

    def _evaluated_geo(self):
        g, whole = self._keyed_geo(), True
        busy = _evaluating
        if self in busy:
            raise RuntimeError("modifier loop: '%s' depends on itself" % self.name)
        busy.append(self)
        try:
            for m in self.modifiers:
                if m.show_viewport:
                    g = _run_modifier(g, m, self, whole)
                    whole = whole and m.type in M.KEEPS_VERTS
        finally:
            busy.pop()
        return g

    def evaluated_get(self, depsgraph=None):
        return _Evaluated(self)

    def to_mesh(self, preserve_all_data_layers=False, depsgraph=None):
        m = Mesh(self.name)
        m._set_geo(self._base_geo())
        m._mats = _Materials(getattr(self._data, "materials", []))
        return m

    def to_mesh_clear(self):
        pass

    @property
    def bound_box(self):
        lo, hi = M._bounds(self._evaluated_geo())
        return [Vector((x, y, z)) for x, y, z in (
            (lo[0], lo[1], lo[2]), (lo[0], lo[1], hi[2]), (lo[0], hi[1], hi[2]), (lo[0], hi[1], lo[2]),
            (hi[0], lo[1], lo[2]), (hi[0], lo[1], hi[2]), (hi[0], hi[1], hi[2]), (hi[0], hi[1], lo[2]))]

    @property
    def dimensions(self):
        lo, hi = M._bounds(self._evaluated_geo())
        return Vector([(b - a) * abs(s) for a, b, s in zip(lo, hi, self._world().to_scale())])

    @dimensions.setter
    def dimensions(self, d):
        lo, hi = M._bounds(self._evaluated_geo())
        for i in range(3):
            if hi[i] - lo[i] > 1e-12:
                self._scl[i] = d[i] / (hi[i] - lo[i])

    ray_cast, closest_point_on_mesh = _search.object_ray, _search.object_nearest

    @property
    def users_collection(self):
        return tuple(c for c in [context.scene.collection, *data.collections] if any(o is self for o in c._objects))

    def copy(self):
        import copy
        o = copy.copy(self)
        for k in ("_loc", "_rot", "_quat", "_aa", "_scl", "_dloc", "matrix_parent_inverse", "_props", "color"):
            o.__dict__[k] = copy.copy(self.__dict__[k])
        mods, cons = _Modifiers(), _Constraints()
        mods += [copy.copy(m) for m in self.modifiers]
        mods._obj = o
        cons += [copy.copy(c) for c in self.constraints]
        for m in mods:
            m.__dict__.update({k: list(v) for k, v in m.__dict__.items() if isinstance(v, list)}, _obj=o)
        o.__dict__.update(modifiers=mods, constraints=cons, mode="OBJECT", _sel=False)
        data.objects._add(o)
        return o

    def shape_key_add(self, name="Key", from_mix=True):
        d = self._data
        if not isinstance(d, Mesh):
            S.unsupported("Shape keys on a %s object" % self.type)
        first = d.shape_keys is None
        if first:
            d.shape_keys = ShapeKeys(d)
        return d.shape_keys._add(name, d._geo().peek(True).v if first
                                 else d.shape_keys._mix(None if from_mix else 0))

    def shape_key_remove(self, key):
        blocks = self._data.shape_keys.key_blocks
        blocks[:] = [k for k in blocks if k is not key]
        for k in blocks:
            if k.relative_key is key:
                k.relative_key = blocks[0]
        if not blocks:
            self._data.shape_keys = None

    def shape_key_clear(self):
        self._data.shape_keys = None

    @property
    def active_shape_key(self):
        keys = getattr(self._data, "shape_keys", None)
        return keys.key_blocks[min(self.active_shape_key_index, len(keys.key_blocks) - 1)] if keys else None

    def shade_smooth(self):
        self._data.shade_smooth()


class _Evaluated:
    """Result of evaluated_get: the object with its modifiers applied."""

    def __init__(self, o):
        self._o, self._m = o, None

    def __getattr__(self, k):
        return getattr(self._o, k)

    original = property(lambda s: s._o)

    @property
    def data(self):
        return self.to_mesh() if self._o.type in ("MESH", "CURVE", "FONT") else self._o.data

    def to_mesh(self, **k):
        if self._m is None:
            self._m = _mesh_from(self._o, True)
        return self._m


def _mesh_from(obj, evaluated=True):
    m = Mesh(obj.data.name)
    m._set_geo(obj._evaluated_geo() if evaluated else obj._base_geo())
    m._mats = _Materials(obj.data.materials)
    m._angle, m._unwrap = getattr(obj.data, "_angle", None), getattr(obj.data, "_unwrap", False)
    if isinstance(obj.data, Mesh) and all(x.type in M.KEEPS_VERTS for x in obj.modifiers):
        m._groups._take(obj.data._groups)
    return m


def _run_modifier(g, m, obj, whole=True):
    """`whole` means `g` still has the vertices of the object's mesh, so weights apply."""
    try:
        return M.run(g, m, obj, whole)
    except S.Unsupported:
        raise
    except RuntimeError as e:
        raise RuntimeError("%s modifier '%s' on '%s': %s" % (m.type.title(), m.name, obj.name, e)) from None


def _ignore(*a, **k):
    """Accepts anything, does nothing."""


_evaluating = []


class _ObjList(list):
    """Collection.objects / .children"""

    def __init__(self, items, kind):
        super().__init__(items)
        self._items, self._kind = items, kind

    def link(self, x):
        if x in self._items:
            raise RuntimeError("Error: %s '%s' already in collection" % (self._kind, x.name))
        self._items.append(x)
        self.append(x)

    def unlink(self, x):
        if x not in self._items:
            raise RuntimeError("Error: %s '%s' not in collection" % (self._kind, x.name))
        self._items[:] = [i for i in self._items if i is not x]
        self[:] = self._items

    get = Named.get
    keys = Named.keys
    values = Named.values
    items = Named.items
    find = Named.find
    __contains__ = Named.__contains__

    def __getitem__(self, k):
        if isinstance(k, str):
            return self.get(k) or data.objects[k]
        return list.__getitem__(self, k)


class Collection(ID):
    _coll = "collections"

    def __init__(self, name):
        super().__init__(name)
        self._init(_objects=[], _children=[], hide_viewport=False, hide_render=False, hide_select=False,
                   color_tag="NONE", instance_offset=Vector())

    objects = property(lambda s: _ObjList(s._objects, "Object"))
    children = property(lambda s: _ObjList(s._children, "Collection"))

    @property
    def all_objects(self):
        out = Named(self._objects)
        for c in self._children:
            out.extend(o for o in c.all_objects if o not in out)
        return out

    @property
    def children_recursive(self):
        out = []
        for c in self._children:
            out += [c, *c.children_recursive]
        return out


class _Render(Record):
    def __init__(self):
        self.__dict__.update(resolution_x=1920, resolution_y=1080, resolution_percentage=100, filepath="/tmp/",
                             engine="BLENDER_EEVEE", film_transparent=False, use_file_extension=True, fps=24)


class Scene(ID):
    _coll = "scenes"

    def __init__(self, name):
        super().__init__(name)
        img = Loose()
        img.file_format = "PNG"
        render = _Render()
        render.image_settings = img
        cursor = _pytypes.SimpleNamespace(location=Vector(), rotation_euler=Euler(), matrix=Matrix.Identity(4))
        units = Loose()
        units.__dict__.update(system="METRIC", length_unit="METERS", scale_length=1.0)
        self._init(collection=Collection("Scene Collection"), camera=None, render=render, cursor=cursor, world=None,
                   frame_start=1, frame_end=250, frame_current=1, cycles=Loose(), eevee=Loose(), view_settings=Loose(),
                   display_settings=Loose(), unit_settings=units, tool_settings=ToolSettings(), view_layers=[Loose()],
                   sequencer_colorspace_settings=Loose(), display=Loose(), gravity=[0, 0, -9.81], use_nodes=False,
                   node_tree=None, rigidbody_world=None, timeline_markers=Loose(), use_gravity=True, frame_step=1,
                   compositing_node_group=None)

    objects = property(lambda s: s.collection.all_objects)

    def frame_set(self, frame, **k):
        self.frame_current = frame

    def ray_cast(self, depsgraph, origin, direction, distance=_search.FAR):
        def placed():
            for o, _, at in _placed(_exportable(False)):
                yield o, o._world() if at is None else at @ o._world()
        return _search.scene_ray(placed, origin, direction, distance)

    def cursor_location(self):
        return self.cursor.location


class _LayerObjects:
    active = property(lambda s: context._active, lambda s, o: context._set_active(o))

    def __iter__(self):
        return iter(context.scene.objects)

    def __len__(self):
        return len(context.scene.objects)

    def __getitem__(self, k):
        return context.scene.objects[k]

    def get(self, k, d=None):
        return context.scene.objects.get(k, d)

    def __contains__(self, k):
        return k in context.scene.objects

    selected = property(lambda s: context.selected_objects)


class _LayerCollection:
    def __init__(self, c):
        self.__dict__.update(collection=c, name=c.name)

    children = property(lambda s: Named(_LayerCollection(c) for c in s.collection._children))
    exclude = property(lambda s: s.collection.hide_render,
                       lambda s, v: setattr(s.collection, "hide_render", bool(v)))
    hide_viewport = property(lambda s: s.collection.hide_viewport,
                             lambda s, v: setattr(s.collection, "hide_viewport", bool(v)))


class _ViewLayer(Record):
    name = "ViewLayer"
    objects = _LayerObjects()

    @property
    def layer_collection(self):
        return _LayerCollection(context.scene.collection)

    @property
    def active_layer_collection(self):
        return _LayerCollection(context.collection)

    @active_layer_collection.setter
    def active_layer_collection(self, lc):
        context._collection = lc.collection

    def __setattr__(self, k, v):
        if k == "active_layer_collection":
            context._collection = v.collection
        else:
            self.__dict__[k] = v

    def update(self):
        _search.stale()


class _Instance:
    is_instance = False

    def __init__(self, o):
        self.object, self.matrix_world, self.instance_object = _Evaluated(o), o.matrix_world, None


class _Depsgraph:
    scene = property(lambda s: context.scene)
    objects = property(lambda s: [_Evaluated(o) for o in context.scene.objects])
    object_instances = property(lambda s: [_Instance(o) for o in context.scene.objects])
    mode = "VIEWPORT"

    def update(self):
        pass

    def id_eval_get(self, o):
        return o.evaluated_get(self)


class Context:
    """bpy.context"""

    def __init__(self):
        self._active, self._collection, self._override = None, None, {}
        self.scene, self.view_layer = Scene("Scene"), _ViewLayer()
        self.preferences, self.window_manager = Loose(), Loose()
        self.area = self.region = self.space_data = self.window = self.screen = None
        self._selmode = "VERT"
        self.workspace, self.tool_settings = Loose(), self.scene.tool_settings
        self.window_manager.windows = []

    def _set_active(self, o):
        self._active = o

    collection = property(lambda s: s._collection or s.scene.collection)
    layer_collection = property(lambda s: _LayerCollection(s.collection))
    blend_data = property(lambda s: data)

    @property
    def active_object(self):
        return self._override.get("active_object") or self._override.get("object") or self._active

    object = active_object
    edit_object = property(lambda s: s._active if s._active and s._active.mode == "EDIT" else None)

    @property
    def mode(self):
        o = self.active_object
        return "EDIT_MESH" if o and o.mode == "EDIT" else "OBJECT"

    @property
    def selected_objects(self):
        for k in ("selected_objects", "selected_editable_objects"):
            if k in self._override:
                return list(self._override[k])
        return [o for o in self.scene.objects if o._sel]

    selected_editable_objects = selected_objects
    visible_objects = property(lambda s: [o for o in s.scene.objects if o.visible_get()])
    editable_objects = visible_objects

    def evaluated_depsgraph_get(self):
        _search.stale()
        return _Depsgraph()

    @contextlib.contextmanager
    def temp_override(self, window=None, area=None, region=None, screen=None, **kw):
        old, self._override = self._override, dict(self._override, **kw)
        try:
            yield self
        finally:
            self._override = old

    def copy(self):
        return dict(object=self.active_object, active_object=self.active_object,
                    selected_objects=self.selected_objects, scene=self.scene)

    def __getstate__(self):
        d = dict(self.__dict__)
        d["_override"] = {}
        return d


class BlendData:
    """bpy.data"""

    def __init__(self):
        self.objects, self.meshes = DataColl(Object), _Meshes(Mesh)
        self.curves = DataColl(Curve, _new_curve)
        self.materials, self.cameras, self.lights = DataColl(Material), DataColl(Camera), DataColl(Light)
        self.collections, self.textures = DataColl(Collection), DataColl(Texture)
        self.filepath, self.is_saved, self.is_dirty = "", False, True
        for k in ("worlds", "images", "node_groups", "actions", "fonts", "libraries", "particles", "texts", "brushes",
                  "linestyles", "palettes", "sounds", "shape_keys", "window_managers", "screens", "workspaces"):
            setattr(self, k, _Stub(k))
        for k in ("armatures", "metaballs", "lattices", "volumes", "grease_pencils", "pointclouds", "hair_curves"):
            setattr(self, k, _Missing(k))
        self.scenes = DataColl(Scene)

    batch_remove = _ignore

    def orphans_purge(self, *a, **k):
        return 0


class _Meshes(DataColl):
    def new_from_object(self, obj, preserve_all_data_layers=False, depsgraph=None):
        o, ev = (obj._o, True) if isinstance(obj, _Evaluated) else (obj, depsgraph is not None)
        return self._add(_mesh_from(o, ev))


class _StubID(Record):
    def __init__(self, name):
        self.__dict__.update(name=name, node_tree=NodeTree(False), use_nodes=True)
        bg = self.node_tree.nodes.new("ShaderNodeBackground")
        bg.name, bg.type = "Background", "BACKGROUND"


class _Stub(DataColl):
    """Data with no geometry: accepted, not exported."""

    def __init__(self, kind):
        super().__init__(_StubID)
        self._kind = kind

    def _unique(self, name):
        return name

    def _rename(self, x, name):
        x._name = name

    def _add(self, x):
        x._name = x.name
        self._items.append(x)
        return x

    def load(self, path, **k):
        S.warn("bpy.data.%s.load: file is not used" % self._kind)
        return self.new(os.path.basename(str(path)))

    def new(self, name="", *a, **k):
        if self._kind == "node_groups":
            S.unsupported("Geometry and shader node groups")
        return super().new(name or self._kind)


class _Missing(DataColl):
    def __init__(self, kind):
        super().__init__(_StubID)
        self._kind = kind

    def new(self, *a, **k):
        S.unsupported("bpy.data.%s" % self._kind)


# ---------------------------------------------------------------- module state

_startup = {"Cube": "MESH", "Light": "LIGHT", "Camera": "CAMERA"}
data = BlendData()
context = Context()
data.scenes._add(context.scene)

path = _mod("path")
path.abspath = lambda p, **k: os.path.join(os.getcwd(), p[2:]) if str(p).startswith("//") else str(p)
path.relpath = lambda p, start=None: os.path.relpath(p, start or os.getcwd())
path.basename = os.path.basename
path.ensure_ext = lambda p, ext, **k: p if p.lower().endswith(ext.lower()) else p + ext
path.clean_name = lambda n, **k: re.sub(r"[^\w.-]", "_", n)

app = _mod("app")
app.version, app.version_string, app.background, app.tempdir = (5, 2, 0), "5.2.0", True, ""
app.binary_path, app.build_hash, app.factory_startup = "", b"sculta", True
app.debug = False
app.handlers = Loose()
app.timers = _pytypes.SimpleNamespace(register=lambda f, **k: f(), unregister=_ignore, is_registered=lambda f: False)
app.translations = Loose()

utils = _mod("utils")


def _annotated(cls):
    """Declared properties, base classes first, as {name: default}."""
    out = {}
    for c in reversed(cls.__mro__):
        for k, v in c.__dict__.get("__annotations__", {}).items():
            if isinstance(v, str):  # from __future__ import annotations
                try:
                    v = eval(v, dict(vars(sys.modules.get(c.__module__) or sys), bpy=sys.modules["bpy"]))
                except Exception:
                    continue
            if not isinstance(v, type):
                out[k] = v
    return out


def _register(cls):
    for k, v in _annotated(cls).items():
        if k not in cls.__dict__:
            setattr(cls, k, v)
    if issubclass(cls, types.Operator):
        ops._register(cls)
    if getattr(types, cls.__name__, cls) is cls:
        setattr(types, cls.__name__, cls)


def _unregister(cls):
    if issubclass(cls, types.Operator):
        ops._unregister(cls)


utils.register_class, utils.unregister_class = _register, _unregister
utils.register_classes_factory = lambda cs: (lambda: [_register(c) for c in cs] and None,
                                             lambda: [_unregister(c) for c in reversed(cs)] and None)
utils.user_resource = lambda *a, **k: ""
utils.previews = Loose()

props = _mod("props")


def _enum_default(items=(), default=None, **k):
    return default if default is not None else items[0][0] if isinstance(items, (list, tuple)) and items else ""


for _n, _d in (("Bool", False), ("Int", 0), ("Float", 0.0), ("String", "")):
    setattr(props, _n + "Property", lambda _d=_d, **k: k.get("default", _d))
    setattr(props, _n + "VectorProperty", lambda _d=_d, **k: tuple(k.get("default", (_d,) * k.get("size", 3))))
props.EnumProperty = _enum_default
props.PointerProperty = lambda type=None, **k: type() if type and issubclass(type, types.PropertyGroup) else None
props.CollectionProperty = lambda type=None, **k: []

types = _mod("types")
for _c in (Object, Mesh, Curve, TextCurve, Material, Camera, Light, Collection, Scene, Modifier, Spline, MeshVertex,
           MeshEdge, MeshPolygon, NodeTree, Node, Texture, Context, BlendData, ID):
    setattr(types, _c.__name__, _c)
for _n in ("Operator", "Panel", "PropertyGroup", "Menu", "AddonPreferences", "UIList", "World", "Image", "Armature"):
    setattr(types, _n, type(_n, (), {}))
types.Operator.report = lambda self, kind, message: print("%s: %s" % (", ".join(kind), message))


def _object_data_add(ctx, obdata, operator=None, name=None):
    o = data.objects.new(name or obdata.name, obdata)
    o.location = context.scene.cursor.location
    context.collection.objects.link(o)
    for x in context.scene.objects:
        x._sel = x is o
    context._active = o
    return o


def _world_to_camera_view(scene, obj, coord):
    c = obj._world().normalized().inverted() @ Vector(coord)
    w, h = scene.render.resolution_x, scene.render.resolution_y
    half = obj.data.ortho_scale / 2 if obj.data.type == "ORTHO" else -c.z * obj.data.sensor_width / 2 / obj.data.lens
    big = max(w, h)
    return Vector((c.x / (half * w / big or 1) / 2 + 0.5, c.y / (half * h / big or 1) / 2 + 0.5, -c.z))


bpy_extras = _pytypes.ModuleType("bpy_extras")
for _n, _members in {
        "object_utils": dict(object_data_add=_object_data_add, world_to_camera_view=_world_to_camera_view,
                             AddObjectHelper=type("AddObjectHelper", (), {})),
        "io_utils": dict(ExportHelper=type("ExportHelper", (), {}), ImportHelper=type("ImportHelper", (), {})),
        "node_shader_utils": {}, "mesh_utils": {}}.items():
    _m = sys.modules["bpy_extras." + _n] = _pytypes.ModuleType("bpy_extras." + _n)
    _m.__dict__.update(_members)
    setattr(bpy_extras, _n, _m)
sys.modules["bpy_extras"] = bpy_extras


# ---------------------------------------------------------------- start and finish

def _hidden_collections():
    out = set()

    def walk(c, hid):
        hid = hid or c.hide_render or c.hide_viewport
        for o in c._objects:
            (out.add if hid else shown.add)(id(o))
        for k in c._children:
            walk(k, hid)
    shown = set()
    walk(context.scene.collection, False)
    return out - shown


def _exportable(final=True):
    hid = _hidden_collections()
    for o in context.scene.objects:
        if final and o.hide_render or o.hide_viewport or o._hide or id(o) in hid or o.display_type in ("WIRE", "BOUNDS"):
            continue
        yield o


def _placed(objects):
    """(object, name, extra placement or None), with collection instances taken apart."""
    for o in objects:
        if o.type == "EMPTY" and o._icoll is not None:
            for c in o._icoll.all_objects:
                yield c, "%s.%s" % (o.name, c.name), o._world() @ Matrix.Translation(-o._icoll.instance_offset)
        else:
            yield o, o.name, None


def _payload(objects, final=False):
    """Wire form of the given objects, world space, modifiers applied."""
    out, bare = [], []

    def emit(o, name, extra):
        d = o._data
        if final and isinstance(d, Mesh) and d._lazy == name and not o.modifiers and extra is None \
                and o._world() == Matrix.Identity(4):
            out.append({"name": name, "keep": True})
            return
        if not isinstance(d, (Mesh, Curve)):
            return
        g = o._evaluated_geo().copy()
        points, faces = g.info()[:2]
        if not faces:
            if points:
                bare.append(name)
            return
        mw = extra @ o._world() if extra is not None else o._world()
        g.transform(mw)
        mats = [m._kernel() if m else dict(DEFAULT_MAT) for m in d.materials]
        out.append({"name": name, "mats": mats, "origin": list(mw.translation),
                    "angle": math.degrees(d._angle) if getattr(d, "_angle", None) is not None else None,
                    "unwrap": bool(getattr(d, "_unwrap", False)) and not (g._r is None and g.uv)})
        if g._r:
            S.kept.append(g._r)
            out[-1]["geo"] = g._r.id
        else:
            out[-1].update(mesh={"v": [c for p in g.v for c in p], "f": g.f, "m": g.m},
                           smooth=g.s if any(g.s) else [], uv=g.uv or [])
    for placed in _placed(objects):
        emit(*placed)
    if bare and final:
        S.warn("no faces, so not in the scene: " + ", ".join(bare))
    return out


DEFAULT_MAT = dict(name="default", color=[0.78, 0.80, 0.84, 1.0], metallic=0.0, roughness=0.55, emissive=[0.0] * 3,
                   emissive_strength=1.0, transmission=0.0, ior=1.5, double_sided=False)


def _leave_edit_mode():
    for o in data.objects:
        if o.mode != "OBJECT":
            if isinstance(o._data, Mesh) and o._data._edit is not None:
                o._data._edit.to_mesh(o._data)
                o._data._edit = None
            o.mode = "OBJECT"


def _start(job):
    """Restore the previous eval's objects, then follow whatever changed the parts since."""
    global data, context, _startup, _keep_state
    _keep_state = job["persist"]
    parts, known = job["parts"], {}
    if job.get("state"):
        import base64
        import pickle
        st = job["state"]
        known = st["parts"]
        data, context, _startup = pickle.loads(base64.b64decode(st["pickle"]))
    for name, fp in known.items():
        o = data.objects.get(name)
        if o is not None and parts.get(name) != fp:
            data.objects.remove(o)
    for name, fp in parts.items():
        if known.get(name) != fp:
            me = data.meshes.new(name)
            me._lazy = name
            context.scene.collection.objects.link(data.objects.new(name, me))


def _finish():
    _leave_edit_mode()
    out = {"objects": _payload(_exportable(), True), "state": ""}
    if _keep_state:
        import base64
        import pickle
        sys.setrecursionlimit(max(20_000, sys.getrecursionlimit()))
        try:
            out["state"] = base64.b64encode(pickle.dumps((data, context, _startup))).decode()
        except Exception as e:
            S.warn("objects are baked for the next call (%s)" % e)
    return out


_keep_state = False

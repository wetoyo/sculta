"""bpy.ops"""
import fnmatch
import math
import os

import _sculta as S
import _sculta_modifiers as M
import bmesh as B
import bpy
from _sculta_search import stale
from bmesh import Geo
from mathutils import Euler, Matrix, Vector

FIN, CAN = {"FINISHED"}, {"CANCELLED"}
_table = {}
# Whole operator families that only touch the interface, animation or files Sculta does not use.
_IGNORED = {"view3d", "screen", "outliner", "ed", "anim", "nla", "sound", "preferences", "file", "text", "wm", "scene",
            "world", "node", "graph", "action", "marker", "workspace", "ui", "image", "render", "constraint", "font",
            "script", "console", "info", "buttons", "clip", "cycles", "texture", "ptcache", "rigidbody", "uv",
            "material", "collection", "extensions", "geometry"}
_IGNORED_OPS = {"object.light_add", "mesh.customdata_custom_splitnormals_clear", "object.lightprobe_add",
                "object.speaker_add", "object.constraint_add", "object.visual_transform_apply", "mesh.select_similar",
                "mesh.customdata_custom_splitnormals_add", "mesh.mark_freestyle_edge", "object.gpencil_add", "object.paths_calculate"}


def op(name):
    def deco(fn):
        _table[name] = fn
        return fn
    return deco


class _Op:
    def __init__(self, name):
        self._name = name

    def __call__(self, *args, **kw):
        # Leading arguments are a context override dict and/or an execution mode.
        over = next((a for a in args if isinstance(a, dict)), None)
        fn = _table[self._name]
        code = fn.__code__
        if not code.co_flags & 0x08:
            known = code.co_varnames[:code.co_argcount]
            for k in [k for k in kw if k not in known]:
                S.warn("bpy.ops.%s: ignored %s" % (self._name, k))
                del kw[k]
        try:
            if over is None:
                return fn(**kw) or set(FIN)
            with bpy.context.temp_override(**over):
                return fn(**kw) or set(FIN)
        finally:
            stale()

    def poll(self, *a, **k):
        return True

    def __repr__(self):
        return "bpy.ops." + self._name


class _Family:
    def __init__(self, name):
        self._name = name

    def __getattr__(self, k):
        if k.startswith("__"):
            raise AttributeError(k)
        full = "%s.%s" % (self._name, k)
        if full in _table:
            return _Op(full)
        if full in _IGNORED_OPS or self._name in _IGNORED:
            def skip(*a, **kw):
                S.warn("bpy.ops.%s has no effect in Sculta" % full)
                return set(FIN)
            return skip
        S.unsupported("bpy.ops.%s" % full)


def _ops_getattr(name):
    if name.startswith("__"):
        raise AttributeError(name)
    return _Family(name)


bpy.ops = bpy._mod("ops")
bpy.ops.__getattr__ = _ops_getattr


def _register(cls):
    name = getattr(cls, "bl_idname", cls.__name__)

    def run(**kw):
        if hasattr(cls, "poll") and not cls.poll(bpy.context):
            raise RuntimeError("Operator bpy.ops.%s.poll() failed, context is incorrect" % name)
        self = cls()
        for k, v in kw.items():
            setattr(self, k, v)
        return self.execute(bpy.context)

    _table[name] = run


bpy.ops._register = _register
bpy.ops._unregister = lambda cls: _table.pop(getattr(cls, "bl_idname", cls.__name__), None)


# ---------------------------------------------------------------- shared helpers

def ctx():
    return bpy.context


def active(kinds=None):
    o = ctx().active_object
    if o is None:
        raise RuntimeError("Operator failed: context is incorrect (no active object)")
    if kinds and o.type not in kinds:
        raise RuntimeError("Operator failed: active object '%s' is a %s, expected %s" % (o.name, o.type, "/".join(kinds)))
    return o


def selected():
    return ctx().selected_objects


def add_object(name, d, location=None, rotation=(0, 0, 0), scale=(1, 1, 1), align="WORLD"):
    for o in ctx().scene.objects:
        o._sel = False
    o = bpy.data.objects.new(name, d)
    o.location = ctx().scene.cursor.location if location is None else location
    o.rotation_euler = rotation
    o.scale = scale
    ctx().collection.objects.link(o)
    o._sel = True
    ctx()._active = o
    return o


def edits():
    """(object, bmesh) pairs in edit mode."""
    out = [(o, o._data._edit) for o in ctx().scene.objects if o.type == "MESH" and o._data._edit is not None]
    if not out:
        raise RuntimeError("Operator failed: context is incorrect (enter Edit Mode first)")
    return out


def sel(seq):
    return [x for x in seq if x.select]


def geom(bm):
    return sel(bm.verts) + sel(bm.edges) + sel(bm.faces)


def select_only(bm, elems):
    for s in (bm.verts, bm.edges, bm.faces):
        for x in s:
            x._s = False
    for x in elems:
        x.select_set(True)
    flush(bm)


def flush(bm):
    mode = ctx()._selmode
    for f in sel(bm.faces):
        f.select_set(True)
    for e in sel(bm.edges):
        e.select_set(True)
    if mode == "VERT":
        for e in bm.edges:
            e._s = all(v.select for v in e.verts)
    if mode in ("VERT", "EDGE"):
        for f in bm.faces:
            f._s = all(e.select for e in f.edges)


# ---------------------------------------------------------------- primitives

def add_mesh(name, g, location, rotation, scale=None):
    c = ctx()
    loc = Vector(c.scene.cursor.location if location is None else location)
    if c.edit_object is not None:
        o = c.edit_object
        g.transform(o._world().inverted_safe()
                    @ Matrix.LocRotScale(loc, Euler(rotation), Vector(scale or (1, 1, 1))))
        bm = o._data._edit
        vs, fs = bm._load(g)
        select_only(bm, vs + fs)
        return set(FIN)
    if scale is not None:
        g.transform(Matrix.Diagonal((*scale, 1.0)))  # Blender bakes the operator's scale into the mesh
    me = bpy.data.meshes.new(name)
    me._set_geo(g)
    add_object(name, me, loc, rotation)
    return set(FIN)


def _scale_arg(scale):
    s = [float(c) for c in scale]
    return None if s in ([0.0] * 3, [1.0] * 3) else s


@op("mesh.primitive_cube_add")
def cube(size=2.0, calc_uvs=True, enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0),
         scale=(0, 0, 0)):
    add_mesh("Cube", B.geo_cube(size), location, rotation, _scale_arg(scale))
    _maybe_edit(enter_editmode)


def _maybe_edit(flag):
    if flag:
        mode_set("EDIT")


@op("mesh.primitive_plane_add")
def plane(size=2.0, calc_uvs=True, enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0),
          scale=(0, 0, 0)):
    add_mesh("Plane", B.geo_grid(1, 1, size), location, rotation, _scale_arg(scale))
    _maybe_edit(enter_editmode)


@op("mesh.primitive_grid_add")
def grid(x_subdivisions=10, y_subdivisions=10, size=2.0, calc_uvs=True, enter_editmode=False, align="WORLD",
         location=None, rotation=(0, 0, 0), scale=(0, 0, 0)):
    add_mesh("Grid", B.geo_grid(x_subdivisions, y_subdivisions, size), location, rotation, _scale_arg(scale))
    _maybe_edit(enter_editmode)


@op("mesh.primitive_circle_add")
def circle(vertices=32, radius=1.0, fill_type="NOTHING", calc_uvs=True, enter_editmode=False, align="WORLD",
           location=None, rotation=(0, 0, 0), scale=(0, 0, 0)):
    add_mesh("Circle", B.geo_circle(vertices, radius, fill_type), location, rotation, _scale_arg(scale))
    _maybe_edit(enter_editmode)


@op("mesh.primitive_cylinder_add")
def cylinder(vertices=32, radius=1.0, depth=2.0, end_fill_type="NGON", calc_uvs=True, enter_editmode=False,
             align="WORLD", location=None, rotation=(0, 0, 0), scale=(0, 0, 0)):
    add_mesh("Cylinder", B.geo_cone(vertices, radius, radius, depth, end_fill_type), location, rotation,
             _scale_arg(scale))
    _maybe_edit(enter_editmode)


@op("mesh.primitive_cone_add")
def cone(vertices=32, radius1=1.0, radius2=0.0, depth=2.0, end_fill_type="NGON", calc_uvs=True, enter_editmode=False,
         align="WORLD", location=None, rotation=(0, 0, 0), scale=(0, 0, 0)):
    add_mesh("Cone", B.geo_cone(vertices, radius1, radius2, depth, end_fill_type), location, rotation,
             _scale_arg(scale))
    _maybe_edit(enter_editmode)


@op("mesh.primitive_uv_sphere_add")
def uv_sphere(segments=32, ring_count=16, radius=1.0, calc_uvs=True, enter_editmode=False, align="WORLD",
              location=None, rotation=(0, 0, 0), scale=(0, 0, 0)):
    add_mesh("Sphere", B.geo_uv_sphere(segments, ring_count, radius), location, rotation, _scale_arg(scale))
    _maybe_edit(enter_editmode)


@op("mesh.primitive_ico_sphere_add")
def ico_sphere(subdivisions=2, radius=1.0, calc_uvs=True, enter_editmode=False, align="WORLD", location=None,
               rotation=(0, 0, 0), scale=(0, 0, 0)):
    add_mesh("Icosphere", B.geo_ico_sphere(subdivisions, radius), location, rotation, _scale_arg(scale))
    _maybe_edit(enter_editmode)


@op("mesh.primitive_torus_add")
def torus(align="WORLD", location=None, rotation=(0, 0, 0), major_segments=48, minor_segments=12, mode="MAJOR_MINOR",
          major_radius=1.0, minor_radius=0.25, abso_major_rad=1.25, abso_minor_rad=0.75, generate_uvs=True):
    if mode == "EXT_INT":
        major_radius, minor_radius = (abso_major_rad + abso_minor_rad) / 2, (abso_major_rad - abso_minor_rad) / 2
    add_mesh("Torus", B.geo_torus(major_radius, minor_radius, major_segments, minor_segments), location, rotation)


def _curve(name, kind, pts, cyc, radius, location, rotation, scale=None, order=4):
    d = bpy.data.curves.new(name, "CURVE")
    d.dimensions = "3D"
    sp = d.splines.new(kind)
    if kind == "BEZIER":
        sp.bezier_points.add(len(pts) - 1)
        for bp, (co, hl, hr) in zip(sp.bezier_points, pts):
            bp.co, bp.handle_left, bp.handle_right = ([c * radius for c in p] for p in (co, hl, hr))
            bp.handle_left_type = bp.handle_right_type = "AUTO" if cyc else "ALIGNED"
    else:
        sp.points.add(len(pts) - 1)
        for p, co in zip(sp.points, pts):
            p.co = [c * radius for c in co[:3]] + [co[3]]
        sp.order_u = order
    sp.use_cyclic_u = cyc
    add_object(name, d, location, rotation)


@op("curve.primitive_bezier_curve_add")
def bezier_curve(radius=1.0, enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    _curve("BezierCurve", "BEZIER", [((-1, 0, 0), (-1.5, -0.5, 0), (-0.5, 0.5, 0)), ((1, 0, 0), (0, 0, 0), (2, 0, 0))],
           False, radius, location, rotation)


@op("curve.primitive_bezier_circle_add")
def bezier_circle(radius=1.0, enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    k = 0.5522847
    _curve("BezierCircle", "BEZIER", [((-1, 0, 0), (-1, -k, 0), (-1, k, 0)), ((0, 1, 0), (-k, 1, 0), (k, 1, 0)),
                                      ((1, 0, 0), (1, k, 0), (1, -k, 0)), ((0, -1, 0), (k, -1, 0), (-k, -1, 0))],
           True, radius, location, rotation)


@op("curve.primitive_nurbs_path_add")
def nurbs_path(radius=1.0, enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    _curve("NurbsPath", "NURBS", [(x, 0, 0, 1) for x in (-2, -1, 0, 1, 2)], False, radius, location, rotation, order=5)
    ctx()._active.data.splines[0].use_endpoint_u = True
    ctx()._active.data.use_path = True


@op("curve.primitive_nurbs_circle_add")
def nurbs_circle(radius=1.0, enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    w = math.sqrt(0.5)
    _curve("NurbsCircle", "NURBS", [(0, -1, 0, 1), (-1, -1, 0, w), (-1, 0, 0, 1), (-1, 1, 0, w), (0, 1, 0, 1),
                                    (1, 1, 0, w), (1, 0, 0, 1), (1, -1, 0, w)], True, radius, location, rotation,
           order=3)
    sp = ctx()._active.data.splines[0]
    sp.use_endpoint_u = sp.use_bezier_u = True


@op("object.text_add")
def text_add(radius=1.0, enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    d = bpy.data.curves.new("Text", "FONT")
    d.size = radius
    add_object("Text", d, location, rotation)


@op("object.empty_add")
def empty_add(type="PLAIN_AXES", radius=1.0, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    add_object("Empty", None, location, rotation).empty_display_size = radius


@op("object.camera_add")
def camera_add(enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    o = add_object("Camera", bpy.data.cameras.new("Camera"), location, rotation)
    ctx().scene.camera = ctx().scene.camera or o


@op("object.light_add")
def light_add(type="POINT", radius=1.0, align="WORLD", location=None, rotation=(0, 0, 0), scale=None):
    add_object(type.title(), bpy.data.lights.new(type.title(), type), location, rotation)


@op("object.add")
def object_add(radius=1.0, type="EMPTY", enter_editmode=False, align="WORLD", location=None, rotation=(0, 0, 0),
               scale=None):
    if type == "MESH":
        add_object("Mesh", bpy.data.meshes.new("Mesh"), location, rotation)
    elif type in ("CURVE", "FONT"):
        add_object(type.title(), bpy.data.curves.new(type.title(), type), location, rotation)
    elif type == "EMPTY":
        add_object("Empty", None, location, rotation)
    else:
        S.unsupported("%s objects" % type)


@op("object.armature_add")
def armature_add(**k):
    S.unsupported("Armatures", "pose the parts with object transforms")


# ---------------------------------------------------------------- object operators

@op("object.vertex_group_add")
def vertex_group_add():
    active(("MESH",)).vertex_groups.new("Group")


@op("object.vertex_group_assign")
def vertex_group_assign():
    for o, bm in edits():
        g = o.vertex_groups.active or o.vertex_groups.new("Group")
        g.add([i for i, v in enumerate(bm.verts) if v.select], ctx().tool_settings.vertex_group_weight)


@op("object.vertex_group_remove")
def vertex_group_remove(all=False, all_unlocked=False):
    groups = active(("MESH",)).vertex_groups
    if all or all_unlocked:
        groups.clear()
    elif groups:
        groups.remove(groups.active)


@op("object.shape_key_add")
def shape_key_add(from_mix=True):
    active(("MESH",)).shape_key_add(from_mix=from_mix)


@op("object.shape_key_remove")
def shape_key_remove(all=False, apply_mix=False):
    o = active(("MESH",))
    if apply_mix and o._data.shape_keys:
        g = o._keyed_geo()
        o._data.shape_keys = None
        o._data._set_geo(g)
    elif all:
        o.shape_key_clear()
    elif o.active_shape_key:
        o.shape_key_remove(o.active_shape_key)


@op("object.mode_set")
def mode_set(mode="OBJECT", toggle=False):
    o = active()
    if mode == "EDIT":
        if o.type != "MESH":
            S.unsupported("Edit Mode on a %s object" % o.type)
        for x in {id(x): x for x in [o, *(s for s in selected() if s.type == "MESH")]}.values():
            if x._data._edit is None:
                bm = B.BMesh()
                x._data._need()
                bm.from_mesh(x._data)
                x._data._edit = bm
                bm.select_mode = {ctx()._selmode}
                x.mode = "EDIT"
                flush(bm)
    elif mode == "OBJECT":
        bpy._leave_edit_mode()
    else:
        S.unsupported("%s mode" % mode.replace("_", " ").title())


@op("object.editmode_toggle")
def editmode_toggle():
    mode_set("OBJECT" if active().mode == "EDIT" else "EDIT")


@op("object.select_all")
def select_all(action="TOGGLE"):
    objs = [o for o in ctx().scene.objects if not o._hide]
    if action == "TOGGLE":
        action = "DESELECT" if any(o._sel for o in objs) else "SELECT"
    for o in objs:
        o._sel = {"SELECT": True, "DESELECT": False}.get(action, not o._sel)


@op("object.select_by_type")
def select_by_type(extend=False, type="MESH"):
    for o in ctx().scene.objects:
        o._sel = o.type == type or (extend and o._sel)


@op("object.select_pattern")
def select_pattern(pattern="*", case_sensitive=False, extend=True):
    for o in ctx().scene.objects:
        hit = fnmatch.fnmatchcase(o.name if case_sensitive else o.name.lower(),
                                  pattern if case_sensitive else pattern.lower())
        o._sel = hit or (extend and o._sel)


@op("object.select_grouped")
def select_grouped(extend=False, type="CHILDREN_RECURSIVE"):
    a = active()
    if type not in ("CHILDREN_RECURSIVE", "CHILDREN"):
        S.unsupported("select_grouped type %s" % type)
    hit = a.children_recursive if type == "CHILDREN_RECURSIVE" else a.children
    for o in ctx().scene.objects:
        o._sel = o in hit or (extend and o._sel)


@op("object.delete")
def object_delete(use_global=False, confirm=True):
    for o in selected():
        bpy.data.objects.remove(o)


def _copy_data(o, linked):
    if not linked and o._data is not None and hasattr(o._data, "copy"):
        o._data = o._data.copy()


@op("object.duplicate")
def object_duplicate(linked=False, mode="TRANSLATION"):
    act, new = ctx()._active, {}
    for o in selected():
        n = o.copy()
        _copy_data(n, linked)
        for c in o.users_collection or (ctx().collection,):
            c.objects.link(n)
        new[id(o)] = n
        o._sel, n._sel = False, True
    for n in new.values():
        if n._parent is not None and id(n._parent) in new:
            n._parent = new[id(n._parent)]
    if act is not None and id(act) in new:
        ctx()._active = new[id(act)]


@op("object.duplicate_move")
def object_duplicate_move(OBJECT_OT_duplicate=None, TRANSFORM_OT_translate=None):
    object_duplicate(**{k: v for k, v in (OBJECT_OT_duplicate or {}).items() if k in ("linked", "mode")})
    t = TRANSFORM_OT_translate or {}
    translate(value=t.get("value", (0, 0, 0)))


@op("object.duplicate_move_linked")
def object_duplicate_move_linked(OBJECT_OT_duplicate=None, TRANSFORM_OT_translate=None):
    object_duplicate_move(dict(OBJECT_OT_duplicate or {}, linked=True), TRANSFORM_OT_translate)


def _polys(o, val):
    if o.type == "MESH":
        for p in o._data.polygons:
            p.use_smooth = val
    elif o.type in ("CURVE", "FONT"):
        for s in o._data.splines:
            s.use_smooth = val


@op("object.shade_smooth")
def shade_smooth(keep_sharp_edges=True, use_auto_smooth=False, auto_smooth_angle=math.radians(30)):
    for o in selected() or [active()]:
        _polys(o, True)
        if o.type == "MESH":
            o._data._angle = auto_smooth_angle if use_auto_smooth else None


@op("object.shade_flat")
def shade_flat(keep_sharp_edges=True):
    for o in selected() or [active()]:
        _polys(o, False)


@op("object.shade_auto_smooth")
def shade_auto_smooth(use_auto_smooth=True, angle=math.radians(30)):
    for o in selected() or [active()]:
        _polys(o, True)
        if o.type == "MESH":
            o._data._angle = angle


@op("object.shade_smooth_by_angle")
def shade_smooth_by_angle(angle=math.radians(30), keep_sharp_edges=True):
    shade_auto_smooth(True, angle)


@op("object.join")
def object_join():
    a = active(("MESH",))
    inv, mats = a._world().inverted_safe(), a._data.materials
    g = a._data._geo()
    if not len(mats):
        mats.append(None)
    others = [o for o in selected() if o is not a and o.type == "MESH"]
    parts = [(a._data, 0, None)]  # with weights or shape keys: mesh, its first vertex, and where it moves
    count = g.info()[0] if any(o._data._groups or o._data.shape_keys for o in (a, *others)) else None

    def moved(o):
        nonlocal count
        to = inv @ o._world()
        h = o._data._geo().transform(to)
        if count is not None:
            parts.append((o._data, count, to))
            count += h.info()[0]
        src, slot = list(o._data.materials) or [None], {}
        for i, m in enumerate(src):
            at = next((k for k, x in enumerate(mats) if x is m), None)
            if at is None:
                mats.append(m)
                at = len(mats) - 1
            slot[i] = at
        return h, list(slot.values())
    g.extend(map(moved, others))
    if count is None:
        a._data._set_geo(g)
    else:
        _join_weights(a._data, parts, g)
    if all(m is None for m in mats):
        del mats[:]
    for o in others:
        bpy.data.objects.remove(o)


def _join_weights(d, parts, g):
    """Take `g`, with the vertex groups and shape keys of all its parts matched by name."""
    groups, names = {}, []
    for me, first, _ in parts:
        for x in me._groups:
            groups.setdefault(x._name, {}).update((i + first, w) for i, w in x._w.items())
        names += [k._name for k in me.shape_keys.key_blocks if k._name not in names] if me.shape_keys else []
    shapes = []
    for name in names:
        pts = []
        for me, _, to in parts:
            keys = me.shape_keys and me.shape_keys.key_blocks
            own = keys and (keys.get(name) or keys[0])._co() or me._geo().peek(True).v
            pts += own if to is None else [(to @ Vector(p))._v for p in own]
        shapes.append((name, pts))
    old, d.shape_keys = d.shape_keys, None
    d._groups.clear()
    d._set_geo(g)
    for name, w in groups.items():
        d._groups.new(name)._w = w
    if not names:
        return
    d.shape_keys = bpy.ShapeKeys(d)
    for name, pts in shapes:
        d.shape_keys._add(name, pts)._value = 0.0
    if old:
        d.shape_keys._like(old)


def _users(d):
    return [o for o in bpy.data.objects if o._data is d]


@op("object.transform_apply")
def transform_apply(location=True, rotation=True, scale=True, properties=True, isolate_users=False):
    for o in selected():
        if o.type not in ("MESH", "CURVE", "FONT", "EMPTY"):
            continue
        d = o._data
        if d is not None and len(_users(d)) > 1:
            if not isolate_users:
                raise RuntimeError('Error: Cannot apply to a multi user: Object "%s", "%s", aborting' % (o.name, d.name))
            _copy_data(o, False)
            d = o._data
        basis = o.matrix_basis
        keep = Matrix.LocRotScale(None if location else o._loc, None if rotation else o._rot3(),
                                  None if scale else o._scl)
        bake = keep.inverted_safe() @ basis
        kids = [(c, c._world()) for c in o.children]
        if o.type == "MESH":
            d._bake(bake)
        elif o.type == "CURVE":
            k = bake.to_scale()
            for s in d.splines:
                for p in s.points:
                    p.co = [*(bake @ p.co.to_3d()), p.co[3]]
                for p in s.bezier_points:
                    p.co, p.handle_left, p.handle_right = bake @ p.co, bake @ p.handle_left, bake @ p.handle_right
            if scale:
                d.bevel_depth, d.extrude = d.bevel_depth * abs(k[0]), d.extrude * abs(k[2])
        elif o.type == "FONT":
            raise RuntimeError("Error: Font objects can only have their scale applied; convert to a mesh first")
        o.matrix_basis = keep
        for c, w in kids:
            c.matrix_parent_inverse = o._world().inverted_safe()
            c.matrix_world = w


@op("object.origin_set")
def origin_set(type="GEOMETRY_ORIGIN", center="MEDIAN"):
    for o in selected() or [active()]:
        if o.type != "MESH":
            continue
        g, mw = o._data._geo(), o._world()
        if not g.v:
            continue
        if type == "ORIGIN_CURSOR":
            c = mw.inverted_safe() @ ctx().scene.cursor.location
        elif type == "ORIGIN_CENTER_OF_VOLUME" and g.is_closed():
            c, vol = Vector(), 0.0
            for f in g.f:
                p = [Vector(g.v[i]) for i in f]
                for a, b in zip(p[1:], p[2:]):
                    v = p[0].dot(a.cross(b))
                    c += (p[0] + a + b) * v
                    vol += v
            c = c / (4 * vol) if vol else Vector()
        elif center == "BOUNDS":
            lo, hi = M._bounds(g)
            c = Vector([(a + b) / 2 for a, b in zip(lo, hi)])
        elif type == "ORIGIN_CENTER_OF_MASS":
            c, tot = Vector(), 0.0
            for f in g.f:
                p = [Vector(g.v[i]) for i in f]
                for a, b in zip(p[1:], p[2:]):
                    w = (a - p[0]).cross(b - p[0]).length
                    c += (p[0] + a + b) * (w / 3)
                    tot += w
            c = c / tot if tot else Vector()
        else:
            c = Vector([sum(p[k] for p in g.v) / len(g.v) for k in range(3)])
        o._data._bake(Matrix.Translation(-c))
        if type != "GEOMETRY_ORIGIN":
            m = mw @ Matrix.Translation(c)
            o.matrix_world = m


@op("object.modifier_add")
def modifier_add(type="SUBSURF", use_selected_objects=False):
    active().modifiers.new("", type)


def _modifier(name):
    o = active()
    m = o.modifiers.get(name)
    if m is None:
        raise RuntimeError('Error: Modifier "%s" not in object "%s"' % (name, o.name))
    return o, m


@op("object.modifier_apply")
def modifier_apply(modifier="", apply_as="DATA", report=False, merge_customdata=True, single_user=False,
                   all_keyframes=False, use_selected_objects=False):
    o, m = _modifier(modifier)
    if o.type != "MESH":
        raise RuntimeError("Error: Modifiers can only be applied to a mesh; use object.convert first")
    if o.mode == "EDIT":
        raise RuntimeError("Error: Modifiers cannot be applied in edit mode")
    if o._data.shape_keys:
        raise RuntimeError("Error: Modifier cannot be applied to a mesh with shape keys")
    if len(_users(o._data)) > 1:
        if not single_user:
            raise RuntimeError("Error: Modifiers cannot be applied to multi-user data")
        _copy_data(o, False)
    o._data._set_geo(bpy._run_modifier(o._data._geo(), m, o))
    o.modifiers.remove(m)


@op("object.modifier_remove")
def modifier_remove(modifier="", report=False, use_selected_objects=False):
    o, m = _modifier(modifier)
    o.modifiers.remove(m)


@op("object.modifier_move_to_index")
def modifier_move_to_index(modifier="", index=0, use_selected_objects=False):
    o, m = _modifier(modifier)
    o.modifiers.remove(m)
    o.modifiers.insert(index, m)


@op("object.modifier_move_up")
def modifier_move_up(modifier=""):
    o, m = _modifier(modifier)
    modifier_move_to_index(modifier, max(0, o.modifiers.find(modifier) - 1))


@op("object.modifier_move_down")
def modifier_move_down(modifier=""):
    o, m = _modifier(modifier)
    modifier_move_to_index(modifier, o.modifiers.find(modifier) + 1)


@op("object.convert")
def object_convert(target="MESH", keep_original=False, merge_customdata=True, faces=True, offset=0.01, thickness=0,
                   seams=False):
    if target != "MESH":
        S.unsupported("Converting to %s" % target)
    for o in selected() or [active()]:
        if o.type not in ("MESH", "CURVE", "FONT"):
            continue
        n = o
        if keep_original:
            n = o.copy()
            ctx().collection.objects.link(n)
        me = bpy._mesh_from(o)
        n._data = bpy.data.meshes._add(me)
        del n.modifiers[:]


@op("object.parent_set")
def parent_set(type="OBJECT", xmirror=False, keep_transform=False):
    a = active()
    if type not in ("OBJECT", "VERTEX", "VERTEX_TRI"):
        S.warn("parent type %s treated as OBJECT" % type)
    for o in selected():
        if o is not a:
            w = o._world()
            o.parent = a
            o.matrix_parent_inverse = a._world().inverted_safe()
            o.matrix_world = w


@op("object.parent_no_inverse_set")
def parent_no_inverse_set(keep_transform=False):
    a = active()
    for o in selected():
        if o is not a:
            w = o._world()
            o.parent = a
            if keep_transform:
                o.matrix_world = w


@op("object.parent_clear")
def parent_clear(type="CLEAR"):
    for o in selected():
        w = o._world()
        o.parent = None
        if type == "CLEAR_KEEP_TRANSFORM":
            o.matrix_world = w


def _clear(attr, val):
    def fn(clear_delta=False):
        for o in selected():
            setattr(o, attr, val)
    return fn


_table["object.location_clear"] = _clear("location", (0, 0, 0))
_table["object.rotation_clear"] = _clear("rotation_euler", (0, 0, 0))
_table["object.scale_clear"] = _clear("scale", (1, 1, 1))


@op("object.make_single_user")
def make_single_user(type="SELECTED_OBJECTS", object=False, obdata=False, material=False, animation=False,
                     obdata_animation=False):
    for o in selected() if type.startswith("SELECTED") else list(ctx().scene.objects):
        if obdata and o._data is not None and len(_users(o._data)) > 1:
            _copy_data(o, False)


@op("object.make_links_data")
def make_links_data(type="OBDATA"):
    a = active()
    for o in selected():
        if o is a:
            continue
        if type == "OBDATA":
            o._data = a._data
        elif type == "MATERIAL":
            o._data.materials[:] = list(a._data.materials)
        elif type == "MODIFIERS":
            o.modifiers[:] = a.copy().modifiers
            bpy.data.objects.remove(bpy.data.objects[-1])
        else:
            S.unsupported("make_links_data type %s" % type)


@op("object.material_slot_add")
def material_slot_add():
    active()._data.materials.append(None)


@op("object.material_slot_remove")
def material_slot_remove():
    o = active()
    if len(o._data.materials):
        o._data.materials.pop(min(o.active_material_index, len(o._data.materials) - 1))


@op("object.material_slot_assign")
def material_slot_assign():
    for o, bm in edits():
        for f in sel(bm.faces):
            f.material_index = o.active_material_index


@op("object.hide_view_set")
def hide_view_set(unselected=False):
    for o in ctx().scene.objects:
        if o._sel != unselected:
            o._hide = True


@op("object.hide_view_clear")
def hide_view_clear(select=True):
    for o in ctx().scene.objects:
        if o._hide:
            o._hide, o._sel = False, select


@op("object.voxel_remesh")
def voxel_remesh():
    o = active(("MESH",))
    size = o._data.__dict__.get("remesh_voxel_size", 0.1)
    o._data._set_geo(Geo.from_wire(S.call("remesh", mesh=o._data._geo().wire(), voxel=size)))


bpy.Mesh.remesh_voxel_size = property(lambda s: s.__dict__.get("remesh_voxel_size", 0.1),
                                      lambda s, v: s.__dict__.update(remesh_voxel_size=float(v)))


@op("object.move_to_collection")
def move_to_collection(collection_index=0, is_new=False, new_collection_name=""):
    cols = [ctx().scene.collection, *ctx().scene.collection.children_recursive]
    if is_new:
        c = bpy.data.collections.new(new_collection_name or "Collection")
        cols[collection_index].children.link(c)
    else:
        c = cols[collection_index]
    for o in selected():
        for u in o.users_collection:
            u.objects.unlink(o)
        c.objects.link(o)


@op("collection.create")
def collection_create(name="Collection"):
    c = bpy.data.collections.new(name)
    for o in selected():
        c.objects.link(o)


# ---------------------------------------------------------------- transform operators

def _axes(orient_matrix, orient_type, objs):
    if orient_matrix is not None:
        return Matrix(orient_matrix).to_3x3().transposed()
    if orient_type == "LOCAL" and objs:
        return objs[0].matrix_world.normalized().to_3x3()
    if orient_type == "NORMAL":
        n = Vector()
        for o, bm in edits():
            r = o._world().inverted_safe().to_3x3().transposed()
            for f in sel(bm.faces) or [f for v in sel(bm.verts) for f in v.link_faces]:
                n += r @ (f.normal * f.calc_area())
        return n.to_track_quat("Z", "Y").to_matrix() if n.length > 1e-12 else Matrix.Identity(3)
    return Matrix.Identity(3)


def _pivot(center, points):
    if center is not None:
        return Vector(center)
    p = ctx().scene.tool_settings.__dict__.get("transform_pivot_point", "MEDIAN_POINT")
    if p == "CURSOR":
        return Vector(ctx().scene.cursor.location)
    if p == "BOUNDING_BOX_CENTER":
        cs = list(zip(*points))
        return Vector([(min(c) + max(c)) / 2 for c in cs])
    return Vector([sum(p[k] for p in points) / len(points) for k in range(3)])


def _transform(make, center=None, orient_matrix=None, orient_type="GLOBAL"):
    """`make(axes)` returns a world-space 3x3; applied about the pivot to the selection."""
    if ctx().edit_object is not None:
        pairs = [(o, bm, sel(bm.verts)) for o, bm in edits()]
        pts = [o._world() @ v._co for o, _, vs in pairs for v in vs]
        if not pts:
            return set(CAN)
        t = _about(_pivot(center, pts), make(_axes(orient_matrix, orient_type, [p[0] for p in pairs])))
        for o, _, vs in pairs:
            m = o._world().inverted_safe() @ t @ o._world()
            B._move(vs, lambda p: m @ p)
        return set(FIN)
    chosen = selected()
    objs = [o for o in chosen if o._parent not in chosen]
    if not objs:
        return set(CAN)
    r = make(_axes(orient_matrix, orient_type, objs))
    own = ctx().scene.tool_settings.__dict__.get("transform_pivot_point") == "INDIVIDUAL_ORIGINS" and center is None
    p = _pivot(center, [o._world().translation for o in objs])
    for o in objs:
        mw = o._world()
        o.matrix_world = _about(mw.translation if own else p, r) @ mw
    return set(FIN)


def _about(p, r):
    return Matrix.Translation(p) @ r.to_4x4() @ Matrix.Translation(-p)


@op("transform.translate")
def translate(value=(0, 0, 0), orient_type="GLOBAL", orient_matrix=None, constraint_axis=(False,) * 3, **k):
    v = Vector(value)
    if any(constraint_axis):
        v = Vector([c if u else 0.0 for c, u in zip(v, constraint_axis)])
    if ctx().edit_object is not None:
        w = _axes(orient_matrix, orient_type, [ctx().edit_object]) @ v
        for o, bm in edits():
            d = o._world().inverted_safe().to_3x3() @ w
            B._move(sel(bm.verts), lambda p: p + d)
        return set(FIN)
    chosen = selected()
    w = _axes(orient_matrix, orient_type, chosen) @ v
    for o in chosen:
        if o._parent not in chosen:
            o.matrix_world = Matrix.Translation(w) @ o._world()


@op("transform.rotate")
def rotate(value=0.0, orient_axis="Z", orient_type="GLOBAL", orient_matrix=None, center_override=None,
           constraint_axis=(False,) * 3, **k):
    if isinstance(value, (tuple, list)):
        value = value[0]
    if any(constraint_axis):
        orient_axis = "XYZ"[list(constraint_axis).index(True)]
    i = "XYZ".index(orient_axis)
    return _transform(lambda ax: Matrix.Rotation(value, 3, ax.col[i]), center_override, orient_matrix, orient_type)


@op("transform.resize")
def resize(value=(1, 1, 1), orient_type="GLOBAL", orient_matrix=None, center_override=None,
           constraint_axis=(False,) * 3, **k):
    v = [value] * 3 if isinstance(value, (int, float)) else list(value)
    if any(constraint_axis):
        v = [c if u else 1.0 for c, u in zip(v, constraint_axis)]
    if ctx().edit_object is None:  # objects scale along their own axes, so nothing shears
        objs = selected()
        if not objs:
            return set(CAN)
        p = _pivot(center_override, [o._world().translation for o in objs])
        for o in objs:
            if o._parent in objs:
                continue
            m = o._rot3()
            o._scl[:] = [s * math.sqrt(sum((m[a][i] * v[a]) ** 2 for a in range(3))) * (-1 if min(v) < 0 and v[i] < 0 else 1)
                         for i, s in enumerate(o._scl)]
            t = o._world().translation
            w = o._world()
            w.translation = p + (t - p) * Vector(v)
            o.matrix_world = w
        return set(FIN)
    return _transform(lambda ax: ax @ Matrix.Diagonal(v) @ ax.transposed(), center_override, orient_matrix, orient_type)


@op("transform.shrink_fatten")
def shrink_fatten(value=0.0, use_even_offset=False, **k):
    for o, bm in edits():
        ns = [(v, v.normal * (v.calc_shell_factor() if use_even_offset else 1.0)) for v in sel(bm.verts)]
        for v, n in ns:
            v.co = v._co + n * value


@op("transform.edge_crease")
def edge_crease(value=0.0, **k):
    for o, bm in edits():
        ls = bm.edges.layers.float
        layer = ls.get("crease_edge") or ls.new("crease_edge")
        for e in sel(bm.edges):
            e[layer] = min(1.0, max(0.0, e[layer] + value))


@op("transform.edge_bevelweight")
def edge_bevelweight(value=0.0, **k):
    for o, bm in edits():
        ls = bm.edges.layers.float
        layer = ls.get("bevel_weight_edge") or ls.new("bevel_weight_edge")
        for e in sel(bm.edges):
            e[layer] = min(1.0, max(0.0, e[layer] + value))


@op("transform.tosphere")
def tosphere(value=0.0, **k):
    for o, bm in edits():
        vs = sel(bm.verts)
        if vs:
            c = B._mean(vs)
            r = sum((v._co - c).length for v in vs) / len(vs)
            B._move(vs, lambda p: p.lerp(c + (p - c).normalized() * r, value))


@op("transform.mirror")
def transform_mirror(constraint_axis=(False,) * 3, orient_type="GLOBAL", orient_matrix=None, center_override=None, **k):
    return _transform(lambda ax: ax @ Matrix.Diagonal([-1.0 if c else 1.0 for c in constraint_axis]) @ ax.transposed(),
                      center_override, orient_matrix, orient_type)


# ---------------------------------------------------------------- edit-mode operators

@op("mesh.select_mode")
def select_mode(use_extend=False, use_expand=False, type="VERT", action="TOGGLE"):
    edits()
    ctx().tool_settings.mesh_select_mode = [type == t for t in ("VERT", "EDGE", "FACE")]


@op("mesh.select_all")
def mesh_select_all(action="TOGGLE"):
    for o, bm in edits():
        if action == "TOGGLE":
            on = not any(v.select for v in bm.verts)
        elif action == "INVERT":
            key = {"VERT": bm.verts, "EDGE": bm.edges}.get(ctx()._selmode, bm.faces)
            select_only(bm, [x for x in key if not x.select])
            continue
        else:
            on = action == "SELECT"
        for s in (bm.verts, bm.edges, bm.faces):
            for x in s:
                x._s = on


@op("mesh.select_more")
def select_more(use_face_step=True):
    for o, bm in edits():
        vs = set(sel(bm.verts))
        select_only(bm, [f for f in bm.faces if any(v in vs for v in f._verts)])


@op("mesh.select_less")
def select_less(use_face_step=True):
    for o, bm in edits():
        keep = [v for v in sel(bm.verts) if all(f.select for f in v.link_faces)]
        fs = [f for f in sel(bm.faces) if all(v in keep for v in f._verts)]
        select_only(bm, keep + fs)


@op("mesh.select_linked")
def select_linked(delimit=None):
    for o, bm in edits():
        seen, stack = set(), sel(bm.verts)
        while stack:
            v = stack.pop()
            if v not in seen:
                seen.add(v)
                stack += [e.other_vert(v) for e in v._edges]
        select_only(bm, [*seen, *(f for f in bm.faces if f._verts[0] in seen)])


@op("mesh.select_non_manifold")
def select_non_manifold(extend=True, use_wire=True, use_boundary=True, use_multi_face=True, use_non_contiguous=True,
                        use_verts=True):
    for o, bm in edits():
        hit = [e for e in bm.edges if (use_wire and not e._faces) or (use_boundary and len(e._faces) == 1)
               or (use_multi_face and len(e._faces) > 2)]
        select_only(bm, hit + (sel(bm.edges) if extend else []))


@op("mesh.select_face_by_sides")
def select_face_by_sides(number=4, type="EQUAL", extend=True):
    t = {"LESS": lambda n: n < number, "EQUAL": lambda n: n == number, "GREATER": lambda n: n > number,
         "NOTEQUAL": lambda n: n != number}[type]
    for o, bm in edits():
        select_only(bm, [f for f in bm.faces if t(len(f._verts)) or (extend and f.select)])


@op("mesh.edges_select_sharp")
def edges_select_sharp(sharpness=math.radians(30)):
    for o, bm in edits():
        select_only(bm, sel(bm.edges) + [e for e in bm.edges if len(e._faces) == 2 and e.calc_face_angle(0) > sharpness])


@op("mesh.region_to_loop")
def region_to_loop():
    for o, bm in edits():
        select_only(bm, [B._find_edge(a, b) for a, b, _ in B._region_boundary(sel(bm.faces))])


@op("mesh.loop_multi_select")
def loop_multi_select(ring=False):
    for o, bm in edits():
        out = []
        for e in sel(bm.edges):
            for v in e.verts:
                cur, at = e, v
                for _ in range(len(bm.edges)):
                    if cur in out and cur is not e:
                        break
                    out.append(cur)
                    if len(at._edges) != 4:
                        break
                    near = {id(f) for f in cur._faces}
                    nxt = [x for x in at._edges if x is not cur and not any(id(f) in near for f in x._faces)]
                    if len(nxt) != 1:
                        break
                    cur, at = nxt[0], nxt[0].other_vert(at)
        select_only(bm, out)


@op("mesh.hide")
def mesh_hide(unselected=False):
    S.warn("hiding mesh elements has no effect")


_table["mesh.reveal"] = lambda select=True: None


@op("mesh.delete")
def mesh_delete(type="VERT"):
    for o, bm in edits():
        pick = {"VERT": sel(bm.verts), "EDGE": sel(bm.edges)}.get(type, sel(bm.faces))
        if type == "EDGE_FACE":
            pick = sel(bm.edges) + sel(bm.faces)
        B.delete(bm, pick, type)


@op("mesh.delete_loose")
def delete_loose(use_verts=True, use_edges=True, use_faces=False):
    for o, bm in edits():
        if use_edges:
            for e in list(bm.edges):
                if not e._faces:
                    bm.edges.remove(e)
        if use_verts:
            for v in list(bm.verts):
                if not v._edges:
                    bm.verts.remove(v)


def _extrude(individual=False):
    for o, bm in edits():
        if individual:
            new = [f for s in sel(bm.faces) for f in B.extrude_region(bm, [s])[1]]
        else:
            nv, nf, _, ne = B.extrude_region(bm, geom(bm))
            new = nv + ne + nf
        select_only(bm, new)


@op("mesh.extrude_region")
def extrude_region(use_normal_flip=False, use_dissolve_ortho_edges=False, mirror=False):
    _extrude()


def _then_translate(t):
    t = dict(t or {})
    translate(**{k: v for k, v in t.items() if k in ("value", "orient_type", "orient_matrix", "constraint_axis")})


@op("mesh.extrude_region_move")
def extrude_region_move(MESH_OT_extrude_region=None, TRANSFORM_OT_translate=None):
    _extrude()
    _then_translate(TRANSFORM_OT_translate)


_table["mesh.extrude_context_move"] = lambda MESH_OT_extrude_context=None, TRANSFORM_OT_translate=None: \
    extrude_region_move(None, TRANSFORM_OT_translate)
_table["mesh.extrude_edges_move"] = lambda MESH_OT_extrude_edges_indiv=None, TRANSFORM_OT_translate=None: \
    extrude_region_move(None, TRANSFORM_OT_translate)
_table["mesh.extrude_vertices_move"] = lambda MESH_OT_extrude_verts_indiv=None, TRANSFORM_OT_translate=None: \
    extrude_region_move(None, TRANSFORM_OT_translate)


@op("mesh.extrude_region_shrink_fatten")
def extrude_region_shrink_fatten(MESH_OT_extrude_region=None, TRANSFORM_OT_shrink_fatten=None):
    _extrude()
    shrink_fatten(**(TRANSFORM_OT_shrink_fatten or {}))


@op("mesh.extrude_faces_move")
def extrude_faces_move(MESH_OT_extrude_faces_indiv=None, TRANSFORM_OT_shrink_fatten=None):
    _extrude(True)
    shrink_fatten(**(TRANSFORM_OT_shrink_fatten or {}))


@op("mesh.inset")
def mesh_inset(use_boundary=True, use_even_offset=True, use_relative_offset=False, use_edge_rail=False, thickness=0.0,
               depth=0.0, use_outset=False, use_select_inset=False, use_individual=False, use_interpolate=True,
               release_confirm=False):
    for o, bm in edits():
        fs = sel(bm.faces)
        ring = B.inset(bm, fs, thickness, depth, use_individual, use_even_offset, use_boundary, use_outset)
        select_only(bm, ring if use_select_inset else fs)


@op("mesh.bevel")
def mesh_bevel(offset_type="OFFSET", offset=0.0, profile_type="SUPERELLIPSE", offset_pct=0.0, segments=1, profile=0.5,
               affect="EDGES", clamp_overlap=False, loop_slide=True, mark_seam=False, mark_sharp=False, material=-1,
               harden_normals=False, face_strength_mode="NONE", miter_outer="SHARP", miter_inner="SHARP", spread=0.1,
               vmesh_method="ADJ", release_confirm=False):
    for o, bm in edits():
        pick = sel(bm.verts) if affect == "VERTICES" else sel(bm.edges)
        width = offset_pct if offset_type == "PERCENT" else offset
        if pick:
            vs, es, fs = B.bevel(bm, pick, width, segments, profile, offset_type, affect, clamp_overlap)
            select_only(bm, vs + fs)


@op("mesh.subdivide")
def mesh_subdivide(number_cuts=1, smoothness=0.0, ngon=True, quadcorner="STRAIGHT_CUT", fractal=0.0,
                   fractal_along_normal=0.0, seed=0):
    if smoothness or fractal:
        S.warn("mesh.subdivide: smoothness and fractal are ignored")
    for o, bm in edits():
        B.subdivide(bm, sel(bm.edges), number_cuts)
        flush(bm)


@op("mesh.unsubdivide")
def unsubdivide(iterations=2):
    S.unsupported("mesh.unsubdivide")


@op("mesh.remove_doubles")
def mesh_remove_doubles(threshold=0.0001, use_unselected=False, use_sharp_edge_from_normals=False,
                        use_centroid=True):
    for o, bm in edits():
        B.remove_doubles(bm, bm.verts if use_unselected else sel(bm.verts), threshold)


@op("mesh.merge")
def mesh_merge(type="CENTER", uvs=False):
    for o, bm in edits():
        vs = sel(bm.verts)
        if len(vs) < 2:
            continue
        if type == "COLLAPSE":
            groups = [[v for v in c] for c, _ in B.edge_chains(sel(bm.edges))]
        else:
            groups = [vs]
        for g in groups:
            if type == "CURSOR":
                c = o._world().inverted_safe() @ ctx().scene.cursor.location
            else:
                c = g[0]._co.copy() if type == "FIRST" else g[-1]._co.copy() if type == "LAST" else B._mean(g)
            g[0].co = c
            B.merge_verts(bm, {v: g[0] for v in g[1:]})


@op("mesh.normals_make_consistent")
def normals_make_consistent(inside=False):
    for o, bm in edits():
        B.recalc_normals(bm, sel(bm.faces))
        if inside:
            for f in sel(bm.faces):
                f.normal_flip()


@op("mesh.flip_normals")
def flip_normals(only_clnors=False):
    for o, bm in edits():
        for f in sel(bm.faces):
            f.normal_flip()


@op("mesh.fill")
def mesh_fill(use_beauty=True):
    for o, bm in edits():
        B.triangulate(bm, B.fill_loops(bm, sel(bm.edges), -1))


@op("mesh.edge_face_add")
def edge_face_add():
    for o, bm in edits():
        fs, es = B.contextual_create(bm, geom(bm))
        for f in fs + es:
            f.select_set(True)


@op("mesh.fill_holes")
def mesh_fill_holes(sides=4):
    for o, bm in edits():
        B.fill_holes(bm, sel(bm.edges), sides)


@op("mesh.bridge_edge_loops")
def bridge_edge_loops(type="SINGLE", use_merge=False, merge_factor=0.5, twist_offset=0, number_cuts=0,
                      interpolation="PATH", smoothness=1.0, profile_shape_factor=0.0, profile_shape="SMOOTH"):
    for o, bm in edits():
        B.bridge(bm, sel(bm.edges), number_cuts)


@op("mesh.quads_convert_to_tris")
def quads_convert_to_tris(quad_method="BEAUTY", ngon_method="BEAUTY"):
    for o, bm in edits():
        for f in B.triangulate(bm, sel(bm.faces)):
            f.select_set(True)


@op("mesh.tris_convert_to_quads")
def tris_convert_to_quads(face_threshold=math.radians(40), shape_threshold=math.radians(40), **k):
    for o, bm in edits():
        for f in B.tris_to_quads(bm, sel(bm.faces), face_threshold):
            f.select_set(True)


@op("mesh.dissolve_verts")
def dissolve_verts(use_face_split=False, use_boundary_tear=False):
    for o, bm in edits():
        B.dissolve_verts(bm, sel(bm.verts))


@op("mesh.dissolve_edges")
def dissolve_edges(use_verts=True, angle_threshold=math.pi, use_face_split=False):
    for o, bm in edits():
        B.dissolve_edges(bm, sel(bm.edges), use_verts)


@op("mesh.dissolve_faces")
def dissolve_faces(use_verts=False):
    for o, bm in edits():
        left = dict.fromkeys(sel(bm.faces))
        while left:
            group, stack = [], [next(iter(left))]
            del left[stack[0]]
            while stack:
                f = stack.pop()
                group.append(f)
                for n in [n for e in f.edges for n in e._faces if n in left]:
                    if n in left:
                        del left[n]
                        stack.append(n)
            if len(group) > 1:
                r = B.join_faces(bm, group)
                if r:
                    r.select_set(True)


@op("mesh.dissolve_degenerate")
def mesh_dissolve_degenerate(threshold=0.0001):
    for o, bm in edits():
        B.dissolve_degenerate(bm, sel(bm.edges), threshold)
        flush(bm)


@op("mesh.dissolve_limited")
def dissolve_limited(angle_limit=math.radians(5), use_dissolve_boundaries=False, delimit=None):
    for o, bm in edits():
        B.dissolve_limit(bm, angle_limit, sel(bm.verts), sel(bm.edges))


@op("mesh.solidify")
def mesh_solidify(thickness=0.01):
    for o, bm in edits():
        if not all(f.select for f in bm.faces):
            S.unsupported("mesh.solidify on part of a mesh")
        vs, fs = bm._reload(B.solidify_geo(bm._geo(), thickness, -1.0))
        select_only(bm, fs)


@op("mesh.spin")
def mesh_spin(steps=12, dupli=False, angle=math.pi / 2, use_auto_merge=True, use_normal_flip=False, center=(0, 0, 0),
              axis=(0, 0, 1)):
    for o, bm in edits():
        inv = o._world().inverted_safe()
        last = B.spin(bm, geom(bm), inv @ Vector(center), inv.to_3x3() @ Vector(axis), (0, 0, 0), -angle, steps,
                      use_auto_merge, dupli)
        select_only(bm, last)


@op("mesh.symmetrize")
def mesh_symmetrize(direction="NEGATIVE_X", threshold=0.0001):
    for o, bm in edits():
        B.symmetrize(bm, None, direction, threshold)


@op("mesh.convex_hull")
def mesh_convex_hull(delete_unused=True, use_existing_faces=True, make_holes=False, join_triangles=True, **k):
    for o, bm in edits():
        vs = sel(bm.verts)
        tris = B.convex_hull([v._co._v for v in vs])
        used = {i for t in tris for i in t}
        chosen = set(vs)
        for f in [f for f in bm.faces if all(v in chosen for v in f._verts)]:
            bm.faces.remove(f)
        for e in [e for e in bm.edges if not e._faces]:
            bm.edges.remove(e)
        fs = [bm.faces._make([vs[i] for i in t]) for t in tris]
        for i, v in enumerate(vs):
            if i not in used and not v._edges:
                bm.verts.remove(v)
        if join_triangles:
            B.tris_to_quads(bm, fs, math.radians(40))
        select_only(bm, [v for v in vs if v._bm])


@op("mesh.duplicate")
def mesh_duplicate(mode=1):
    for o, bm in edits():
        vmap, ne, nf = B.duplicate(bm, geom(bm))
        select_only(bm, [*vmap.values(), *ne, *nf])


@op("mesh.duplicate_move")
def mesh_duplicate_move(MESH_OT_duplicate=None, TRANSFORM_OT_translate=None):
    mesh_duplicate()
    _then_translate(TRANSFORM_OT_translate)


@op("mesh.split")
def mesh_split():
    for o, bm in edits():
        new = B.ops.split(bm, geom=geom(bm))["geom"]
        select_only(bm, new)


@op("mesh.edge_split")
def mesh_edge_split(type="EDGE"):
    for o, bm in edits():
        B.split_edges(bm, set(sel(bm.edges)))


def _islands(bm):
    seen, out = set(), []
    for v0 in bm.verts:
        if v0 in seen:
            continue
        seen.add(v0)
        comp, stack = [], [v0]
        while stack:
            v = stack.pop()
            comp.append(v)
            for e in v._edges:
                w = e.other_vert(v)
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        out.append(comp)
    return out


def _split_off(o, bm, verts, faces, edges):
    vs, fs = {v: i for i, v in enumerate(verts)}, list(faces)
    g = Geo([v._co._v for v in vs], [[vs[v] for v in f._verts] for f in fs], [f.material_index for f in fs],
            [f.smooth for f in fs], loose=[tuple(sorted(vs[v] for v in e.verts)) for e in edges])
    n = o.copy()
    n._data = bpy.data.meshes.new(o._data.name)
    n._data._set_geo(g)
    n._data._mats = type(o._data._mats)(o._data.materials)
    n._data._angle = o._data._angle
    for c in o.users_collection:
        c.objects.link(n)
    n._sel = True
    return n


@op("mesh.separate")
def mesh_separate(type="SELECTED"):
    was_edit = ctx().edit_object is not None
    if not was_edit:
        mode_set("EDIT")
    for o, bm in edits():
        if type == "LOOSE":
            for comp in _islands(bm)[1:]:
                cs = set(comp)
                _split_off(o, bm, comp, [f for f in bm.faces if f._verts[0] in cs],
                           [e for e in bm.edges if not e._faces and e.verts[0] in cs])
                B.delete(bm, comp, "VERTS")
        elif type == "MATERIAL":
            for mi in sorted({f.material_index for f in bm.faces})[1:]:
                fs = [f for f in bm.faces if f.material_index == mi]
                n = _split_off(o, bm, B._all_verts(fs), fs, [])
                n._data._mats[:] = [o._data.materials[mi]] if mi < len(o._data.materials) else []
                for p in n._data.polygons:
                    p.material_index = 0
                B.delete(bm, fs, "FACES")
        else:
            fs = sel(bm.faces)
            _split_off(o, bm, B._all_verts(fs), fs, [])
            B.delete(bm, fs, "FACES")
    if not was_edit:
        mode_set("OBJECT")


@op("mesh.faces_shade_smooth")
def faces_shade_smooth():
    for o, bm in edits():
        for f in sel(bm.faces):
            f.smooth = True


@op("mesh.faces_shade_flat")
def faces_shade_flat():
    for o, bm in edits():
        for f in sel(bm.faces):
            f.smooth = False


@op("mesh.mark_sharp")
def mark_sharp(clear=False, use_verts=False):
    for o, bm in edits():
        for e in sel(bm.edges):
            e.smooth = clear


@op("mesh.mark_seam")
def mark_seam(clear=False):
    for o, bm in edits():
        for e in sel(bm.edges):
            e.seam = not clear


@op("mesh.vertices_smooth")
def vertices_smooth(factor=0.0, repeat=1, xaxis=True, yaxis=True, zaxis=True, wait_for_input=True):
    for o, bm in edits():
        for _ in range(repeat):
            B.smooth_verts(sel(bm.verts), factor, (xaxis, yaxis, zaxis))


@op("mesh.poke")
def mesh_poke(offset=0.0, use_relative_offset=False, center_mode="MEDIAN_WEIGHTED"):
    for o, bm in edits():
        for f in B.poke(bm, sel(bm.faces), offset):
            f.select_set(True)


@op("mesh.bisect")
def mesh_bisect(plane_co=(0, 0, 0), plane_no=(0, 0, 0), use_fill=False, clear_inner=False, clear_outer=False,
                threshold=0.0001, **k):
    for o, bm in edits():
        inv = o._world().inverted_safe()
        no = o._world().to_3x3().transposed() @ Vector(plane_no)
        es = B.bisect_plane(bm, geom(bm), inv @ Vector(plane_co), no, threshold, clear_outer, clear_inner)
        new = B.fill_loops(bm, es) if use_fill and (clear_inner or clear_outer) else []
        select_only(bm, es + new)


@op("mesh.loopcut_slide")
def loopcut_slide(**k):
    S.unsupported("Loop cut from a script", "use bmesh.ops.subdivide_edges or bmesh.ops.bisect_plane")


# ---------------------------------------------------------------- UVs

def _mark_unwrap(**k):
    for o in selected() or [active()]:
        if o.type == "MESH":
            o._data._unwrap = True


for _n in ("smart_project", "unwrap", "cube_project", "lightmap_pack", "cylinder_project", "sphere_project"):
    _table["uv." + _n] = _mark_unwrap


@op("mesh.uv_texture_add")
def uv_texture_add():
    active()._data._unwrap = True


# ---------------------------------------------------------------- files and rendering

def _to_export(only_selected):
    objs = list(bpy._exportable())
    if only_selected:
        objs = [o for o in objs if o._sel]
    bpy_payload = bpy._payload(objs)
    if not bpy_payload:
        raise RuntimeError("Error: nothing to export")
    return bpy_payload


def _abspath(p):
    p = bpy.path.abspath(os.fspath(p))
    return os.path.abspath(p)


def _export(filepath, ext, only_selected, yup=None):
    if not filepath:
        raise RuntimeError("Error: export needs a filepath")
    p = _abspath(filepath)
    if not os.path.splitext(p)[1]:
        p += ext
    S.call("export", path=p, objects=_to_export(only_selected), yup=yup)
    print("exported " + p)


def _z_up(axis):
    return axis in ("Z", "-Z")


@op("export_scene.gltf")
def export_gltf(filepath="", export_format="", use_selection=False, export_yup=True, **k):
    ext = ".gltf" if export_format in ("GLTF_SEPARATE", "GLTF_EMBEDDED") else ".glb"
    if ext == ".gltf" and filepath.lower().endswith(".glb"):
        filepath = filepath[:-4] + ext
    _export(filepath, ext, use_selection)


@op("wm.obj_export")
def obj_export(filepath="", export_selected_objects=False, up_axis="Y", **k):
    _export(filepath, ".obj", export_selected_objects, not _z_up(up_axis))


@op("export_scene.obj")
def export_obj(filepath="", use_selection=False, axis_up="Y", **k):
    _export(filepath, ".obj", use_selection, not _z_up(axis_up))


@op("wm.stl_export")
def stl_export(filepath="", export_selected_objects=False, up_axis="Z", **k):
    _export(filepath, ".stl", export_selected_objects, not _z_up(up_axis))


@op("export_mesh.stl")
def export_stl(filepath="", use_selection=False, axis_up="Z", **k):
    _export(filepath, ".stl", use_selection, not _z_up(axis_up))


@op("wm.ply_export")
def ply_export(filepath="", export_selected_objects=False, up_axis="Z", **k):
    _export(filepath, ".ply", export_selected_objects, not _z_up(up_axis))


@op("wm.usd_export")
def usd_export(filepath="", selected_objects_only=False, **k):
    _export(filepath, ".usda", selected_objects_only)


@op("export_scene.fbx")
def export_fbx(filepath="", use_selection=False, **k):
    _export(filepath, ".fbx", use_selection)


def _import(filepath, yup=None):
    r = S.call("import", path=_abspath(filepath), yup=yup)
    for w in r["warnings"]:
        S.warn(w)
    for o in ctx().scene.objects:
        o._sel = False
    for part in r["parts"]:
        me = bpy.data.meshes.new(part["name"])
        bpy._fill_from_part(me, part)
        o = bpy.data.objects.new(part["name"], me)
        ctx().collection.objects.link(o)
        o._sel = True
        ctx()._active = o


_table["import_scene.gltf"] = lambda filepath="", **k: _import(filepath)
_table["import_scene.fbx"] = lambda filepath="", **k: _import(filepath)
_table["wm.obj_import"] = lambda filepath="", up_axis="Y", **k: _import(filepath, not _z_up(up_axis))
_table["import_scene.obj"] = lambda filepath="", axis_up="Y", **k: _import(filepath, not _z_up(axis_up))
_table["wm.stl_import"] = lambda filepath="", up_axis="Z", **k: _import(filepath, not _z_up(up_axis))
_table["import_mesh.stl"] = lambda filepath="", axis_up="Z", **k: _import(filepath, not _z_up(axis_up))
_table["wm.ply_import"] = lambda filepath="", up_axis="Z", **k: _import(filepath, not _z_up(up_axis))
_table["wm.usd_import"] = lambda filepath="", **k: _import(filepath)


@op("wm.save_as_mainfile")
def save_as_mainfile(filepath="", **k):
    """Only Blender can write .blend; the script goes on without it."""
    p = filepath or bpy.data.filepath
    if not p:
        return
    try:
        _export(p, ".blend", False)
        bpy.data.filepath = p
    except RuntimeError as e:
        S.warn(".blend NOT saved (export .glb instead): %s" % str(e).split("\n")[0])


_table["wm.save_mainfile"] = save_as_mainfile


@op("wm.open_mainfile")
def open_mainfile(filepath="", **k):
    S.unsupported("Opening .blend files", "convert it once with `sculta convert file.blend file.glb`, then import that")


def _reset(use_empty=False, **k):
    bpy.data.__init__()
    bpy.context.__init__()
    bpy.data.scenes._add(bpy.context.scene)
    bpy._startup.clear()
    if not use_empty:
        bpy._startup.update({"Cube": "MESH", "Light": "LIGHT", "Camera": "CAMERA"})


_table["wm.read_factory_settings"] = _table["wm.read_homefile"] = _reset


@op("render.render")
def render(animation=False, write_still=False, use_viewport=False, layer="", scene=""):
    sc = ctx().scene
    if animation:
        S.unsupported("Rendering an animation")
    if not write_still:
        S.warn("render.render without write_still=True writes nothing")
        return
    p = _abspath(sc.render.filepath or "render")
    root, ext = os.path.splitext(p)
    if ext.lower() != ".png":
        if ext.lower() in (".jpg", ".jpeg", ".exr", ".tif", ".tiff", ".webp", ".bmp"):
            S.warn("renders are PNG only: wrote %s.png" % os.path.basename(root))
            p = root
        p += ".png"
    k = sc.render.resolution_percentage / 100
    w, h = max(1, int(sc.render.resolution_x * k)), max(1, int(sc.render.resolution_y * k))
    if max(w, h) > 2048:
        f = 2048 / max(w, h)
        S.warn("render size limited to 2048 px")
        w, h = max(1, int(w * f)), max(1, int(h * f))
    cam, spec = sc.camera, None
    if cam is None:
        S.warn("no scene camera: rendered an iso view")
    else:
        mw, d = cam._world().normalized(), cam.data
        eye = mw.translation
        r = mw.to_3x3()
        spec = dict(eye=list(eye), target=list(eye + r @ Vector((0, 0, -1))), up=list(r @ Vector((0, 1, 0))),
                    width=w, height=h)
        fit_x = d.sensor_fit == "HORIZONTAL" or (d.sensor_fit == "AUTO" and w >= h)
        if d.type == "ORTHO":
            spec["ortho_height"] = d.ortho_scale * (h / w if fit_x else 1.0)
        else:
            half = (d.sensor_width if d.sensor_fit != "VERTICAL" else d.sensor_height) / 2 / d.lens
            spec["fov_y_degrees"] = math.degrees(2 * math.atan(half * (h / w if fit_x else 1.0)))
    S.call("render", path=p, objects=bpy._payload(bpy._exportable()), camera=spec)
    print("rendered " + p)


_table["render.opengl"] = render

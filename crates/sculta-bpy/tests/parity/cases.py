### primitives
import bpy
bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 1), rotation=(0.3, 0.2, 0.1), scale=(1, 2, 0.5))
bpy.ops.mesh.primitive_plane_add(size=3, location=(5, 0, 0))
bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=8, radius=1.5, location=(10, 0, 0))
bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=0.7, location=(15, 0, 0))
bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=0.5, depth=3, location=(20, 0, 0))
bpy.ops.mesh.primitive_cylinder_add(vertices=12, radius=0.5, depth=3, end_fill_type='TRIFAN', location=(22, 0, 0))
bpy.ops.mesh.primitive_cone_add(vertices=9, radius1=1, radius2=0.4, depth=2, location=(25, 0, 0))
bpy.ops.mesh.primitive_cone_add(vertices=9, radius1=1, radius2=0, depth=2, location=(28, 0, 0))
bpy.ops.mesh.primitive_torus_add(major_radius=2, minor_radius=0.5, major_segments=24, minor_segments=8, location=(33, 0, 0))
bpy.ops.mesh.primitive_circle_add(vertices=7, radius=1, fill_type='NGON', location=(38, 0, 0))
bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=3, size=2, location=(42, 0, 0))
### vertex_order
import bpy
for add in (bpy.ops.mesh.primitive_cube_add, bpy.ops.mesh.primitive_cylinder_add, bpy.ops.mesh.primitive_cone_add,
            bpy.ops.mesh.primitive_grid_add, bpy.ops.mesh.primitive_torus_add, bpy.ops.mesh.primitive_circle_add):
    add()
    me = bpy.context.object.data
    for i in range(0, len(me.vertices), 5):
        me.vertices[i].co.z += 0.5
### transforms_parent
import bpy, math
from mathutils import Euler, Matrix, Vector
bpy.ops.object.empty_add(location=(1, 2, 3), rotation=(0, 0, math.pi / 3))
e = bpy.context.object
bpy.ops.mesh.primitive_cube_add(size=1, location=(2, 0, 0))
a = bpy.context.object
a.parent = e
bpy.ops.mesh.primitive_cube_add(size=1, location=(4, 0, 0))
b = bpy.context.object
b.parent = e
b.matrix_parent_inverse = e.matrix_world.inverted()
bpy.ops.mesh.primitive_cone_add(location=(0, 5, 0))
c = bpy.context.object
c.rotation_mode = 'QUATERNION'
c.rotation_quaternion = Vector((1, 2, 3)).to_track_quat('Z', 'Y')
bpy.ops.mesh.primitive_cone_add(location=(0, 8, 0))
d = bpy.context.object
d.matrix_world = Matrix.Translation((1, 9, 2)) @ Euler((0.4, 0.5, 0.6), 'ZYX').to_matrix().to_4x4() @ Matrix.Scale(2, 4, (1, 0, 0))
### track_quats
import bpy
from mathutils import Vector
n = 0
for v in ((1, 2, 3), (0, 0, 1), (0, 0, -1), (-1, 0.2, 0), (0, -3, 1)):
    for t, u in (('Z', 'Y'), ('-Z', 'Y'), ('X', 'Z'), ('Y', 'Z'), ('-Y', 'X')):
        bpy.ops.mesh.primitive_cone_add(vertices=5, location=(n * 4, 0, 0))
        o = bpy.context.object
        o.data.vertices[0].co.x += 1
        o.rotation_euler = Vector(v).to_track_quat(t, u).to_euler()
        n += 1
### transform_ops
import bpy, math
bpy.ops.mesh.primitive_cube_add(size=1, location=(3, 0, 0))
bpy.ops.transform.rotate(value=math.radians(30), orient_axis='Z')
bpy.ops.transform.resize(value=(1, 2, 1))
bpy.ops.transform.translate(value=(0, 1, 0))
bpy.ops.mesh.primitive_cube_add(size=1, location=(8, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.transform.resize(value=(2, 1, 1))
bpy.ops.transform.rotate(value=math.radians(20), orient_axis='X')
bpy.ops.object.mode_set(mode='OBJECT')
### transform_apply_origin
import bpy
bpy.ops.mesh.primitive_cube_add(size=1, location=(3, 1, 0), rotation=(0, 0, 0.5))
o = bpy.context.object
o.scale = (1, 2, 3)
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
o.location.x += 1
bpy.ops.mesh.primitive_cone_add(location=(8, 0, 0))
c = bpy.context.object
bpy.ops.object.origin_set(type='ORIGIN_GEOMETRY', center='MEDIAN')
c.rotation_euler.x = 1
c.dimensions = (3, 1, 2)
### from_pydata
import bpy
me = bpy.data.meshes.new("M")
me.from_pydata([(0, 0, 0), (2, 0, 0), (2, 1, 0), (1, 1, 0), (1, 2, 0), (0, 2, 0), (1, 1, 2)], [], [(0, 1, 2, 3, 4, 5), (0, 1, 6)])
me.update()
o = bpy.data.objects.new("Obj", me)
bpy.context.collection.objects.link(o)
### join_duplicate
import bpy
bpy.ops.mesh.primitive_cube_add(size=1, location=(1, 0, 0))
a = bpy.context.object
bpy.ops.object.duplicate_move(TRANSFORM_OT_translate={"value": (0, 3, 0)})
b = bpy.context.object
b.scale = (2, 1, 1)
bpy.ops.mesh.primitive_uv_sphere_add(segments=8, ring_count=4, location=(5, 0, 0))
c = bpy.context.object
a.select_set(True)
b.select_set(True)
bpy.context.view_layer.objects.active = a
bpy.ops.object.join()
### mod_subsurf
import bpy
bpy.ops.mesh.primitive_cube_add(size=2)
bpy.context.object.modifiers.new("S", 'SUBSURF').levels = 2
bpy.ops.mesh.primitive_cone_add(vertices=6, location=(5, 0, 0))
m = bpy.context.object.modifiers.new("S", 'SUBSURF')
m.levels = 3
bpy.ops.mesh.primitive_cube_add(size=2, location=(10, 0, 0))
m = bpy.context.object.modifiers.new("S", 'SUBSURF')
m.levels = 2
m.subdivision_type = 'SIMPLE'
### mod_subsurf_open
import bpy
bpy.ops.mesh.primitive_plane_add(size=2)
bpy.context.object.modifiers.new("S", 'SUBSURF').levels = 2
bpy.ops.mesh.primitive_grid_add(x_subdivisions=3, y_subdivisions=3, size=2, location=(5, 0, 0))
o = bpy.context.object
o.data.vertices[5].co.z = 1
o.modifiers.new("S", 'SUBSURF').levels = 2
### mod_subsurf_crease
import bpy, bmesh
bpy.ops.mesh.primitive_cube_add(size=2)
o = bpy.context.object
bm = bmesh.new()
bm.from_mesh(o.data)
layer = bm.edges.layers.float.new('crease_edge')
for e in bm.edges:
    if all(v.co.z > 0 for v in e.verts):
        e[layer] = 1.0
    elif all(v.co.z < 0 for v in e.verts):
        e[layer] = 0.4
bm.to_mesh(o.data)
bm.free()
o.modifiers.new("S", 'SUBSURF').levels = 3
### mod_bevel
import bpy, math
bpy.ops.mesh.primitive_cube_add(size=2)
m = bpy.context.object.modifiers.new("B", 'BEVEL')
m.width = 0.2
m.segments = 1
bpy.ops.mesh.primitive_cube_add(size=2, location=(5, 0, 0))
m = bpy.context.object.modifiers.new("B", 'BEVEL')
m.width = 0.2
m.segments = 4
bpy.ops.mesh.primitive_cylinder_add(vertices=24, location=(10, 0, 0))
m = bpy.context.object.modifiers.new("B", 'BEVEL')
m.width = 0.1
m.segments = 2
m.limit_method = 'ANGLE'
m.angle_limit = math.radians(40)
### mod_boolean
import bpy
def cube(size, loc):
    bpy.ops.mesh.primitive_cube_add(size=size, location=loc)
    return bpy.context.object
for i, op in enumerate(('DIFFERENCE', 'UNION', 'INTERSECT')):
    a = cube(2, (i * 6, 0, 0))
    a.name = op
    b = cube(1.5, (i * 6 + 0.9, 0.8, 0.7))
    m = a.modifiers.new("b", 'BOOLEAN')
    m.object, m.operation = b, op
    bpy.context.view_layer.objects.active = a
    bpy.ops.object.modifier_apply(modifier="b")
    bpy.data.objects.remove(b, do_unlink=True)
### mod_mirror_array
import bpy
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 0))
o = bpy.context.object
for v in o.data.vertices:
    v.co.x += 0.5
m = o.modifiers.new("M", 'MIRROR')
m.use_axis = (True, True, False)
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 5, 0))
o = bpy.context.object
m = o.modifiers.new("A", 'ARRAY')
m.count = 4
m.relative_offset_displace = (1.5, 0, 0)
m2 = o.modifiers.new("A2", 'ARRAY')
m2.count = 3
m2.use_relative_offset = False
m2.use_constant_offset = True
m2.constant_offset_displace = (0, 0, 2)
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 10, 0))
o = bpy.context.object
m = o.modifiers.new("A", 'ARRAY')
m.count = 3
m.use_merge_vertices = True
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 15, 0))
o = bpy.context.object
m = o.modifiers.new("A", 'ARRAY')
m.fit_type = 'FIT_LENGTH'
m.fit_length = 5.5
### mod_array_object_offset
import bpy, math
bpy.ops.object.empty_add(location=(0, 0, 0), rotation=(0, 0, math.radians(60)))
e = bpy.context.object
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 0))
o = bpy.context.object
o.data.transform(__import__("mathutils").Matrix.Translation((3, 0, 0)))
m = o.modifiers.new("A", 'ARRAY')
m.count = 6
m.use_relative_offset = False
m.use_object_offset = True
m.offset_object = e
### mod_mirror_object
import bpy
bpy.ops.object.empty_add(location=(3, 0, 0))
e = bpy.context.object
bpy.ops.mesh.primitive_cone_add(vertices=5, location=(0, 0, 0))
m = bpy.context.object.modifiers.new("M", 'MIRROR')
m.mirror_object = e
bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 8, 0))
m = bpy.context.object.modifiers.new("M", 'MIRROR')
m.use_bisect_axis[0] = True
### mod_solidify
import bpy
bpy.ops.mesh.primitive_plane_add(size=2)
bpy.context.object.modifiers.new("S", 'SOLIDIFY').thickness = 0.2
bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=6, location=(5, 0, 0))
m = bpy.context.object.modifiers.new("S", 'SOLIDIFY')
m.thickness, m.offset = 0.1, 0
bpy.ops.mesh.primitive_cylinder_add(vertices=8, end_fill_type='NOTHING', location=(10, 0, 0))
m = bpy.context.object.modifiers.new("S", 'SOLIDIFY')
m.thickness, m.offset = 0.1, 1
bpy.ops.mesh.primitive_cylinder_add(vertices=8, end_fill_type='NOTHING', location=(15, 0, 0))
m = bpy.context.object.modifiers.new("S", 'SOLIDIFY')
m.thickness, m.use_even_offset = 0.1, True
### mod_screw
import bpy, math
me = bpy.data.meshes.new("P")
me.from_pydata([(1, 0, 0), (1.5, 0, 0.5), (1, 0, 1)], [(0, 1), (1, 2)], [])
o = bpy.data.objects.new("P", me)
bpy.context.collection.objects.link(o)
m = o.modifiers.new("S", 'SCREW')
m.steps = 12
o2 = bpy.data.objects.new("Q", me.copy())
o2.location.x = 5
bpy.context.collection.objects.link(o2)
m = o2.modifiers.new("S", 'SCREW')
m.steps, m.angle, m.screw_offset = 8, math.radians(180), 1
### mod_simple_deform
import bpy, math
def bar(x):
    bpy.ops.mesh.primitive_cube_add(size=1, location=(x, 0, 0), scale=(1, 0.5, 4))
    o = bpy.context.object
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.subdivide(number_cuts=5)
    bpy.ops.object.mode_set(mode='OBJECT')
    return o
x = 0
for method in ('TWIST', 'TAPER', 'STRETCH', 'BEND'):
    for axis in 'XYZ':
        o = bar(x)
        o.name = method + axis
        m = o.modifiers.new("D", 'SIMPLE_DEFORM')
        m.deform_method, m.deform_axis = method, axis
        if method in ('TWIST', 'BEND'):
            m.angle = math.radians(70)
        else:
            m.factor = 0.6
        if axis == 'Z':
            m.limits = (0.2, 0.7)
        x += 12
### mod_misc
import bpy, math
bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=6)
bpy.context.object.modifiers.new("T", 'TRIANGULATE')
bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=6, location=(4, 0, 0))
m = bpy.context.object.modifiers.new("D", 'DISPLACE')
m.strength, m.mid_level = 0.4, 0
bpy.ops.mesh.primitive_cube_add(location=(8, 0, 0))
m = bpy.context.object.modifiers.new("C", 'CAST')
m.factor = 1
bpy.ops.mesh.primitive_cube_add(location=(12, 0, 0))
bpy.context.object.modifiers.new("E", 'EDGE_SPLIT')
bpy.ops.mesh.primitive_grid_add(x_subdivisions=5, y_subdivisions=5, location=(16, 0, 0))
m = bpy.context.object.modifiers.new("D", 'DECIMATE')
m.decimate_type = 'DISSOLVE'
bpy.ops.mesh.primitive_cube_add(location=(20, 0, 0))
m = bpy.context.object.modifiers.new("S", 'SMOOTH')
m.factor, m.iterations = 0.5, 2
### mod_curve
import bpy
bpy.ops.curve.primitive_bezier_circle_add(radius=3)
c = bpy.context.object
c.data.resolution_u = 24
bpy.ops.mesh.primitive_cube_add(size=1, scale=(6, 0.4, 0.4))
o = bpy.context.object
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.subdivide(number_cuts=10)
bpy.ops.object.mode_set(mode='OBJECT')
m = o.modifiers.new("C", 'CURVE')
m.object = c
### edit_extrude_inset
import bpy
bpy.ops.mesh.primitive_cube_add(size=2)
o = bpy.context.object
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_mode(type='FACE')
bpy.ops.mesh.select_all(action='DESELECT')
bpy.ops.object.mode_set(mode='OBJECT')
for p in o.data.polygons:
    p.select = p.normal.z > 0.9
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.inset(thickness=0.3)
bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value": (0, 0, -1.2)})
bpy.ops.mesh.inset(thickness=0.2, depth=0.1)
bpy.ops.object.mode_set(mode='OBJECT')
### edit_extrude_plane
import bpy
bpy.ops.mesh.primitive_plane_add(size=2, rotation=(0.5, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value": (0, 0, 0.5), "orient_type": 'NORMAL'})
bpy.ops.object.mode_set(mode='OBJECT')
### edit_region_inset
import bpy
bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=4, size=4)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.inset(thickness=0.2, depth=0.3)
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.mesh.primitive_cube_add(size=2, location=(8, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.inset(thickness=0.2, depth=0.3, use_individual=True)
bpy.ops.object.mode_set(mode='OBJECT')
### edit_subdivide
import bpy
bpy.ops.mesh.primitive_cube_add(size=2)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.subdivide(number_cuts=3)
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, location=(5, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.subdivide(number_cuts=2)
bpy.ops.object.mode_set(mode='OBJECT')
### edit_bevel
import bpy
bpy.ops.mesh.primitive_cube_add(size=2)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.bevel(offset=0.25, segments=3, affect='EDGES')
bpy.ops.object.mode_set(mode='OBJECT')
### edit_delete_fill
import bpy
bpy.ops.mesh.primitive_cylinder_add(vertices=8)
o = bpy.context.object
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_mode(type='FACE')
bpy.ops.mesh.select_all(action='DESELECT')
bpy.ops.object.mode_set(mode='OBJECT')
for p in o.data.polygons:
    p.select = p.normal.z > 0.9
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.delete(type='FACE')
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.mesh.primitive_circle_add(vertices=8, location=(5, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.edge_face_add()
bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value": (0, 0, 1)})
bpy.ops.transform.resize(value=(0.5, 0.5, 0.5))
bpy.ops.object.mode_set(mode='OBJECT')
### edit_misc
import bpy, math
bpy.ops.mesh.primitive_cube_add(size=2)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.quads_convert_to_tris()
bpy.ops.mesh.tris_convert_to_quads()
bpy.ops.mesh.poke(offset=0.2)
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=6, location=(5, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.bisect(plane_co=(5, 0, 0.1), plane_no=(0, 0.3, 1), use_fill=True, clear_outer=True)
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=6, location=(10, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.convex_hull()
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.mesh.primitive_cone_add(vertices=5, location=(15.4, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.symmetrize(direction='POSITIVE_X')
bpy.ops.object.mode_set(mode='OBJECT')
### edit_spin
import bpy, math
me = bpy.data.meshes.new("P")
me.from_pydata([(1, 0, 0), (1.5, 0, 0.5), (1, 0, 1)], [(0, 1), (1, 2)], [])
o = bpy.data.objects.new("P", me)
bpy.context.collection.objects.link(o)
bpy.context.view_layer.objects.active = o
o.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.spin(steps=16, angle=math.pi * 2, center=(0, 0, 0), axis=(0, 0, 1))
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.remove_doubles(threshold=0.001)
bpy.ops.object.mode_set(mode='OBJECT')
### edit_spin_part
import bpy, math
bpy.ops.mesh.primitive_plane_add(size=1, location=(2, 0, 0), rotation=(math.pi / 2, 0, 0))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.spin(steps=6, angle=math.pi / 2, center=(0, 0, 0), axis=(0, 0, 1))
bpy.ops.object.mode_set(mode='OBJECT')
### edit_separate
import bpy
bpy.ops.mesh.primitive_cube_add(size=1)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.primitive_cube_add(size=1, location=(3, 0, 0))
bpy.ops.mesh.primitive_uv_sphere_add(segments=8, ring_count=4, location=(6, 0, 0))
bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.mesh.separate(type='LOOSE')
### bmesh_build
import bpy, bmesh, math
from mathutils import Vector, Matrix
bm = bmesh.new()
ring = [bm.verts.new((math.cos(a), math.sin(a), 0)) for a in (i * math.pi / 5 for i in range(10))]
f = bm.faces.new(ring)
r = bmesh.ops.extrude_face_region(bm, geom=[f])
top = [v for v in r['geom'] if isinstance(v, bmesh.types.BMVert)]
bmesh.ops.translate(bm, vec=(0, 0, 2), verts=top)
bmesh.ops.scale(bm, vec=(0.5, 0.5, 1), verts=top)
bmesh.ops.rotate(bm, cent=(0, 0, 0), matrix=Matrix.Rotation(0.3, 3, 'Z'), verts=top)
bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
me = bpy.data.meshes.new("T")
bm.to_mesh(me)
bm.free()
bpy.context.collection.objects.link(bpy.data.objects.new("T", me))
### bmesh_prims
import bpy, bmesh
from mathutils import Matrix
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=1)
bmesh.ops.create_cone(bm, cap_ends=True, segments=8, radius1=1, radius2=0.5, depth=2, matrix=Matrix.Translation((4, 0, 0)))
bmesh.ops.create_uvsphere(bm, u_segments=8, v_segments=6, radius=1, matrix=Matrix.Translation((8, 0, 0)))
bmesh.ops.create_icosphere(bm, subdivisions=2, radius=1, matrix=Matrix.Translation((12, 0, 0)))
bmesh.ops.create_grid(bm, x_segments=3, y_segments=2, size=1, matrix=Matrix.Translation((16, 0, 0)))
bmesh.ops.create_circle(bm, cap_ends=True, segments=6, radius=1, matrix=Matrix.Translation((20, 0, 0)))
me = bpy.data.meshes.new("T")
bm.to_mesh(me)
bpy.context.collection.objects.link(bpy.data.objects.new("T", me))
### bmesh_ops
import bpy, bmesh, math
from mathutils import Vector
def done(bm, x, name):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = bpy.data.objects.new(name, me)
    o.location.x = x
    bpy.context.collection.objects.link(o)
def cube():
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=2)
    return bm
bm = cube()
bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.2, segments=2, profile=0.5, affect='EDGES')
done(bm, 0, "bevel")
bm = cube()
bmesh.ops.bevel(bm, geom=[e for e in bm.edges if abs((e.verts[0].co - e.verts[1].co).z) > 1], offset=0.3, segments=4, profile=0.5, affect='EDGES')
done(bm, 4, "bevel_vertical")
bm = cube()
bmesh.ops.inset_individual(bm, faces=list(bm.faces), thickness=0.2, depth=-0.1)
done(bm, 8, "inset")
bm = cube()
bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=2, use_grid_fill=True)
done(bm, 12, "subdiv")
bm = cube()
bm.faces.ensure_lookup_table()
bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.normal.z > 0.5], context='FACES')
bmesh.ops.holes_fill(bm, edges=list(bm.edges), sides=0)
done(bm, 16, "holes")
bm = cube()
bmesh.ops.bisect_plane(bm, geom=list(bm.verts) + list(bm.edges) + list(bm.faces), plane_co=(0.2, 0, 0), plane_no=(1, 0.5, 0), clear_outer=True)
done(bm, 20, "bisect")
bm = cube()
bmesh.ops.triangulate(bm, faces=list(bm.faces))
done(bm, 24, "tri")
bm = cube()
bmesh.ops.mirror(bm, geom=list(bm.verts) + list(bm.edges) + list(bm.faces), axis='X', merge_dist=0.001)
done(bm, 28, "mirror")
bm = bmesh.new()
a = bmesh.ops.create_circle(bm, segments=12, radius=1)['verts']
b = bmesh.ops.create_circle(bm, segments=12, radius=0.5)['verts']
bmesh.ops.translate(bm, verts=b, vec=(0, 0, 1))
bmesh.ops.bridge_loops(bm, edges=list(bm.edges))
done(bm, 32, "bridge")
bm = bmesh.new()
import random
random.seed(1)
for i in range(30):
    bm.verts.new((random.random(), random.random(), random.random()))
r = bmesh.ops.convex_hull(bm, input=list(bm.verts))
bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context='VERTS')
done(bm, 36, "hull")
bm = bmesh.new()
bmesh.ops.create_grid(bm, x_segments=4, y_segments=4, size=1)
bmesh.ops.dissolve_limit(bm, angle_limit=0.01, verts=list(bm.verts), edges=list(bm.edges))
done(bm, 40, "dissolve")
bm = bmesh.new()
p = bm.verts.new((1, 0, 0)), bm.verts.new((1, 0, 1))
e = bm.edges.new(p)
bmesh.ops.spin(bm, geom=[*p, e], cent=(0, 0, 0), axis=(0, 0, 1), angle=math.pi, steps=6)
done(bm, 44, "spin")
bm = cube()
ex = bmesh.ops.extrude_discrete_faces(bm, faces=list(bm.faces))
for f in ex['faces']:
    bmesh.ops.translate(bm, verts=f.verts, vec=f.normal * 0.5)
done(bm, 48, "discrete")
bm = cube()
bmesh.ops.poke(bm, faces=list(bm.faces))
bmesh.ops.smooth_vert(bm, verts=list(bm.verts), factor=0.5, use_axis_x=True, use_axis_y=True, use_axis_z=True)
done(bm, 52, "poke_smooth")
### curves
import bpy
def curve(name, x, kind, pts, cyc=False, **kw):
    d = bpy.data.curves.new(name, 'CURVE')
    d.dimensions = '3D'
    for k, v in kw.items():
        setattr(d, k, v)
    s = d.splines.new(kind)
    if kind == 'BEZIER':
        s.bezier_points.add(len(pts) - 1)
        for p, c in zip(s.bezier_points, pts):
            p.co = c
            p.handle_left_type = p.handle_right_type = 'AUTO'
    else:
        s.points.add(len(pts) - 1)
        for p, c in zip(s.points, pts):
            p.co = (*c, 1)
        s.use_endpoint_u = True
    s.use_cyclic_u = cyc
    o = bpy.data.objects.new(name, d)
    o.location.x = x
    bpy.context.collection.objects.link(o)
pts = [(0, 0, 0), (1, 0, 0.5), (1.5, 1, 1), (0, 2, 1)]
curve("poly", 0, 'POLY', pts, bevel_depth=0.1, bevel_resolution=2)
curve("caps", 4, 'POLY', pts, bevel_depth=0.1, use_fill_caps=True)
curve("bez", 8, 'BEZIER', pts, bevel_depth=0.1)
curve("bezcyc", 12, 'BEZIER', pts, True, bevel_depth=0.1, bevel_resolution=0)
curve("nurbs", 16, 'NURBS', pts, bevel_depth=0.1)
curve("flat", 20, 'POLY', [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0)], True, dimensions='2D', fill_mode='BOTH', extrude=0.25)
curve("ribbon", 24, 'POLY', pts, extrude=0.2)
curve("thick", 28, 'POLY', pts, extrude=0.2, bevel_depth=0.05, bevel_resolution=1)
curve("square", 32, 'POLY', [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0)], True, bevel_depth=0.1)
### curve_radius
import bpy
bpy.ops.curve.primitive_bezier_curve_add(location=(0, 0, 0))
c = bpy.context.object.data
c.bevel_depth = 0.2
c.splines[0].bezier_points[1].radius = 0.2
bpy.ops.curve.primitive_nurbs_path_add(location=(0, 5, 0))
bpy.context.object.data.bevel_depth = 0.1
bpy.ops.curve.primitive_nurbs_circle_add(location=(0, 10, 0))
bpy.context.object.data.bevel_depth = 0.1
### evaluated_api
import bpy
bpy.ops.mesh.primitive_cube_add(size=2)
o = bpy.context.object
o.modifiers.new("S", 'SUBSURF').levels = 1
dg = bpy.context.evaluated_depsgraph_get()
me = bpy.data.meshes.new_from_object(o.evaluated_get(dg))
n = bpy.data.objects.new("Copy", me)
n.location.x = 5
bpy.context.collection.objects.link(n)
### convert_text_free
import bpy
bpy.ops.curve.primitive_bezier_circle_add(radius=1)
o = bpy.context.object
o.data.bevel_depth = 0.1
bpy.ops.object.convert(target='MESH')
bpy.ops.object.shade_smooth()
### fill_winding
import bpy, bmesh, math
ring = [(math.cos(i * math.pi / 3), math.sin(i * math.pi / 3), 0) for i in range(6)]
fwd = [(i, (i + 1) % 6) for i in range(6)]
rev = [(b, a) for a, b in fwd]
def done(bm, x, name):
    me = bpy.data.meshes.new(name)
    if len(bm.faces) == 1:
        r = bmesh.ops.extrude_face_region(bm, geom=list(bm.faces))
        bmesh.ops.translate(bm, verts=[v for v in r["geom"] if isinstance(v, bmesh.types.BMVert)], vec=(0, 0, 1))
    bm.to_mesh(me)
    o = bpy.data.objects.new(name, me)
    o.location.x = x
    bpy.context.collection.objects.link(o)
x = 0
for name, es in (("fwd", fwd), ("rev", rev), ("mix", fwd[:1] + rev[1:]), ("shift", fwd[2:] + fwd[:2])):
    for op in ("contextual_create", "edgeloop_fill", "holes_fill"):
        bm = bmesh.new()
        vs = [bm.verts.new(c) for c in ring]
        es2 = [bm.edges.new((vs[a], vs[b])) for a, b in es]
        getattr(bmesh.ops, op)(bm, **{"geom" if op[0] == "c" else "edges": es2})
        done(bm, x, name + "_" + op)
        x += 3
for name, e1, e2 in (("b1", fwd, fwd), ("b2", rev, fwd)):
    for h in (1, -1):
        bm = bmesh.new()
        vs = [bm.verts.new(c) for c in ring]
        ws = [bm.verts.new((c[0] / 2, c[1] / 2, h)) for c in ring]
        es2 = [bm.edges.new((vs[a], vs[b])) for a, b in e1] + [bm.edges.new((ws[a], ws[b])) for a, b in e2]
        bmesh.ops.bridge_loops(bm, edges=es2)
        done(bm, x, name + ("up" if h > 0 else "down"))
        x += 3
### edges_by_index
import bpy
for i, (prim, picks) in enumerate(((bpy.ops.mesh.primitive_cube_add, (0, 5, 6)), (bpy.ops.mesh.primitive_cylinder_add, (2, 40, 77)),
                                   (bpy.ops.mesh.primitive_cone_add, (3, 20)), (bpy.ops.mesh.primitive_grid_add, (30, 31, 33)))):
    prim(location=(i * 4, 0, 0))
    o = bpy.context.object
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_mode(type='EDGE')
    bpy.ops.mesh.select_all(action='DESELECT')
    bpy.ops.object.mode_set(mode='OBJECT')
    for k in picks:
        o.data.edges[k].select = True
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.subdivide(number_cuts=2)
    bpy.ops.transform.translate(value=(0.1, 0.05, 0.2))
    bpy.ops.object.mode_set(mode='OBJECT')
### curve_taper
import bpy
def curve(name, pts, y=0):
    c = bpy.data.curves.new(name, 'CURVE')
    c.dimensions = '3D'
    s = c.splines.new('BEZIER')
    s.bezier_points.add(len(pts) - 1)
    for b, p in zip(s.bezier_points, pts):
        b.co = p
        b.handle_left_type = b.handle_right_type = 'AUTO'
    o = bpy.data.objects.new(name, c)
    o.location.y = y
    bpy.context.collection.objects.link(o)
    return o
taper = curve("Taper", [(0, 1, 0), (1, 0.3, 0), (3, 0.6, 0)], 5)
horn = curve("Horn", [(0, 0, 0), (1, 1, 1), (3, 0, 2)])
horn.data.bevel_depth = 0.2
horn.data.taper_object = taper
### dissolve_degenerate
import bpy, bmesh
def put(i, V, F, dist=1e-3):
    bm = bmesh.new()
    vs = [bm.verts.new(v) for v in V]
    for f in F:
        bm.faces.new([vs[k] for k in f])
    bmesh.ops.dissolve_degenerate(bm, edges=bm.edges[:], dist=dist)
    me = bpy.data.meshes.new("d%d" % i)
    bm.to_mesh(me)
    o = bpy.data.objects.new("d%d" % i, me)
    o.location.x = 5 * i
    bpy.context.collection.objects.link(o)
put(0, [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (1.0005, 1, 0)], [(0, 1, 4, 2, 3)])
put(1, [(0, 0, 0), (1, 0, 0), (2, 0, 0), (1, 2, 0), (1, -2, 0)], [(0, 1, 2), (0, 2, 3), (1, 0, 4, 2)])
put(2, [(0, 0, 0), (2, 0, 0), (2, 1, 0), (1, 1, 0), (1, 3, 0), (1, 1, 0), (0, 1, 0)], [(0, 1, 2, 3, 4, 5, 6)])
put(3, [(0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0, 0), (1, 2, 0)], [(0, 1, 2, 3), (0, 3, 4)])
put(4, [(0, 0, 0), (3, 0, 0), (1, 1e-5, 0), (1, 2, 0)], [(0, 1, 2), (1, 0, 3)])
put(5, [(0, 0, 0), (2, 0, 0), (2, 2, 0), (1, 0, 0)], [(0, 1, 2), (0, 2, 3)])
# A tapered tube whose last rings are pinched together, as hulls and tails are often built.
rings = [(0, 1), (1, .8), (2, 1e-4), (2.0002, 1e-4)]
V = [(x, r * c, r * s) for x, r in rings for c, s in ((1, 0), (0, 1), (-1, 0), (0, -1))]
put(6, V, [(4*i+j, 4*i+(j+1) % 4, 4*i+4+(j+1) % 4, 4*i+4+j) for i in range(3) for j in range(4)] + [(3, 2, 1, 0), (12, 13, 14, 15)])
### bmesh_collapse
import bpy, bmesh
for i in range(3):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=2)
    bmesh.ops.scale(bm, verts=bm.verts, vec=(1, 1.5, 2))
    if i:
        es = [e for e in bm.edges if abs(e.verts[0].co.z - e.verts[1].co.z) > 1 and (i == 2 or e.verts[0].co.x * e.verts[0].co.y > 0)]
    else:
        es = [e for e in bm.edges if e.verts[0].co.x > 0.5 and e.verts[1].co.x > 0.5]
    bmesh.ops.collapse(bm, edges=es)
    me = bpy.data.meshes.new("c%d" % i)
    bm.to_mesh(me)
    o = bpy.data.objects.new("c%d" % i, me)
    o.location.x = 5 * i
    bpy.context.collection.objects.link(o)
### ray_casts
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree
bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=1.5, location=(0.3, 0, 1), rotation=(0.3, 0.2, 0))
ball = bpy.context.object
ball.scale = (1, 0.7, 2)
bpy.ops.mesh.primitive_torus_add(location=(3, 0, 0), rotation=(1, 0, 0))
ring = bpy.context.object
ring.modifiers.new("S", 'SUBSURF').levels = 1
bpy.context.view_layer.update()
dg = bpy.context.evaluated_depsgraph_get()
pts, faces = [], []
def mark(*vs):
    n = len(pts)
    pts.extend(tuple(v) for v in vs)
    pts.append((n, 100, 0))
    pts.append((n, 101, 0))
    faces.append(tuple(range(n, len(pts))))
tree = BVHTree.FromObject(ring, dg)
own = BVHTree.FromPolygons([v.co for v in ball.data.vertices], [p.vertices[:] for p in ball.data.polygons])
for i in range(40):
    x = i / 39 * 5 - 1
    y = ((i * 7) % 13) / 13 - 0.5
    hit, at, n, face, o, m = bpy.context.scene.ray_cast(dg, (x, y, 9), (0.05, 0.02, -2))
    if hit:
        mark(at, n, m.translation)
    hit, at, n, face = ball.ray_cast((x - 2, y, -7), (0.1, 0, 1))
    if hit:
        mark(at, n, (face >= 0, 0, 0))
    hit, at, n, face = ring.closest_point_on_mesh((x - 1, y, 0.7))
    mark(at, (hit, n.length, 0))  # on a corner any of its faces may answer
    hit, at, n, face = ball.closest_point_on_mesh((x, y, 3), distance=2)
    mark(at, (hit, 0, 0))
    for t, p in ((tree, Vector((x - 1, y, 2))), (own, Vector((x, y, 2)))):
        at, n, face, d = t.ray_cast(p, Vector((0.01, 0.02, -1)), 2.5)
        if at:
            mark(at, n, (d, 0, 0))
        at, n, face, d = t.find_nearest(p, 1.4)
        if at:
            mark(at, (d, 0, 0))
        mark((len(t.find_nearest_range(p, 1.4)), 0, 0), (0, 1, 0))
a = BVHTree.FromPolygons([(0, 0, 0), (4, 0, 0), (0, 4, 0), (4, 4, 0)], [(0, 1, 2), (1, 3, 2)])
b = BVHTree.FromPolygons([(1, 1, -1), (1, 1, 1), (1.2, 1, 1), (3, 3, -1), (3, 3, 1), (3.2, 3, 1), (9, 9, -1), (9, 9, 1), (9, 8, 1)], [(0, 1, 2), (3, 4, 5), (6, 7, 8)])
for p in sorted(a.overlap(b)):
    mark((p[0], p[1], 0), (0, 0, 1))
me = bpy.data.meshes.new("hits")
me.from_pydata(pts, [], faces)
bpy.context.collection.objects.link(bpy.data.objects.new("hits", me))
### shape_keys
import bpy
from mathutils import Matrix
bpy.ops.mesh.primitive_cube_add(size=2)
o = bpy.context.object
o.shape_key_add(name="Basis")
a = o.shape_key_add(name="Wide", from_mix=False)
b = o.shape_key_add(name="Tall", from_mix=False)
for p in a.data:
    p.co.x *= 2
for p in b.data:
    p.co.z += 1 if p.co.z > 0 else 0
a.value, b.value = 0.5, 7
b.slider_max = 3
b.value = 2
c = o.shape_key_add(name="Mix", from_mix=True)
c.data[0].co = (-3, -3, -3)
c.relative_key = b
c.value = 0.4
g = o.vertex_groups.new(name="top")
g.add([i for i, v in enumerate(o.data.vertices) if v.co.z > 0], 0.5, 'REPLACE')
b.vertex_group = "top"
o.modifiers.new("S", 'SUBSURF').levels = 1
n = o.copy()
n.data = o.data.copy()
n.location.x = 8
n.data.shape_keys.key_blocks["Wide"].mute = True
n.data.transform(Matrix.Scale(1.5, 4), shape_keys=True)
bpy.context.collection.objects.link(n)
k = o.copy()
k.data = o.data.copy()
k.location.x = 16
k.shape_key_clear()
bpy.context.collection.objects.link(k)
j = o.copy()
j.data = o.data.copy()
j.location = (24, 1, 0)
j.modifiers.clear()
bpy.context.collection.objects.link(j)
bpy.ops.mesh.primitive_cylinder_add(vertices=6, location=(24, 5, 0))
cyl = bpy.context.object
cyl.vertex_groups.new(name="other").add([0, 1, 2], 1, 'REPLACE')
cyl.vertex_groups.new(name="top").add([3, 4], 1, 'REPLACE')
bpy.ops.object.select_all(action='DESELECT')
cyl.select_set(True)
j.select_set(True)
bpy.context.view_layer.objects.active = j
bpy.ops.object.join()
j.data.shape_keys.key_blocks["Wide"].value = 1
j.data.shape_keys.key_blocks["Tall"].value = 1
j.modifiers.new("M", 'MASK').vertex_group = "top"
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
### vertex_groups
import bpy
def grid(i, kind, **kw):
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=4, location=(5 * (i % 6), 5 * (i // 6), 0))
    o = bpy.context.object
    for v in o.data.vertices:
        v.co.z = v.co.x * v.co.y / 2 if kind != 'SOLIDIFY' and i < 10 else v.co.x / 3
    g = o.vertex_groups.new(name="g")
    for v in o.data.vertices:
        if v.co.x > -0.4:
            g.add([v.index], (v.co.x + 1) / 2, 'REPLACE')
    g.add([0, 1], 0.3, 'ADD')
    g.add([24], 0.25, 'SUBTRACT')
    m = o.modifiers.new("m", kind)
    m.vertex_group = "g"
    for k, x in kw.items():
        setattr(m, k, x)
    return o
grid(0, 'DISPLACE', strength=0.5, mid_level=0)
grid(1, 'DISPLACE', strength=0.5, mid_level=0, invert_vertex_group=True)
grid(2, 'SMOOTH', factor=0.8, iterations=3)
grid(3, 'CAST', factor=0.7)
grid(4, 'SIMPLE_DEFORM', deform_method='TWIST', deform_axis='Y', angle=1.2)
grid(5, 'SOLIDIFY', thickness=0.3, thickness_vertex_group=0.2)
grid(6, 'SOLIDIFY', thickness=0.3, use_rim_only=True)
grid(7, 'MASK', threshold=0.4)
grid(8, 'MASK', threshold=0.4, invert_vertex_group=True)
grid(9, 'MASK').modifiers[0].vertex_group = "missing"
o = grid(10, 'DISPLACE', strength=1)
o.modifiers[0].vertex_group = "h"  # not there yet, so Blender clears it
o.vertex_groups.remove(o.vertex_groups["g"])
o.vertex_groups.new(name="h").add([v.index for v in o.data.vertices if v.co.y > 0], 1, 'REPLACE')
o.modifiers.new("s", 'SOLIDIFY').thickness = 0.1
### vertex_group_bevel
import bpy
for i, w in enumerate(((1, 1), (1, 0.5), (1, 0.4), None)):
    bpy.ops.mesh.primitive_cube_add(size=2, location=(4 * i, 0, 0))
    o = bpy.context.object
    if w:
        g = o.vertex_groups.new(name="g")
        for v in o.data.vertices:
            if v.co.x < 0 and v.co.y < 0:
                g.add([v.index], w[v.co.z > 0], 'REPLACE')
    m = o.modifiers.new("b", 'BEVEL')
    m.limit_method, m.vertex_group, m.width = 'VGROUP', "g", 0.2
### shrinkwrap
import bpy
bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=10, radius=1.5, location=(0, 0.3, 0))
ball = bpy.context.object
ball.scale = (1, 1, 2)
sets = [dict(), dict(offset=0.3), dict(offset=0.3, wrap_mode='INSIDE'), dict(offset=0.3, wrap_mode='OUTSIDE'), dict(offset=0.3, wrap_mode='OUTSIDE_SURFACE'),
        dict(offset=0.3, wrap_mode='ABOVE_SURFACE'), dict(wrap_method='NEAREST_VERTEX', offset=0.3), dict(wrap_method='PROJECT', use_project_z=True, offset=0.1),
        dict(wrap_method='PROJECT', use_project_z=True, use_negative_direction=True), dict(wrap_method='PROJECT', use_project_z=True, use_negative_direction=True, project_limit=1),
        dict(wrap_method='PROJECT', use_negative_direction=True), dict(wrap_method='PROJECT', use_project_x=True, use_project_z=True, use_negative_direction=True, offset=-0.2)]
for i, kw in enumerate(sets):
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=6, y_subdivisions=6, size=4, location=(0.1, 0.05, 3.3 if i % 2 else 0.4), rotation=(0.2, 0.1, 0.3))
    o = bpy.context.object
    m = o.modifiers.new("s", 'SHRINKWRAP')
    m.target = ball
    if i == 1:
        o.vertex_groups.new(name="g").add(range(20), 0.6, 'REPLACE')
        m.vertex_group = "g"
    for k, x in kw.items():
        setattr(m, k, x)
### cast_shapes
import bpy
sets = [dict(cast_type='CUBOID'), dict(cast_type='CUBOID', radius=1.7), dict(cast_type='CUBOID', radius=1.7, use_radius_as_size=False, size=1.5), dict(cast_type='CUBOID', use_y=False, factor=0.8),
        dict(radius=1.3), dict(radius=1.3, use_radius_as_size=False), dict(radius=1.3, use_radius_as_size=False, size=3), dict(size=3), dict(cast_type='CYLINDER', radius=1.2), dict(cast_type='CYLINDER')]
for i, kw in enumerate(sets):
    bpy.ops.mesh.primitive_cone_add(vertices=7, radius1=1.4, radius2=0.6, depth=2, location=(5 * i, 0, 0))
    m = bpy.context.object.modifiers.new("c", 'CAST')
    for k, x in kw.items():
        setattr(m, k, x)
### matrix_edits
import bpy
from mathutils import Matrix, Vector
def world_x(o): o.matrix_world.translation.x += 1
def item(o): o.matrix_world[0][3] = 9
def row(o): o.matrix_basis[1] = (0, 1, 0, 4)
def col(o): o.matrix_world.col[3].x = 4
def cols(o): o.matrix_world.col[3] = (4, 5, 6, 1)
def product(o): o.matrix_world @= Matrix.Translation((1, 0, 0))
def held(o):
    m = o.matrix_world
    m.identity()
    m.translation = (8, 8, 8)
    m.translation.z += 1
def copied(o):
    m = o.matrix_world.copy()
    m.identity()
    m.translation.x = 5
    o.location += m.translation
def child(o):
    p = bpy.data.objects.new("P", None)
    p.location = (1, 1, 1)
    p.rotation_euler = (0, 0, 1)
    bpy.context.collection.objects.link(p)
    o.parent = p
    bpy.context.view_layer.update()
    o.matrix_world.translation = (3, 2, 1)
edits = [lambda o: o.matrix_basis.identity(), lambda o: o.matrix_local.identity(), lambda o: o.matrix_world.invert(), lambda o: o.matrix_world.transpose(),
         world_x, item, row, col, cols, product, held, copied, child]
for i, f in enumerate(edits):
    bpy.ops.mesh.primitive_cone_add(vertices=5, location=(1, 2, 3), rotation=(0.1, 0.2, 0.3), scale=(1, 2, 1))
    f(bpy.context.object)

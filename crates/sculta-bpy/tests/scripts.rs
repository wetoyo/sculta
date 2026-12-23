//! Blender scripts run through the real Python bridge. Needs Python 3.8+, like the feature itself.

#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

use sculta_bpy::{eval_blender_python, ScriptOptions};
use sculta_core::Scene;
use std::path::{Path, PathBuf};

const KEEP: ScriptOptions<'static> = ScriptOptions {
    file: None,
    args: &[],
    persist: true,
};

fn run(scene: &mut Scene, src: &str) -> String {
    try_run(scene, src).unwrap_or_else(|e| panic!("{e}\n--- script\n{src}"))
}

fn try_run(scene: &mut Scene, src: &str) -> Result<String, String> {
    scene.strict_manifold = false;
    eval_blender_python(scene, &format!("import bpy\n{src}"), KEEP)
        .map(|o| o.text)
        .map_err(|e| e.to_string())
}

fn names(scene: &Scene) -> Vec<String> {
    let mut n = scene.part_names();
    n.sort();
    n
}

fn volume(scene: &Scene, name: &str) -> f64 {
    scene.get_invariants(name).unwrap().volume
}

fn temp_dir(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("sculta-bpy-{name}-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn py(path: &Path) -> String {
    format!("{:?}", path.to_string_lossy())
}

#[test]
fn objects_become_parts_and_hidden_cutters_do_not() {
    let mut sc = Scene::new();
    let text = run(
        &mut sc,
        r#"
bpy.ops.mesh.primitive_cube_add(size=2)
body = bpy.context.object
body.name = "Body"
bpy.ops.mesh.primitive_cylinder_add(vertices=4, radius=0.5, depth=4)
cut = bpy.context.object
cut.hide_render = True
m = body.modifiers.new("Hole", 'BOOLEAN')
m.object = cut
print("hello", len(bpy.data.objects))
"#,
    );
    assert_eq!(names(&sc), ["Body"]);
    assert!((volume(&sc, "Body") - 7.0).abs() < 1e-6);
    assert!(text.contains("print:\nhello 2"), "{text}");
}

#[test]
fn a_session_keeps_objects_and_modifiers_live() {
    let mut sc = Scene::new();
    run(
        &mut sc,
        "bpy.ops.mesh.primitive_cube_add(size=2)\no = bpy.context.object\no.name = 'A'\no.modifiers.new('M', 'ARRAY')",
    );
    assert!((volume(&sc, "A") - 16.0).abs() < 1e-6);
    run(&mut sc, "bpy.data.objects['A'].modifiers['M'].count = 3");
    assert!((volume(&sc, "A") - 24.0).abs() < 1e-6);

    // A part made or edited in Sculta-Pipe shows up as an ordinary object.
    sculta_lang::eval_script(
        &mut sc,
        sculta_lang::Dialect::Pipe,
        "B = box(1, 1, 1)\nA = A | scale(2)",
    )
    .unwrap();
    let text = run(
        &mut sc,
        "print(sorted(o.name for o in bpy.data.objects), len(bpy.data.objects['A'].modifiers))\nbpy.data.objects['B'].location.x = 4",
    );
    assert!(text.contains("['A', 'B'] 0"), "{text}");
    assert!((volume(&sc, "A") - 192.0).abs() < 1e-6);
    assert!((volume(&sc, "B") - 1.0).abs() < 1e-9);

    run(&mut sc, "bpy.data.objects.remove(bpy.data.objects['A'])");
    assert_eq!(names(&sc), ["B"]);
}

#[test]
fn errors_name_the_script_line_and_change_nothing() {
    let mut sc = Scene::new();
    run(&mut sc, "bpy.ops.mesh.primitive_cube_add()");
    let err = try_run(
        &mut sc,
        "bpy.ops.mesh.primitive_plane_add()\nprint('here')\n1 / 0",
    )
    .unwrap_err();
    assert!(
        err.contains("ZeroDivisionError") && err.contains("line 4: 1 / 0"),
        "{err}"
    );
    assert!(err.contains("here"), "{err}");
    assert_eq!(names(&sc), ["Cube"]);

    let err = try_run(&mut sc, "x = (").unwrap_err();
    assert!(
        err.contains("SyntaxError") && err.contains("line 2"),
        "{err}"
    );
}

#[test]
fn unsupported_geometry_is_an_error_not_a_guess() {
    for (src, what) in [
        (
            "bpy.ops.mesh.primitive_monkey_add()",
            "primitive_monkey_add",
        ),
        (
            "bpy.ops.mesh.primitive_cube_add()\nbpy.context.object.modifiers.new('s', 'SKIN')",
            "Skin modifier",
        ),
        ("bpy.data.metaballs.new('m')", "metaballs"),
        (
            "bpy.data.node_groups.new('g', 'GeometryNodeTree')",
            "node groups",
        ),
    ] {
        let err = try_run(&mut Scene::new(), src).unwrap_err();
        assert!(
            err.contains("not supported by Sculta") && err.contains(what),
            "{err}"
        );
    }
}

#[test]
fn settings_without_geometry_are_accepted() {
    let mut sc = Scene::new();
    run(
        &mut sc,
        r#"
s = bpy.context.scene
s.render.engine = 'CYCLES'
s.cycles.samples = 128
s.eevee.use_bloom = True
s.view_settings.view_transform = 'Filmic'
s.world = bpy.data.worlds.new("W")
s.world.use_nodes = True
s.world.node_tree.nodes["Background"].inputs[0].default_value = (0, 0, 0, 1)
bpy.ops.mesh.primitive_cube_add()
o = bpy.context.object
o.keyframe_insert(data_path="location", frame=1)
for area in bpy.context.screen.areas if bpy.context.screen else []:
    pass
bpy.ops.object.light_add(type='SUN')
bpy.context.object.data.energy = 3
"#,
    );
    assert_eq!(names(&sc), ["Cube"]);
}

#[test]
fn startup_objects_can_be_deleted_by_name() {
    let mut sc = Scene::new();
    run(
        &mut sc,
        r#"
bpy.data.objects.remove(bpy.data.objects["Cube"], do_unlink=True)
if "Light" in bpy.data.objects:
    bpy.data.objects["Light"].select_set(True)
bpy.ops.object.delete()
bpy.ops.mesh.primitive_uv_sphere_add()
"#,
    );
    assert_eq!(names(&sc), ["Sphere"]);
}

#[test]
fn files_round_trip_and_render() {
    let dir = temp_dir("files");
    let mut sc = Scene::new();
    run(
        &mut sc,
        &format!(
            r#"
import os
d = {}
bpy.ops.mesh.primitive_cube_add(size=2, location=(1, 2, 3))
bpy.ops.export_scene.gltf(filepath=os.path.join(d, "a.glb"))
bpy.ops.wm.obj_export(filepath=os.path.join(d, "a.obj"))
bpy.ops.wm.stl_export(filepath=os.path.join(d, "a.stl"))
bpy.ops.object.camera_add(location=(8, -8, 6))
cam = bpy.context.object
cam.rotation_euler = (-cam.location).to_track_quat('-Z', 'Y').to_euler()
bpy.context.scene.camera = cam
r = bpy.context.scene.render
r.resolution_x, r.resolution_y, r.filepath = 64, 48, os.path.join(d, "shot.png")
bpy.ops.render.render(write_still=True)
bpy.data.objects.remove(bpy.data.objects["Cube"])
for op, f in ((bpy.ops.import_scene.gltf, "a.glb"), (bpy.ops.wm.obj_import, "a.obj"), (bpy.ops.wm.stl_import, "a.stl")):
    op(filepath=os.path.join(d, f))
    o = bpy.context.object
    vs = [o.matrix_world @ v.co for v in o.data.vertices]
    print(f, [round(sum(v[i] for v in vs) / len(vs), 3) for i in range(3)])
"#,
            py(&dir)
        ),
    );
    assert_eq!(names(&sc).len(), 3);
    for n in names(&sc) {
        let inv = sc.get_invariants(&n).unwrap();
        assert!((inv.volume - 8.0).abs() < 1e-3, "{n}: {}", inv.volume);
        assert!(
            (inv.bbox_min[2] - 2.0).abs() < 1e-4,
            "{n}: {:?}",
            inv.bbox_min
        );
    }
    let png = std::fs::read(dir.join("shot.png")).unwrap();
    assert_eq!(&png[16..24], &[0, 0, 0, 64, 0, 0, 0, 48]);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn script_files_see_their_folder_and_arguments() {
    let dir = temp_dir("args");
    std::fs::write(dir.join("helper.py"), "SIZE = 3\n").unwrap();
    let file = dir.join("main.py");
    let args = ["--n".to_string(), "2".to_string()];
    let mut sc = Scene::new();
    let options = ScriptOptions {
        file: Some(&file),
        args: &args,
        persist: false,
    };
    let src = "import bpy, sys, helper\nif __name__ == '__main__':\n    a = sys.argv[sys.argv.index('--') + 1:]\n    print(a)\n    bpy.ops.mesh.primitive_cube_add(size=helper.SIZE)";
    let text = eval_blender_python(&mut sc, src, options).unwrap().text;
    assert!(text.contains("['--n', '2']"), "{text}");
    assert!((volume(&sc, "Cube") - 27.0).abs() < 1e-6);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn restricted_sessions_refuse_python() {
    let mut sc = Scene::new();
    sc.allow_fs_import = false;
    let err = try_run(&mut sc, "bpy.ops.mesh.primitive_cube_add()").unwrap_err();
    assert!(err.contains("restricted"), "{err}");
    let mut sc = Scene::new();
    sc.fs_import_root = Some(std::env::temp_dir());
    assert!(try_run(&mut sc, "pass").is_err());
}

#[test]
fn materials_and_smoothing_reach_the_part() {
    let mut sc = Scene::new();
    run(
        &mut sc,
        r#"
bpy.ops.mesh.primitive_cube_add()
o = bpy.context.object
for name, color in (("Red", (1, 0, 0, 1)), ("Half", (0.5, 0.5, 0.5, 1))):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    m.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = color
    o.data.materials.append(m)
o.data.polygons[0].material_index = 1
"#,
    );
    let part = sc.get_part("Cube").unwrap();
    assert_eq!(part.materials[0].name, "Red");
    // Blender colors are linear, Sculta's are display sRGB.
    assert!((f64::from(part.materials[1].color[0]) - 0.7354).abs() < 1e-3);
    assert_eq!(part.faces.iter().filter(|f| f.mat_id == 1).count(), 1);
}

#[test]
fn edit_mode_selection_follows_blender() {
    let text = run(
        &mut Scene::new(),
        r#"
import bmesh
def pick(mode):
    bpy.ops.mesh.primitive_cube_add()
    o = bpy.context.object
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.context.tool_settings.mesh_select_mode = [mode == m for m in ("VERT", "EDGE", "FACE")]
    bpy.ops.mesh.select_all(action='DESELECT')
    bm = bmesh.from_edit_mesh(o.data)
    for f in bm.faces:
        f.select = f.index in (0, 1, 2)
    bm.faces.ensure_lookup_table()
    bm.faces[1].select_set(False)
    print(mode, *("".join(str(int(x.select)) for x in s) for s in (bm.verts, bm.edges, bm.faces)))
    bpy.ops.object.mode_set(mode='OBJECT')
for m in ("VERT", "EDGE", "FACE"):
    pick(m)
"#,
    );
    // Recorded from Blender 5.2.
    for line in [
        "VERT 00000000 000000000000 101000",
        "EDGE",
        "FACE 11111111 111100111100 101000",
    ] {
        assert!(text.contains(line), "{text}");
    }
}

#[test]
fn a_script_can_register_and_call_its_own_operator() {
    let mut sc = Scene::new();
    let text = run(
        &mut sc,
        r#"
class MESH_OT_slab(bpy.types.Operator):
    bl_idname = "mesh.slab"
    bl_label = "Slab"
    size: bpy.props.FloatProperty(default=2.0)
    def execute(self, context):
        bpy.ops.mesh.primitive_cube_add(size=self.size)
        self.report({'INFO'}, "made")
        return {'FINISHED'}
bpy.utils.register_class(MESH_OT_slab)
print(bpy.ops.mesh.slab(), bpy.ops.mesh.slab(size=1))
"#,
    );
    assert!(
        text.contains("INFO: made") && text.contains("{'FINISHED'} {'FINISHED'}"),
        "{text}"
    );
    assert!(
        (volume(&sc, "Cube") - 8.0).abs() < 1e-6 && (volume(&sc, "Cube.001") - 1.0).abs() < 1e-6
    );
}

const OVERLAPPING: &str = r#"
bpy.ops.mesh.primitive_cube_add(size=2)
bpy.ops.mesh.primitive_cube_add(size=2, location=(1, 0.5, 0.3))
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.join()
"#;

#[test]
fn overlapping_and_open_meshes_are_warnings_not_errors() {
    let mut sc = Scene::new();
    let text = run(&mut sc, OVERLAPPING);
    assert!(text.starts_with("OK ["), "{text}");
    assert!(
        text.contains("overlapping/self-intersecting shells"),
        "{text}"
    );
    assert!(!text.contains("ERR"), "{text}");
    // Looking at the scene afterwards agrees with the run.
    let seen = sculta_bpy::observe(&sc);
    assert!(
        seen.ok && seen.text.starts_with("OK [") && seen.text.contains("WARN:"),
        "{}",
        seen.text
    );

    let text = run(&mut Scene::new(), "bpy.ops.mesh.primitive_plane_add()");
    assert!(text.starts_with("OK [") && text.contains("WARN:"), "{text}");

    let mut strict = Scene::new();
    strict.strict_manifold = true;
    let src = format!("import bpy\n{OVERLAPPING}");
    assert!(!eval_blender_python(&mut strict, &src, KEEP).is_ok_and(|o| o.ok));
}

/// Counts executed lines instead of time, so a busy machine cannot fail it: twice the objects may cost
/// about twice the work, never four times.
#[test]
fn work_grows_with_the_number_of_objects_not_its_square() {
    let text = run(
        &mut Scene::new(),
        r#"
import sys

def build(n):
    for i in range(n):
        me = bpy.data.meshes.new("p")
        me.from_pydata([(x + 9 * i, y, 0) for y in range(5) for x in range(5)], [],
                       [(5*y + x, 5*y + x + 1, 5*y + x + 6, 5*y + x + 5) for y in range(4) for x in range(4)])
        bpy.context.scene.collection.objects.link(bpy.data.objects.new("p", me))
    bpy.ops.object.select_all(action='SELECT')
    bpy.context.view_layer.objects.active = bpy.context.selected_objects[0]
    bpy.ops.object.duplicate()
    bpy.context.view_layer.objects.active = bpy.context.selected_objects[0]
    bpy.ops.object.join()
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=4, y_subdivisions=4)
    bpy.context.object.modifiers.new("A", 'ARRAY').count = n
    bpy.ops.object.modifier_apply(modifier="A")

def lines(n):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    count = 0
    def trace(frame, event, arg):
        nonlocal count
        count += event == "line"
        return trace
    sys.settrace(trace)
    try:
        build(n)
    finally:
        sys.settrace(None)
    return count

a, b = lines(30), lines(60)
print("growth %.2f" % (b / a))
"#,
    );
    let growth: f64 = text
        .split("growth ")
        .nth(1)
        .and_then(|t| t.split_whitespace().next())
        .and_then(|t| t.parse().ok())
        .unwrap_or_else(|| panic!("{text}"));
    assert!(growth < 2.6, "twice the objects took {growth}x the work");
}

#[test]
fn names_take_the_lowest_free_number() {
    let text = run(
        &mut Scene::new(),
        r#"
new = lambda n: bpy.data.objects.new(n, None)
a, b, c = new("p"), new("p"), new("p")
bpy.data.objects.remove(b)
d, e = new("p"), new("p.001")
c.name = "q"
f, g = new("p"), a.copy()
c.name = "q"
a.name = "p"
print(",".join(o.name for o in (a, c, d, e, f, g)))
"#,
    );
    assert!(text.contains("p,q,p.001,p.003,p.002,p.004"), "{text}");
}

#[test]
fn selection_survives_a_round_trip_through_bmesh() {
    let text = run(
        &mut Scene::new(),
        r#"
import bmesh
bpy.ops.mesh.primitive_cube_add()
me = bpy.context.object.data
bm = bmesh.new()
bm.from_mesh(me)
print("all", sum(v.select for v in bm.verts), sum(e.select for e in bm.edges), sum(f.select for f in bm.faces))
for s in (bm.faces, bm.edges, bm.verts):
    for x in s:
        x.select = False
bm.faces.ensure_lookup_table()
bm.faces[2].select = True
bm.to_mesh(me)
again = bmesh.new()
again.from_mesh(me)
print("one", [f.index for f in again.faces if f.select], sum(e.select for e in again.edges), sum(v.select for v in again.verts))
print("mesh", me.count_selected_items())
"#,
    );
    for want in ["all 8 12 6", "one [2] 4 4", "mesh (4, 4, 1)"] {
        assert!(text.contains(want), "{want}: {text}");
    }
}

/// Every operation of the mesh store against the Python version it replaces.
#[test]
fn stored_meshes_match_the_python_ones() {
    let text = run(
        &mut Scene::new(),
        r#"
import bmesh, math, random
from mathutils import Matrix

def lathe(n, rows, r):
    V, F = [], []
    for i in range(rows):
        rad = 0 if i in (0, rows - 1) else r.uniform(.2, 1)
        V += [(rad * math.cos(2 * math.pi * j / n), rad * math.sin(2 * math.pi * j / n), i * .3) for j in range(n)]
    for i in range(rows - 1):
        for j in range(n):
            k = (j + 1) % n
            q = (i * n + j, i * n + k, (i + 1) * n + k, (i + 1) * n + j)
            F.append(q[::-1] if r.random() < .3 else q)
    return V, F + [tuple(range(n))[::-1], tuple((rows - 1) * n + j for j in range(n))]

def steps(store, seed):
    bmesh.STORE, r = store, random.Random(seed)
    out = []
    keep = lambda what, g: out.append((what, g.copy()))
    me = bpy.data.meshes.new("a")
    V, F = lathe(5 + seed % 7, 3 + seed % 4, r)
    me.from_pydata(V, [], F)
    keep("from_pydata", me._geo())
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=(1e-5, .15, .4)[seed % 3])
    keep("weld", bm._geo())
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    keep("normals", bm._geo())
    bm.to_mesh(me)
    for i, p in enumerate(me.polygons):
        p.use_smooth, p.material_index = seed % 2 == 0, i % 3 if seed % 3 else 0
    o = bpy.data.objects.new("a", me)
    k = o.modifiers.new("s", 'SOLIDIFY')
    k.thickness, k.offset, k.use_even_offset, k.use_flip_normals = .1 * (-1) ** seed, seed % 3 - 1, seed % 5 == 0, seed % 4 == 0
    keep("solidify", o._evaluated_geo())
    o.modifiers.new("u", 'SUBSURF').levels = 1
    keep("subsurf", o._evaluated_geo())
    a = me._geo().transform(Matrix.Rotation(.3, 4, 'X') @ Matrix.Diagonal((-1, 1, 1, 1)))
    a.extend([o._evaluated_geo(), (me._geo(), [2, 0, 1])])
    keep("join", a)
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=3, radius=1.3)
    for v in bm.verts:
        v.co = v.co * (1 + .1 * math.sin(9 * v.co.x))
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.z < r.uniform(-.5, 0)], context='VERTS')
    keep("delete", bm._geo())
    bmesh.ops.rotate(bm, verts=bm.verts, matrix=Matrix.Rotation(.7, 3, 'Y'), cent=(1, 0, 2))
    bmesh.ops.scale(bm, verts=bm.verts, vec=(1, 2, .5))
    bmesh.ops.translate(bm, verts=bm.verts, vec=(1, 2, 3), space=Matrix.Rotation(.2, 4, 'Z'))
    bm.to_mesh(me)
    keep("move", me._geo())
    bmesh.STORE = True
    return out

bad = set()
for seed in range(24):
    for (what, a), (_, b) in zip(steps(False, seed), steps(True, seed)):
        assert a._r is None and b._r is not None, what
        same = (a.f, a.m, [*map(bool, a.s)], a.order(), sorted(a.loose)) == (b.f, b.m, b.s, b.order(), sorted(b.loose))
        near = len(a.v) == len(b.v) and all(abs(x - y) < 1e-13 for p, q in zip(a.v, b.v) for x, y in zip(p, q))
        lo, hi = a.bounds()
        if not (same and near):
            bad.add((what, seed, same, near))
print("differences", sorted(bad)[:8])
"#,
    );
    assert!(text.contains("differences []"), "{text}");
}

/// The point of the store: a denser mesh costs the script nothing extra, and questions do not pile up.
#[test]
fn whole_mesh_work_stays_out_of_python() {
    let text = run(
        &mut Scene::new(),
        r#"
import sys, bmesh
import _sculta as S

def build(objects, n):
    for i in range(objects):
        me = bpy.data.meshes.new("p")
        me.from_pydata([(x + 99 * i, y, 0) for y in range(n + 1) for x in range(n + 1)], [],
                       [((n+1)*y + x, (n+1)*y + x + 1, (n+1)*y + x + n + 2, (n+1)*y + x + n + 1)
                        for y in range(n) for x in range(n)])
        o = bpy.data.objects.new("p", me)
        bpy.context.scene.collection.objects.link(o)
        for bm in (bmesh.new(), bmesh.new()):
            bm.from_mesh(me)
            bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, 1))
            bm.to_mesh(me)
            bm.free()
        o.modifiers.new("s", 'SOLIDIFY').thickness = .1
    dg = bpy.context.evaluated_depsgraph_get()
    for o in list(bpy.context.scene.objects):
        o.data = bpy.data.meshes.new_from_object(o.evaluated_get(dg))
        o.modifiers.clear()
    bpy.ops.object.select_all(action='SELECT')
    bpy.context.view_layer.objects.active = bpy.context.selected_objects[0]
    bpy.ops.object.join()
    bpy.context.object.dimensions

def cost(objects, n):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    count, asked, ask = 0, [], S.ask
    def trace(frame, event, arg):
        nonlocal count
        if "sculta" not in frame.f_code.co_filename:
            return None  # the script's own lists do grow
        count += event == "line"
        return trace
    S.ask = lambda q: asked.append(ask(q)) or asked[-1]
    sys.settrace(trace)
    try:
        build(objects, n)
    finally:
        sys.settrace(None)
        S.ask = ask
    return count, len(asked), sum(map(len, asked))

one, dense, many = cost(20, 6), cost(20, 24), cost(40, 6)
print("denser %.2f objects %.2f questions %d %d bytes %d" % (dense[0] / one[0], many[0] / one[0], one[1], many[1], dense[2]))
"#,
    );
    let nums: Vec<f64> = text
        .lines()
        .find(|l| l.starts_with("denser "))
        .unwrap_or_else(|| panic!("{text}"))
        .split_whitespace()
        .filter_map(|w| w.parse().ok())
        .collect();
    assert!(
        nums[0] < 1.1,
        "16x the faces took {}x the Python work",
        nums[0]
    );
    assert!(
        nums[1] < 2.3,
        "twice the objects took {}x the work",
        nums[1]
    );
    assert!(
        nums[2] <= 60.0 && nums[3] <= 120.0,
        "too many questions: {text}"
    );
    assert!(nums[4] < 5_000.0, "meshes were copied back: {text}");
}

#[test]
fn vertices_a_script_holds_stay_valid() {
    let text = run(
        &mut Scene::new(),
        r#"
import bmesh
bm = bmesh.new()
made = bmesh.ops.create_icosphere(bm, subdivisions=2, radius=1)
bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, 5))
first = made["verts"][0]
print("moved", len(made["verts"]), round(first.co.z, 3))
held, co = bm.verts[0], bm.verts[0].co
bmesh.ops.scale(bm, verts=bm.verts, vec=(2, 2, 2))
print("held", held is first, round(held.co.z, 3), round(co.z, 3))
top = max(bm.verts, key=lambda v: v.co.z)
bmesh.ops.delete(bm, geom=[held], context='VERTS')
print("gone", held.is_valid, top.is_valid, len(bm.verts), len(top.link_edges), top in bm.verts)
bm.verts.new((0, 0, 0))
print("grown", len(bm.verts), len(bm.faces), len(bm.edges))

me = bpy.data.meshes.new("m")
me.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
p, v = me.polygons[0], me.vertices[2]
v.co.z = 4
print("mesh", tuple(p.vertices), p.loop_start, round(p.normal.z, 2), max(w.co.z for w in me.copy().vertices))
p.flip()
print("flip", tuple(me.copy().polygons[0].vertices), len(me.edges))
o = bpy.data.objects.new("m", me)
o.modifiers.new("Deep", 'SUBSURF').levels = 11
bpy.context.scene.collection.objects.link(o)
try:
    me.from_pydata([(x, y, 0) for y in range(31) for x in range(31)], [],
                   [(31*y + x, 31*y + x + 1, 31*y + x + 32, 31*y + x + 31) for y in range(30) for x in range(30)])
    o.dimensions
except RuntimeError as e:
    print("error", e)
bpy.data.objects.remove(o)
"#,
    );
    for want in [
        "moved 42 4.0",
        "held True 8.0 8.0",
        "gone False True 41 5 True",
        "grown 42 75 115",
        "mesh (0, 1, 2, 3) 0",
        "flip (3, 2, 1, 0) 4",
        "error Subsurf modifier 'Deep' on 'm': subdivision would make",
    ] {
        assert!(text.contains(want), "{want}: {text}");
    }
}

#[test]
fn rays_and_nearest_points_search_the_evaluated_mesh() {
    run(
        &mut Scene::new(),
        r#"
from mathutils import Vector
from mathutils.bvhtree import BVHTree
bpy.ops.mesh.primitive_cube_add(size=2, location=(3, 0, 0))
o = bpy.context.object
o.modifiers.new("A", 'ARRAY').count = 2
bpy.context.view_layer.update()
dg = bpy.context.evaluated_depsgraph_get()
s = bpy.context.scene

hit, at, n, face, who, m = s.ray_cast(dg, (5, 0, 9), (0, 0, -1))
assert hit and who is o and at == Vector((5, 0, 1)) and n == Vector((0, 0, 1)), (at, n)
assert not s.ray_cast(dg, (5, 0, 9), (0, 0, -1), distance=7)[0]
assert o.ray_cast((0, 0, 9), (0, 0, -1))[1] == Vector((0, 0, 1))
assert o.ray_cast((0, 9, 9), (0, 0, -1)) == (False, Vector(), Vector(), -1)

tree = BVHTree.FromObject(o, dg)
assert tree.find_nearest((0, 0, 4))[3] == 3
assert tree.ray_cast((0, 0, 4), (0, 0, 1)) == (None, None, None, None)
assert BVHTree.FromPolygons([], []).find_nearest((0, 0, 0)) == (None, None, None, None)

# Moves are seen after the next update, as in Blender.
o.location.x = 100
bpy.context.view_layer.update()
assert not s.ray_cast(dg, (5, 0, 9), (0, 0, -1))[0]
"#,
    );
}

#[test]
fn shape_keys_shape_the_part_and_guard_its_modifiers() {
    let mut sc = Scene::new();
    run(
        &mut sc,
        r#"
bpy.ops.mesh.primitive_cube_add(size=2)
o = bpy.context.object
o.shape_key_add(name="Basis")
k = o.shape_key_add(name="Long")
for p in k.data:
    p.co.x *= 2
k.value = 0.5
"#,
    );
    assert!((volume(&sc, "Cube") - 12.0).abs() < 1e-9);

    // Keys stay live between calls.
    run(
        &mut sc,
        "bpy.data.objects['Cube'].data.shape_keys.key_blocks['Long'].value = 1",
    );
    assert!((volume(&sc, "Cube") - 16.0).abs() < 1e-9);
    let err = try_run(
        &mut sc,
        "o = bpy.data.objects['Cube']\nbpy.context.view_layer.objects.active = o\no.modifiers.new('S', 'SUBSURF')\nbpy.ops.object.modifier_apply(modifier='S')",
    )
    .unwrap_err();
    assert!(err.contains("shape keys"), "{err}");
}

#[test]
fn vertex_weights_drive_modifiers_until_the_vertices_change() {
    let mut sc = Scene::new();
    let make = r#"
import bmesh
bpy.ops.mesh.primitive_cube_add(size=2)
o = bpy.context.object
g = o.vertex_groups.new(name="top")
g.add([v.index for v in o.data.vertices if v.co.z > 0], 0.5, 'REPLACE')
bm = bmesh.new()
bm.from_mesh(o.data)
"#;
    let text = run(
        &mut sc,
        &format!(
            "{make}bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, 1))
bm.to_mesh(o.data)
assert g.weight(7) == 0.5
m = o.modifiers.new('D', 'DISPLACE')
m.direction, m.mid_level, m.vertex_group = 'Z', 0, 'top'
"
        ),
    );
    assert!(!text.contains("dropped"), "{text}");
    assert!((volume(&sc, "Cube") - 10.0).abs() < 1e-9);

    let text = run(
        &mut Scene::new(),
        &format!(
            "{make}bmesh.ops.subdivide_edges(bm, edges=bm.edges, cuts=1, use_grid_fill=True)
bm.to_mesh(o.data)
assert not any(len(v.groups) for v in o.data.vertices)
"
        ),
    );
    assert!(text.contains("dropped"), "{text}");
}

#[test]
fn editing_a_matrix_in_place_moves_the_object() {
    let mut sc = Scene::new();
    run(
        &mut sc,
        r#"
bpy.ops.mesh.primitive_cube_add(size=2, location=(5, 0, 0))
bpy.context.object.matrix_world.translation.x += 1
"#,
    );
    let inv = sc.get_invariants("Cube").unwrap();
    assert!((inv.bbox_max[0] - 7.0).abs() < 1e-9);
}

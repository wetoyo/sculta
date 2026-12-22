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
    assert!(text.contains("overlapping/self-intersecting shells"), "{text}");
    assert!(!text.contains("ERR"), "{text}");
    // Looking at the scene afterwards agrees with the run.
    let seen = sculta_bpy::observe(&sc);
    assert!(seen.ok && seen.text.starts_with("OK [") && seen.text.contains("WARN:"), "{}", seen.text);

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

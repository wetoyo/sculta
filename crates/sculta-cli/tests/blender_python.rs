//! `sculta eval` on Blender Python, and the comparison with results recorded from Blender itself.

#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

use std::path::Path;
use std::process::{Command, Output};

fn sculta(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_sculta"))
        .args(args)
        .output()
        .unwrap()
}

#[test]
fn geometry_matches_blender() {
    let run = Path::new(env!("CARGO_MANIFEST_DIR")).join("../sculta-bpy/tests/parity/run.py");
    let names: &[&str] = if cfg!(windows) {
        &["python"]
    } else {
        &["python3", "python"]
    };
    let out = names
        .iter()
        .find_map(|py| {
            Command::new(py)
                .arg(&run)
                .arg(env!("CARGO_BIN_EXE_sculta"))
                .output()
                .ok()
        })
        .expect("Python 3.8+ is needed to test Blender Python");
    let text = String::from_utf8_lossy(&out.stdout);
    assert!(
        out.status.success(),
        "{text}{}",
        String::from_utf8_lossy(&out.stderr)
    );
}

#[test]
fn py_files_take_arguments_and_export_every_object() {
    let dir = std::env::temp_dir().join(format!("sculta-cli-bpy-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let (script, glb) = (dir.join("s.py"), dir.join("o.glb"));
    std::fs::write(
        &script,
        "import bpy, sys\nfor i in range(int(sys.argv[-1])):\n    bpy.ops.mesh.primitive_plane_add(location=(i * 3, 0, 0))\n",
    )
    .unwrap();
    let (script, glb) = (script.to_str().unwrap(), glb.to_str().unwrap());
    let out = sculta(&["eval", "--out", glb, script, "--", "2"]);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let bytes = String::from_utf8_lossy(&std::fs::read(glb).unwrap()).into_owned();
    assert!(bytes.contains("\"Plane\"") && bytes.contains("\"Plane.001\""));

    // Open meshes pass by default; --strict restores the usual check.
    let out = sculta(&["eval", "--strict", script, "--", "1"]);
    assert!(!out.status.success());
    std::fs::remove_dir_all(dir).unwrap();
}

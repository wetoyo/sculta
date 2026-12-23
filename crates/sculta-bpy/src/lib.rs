//! sculta-bpy: run Blender Python (`bpy`, `bmesh`, `mathutils`) scripts on the Sculta kernel.
//!
//! The script runs in a real Python interpreter against the modules in `python/`, which are embedded in
//! the binary and sent over the child's stdin (nothing is written to disk). Those modules hold the scene.
//! Meshes live here in a [`store::Store`]: Python queues binary commands and passes ids around, and only
//! copies a mesh over when the script looks inside it. Booleans, bevels, import, export and rendering are
//! JSON requests. The finished objects are committed to the [`Scene`] as ordinary parts in one transaction.

mod geometry;
mod process;
mod search;
mod store;
mod wire;

use process::{Python, Request};
use sculta_core::mesh::Pivot;
use sculta_core::{Observation, PolyMesh, Scene, SceneError};
use sculta_lang::LangError;
use serde_json::{json, Value};
use std::path::Path;
use std::time::Instant;
use store::Store;
use wire::{WireMesh, WireObject};

pub use sculta_lang::is_blender_python;

/// Scene asset that carries transforms, materials and hidden objects from one eval to the next.
/// Living in the scene, it is dropped with it by `tx reset`.
const STATE_ASSET: &str = "__bpy_state__";

/// Text printed by the script and repeated in the observation is cut to this many bytes.
const MAX_PRINT_BYTES: usize = 16_000;

/// How to run a script.
#[derive(Debug, Clone, Copy, Default)]
pub struct ScriptOptions<'a> {
    /// Becomes `__file__`; its folder is importable.
    pub file: Option<&'a Path>,
    /// Follows `--` in `sys.argv`.
    pub args: &'a [String],
    /// Remember transforms, modifiers and hidden objects for the next script on this scene.
    pub persist: bool,
}

/// Run a Blender Python script and commit its visible objects to `scene`.
///
/// Whether open meshes are refused follows `scene.strict_manifold`; callers default it to `false` here,
/// because planes, curves and other open surfaces are normal in Blender scripts.
///
/// # Errors
/// Returns the Python traceback, an unsupported-feature message, or an invariant violation. The scene is
/// left as it was; files the script already exported stay on disk, as they would in Blender.
pub fn eval_blender_python(
    scene: &mut Scene,
    src: &str,
    options: ScriptOptions<'_>,
) -> Result<Observation, LangError> {
    if !scene.allow_fs_import
        || scene.fs_import_root.is_some()
        || !scene.fs_import_roots().is_empty()
    {
        return Err(LangError::Message(
            "Blender Python is disabled while file access is restricted (--root, --no-fs, --fs-root): \
             a Python script can open any file. Use Sculta-Pipe, or remove the restriction"
                .into(),
        ));
    }
    if std::env::var("SCULTA_BPY").is_ok_and(|v| v.trim() == "0") {
        return Err(LangError::Message(
            "Blender Python is turned off (SCULTA_BPY=0)".into(),
        ));
    }
    let src = src.strip_prefix('\u{feff}').unwrap_or(src);
    let t0 = Instant::now();
    let prev = scene.invariants_map();
    let (state, printed) = scene.with_transaction(|sc| {
        sc.require_unperturbed_session()
            .map_err(|e| LangError::from_scene("bpy", e))?;
        sc.take_notes();
        sc.take_warnings();
        run_script(sc, src, options)
    })?;
    if options.persist {
        let parts = part_fingerprints(scene);
        scene.insert_asset(
            STATE_ASSET,
            json!({ "pickle": state, "parts": parts })
                .to_string()
                .into_bytes(),
        );
    }
    let obs = scene.observe(t0.elapsed().as_secs_f64() * 1000.0, Some(&prev));
    let mut obs = defects_are_warnings(scene, obs);
    scene.take_notes();
    scene.take_warnings();
    let printed = printed.trim_end();
    if !printed.is_empty() {
        obs.text.push_str("\nprint:\n");
        obs.text.push_str(printed);
    }
    Ok(obs)
}

/// [`Scene::observe`] between evals, treating a scene last changed by Blender Python as
/// [`eval_blender_python`] does.
pub fn observe(scene: &Scene) -> Observation {
    let obs = scene.observe(0.0, None);
    if scene.assets.contains_key(STATE_ASSET) {
        defects_are_warnings(scene, obs)
    } else {
        obs
    }
}

/// Open and overlapping meshes are normal in Blender scripts. Unless strict checks are on they do not
/// fail the run, so they stay warnings under an `OK` header.
fn defects_are_warnings(scene: &Scene, mut obs: Observation) -> Observation {
    if !obs.ok && !scene.strict_manifold {
        obs.ok = true;
        if let Some(rest) = obs.text.strip_prefix("ERR ") {
            obs.text = format!("OK {rest}");
        }
    }
    obs
}

fn fingerprint(mesh: &PolyMesh) -> String {
    format!("{:032x}", mesh.geometry_fingerprint())
}

/// Lets the next script tell which of its objects were edited outside Blender Python meanwhile.
fn part_fingerprints(scene: &Scene) -> serde_json::Map<String, Value> {
    scene
        .part_names()
        .into_iter()
        .filter_map(|n| {
            let fp = fingerprint(scene.get_part(&n).ok()?);
            Some((n, Value::String(fp)))
        })
        .collect()
}

fn run_script(
    scene: &mut Scene,
    src: &str,
    options: ScriptOptions<'_>,
) -> Result<(String, String), LangError> {
    let state: Option<Value> = scene
        .assets
        .get(STATE_ASSET)
        .and_then(|b| serde_json::from_slice(b).ok())
        .filter(|s: &Value| s["pickle"].as_str().is_some_and(|p| !p.is_empty()));
    let file = options.file.map(|p| {
        std::path::absolute(p)
            .unwrap_or_else(|_| p.to_path_buf())
            .to_string_lossy()
            .into_owned()
    });
    let mut py = Python::start(&json!({
        "script": src,
        "file": file,
        "args": options.args,
        "parts": part_fingerprints(scene),
        "state": state,
        "persist": options.persist,
    }))?;

    let mut store = Store::default();
    loop {
        let req = match py.next_request()? {
            Request::Json(req) => req,
            Request::Mesh { stream, asks } => {
                if let Some(answer) = store.run(&stream, asks) {
                    py.answer(&answer)?;
                }
                continue;
            }
        };
        let op = req["op"].as_str().unwrap_or("").to_string();
        match op.as_str() {
            "finish" => {
                py.exit();
                let printed = clip_text(req["printed"].as_str().unwrap_or(""));
                store.check().map_err(LangError::Message)?;
                commit(scene, &store, &req)?;
                return Ok((req["state"].as_str().unwrap_or("").to_string(), printed));
            }
            "error" => {
                py.exit();
                let mut msg = format!("bpy: {}", req["error"].as_str().unwrap_or("script failed"));
                let printed = clip_text(req["printed"].as_str().unwrap_or(""));
                if !printed.trim().is_empty() {
                    msg.push_str("\nprint:\n");
                    msg.push_str(printed.trim_end());
                }
                return Err(LangError::Message(msg));
            }
            _ => {
                let done = store
                    .check()
                    .and_then(|()| geometry::handle(scene, &store, &op, req));
                let reply = match done {
                    Ok(v) => json!({ "ok": v }),
                    Err(e) => json!({ "err": e }),
                };
                py.reply(&reply)?;
            }
        }
    }
}

/// Keep the end of long output: that is where a script reports its result.
fn clip_text(text: &str) -> String {
    if text.len() <= MAX_PRINT_BYTES {
        return text.to_string();
    }
    let mut start = text.len() - MAX_PRINT_BYTES;
    while !text.is_char_boundary(start) {
        start += 1;
    }
    format!("... ({start} bytes cut)\n{}", &text[start..])
}

fn commit(scene: &mut Scene, store: &Store, req: &Value) -> Result<(), LangError> {
    let objects: Vec<WireObject> = serde_json::from_value(req["objects"].clone())
        .map_err(|e| LangError::Message(format!("bpy: bad object payload: {e}")))?;
    for name in scene.part_names() {
        // Instance sets made with inst() have no Blender counterpart and are left alone.
        if scene.get_part(&name).is_ok() && !objects.iter().any(|o| o.name == name) {
            scene
                .remove_part(&name)
                .map_err(|e| LangError::from_scene("bpy", e))?;
        }
    }
    for obj in objects {
        if obj.keep {
            continue; // made in Sculta-Pipe and not touched by this script
        }
        let name = obj.name.clone();
        let mesh = obj.into_mesh(store).map_err(LangError::Message)?;
        if scene.get_part(&name).is_ok_and(|old| same_part(old, &mesh)) {
            continue;
        }
        scene
            .set_part(name.clone(), mesh)
            .map_err(|e| LangError::from_scene(format!("bpy object '{name}'"), e))?;
    }
    for w in req["warnings"].as_array().into_iter().flatten() {
        scene.push_warning(w.as_str().unwrap_or_default());
    }
    Ok(())
}

fn same_part(old: &PolyMesh, new: &PolyMesh) -> bool {
    old.geometry_fingerprint() == new.geometry_fingerprint()
        && old.materials == new.materials
        && old.pivot == new.pivot
        && old.smooth_angle_deg == new.smooth_angle_deg
        && old.smooth_spans() == new.smooth_spans()
        && old
            .faces
            .iter()
            .zip(&new.faces)
            .all(|(a, b)| a.mat_id == b.mat_id && a.uvs == b.uvs)
}

/// Build a throwaway scene from script objects, for exports and renders the script asks for itself.
fn temp_scene(
    unit: sculta_core::Unit,
    store: &Store,
    objects: Vec<WireObject>,
) -> Result<Scene, String> {
    let mut tmp = Scene::new();
    tmp.unit = unit;
    for obj in objects {
        let name = obj.name.clone();
        tmp.set_part(name, obj.into_mesh(store)?)
            .map_err(|e: SceneError| e.to_string())?;
    }
    Ok(tmp)
}

fn pivot_from(origin: Option<[f64; 3]>) -> Option<Pivot> {
    origin
        .filter(|o| o.iter().any(|c| c.abs() > 1e-12))
        .map(Pivot::Point)
}

/// Part geometry in the form the Python side expects.
fn part_payload(mesh: &PolyMesh) -> Value {
    json!({
        "mesh": WireMesh::from_poly(mesh, |mat| mat),
        "mats": mesh.materials,
        "smooth": mesh.has_any_smooth(),
    })
}

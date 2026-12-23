//! Kernel operations requested by the running script.

use crate::store::Store;
use crate::wire::{WireMesh, WireObject};
use crate::{part_payload, temp_scene};
use sculta_core::boolean::{boolean_op, tool_nudge_warning, with_tool_nudge_report, BoolOp};
use sculta_core::convert::{self, ConvertOptions, Format, LoadedConversion, UpAxis};
use sculta_core::math::Vec3;
use sculta_core::ops::{bevel_edge_pairs_profiled, bevel_vertices_profile, BevelMeasure};
use sculta_core::render::{render_camera_png_bytes, Camera};
use sculta_core::{PolyMesh, Scene};
use serde::de::DeserializeOwned;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};

fn take<T: DeserializeOwned>(req: &mut Value, key: &str) -> Result<T, String> {
    serde_json::from_value(req[key].take()).map_err(|e| format!("{key}: {e}"))
}

fn take_mesh(req: &mut Value, key: &str) -> Result<PolyMesh, String> {
    take::<WireMesh>(req, key)?.to_poly()
}

fn reply(mesh: &PolyMesh) -> Value {
    json!(WireMesh::from_op(mesh))
}

pub fn handle(scene: &Scene, store: &Store, op: &str, mut req: Value) -> Result<Value, String> {
    let req = &mut req;
    match op {
        "part" => {
            let name: String = take(req, "name")?;
            let mesh = scene.get_part(&name).map_err(|e| e.to_string())?;
            Ok(part_payload(mesh))
        }
        "bool" => {
            let a = take_mesh(req, "a")?;
            let b = take_mesh(req, "b")?;
            let kind = match req["kind"].as_str() {
                Some("UNION") => BoolOp::Union,
                Some("INTERSECT") => BoolOp::Intersect,
                _ => BoolOp::Difference,
            };
            let (mesh, nudges) = with_tool_nudge_report(|| boolean_op(&a, &b, kind, None, 1))?;
            let mut out = reply(&mesh);
            out["warn"] = json!(tool_nudge_warning(&nudges));
            Ok(out)
        }
        "bevel" => {
            let mesh = take_mesh(req, "mesh")?;
            let width: f64 = take(req, "width")?;
            let segs: usize = take(req, "segments")?;
            let shape: f64 = take(req, "profile")?;
            let clamp = take::<bool>(req, "clamp")?.then_some(1e-3);
            let measure = match req["measure"].as_str() {
                Some("WIDTH") => BevelMeasure::Width,
                Some("DEPTH") => BevelMeasure::Depth,
                Some("PERCENT") => BevelMeasure::Percent,
                _ => BevelMeasure::Offset,
            };
            if take::<bool>(req, "vertices")? {
                let verts: Vec<usize> = take(req, "elems")?;
                let shape = shape.min(0.99);
                bevel_vertices_profile(&mesh, &verts, width, measure, clamp, segs, shape, 1)
                    .map(|r| reply(&r.mesh))
            } else {
                let edges: Vec<(usize, usize)> = take(req, "elems")?;
                bevel_edge_pairs_profiled(&mesh, &edges, width, measure, segs, shape, clamp, 1)
                    .map(|(m, _)| reply(&m))
            }
        }
        "decimate" => {
            let ratio: f64 = take(req, "ratio")?;
            sculta_core::ops::decimate_mesh(&take_mesh(req, "mesh")?, ratio, None, 1)
                .map(|m| reply(&m))
        }
        "remesh" => {
            let voxel: f64 = take(req, "voxel")?;
            sculta_core::remesh::remesh_voxel(&take_mesh(req, "mesh")?, voxel, 1).map(|m| reply(&m))
        }
        "subsurf" => {
            let mesh: WireMesh = take(req, "mesh")?;
            let levels: usize = take(req, "levels")?;
            let creases: Vec<(usize, usize, f64)> = take(req, "creases")?;
            let simple: bool = take(req, "simple")?;
            let limit: bool = take(req, "limit")?;
            subdivide(mesh, levels, &creases, simple, limit).map(|m| json!(m))
        }
        "text" => {
            let text: String = take(req, "text")?;
            sculta_core::primitives::make_text_3d(
                &text,
                take(req, "height")?,
                take(req, "depth")?,
                1,
            )
            .map(|m| reply(&m))
        }
        "extrude2d" => {
            let outer: Vec<(f64, f64)> = take(req, "outer")?;
            let holes: Vec<Vec<(f64, f64)>> = take(req, "holes")?;
            let (z0, z1) = (take(req, "z0")?, take(req, "z1")?);
            sculta_core::curves::make_extrude_2d_with_holes(&outer, &holes, z0, z1, 1)
                .map(|m| reply(&m))
        }
        "import" => import(
            &PathBuf::from(take::<String>(req, "path")?),
            req["yup"].as_bool(),
        ),
        "export" => {
            let path = PathBuf::from(take::<String>(req, "path")?);
            let yup = req["yup"].as_bool();
            let tmp = temp_scene(scene.unit, store, take(req, "objects")?)?;
            make_parent(&path)?;
            match yup {
                Some(yup) => {
                    let opts = ConvertOptions {
                        to_up: if yup { UpAxis::YUp } else { UpAxis::ZUp },
                        ..ConvertOptions::default()
                    };
                    let loaded = LoadedConversion::from_scene(tmp, "bpy", &opts)
                        .map_err(|e| e.to_string())?;
                    convert::export_loaded_to_file(&loaded, &path, None, &opts)
                        .map_err(|e| e.to_string())?;
                }
                None => {
                    tmp.export_scene_path(&path).map_err(|e| e.to_string())?;
                }
            }
            Ok(Value::Null)
        }
        "render" => {
            let path = PathBuf::from(take::<String>(req, "path")?);
            let objects: Vec<WireObject> = take(req, "objects")?;
            let tmp = temp_scene(scene.unit, store, objects)?;
            make_parent(&path)?;
            let camera: Option<Camera> = take(req, "camera")?;
            match camera {
                Some(cam) => {
                    let mesh = tmp.merged_scene_mesh().map_err(|e| e.to_string())?;
                    let png = render_camera_png_bytes(&mesh, &cam)?;
                    std::fs::write(&path, png)
                        .map_err(|e| format!("write {}: {e}", path.display()))?;
                }
                None => tmp
                    .render_preview_scene_view(&path, 768, "iso")
                    .map_err(|e| e.to_string())?,
            }
            Ok(Value::Null)
        }
        other => Err(format!("unknown kernel request '{other}'")),
    }
}

fn make_parent(path: &Path) -> Result<(), String> {
    match path.parent().filter(|p| !p.as_os_str().is_empty()) {
        Some(dir) => {
            std::fs::create_dir_all(dir).map_err(|e| format!("create {}: {e}", dir.display()))
        }
        None => Ok(()),
    }
}

fn import(path: &Path, yup: Option<bool>) -> Result<Value, String> {
    let opts = ConvertOptions {
        from_up: match yup {
            Some(true) => UpAxis::YUp,
            Some(false) => UpAxis::ZUp,
            None => UpAxis::Auto,
        },
        // Blender units are metres whatever the file declares.
        to_unit: Some(sculta_core::Unit::Meter),
        ..ConvertOptions::default()
    };
    let format = Format::from_path(path).map_err(|e| e.to_string())?;
    let loaded =
        convert::load_scene_from_file(path, Some(format), &opts).map_err(|e| e.to_string())?;
    let parts: Vec<Value> = loaded
        .scene
        .placed_nodes()
        .map(|n| {
            let mut part = part_payload(&n.world_mesh());
            part["name"] = json!(n.name);
            part
        })
        .collect();
    Ok(json!({ "parts": parts, "warnings": loaded.warnings }))
}

type Edge = (usize, usize);

fn key(a: usize, b: usize) -> Edge {
    (a.min(b), a.max(b))
}

/// Catmull-Clark on open or closed meshes with semi-sharp creases, following OpenSubdiv's vertex rules as
/// Blender does (kernel `subsurf` handles closed solids only). `limit` moves vertices to the limit surface.
pub fn subdivide(
    mesh: WireMesh,
    levels: usize,
    creases: &[(usize, usize, f64)],
    simple: bool,
    limit: bool,
) -> Result<WireMesh, String> {
    let mut m = mesh;
    m.m.resize(m.f.len(), 0);
    let mut verts: Vec<Vec3> =
        m.v.chunks_exact(3)
            .map(|c| Vec3::new(c[0], c[1], c[2]))
            .collect();
    // Blender maps crease 0..1 to OpenSubdiv sharpness crease^2 * 10.
    let mut sharp: HashMap<Edge, f64> = creases
        .iter()
        .map(|&(a, b, c)| {
            (
                key(a, b),
                if c >= 1.0 {
                    f64::INFINITY
                } else {
                    c * c * 10.0
                },
            )
        })
        .collect();
    for _ in 0..levels.min(6) {
        let corners: usize = m.f.iter().map(Vec::len).sum();
        if corners > 200_000 {
            return Err(format!(
                "subdivision would make {corners} faces, over the 200000 limit; lower the levels"
            ));
        }
        (m, verts, sharp) = subdivide_once(&m, &verts, &sharp, simple);
    }
    if limit && !simple && levels > 0 {
        verts = limit_positions(&m, &verts, &sharp);
    }
    m.v = verts.iter().flat_map(|p| [p.x, p.y, p.z]).collect();
    Ok(m)
}

struct Rings {
    /// Edge -> faces using it.
    edges: HashMap<Edge, Vec<usize>>,
    /// Edges in first-use order, so output is deterministic.
    order: Vec<Edge>,
    vert_edges: Vec<Vec<Edge>>,
    vert_faces: Vec<Vec<usize>>,
}

fn rings(m: &WireMesh, nverts: usize) -> Rings {
    let mut r = Rings {
        edges: HashMap::new(),
        order: Vec::new(),
        vert_edges: vec![Vec::new(); nverts],
        vert_faces: vec![Vec::new(); nverts],
    };
    for (fi, f) in m.f.iter().enumerate() {
        for (i, &a) in f.iter().enumerate() {
            let e = key(a, f[(i + 1) % f.len()]);
            r.vert_faces[a].push(fi);
            let users = r.edges.entry(e).or_default();
            if users.is_empty() {
                r.order.push(e);
                r.vert_edges[e.0].push(e);
                r.vert_edges[e.1].push(e);
            }
            users.push(fi);
        }
    }
    r
}

fn other(e: Edge, v: usize) -> usize {
    if e.0 == v {
        e.1
    } else {
        e.0
    }
}

fn subdivide_once(
    m: &WireMesh,
    verts: &[Vec3],
    sharp: &HashMap<Edge, f64>,
    simple: bool,
) -> (WireMesh, Vec<Vec3>, HashMap<Edge, f64>) {
    let r = rings(m, verts.len());
    let sharpness = |e: Edge| -> f64 {
        if r.edges[&e].len() != 2 {
            f64::INFINITY
        } else {
            sharp.get(&e).copied().unwrap_or(0.0)
        }
    };
    let centers: Vec<Vec3> =
        m.f.iter()
            .map(|f| f.iter().fold(Vec3::ZERO, |s, &v| s + verts[v]) * (1.0 / f.len() as f64))
            .collect();

    let mut out: Vec<Vec3> = Vec::with_capacity(verts.len() + r.order.len() + m.f.len());
    for (vi, &p) in verts.iter().enumerate() {
        let es = &r.vert_edges[vi];
        if simple || es.is_empty() {
            out.push(p);
            continue;
        }
        let sharp_es: Vec<(Edge, f64)> = es
            .iter()
            .map(|&e| (e, sharpness(e)))
            .filter(|(_, s)| *s > 0.0)
            .collect();
        let n = es.len() as f64;
        let smooth = || {
            let fsum = r.vert_faces[vi]
                .iter()
                .fold(Vec3::ZERO, |s, &f| s + centers[f]);
            let esum = es.iter().fold(Vec3::ZERO, |s, &e| s + verts[other(e, vi)]);
            p * ((n - 2.0) / n) + (esum + fsum) * (1.0 / (n * n))
        };
        let crease = |es: &[(Edge, f64)]| {
            p * 0.75 + (verts[other(es[0].0, vi)] + verts[other(es[1].0, vi)]) * 0.125
        };
        // A lone face's corner on an open boundary is kept only with crease >= 3 rules; Blender smooths it.
        out.push(match sharp_es.len() {
            0 | 1 => smooth(),
            count => {
                let rule = if count == 2 { crease(&sharp_es) } else { p };
                let avg = sharp_es.iter().map(|(_, s)| s.min(1e6)).sum::<f64>() / count as f64;
                let t = avg.min(1.0);
                if t >= 1.0 {
                    rule
                } else {
                    rule * t + smooth() * (1.0 - t)
                }
            }
        });
    }
    let mut child_sharp = HashMap::new();
    let mut edge_vert: HashMap<Edge, usize> = HashMap::with_capacity(r.order.len());
    for &e in &r.order {
        let mid = (verts[e.0] + verts[e.1]) * 0.5;
        let s = sharpness(e);
        let id = out.len();
        out.push(if simple || s >= 1.0 {
            mid
        } else {
            let fs = &r.edges[&e];
            let smooth = (verts[e.0] + verts[e.1] + centers[fs[0]] + centers[fs[1]]) * 0.25;
            mid * s + smooth * (1.0 - s)
        });
        edge_vert.insert(e, id);
        if s > 1.0 {
            child_sharp.insert(key(e.0, id), s - 1.0);
            child_sharp.insert(key(e.1, id), s - 1.0);
        }
    }
    let first_center = out.len();
    out.extend_from_slice(&centers);

    let mut next = WireMesh::default();
    for (fi, f) in m.f.iter().enumerate() {
        for (i, &v) in f.iter().enumerate() {
            let after = edge_vert[&key(v, f[(i + 1) % f.len()])];
            let before = edge_vert[&key(f[(i + f.len() - 1) % f.len()], v)];
            let mut quad = vec![v, after, first_center + fi, before];
            if f.len() == 4 {
                // Keep the parent's orientation, so every quad splits along the same diagonal.
                quad.rotate_right(i);
            }
            next.f.push(quad);
            next.m.push(m.m[fi]);
        }
    }
    (next, out, child_sharp)
}

/// Limit positions on the all-quad refined mesh.
fn limit_positions(m: &WireMesh, verts: &[Vec3], sharp: &HashMap<Edge, f64>) -> Vec<Vec3> {
    let r = rings(m, verts.len());
    verts
        .iter()
        .enumerate()
        .map(|(vi, &p)| {
            let es = &r.vert_edges[vi];
            let sharp_es: Vec<Edge> = es
                .iter()
                .copied()
                .filter(|e| r.edges[e].len() != 2 || sharp.get(e).copied().unwrap_or(0.0) >= 1.0)
                .collect();
            match sharp_es.len() {
                _ if es.is_empty() => p,
                0 | 1 => {
                    let n = es.len() as f64;
                    let esum = es.iter().fold(Vec3::ZERO, |s, &e| s + verts[other(e, vi)]);
                    let dsum = r.vert_faces[vi].iter().fold(Vec3::ZERO, |s, &fi| {
                        let f = &m.f[fi];
                        let at = f.iter().position(|&x| x == vi).unwrap_or(0);
                        s + verts[f[(at + 2) % f.len()]]
                    });
                    (p * (n * n) + esum * 4.0 + dsum) * (1.0 / (n * (n + 5.0)))
                }
                2 => {
                    (p * 4.0 + verts[other(sharp_es[0], vi)] + verts[other(sharp_es[1], vi)])
                        * (1.0 / 6.0)
                }
                _ => p,
            }
        })
        .collect()
}

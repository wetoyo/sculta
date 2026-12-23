//! JSON shapes shared with `python/_sculta.py`.

use crate::store::Store;
use sculta_core::math::Vec3;
use sculta_core::mesh::SmoothSpan;
use sculta_core::{Material, PolyMesh};
use serde::{Deserialize, Serialize};

/// Indexed polygons. `m` holds one opaque attribute id per face, carried through every operation so
/// Python can restore material slots and smooth flags.
#[derive(Debug, Default, Serialize, Deserialize)]
pub struct WireMesh {
    pub v: Vec<f64>,
    pub f: Vec<Vec<usize>>,
    #[serde(default)]
    pub m: Vec<usize>,
}

impl WireMesh {
    /// Attribute ids become materials named after the id: booleans merge and renumber material slots.
    pub fn to_poly(&self) -> Result<PolyMesh, String> {
        let mut mesh = self.geometry()?;
        for (face, attr) in mesh.faces.iter_mut().zip(&self.m) {
            let name = attr.to_string();
            let slot = mesh.materials.iter().position(|m| m.name == name);
            face.mat_id = match slot {
                Some(i) => i,
                None => {
                    mesh.materials.push(Material {
                        name,
                        ..Material::default()
                    });
                    mesh.materials.len() - 1
                }
            } as u16;
        }
        Ok(mesh)
    }

    fn geometry(&self) -> Result<PolyMesh, String> {
        let mut mesh = PolyMesh::new();
        mesh.verts = self
            .v
            .chunks_exact(3)
            .map(|c| Vec3::new(c[0], c[1], c[2]))
            .collect();
        for face in &self.f {
            if face.len() < 3 || face.iter().any(|&i| i >= mesh.verts.len()) {
                return Err(format!("invalid face {face:?}"));
            }
            mesh.add_face(face.as_slice(), 0, None);
        }
        Ok(mesh)
    }

    pub fn from_poly(mesh: &PolyMesh, attr: impl Fn(usize) -> usize) -> Self {
        Self {
            v: mesh.verts.iter().flat_map(|p| [p.x, p.y, p.z]).collect(),
            f: mesh.faces.iter().map(|f| f.verts.to_vec()).collect(),
            m: mesh
                .faces
                .iter()
                .map(|f| attr(usize::from(f.mat_id)))
                .collect(),
        }
    }

    /// Inverse of [`WireMesh::to_poly`] after an operation.
    pub fn from_op(mesh: &PolyMesh) -> Self {
        Self::from_poly(mesh, |slot| {
            mesh.materials
                .get(slot)
                .and_then(|m| m.name.parse().ok())
                .unwrap_or(0)
        })
    }
}

/// One finished object in world space.
#[derive(Debug, Deserialize)]
pub struct WireObject {
    pub name: String,
    #[serde(default)]
    pub keep: bool,
    #[serde(default)]
    pub mesh: WireMesh,
    /// Stored mesh to use instead of `mesh`, with its own smooth flags.
    #[serde(default)]
    pub geo: Option<u32>,
    #[serde(default)]
    pub mats: Vec<Material>,
    /// Smooth flag per face; empty means all flat.
    #[serde(default)]
    pub smooth: Vec<bool>,
    /// Edges sharper than this stay sharp on smooth faces.
    #[serde(default)]
    pub angle: Option<f64>,
    #[serde(default)]
    pub uv: Vec<Vec<[f32; 2]>>,
    #[serde(default)]
    pub unwrap: bool,
    #[serde(default)]
    pub origin: Option<[f64; 3]>,
}

impl WireObject {
    pub fn into_mesh(self, store: &Store) -> Result<PolyMesh, String> {
        let ctx = |e: String| format!("bpy object '{}': {e}", self.name);
        let last = self.mats.len().saturating_sub(1);
        let mut mesh;
        let smooth: &[bool];
        if let Some(id) = self.geo {
            let geo = store.get(id).map_err(ctx)?;
            mesh = geo.to_poly().map_err(ctx)?;
            for (face, &slot) in mesh.faces.iter_mut().zip(geo.materials()) {
                face.mat_id = (slot as usize).min(last) as u16;
            }
            smooth = geo.smooth();
        } else {
            mesh = self.mesh.geometry().map_err(ctx)?;
            for (face, &slot) in mesh.faces.iter_mut().zip(&self.mesh.m) {
                face.mat_id = slot.min(last) as u16;
            }
            smooth = &self.smooth;
        }
        mesh.materials.clone_from(&self.mats);
        let angle = self.angle.unwrap_or(180.0);
        let smooth_at = |i: usize| smooth.get(i).copied().unwrap_or(false);
        let n = mesh.faces.len();
        mesh.smooth_angle_deg = smooth_at(0).then_some(angle);
        if (1..n).any(|i| smooth_at(i) != smooth_at(0)) {
            let spans = (0..n)
                .filter(|&i| i + 1 == n || smooth_at(i) != smooth_at(i + 1))
                .map(|i| SmoothSpan {
                    face_end: i + 1,
                    smooth_angle_deg: smooth_at(i).then_some(angle),
                    weighted_normals: mesh.weighted_normals,
                })
                .collect();
            mesh.set_smooth_spans(spans);
        }
        if self.unwrap {
            sculta_core::uv::unwrap_lscm(&mut mesh, 66.0, 0.01).map_err(ctx)?;
        } else if self.uv.len() == n {
            for (face, uv) in mesh.faces.iter_mut().zip(self.uv) {
                if uv.len() == face.verts.len() {
                    face.uvs = uv;
                }
            }
        }
        mesh.pivot = crate::pivot_from(self.origin);
        Ok(mesh)
    }
}

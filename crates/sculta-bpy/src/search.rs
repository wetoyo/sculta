//! Rays, nearest points and overlaps on a stored mesh: `BVHTree`, `ray_cast` and Shrinkwrap.

use crate::store::P3;
use sculta_core::bvh4::Bvh4;
use sculta_core::math::{Aabb, Vec3};
use sculta_core::PolyMesh;

struct Tri {
    p: [Vec3; 3],
    normal: Vec3,
    corners: [usize; 3],
    face: u32,
}

/// Where a query landed on the surface.
pub struct Hit {
    pub at: Vec3,
    pub normal: Vec3,
    pub face: u32,
    pub dist: f64,
}

pub struct Search {
    tris: Vec<Tri>,
    bvh: Bvh4,
    points: Vec<Vec3>,
    point_bvh: Bvh4,
}

pub fn vec3(p: P3) -> Vec3 {
    Vec3::new(p[0], p[1], p[2])
}

fn bounds(points: &[Vec3]) -> Aabb {
    let mut b = Aabb::empty();
    points.iter().for_each(|&p| b.include(p));
    b
}

/// Closest point of a triangle (Ericson, Real-Time Collision Detection 5.1.5).
fn closest([a, b, c]: &[Vec3; 3], p: Vec3) -> Vec3 {
    let (a, b, c) = (*a, *b, *c);
    let (ab, ac, ap) = (b - a, c - a, p - a);
    let (d1, d2) = (ab.dot(ap), ac.dot(ap));
    if d1 <= 0.0 && d2 <= 0.0 {
        return a;
    }
    let bp = p - b;
    let (d3, d4) = (ab.dot(bp), ac.dot(bp));
    if d3 >= 0.0 && d4 <= d3 {
        return b;
    }
    let vc = d1 * d4 - d3 * d2;
    if vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0 && d1 > d3 {
        return a + ab * (d1 / (d1 - d3));
    }
    let cp = p - c;
    let (d5, d6) = (ab.dot(cp), ac.dot(cp));
    if d6 >= 0.0 && d5 <= d6 {
        return c;
    }
    let vb = d5 * d2 - d1 * d6;
    if vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0 && d2 > d6 {
        return a + ac * (d2 / (d2 - d6));
    }
    let va = d3 * d6 - d5 * d4;
    let (e, f) = (d4 - d3, d5 - d6);
    if va <= 0.0 && e >= 0.0 && f >= 0.0 && e + f > 0.0 {
        return b + (c - b) * (e / (e + f));
    }
    let sum = va + vb + vc;
    if sum.abs() < f64::MIN_POSITIVE {
        return a;
    }
    a + ab * (vb / sum) + ac * (vc / sum)
}

/// Distance along the ray to a triangle, from either side. Rays through a shared edge hit.
fn ray_tri([a, b, c]: &[Vec3; 3], from: Vec3, dir: Vec3) -> Option<f64> {
    let (e1, e2) = (*b - *a, *c - *a);
    let h = dir.cross(e2);
    let det = e1.dot(h);
    if det * det <= 1e-24 * e1.cross(e2).len_sq() {
        return None;
    }
    let s = from - *a;
    let u = s.dot(h) / det;
    let q = s.cross(e1);
    let v = dir.dot(q) / det;
    let t = e2.dot(q) / det;
    (u >= -1e-9 && v >= -1e-9 && u + v <= 1.0 + 1e-9 && t >= 0.0).then_some(t)
}

/// Whether an edge of either triangle goes through the other.
fn cross_each_other(a: &[Vec3; 3], b: &[Vec3; 3]) -> bool {
    let pierces = |from: &[Vec3; 3], to: &[Vec3; 3]| {
        (0..3).any(|i| {
            let (p, d) = (from[i], from[(i + 1) % 3] - from[i]);
            ray_tri(to, p, d).is_some_and(|t| t <= 1.0)
        })
    };
    pierces(a, b) || pierces(b, a)
}

impl Search {
    pub fn new<'a>(points: &[P3], faces: impl Iterator<Item = &'a [u32]>) -> Self {
        let mut mesh = PolyMesh::new();
        mesh.verts = points.iter().map(|&p| vec3(p)).collect();
        let mut face_ids = Vec::new();
        let mut buf: Vec<usize> = Vec::new();
        for (i, f) in faces.enumerate() {
            if f.len() >= 3 {
                buf.clear();
                buf.extend(f.iter().map(|&c| c as usize));
                mesh.add_face(buf.as_slice(), 0, None);
                face_ids.push(i as u32);
            }
        }
        let mut tris = Vec::new();
        for (i, &face) in face_ids.iter().enumerate() {
            let f = &mesh.faces[i].verts;
            let at = |k: usize| mesh.verts[f[k]];
            // Blender cuts a quad from its first corner unless that folds it over.
            let straight = f.len() == 4 && {
                let d = at(2) - at(0);
                d.cross(at(1) - at(0)).dot(d.cross(at(3) - at(0))) <= 0.0
            };
            let mut add = |t: [usize; 3]| {
                let p = t.map(at);
                tris.push(Tri {
                    p,
                    normal: (p[1] - p[0]).cross(p[2] - p[0]).normalized(),
                    corners: t.map(|k| f[k]),
                    face,
                });
            };
            if straight {
                add([0, 1, 2]);
                add([0, 2, 3]);
            } else {
                mesh.triangulate_face_corners(i).into_iter().for_each(add);
            }
        }
        let center = |i: usize| {
            let t: &Tri = &tris[i];
            t.p[0] + t.p[1] + t.p[2]
        };
        let bvh = Bvh4::build(tris.len(), |i| bounds(&tris[i].p), center);
        let points = mesh.verts;
        let point_bvh = Bvh4::build(points.len(), |i| bounds(&points[i..=i]), |i| points[i]);
        Self {
            tris,
            bvh,
            points,
            point_bvh,
        }
    }

    fn hit(&self, tri: usize, at: Vec3, dist: f64) -> Hit {
        let t = &self.tris[tri];
        Hit {
            at,
            normal: t.normal,
            face: t.face,
            dist,
        }
    }

    /// First hit within `limit` along `dir`, which must have length 1.
    pub fn ray(&self, from: Vec3, dir: Vec3, limit: f64) -> Option<Hit> {
        let b = &self.bvh.root_aabb;
        let pad = 1e-9 * (1.0 + b.min.len().max(b.max.len()));
        let (mut best, mut found) = (limit, None);
        self.bvh
            .traverse_ray_ordered(from, dir, pad, &mut best, |leaf, best| {
                for &i in leaf {
                    if let Some(t) = ray_tri(&self.tris[i as usize].p, from, dir) {
                        if t < *best {
                            (*best, found) = (t, Some(i as usize));
                        }
                    }
                }
            });
        found.map(|i| self.hit(i, from + dir * best, best))
    }

    /// Nearest point of the surface within `limit`, and the triangle it is on.
    fn nearest_on(&self, p: Vec3, limit: f64) -> Option<(usize, Hit)> {
        let (mut best, mut found) = (limit * limit, None);
        self.bvh
            .traverse_closest(&bounds(&[p]), &mut best, false, |leaf, best| {
                for &i in leaf {
                    let q = closest(&self.tris[i as usize].p, p);
                    let d = (q - p).len_sq();
                    if d < *best {
                        (*best, found) = (d, Some((i as usize, q)));
                    }
                }
                false
            });
        found.map(|(i, q)| (i, self.hit(i, q, best.sqrt())))
    }

    pub fn nearest(&self, p: Vec3, limit: f64) -> Option<Hit> {
        self.nearest_on(p, limit).map(|(_, h)| h)
    }

    /// As `nearest`, with the normal blended from those of the vertices.
    pub fn nearest_smooth(&self, p: Vec3, limit: f64, normals: &[P3]) -> Option<Hit> {
        self.nearest_on(p, limit).map(|(i, mut h)| {
            let t = &self.tris[i];
            let [a, b, c] = t.p;
            let whole = (b - a).cross(c - a);
            let area = whole.len_sq();
            if area > 0.0 {
                let part = |x: Vec3, y: Vec3| (x - h.at).cross(y - h.at).dot(whole) / area;
                let n = t.corners.map(|k| vec3(normals[k]));
                let blend = n[0] * part(b, c) + n[1] * part(c, a) + n[2] * part(a, b);
                if blend.len_sq() > 0.0 {
                    h.normal = blend.normalized();
                }
            }
            h
        })
    }

    pub fn nearest_vertex(&self, p: Vec3, limit: f64) -> Option<Hit> {
        let (mut best, mut found) = (limit * limit, None);
        self.point_bvh
            .traverse_closest(&bounds(&[p]), &mut best, false, |leaf, best| {
                for &i in leaf {
                    let d = (self.points[i as usize] - p).len_sq();
                    if d < *best {
                        (*best, found) = (d, Some(i));
                    }
                }
                false
            });
        found.map(|i| Hit {
            at: self.points[i as usize],
            normal: Vec3::ZERO,
            face: i,
            dist: best.sqrt(),
        })
    }

    /// Nearest point of every triangle within `limit`.
    pub fn within(&self, p: Vec3, limit: f64) -> Vec<Hit> {
        let mut out = Vec::new();
        self.bvh
            .for_each_aabb_overlap(&bounds(&[p]), limit, |leaf| {
                for &i in leaf {
                    let q = closest(&self.tris[i as usize].p, p);
                    let d = (q - p).len();
                    if d < limit {
                        out.push((i, q, d));
                    }
                }
            });
        out.sort_unstable_by_key(|&(i, ..)| i);
        out.into_iter()
            .map(|(i, q, d)| self.hit(i as usize, q, d))
            .collect()
    }

    /// Pairs of faces that cross.
    pub fn overlap(&self, other: &Self) -> Vec<(u32, u32)> {
        let mut out = Vec::new();
        for t in &self.tris {
            other.bvh.for_each_aabb_overlap(&bounds(&t.p), 0.0, |leaf| {
                for &i in leaf {
                    let o = &other.tris[i as usize];
                    if cross_each_other(&t.p, &o.p) {
                        out.push((t.face, o.face));
                    }
                }
            });
        }
        out.sort_unstable();
        out.dedup();
        out
    }
}

//! Meshes the script works on, kept here so that Python only passes ids around.
//!
//! Python queues binary commands (see `Geo` in `python/bmesh.py`) and reads back only what a script looks
//! at. Every stored mesh is immutable: a command makes a new one. The results match the Python versions
//! element for element, including the order of vertices, faces and edges.

use crate::search::{vec3, Hit, Search};
use crate::wire::WireMesh;
use sculta_core::math::Vec3;
use sculta_core::PolyMesh;
use std::cell::OnceCell;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};
use std::rc::Rc;

/// Fast hasher for small integer keys; nothing here is attacker-sized.
#[derive(Default)]
pub struct IntHasher(u64);

impl Hasher for IntHasher {
    fn finish(&self) -> u64 {
        self.0 ^ (self.0 >> 29)
    }
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.write_u64(u64::from(b));
        }
    }
    fn write_u32(&mut self, n: u32) {
        self.write_u64(u64::from(n));
    }
    fn write_i64(&mut self, n: i64) {
        self.write_u64(n as u64);
    }
    fn write_u64(&mut self, n: u64) {
        self.0 = (self.0.rotate_left(26) ^ n).wrapping_mul(0x9E37_79B9_7F4A_7C15);
    }
}

type IntMap<K, V> = HashMap<K, V, BuildHasherDefault<IntHasher>>;
pub type P3 = [f64; 3];
type Pair = (u32, u32);

fn key(a: u32, b: u32) -> Pair {
    (a.min(b), a.max(b))
}

#[derive(Debug, Default, Clone)]
pub struct Geo {
    v: Vec<P3>,
    /// Face `i` uses `corners[starts[i]..starts[i + 1]]`.
    starts: Vec<u32>,
    corners: Vec<u32>,
    mat: Vec<u32>,
    smooth: Vec<bool>,
    /// Edges without faces.
    loose: Vec<Pair>,
    /// Every edge in Blender's order and direction. Worked out from the faces when nothing set it.
    order: OnceCell<Vec<Pair>>,
}

fn newell(pts: impl Iterator<Item = P3>, last: P3) -> P3 {
    let (mut n, mut a) = ([0.0; 3], last);
    for b in pts {
        n[0] += (a[1] - b[1]) * (a[2] + b[2]);
        n[1] += (a[2] - b[2]) * (a[0] + b[0]);
        n[2] += (a[0] - b[0]) * (a[1] + b[1]);
        a = b;
    }
    n
}

fn unit(v: P3) -> P3 {
    let n = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
    if n > 1e-30 {
        v.map(|c| c / n)
    } else {
        [0.0; 3]
    }
}

fn sub(a: P3, b: P3) -> P3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn dot(a: P3, b: P3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

impl Geo {
    fn faces(&self) -> usize {
        self.mat.len()
    }

    fn face(&self, i: usize) -> &[u32] {
        &self.corners[self.starts[i] as usize..self.starts[i + 1] as usize]
    }

    fn empty() -> Self {
        Self {
            starts: vec![0],
            ..Self::default()
        }
    }

    fn push(&mut self, face: impl IntoIterator<Item = u32>, mat: u32, smooth: bool) {
        self.corners.extend(face);
        self.starts.push(self.corners.len() as u32);
        self.mat.push(mat);
        self.smooth.push(smooth);
    }

    /// Undirected edges of one face, starting with the one that closes it.
    fn rim(f: &[u32]) -> impl Iterator<Item = Pair> + '_ {
        let last = f.last().copied().unwrap_or(0);
        std::iter::once(last)
            .chain(f.iter().copied())
            .zip(f.iter().copied())
    }

    fn order(&self) -> &[Pair] {
        self.order.get_or_init(|| {
            let mut seen: IntMap<Pair, ()> = IntMap::default();
            seen.reserve(self.corners.len() / 2 + self.loose.len());
            let faces = (0..self.faces()).flat_map(|i| Self::rim(self.face(i)));
            faces
                .chain(self.loose.iter().copied())
                .map(|(a, b)| key(a, b))
                .filter(|&k| seen.insert(k, ()).is_none())
                .collect()
        })
    }

    fn is_natural(&self) -> bool {
        self.loose.is_empty() && self.order.get().is_none()
    }

    /// Edge order given by Python: listed edges first, then the rest.
    fn set_order(&mut self, listed: &[Pair]) {
        let rest = self.order().to_vec();
        let known: IntMap<Pair, ()> = rest.iter().map(|&k| (k, ())).collect();
        let mut used: IntMap<Pair, ()> = IntMap::default();
        let mut out: Vec<Pair> = listed
            .iter()
            .copied()
            .filter(|&(a, b)| {
                known.contains_key(&key(a, b)) && used.insert(key(a, b), ()).is_none()
            })
            .collect();
        out.extend(rest.into_iter().filter(|k| !used.contains_key(k)));
        self.order = OnceCell::from(out);
    }

    fn face_normal(&self, i: usize) -> P3 {
        let f = self.face(i);
        let Some(&last) = f.last() else {
            return [0.0; 3];
        };
        unit(newell(
            f.iter().map(|&i| self.v[i as usize]),
            self.v[last as usize],
        ))
    }

    /// Corner-angle weighted, as Blender computes them.
    fn vert_normals(&self, normals: &[P3]) -> Vec<P3> {
        let mut acc = vec![[0.0; 3]; self.v.len()];
        for (i, n) in normals.iter().enumerate() {
            let f = self.face(i);
            for (k, &c) in f.iter().enumerate() {
                let p = self.v[c as usize];
                let a = unit(sub(self.v[f[(k + f.len() - 1) % f.len()] as usize], p));
                let b = unit(sub(self.v[f[(k + 1) % f.len()] as usize], p));
                let w = dot(a, b).clamp(-1.0, 1.0).acos();
                let t = &mut acc[c as usize];
                for j in 0..3 {
                    t[j] += n[j] * w;
                }
            }
        }
        acc.into_iter().map(unit).collect()
    }

    /// Blender's simple solidify: shells at (offset -+ 1) / 2 of the thickness along vertex normals.
    fn solidify(&self, s: &Solidify) -> Self {
        let normals: Vec<P3> = (0..self.faces()).map(|i| self.face_normal(i)).collect();
        let vn = self.vert_normals(&normals);
        let mut scale = vec![1.0; self.v.len()];
        if s.even {
            let mut acc = vec![(0.0, 0u32); self.v.len()];
            for (i, &n) in normals.iter().enumerate() {
                for &c in self.face(i) {
                    acc[c as usize].0 += dot(n, vn[c as usize]);
                    acc[c as usize].1 += 1;
                }
            }
            for (k, (sum, n)) in scale.iter_mut().zip(acc) {
                if n > 0 {
                    *k = 1.0 / (sum / f64::from(n)).max(0.1);
                }
            }
        }
        let (nv, nf) = (self.v.len() as u32, self.faces());
        let mut out = Self::empty();
        for d in [
            (s.offset + 1.0) * s.thickness / 2.0,
            (s.offset - 1.0) * s.thickness / 2.0,
        ] {
            out.v
                .extend(self.v.iter().zip(&vn).zip(&scale).map(|((p, n), k)| {
                    [
                        p[0] + n[0] * d * k,
                        p[1] + n[1] * d * k,
                        p[2] + n[2] * d * k,
                    ]
                }));
        }
        out.corners.reserve(self.corners.len() * 2);
        for i in 0..nf {
            out.push(self.face(i).iter().copied(), self.mat[i], self.smooth[i]);
        }
        for i in 0..nf {
            let f = self.face(i).iter().rev().map(|c| c + nv);
            out.push(f, self.mat[i], self.smooth[i]);
        }
        if s.rim {
            let mut uses: IntMap<Pair, u32> = IntMap::default();
            for i in 0..nf {
                for (a, b) in Self::rim(self.face(i)) {
                    *uses.entry(key(a, b)).or_default() += 1;
                }
            }
            for i in 0..nf {
                let f = self.face(i);
                for (k, &a) in f.iter().enumerate() {
                    let b = f[(k + 1) % f.len()];
                    if uses[&key(a, b)] == 1 {
                        let mat = (i64::from(self.mat[i]) + s.rim_mat).max(0) as u32;
                        out.push([b, a, a + nv, b + nv], mat, self.smooth[i]);
                    }
                }
            }
        }
        if (s.thickness < 0.0) != s.flip {
            out.flip_all();
        }
        out
    }

    fn flip_all(&mut self) {
        for i in 0..self.faces() {
            let (a, b) = (self.starts[i] as usize, self.starts[i + 1] as usize);
            self.corners[a..b].reverse();
        }
    }

    fn transform(&mut self, m: &[f64; 12], mirrored: bool) {
        for p in &mut self.v {
            let [x, y, z] = *p;
            *p = [0, 4, 8].map(|r| m[r] * x + m[r + 1] * y + m[r + 2] * z + m[r + 3]);
        }
        if mirrored {
            self.order();
            self.flip_all();
        }
    }

    /// Faces to turn so that neighbours agree and each connected piece points outwards.
    fn faces_to_flip(&self) -> Vec<usize> {
        /// Uses of an edge: how many, and the first two as (face, runs from low to high).
        #[derive(Default, Clone, Copy)]
        struct Uses(u32, [(u32, bool); 2]);
        let mut edges: IntMap<Pair, Uses> = IntMap::default();
        edges.reserve(self.corners.len() / 2);
        let nf = self.faces();
        for i in 0..nf {
            for (a, b) in Self::rim(self.face(i)) {
                let u = edges.entry(key(a, b)).or_default();
                if u.0 < 2 {
                    u.1[u.0 as usize] = (i as u32, a < b);
                }
                u.0 += 1;
            }
        }
        let (mut flip, mut seen) = (vec![false; nf], vec![false; nf]);
        for start in 0..nf {
            if seen[start] {
                continue;
            }
            seen[start] = true;
            let (mut comp, mut stack) = (vec![start], vec![start]);
            let mut closed = true;
            while let Some(fi) = stack.pop() {
                for (a, b) in Self::rim(self.face(fi)) {
                    let u = edges[&key(a, b)];
                    if u.0 != 2 {
                        closed = false;
                        continue;
                    }
                    let (o, fwd) = if u.1[1].0 as usize == fi {
                        u.1[0]
                    } else {
                        u.1[1]
                    };
                    let o = o as usize;
                    if !seen[o] {
                        seen[o] = true;
                        flip[o] = flip[fi] ^ (fwd == (a < b));
                        comp.push(o);
                        stack.push(o);
                    }
                }
            }
            let (mut c, mut n) = ([0.0; 3], 0usize);
            for &fi in &comp {
                for &i in self.face(fi) {
                    let p = self.v[i as usize];
                    c = [c[0] + p[0], c[1] + p[1], c[2] + p[2]];
                    n += 1;
                }
            }
            let c = c.map(|x| x / n as f64);
            let mut sorted = comp.clone();
            sorted.sort_unstable();
            let (mut score, mut far) = (0.0, -1.0);
            for fi in sorted {
                let f = self.face(fi);
                let at = |i: u32| sub(self.v[i as usize], c);
                let n = newell(f.iter().map(|&i| at(i)), at(f[f.len() - 1]));
                let mut mid = [0.0; 3];
                for &i in f {
                    let p = at(i);
                    mid = [mid[0] + p[0], mid[1] + p[1], mid[2] + p[2]];
                }
                let mid = mid.map(|x| x / f.len() as f64);
                let d = dot(n, mid) * if flip[fi] { -1.0 } else { 1.0 };
                if closed {
                    score += d;
                } else {
                    let r = dot(mid, mid);
                    if r > far + 1e-9 {
                        (far, score) = (r, d);
                    }
                }
            }
            if score < 0.0 {
                for fi in comp {
                    flip[fi] = !flip[fi];
                }
            }
        }
        (0..nf).filter(|&i| flip[i]).collect()
    }

    /// For each point the earlier one it merges into, or itself. The nearest within `dist` wins.
    fn weld_map(&self, dist: f64) -> Vec<u32> {
        // Points are filed in cells a few times wider than `dist`: most look in one or two of them, and
        // none can hold many points that stayed apart. Ties go by the cells of width `dist`, as in Python.
        let cell = dist.max(1e-9);
        let small = |p: P3| p.map(|x| (x / cell).floor());
        let coarse = cell * 8.0;
        let r2 = dist * dist + 1e-24;
        let reach = r2.sqrt() * 1.001;
        let mut grid: IntMap<(i64, i64, i64), Vec<u32>> = IntMap::default();
        grid.reserve(self.v.len());
        let mut rep: Vec<u32> = (0..self.v.len() as u32).collect();
        for (i, &p) in self.v.iter().enumerate() {
            let lo = p.map(|x| ((x - reach) / coarse).floor() as i64);
            let hi = p.map(|x| ((x + reach) / coarse).floor() as i64);
            let mut best: Option<(f64, P3, u32)> = None;
            for x in lo[0]..=hi[0] {
                for y in lo[1]..=hi[1] {
                    for z in lo[2]..=hi[2] {
                        for &j in grid.get(&(x, y, z)).into_iter().flatten() {
                            let q = self.v[j as usize];
                            let e = sub(p, q);
                            let d = dot(e, e);
                            if d <= r2 {
                                let cand = (d, small(q), j);
                                if best.is_none_or(|b| cand < b) {
                                    best = Some(cand);
                                }
                            }
                        }
                    }
                }
            }
            match best {
                Some((_, _, j)) => rep[i] = j,
                None => {
                    let c = p.map(|x| (x / coarse).floor() as i64);
                    grid.entry((c[0], c[1], c[2])).or_default().push(i as u32);
                }
            }
        }
        rep
    }

    fn wire(&self) -> WireMesh {
        WireMesh {
            v: self.v.iter().flatten().copied().collect(),
            f: (0..self.faces())
                .map(|i| self.face(i).iter().map(|&c| c as usize).collect())
                .collect(),
            m: self
                .mat
                .iter()
                .zip(&self.smooth)
                .map(|(&m, &s)| m as usize * 2 + usize::from(s))
                .collect(),
        }
    }

    fn from_wire(w: &WireMesh) -> Self {
        let mut out = Self::empty();
        out.v = w.v.chunks_exact(3).map(|c| [c[0], c[1], c[2]]).collect();
        for (f, &m) in w.f.iter().zip(&w.m) {
            out.push(f.iter().map(|&i| i as u32), (m / 2) as u32, m % 2 == 1);
        }
        out
    }

    /// Kernel mesh; materials and smoothing are left to the caller.
    pub fn to_poly(&self) -> Result<PolyMesh, String> {
        let mut mesh = PolyMesh::new();
        mesh.verts = self.v.iter().map(|p| Vec3::new(p[0], p[1], p[2])).collect();
        mesh.faces.reserve(self.faces());
        let mut buf: Vec<usize> = Vec::new();
        for i in 0..self.faces() {
            buf.clear();
            buf.extend(self.face(i).iter().map(|&c| c as usize));
            if buf.len() < 3 {
                return Err(format!("invalid face {buf:?}"));
            }
            mesh.add_face(buf.as_slice(), 0, None);
        }
        Ok(mesh)
    }

    pub fn materials(&self) -> &[u32] {
        &self.mat
    }

    pub fn smooth(&self) -> &[bool] {
        &self.smooth
    }
}

struct Solidify {
    thickness: f64,
    offset: f64,
    rim: bool,
    even: bool,
    flip: bool,
    rim_mat: i64,
}

/// Linked mesh with the same insertion-ordered bookkeeping as `BMesh` in Python, for edits that remove or
/// merge elements.
struct Linked {
    v_edges: Vec<Vec<u32>>,
    v_alive: Vec<bool>,
    edges: Vec<Pair>,
    e_faces: Vec<Vec<u32>>,
    e_alive: Vec<bool>,
    faces: Vec<Vec<u32>>,
    f_alive: Vec<bool>,
    mat: Vec<u32>,
    smooth: Vec<bool>,
}

impl Linked {
    fn new(g: &Geo) -> Self {
        let mut bm = Self {
            v_edges: vec![Vec::new(); g.v.len()],
            v_alive: vec![true; g.v.len()],
            edges: Vec::new(),
            e_faces: Vec::new(),
            e_alive: Vec::new(),
            faces: (0..g.faces()).map(|i| g.face(i).to_vec()).collect(),
            f_alive: vec![true; g.faces()],
            mat: g.mat.clone(),
            smooth: g.smooth.clone(),
        };
        let mut ids: IntMap<Pair, u32> = IntMap::default();
        for &(a, b) in g.order() {
            let e = if a == b {
                bm.ensure(a, b)
            } else {
                bm.link(a, b)
            };
            ids.insert(key(a, b), e);
        }
        for i in 0..g.faces() {
            for (a, b) in Geo::rim(g.face(i)) {
                bm.use_edge(ids[&key(a, b)], i as u32);
            }
        }
        bm
    }

    fn use_edge(&mut self, e: u32, f: u32) {
        let users = &mut self.e_faces[e as usize];
        if !users.contains(&f) {
            users.push(f);
        }
    }

    fn find(&self, a: u32, b: u32) -> Option<u32> {
        self.v_edges[a as usize].iter().copied().find(|&e| {
            let (x, y) = self.edges[e as usize];
            x == b || y == b
        })
    }

    fn link(&mut self, a: u32, b: u32) -> u32 {
        let e = self.edges.len() as u32;
        self.edges.push((a, b));
        self.e_faces.push(Vec::new());
        self.e_alive.push(true);
        self.v_edges[a as usize].push(e);
        if a != b {
            self.v_edges[b as usize].push(e);
        }
        e
    }

    fn ensure(&mut self, a: u32, b: u32) -> u32 {
        self.find(a, b).unwrap_or_else(|| self.link(a, b))
    }

    fn linked_faces(&self, v: u32) -> Vec<u32> {
        let edges = &self.v_edges[v as usize];
        let mut seen: IntMap<u32, ()> = IntMap::default();
        let faces = edges.iter().flat_map(|&e| &self.e_faces[e as usize]);
        faces
            .copied()
            .filter(|&f| seen.insert(f, ()).is_none())
            .collect()
    }

    fn remove_face(&mut self, f: u32) {
        let vs = self.faces[f as usize].clone();
        for (i, &a) in vs.iter().enumerate() {
            if let Some(e) = self.find(a, vs[(i + 1) % vs.len()]) {
                self.e_faces[e as usize].retain(|&x| x != f);
            }
        }
        self.f_alive[f as usize] = false;
    }

    fn remove_vert(&mut self, v: u32) {
        for e in self.v_edges[v as usize].clone() {
            for f in self.e_faces[e as usize].clone() {
                self.remove_face(f);
            }
            let (a, b) = self.edges[e as usize];
            for x in [a, b] {
                self.v_edges[x as usize].retain(|&k| k != e);
            }
            self.e_alive[e as usize] = false;
        }
        self.v_alive[v as usize] = false;
    }

    /// Move every vertex onto its representative.
    fn merge(&mut self, rep: &[u32]) {
        let moved = || (0..rep.len() as u32).filter(|&v| rep[v as usize] != v);
        let mut faces: Vec<u32> = Vec::new();
        let mut listed = vec![false; self.faces.len()];
        let mut wires: Vec<Pair> = Vec::new();
        for v in moved() {
            for f in self.linked_faces(v) {
                if !std::mem::replace(&mut listed[f as usize], true) {
                    faces.push(f);
                }
            }
            for &e in &self.v_edges[v as usize] {
                if self.e_faces[e as usize].is_empty() {
                    wires.push(self.edges[e as usize]);
                }
            }
        }
        for f in faces {
            let mut nv: Vec<u32> = Vec::new();
            for &v in &self.faces[f as usize] {
                let r = rep[v as usize];
                if nv.last() != Some(&r) {
                    nv.push(r);
                }
            }
            while nv.len() > 1 && nv.first() == nv.last() {
                nv.pop();
            }
            self.remove_face(f);
            let mut set = nv.clone();
            set.sort_unstable();
            set.dedup();
            if nv.len() >= 3 && set.len() == nv.len() && !self.has_face(&set) {
                let id = self.faces.len() as u32;
                self.mat.push(self.mat[f as usize]);
                self.smooth.push(self.smooth[f as usize]);
                self.f_alive.push(true);
                for (a, b) in Geo::rim(&nv) {
                    let e = self.ensure(a, b);
                    self.use_edge(e, id);
                }
                self.faces.push(nv);
            } else if nv.len() == 2 {
                self.ensure(nv[0], nv[1]);
            }
        }
        for (a, b) in wires {
            let (a, b) = (rep[a as usize], rep[b as usize]);
            if a != b {
                self.ensure(a, b);
            }
        }
        for v in moved() {
            self.remove_vert(v);
        }
    }

    fn has_face(&self, sorted: &[u32]) -> bool {
        // Look around the least busy corner; any corner would do.
        let around = sorted.iter().map(|&v| &self.v_edges[v as usize]);
        let edges = around.min_by_key(|e| e.len()).into_iter().flatten();
        edges.flat_map(|&e| &self.e_faces[e as usize]).any(|&f| {
            let other = &self.faces[f as usize];
            other.len() == sorted.len() && other.iter().all(|v| sorted.binary_search(v).is_ok())
        })
    }

    fn finish(self, v: &[P3]) -> Geo {
        let mut out = Geo::empty();
        let mut ids = vec![0u32; v.len()];
        for (i, &p) in v.iter().enumerate() {
            if self.v_alive[i] {
                ids[i] = out.v.len() as u32;
                out.v.push(p);
            }
        }
        for (i, f) in self.faces.iter().enumerate() {
            if self.f_alive[i] {
                let f = f.iter().map(|&c| ids[c as usize]);
                out.push(f, self.mat[i], self.smooth[i]);
            }
        }
        let mut order = Vec::new();
        for (i, &(a, b)) in self.edges.iter().enumerate() {
            if self.e_alive[i] {
                let (a, b) = (ids[a as usize], ids[b as usize]);
                order.push((a, b));
                if self.e_faces[i].is_empty() {
                    out.loose.push(key(a, b));
                }
            }
        }
        out.order = OnceCell::from(order);
        out
    }
}

/// Icosphere from Blender's twelve starting points.
fn icosphere(base: Vec<P3>, faces: &[u32], subdivisions: u32, radius: f64) -> Geo {
    let mut v = base;
    let mut f: Vec<[u32; 3]> = faces.chunks_exact(3).map(|c| [c[0], c[1], c[2]]).collect();
    for _ in 1..subdivisions.clamp(1, 10) {
        let mut mid: IntMap<Pair, u32> = IntMap::default();
        let mut next = Vec::with_capacity(f.len() * 4);
        for &[a, b, d] in &f {
            let [x, y, z] = [(a, b), (b, d), (d, a)].map(|(a, b)| {
                *mid.entry(key(a, b)).or_insert_with(|| {
                    let (p, q) = (v[a as usize], v[b as usize]);
                    v.push(unit([0, 1, 2].map(|k| (p[k] + q[k]) / 2.0)));
                    v.len() as u32 - 1
                })
            });
            next.extend([[a, x, z], [x, b, y], [z, y, d], [x, y, z]]);
        }
        f = next;
    }
    let mut out = Geo::empty();
    out.v = v.into_iter().map(|p| p.map(|c| c * radius)).collect();
    let mut directed = Vec::with_capacity(f.len() * 3);
    for t in &f {
        directed.extend(Geo::rim(t));
        out.push(t.iter().copied(), 0, false);
    }
    out.set_order(&directed);
    out
}

/// Reads one command stream.
struct Reader<'a>(&'a [u8]);

impl<'a> Reader<'a> {
    fn bytes(&mut self, n: usize) -> Result<&'a [u8], String> {
        let (head, rest) = self
            .0
            .split_at_checked(n)
            .ok_or("mesh command is cut short")?;
        self.0 = rest;
        Ok(head)
    }
    fn array<const N: usize>(&mut self) -> Result<[u8; N], String> {
        self.bytes(N)?
            .try_into()
            .map_err(|_| "mesh command is cut short".into())
    }
    fn u8(&mut self) -> Result<u8, String> {
        Ok(self.array::<1>()?[0])
    }
    fn flag(&mut self) -> Result<bool, String> {
        Ok(self.u8()? != 0)
    }
    fn u32(&mut self) -> Result<u32, String> {
        self.array().map(u32::from_le_bytes)
    }
    fn f64(&mut self) -> Result<f64, String> {
        self.array().map(f64::from_le_bytes)
    }
    fn count(&mut self) -> Result<usize, String> {
        Ok(self.u32()? as usize)
    }
    fn u32s(&mut self, n: usize) -> Result<Vec<u32>, String> {
        let raw = self.bytes(n.checked_mul(4).ok_or("mesh is too large")?)?;
        Ok(raw
            .chunks_exact(4)
            .map(|c| u32::from_le_bytes([c[0], c[1], c[2], c[3]]))
            .collect())
    }
    fn points(&mut self, n: usize) -> Result<Vec<P3>, String> {
        let raw = self.bytes(n.checked_mul(24).ok_or("mesh is too large")?)?;
        let f = |c: &[u8]| f64::from_le_bytes([c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7]]);
        Ok(raw
            .chunks_exact(24)
            .map(|c| [f(&c[..8]), f(&c[8..16]), f(&c[16..])])
            .collect())
    }
    fn pairs(&mut self, n: usize) -> Result<Vec<Pair>, String> {
        let flat = self.u32s(n.checked_mul(2).ok_or("mesh is too large")?)?;
        Ok(flat.chunks_exact(2).map(|c| (c[0], c[1])).collect())
    }
    /// Placement of a mesh: matrix rows and whether it mirrors, or `None` to leave the points alone.
    fn matrix(&mut self) -> Result<Option<([f64; 12], bool)>, String> {
        let kind = self.u8()?;
        if kind == 2 {
            return Ok(None);
        }
        let mut m = [0.0; 12];
        for x in &mut m {
            *x = self.f64()?;
        }
        Ok(Some((m, kind == 1)))
    }
    /// Per-face values: one for all, or a list. 0 keeps what is there.
    fn per_face(&mut self, n: usize) -> Result<Option<Vec<u32>>, String> {
        Ok(match self.u8()? {
            0 => None,
            1 => Some(vec![self.u32()?; n]),
            _ => Some(self.u32s(n)?),
        })
    }
}

#[derive(Default)]
pub struct Store {
    geos: IntMap<u32, Rc<Geo>>,
    /// Search trees of the meshes a script has aimed at.
    searches: IntMap<u32, Rc<Search>>,
    /// First failure of a queued command, reported at the next question.
    failed: Option<String>,
}

impl Store {
    pub fn get(&self, id: u32) -> Result<&Rc<Geo>, String> {
        self.geos
            .get(&id)
            .ok_or_else(|| format!("unknown mesh {id}"))
    }

    pub fn check(&mut self) -> Result<(), String> {
        self.failed.take().map_or(Ok(()), Err)
    }

    /// Run queued commands. With `asks` the last one is a question, and its answer is returned.
    pub fn run(&mut self, stream: &[u8], asks: bool) -> Option<Result<Vec<u8>, String>> {
        let (mut r, mut answer) = (Reader(stream), Vec::new());
        while self.failed.is_none() && !r.0.is_empty() {
            match self.step(&mut r) {
                Ok(a) => answer = a,
                Err(e) => self.failed = Some(e),
            }
        }
        asks.then(|| self.check().map(|()| answer))
    }

    fn step(&mut self, r: &mut Reader<'_>) -> Result<Vec<u8>, String> {
        let op = r.u8()?;
        if op == FREE {
            let id = r.u32()?;
            self.geos.remove(&id);
            self.searches.remove(&id);
            return Ok(Vec::new());
        }
        if op >= ASK {
            let id = r.u32()?;
            return self.ask(op, id, r);
        }
        let dst = r.u32()?;
        let geo = match op {
            NEW => Self::read_new(r)?,
            ICO => {
                let base = r.points(12)?;
                let faces = r.u32s(60)?;
                let (levels, radius) = (r.u32()?, r.f64()?);
                icosphere(base, &faces, levels, radius)
            }
            JOIN => self.join(r)?,
            _ => {
                let src = Rc::clone(self.get(r.u32()?)?);
                self.edit(op, &src, r)?
            }
        };
        self.geos.insert(dst, Rc::new(geo));
        Ok(Vec::new())
    }

    fn read_new(r: &mut Reader<'_>) -> Result<Geo, String> {
        let (nv, nf, nc, nl, no) = (r.count()?, r.count()?, r.count()?, r.count()?, r.count()?);
        let mut g = Geo::empty();
        g.v = r.points(nv)?;
        let mut end = 0u32;
        for n in r.u32s(nf)? {
            end = end.checked_add(n).ok_or("mesh is too large")?;
            g.starts.push(end);
        }
        g.corners = r.u32s(nc)?;
        g.mat = r.per_face(nf)?.unwrap_or_else(|| vec![0; nf]);
        g.smooth = bools(r.per_face(nf)?.unwrap_or_else(|| vec![0; nf]));
        g.loose = r.pairs(nl)?;
        let order = r.pairs(no)?;
        let ends = g.loose.iter().flat_map(|&(a, b)| [a, b]);
        if end as usize != nc
            || g.corners
                .iter()
                .copied()
                .chain(ends)
                .any(|c| c as usize >= nv)
        {
            return Err("mesh uses a vertex that does not exist".into());
        }
        if no > 0 {
            g.set_order(&order);
        }
        Ok(g)
    }

    fn edit(&self, op: u8, src: &Rc<Geo>, r: &mut Reader<'_>) -> Result<Geo, String> {
        Ok(match op {
            WELD => {
                let rep = src.weld_map(r.f64()?);
                if rep.iter().enumerate().all(|(i, &v)| i as u32 == v) {
                    return Ok(Geo::clone(src));
                }
                let mut bm = Linked::new(src);
                bm.merge(&rep);
                bm.finish(&src.v)
            }
            NORMALS => {
                let mut g = Geo::clone(src);
                let flips = src.faces_to_flip();
                if !flips.is_empty() {
                    g.order = OnceCell::from(src.order().to_vec());
                }
                for i in flips {
                    let (a, b) = (g.starts[i] as usize, g.starts[i + 1] as usize);
                    g.corners[a..b].reverse();
                }
                g
            }
            SOLIDIFY => src.solidify(&Solidify {
                thickness: r.f64()?,
                offset: r.f64()?,
                rim: r.flag()?,
                even: r.flag()?,
                flip: r.flag()?,
                rim_mat: r.f64()? as i64,
            }),
            ATTRS => {
                let mut g = Geo::clone(src);
                if let Some(m) = r.per_face(g.faces())? {
                    g.mat = m;
                }
                if let Some(s) = r.per_face(g.faces())? {
                    g.smooth = bools(s);
                }
                g
            }
            COORDS => {
                let mut g = Geo::clone(src);
                g.v = r.points(src.v.len())?;
                g
            }
            DELETE => {
                let n = r.count()?;
                let gone = r.u32s(n)?;
                let mut bm = Linked::new(src);
                for v in gone {
                    if *bm
                        .v_alive
                        .get(v as usize)
                        .ok_or("unknown vertex to delete")?
                    {
                        bm.remove_vert(v);
                    }
                }
                bm.finish(&src.v)
            }
            TRANSFORM => {
                let mut g = Geo::clone(src);
                if let Some((m, mirrored)) = r.matrix()? {
                    g.transform(&m, mirrored);
                }
                g
            }
            _ => return Err(format!("unknown mesh command {op}")),
        })
    }

    fn join(&self, r: &mut Reader<'_>) -> Result<Geo, String> {
        let n = r.count()?;
        let mut out = Geo::empty();
        // Edge order of the result is the parts' orders in turn. Leave it unset while nothing forces it.
        let mut order: Option<Vec<Pair>> = None;
        let mut natural = Vec::new();
        for _ in 0..n {
            let src = self.get(r.u32()?)?;
            let place = r.matrix()?;
            let slots = r.count()?;
            let slots = r.u32s(slots)?;
            let base = out.v.len() as u32;
            let g = match place {
                None => Rc::clone(src),
                Some((m, mirrored)) => {
                    let mut g = Geo::clone(src);
                    g.transform(&m, mirrored);
                    Rc::new(g)
                }
            };
            out.v.extend_from_slice(&g.v);
            let first = out.corners.len() as u32;
            out.corners.extend(g.corners.iter().map(|c| c + base));
            out.starts.extend(g.starts[1..].iter().map(|s| s + first));
            let slot = |m: &u32| match slots.last() {
                None => *m,
                Some(last) => *slots.get(*m as usize).unwrap_or(last),
            };
            out.mat.extend(g.mat.iter().map(slot));
            out.smooth.extend_from_slice(&g.smooth);
            out.loose
                .extend(g.loose.iter().map(|&(a, b)| (a + base, b + base)));
            let shifted = |g: &Geo, base: u32| -> Vec<Pair> {
                g.order()
                    .iter()
                    .map(|&(a, b)| (a + base, b + base))
                    .collect()
            };
            match &mut order {
                None if g.is_natural() => natural.push((g, base)),
                None => {
                    let mut all: Vec<Pair> = Vec::new();
                    for (g, base) in natural.drain(..) {
                        all.extend(shifted(&g, base));
                    }
                    all.extend(shifted(&g, base));
                    order = Some(all);
                }
                Some(all) => all.extend(shifted(&g, base)),
            }
        }
        if let Some(order) = order {
            out.order = OnceCell::from(order);
        }
        Ok(out)
    }

    fn search(&mut self, id: u32) -> Result<Rc<Search>, String> {
        if let Some(s) = self.searches.get(&id) {
            return Ok(Rc::clone(s));
        }
        let g = self.get(id)?;
        let made = Rc::new(Search::new(&g.v, (0..g.faces()).map(|i| g.face(i))));
        self.searches.insert(id, Rc::clone(&made));
        Ok(made)
    }

    /// Batch of rays or points against one mesh. Each hit is a face, place, normal and distance; face -1 is
    /// a miss.
    fn find(&mut self, id: u32, g: &Geo, r: &mut Reader<'_>) -> Result<Vec<u8>, String> {
        let tree = self.search(id)?;
        let kind = r.u8()?;
        let mut out = Vec::new();
        if kind == FIND_OVERLAP {
            let other = r.u32()?;
            for (a, b) in tree.overlap(&*self.search(other)?) {
                out.extend(a.to_le_bytes());
                out.extend(b.to_le_bytes());
            }
            return Ok(out);
        }
        let (limit, n) = (r.f64()?, r.count()?);
        let mut put = |h: Option<Hit>| {
            let (face, h) = h.map_or((-1.0, [0.0; 7]), |h| {
                let (p, n) = (h.at, h.normal);
                (f64::from(h.face), [p.x, p.y, p.z, n.x, n.y, n.z, h.dist])
            });
            out.extend(std::iter::once(face).chain(h).flat_map(f64::to_le_bytes));
        };
        if kind == FIND_RAY {
            for c in r
                .points(n.checked_mul(2).ok_or("too many rays")?)?
                .chunks_exact(2)
            {
                let dir = unit(c[1]);
                put(if dir == [0.0; 3] {
                    None
                } else {
                    tree.ray(vec3(c[0]), vec3(dir), limit)
                });
            }
            return Ok(out);
        }
        let points = r.points(n)?;
        let normals = if kind == FIND_SMOOTH {
            g.vert_normals(&(0..g.faces()).map(|i| g.face_normal(i)).collect::<Vec<_>>())
        } else {
            Vec::new()
        };
        for p in points.into_iter().map(vec3) {
            match kind {
                FIND_NEAREST => put(tree.nearest(p, limit)),
                FIND_SMOOTH => put(tree.nearest_smooth(p, limit, &normals)),
                FIND_VERTEX => put(tree.nearest_vertex(p, limit)),
                FIND_WITHIN => tree
                    .within(p, limit)
                    .into_iter()
                    .map(Some)
                    .for_each(&mut put),
                _ => return Err(format!("unknown search {kind}")),
            }
        }
        Ok(out)
    }

    fn ask(&mut self, op: u8, id: u32, r: &mut Reader<'_>) -> Result<Vec<u8>, String> {
        let mut out = Vec::new();
        let g = Rc::clone(self.get(id)?);
        let put = |out: &mut Vec<u8>, xs: &mut dyn Iterator<Item = u32>| {
            for x in xs {
                out.extend(x.to_le_bytes());
            }
        };
        let points = |out: &mut Vec<u8>, ps: &[P3]| {
            out.reserve(ps.len() * 24);
            for x in ps.iter().flatten() {
                out.extend(x.to_le_bytes());
            }
        };
        let faces = |out: &mut Vec<u8>| {
            put(out, &mut g.starts.windows(2).map(|w| w[1] - w[0]));
            put(out, &mut g.corners.iter().copied());
        };
        match op {
            // Sizes, and the attributes when every face shares them.
            ASK_INFO => {
                let same = |v: Vec<u32>| match v.first() {
                    None => 0,
                    Some(&a) if v.iter().all(|&b| a == b) => a,
                    Some(_) => u32::MAX,
                };
                let smooth = g.smooth.iter().map(|&s| u32::from(s)).collect();
                let sizes = [
                    g.v.len() as u32,
                    g.faces() as u32,
                    g.corners.len() as u32,
                    same(g.mat.clone()),
                    same(smooth),
                ];
                put(&mut out, &mut sizes.into_iter());
            }
            ASK_COORDS => points(&mut out, &g.v),
            ASK_FACES => faces(&mut out),
            ASK_ATTRS => {
                put(&mut out, &mut g.mat.iter().copied());
                put(&mut out, &mut g.smooth.iter().map(|&s| u32::from(s)));
            }
            ASK_ALL => {
                let order = g.order();
                let sizes = [
                    g.v.len(),
                    g.faces(),
                    g.corners.len(),
                    g.loose.len(),
                    order.len(),
                ];
                put(&mut out, &mut sizes.into_iter().map(|n| n as u32));
                points(&mut out, &g.v);
                faces(&mut out);
                put(&mut out, &mut g.mat.iter().copied());
                put(&mut out, &mut g.smooth.iter().map(|&s| u32::from(s)));
                put(&mut out, &mut g.loose.iter().flat_map(|&(a, b)| [a, b]));
                put(&mut out, &mut order.iter().flat_map(|&(a, b)| [a, b]));
            }
            ASK_BOUNDS => {
                let mut lo = g.v.first().copied().unwrap_or_default();
                let mut hi = lo;
                for p in &g.v {
                    for k in 0..3 {
                        lo[k] = lo[k].min(p[k]);
                        hi[k] = hi[k].max(p[k]);
                    }
                }
                points(&mut out, &[lo, hi]);
            }
            ASK_SUBSURF => {
                let dst = r.u32()?;
                let (levels, simple, limit) = (r.count()?, r.flag()?, r.flag()?);
                let w = crate::geometry::subdivide(g.wire(), levels, &[], simple, limit)?;
                let made = Geo::from_wire(&w);
                self.geos.insert(dst, Rc::new(made));
            }
            ASK_SEARCH => return self.find(id, &g, r),
            _ => return Err(format!("unknown mesh question {op}")),
        }
        Ok(out)
    }
}

fn bools(v: Vec<u32>) -> Vec<bool> {
    v.into_iter().map(|x| x != 0).collect()
}

// Kept in step with the constants in python/bmesh.py.
const FREE: u8 = 1;
const NEW: u8 = 2;
const WELD: u8 = 3;
const NORMALS: u8 = 4;
const SOLIDIFY: u8 = 5;
const ATTRS: u8 = 6;
const COORDS: u8 = 7;
const DELETE: u8 = 8;
const JOIN: u8 = 9;
const TRANSFORM: u8 = 10;
const ICO: u8 = 11;
/// Commands from here on are questions and end their stream.
const ASK: u8 = 128;
const ASK_INFO: u8 = 128;
const ASK_COORDS: u8 = 129;
const ASK_FACES: u8 = 130;
const ASK_ATTRS: u8 = 131;
const ASK_ALL: u8 = 132;
const ASK_BOUNDS: u8 = 133;
const ASK_SUBSURF: u8 = 134;
const ASK_SEARCH: u8 = 135;
const FIND_RAY: u8 = 0;
const FIND_NEAREST: u8 = 1;
const FIND_SMOOTH: u8 = 2;
const FIND_VERTEX: u8 = 3;
const FIND_WITHIN: u8 = 4;
const FIND_OVERLAP: u8 = 5;

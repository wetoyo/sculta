# Blender Python

`sculta eval` and MCP `eval` run Blender Python on Sculta. Blender is not needed. Python 3.8+ and the native build are.

```python
import bpy

bpy.ops.mesh.primitive_cube_add(size=2)
body = bpy.context.object
bevel = body.modifiers.new("Bevel", 'BEVEL')
bevel.width, bevel.segments = 0.1, 3
```

- The scene starts empty. Visible mesh, curve and text objects become parts, with modifiers applied.
- In MCP, objects and modifiers stay live between `eval` calls. Parts made in Sculta-Pipe appear in `bpy.data.objects`.
- Open and overlapping meshes are allowed and reported as `WARN` under an `OK` header. Use `--strict` or `strict: true` to make them errors.
- `ERR` means the run failed, and the exit code is not zero.
- Geometry features Sculta lacks stop with an error. Render, world and animation settings are accepted.

## How it works

The script runs in your own Python, with Sculta's own `bpy`, `bmesh` and `mathutils`. Meshes live in the Rust kernel, and work on a whole mesh runs there:

- building from lists, primitives, merging, normals, moving and joining
- modifiers, booleans, files and renders

Reading or changing single vertices, edges or faces copies that mesh to Python, which is slower. Prefer `bmesh.ops` on `bm.verts` or `bm.faces` to your own loops.

A set of 13 props made of about 2,200 small objects takes about 1.6 s and 65 MB. Blender 5.2 takes about 5.8 s on the same PC, 1.9 s of it starting up.

## Supported

| Area | Features |
|---|---|
| Primitives | plane, cube, circle, UV and ico sphere, cylinder, cone, torus, grid |
| Modifiers | Array, Bevel, Boolean, Cast, Curve, Decimate, Displace, Edge Split, Mask, Mirror, Remesh, Screw, Shrinkwrap, Simple Deform, Smooth, Solidify, Subdivision, Triangulate, Weighted Normal, Weld |
| Edit mode | `bpy.ops.mesh` select, extrude, inset, bevel, subdivide, bridge, fill, spin, bisect, merge, dissolve, separate |
| `bmesh` | `bmesh.new`, `from_edit_mesh`, `bmesh.ops` |
| Vertex groups | weights, and the modifiers that use them |
| Shape keys | values, mixes and relative keys |
| Searches | `mathutils.bvhtree`, `ray_cast`, `closest_point_on_mesh` |
| Curves and text | Bezier, NURBS and poly curves with bevel, extrude and taper; text with a built-in font |
| Materials | Principled BSDF and Emission values |
| Files | import and export glTF, OBJ, STL, PLY and USD; import FBX; `render.render` to PNG from the scene camera |

## Not supported

These stop the script with an error naming the feature, and the scene is left unchanged.

| Area | Missing |
|---|---|
| Modifiers | Geometry Nodes, Skin, Wireframe, Lattice, Armature, Hook, Warp, Wave, Multires, Ocean, Laplacian and Corrective Smooth, Mesh and Surface Deform, physics, particles, and any other not listed above |
| Modifier options | Decimate Un-Subdivide, Shrinkwrap Target Normal Project, a vertex group after a modifier that changes the vertices |
| Objects | monkey, metaballs, NURBS surfaces, armatures, lattices, hair, volumes, grease pencil |
| Modes | sculpt, pose and paint; Edit Mode on curves and text |
| Edit mode | loop cut, knife, rip, grid fill, wireframe, edge ring and edge loop select, edge slide, shear, bend, bevel on an open mesh |
| `bmesh.ops` | `create_monkey`, `grid_fill`, `subdivide_edgering`, `unsubdivide`, `wireframe`, `rotate_edges`, `connect_vert_pair` |
| Curves | flat filled shapes with holes, `offset`, `bevel_factor_start`, `bevel_factor_end`, custom bevel profiles |
| Data | drivers, node groups |
| Python modules | `gpu` |
| Files | opening `.blend`, exporting FBX and binary USD |
| Rendering | animations |

These run, with a warning, but the result differs from Blender.

| Feature | Result |
|---|---|
| Textures | One color per material |
| Vertex groups and shape keys | Dropped when an edit adds or removes vertices |
| Constraints | Only Track To, Damped Track and Locked Track work |
| Animation | The pose at the end of the script is kept |
| Procedural displacement | Similar noise, not the same shape |
| Text | Built-in font, capitals only |
| Renders | PNG preview up to 2048 px, not Cycles or EEVEE |
| Saving `.blend` | Needs Blender installed, otherwise nothing is saved |

Edge order on UV spheres differs from Blender, so `edges[i]` can pick another edge there. The npm (WASM) build does not run Blender Python and says to use the native one.

## Settings

| Variable | Default | Effect |
|---|---|---|
| `SCULTA_PYTHON` | `python3` / `python` | Python to use |
| `SCULTA_BPY_TIMEOUT_SECS` | `300` | Time limit per script |
| `SCULTA_BPY` | on | `0` turns Blender Python off |

Scripts are real Python with full file access, so they are refused with `--root`, `--no-fs` and `--fs-root`.

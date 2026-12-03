# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Host-side scene construction: matrices, meshes and WGPU command streams.

Everything here runs on the host. It converts floating-point scene data into
the fixed-point formats of the register ABI (:mod:`.shaders`) and packs the
command words the hardware command processor executes.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

from .config import GpuConfig
from .isa import ProgramImage, s32
from .model import (
    CMD_CALL,
    CMD_CLEAR,
    CMD_END,
    CMD_SET_SETUP,
    CMD_SET_VS,
    CMD_SETREG,
    CMD_STATE,
    CMD_STORE,
    CMD_TRIS,
    CMD_VERTS,
    command_length,
)
from .shaders import ABI, Q16, abi_constants

Mat4 = list[list[float]]
Vec3 = tuple[float, float, float]


# --- linear algebra ------------------------------------------------------------
def mat_mul(a: Mat4, b: Mat4) -> Mat4:
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)] for r in range(4)]


def identity() -> Mat4:
    return [[1.0 if r == c else 0.0 for c in range(4)] for r in range(4)]


def translate(x: float, y: float, z: float) -> Mat4:
    m = identity()
    m[0][3], m[1][3], m[2][3] = x, y, z
    return m


def scale(s: float) -> Mat4:
    m = identity()
    m[0][0] = m[1][1] = m[2][2] = s
    return m


def rotate_x(a: float) -> Mat4:
    c, s = math.cos(a), math.sin(a)
    return [[1, 0, 0, 0], [0, c, -s, 0], [0, s, c, 0], [0, 0, 0, 1]]


def rotate_y(a: float) -> Mat4:
    c, s = math.cos(a), math.sin(a)
    return [[c, 0, s, 0], [0, 1, 0, 0], [-s, 0, c, 0], [0, 0, 0, 1]]


def rotate_z(a: float) -> Mat4:
    c, s = math.cos(a), math.sin(a)
    return [[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def perspective(fov_y: float, aspect: float, near: float, far: float) -> Mat4:
    f = 1.0 / math.tan(fov_y / 2)
    return [
        [f / aspect, 0, 0, 0],
        [0, f, 0, 0],
        [0, 0, (far + near) / (near - far), 2 * far * near / (near - far)],
        [0, 0, -1, 0],
    ]


def _norm(v: Vec3) -> Vec3:
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def look_at(eye: Vec3, target: Vec3, up: Vec3 = (0.0, 1.0, 0.0)) -> Mat4:
    f = _norm((target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]))
    s = _norm(_cross(f, up))
    u = _cross(s, f)
    return [
        [s[0], s[1], s[2], -sum(s[i] * eye[i] for i in range(3))],
        [u[0], u[1], u[2], -sum(u[i] * eye[i] for i in range(3))],
        [-f[0], -f[1], -f[2], sum(f[i] * eye[i] for i in range(3))],
        [0, 0, 0, 1],
    ]


def q16(x: float) -> int:
    return s32(int(round(x * Q16)))


def q8_8(x: float) -> int:
    return max(-32768, min(32767, int(round(x * 256))))


# --- meshes ------------------------------------------------------------------------
@dataclass
class Mesh:
    positions: list[Vec3]
    normals: list[Vec3]
    triangles: list[tuple[int, int, int]]  # counter-clockwise when seen from outside


def torus(major: float = 1.0, minor: float = 0.4, seg_u: int = 16, seg_v: int = 10) -> Mesh:
    pos, nrm, tris = [], [], []
    for i in range(seg_u):
        u = 2 * math.pi * i / seg_u
        for j in range(seg_v):
            v = 2 * math.pi * j / seg_v
            cx, cz = math.cos(u), math.sin(u)
            nx, ny, nz = math.cos(v) * cx, math.sin(v), math.cos(v) * cz
            pos.append(((major + minor * math.cos(v)) * cx, minor * math.sin(v), (major + minor * math.cos(v)) * cz))
            nrm.append((nx, ny, nz))
    for i in range(seg_u):
        for j in range(seg_v):
            a = i * seg_v + j
            b = ((i + 1) % seg_u) * seg_v + j
            c = ((i + 1) % seg_u) * seg_v + (j + 1) % seg_v
            d = i * seg_v + (j + 1) % seg_v
            tris += [(a, d, c), (a, c, b)]
    return Mesh(pos, nrm, tris)


def uv_sphere(radius: float = 1.0, rings: int = 10, sectors: int = 16) -> Mesh:
    pos, nrm, tris = [], [], []
    for r in range(rings + 1):
        theta = math.pi * r / rings
        for s in range(sectors):
            phi = 2 * math.pi * s / sectors
            n = (math.sin(theta) * math.cos(phi), math.cos(theta), math.sin(theta) * math.sin(phi))
            pos.append((radius * n[0], radius * n[1], radius * n[2]))
            nrm.append(n)
    for r in range(rings):
        for s in range(sectors):
            a = r * sectors + s
            b = r * sectors + (s + 1) % sectors
            c = (r + 1) * sectors + (s + 1) % sectors
            d = (r + 1) * sectors + s
            if r != 0:
                tris.append((a, b, d))
            if r != rings - 1:
                tris.append((b, c, d))
    return Mesh(pos, nrm, tris)


def cube(size: float = 1.0) -> Mesh:
    h = size / 2
    faces = [
        ((1, 0, 0), [(h, -h, h), (h, -h, -h), (h, h, -h), (h, h, h)]),
        ((-1, 0, 0), [(-h, -h, -h), (-h, -h, h), (-h, h, h), (-h, h, -h)]),
        ((0, 1, 0), [(-h, h, h), (h, h, h), (h, h, -h), (-h, h, -h)]),
        ((0, -1, 0), [(-h, -h, -h), (h, -h, -h), (h, -h, h), (-h, -h, h)]),
        ((0, 0, 1), [(-h, -h, h), (h, -h, h), (h, h, h), (-h, h, h)]),
        ((0, 0, -1), [(h, -h, -h), (-h, -h, -h), (-h, h, -h), (h, h, -h)]),
    ]
    pos, nrm, tris = [], [], []
    for normal, quad in faces:
        base = len(pos)
        pos += quad
        nrm += [normal] * 4
        tris += [(base, base + 1, base + 2), (base, base + 2, base + 3)]
    return Mesh(pos, nrm, tris)


def plane(size: float = 4.0, cells: int = 4) -> Mesh:
    pos, nrm, tris = [], [], []
    for j in range(cells + 1):
        for i in range(cells + 1):
            pos.append((-size / 2 + size * i / cells, 0.0, size / 2 - size * j / cells))
            nrm.append((0.0, 1.0, 0.0))
    for j in range(cells):
        for i in range(cells):
            a = j * (cells + 1) + i
            tris += [(a, a + 1, a + cells + 2), (a, a + cells + 2, a + cells + 1)]
    return Mesh(pos, nrm, tris)


# --- command builder --------------------------------------------------------------
class CommandBuilder:
    """Packs WGPU command words (see :mod:`.model` for the opcode table)."""

    MAX_VERTS_PER_CMD = 32
    MAX_TRIS_PER_CMD = 64

    def __init__(self, config: GpuConfig, image: ProgramImage) -> None:
        self.config = config
        self.image = image
        self.words: list[int] = []
        # Constant registers (r32 and up) are never written by the programs, so
        # a SETREG repeating the value already set in this stream is dropped.
        self._constants: dict[int, int] = {}

    def _op(self, op: int, low: int = 0) -> None:
        self.words.append(((op & 0xFF) << 24) | (low & 0xFFFFFF))

    def clear(self, rgb332: int) -> None:
        self._op(CMD_CLEAR, rgb332 & 0xFF)

    def setreg(self, reg: int, value: int) -> None:
        reg &= 0x7F
        value &= 0xFFFFFFFF
        if reg >= 32:
            if self._constants.get(reg) == value:
                return
            self._constants[reg] = value
        self._op(CMD_SETREG, reg)
        self.words.append(value)

    def state(self, ztest: bool = True, zwrite: bool = True) -> None:
        self._op(CMD_STATE, (1 if ztest else 0) | (2 if zwrite else 0))

    def set_vs(self, name: str) -> None:
        self._op(CMD_SET_VS, self.image.entries[name])

    def set_setup(self, name: str = "setup") -> None:
        self._op(CMD_SET_SETUP, self.image.entries[name])

    def end(self) -> None:
        self._op(CMD_END)

    def verts(self, base: int, verts: list[tuple[int, int, int, int, int, int]]) -> None:
        for start in range(0, len(verts), self.MAX_VERTS_PER_CMD):
            chunk = verts[start : start + self.MAX_VERTS_PER_CMD]
            self._op(CMD_VERTS, (((base + start) & 0xFF) << 16) | len(chunk))
            for x, y, z, nx, ny, nz in chunk:
                self.words.append(((y & 0xFFFF) << 16) | (x & 0xFFFF))
                self.words.append(((nx & 0xFFFF) << 16) | (z & 0xFFFF))
                self.words.append(((nz & 0xFFFF) << 16) | (ny & 0xFFFF))

    def tris(self, base: int, tris: list[tuple[int, int, int]]) -> None:
        for start in range(0, len(tris), self.MAX_TRIS_PER_CMD):
            chunk = tris[start : start + self.MAX_TRIS_PER_CMD]
            self._op(CMD_TRIS, ((base & 0xFF) << 16) | len(chunk))
            for a, b, c in chunk:
                self.words.append((c & 0xFF) << 16 | (b & 0xFF) << 8 | (a & 0xFF))

    def constants(self) -> None:
        for reg, value in sorted(abi_constants(self.config.width, self.config.height).items()):
            self.setreg(reg, value)


@dataclass
class Material:
    diffuse: Vec3 = (200.0, 200.0, 200.0)  # 0..255
    specular: Vec3 = (255.0, 255.0, 255.0)
    shader: str = "vs_lit"


@dataclass
class SceneObject:
    mesh: Mesh
    model: Mat4
    material: Material


@dataclass
class Camera:
    eye: Vec3 = (0.0, 1.5, 5.0)
    target: Vec3 = (0.0, 0.0, 0.0)
    fov_deg: float = 50.0
    near: float = 0.5
    far: float = 30.0


@dataclass
class Scene:
    objects: list[SceneObject]
    camera: Camera
    light_dir: Vec3 = (0.4, 0.8, 0.6)  # world space, towards the light
    ambient: float = 0.18
    background: int = 0x00  # RGB332 clear colour


def _rot3(m: Mat4, v: Vec3) -> Vec3:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def mesh_block_words(config: GpuConfig, image: ProgramImage, mesh: Mesh) -> list[int]:
    """VERTS/TRIS commands for one mesh in model space (no state, no END).

    Triangles are batched so each batch references at most ``vertex_slots``
    vertices. The block depends only on the mesh, so it can be stored once in
    external memory and replayed every frame with ``CALL``.
    """
    cb = CommandBuilder(config, image)
    slots = config.vertex_slots
    batch_map: dict[int, int] = {}
    batch_tris: list[tuple[int, int, int]] = []

    def flush() -> None:
        if not batch_tris:
            return
        ordered = sorted(batch_map.items(), key=lambda kv: kv[1])
        verts = []
        for src, _ in ordered:
            p, n = mesh.positions[src], mesh.normals[src]
            verts.append((q8_8(p[0]), q8_8(p[1]), q8_8(p[2]), q8_8(n[0]), q8_8(n[1]), q8_8(n[2])))
        cb.verts(0, verts)
        cb.tris(0, list(batch_tris))
        batch_map.clear()
        batch_tris.clear()

    for tri in mesh.triangles:
        new = [v for v in dict.fromkeys(tri) if v not in batch_map]
        if len(batch_map) + len(new) > slots:
            flush()
            new = list(dict.fromkeys(tri))
        for v in new:
            batch_map[v] = len(batch_map)
        batch_tris.append(tuple(batch_map[v] for v in tri))
    flush()
    return cb.words


def _frame_commands(config: GpuConfig, image: ProgramImage, scene: Scene, emit_mesh) -> list[int]:
    cb = CommandBuilder(config, image)
    cam = scene.camera
    view = look_at(cam.eye, cam.target)
    proj = perspective(math.radians(cam.fov_deg), config.width / config.height, cam.near, cam.far)
    light = _norm(_rot3(view, _norm(scene.light_dir)))
    half = _norm((light[0], light[1], light[2] + 1.0))  # Blinn half vector, viewer at +z
    cb.state(True, True)
    cb.set_setup("setup")
    cb.constants()
    for reg, value in (("lx", light[0]), ("ly", light[1]), ("lz", light[2])):
        cb.setreg(ABI[reg], q16(value))
    for reg, value in (("hx", half[0]), ("hy", half[1]), ("hz", half[2])):
        cb.setreg(ABI[reg], q16(value))
    cb.setreg(ABI["amb"], q16(scene.ambient))
    cb.clear(scene.background)
    current_vs = None
    for obj in scene.objects:
        mv = mat_mul(view, obj.model)
        mvp = mat_mul(proj, mv)
        if obj.material.shader not in image.entries:
            raise ValueError(f"shader {obj.material.shader!r} is not in the generated program ROM")
        if obj.material.shader != current_vs:
            cb.set_vs(obj.material.shader)
            current_vs = obj.material.shader
        for r in range(4):
            for c in range(4):
                cb.setreg(ABI[f"m{r}{c}"], q16(mvp[r][c]))
        # normal matrix: rotation part of the model-view (uniform scale removed)
        sx = math.sqrt(sum(mv[r][0] ** 2 for r in range(3))) or 1.0
        for r in range(3):
            for c in range(3):
                cb.setreg(ABI[f"n{r}{c}"], q16(mv[r][c] / sx))
        for ch, value in zip("rgb", obj.material.diffuse):
            cb.setreg(ABI[f"kd{ch}"], q16(value))
        for ch, value in zip("rgb", obj.material.specular):
            cb.setreg(ABI[f"ks{ch}"], q16(value))
        emit_mesh(cb, obj.mesh)
    cb.end()
    return cb.words


def build_scene_commands(config: GpuConfig, image: ProgramImage, scene: Scene) -> list[int]:
    """Lower a scene into one immediate-mode command stream (END only at the end)."""
    return _frame_commands(
        config, image, scene, lambda cb, mesh: cb.words.extend(mesh_block_words(config, image, mesh))
    )


@dataclass
class ResidentScene:
    """A scene split into a one-time upload and a small per-frame stream."""

    upload: list[int]  # STORE commands (send once; contents persist on the GPU)
    frame: list[int]  # per-frame state + one CALL per object
    stored_words: int


def build_resident_scene(
    config: GpuConfig, image: ProgramImage, scene: Scene, *, base: int = 0, chunk_words: int | None = None
) -> ResidentScene:
    """Store every distinct mesh block in external memory; frames only CALL it.

    ``frame`` renders exactly what :func:`build_scene_commands` renders once
    ``upload`` has been executed. STOREs are split into chunks that fit a
    kick (``cmd_words``) so the side-band testbench can replay them too.
    """
    if not config.external_words:
        raise ValueError("resident scenes need memory.external_words > 0 (external command memory)")
    chunk = chunk_words or max(16, config.cmd_words - 4)
    upload: list[int] = []
    placed: dict[int, tuple[int, int]] = {}
    addr = base
    for obj in scene.objects:
        if id(obj.mesh) in placed:
            continue
        block = mesh_block_words(config, image, obj.mesh)
        placed[id(obj.mesh)] = (addr, len(block))
        for start in range(0, len(block), chunk):
            part = block[start : start + chunk]
            upload.append(((CMD_STORE & 0xFF) << 24) | len(part))
            upload.append(addr + start)
            upload.extend(part)
        addr = (addr + len(block) + 3) & ~3  # keep blocks burst-aligned
    if addr > config.external_words:
        raise ValueError(f"scene needs {addr} external words; memory has {config.external_words}")
    upload.append((CMD_END & 0xFF) << 24)

    def emit_call(cb: CommandBuilder, mesh: Mesh) -> None:
        at, count = placed[id(mesh)]
        cb.words.append(((CMD_CALL & 0xFF) << 24) | count)
        cb.words.append(at)

    return ResidentScene(upload, _frame_commands(config, image, scene, emit_call), addr - base)


def split_into_kicks(words: list[int], max_words: int) -> list[list[int]]:
    """Split a stream at command boundaries into END-terminated kicks.

    Vertex RAM, registers and the framebuffer persist across kicks, so the
    concatenation of the kicks renders exactly what the whole stream would.
    """
    kicks: list[list[int]] = []
    current: list[int] = []
    i = 0
    while i < len(words):
        length = command_length(words, i)
        if (words[i] >> 24) & 0xFF == CMD_END:
            i += 1
            continue
        if length + 1 > max_words:
            raise ValueError(f"command of {length} words cannot fit a {max_words}-word buffer")
        if len(current) + length + 1 > max_words:
            current.append(CMD_END << 24)
            kicks.append(current)
            current = []
        current.extend(words[i : i + length])
        i += length
    current.append(CMD_END << 24)
    kicks.append(current)
    return kicks


# --- canned scenes ------------------------------------------------------------------
def demo_scene(name: str, frame: int = 0, frames: int = 1) -> Scene:
    """Named demo scenes; ``frame/frames`` animates the rotation."""
    t = 2 * math.pi * frame / max(1, frames)
    if name == "triangle":
        mesh = Mesh(
            positions=[(-1.0, -0.8, 0.0), (1.0, -0.8, 0.0), (0.0, 1.0, 0.0)],
            normals=[(0.0, 0.0, 1.0)] * 3,
            triangles=[(0, 1, 2)],
        )
        return Scene(
            objects=[SceneObject(mesh, rotate_y(t * 0.5), Material((240.0, 80.0, 40.0), (0.0, 0.0, 0.0)))],
            camera=Camera(eye=(0.0, 0.0, 3.0)),
            background=0x02,
        )
    if name == "cube":
        return Scene(
            objects=[SceneObject(cube(1.6), mat_mul(rotate_y(0.6 + t), rotate_x(0.4)), Material((60.0, 160.0, 250.0)))],
            camera=Camera(eye=(0.0, 1.0, 4.0)),
            background=0x01,
        )
    if name == "torus":
        return Scene(
            objects=[
                SceneObject(
                    torus(1.0, 0.42, 20, 12),
                    mat_mul(rotate_y(t), rotate_x(0.9)),
                    Material((235.0, 120.0, 30.0), (255.0, 255.0, 220.0)),
                )
            ],
            camera=Camera(eye=(0.0, 0.6, 3.6)),
            background=0x01,
        )
    if name == "showcase":
        return Scene(
            objects=[
                SceneObject(plane(6.0, 6), translate(0.0, -1.0, 0.0), Material((90.0, 140.0, 90.0), (40.0, 40.0, 40.0))),
                SceneObject(
                    torus(1.0, 0.35, 20, 10),
                    mat_mul(translate(-0.3, 0.0, 0.0), mat_mul(rotate_y(t), rotate_x(1.2))),
                    Material((235.0, 110.0, 30.0)),
                ),
                SceneObject(
                    uv_sphere(0.7, 8, 14),
                    translate(0.9 * math.cos(t), 0.0, 0.9 * math.sin(t)),
                    Material((70.0, 120.0, 245.0)),
                ),
                SceneObject(
                    cube(0.8),
                    mat_mul(translate(1.5, -0.6, -1.0), rotate_y(0.7 - t)),
                    Material((220.0, 60.0, 90.0)),
                ),
            ],
            camera=Camera(eye=(0.0, 1.6, 4.8), target=(0.2, -0.3, 0.0)),
            background=0x01,
        )
    raise ValueError(f"unknown demo scene {name!r}; known: triangle, cube, torus, showcase")


DEMO_SCENES = ("triangle", "cube", "torus", "showcase")


# --- imported assets ------------------------------------------------------------------
def textured_mesh_groups(
    mesh_path: str,
    texture_path: str | None = None,
    *,
    fit_height: float = 2.0,
    default_color: Vec3 = (200.0, 200.0, 200.0),
    cutout_grid: int = 12,
) -> list[tuple[Mesh, Vec3]]:
    """Import an FBX mesh and bake its texture into per-colour mesh groups.

    WGPU has no texture unit: each polygon takes the texel colour found at its
    texture footprint (majority vote over a probe grid), which is exact for
    palette-atlas assets where every face sits inside one swatch. Triangles
    whose footprint contains transparent texels (alpha-cutout cards such as
    foliage) are subdivided on a ``cutout_grid`` barycentric grid and only the
    opaque cells are kept, double-sided, each with its own texel colour.
    Triangles are grouped by colour so each group renders as one lit material. The FBX model
    transform is applied, then the asset is centred on x/z, put on y = 0 and
    scaled to ``fit_height``.
    """
    from .fbx import euler_xyz_matrix, load_fbx_meshes
    from .image import read_png

    texels = read_png(texture_path) if texture_path else None
    groups: dict[Vec3, tuple[dict, list[tuple[int, int, int]], list[Vec3], list[Vec3]]] = {}
    placed: list[tuple[list[Vec3], list[list[int]], list[Vec3] | None, list | None]] = []
    for fm in load_fbx_meshes(mesh_path):
        rot = euler_xyz_matrix(fm.rotation_deg)
        sx, sy, sz = fm.scaling

        def xf(p: Vec3, rot=rot, sx=sx, sy=sy, sz=sz, t=fm.translation) -> Vec3:
            q = (p[0] * sx, p[1] * sy, p[2] * sz)
            return tuple(sum(rot[r][c] * q[c] for c in range(3)) + t[r] for r in range(3))  # type: ignore[return-value]

        def nf(n: Vec3, rot=rot) -> Vec3:
            v = tuple(sum(rot[r][c] * n[c] for c in range(3)) for r in range(3))
            return _norm(v)  # type: ignore[arg-type]

        positions = [xf(p) for p in fm.positions]
        normals = [nf(n) for n in fm.corner_normals] if fm.corner_normals else None
        placed.append((positions, fm.polygons, normals, fm.corner_uvs))
    allp = [p for pos, *_ in placed for p in pos]
    lo = [min(p[i] for p in allp) for i in range(3)]
    hi = [max(p[i] for p in allp) for i in range(3)]
    k = fit_height / max(1e-9, hi[1] - lo[1])
    centre = ((lo[0] + hi[0]) / 2, lo[1], (lo[2] + hi[2]) / 2)

    def sample(uv) -> tuple[float, float, float, float]:
        h, w = len(texels), len(texels[0])
        x = min(w - 1, max(0, int((uv[0] % 1.0) * w)))
        y = min(h - 1, max(0, int((1.0 - (uv[1] % 1.0)) * h)))
        return tuple(float(c) for c in texels[y][x])  # type: ignore[return-value]

    def emit(color: Vec3, corners: list[tuple[Vec3, Vec3]]) -> None:
        """Add one triangle (world position, normal per corner) to its colour group."""
        vmap, tris, gpos, gnrm = groups.setdefault(color, ({}, [], [], []))
        idx = []
        for p, nrm in corners:
            q = ((p[0] - centre[0]) * k, (p[1] - centre[1]) * k, (p[2] - centre[2]) * k)
            key = tuple(round(v, 5) for v in q) + tuple(round(v, 3) for v in nrm)
            if key not in vmap:
                vmap[key] = len(gpos)
                gpos.append(q)
                gnrm.append(nrm)
            idx.append(vmap[key])
        tris.append((idx[0], idx[1], idx[2]))

    def lerp3(a, b, c, s, t):
        return tuple(a[i] + (b[i] - a[i]) * s + (c[i] - a[i]) * t for i in range(len(a)))

    grid = cutout_grid
    for positions, polygons, normals, uvs in placed:
        corner = 0
        for poly in polygons:
            n = len(poly)
            cps = [positions[cp] for cp in poly]
            if normals is not None:
                cns = list(normals[corner : corner + n])
            else:
                a, b, d = cps[0], cps[1], cps[2]
                fn = _norm(_cross((b[0] - a[0], b[1] - a[1], b[2] - a[2]), (d[0] - a[0], d[1] - a[1], d[2] - a[2])))
                cns = [fn] * n
            cuv = list(uvs[corner : corner + n]) if (texels is not None and uvs is not None) else None
            corner += n
            for c in range(1, n - 1):
                tri = (0, c, c + 1)
                P = [cps[i] for i in tri]
                N = [cns[i] for i in tri]
                if cuv is None:
                    emit(default_color, list(zip(P, N)))
                    continue
                U = [cuv[i] for i in tri]
                # Alpha cutout? Probe the triangle's texture footprint on the grid.
                cells = []
                for i in range(grid):
                    for j in range(grid - i):
                        cells.append((i, j, False))
                        if i + j + 1 < grid:
                            cells.append((i, j, True))
                probes = []
                for i, j, flip in cells:
                    if flip:
                        s, t = (i + 2 / 3) / grid, (j + 2 / 3) / grid
                    else:
                        s, t = (i + 1 / 3) / grid, (j + 1 / 3) / grid
                    probes.append(sample(lerp3(U[0], U[1], U[2], s, t)))
                if all(p[3] >= 128 for p in probes):
                    # Opaque face: one colour by majority vote (palette atlases).
                    votes: dict[Vec3, int] = {}
                    for p in probes:
                        votes[p[:3]] = votes.get(p[:3], 0) + 1
                    color = max(sorted(votes), key=lambda col: votes[col])
                    emit(color, list(zip(P, N)))
                    continue
                # Cutout face: keep only opaque grid cells, both windings, so
                # the alpha-tested shape becomes real geometry.
                for (i, j, flip), probe in zip(cells, probes):
                    if probe[3] < 128:
                        continue
                    if flip:
                        st = [((i + 1) / grid, j / grid), ((i + 1) / grid, (j + 1) / grid), (i / grid, (j + 1) / grid)]
                    else:
                        st = [(i / grid, j / grid), ((i + 1) / grid, j / grid), (i / grid, (j + 1) / grid)]
                    pts = [lerp3(P[0], P[1], P[2], s, t) for s, t in st]
                    nrm = [_norm(lerp3(N[0], N[1], N[2], s, t)) for s, t in st]
                    emit(probe[:3], list(zip(pts, nrm)))
                    back = [(-v[0], -v[1], -v[2]) for v in nrm]
                    emit(probe[:3], [(pts[0], back[0]), (pts[2], back[2]), (pts[1], back[1])])
    return [(Mesh(gpos, gnrm, tris), color) for color, (_, tris, gpos, gnrm) in sorted(groups.items())]


@dataclass
class Scenario:
    """A data-only render scenario (see ``demo/de0-nano/gpu/scenarios``)."""

    name: str
    groups: list[tuple[Mesh, Vec3]]
    camera: Camera
    light_dir: Vec3
    ambient: float
    background: int
    diffuse_gain: float
    specular: Vec3
    spin_deg: float
    base_yaw_deg: float
    ground: Material | None
    ground_size: float

    def scene(self, frame: int = 0, frames: int = 1) -> Scene:
        yaw = math.radians(self.base_yaw_deg + self.spin_deg * frame / max(1, frames))
        model = rotate_y(yaw)
        objects = []
        if self.ground is not None:
            objects.append(SceneObject(plane(self.ground_size, 6), identity(), self.ground))
        for mesh, color in self.groups:
            mat = Material(tuple(min(255.0, c * self.diffuse_gain) for c in color), self.specular)  # type: ignore[arg-type]
            objects.append(SceneObject(mesh, model, mat))
        return Scene(objects, self.camera, self.light_dir, self.ambient, self.background)


def load_scenario(path: str) -> Scenario:
    """Load ``scenario.json``; asset paths are relative to the JSON file."""
    import json
    from pathlib import Path

    spec_path = Path(path)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = spec_path.parent
    tex = spec.get("texture")
    groups = textured_mesh_groups(
        str(base / spec["mesh"]),
        str(base / tex) if tex else None,
        fit_height=float(spec.get("fit_height", 2.0)),
        cutout_grid=int(spec.get("cutout_grid", 12)),
    )
    cam = spec.get("camera", {})
    ground = spec.get("ground")
    return Scenario(
        name=str(spec.get("name", spec_path.parent.name)),
        groups=groups,
        camera=Camera(
            eye=tuple(cam.get("eye", (0.0, 1.2, 4.0))),  # type: ignore[arg-type]
            target=tuple(cam.get("target", (0.0, 1.0, 0.0))),  # type: ignore[arg-type]
            fov_deg=float(cam.get("fov_deg", 45.0)),
            near=float(cam.get("near", 0.5)),
            far=float(cam.get("far", 30.0)),
        ),
        light_dir=tuple(spec.get("light_dir", (0.4, 0.8, 0.6))),  # type: ignore[arg-type]
        ambient=float(spec.get("ambient", 0.25)),
        background=int(spec.get("background_rgb332", 0x01)),
        diffuse_gain=float(spec.get("diffuse_gain", 0.85)),
        specular=tuple(spec.get("specular", (60.0, 60.0, 60.0))),  # type: ignore[arg-type]
        spin_deg=float(spec.get("spin_deg", 360.0)),
        base_yaw_deg=float(spec.get("yaw_deg", 0.0)),
        ground=Material(tuple(ground["color"]), (20.0, 20.0, 20.0)) if ground else None,  # type: ignore[arg-type]
        ground_size=float(ground.get("size", 4.0)) if ground else 0.0,
    )


def resolve_scene(spec: str):
    """``spec`` is a demo-scene name or a scenario (``scenario.json`` or its directory).

    Returns ``(name, make)`` where ``make(frame, frames)`` builds the :class:`Scene`.
    """
    from pathlib import Path

    if spec in DEMO_SCENES:
        return spec, lambda frame=0, frames=1: demo_scene(spec, frame, frames)
    path = Path(spec)
    if path.is_dir():
        path = path / "scenario.json"
    if path.suffix == ".json" and path.is_file():
        scenario = load_scenario(str(path))
        return scenario.name, scenario.scene
    raise ValueError(f"unknown scene {spec!r}: use one of {DEMO_SCENES} or a scenario.json path")

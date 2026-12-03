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
    CMD_CLEAR,
    CMD_END,
    CMD_SET_SETUP,
    CMD_SET_VS,
    CMD_SETREG,
    CMD_STATE,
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

    def _op(self, op: int, low: int = 0) -> None:
        self.words.append(((op & 0xFF) << 24) | (low & 0xFFFFFF))

    def clear(self, rgb332: int) -> None:
        self._op(CMD_CLEAR, rgb332 & 0xFF)

    def setreg(self, reg: int, value: int) -> None:
        self._op(CMD_SETREG, reg & 0x7F)
        self.words.append(value & 0xFFFFFFFF)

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


def build_scene_commands(config: GpuConfig, image: ProgramImage, scene: Scene) -> list[int]:
    """Lower a scene into one command stream (ENDs only at the very end)."""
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
    slots = config.vertex_slots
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
        # Batch triangles so that each batch references at most `slots` vertices.
        mesh = obj.mesh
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
    cb.end()
    return cb.words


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

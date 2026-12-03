# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Minimal binary FBX (7.x) mesh reader -- data only, no dependencies.

Reads the node tree, then extracts each ``Geometry`` mesh: control points,
polygon indices, per-corner normals and UVs (any mapping/reference mode), and
the owning ``Model``'s local translation/rotation/scaling. Enough to import a
typical exported asset into :mod:`waugen.gpu.scene`; animation, skinning,
materials and ASCII FBX are out of scope.

Treat input files as untrusted: every length is bounds-checked and zlib
arrays are decompressed with an explicit output limit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import struct
import zlib

_MAGIC = b"Kaydara FBX Binary  \x00"
_ARRAY_TYPES = {"f": ("<f", 4), "d": ("<d", 8), "l": ("<q", 8), "i": ("<i", 4), "b": ("<B", 1)}
_MAX_ARRAY = 1 << 24


class FbxError(ValueError):
    """Raised for malformed or unsupported FBX input."""


@dataclass
class FbxNode:
    name: str
    props: list = field(default_factory=list)
    children: list["FbxNode"] = field(default_factory=list)

    def child(self, name: str) -> "FbxNode | None":
        return next((c for c in self.children if c.name == name), None)

    def all(self, name: str) -> list["FbxNode"]:
        return [c for c in self.children if c.name == name]


def _read_array(data: bytes, pos: int, kind: str) -> tuple[list, int]:
    fmt, size = _ARRAY_TYPES[kind]
    count, encoding, clen = struct.unpack_from("<III", data, pos)
    pos += 12
    if count > _MAX_ARRAY or pos + clen > len(data):
        raise FbxError("array length out of range")
    raw = data[pos : pos + clen]
    pos += clen
    if encoding == 1:
        d = zlib.decompressobj()
        raw = d.decompress(raw, count * size + 1)
        if len(raw) != count * size:
            raise FbxError("compressed array has the wrong size")
    elif encoding != 0:
        raise FbxError(f"unknown array encoding {encoding}")
    if len(raw) != count * size:
        raise FbxError("array payload has the wrong size")
    return list(struct.unpack(f"<{count}{fmt[1]}", raw)), pos


def _read_prop(data: bytes, pos: int):
    kind = chr(data[pos])
    pos += 1
    scalar = {"Y": ("<h", 2), "C": ("<?", 1), "I": ("<i", 4), "F": ("<f", 4), "D": ("<d", 8), "L": ("<q", 8)}
    if kind in scalar:
        fmt, size = scalar[kind]
        return struct.unpack_from(fmt, data, pos)[0], pos + size
    if kind in _ARRAY_TYPES:
        return _read_array(data, pos, kind)
    if kind in ("S", "R"):
        (length,) = struct.unpack_from("<I", data, pos)
        pos += 4
        if pos + length > len(data):
            raise FbxError("string length out of range")
        raw = data[pos : pos + length]
        return (raw.decode("utf-8", "replace") if kind == "S" else raw), pos + length
    raise FbxError(f"unknown property type {kind!r}")


def _read_node(data: bytes, pos: int, wide: bool) -> tuple[FbxNode | None, int]:
    if wide:
        end, nprops, _plen = struct.unpack_from("<QQQ", data, pos)
        pos += 24
    else:
        end, nprops, _plen = struct.unpack_from("<III", data, pos)
        pos += 12
    name_len = data[pos]
    pos += 1
    if end == 0:
        return None, pos
    if end > len(data) or end <= pos:
        raise FbxError("node end offset out of range")
    name = data[pos : pos + name_len].decode("ascii", "replace")
    pos += name_len
    node = FbxNode(name)
    for _ in range(nprops):
        value, pos = _read_prop(data, pos)
        node.props.append(value)
    while pos < end:
        child, pos = _read_node(data, pos, wide)
        if child is None:
            break
        node.children.append(child)
    return node, end


def parse_fbx(path: str | Path) -> FbxNode:
    data = Path(path).read_bytes()
    if not data.startswith(_MAGIC):
        raise FbxError("not a binary FBX file (ASCII FBX is not supported)")
    (version,) = struct.unpack_from("<I", data, 23)
    wide = version >= 7500
    root = FbxNode("<root>", props=[version])
    pos = 27
    while pos < len(data):
        node, pos = _read_node(data, pos, wide)
        if node is None:
            break
        root.children.append(node)
    return root


@dataclass
class FbxMesh:
    name: str
    positions: list[tuple[float, float, float]]
    polygons: list[list[int]]  # control-point indices per polygon
    corner_normals: list[tuple[float, float, float]] | None  # one per polygon corner
    corner_uvs: list[tuple[float, float]] | None
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scaling: tuple[float, float, float] = (1.0, 1.0, 1.0)


def _layer(geom: FbxNode, layer: str, data_name: str, index_name: str, width: int, n_corners: int, poly_idx: list[int]):
    node = geom.child(layer)
    if node is None or node.child(data_name) is None:
        return None
    values = node.child(data_name).props[0]
    items = [tuple(values[i : i + width]) for i in range(0, len(values), width)]
    mapping = (node.child("MappingInformationType").props[0] if node.child("MappingInformationType") else "ByPolygonVertex")
    ref = node.child("ReferenceInformationType").props[0] if node.child("ReferenceInformationType") else "Direct"
    if ref in ("IndexToDirect", "Index") and node.child(index_name) is not None:
        index = node.child(index_name).props[0]
        items = [items[i] for i in index]
    if mapping == "ByPolygonVertex":
        return items[:n_corners]
    if mapping in ("ByVertice", "ByVertex", "ByControlPoint"):
        return [items[cp] for cp in poly_idx]
    if mapping == "AllSame":
        return [items[0]] * n_corners
    return None  # ByPolygon / ByEdge: not needed for the importer


def _p70(model: FbxNode, key: str, default: tuple[float, float, float]) -> tuple[float, float, float]:
    props = model.child("Properties70")
    if props is None:
        return default
    for p in props.all("P"):
        if p.props and p.props[0] == key:
            return tuple(float(v) for v in p.props[-3:])  # type: ignore[return-value]
    return default


def load_fbx_meshes(path: str | Path) -> list[FbxMesh]:
    root = parse_fbx(path)
    objects = root.child("Objects")
    if objects is None:
        raise FbxError("FBX has no Objects section")
    models = {m.props[0]: m for m in objects.all("Model")}
    parent: dict[int, int] = {}
    conns = root.child("Connections")
    if conns is not None:
        for c in conns.all("C"):
            if c.props[0] == "OO":
                parent[c.props[1]] = c.props[2]
    meshes = []
    for geom in objects.all("Geometry"):
        if len(geom.props) < 3 or geom.props[2] != "Mesh" or geom.child("Vertices") is None:
            continue
        verts = geom.child("Vertices").props[0]
        positions = [tuple(verts[i : i + 3]) for i in range(0, len(verts), 3)]
        raw = geom.child("PolygonVertexIndex").props[0]
        polygons, poly, flat = [], [], []
        for v in raw:
            cp = v if v >= 0 else ~v
            if not 0 <= cp < len(positions):
                raise FbxError("polygon index out of range")
            poly.append(cp)
            flat.append(cp)
            if v < 0:
                polygons.append(poly)
                poly = []
        n = len(flat)
        normals = _layer(geom, "LayerElementNormal", "Normals", "NormalsIndex", 3, n, flat)
        uvs = _layer(geom, "LayerElementUV", "UV", "UVIndex", 2, n, flat)
        model = models.get(parent.get(geom.props[0], -1))
        name = geom.props[1].split("\x00")[0] if isinstance(geom.props[1], str) else "mesh"
        mesh = FbxMesh(name, positions, polygons, normals, uvs)  # type: ignore[arg-type]
        if model is not None:
            mesh.translation = _p70(model, "Lcl Translation", mesh.translation)
            mesh.rotation_deg = _p70(model, "Lcl Rotation", mesh.rotation_deg)
            mesh.scaling = _p70(model, "Lcl Scaling", mesh.scaling)
        meshes.append(mesh)
    if not meshes:
        raise FbxError("FBX contains no polygon mesh")
    return meshes


def euler_xyz_matrix(deg: tuple[float, float, float]) -> list[list[float]]:
    """FBX default rotation order eXYZ (applied X, then Y, then Z)."""
    rx, ry, rz = (math.radians(a) for a in deg)
    cx, sx, cy, sy, cz, sz = math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry), math.cos(rz), math.sin(rz)
    mx = [[1, 0, 0], [0, cx, -sx], [0, sx, cx]]
    my = [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]
    mz = [[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]]

    def mul(a, b):
        return [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)] for r in range(3)]

    return mul(mz, mul(my, mx))

"""WGPU mode: draw a traced GPU run frame by frame (Qt, off-screen).

The layout is the WAU one turned into a GPU: the coordinator (the command
processor, ``wgpu_front``) sits west of the fabric and reaches every line of
geometry cores only through that line's hub; each line carries two highway
planes -- control (coordinator -> cores: constants and job starts) and data
(cores -> hub: shader OUT words and the end-of-job packet). East of the
fabric, the raster array receives the set-up triangles in submission order
and the framebuffer fills in as its lanes write pixels.

Every mark on screen comes from :mod:`gpu_trace` records of the real RTL; the
drawing never infers activity on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen

from .gpu_trace import FramebufferReplay, GpuRun, rgb332_to_rgb

CANVAS_W, CANVAS_H = 1600, 900

BG = QColor("#15171c")
PANEL = QColor("#1d2027")
TEXT = QColor("#f0f0f0")
DIM = QColor("#a0a4ad")
RAIL = QColor("#3a4150")
IDLE = QColor("#2c2f36")
VS_COLOR = QColor("#5fd0a0")       # vertex shader job
SETUP_COLOR = QColor("#c98a16")    # triangle set-up job
CTL_PKT = QColor("#5fd0a0")        # control plane: coordinator -> core
WRITE_PKT = QColor("#3c8f6e")      # control plane: constant broadcast
DATA_PKT = QColor("#3f9cff")       # data plane: OUT word -> hub
DONE_PKT = QColor("#ffffff")       # data plane: end-of-job packet
TRI_PKT = QColor("#ffc94d")        # set-up triangle retired to the raster
CULL = QColor("#ff5f5f")
LANE_HIT = QColor("#ffe27a")

PACKET_LIFE = 14   # cycles a packet takes to cross its drawn path

_MONO = ["Menlo", "Consolas", "DejaVu Sans Mono", "Liberation Mono", "monospace"]


def _font(size: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setFamilies(_MONO)
    font.setPointSize(size)
    font.setBold(bold)
    return font


def _job_color(name: str) -> QColor:
    if name == "raster":
        return LANE_HIT
    return VS_COLOR if name.startswith("vs") else SETUP_COLOR


@dataclass
class _Geometry:
    coord: QRectF
    hubs: List[QPointF]
    ctl_rails: List[float]       # y of each line's control rail
    data_rails: List[float]      # y of each line's data rail
    routers_x: List[float]       # x of each line position's router
    cores: List[QRectF]
    raster: QRectF
    fb: QRectF
    gantt: QRectF


class GpuFrameRenderer:
    """Paints one frame of a :class:`GpuRun` at a given trace cycle."""

    def __init__(self, run: GpuRun) -> None:
        self.run = run
        self.trace = run.trace
        # skip the reset/upload preamble: start one clock before the first
        # command word is consumed
        first = next((i for i, c in enumerate(self.trace.cycles) if c.cmd_consumed), 0)
        self.cycles = self.trace.cycles[max(0, first - 1):]
        self.c0 = self.cycles[0].cycle if self.cycles else 0
        self.c1 = self.cycles[-1].cycle if self.cycles else 0
        self.geo = self._layout()
        self._replay = FramebufferReplay(run.width, run.height, run.lanes_x, run.lanes_y)
        self._replay_idx = 0
        self._job: List[str] = [""] * self.trace.cores
        self._jobs_done = [0] * self.trace.cores
        self._retired = 0
        self._culled = 0
        self._fb_image = QImage(run.width, run.height, QImage.Format_RGB32)
        self._fb_image.fill(QColor("#000000"))
        self._gantt: List[List[Tuple[int, str]]] = self._gantt_segments()

    # ----- static layout -----

    def _layout(self) -> _Geometry:
        t = self.trace
        line_size = t.line_size
        coord = QRectF(40, 250, 200, 300)
        fabric_x0, fabric_x1 = 330, 900
        top, bottom = 150, 640
        span = (bottom - top) / t.lines
        hubs, ctl_rails, data_rails = [], [], []
        step = (fabric_x1 - fabric_x0 - 60) / max(1, line_size)
        routers_x = [fabric_x0 + 60 + step * (i + 0.5) for i in range(line_size)]
        cores: List[QRectF] = [QRectF()] * t.cores
        for line in range(t.lines):
            yc = top + span * (line + 0.5)
            ctl_y, data_y = yc - 70, yc - 46
            hubs.append(QPointF(fabric_x0, (ctl_y + data_y) / 2))
            ctl_rails.append(ctl_y)
            data_rails.append(data_y)
            for pos in range(line_size):
                core = line * line_size + pos
                cores[core] = QRectF(routers_x[pos] - 95, yc - 18, 190, 96)
        raster = QRectF(980, 150, 200, 130)
        fb = QRectF(980, 300, 384, 384) if self.run.width <= 128 else QRectF(980, 300, 384, 384)
        gantt = QRectF(40, 720, CANVAS_W - 80, 150)
        return _Geometry(coord, hubs, ctl_rails, data_rails, routers_x, cores, raster, fb, gantt)

    def _gantt_segments(self) -> List[List[Tuple[int, str]]]:
        """Per core, the job it runs at every cycle (``""`` = idle); last row = raster."""
        rows: List[List[Tuple[int, str]]] = [[] for _ in range(self.trace.cores + 1)]
        job = [""] * self.trace.cores
        for cyc in self.cycles:
            for core, entry in cyc.starts:
                job[core] = self.run.entry_names.get(entry, f"@{entry}")
            for core in range(self.trace.cores):
                name = job[core] if (cyc.gp_busy >> core) & 1 else ""
                rows[core].append((cyc.cycle, name))
            rows[-1].append((cyc.cycle, "raster" if cyc.raster_busy else ""))
        return rows

    # ----- paths -----

    def _line_of(self, core: int) -> int:
        return core // self.trace.line_size

    def _router_point(self, core: int, rail: List[float]) -> QPointF:
        pos = core % self.trace.line_size
        return QPointF(self.geo.routers_x[pos], rail[self._line_of(core)])

    def _ctl_path(self, core: int) -> List[QPointF]:
        g = self.geo
        line = self._line_of(core)
        hub = QPointF(g.hubs[line].x(), g.ctl_rails[line])
        stop = self._router_point(core, g.ctl_rails)
        return [QPointF(g.coord.right(), g.coord.center().y() - 40), hub, stop,
                QPointF(stop.x() - 30, g.cores[core].top())]

    def _data_path(self, core: int) -> List[QPointF]:
        g = self.geo
        line = self._line_of(core)
        start = self._router_point(core, g.data_rails)
        return [QPointF(start.x() + 30, g.cores[core].top()), start,
                QPointF(g.hubs[line].x(), g.data_rails[line])]

    def _hub_path(self, line: int) -> List[QPointF]:
        g = self.geo
        return [QPointF(g.hubs[line].x(), g.data_rails[line]),
                QPointF(g.coord.right(), g.coord.center().y() + 40)]

    def _tri_path(self) -> List[QPointF]:
        g = self.geo
        return [QPointF(g.coord.right(), g.coord.top() + 30),
                QPointF(g.coord.right() + 40, 100), QPointF(g.raster.left() - 40, 100),
                QPointF(g.raster.left(), g.raster.top() + 40)]

    @staticmethod
    def _along(points: List[QPointF], frac: float) -> QPointF:
        lengths = []
        for a, b in zip(points, points[1:]):
            lengths.append(((b.x() - a.x()) ** 2 + (b.y() - a.y()) ** 2) ** 0.5)
        total = sum(lengths) or 1.0
        target = max(0.0, min(1.0, frac)) * total
        for (a, b), seg in zip(zip(points, points[1:]), lengths):
            if target <= seg or seg == 0:
                u = target / seg if seg else 0.0
                return QPointF(a.x() + (b.x() - a.x()) * u, a.y() + (b.y() - a.y()) * u)
            target -= seg
        return points[-1]

    # ----- frame -----

    def frame_cycles(self, cycles_per_frame: int) -> List[int]:
        """Trace cycle numbers to render, one per frame, plus a short hold."""
        out = list(range(self.c0, self.c1 + 1, max(1, cycles_per_frame)))
        if not out or out[-1] != self.c1:
            out.append(self.c1)
        return out + [self.c1] * 12

    def render(self, now: int) -> QImage:
        """Paint the frame for trace cycle ``now`` (call with increasing cycles)."""
        self._advance_state(now)
        img = QImage(CANVAS_W, CANVAS_H, QImage.Format_RGB32)
        img.fill(BG)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        self._paint_static(p, now)
        self._paint_packets(p, now)
        self._paint_framebuffer(p)
        self._paint_gantt(p, now)
        p.end()
        return img

    def _advance_state(self, now: int) -> None:
        while self._replay_idx < len(self.cycles) and self.cycles[self._replay_idx].cycle <= now:
            cyc = self.cycles[self._replay_idx]
            self._replay.apply(cyc.pixels)
            for addr, mask, data in cyc.pixels:
                self._paint_pixels(addr, mask, data)
            for core, entry in cyc.starts:
                self._job[core] = self.run.entry_names.get(entry, f"@{entry}")
            for line, src, done in cyc.hub_in:
                if done and 0 <= src < len(self._jobs_done):
                    self._jobs_done[src] += 1
            self._retired += cyc.retired
            self._culled += cyc.culled
            self._replay_idx += 1

    def _paint_pixels(self, addr: int, mask: int, data: int) -> None:
        r = self._replay
        by, bx = divmod(addr, r.blocks_x)
        for lane in range(r.lanes):
            if (mask >> lane) & 1:
                y = by * r.lanes_y + lane // r.lanes_x
                x = bx * r.lanes_x + lane % r.lanes_x
                self._fb_image.setPixelColor(x, y, QColor(*rgb332_to_rgb((data >> (8 * lane)) & 0xFF)))

    def _current(self, now: int):
        idx = max(0, min(self._replay_idx - 1, len(self.cycles) - 1))
        return self.cycles[idx] if self.cycles else None

    def _paint_static(self, p: QPainter, now: int) -> None:
        g, t = self.geo, self.trace
        cur = self._current(now)
        title = _font(17, True)
        small = _font(10)
        mid = _font(12)
        p.setFont(title)
        p.setPen(TEXT)
        p.drawText(40, 42, f"WGPU on the WAU fabric  -  scene '{Path(self.run.scene).name}'")
        p.setFont(mid)
        p.setPen(DIM)
        p.drawText(40, 68, f"cycle {now - self.c0:>5} / {self.c1 - self.c0}    "
                           f"{t.cores} geometry cores = WAU grid {t.line_size} x {t.lines} "
                           f"(`lines` highway, one hub per line)    {t.lanes} pixel lanes")

        # coordinator
        p.setPen(QPen(TEXT, 2))
        p.setBrush(PANEL)
        p.drawRoundedRect(g.coord, 10, 10)
        p.setFont(_font(13, True))
        p.drawText(QRectF(g.coord.left(), g.coord.top() + 10, g.coord.width(), 24),
                   Qt.AlignHCenter, "coordinator")
        p.setFont(small)
        p.setPen(DIM)
        lines = ["wgpu_front", "(command processor)", ""]
        if cur is not None:
            lines += [f"cmd words  {cur.cmd_consumed}",
                      f"retire tok core {cur.token}",
                      f"tris retired {self._retired}",
                      f"tris culled  {self._culled}"]
        for i, text in enumerate(lines):
            p.drawText(QPointF(g.coord.left() + 16, g.coord.top() + 56 + 18 * i), text)
        p.drawText(QPointF(g.coord.left(), g.coord.bottom() + 24), "host -> command ring")

        # per-line hubs and the two highway planes
        for line in range(t.lines):
            hub = g.hubs[line]
            for rail, label in ((g.ctl_rails[line], "control"), (g.data_rails[line], "data")):
                p.setPen(QPen(RAIL, 6, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(hub.x(), rail), QPointF(g.routers_x[-1] + 40, rail))
                p.setPen(DIM)
                p.setFont(small)
                p.drawText(QPointF(g.routers_x[-1] + 50, rail + 4), label)
                for rx in g.routers_x:
                    p.setPen(QPen(QColor("#6b7385"), 1))
                    p.setBrush(QColor("#2a2f3a"))
                    p.drawRect(QRectF(rx - 7, rail - 7, 14, 14))
            p.setPen(QPen(TEXT, 2))
            p.setBrush(QColor("#2a2f3a"))
            p.drawEllipse(QRectF(hub.x() - 16, hub.y() - 22, 32, 44))
            p.setFont(small)
            p.drawText(QPointF(hub.x() + 22, hub.y() + 34), f"hub {line}")
            # coordinator <-> hub link
            p.setPen(QPen(RAIL, 3, Qt.DashLine))
            p.drawLine(QPointF(g.coord.right(), g.coord.center().y()), hub)

        # cores
        for core in range(t.cores):
            box = g.cores[core]
            busy = cur is not None and (cur.gp_busy >> core) & 1
            engaged = cur is not None and (cur.engaged >> core) & 1
            job = self._job[core]
            fill = _job_color(job).darker(150) if busy else (QColor("#3a3320") if engaged else IDLE)
            p.setPen(QPen(_job_color(job) if busy else QColor("#555a66"), 2))
            p.setBrush(fill)
            p.drawRoundedRect(box, 8, 8)
            p.setPen(TEXT)
            p.setFont(_font(11, True))
            x, y = core % t.line_size, core // t.line_size
            p.drawText(QPointF(box.left() + 10, box.top() + 20), f"core {core}  ({x},{y})")
            p.setFont(small)
            p.setPen(DIM)
            state = job if busy else ("waits to retire" if engaged else "idle")
            p.drawText(QPointF(box.left() + 10, box.top() + 40), f"station + wgpu_gp")
            p.setPen(TEXT if busy else DIM)
            p.drawText(QPointF(box.left() + 10, box.top() + 60), f"job: {state}")
            p.setPen(DIM)
            p.drawText(QPointF(box.left() + 10, box.top() + 80), f"jobs done {self._jobs_done[core]}")
            if cur is not None and cur.token == core and engaged:
                p.setPen(TRI_PKT)
                p.drawText(QPointF(box.right() - 58, box.top() + 20), "token")
            # local port taps onto both rails
            p.setPen(QPen(QColor("#555a66"), 2))
            rx = g.routers_x[core % t.line_size]
            line = core // t.line_size
            p.drawLine(QPointF(rx - 30, box.top()), QPointF(rx - 30, g.ctl_rails[line]))
            p.drawLine(QPointF(rx + 30, box.top()), QPointF(rx + 30, g.data_rails[line]))
            p.drawLine(QPointF(rx - 30, g.ctl_rails[line]), QPointF(rx, g.ctl_rails[line]))
            p.drawLine(QPointF(rx + 30, g.data_rails[line]), QPointF(rx, g.data_rails[line]))

        # raster array: one cell per lane, lit when that lane writes a pixel now
        p.setPen(QPen(TEXT, 2))
        p.setBrush(PANEL)
        p.drawRoundedRect(g.raster, 10, 10)
        p.setFont(_font(12, True))
        p.drawText(QPointF(g.raster.left() + 12, g.raster.top() + 22), "raster array")
        lit = 0
        if cur is not None:
            for _, mask, _ in cur.pixels:
                lit |= mask
        lx, ly = self.run.lanes_x, self.run.lanes_y
        cw = (g.raster.width() - 24) / lx
        ch = (g.raster.height() - 44) / ly
        for lane in range(lx * ly):
            cell = QRectF(g.raster.left() + 12 + (lane % lx) * cw,
                          g.raster.top() + 34 + (lane // lx) * ch, cw - 3, ch - 3)
            p.setPen(Qt.NoPen)
            p.setBrush(LANE_HIT if (lit >> lane) & 1 else
                       (QColor("#4a3f22") if cur is not None and cur.raster_busy else IDLE))
            p.drawRect(cell)
        p.setPen(DIM)
        p.setFont(small)
        p.drawText(QPointF(g.raster.right() + 12, g.raster.top() + 40), f"{lx * ly} pixel lanes,")
        p.drawText(QPointF(g.raster.right() + 12, g.raster.top() + 56), "lockstep, each owns")
        p.drawText(QPointF(g.raster.right() + 12, g.raster.top() + 72), "an interleaved slice")
        p.drawText(QPointF(g.raster.right() + 12, g.raster.top() + 88), "of colour + depth")

        # legend
        legend = [("control: start job", CTL_PKT), ("control: constants", WRITE_PKT),
                  ("data: OUT word", DATA_PKT), ("data: end of job", DONE_PKT),
                  ("triangle -> raster (in order)", TRI_PKT), ("vertex shader", VS_COLOR),
                  ("triangle set-up", SETUP_COLOR)]
        x = 40.0
        p.setFont(small)
        for text, color in legend:
            p.setPen(color)
            p.drawText(QPointF(x, 104), "■ " + text)
            x += 26 + 7.4 * (len(text) + 2)

    def _paint_packets(self, p: QPainter, now: int) -> None:
        lo = now - PACKET_LIFE
        start = self._replay_idx - 1
        while start > 0 and self.cycles[start - 1].cycle >= lo:
            start -= 1
        for cyc in self.cycles[max(0, start):self._replay_idx]:
            frac = (now - cyc.cycle) / PACKET_LIFE
            if frac > 1.0:
                continue
            for core in cyc.reg_writes:
                self._dot(p, self._along(self._ctl_path(core), frac), WRITE_PKT, 4)
            for core, _entry in cyc.starts:
                self._dot(p, self._along(self._ctl_path(core), frac), CTL_PKT, 8)
            for core, done, _port in cyc.core_out:
                self._dot(p, self._along(self._data_path(core), frac),
                          DONE_PKT if done else DATA_PKT, 7 if done else 5)
            for line, _src, done in cyc.hub_in:
                self._dot(p, self._along(self._hub_path(line), frac),
                          DONE_PKT if done else DATA_PKT, 6 if done else 4)
            for _ in range(cyc.retired):
                self._dot(p, self._along(self._tri_path(), frac), TRI_PKT, 10, "tri")
            if cyc.culled:
                g = self.geo
                p.setPen(CULL)
                p.setFont(_font(11, True))
                p.drawText(QPointF(g.coord.left() + 16, g.coord.bottom() - 14), "culled")

    @staticmethod
    def _dot(p: QPainter, pt: QPointF, color: QColor, radius: float, label: str = "") -> None:
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(pt, radius, radius)
        if label:
            p.setPen(color)
            p.setFont(_font(10, True))
            p.drawText(QPointF(pt.x() + radius + 3, pt.y() - radius), label)

    def _paint_framebuffer(self, p: QPainter) -> None:
        g = self.geo
        p.setPen(QPen(QColor("#555a66"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(g.fb.adjusted(-2, -2, 2, 2))
        p.drawImage(g.fb, self._fb_image)
        tile = self._replay.last_tile
        cur = self.cycles[self._replay_idx - 1] if self._replay_idx else None
        if tile is not None and cur is not None and cur.pixels:
            sx = g.fb.width() / self.run.width
            sy = g.fb.height() / self.run.height
            p.setPen(QPen(LANE_HIT, 2))
            p.drawRect(QRectF(g.fb.left() + tile[0] * sx, g.fb.top() + tile[1] * sy,
                              self.run.lanes_x * sx, self.run.lanes_y * sy))
        p.setPen(DIM)
        p.setFont(_font(10))
        p.drawText(QPointF(g.fb.left(), g.fb.bottom() + 20),
                   f"framebuffer {self.run.width}x{self.run.height} RGB332, as the board reads it back")

    def _paint_gantt(self, p: QPainter, now: int) -> None:
        g = self.geo.gantt
        rows = len(self._gantt)
        span = max(1, self.c1 - self.c0)
        row_h = (g.height() - 20) / max(1, rows)
        p.setFont(_font(10))
        for core, row in enumerate(self._gantt):
            y = g.top() + core * row_h
            p.setPen(DIM)
            label = "raster" if core == rows - 1 else f"core {core}"
            p.drawText(QPointF(g.left(), y + row_h * 0.7), label)
            run_start, run_name = None, ""
            for cycle, name in row + [(self.c1 + 1, "")]:
                if name != run_name:
                    if run_name and run_start is not None:
                        x0 = g.left() + 70 + (run_start - self.c0) / span * (g.width() - 70)
                        x1 = g.left() + 70 + (min(cycle, now) - self.c0) / span * (g.width() - 70)
                        if x1 > x0:
                            p.setPen(Qt.NoPen)
                            p.setBrush(_job_color(run_name))
                            p.drawRect(QRectF(x0, y + 3, x1 - x0, row_h - 6))
                    run_start, run_name = cycle, name
                if cycle > now:
                    break
        x = g.left() + 70 + (now - self.c0) / span * (g.width() - 70)
        p.setPen(QPen(TEXT, 1))
        p.drawLine(QPointF(x, g.top()), QPointF(x, g.bottom() - 18))
        p.setPen(DIM)
        p.drawText(QPointF(g.left() + 70, g.bottom()), "occupancy over the frame: geometry cores "
                   "(green = vertex shader, amber = triangle set-up) and the raster array")


def ensure_gui_app():
    """A GUI application for off-screen painting; never opens a window.

    The ``offscreen`` platform plugin ships no font directory on Windows, so
    point it at the system fonts or every glyph renders as a box.
    """
    import os
    import sys

    from PySide6.QtGui import QGuiApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if sys.platform == "win32" and "QT_QPA_FONTDIR" not in os.environ:
        os.environ["QT_QPA_FONTDIR"] = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    return QGuiApplication.instance() or QGuiApplication([])


def record_gpu_run(
    run: GpuRun,
    out_path: Path,
    *,
    cycles_per_frame: int = 4,
    framerate: int = 24,
    gif_max_width: Optional[int] = None,
) -> Path:
    """Render every frame off-screen and encode an MP4/GIF (by extension)."""
    app = ensure_gui_app()  # noqa: F841
    from .recorder import FrameRecorder

    renderer = GpuFrameRenderer(run)
    # frames are drawn at their final size: no downscale, no dither
    rec = FrameRecorder(
        framerate=framerate,
        gif_max_width=gif_max_width or CANVAS_W,
        gif_dither="none",
        gif_max_colors=128,
    )
    rec.start()
    for cycle in renderer.frame_cycles(cycles_per_frame):
        rec.add_image(renderer.render(cycle))
    return rec.stop_and_encode(out_path)

"""TPA ship picture (hq/assets/icons/ship.webp): a front-on ferry in the style of the bus and train pictures. Drawn with cairo by Claude for TPA, 11 Dec 2026 (Rob: "The loading screen needs boats, suitably done like the others"). Run: python3 tools/draw_ship_icon.py out.png, then crop, square and size to 96 px."""
import math
import sys
import cairocffi as cairo

S = 512
surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, S, S)
c = cairo.Context(surf)
c.set_antialias(cairo.ANTIALIAS_BEST)
cx = S / 2


def lin(x0, y0, x1, y1, stops):
    g = cairo.LinearGradient(x0, y0, x1, y1)
    for o, col in stops:
        g.add_color_stop_rgba(o, *col)
    return g


def hexc(h, a=1.0):
    h = h.lstrip('#')
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (a,)


def rrect(x, y, w, h, r):
    c.new_sub_path()
    c.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    c.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    c.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    c.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    c.close_path()


def sym_poly(pts):
    """pts on the right half (x offsets from centre), mirrored."""
    c.move_to(cx + pts[0][0], pts[0][1])
    for x, y in pts[1:]:
        c.line_to(cx + x, y)
    for x, y in reversed(pts):
        c.line_to(cx - x, y)
    c.close_path()


OUT = hexc('#0b1830')
# --- funnel (behind the bridge)
rrect(cx - 34, 30, 68, 70, 14)
c.set_source(lin(cx - 34, 0, cx + 34, 0, [(0, hexc('#c8321f')), (0.35, hexc('#ff6a4a')), (1, hexc('#a3220f'))]))
c.fill_preserve()
c.set_source_rgba(*OUT)
c.set_line_width(4)
c.stroke()
rrect(cx - 34, 30, 68, 20, 10)
c.set_source_rgba(*hexc('#141a22'))
c.fill()

# --- top deck (bridge)
sym_poly([(0, 92), (92, 92), (104, 150), (0, 150)])
c.set_source(lin(0, 92, 0, 150, [(0, hexc('#ffffff')), (1, hexc('#dfe6ee'))]))
c.fill_preserve()
c.set_source_rgba(*OUT)
c.set_line_width(5)
c.stroke()
# bridge windows (raked)
sym_poly([(0, 104), (78, 104), (86, 132), (0, 132)])
c.set_source(lin(0, 104, 0, 132, [(0, hexc('#1f3550')), (0.55, hexc('#2f5a86')), (1, hexc('#18283c'))]))
c.fill()
for x in (-46, 0, 46):
    c.rectangle(cx + x - 2.5, 104, 5, 28)
    c.set_source_rgba(*hexc('#e9eef4'))
    c.fill()
c.move_to(cx - 70, 108)
c.line_to(cx - 30, 108)
c.set_source_rgba(1, 1, 1, 0.55)
c.set_line_width(4)
c.stroke()

# --- middle deck
sym_poly([(0, 150), (118, 150), (132, 218), (0, 218)])
c.set_source(lin(0, 150, 0, 218, [(0, hexc('#ffffff')), (1, hexc('#d7dfe8'))]))
c.fill_preserve()
c.set_source_rgba(*OUT)
c.set_line_width(5)
c.stroke()
# window band
sym_poly([(0, 168), (114, 168), (120, 196), (0, 196)])
c.set_source(lin(0, 168, 0, 196, [(0, hexc('#1f3550')), (0.5, hexc('#3a6a9a')), (1, hexc('#18283c'))]))
c.fill()
for i in range(-4, 5):
    c.rectangle(cx + i * 26 - 2, 168, 4, 28)
    c.set_source_rgba(*hexc('#e9eef4'))
    c.fill()

# --- hull (navy, flared bow, narrow keel)
c.move_to(cx - 170, 214)
c.curve_to(cx - 160, 300, cx - 96, 392, cx - 30, 440)
c.curve_to(cx - 12, 452, cx + 12, 452, cx + 30, 440)
c.curve_to(cx + 96, 392, cx + 160, 300, cx + 170, 214)
c.close_path()
c.set_source(lin(cx - 170, 0, cx + 170, 0, [(0, hexc('#0f2a66')), (0.3, hexc('#2c5fd0')), (0.55, hexc('#1f48a8')), (1, hexc('#0c2257'))]))
c.fill_preserve()
c.set_source_rgba(*OUT)
c.set_line_width(6)
c.stroke()
# white sheer line and red boot top
c.move_to(cx - 166, 232)
c.curve_to(cx - 60, 246, cx + 60, 246, cx + 166, 232)
c.set_source_rgba(1, 1, 1, 0.95)
c.set_line_width(9)
c.stroke()
c.move_to(cx - 70, 404)
c.curve_to(cx - 30, 414, cx + 30, 414, cx + 70, 404)
c.set_source_rgba(*hexc('#d23b23'))
c.set_line_width(12)
c.stroke()
# anchors (hawse pipes)
for sx in (-1, 1):
    c.arc(cx + sx * 104, 282, 13, 0, 2 * math.pi)
    c.set_source_rgba(*hexc('#0a1630'))
    c.fill_preserve()
    c.set_source_rgba(1, 1, 1, 0.5)
    c.set_line_width(3)
    c.stroke()
# bow stem line
c.move_to(cx, 252)
c.line_to(cx, 436)
c.set_source_rgba(1, 1, 1, 0.18)
c.set_line_width(5)
c.stroke()
# gloss
c.move_to(cx - 150, 250)
c.curve_to(cx - 140, 310, cx - 100, 370, cx - 50, 412)
c.set_source_rgba(1, 1, 1, 0.28)
c.set_line_width(14)
c.stroke()
# mast with light
c.move_to(cx, 30)
c.line_to(cx, 6)
c.set_source_rgba(*OUT)
c.set_line_width(6)
c.stroke()
c.arc(cx, 8, 7, 0, 2 * math.pi)
c.set_source_rgba(*hexc('#ffd65a'))
c.fill()
# front light bar on bridge roof
rrect(cx - 26, 86, 52, 10, 5)
c.set_source_rgba(*hexc('#ffe9a8'))
c.fill()

surf.write_to_png(sys.argv[1] if len(sys.argv) > 1 else '/tmp/ship512.png')

"""Floating pedestal icons: a question mark for items that belong to another world.

The picture is data/ap_item.png in the apworld, a PNG up to 32x32 (the game's own icons are 8x8). A file wider than it is
high is an animation: square frames side by side, 32x8 is four frames of 8x8. Without a usable file it is the question
mark below. The game's tileset files are not involved.

Nothing is written unless the live object, its animation and its images all look the way they should.
"""

from __future__ import annotations

import logging
import pkgutil
import struct
import zlib
from dataclasses import dataclass

from .memory import plausible_ptr

logger = logging.getLogger("Client")

# Active
OBJ_LEN = 0x178
OBJ_VALUES_PTR, VALUES = 0x20, 0x280    # -> data block, Alterable Value A in it
OBJ_COLLISION_PTR = 0x28            # -> OBJ_COLLISION, the sprite collision inside the object
OBJ_COLLISION = 0xE8
OBJ_COLLISION_OWNER = 0x108         # -> the object again
OBJ_ANIMATION = 0x168               # -> animation data of the current direction
OBJ_IMAGE = 0x170                   # -> image drawn right now
MODULE_MAX = 0x2000000

# Animation data: u16 index, min speed, max speed, back to ; i16 loops ; u16 frame count ; +10 -> list of Image pointers
ANIM_LEN = 0x18
MAX_FRAMES = 32

# Image: u16 handle, flags ; i16 hotspot x/y, action x/y, width, height ; +10 texture ; +18 pixels ; +20 solid mask
IMAGE_LEN = 0x28
FLAG_USED, FLAG_FILE, FLAG_STATIC, FLAG_KEEP = 0x01, 0x02, 0x08, 0x10
FLAG_OPAQUE = 0x40 | 0x80           # sprites without transparency skip blending, ours needs it

# Our page: one Image per frame (the first at 0, the others at PAGE_IMAGES), the pixels of our frames, and what it takes to
# put the original frames back, also after a client restart
MAGIC, OLD_MAGIC = b"ESA_QMR2", b"ESA_QMRK"
PAGE_MAGIC, PAGE_FRAMES, PAGE_COUNT, PAGE_ORIGINALS = 0x28, 0x30, 0x38, 0x40
PAGE_IMAGES, PAGE_PICTURE, PAGE_PIXELS = 0x140, 0x700, 0x800     # PAGE_PICTURE: which picture the page shows
PAGE_ALIGN = 0x10000                # VirtualAllocEx hands out memory in these steps

PICTURE_RESOURCE = "data/ap_item.png"
PICTURE_MAX = 32                    # side of one frame

# The fallback picture: the question mark tile of the vanilla objects.png
QUESTION_MARK = ("........",
                 ".#####..",
                 ".#...#..",
                 "...###..",
                 "...##...",
                 "........",
                 "...##...",
                 "...##...")
QUESTION_RGBA = bytes((0xB0, 0x7D, 0x4C, 0xFF))
SOLID_RGBA = bytes((0, 0, 0, 1))    # invisible, but still solid: the pedestal keeps its hitbox


@dataclass(frozen=True)
class Picture:
    width: int                      # of the whole file
    height: int
    rgba: bytes

    @property
    def frames(self) -> int:
        """Square frames side by side. Anything that does not divide into squares is one picture."""
        return self.width // self.height if self.width % self.height == 0 else 1

    @property
    def frame_width(self) -> int:
        return self.width // self.frames

    def pixel(self, frame: int, x: int, y: int) -> bytes:
        at = (y * self.width + frame * self.frame_width + x) * 4
        return self.rgba[at:at + 4]

    def frame_for(self, slot: int, slots: int) -> int:
        """Our frame for one slot of a game animation. First and last frame always make it in, if there is room."""
        if slots >= self.frames:
            return slot * self.frames // slots
        return round(slot * (self.frames - 1) / (slots - 1)) if slots > 1 else 0

    @property
    def id(self) -> int:
        return zlib.crc32(struct.pack("<II", self.width, self.height) + self.rgba) + 1      # never 0


def read_png(data: bytes) -> Picture:
    """Small PNG reader. ValueError for what it cannot read."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file")
    chunks: dict[bytes, bytes] = {}
    at = 8
    while at + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, at)
        chunks[kind] = chunks.get(kind, b"") + data[at + 8:at + 8 + size]
        at += size + 12
    if len(chunks.get(b"IHDR", b"")) != 13:
        raise ValueError("damaged PNG file")
    w, h, depth, color, _, _, interlaced = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    if not 1 <= h <= PICTURE_MAX or not 1 <= w <= (h * MAX_FRAMES if w % h == 0 else PICTURE_MAX):
        raise ValueError(f"{w}x{h} pixels, the limit is {PICTURE_MAX}x{PICTURE_MAX} per frame and {MAX_FRAMES} frames")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)            # grey, RGB, palette, grey + alpha, RGBA
    if channels is None or interlaced or depth > 8 or (depth < 8 and channels > 1):
        raise ValueError("unsupported PNG type, save it as a normal 8-bit RGBA PNG")

    bpp, stride = channels, (w * channels * depth + 7) // 8
    try:
        raw = zlib.decompress(chunks.get(b"IDAT", b""))
    except zlib.error as error:
        raise ValueError("damaged PNG file") from error
    if len(raw) < h * (stride + 1):
        raise ValueError("damaged PNG file")
    palette, trans = chunks.get(b"PLTE", b""), chunks.get(b"tRNS", b"")
    rgba, above = bytearray(), bytearray(stride)
    for y in range(h):
        kind, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):
            left, up = line[x - bpp] if x >= bpp else 0, above[x]
            corner = above[x - bpp] if x >= bpp else 0
            if kind == 4:                                           # Paeth
                p = left + up - corner
                guess = min((left, up, corner), key=lambda v: abs(p - v))
            else:
                guess = (0, left, up, (left + up) // 2)[kind] if kind < 4 else 0
            line[x] = (line[x] + guess) & 0xFF
        above = line
        for x in range(w):
            if channels == 1:
                value = line[x * depth // 8] >> (8 - depth - x * depth % 8) & (1 << depth) - 1
                if color == 3:
                    rgb = palette[value * 3:value * 3 + 3]
                    if len(rgb) != 3:
                        raise ValueError("damaged PNG file")
                    rgba += rgb + bytes((trans[value] if value < len(trans) else 255,))
                else:
                    clear = len(trans) == 2 and value == struct.unpack(">H", trans)[0]
                    rgba += bytes((value * 255 // ((1 << depth) - 1),)) * 3 + bytes((0 if clear else 255,))
                continue
            px = line[x * channels:(x + 1) * channels]
            if color == 6:
                rgba += px
            elif color == 4:
                rgba += bytes((px[0],)) * 3 + px[1:]
            else:
                clear = len(trans) == 6 and tuple(px) == struct.unpack(">3H", trans)
                rgba += px + bytes((0 if clear else 255,))
    return Picture(w, h, bytes(rgba))


def load_picture() -> Picture:
    """The picture for other worlds' items: ap_item.png, or the built-in question mark."""
    builtin = Picture(8, 8, b"".join(QUESTION_RGBA if c == "#" else bytes(4) for row in QUESTION_MARK for c in row))
    try:
        data = pkgutil.get_data(__name__.rpartition(".client.")[0], PICTURE_RESOURCE)
    except OSError:
        data = None                                                 # no such file: fine
    if data is None:
        return builtin
    try:
        picture = read_png(data)
        if not any(picture.rgba[3::4]):
            raise ValueError("completely transparent")
        return picture
    except ValueError as error:
        logger.warning("%s: %s. Using the built-in question mark.", PICTURE_RESOURCE, error)
        return builtin


def page_images(page: int, count: int) -> tuple[int, ...]:
    """Addresses of our Images, one per frame, so every frame can be traced back to its own original."""
    return tuple(page if i == 0 else page + PAGE_IMAGES + (i - 1) * IMAGE_LEN for i in range(count))


@dataclass
class Icon:
    """One animation of a pedestal type."""
    frames: int                     # address of the frame list
    originals: tuple[int, ...]
    image: int                      # an original image, loaded
    ours: tuple[int, ...] = ()      # our images, empty until they are needed
    outdated: tuple[int, ...] = ()  # images of an earlier client that showed another picture


class PedestalIcons:
    """Icon state of one attached game process. Pedestals are named by their runtime offset."""

    def __init__(self, game):
        self.game, self.p = game, game.p
        self.icons: dict[int, dict[int, Icon]] = {}     # pedestal -> {animation: Icon}
        self.problems: dict[int, str] = {}
        self.picture = load_picture()

    # reading

    def _u64s(self, addr: int, count: int) -> tuple[int, ...] | None:
        b = self.p.read(addr, 8 * count)
        return struct.unpack(f"<{count}Q", b) if b else None

    def _in_module(self, ptr: int) -> bool:
        return self.p.base < ptr < self.p.base + MODULE_MAX

    def objects(self, pedestal: int) -> list[tuple[int, int, int]]:
        """[(object, animation, image)] of the live pedestals that are laid out like an Active."""
        out = []
        for obj in self.game.object_instances(pedestal):
            b = self.p.read(obj, OBJ_LEN)
            if b is None:
                continue
            vtable, coll, coll_vtable, owner, anim, image = (
                struct.unpack_from("<Q", b, o)[0] for o in
                (0, OBJ_COLLISION_PTR, OBJ_COLLISION, OBJ_COLLISION_OWNER, OBJ_ANIMATION, OBJ_IMAGE))
            if (coll == obj + OBJ_COLLISION and owner == obj
                    and all(self._in_module(q) for q in (vtable, coll_vtable, anim))):
                out.append((obj, anim, image))
            elif not self.icons.get(pedestal):
                self.problems[pedestal] = "not laid out like a sprite"
        return out

    def _recover(self, addr: int, frames: int, count: int) -> Icon | None:
        """The Icon behind one of our images for this frame list, maybe from an earlier client."""
        page = addr & -PAGE_ALIGN
        if not plausible_ptr(addr) or self.p.read(page + PAGE_MAGIC, 8) != MAGIC:
            return None
        ours = page_images(page, count)
        originals = self._u64s(page + PAGE_ORIGINALS, count)
        if addr not in ours or not originals or self._u64s(page + PAGE_FRAMES, 2) != (frames, count):
            return None
        image = next((q for q in originals if self._loaded_image(q)), originals[0])
        if self._u64s(page + PAGE_PICTURE, 1) != (self.picture.id,):
            return Icon(frames, originals, image, outdated=ours)
        return Icon(frames, originals, image, ours)

    def _loaded_image(self, addr: int) -> bytes | None:
        """Raw Image at addr if it is one the game has loaded."""
        b = self.p.read(addr, IMAGE_LEN) if plausible_ptr(addr) else None
        if b is None:
            return None
        w, h = struct.unpack_from("<hh", b, 0x0C)
        tex, = struct.unpack_from("<I", b, 0x10)
        pixels, mask = struct.unpack_from("<QQ", b, 0x18)
        ok = 1 <= w <= 256 and 1 <= h <= 256 and (tex or pixels) and all(not q or plausible_ptr(q) for q in (pixels, mask))
        return b if ok else None

    def _find(self, pedestal: int, anim: int, image: int) -> Icon | None:
        """The frame list of a live pedestal's animation, or None if it looks wrong."""
        b = self.p.read(anim, ANIM_LEN)
        count = struct.unpack_from("<H", b, 0x0A)[0] if b else 0
        frames = struct.unpack_from("<Q", b, 0x10)[0] if b else 0
        current = self._u64s(frames, count) if 1 <= count <= MAX_FRAMES and plausible_ptr(frames) else None
        if current is None:
            self.problems[pedestal] = "no readable frame list"
            return None
        for addr in current:
            if icon := self._recover(addr, frames, count):
                return icon
        if image not in current or not all(plausible_ptr(q) for q in current):
            self.problems[pedestal] = "its image is not in its frame list"
        elif self._loaded_image(image) is None:
            self.problems[pedestal] = "its image is not loaded"
        elif self.p.read(image + PAGE_MAGIC, 8) == OLD_MAGIC:
            self.problems[pedestal] = "still holds an older client's icon, restart the game"
        else:
            return Icon(frames, current, image)
        return None

    # writing

    def _build(self, icon: Icon) -> tuple[int, ...]:
        """Our images, in place of the original and at least as solid. Empty if that fails.
        """
        raw = self._loaded_image(icon.image)
        if raw is None:
            return ()
        hot_x, hot_y, act_x, act_y, old_w, old_h = struct.unpack_from("<6h", raw, 4)
        pic = self.picture
        w, h = max(old_w, pic.frame_width), max(old_h, pic.height)
        dx, dy = (w - old_w) // 2, (h - old_h) // 2                 # where the original sits in the new box
        mask_at, = struct.unpack_from("<Q", raw, 0x20)
        mask = self.p.read(mask_at, (old_w * old_h + 31) // 32 * 4) if mask_at else None
        solid = bytearray(w * h * 4)
        for i in range(old_w * old_h):
            if mask is None or mask[i >> 3] >> (i & 7) & 1:
                at = ((dy + i // old_w) * w + dx + i % old_w) * 4
                solid[at:at + 4] = SOLID_RGBA
        left, top = (w - pic.frame_width) // 2, (h - pic.height) // 2
        pixels = bytearray()
        for frame in range(pic.frames):
            box = bytearray(solid)
            for y in range(pic.height):
                for x in range(pic.frame_width):
                    color = pic.pixel(frame, x, y)
                    if color[3]:
                        at = ((top + y) * w + left + x) * 4
                        box[at:at + 4] = color
            pixels += box

        page = self.p.alloc(PAGE_PIXELS + len(pixels))
        if not page:
            return ()
        image, head = bytearray(raw), bytearray(PAGE_PIXELS)
        flags, = struct.unpack_from("<H", raw, 2)
        flags = (flags | FLAG_USED | FLAG_STATIC | FLAG_KEEP) & ~(FLAG_FILE | FLAG_OPAQUE)
        struct.pack_into("<H6h", image, 2, flags, hot_x + dx, hot_y + dy, act_x + dx, act_y + dy, w, h)
        ours = page_images(page, len(icon.originals))
        for slot, addr in enumerate(ours):
            frame_at = page + PAGE_PIXELS + pic.frame_for(slot, len(ours)) * len(solid)
            struct.pack_into("<QQQ", image, 0x10, 0, frame_at, 0)               # no texture yet, pixels, no mask yet
            head[addr - page:addr - page + IMAGE_LEN] = image
        head[PAGE_MAGIC:PAGE_MAGIC + 8] = MAGIC
        struct.pack_into("<QQ", head, PAGE_FRAMES, icon.frames, len(icon.originals))
        struct.pack_into(f"<{len(icon.originals)}Q", head, PAGE_ORIGINALS, *icon.originals)
        struct.pack_into("<Q", head, PAGE_PICTURE, pic.id)
        ok = self.p.write(page + PAGE_PIXELS, bytes(pixels)) and self.p.write(page, bytes(head))
        return ours if ok else ()

    def show(self, pedestal: int, question: bool, objects=None) -> bool:
        """Make a pedestal type show the question mark or its own icon. True if that changed a frame list.
        """
        if objects is None:
            objects = self.objects(pedestal)
        icons = self.icons.setdefault(pedestal, {})
        for anim, icon in list(icons.items()):
            current = self._u64s(icon.frames, len(icon.originals))
            if current is None or any(q != o and q not in icon.ours for q, o in zip(current, icon.originals)):
                del icons[anim]                                     # the game built a new list
        for _, anim, image in objects:
            if anim not in icons and (icon := self._find(pedestal, anim, image)):
                icons[anim] = icon
                self.problems.pop(pedestal, None)
        changed = False
        for icon in icons.values():
            changed |= self._apply(pedestal, icon, question)
        # the live object: a one-frame animation would never pick up the new list on its own
        for obj, anim, image in objects:
            icon = icons.get(anim)
            want = (icon.ours if question else icon.originals) if icon else ()
            for have in (icon.originals, icon.ours, icon.outdated) if want else ():
                if image in have and image not in want:
                    self.p.write(obj + OBJ_IMAGE, struct.pack("<Q", want[have.index(image)]))
                    break
        return changed

    def _apply(self, pedestal: int, icon: Icon, question: bool) -> bool:
        if question and not icon.ours:
            icon.ours = self._build(icon)
            if not icon.ours:
                self.problems[pedestal] = "could not build the picture"
                return False
            self.problems.pop(pedestal, None)
        current = self._u64s(icon.frames, len(icon.originals)) or ()
        changed = False
        for i, (have, new) in enumerate(zip(current, icon.ours if question else icon.originals)):
            if have != new:
                changed |= self.p.write(icon.frames + 8 * i, struct.pack("<Q", new))
        return changed

    def values(self, obj: int) -> str:
        """Alterable Values of an object that are not 0, by letter (a shared pedestal keeps its own number in one)."""
        data = self._u64s(obj + OBJ_VALUES_PTR, 1)
        b = self.p.read(data[0] + VALUES, 26 * 8) if data else None
        if b is None:
            return "values unreadable"
        vals = struct.unpack("<26d", b)
        return "values " + (", ".join(f"{chr(65 + n)}={v:g}" for n, v in enumerate(vals) if v) or "all 0")

    def state(self, pedestal: int) -> str:
        """For /icons."""
        icons = self.icons.get(pedestal)
        if pedestal in self.problems:
            return self.problems[pedestal]
        if not icons:
            return "not seen yet"
        shown = {bool(icon.ours) and self._u64s(icon.frames, 1) == icon.ours[:1] for icon in icons.values()}
        count = "/".join(str(len(icon.originals)) for icon in icons.values())
        return ("AP picture" if shown == {True} else "own icon" if shown == {False} else "mixed") + f", {count} frame(s)"
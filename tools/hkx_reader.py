"""Read the Skyrim SE Havok packfile subset shipped with STB Elden Combat (Python 3.10+)."""
import math
import struct
from hashlib import sha256
from pathlib import Path


class Pack:
    """Only native 64-bit, little-endian packfiles. Pointers are absolute byte offsets."""

    def __init__(self, raw):
        self.raw = raw
        if raw[:8] != bytes.fromhex("57e0e05710c0c010") or raw[16:18] != b"\x08\x01":
            raise ValueError("not a Skyrim SE HKX")
        count = self.num(20)
        if not 1 <= count <= 16:
            raise ValueError("bad section count")
        table, stride = self.section_table()
        sections = [struct.unpack_from("<7I", raw, table+20+stride*i) for i in range(count)]
        self.ptr = {}
        self.objects = {}
        for start, loc, glob, virt, exp, imp, end in sections:
            if not (loc <= glob <= virt <= exp <= imp <= end <= len(raw)-start):
                raise ValueError("bad section bounds")
            for pos in range(start+loc, start+glob-7, 8):
                field, target = struct.unpack_from("<II", raw, pos)
                if field != 0xffffffff:
                    self.ptr[start+field] = start+target
            for is_pointer, begin, stop in ((True, glob, virt), (False, virt, exp)):
                for pos in range(start+begin, start+stop-11, 12):
                    field, section, offset = struct.unpack_from("<III", raw, pos)
                    if field == 0xffffffff:
                        continue
                    if section >= count or offset >= sections[section][-1]:
                        raise ValueError("invalid HKX section reference")
                    target = sections[section][0]+offset
                    if is_pointer:
                        self.ptr[start+field] = target
                    else:
                        self.objects.setdefault(self.string(target), []).append(start+field)

    def section_table(self):
        return 64, 48

    def string(self, pos):
        return self.raw[pos:self.raw.index(0, pos)].decode("utf-8")

    def num(self, pos):
        return struct.unpack_from("<I", self.raw, pos)[0]

    def array(self, field, stride):
        n = self.num(field+8)
        start = self.ptr[field] if n else 0
        if start + stride*n > len(self.raw):
            raise ValueError("array past end of HKX")
        return start, n

    def one(self, name):
        objects = self.objects.get(name, ())
        if len(objects) != 1:
            raise ValueError(f"expected one {name}, got {len(objects)}")
        return objects[0]

    def skeleton(self):
        node = max(self.objects["hkaSkeleton"], key=lambda n: self.num(n+48))
        base, count = self.array(node+40, 16)
        p, n = self.array(node+24, 2)
        names = [self.string(self.ptr[base+i*16]) for i in range(count)]
        parents = struct.unpack_from(f"<{n}h", self.raw, p)
        if n != count or any(not -1 <= v < i for i, v in enumerate(parents)):
            raise ValueError("unsupported parent order")
        return names, parents

    def vanilla_shield(self, index):
        # Vanilla DW_ShieldAdjustment is one constant track (no animated splines).
        node = self.one("hkaSplineCompressedAnimation")
        b, n = self.array(self.one("hkaAnimationBinding")+32, 2)
        start, size = self.array(node+152, 1)
        if (n != 1 or self.num(node+24) != 1 or struct.unpack_from("<H", self.raw, b)[0] != index
                or size < 17 or self.raw[start+1:start+4] != b"\x06\x0f\x00"
                or (self.raw[start] >> 2) & 15 != 1):
            raise ValueError("unexpected DW_ShieldAdjustment compression")
        y, z = struct.unpack_from("<ff", self.raw, start+4)
        packed = int.from_bytes(self.raw[start+12:start+17], "little")
        q = [(((packed >> (12*i)) & 4095)-2047) * (math.sqrt(.5)/2047) for i in range(3)]
        missing = math.sqrt(max(0., 1-sum(x*x for x in q)))
        q.insert((packed >> 36) & 3, -missing if packed & (1 << 38) else missing)
        return (0., y, z, 0., *q, 1., 1., 1., 0.)


class Clip:
    def __init__(self, raw):
        pack = Pack(raw)
        node = pack.one("hkaInterleavedUncompressedAnimation")
        self.duration, self.tracks = struct.unpack_from("<fI", raw, node+20)
        base, n = pack.array(node+56, 48)
        self.frames, remainder = divmod(n, self.tracks)
        if remainder or not 1 <= self.frames <= 40000 or not 0 <= self.duration < 600:
            raise ValueError("invalid timeline")
        if self.frames > 1 and not self.duration:
            raise ValueError("zero duration")
        mapping, count = pack.array(pack.one("hkaAnimationBinding")+32, 2)
        if count and struct.unpack_from(f"<{count}h", raw, mapping) != tuple(range(self.tracks)):
            raise ValueError("sparse or nonidentity track binding")
        self.pose = memoryview(raw)[base:base+n*48]
        self.pose_id = sha256(self.pose).hexdigest()
        self.dt = self.duration / max(1, self.frames-1)
        start, count = pack.array(node+40, 24)
        self.events = []
        self.unsorted = False
        for i in range(count):
            events, m = pack.array(start+i*24+8, 16)
            prev = -math.inf
            for pos in range(events, events+m*16, 16):
                t = struct.unpack_from("<f", raw, pos)[0]
                if not math.isfinite(t):
                    raise ValueError("nonfinite annotation time")
                self.unsorted |= t < prev-1e-5
                prev = t
                self.events.append((t, pack.string(pack.ptr[pos+8])))
        self.events.sort(key=lambda e: e[0])

    def local(self, frame, bone):
        if not (0 <= bone < self.tracks and 0 <= frame < self.frames):
            raise IndexError("missing track/frame")
        return struct.unpack_from("<12f", self.pose, 48*(frame*self.tracks+bone))

    def times(self, *tags):
        return [t for t, name in self.events if name in tags]


def files(folder):
    """Match extension case-insensitively, including on non-Windows test hosts."""
    return sorted(p for p in Path(folder).rglob("*") if p.is_file() and p.suffix.lower() == ".hkx")

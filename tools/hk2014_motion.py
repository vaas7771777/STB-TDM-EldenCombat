"""Read standalone PC HK2014 skeletons and animation packfiles, without game archives."""
import math
import struct
import numpy as np

from hkx_reader import Pack


class Pack2014(Pack):
    def section_table(self):
        if not self.raw.startswith(b"hk_2014.", 40) or self.num(12) != 11:
            raise ValueError("expected HK2014 PC packfile (v11)")
        start = 64 + struct.unpack_from("<H", self.raw, 62)[0]
        # Native v11 uses extended headers. Some third-party writers omit padding.
        for stride in (64, 48):
            tags = [bytes(self.raw[start+i*stride:start+i*stride+19]).split(b"\0")[0]
                    for i in range(self.num(20))]
            if set(tags) == {b"__classnames__", b"__types__", b"__data__"} and len(tags) == 3:
                return start, stride
        raise ValueError("unknown 2014 section layout")

    def values(self, field, dtype, width=1):
        p, n = self.array(field, np.dtype(dtype).itemsize*width)
        return np.frombuffer(self.raw, dtype, n*width, p).reshape(n, width)

    def transforms(self, field):
        x = self.values(field, "<f4", 12)
        if not np.allclose(x[:, 8:11], 1, atol=1e-4):
            raise ValueError("non-rigid transform, bake scales before importing")
        return np.column_stack((x[:, :3], x[:, 4:8]))

    def rig(self):
        names, parents = self.skeleton()
        node = max(self.objects["hkaSkeleton"], key=lambda n: self.num(n+48))
        return names, parents, self.transforms(node+56)

    def motion(self, node):
        ref = self.ptr.get(node+32)
        if ref is None:
            return None
        if ref not in self.objects.get("hkaDefaultAnimatedReferenceFrame", ()):
            raise ValueError("unsupported extracted motion type")
        # Vector alignment differs between the native and compact writers.
        for offset in (80, 56, 64):
            if ref+offset in self.ptr:
                data = self.values(ref+offset, "<f4", 4)
                if len(data):
                    return data
        raise ValueError("invalid root-motion samples")

    def animation(self, decoder):
        binding = self.one("hkaAnimationBinding")
        if self.raw[binding+80] != 0:
            raise ValueError("additive clip requires a reference animation")
        node = self.ptr[binding+24]
        spline = node in self.objects.get("hkaSplineCompressedAnimation", ())
        if not spline and node not in self.objects.get("hkaInterleavedUncompressedAnimation", ()):
            raise ValueError("expected a spline or interleaved animation")
        # The 2014 ABI may reuse the reference-counted object's tail padding.
        offset = 12 if self.num(node+12) in (1, 3) else 16
        kind, duration, count, floats = struct.unpack_from("<IfII", self.raw, node+offset)
        if not (0 < duration <= 600 and 0 < count <= 4096 and kind == (3 if spline else 1)):
            raise ValueError("invalid HK2014 animation header")
        if floats:
            raise ValueError("float tracks not supported")
        indices = self.values(binding+32, "<i2").ravel().tolist() or list(range(count))
        if len(indices) != count:
            raise ValueError("track count and binding disagree")
        if spline:
            keys = self.splines(decoder, node, count, duration)
        else:
            keys = self.transforms(node+56).reshape(-1, count, 7)
        return duration, indices, keys, self.motion(node)

    def splines(self, decoder, node, count, duration):
        frames, blocks, capacity, mask_size = struct.unpack_from("<4I", self.raw, node+56)
        offsets = self.values(node+88, "<u4").ravel().tolist()
        data = self.values(node+152, "u1").tobytes()
        if not (2 <= frames <= 72001 and 2 <= capacity <= 256 and frames*count <= 4_000_000
                and blocks == len(offsets) == math.ceil((frames-1)/(capacity-1))
                and offsets[0] == 0 and offsets[-1] < len(data) and self.num(node+168) == 0
                and mask_size in (0, 4*count, (4*count+15)//16*16)):
            raise ValueError("invalid spline block table")
        dt, = struct.unpack_from("<f", self.raw, node+80)
        if not math.isclose(dt*(frames-1), duration, abs_tol=.001, rel_tol=1e-4):
            raise ValueError("inconsistent spline timeline")
        out = np.empty((frames, count, 7))
        for i, (start, end) in enumerate(zip(offsets, offsets[1:]+[len(data)])):
            # Use Tarnished's quantizers and B-splines with *local* block offsets.
            block = data[start:end]
            r = decoder.Reader(block, 0)
            masks = [(r.u8(), r.u8(), r.u8(), r.u8()) for _ in range(count)]
            first = i*(capacity-1)
            size = min(capacity, frames-first)
            for track, (fmt, pos, rot, scale) in enumerate(masks):
                p = decoder._Vec3Track(r, 0, pos, fmt & 3, 0.)
                q = decoder._QuatTrack(r, 0, rot, (fmt >> 2) & 15)
                s = decoder._Vec3Track(r, 0, scale, fmt >> 6, 1.)
                if r.p > len(block) or s.spline is not None or not np.allclose(s.static, 1):
                    raise ValueError("truncated block or unsupported scale")
                for curve in (p, q):
                    if curve.spline is not None and (not 1 <= curve.degree < len(curve.spline)
                            or curve.knots != sorted(curve.knots) or curve.knots[curve.degree] != 0):
                        raise ValueError("invalid spline knots")
                for f in range(size):
                    out[first+f, track] = (*p.at(f), *q.at(f))
        return out

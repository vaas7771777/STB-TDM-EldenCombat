"""Write two original HK2014 motion probes using Soulstruct Havok 1.5 (test only)."""
import math
from pathlib import Path
import struct
import sys
import numpy as np
from soulstruct.havok.fromsoft.darksouls3 import AnimationHKX
from soulstruct.havok.types import hk2014 as hk
from soulstruct.havok.utilities.maths import TRSTransform, Vector3, Quaternion


def make_rig():
    names, parents, transforms = [], [], []

    def add(name, parent, xyz):
        parents.append(-1 if parent is None else names.index(parent))
        names.append(name)
        transforms.append(TRSTransform(translation=Vector3(xyz)))

    add("Root", None, (0, 0, 0))
    add("Pelvis", "Root", (0, .92, 0))
    for parent, joint, length in zip(("Pelvis", "Spine", "Spine1", "Spine2", "Neck"),
                                     ("Spine", "Spine1", "Spine2", "Neck", "Head"),
                                     (.14, .16, .15, .16, .12)):
        add(joint, parent, (0, length, 0))
    for side, sign in (("R_", -1), ("L_", 1)):
        add(side+"Clavicle", "Spine2", (.08*sign, .08, 0))
        add(side+"UpperArm", side+"Clavicle", (.13*sign, 0, 0))
        add(side+"Forearm", side+"UpperArm", (.11*sign, -.26, -.12))
        add(side+"Hand", side+"Forearm", (.02*sign, -.06, -.26))
        add(side+"Weapon", side+"Hand", (0, .02, -.03))
        add(side+"Thigh", "Pelvis", (.1*sign, 0, 0))
        add(side+"Calf", side+"Thigh", (.06*sign, -.42, -.055))
        add(side+"Foot", side+"Calf", (.05*sign, -.42, .055))
        add(side+"Toe0", side+"Foot", (0, -.06, -.15))
        for k, finger in enumerate(("0", "01", "02", "1", "2", "21", "22")):
            add(side+"Finger"+finger, side+"Hand", (.009*k, 0, -.05))

    return hk.hkaSkeleton(
        name="probe", parentIndices=parents,
        bones=[hk.hkaBone(name=n, lockTranslation=False) for n in names],
        referencePose=[hk.hkQsTransform.from_trs_transform(t) for t in transforms],
        referenceFloats=[], floatSlots=[], localFrames=[], partitions=[]), names, transforms


def extended(raw):
    # Soulstruct writes 48-byte section headers. Exercise the padded layout too.
    chunks = [bytearray(raw[80+i*48:128+i*48]) for i in range(3)]
    for chunk in chunks:
        start, = struct.unpack_from("<I", chunk, 20)
        struct.pack_into("<I", chunk, 20, start+48)
        chunk.extend(b"\xff"*16)
    return raw[:80]+b"".join(chunks)+raw[224:]


def write(folder):
    folder.mkdir(exist_ok=True, parents=True)
    sk, names, rest = make_rig()
    indices = [names.index(j) for j in ("R_UpperArm", "L_UpperArm", "Spine1", "R_Forearm", "L_Forearm")]
    keys = []
    for i in range(121):
        t = i/120
        a, b = [math.sin(math.pi*max(0., min(1., (t-shift)/.63)))**2 for shift in (0., .37)]
        row = []
        for j, angle in enumerate((1.24*a, 1.24*b, .52*(b-a), .64*a, .64*b)):
            x = math.sin(angle/2)
            q = (0., x, 0., math.cos(angle/2)) if j == 2 else (x, 0., 0., math.cos(angle/2))
            row.append(TRSTransform(translation=rest[indices[j]].translation, rotation=Quaternion(q)))
        keys.append(row)
    motion = np.zeros((121, 4), dtype=np.float32)
    motion[:, 2] = np.linspace(0, -.6, 121)
    root = AnimationHKX.build_interleaved_root(keys, indices, root_motion_array=motion,
                                             original_skeleton_name="probe", frame_rate=60, skeletons=[sk],
                                             track_names=[names[i] for i in indices])

    def pack():
        return bytes(AnimationHKX(root=root, **AnimationHKX.get_default_hkx_kwargs()).to_writer())

    (folder/"Alternating.hkx").write_bytes(pack())
    container = root.namedVariants[0].variant
    container.skeletons = []
    # Two 31-key blocks sharing a key, moving and turning the root.
    def block(lo, hi):
        flags = bytes([5 << 2, 16, 32, 0])
        knots = struct.pack("<HB4Bx", 1, 1, 0, 0, 30, 30)
        position = knots+struct.pack("<2f2B2x", lo, hi, 0, 255)
        rotation = knots+b"".join(struct.pack("<4f", 0., math.sin(a), 0., math.cos(a)) for a in (lo, hi))
        return flags+position+rotation

    raw = block(0., .4)+block(.4, 0.)
    anim = hk.hkaSplineCompressedAnimation(
        type=3, duration=2., numberOfTransformTracks=1, numberOfFloatTracks=0, extractedMotion=None,
        annotationTracks=[], numFrames=61, numBlocks=2, maxFramesPerBlock=31, maskAndQuantizationSize=4,
        blockDuration=1., blockInverseDuration=1., frameDuration=1/30, blockOffsets=[0, 64],
        floatBlockOffsets=[64, 128], transformOffsets=[], floatOffsets=[], data=list(raw), endian=0)
    container.animations = [anim]
    container.bindings[0].animation = anim
    container.bindings[0].transformTrackToBoneIndices = [0]
    (folder/"Slide.hkx").write_bytes(extended(pack()))


if __name__ == "__main__":
    write(Path(sys.argv[1]))

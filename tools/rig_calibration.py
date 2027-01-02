"""Geometric arm calibration from the source and destination skeletons.

All positions are polar vectors in the Skyrim coordinate convention. Convert
the mirrored ER positions *before* taking cross products. A basis made from
the unconverted normal would reverse the signed flexion on one axis.
"""
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from universal_retarget_stb import ER, u, CHEST, _swing, fit_clavicles

qinv, qmul, qrot = ER.qinv, ER.qmul, ER.qrot
SPINE = CHEST[-1]
SRC_SPINE = ER.E_IDX['Spine2']
NECK = ER.S_IDX['NPC Neck [Neck]']


def unit(v):
    size = u.norm(v)
    if not np.isfinite(size).all() or np.any(size < 1.e-7):
        raise ValueError('Missing or degenerate anatomical landmark')
    return v/size[..., None]


def frame(primary, secondary):
    """Right-handed axes defined by a segment and a point off its line."""
    z = unit(primary)
    x = unit(np.cross(secondary, z))
    return np.stack((x, np.cross(z, x), z), axis=-1)


def basis_change(src, dst):
    """Quaternion taking destination joint coordinates to source coordinates."""
    m = src@dst.T
    trace = np.trace(m)
    skew = np.array([m[2, 1]-m[1, 2], m[0, 2]-m[2, 0], m[1, 0]-m[0, 1]])
    k = np.empty((4, 4))
    k[:3, :3] = m+m.T-trace*np.eye(3)
    k[:3, 3] = k[3, :3] = skew
    k[3, 3] = trace
    q = np.linalg.eigh(k)[1][:, -1]
    return q if q[3] >= 0. else -q


@dataclass(frozen=True)
class Skeleton:
    p: np.ndarray
    q: np.ndarray
    spine: int
    neck: int
    arms: dict
    knuckles: dict

    def axis(self, bone, world):
        return qrot(qinv(self.q[bone]), world)

    def trunk(self):
        left, right = (self.arms[side][0] for side in 'LR')
        up = self.p[self.neck]-self.p[self.spine]
        across = self.p[right]-self.p[left]
        return frame(self.axis(self.spine, up), self.axis(self.spine, across))

    def arm_frames(self, side):
        clav, top, fore, hand = self.arms[side]
        index, middle, little = self.knuckles[side]
        upper = self.p[fore]-self.p[top]
        lower = self.p[hand]-self.p[fore]
        across = self.p[index]-self.p[little]
        # The two rest poses have different elbow angles. Use the normal of
        # their bending plane, never the numerical angle of either rest pose.
        return (frame(self.axis(clav, self.p[top]-self.p[clav]),
                      self.axis(clav, self.p[self.neck]-self.p[self.spine])),
                frame(self.axis(top, upper), self.axis(top, lower)),
                frame(self.axis(fore, lower), self.axis(fore, -upper)),
                frame(self.axis(hand, self.p[middle]-self.p[hand]), self.axis(hand, across)))

    def lengths(self, side):
        return u.norm(np.diff(self.p[list(self.arms[side])], axis=0))


def source_skeleton():
    pos = np.array([[p[:3] for p, q in ER.E_REST]])
    rot = np.array([[q[:4] for p, q in ER.E_REST]])
    p, q = ER.fk(ER.E_PARENTS, pos, unit(rot))
    def indices(side, joints):
        return tuple(ER.E_IDX[side+'_'+joint] for joint in joints)
    arms = {s: indices(s, ('Clavicle', 'UpperArm', 'Forearm', 'Hand')) for s in 'LR'}
    knuckles = {s: indices(s, ('Finger1', 'Finger2', 'Finger4')) for s in 'LR'}
    return Skeleton(p[0]@ER.M.T, ER.er_rot(q[0]), SRC_SPINE, ER.E_IDX['Neck'], arms, knuckles)


def destination_skeleton(rest):
    """Use the transforms associated with the clip. Verify the rig separately."""
    p, q = ER.fk(ER.S_PARENTS, rest[None, :, :3], unit(rest[None, :, 4:8]))
    knuckles = {s: tuple(ER.S_IDX[f'NPC {s} Finger{i}0 [{s}F{i}0]'] for i in [1, 2, 4])
                for s in 'LR'}
    return Skeleton(p[0], q[0], SPINE, NECK, u.ARMS, knuckles)


@dataclass(frozen=True)
class Calibration:
    src: Skeleton
    dst: Skeleton
    trunk: np.ndarray
    offsets: dict

    def local(self, pos, rotations, source, *, shoulder='neutral', stride=1):
        """Map both arms onto a fixed torso without touching the rest of the pose.

        'axis' matches all segment directions. 'neutral' transports the shoulder
        centre relative to the neck and accounts for the different collar pivots.
        'bounded' also applies the STB shoulder envelope, compensating the
        upper arm in the parent frame. The grip is a separate constraint.
        """
        gp, gq = source[:2]
        if shoulder not in ('neutral', 'axis', 'bounded'):
            raise ValueError(shoulder)
        if shoulder == 'bounded':
            neutral = self.local(pos, rotations, source, shoulder='neutral', stride=stride)
            return fit_clavicles(pos, neutral)
        if stride != 1:
            if stride < 1 or (len(pos)-1) % stride:
                raise ValueError('The last key must be a native source sample')
            # Interpolating two global orientations independently distorts
            # the hinge in their relative frame. Transfer first, then sample
            # the already parent-relative rotations on the output clock.
            native = self.local(pos[::stride], rotations[::stride],
                                (gp[::stride], gq[::stride]), shoulder=shoulder)
            out = rotations.copy()
            for arm in self.dst.arms.values():
                out[:, arm] = u.interpolate(native[:, arm], np.arange(len(pos))/stride, True)
            return out
        out = rotations.copy()
        _, world = ER.fk(ER.S_PARENTS, pos, rotations)
        chest = world[:, SPINE]
        src_chest = qmul(gq[:, SRC_SPINE], self.trunk)
        adjust = qmul(chest, qinv(src_chest))
        for side in 'LR':
            arm = self.dst.arms[side]
            er_arm = self.src.arms[side]
            mapped = qmul(adjust[:, None], qmul(gq[:, er_arm], self.offsets[side]))
            if shoulder == 'neutral':
                root, top = arm[:2]
                # Express the change from the ER neutral pose in chest axes.
                src_rest = qmul(self.src.q[SRC_SPINE], self.trunk)
                delta = (qrot(qinv(src_chest), gp[:, er_arm[1]]-gp[:, self.src.neck])
                         -qrot(qinv(src_rest), self.src.p[er_arm[1]]-self.src.p[self.src.neck]))
                dst_rest = self.dst.q[SPINE]
                arm_scale = self.dst.lengths(side)[1:].sum()/self.src.lengths(side)[1:].sum()
                centre = qrot(qinv(dst_rest), self.dst.p[top]-self.dst.p[NECK])
                goal = unit(pos[:, NECK]+centre+arm_scale*delta-pos[:, root])
                collar_rest = qmul(qinv(dst_rest), self.dst.q[root])
                old_axis = unit(qrot(collar_rest, pos[:, top]))
                swing = u.qexp(_swing(old_axis, goal))
                mapped[:, 0] = qmul(chest, qmul(swing, collar_rest))
            parents = np.concatenate((chest[:, None], mapped[:, :-1]), axis=1)
            out[:, arm] = unit(qmul(qinv(parents), mapped))
        return out


@lru_cache(None)
def calibrate():
    """One immutable mapping for every source clip, no example animation required."""
    src, dst = source_skeleton(), destination_skeleton(ER.S_REF)
    offsets = {s: np.stack([basis_change(a, b)
                            for a, b in zip(src.arm_frames(s), dst.arm_frames(s))]) for s in 'LR'}
    return Calibration(src, dst, basis_change(src.trunk(), dst.trunk()), offsets)

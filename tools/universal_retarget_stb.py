"""Second pass for coupled two-handed retargets, including directional HKX variants."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import sys

import numpy as np

from hkx_reader import Clip
from hkx_profiles import sources, winner
from retarget_scan import ARM, TWIST, CHEST, bend_report, u, ER
import elden_retarget_all as a

EC = u.MODS/'Elden Combat'
PROFILES = Path(u.__file__).with_name('elden_grip_profiles.json')
PLACEMENT = ARM + CHEST + [35, 36]
EDIT = sorted(PLACEMENT + TWIST + u.FINGERS)


CLAVICLES = [u.ARMS[s][0] for s in 'LR']
UPPER_ARMS = [u.ARMS[s][1] for s in 'LR']
REST = u.unit(ER.S_REF[CLAVICLES, 4:8].astype(float))


def skyrim_shoulders(raw):
    """Apply the full calibrated change of basis without rotating the arm in world space."""
    corrected = raw.copy()
    for clav, upper in zip(CLAVICLES, UPPER_ARMS):
        fix = u.unit(np.asarray(u.legacy.cal['clavicle_fix'][ER.S_NAMES[clav]]))
        corrected[:, clav] = ER.qmul(raw[:, clav], fix)
        corrected[:, upper] = ER.qmul(ER.qinv(fix), raw[:, upper])
    return corrected


def _soft_limit(v, knee, tail):
    """Keep the original small rotations, taper large swings without a hard stop."""
    angle = u.norm(v)
    limit = np.minimum(angle, knee) + tail*np.tanh(np.maximum(angle-knee, 0.)/tail)
    return v*(limit/np.maximum(angle, 1.e-10))[..., None]


def _swing(a, b):
    """Shortest rotation vector between two non-antipodal bone axes."""
    axis = np.cross(a, b)
    sine = u.norm(axis)
    angle = np.arctan2(sine, np.sum(a*b, axis=-1))
    return axis*(angle/np.maximum(sine, 1.e-10))[..., None]


def rotation_mix(a, b, weight):
    """Shortest arc interpolation, also for antipodal representations of one pose."""
    relative = u.qlog(ER.qmul(ER.qinv(a), b))
    return ER.qmul(a, u.qexp(relative*np.asarray(weight)[..., None]))


def spine_basis():
    """ER global bind rotations and bias of the learned EC mapping in Skyrim bind axes."""
    pos, rot = zip(*ER.E_REST)
    _, rest = ER.fk(ER.E_PARENTS, np.array(pos)[None, :, :3], np.array(rot)[None, :, :4])
    names = [ER.S_NAMES[j] for j in CHEST]
    source = ER.er_rot(rest)[0, [ER.E_IDX[ER.BODY[n]] for n in names]]
    learned = np.array([u.legacy.cal['offsets'][n] for n in names])
    return source, u.unit(ER.qmul(ER.qmul(source, learned), ER.qinv(u.REF_ROT[CHEST])))


def chest_pitch(pos, rotation):
    """Degrees above horizontal and above the normal to the Spine-Neck chord."""
    p, q = ER.fk(ER.S_PARENTS, pos, rotation)
    joint = CHEST[-1]
    forward = ER.qrot(ER.qmul(q[:, joint], ER.qinv(u.REF_ROT[joint])), np.array([0., 1., 0.]))
    axis = u.unit(p[:, ER.S_IDX['NPC Neck [Neck]']]-p[:, CHEST[0]])
    return np.degrees(np.arcsin(np.clip(np.stack([forward[:, 2], (forward*axis).sum(-1)], 1), -1., 1.)))


def fit_posture(pos, local, source_spine, idle, recovery, *, source_weight=0.):
    """Remove bind bias, share spinal rotation and ease into the equipped stance.

    source_spine contains synchronized ER world rotations in target coordinates.
    Blend the corrected STB pose with the synchronized ER reference in one
    neutral frame. A pre-shaped clip can retain part of its fit. Recovery
    is a per-frame envelope, held at zero through every weapon contact.
    """
    if source_spine.shape != (len(pos), len(CHEST), 4) or recovery.shape != (len(pos),):
        raise ValueError('Missing synchronized posture reference or recovery envelope')
    if not 0. <= source_weight <= 1. or not np.all((0 <= recovery) & (recovery <= 1)):
        raise ValueError('Invalid posture weight')
    _, world = ER.fk(ER.S_PARENTS, pos, local)
    _, stance = ER.fk(ER.S_PARENTS, idle[None, :, :3], u.unit(idle[None, :, 4:8]))
    er_rest, bias = spine_basis()
    current = ER.qmul(world[:, CHEST], ER.qinv(u.REF_ROT[CHEST]))
    source = ER.qmul(source_spine, ER.qinv(er_rest))
    # Keep existing lean and trajectory constraints on direct transfers.
    target = ER.qmul(current, ER.qinv(bias))
    if source_weight:
        target = rotation_mix(target, source, source_weight)
    # Spread the excess in a common frame. Preserve the final chest orientation
    # so the reach solve need not counter-rotate the hands a second time.
    low, middle, high = target.transpose(1, 0, 2)
    bend = u.qlog(ER.qmul(ER.qinv(middle), high))
    transfer = bend - _soft_limit(bend, *np.radians([9., 10.]))
    for _ in range(3):
        transfer[1:-1] += .25*np.diff(transfer, 2, axis=0)
    turn = ER.qmul(ER.qmul(middle, u.qexp(transfer)), ER.qinv(middle))
    low[:] = ER.qmul(u.qexp(.48*u.qlog(turn)), low)
    middle[:] = ER.qmul(turn, middle)
    # Follow the player's yaw, excluding residual pelvis pitch and roll. The
    # COM and feet are never edited. Use a single root-space target per chain.
    parent = ER.S_PARENTS[CHEST[0]]
    yaw = ER.qmul(world[:, 0], ER.qinv(stance[:, 0]))
    yaw[:, :2] = 0.
    if np.any(u.norm(yaw) < .1):
        raise ValueError('Ambiguous stance heading')
    yaw = u.unit(yaw)
    goal = ER.qmul(yaw[:, None], stance[:, CHEST])
    spine = rotation_mix(ER.qmul(target, u.REF_ROT[CHEST]), goal, recovery[:, None])
    parents = np.concatenate((world[:, parent, None], spine[:, :-1]), 1)
    out = local.copy()
    out[:, CHEST] = ER.qmul(ER.qinv(parents), spine)
    # Correct retraction in the chest frame. Leave a forward reaching shoulder
    # free, preserving the existing left/right asymmetry during a crossing.
    clav = local[:, CLAVICLES]
    depth = shoulder_points(pos, clav)[..., 1]
    rest_clav = u.unit(idle[None, CLAVICLES, 4:8])
    neutral = shoulder_points(idle[None, :, :3], rest_clav)[..., 1]
    amount = .50*np.clip((neutral-depth)/3.2, 0., 1.)
    amount[1:-1] += .25*np.diff(amount, 2, axis=0)
    amount += (1.-amount)*recovery[:, None]
    out[:, CLAVICLES] = rotation_mix(clav, rest_clav, amount)
    clav_world = ER.qmul(spine[:, -1, None], out[:, CLAVICLES])
    out[:, UPPER_ARMS] = ER.qmul(ER.qinv(clav_world), world[:, UPPER_ARMS])
    # Let the arms follow the body into guard after the last strike.
    arm = [i for chain in u.ARMS.values() for i in chain[1:]]
    out[:, arm] = rotation_mix(out[:, arm], u.unit(idle[None, arm, 4:8]), recovery[:, None])
    neck, head = [ER.S_IDX[name] for name in ('NPC Neck [Neck]', 'NPC Head [Head]')]
    gaze = rotation_mix(world[:, head], ER.qmul(yaw, stance[:, head]), recovery)
    # A hard gaze limit on a fast crossing would give the head the chest's
    # angular velocity. Smooth just the correction in world space instead.
    limiting = fit_head(spine[:, -1], gaze)
    capped = ER.qmul(spine[:, -1], ER.qmul(limiting[:, 0], limiting[:, 1]))
    correction = u.qlog(ER.qmul(capped, ER.qinv(gaze)))
    for _ in range(12):
        correction[1:-1] += .25*np.diff(correction, 2, axis=0)
    gaze = ER.qmul(u.qexp(correction), gaze)
    cervical = fit_head(spine[:, -1], gaze, preserve_look=True)
    # Matching the gaze alone leaves a different neck/head split at rest.
    # Recover the idle split without shifting the gaze we just fitted.
    out[:, neck] = rotation_mix(cervical[:, 0], u.unit(idle[None, neck, 4:8]), recovery)
    look = ER.qmul(cervical[:, 0], cervical[:, 1])
    out[:, head] = ER.qmul(ER.qinv(out[:, neck]), look)
    return u.stable_signs(u.unit(out))


def fit_spine(pos, local, reference, *, lean_limit=None):
    """Adapt spine curvature to the ratio of spine length to arm length.

    reference is a synchronized joint array in target axes (arbitrary units).
    Shorten excessive curvature around the spine chord, not around world up.
    Apply an optional whole-trunk lean limit independently of the bend.
    The pelvis, legs and translations stay untouched.
    """
    p, q = ER.fk(ER.S_PARENTS, pos, local)
    chain = CHEST + [35]
    def relative_length(points):
        arm = np.mean([u.norm(points[:, h]-points[:, f])+u.norm(points[:, f]-points[:, s])
                       for _, s, f, h in u.ARMS.values()], axis=0)
        spine = u.norm(np.diff(points[:, chain], axis=1)).sum(axis=1)
        if np.any(arm < 1.e-6) or np.any(spine < 1.e-6):
            raise ValueError('Missing spine or arm landmarks')
        return spine/arm
    ratio = np.minimum(1., relative_length(reference)/relative_length(p))
    bones = np.diff(p[:, chain], axis=1)
    chord = u.unit(bones.sum(axis=1))
    axes = u.unit(bones)
    bend = u.norm(_swing(axes[:, 0], axes[:, 2]))
    excess = np.clip((bend-np.radians(12.))/np.radians(27.), 0., 1.)
    amount = (1.-ratio**1.6)*excess**2*(3.-2.*excess)
    adjust = _swing(axes, chord[:, None])*amount[:, None, None]
    lift = np.zeros_like(chord)
    if lean_limit is not None:
        to_up = _swing(chord, np.array([0., 0., 1.]))
        lift = to_up-_soft_limit(to_up, *np.radians(lean_limit))
    for v in (adjust, lift):
        for _ in range(3):
            v[1:-1] = .25*v[:-2]+.5*v[1:-1]+.25*v[2:]
    world = ER.qmul(u.qexp(lift)[:, None], ER.qmul(u.qexp(adjust), q[:, CHEST]))
    parent = np.concatenate((q[:, ER.S_PARENTS[CHEST[0]], None], world[:, :-1]), axis=1)
    out = local.copy()
    out[:, CHEST] = ER.qmul(ER.qinv(parent), world)
    return out


def fit_clavicles(pos, calibrated):
    """Bound shoulder travel after the Skyrim basis change, preserving arm direction."""
    delta = u.qlog(ER.qmul(ER.qinv(REST), calibrated[:, CLAVICLES]))
    delta = _soft_limit(delta, *np.radians([20., 15.]))
    # Find the largest safe fraction of the swing for each side. Leave room
    # at both edges for interpolation and avoid frame-wise clamp chatter.
    lo, hi = np.zeros(delta.shape[:2]), np.ones(delta.shape[:2])
    for _ in range(10):
        frac = (lo+hi)*.5
        probe = ER.qmul(REST, u.qexp(frac[..., None]*delta))
        pts = shoulder_points(pos, probe)
        pts[..., 0] *= [-1., 1.]
        valid = np.all((pts >= [11.95, -8., 104.]) & (pts <= [15.15, 4., 111.5]), axis=-1)
        lo, hi = np.where(valid, frac, lo), np.where(valid, hi, frac)
    for _ in range(4):
        lo[1:-1] = np.minimum(lo[1:-1], .25*lo[:-2]+.50*lo[1:-1]+.25*lo[2:])
    out = calibrated.copy()
    new = ER.qmul(REST, u.qexp(lo[..., None]*delta))
    change = ER.qmul(ER.qinv(new), calibrated[:, CLAVICLES])
    out[:, UPPER_ARMS] = ER.qmul(change, calibrated[:, UPPER_ARMS])
    out[:, CLAVICLES] = new
    return out


def shoulder_points(offsets, q):
    """Shoulder centres in the bind-pose chest frame, independent of lean and root motion."""
    spine = CHEST[-1]
    return u.REF_POS[spine] + ER.qrot(u.REF_ROT[spine], offsets[..., CLAVICLES, :] +
                                      ER.qrot(q, offsets[..., UPPER_ARMS, :]))


def shoulder_report(pos, rotations):
    q = u.unit(rotations[:, CLAVICLES])
    angle = np.degrees(u.norm(u.qlog(ER.qmul(ER.qinv(REST), q))))
    points = shoulder_points(pos, q)
    span = u.norm(points[:, 0] - points[:, 1])
    return dict(mean_deg=angle.mean(0).tolist(), peak_deg=angle.max(0).tolist(),
                min_width=float(span.min()), max_width=float(span.max()),
                forward_max=float(points[..., 1].max()), height_max=float(points[..., 2].max()))


def check_shoulders(pos, rotations):
    """STB two-handed release gate. Evaluate the final IK pose and each half-key."""
    times = np.arange(2*len(rotations)-1)*.5
    stats = shoulder_report(u.interpolate(pos, times), u.interpolate(rotations, times, True))
    if (max(stats['peak_deg']) > 52. or stats['forward_max'] > 7. or stats['height_max'] > 115.
            or stats['min_width'] < 23. or stats['max_width'] > 32.):
        raise ValueError(f'Shoulder outside the calibrated STB envelope: {stats}')
    return stats


def smooth_fit(rotations, clip):
    """Reduce isolated solve jitter, preserving endpoints and the calibrated strike pose."""
    out = u.unit(rotations.copy())
    keys = np.arange(1, len(out)-1)
    weight = np.ones(len(keys))
    for when in clip.times('HitFrame'):
        separation = np.abs(keys-when/clip.dt)
        t = np.clip(separation/4., 0, 1)
        weight = np.minimum(weight, t*t*(3-2*t))
    local = out[:, PLACEMENT]
    middle = local[1:-1]
    neighbors = [side*np.where((side*middle).sum(-1, keepdims=True) < 0, -1., 1.)
                 for side in (local[:-2], local[2:])]
    average = u.unit(2*middle + neighbors[0] + neighbors[1])
    out[1:-1, PLACEMENT] = u.unit(middle + weight[:, None, None]*(average-middle))
    continuous_twists(out)
    return u.stable_signs(u.unit(out))


def body_envelope():
    """Cover both BodySlide endpoints plus the larger vanilla pectoral and head sections."""
    body = u.ube_body()
    body.extend([
        u.ellipsoid('upper chest', 'NPC Spine2 [Spn2]', (0, -2.3, 99), (14.2, 12.6, 12.0)),
        u.ellipsoid('waist', 'NPC Spine1 [Spn1]', (0, -.5, 83), (11.7, 10.6, 11.5)),
        u.ellipsoid('head', 'NPC Head [Head]', (0, 2.2, 120), (7.4, 9.5, 11.8)),
    ])
    for side in (-1, 1):
        body.append(u.ellipsoid('upper chest', 'NPC Spine2 [Spn2]', (side*8.6, 2.5, 100), (5.0, 6.7, 8.6)))
    return body


class CoupledSolver(u.RetargetSolver):
    def prepare_shoulders(self):
        self.clav_slots = [self.slot[i] for i in CLAVICLES]
        self.stay[self.clav_slots] = np.radians(4.)

    def residuals(self, ids, delta, neighbor=None):
        error = super().residuals(ids, delta, neighbor)
        local = ER.qmul(self.raw[ids][:, None, CLAVICLES], u.qexp(delta[..., self.clav_slots, :]))
        distance = u.norm(u.qlog(ER.qmul(ER.qinv(REST), local)))
        points = shoulder_points(self.pos[ids, None], local)
        points[..., 0] *= [-1., 1.]
        excursion = points - np.clip(points, [11.4, -8., 104.], [16., 4.5, 111.5])
        error = np.concatenate((error, np.maximum(distance-np.radians(40), 0)/np.radians(.8),
                                excursion.reshape(*error.shape[:2], -1)/.22), axis=-1)
        # Weapon-local log rotation. X/Z change the blade direction, Y rolls the grip.
        error[..., 3:6] *= self.direction_weight[ids, None, :]
        if self.release is not None:
            _, q = self.fk(ids, delta)
            hand = q[..., self.mapping[u.ARMS['L'][-1]], :]
            offset = u.qlog(ER.qmul(ER.qinv(self.hand_rot[ids, None]), hand))
            constraint = self.release[ids, None, None]*offset/np.radians(4)
            error = np.concatenate((error, constraint), axis=-1)
        return error

    def segments(self, ids, p, q):
        starts, ends, radii = super().segments(ids, p, q)
        # A capsule at the armpit is partly inside its own chest by construction.
        # Weight distal clearance, then validate the proximal skin on the actual mesh.
        for i in (0, self.per_arm):
            starts[..., i+1, :] += .20*(ends[..., i+1, :] - starts[..., i+1, :])
            radii[i+1:i+5] += [.05, .75, .55, .4]
        return starts, ends, radii


def _smooth_head(q):
    fixed=u.stable_signs(q[:,None])[:,0]
    out=fixed.copy()
    out[1:-1]=u.unit(.25*fixed[:-2]+.5*fixed[1:-1]+.25*fixed[2:])
    return out


def fit_head(chest,target, *, preserve_look=False):
    # Avoid rotating all the way around when the retargeted torso turns
    # farther than its source. Split the swing across both cervical joints.
    NECK, HEAD = ER.S_IDX['NPC Neck [Neck]'], ER.S_IDX['NPC Head [Head]']
    neck0,head0=u.unit(ER.S_REF[[NECK,HEAD],4:8].astype(float))
    rest=ER.qmul(neck0,head0)
    filtered = _smooth_head(target)
    if preserve_look:
        # Already calibrated ground attacks have large but intentional
        # head turns. Keep their direction, distributing it over both joints.
        local = ER.qmul(ER.qinv(chest), filtered)
        turn = u.qlog(ER.qmul(local, ER.qinv(rest)))
        neck = ER.qmul(u.qexp(turn*.46), neck0)
        return np.stack([neck, ER.qmul(ER.qinv(neck), local)], axis=1)
    local=ER.qmul(ER.qinv(chest),_smooth_head(filtered))
    turn=u.qlog(ER.qmul(local,ER.qinv(rest)))
    size=u.norm(turn)
    threshold,tail=np.radians([65.,18.])
    limited=np.minimum(size,threshold)+tail*np.tanh(np.maximum(size-threshold,0)/tail)
    turn*= (limited/np.maximum(size,1e-10))[:,None]
    neck=ER.qmul(u.qexp(turn*.44),neck0)
    head=ER.qmul(ER.qinv(neck),ER.qmul(u.qexp(turn),rest))
    return np.stack([neck,head],axis=1)



class PairSolver(CoupledSolver):
    """Keep both shoulder centres within the calibrated band during dual-wield IK."""
    def residuals(self,ids,delta,neighbor=None):
        base=super().residuals(ids,delta,neighbor)
        local=ER.qmul(self.raw[ids][:,None,CLAVICLES],u.qexp(delta[...,self.clav_slots,:]))
        points=shoulder_points(self.pos[ids,None],local)
        span=u.norm(points[...,0,:]-points[...,1,:])
        return np.concatenate([base,((span-np.clip(span,23.45,31.65))/.055)[...,None]],axis=-1)


def axial_roll(rot, bone, axis):
    """Continuous signed rotation about a bind axis in the parent frame."""
    delta = ER.qmul(rot[:, bone], ER.qinv(ER.S_REF[bone, 4:8]))
    angle = np.unwrap(2*np.arctan2(delta[:, :3] @ axis, delta[:, 3]))
    return angle - np.round(np.median(angle)/(2*np.pi))*(2*np.pi)


def _soft_roll(angle, knee, tail):
    excess = np.maximum(0., abs(angle)-knee)
    return angle + np.sign(angle)*(tail*np.tanh(excess/tail)-excess)


def _upper_roll(rot, upper, fore, first, second, angle):
    """Split roll along the skinned upper arm without collapsing its middle.

    Both upper-arm helpers affect the same cross section on STB. The second
    is a child of the first, so its correction is relative to that rotated
    frame. A nearly 180 degree difference from UpperArm collapses vertices
    with equal weights even when every individual key is smooth.
    """
    rest = ER.S_REF
    if ER.S_PARENTS[first] != upper or ER.S_PARENTS[second] != first:
        raise ValueError('Unexpected upper-arm twist hierarchy')
    axis = u.unit(rest[fore, :3])
    child_axis = ER.qrot(ER.qinv(rest[first, 4:8]), axis)
    knee, tail = np.radians([24., 46.])
    proximal = _soft_roll(angle, knee, tail)
    for _ in range(2):
        proximal[1:-1] += .25*np.diff(proximal, 2)
    distal = -.46*np.sign(proximal)*np.maximum(abs(proximal)-knee, 0.)
    for j, roll, direction in ((first, proximal, axis), (second, distal, child_axis)):
        rot[:, j] = ER.qmul(u.qexp(roll[:, None]*direction), rest[j, 4:8])


def soften_windup(rot, chain, dt, start, end, iterations):
    """Spread a fast entrance over the wind-up only. Preserve both endpoints."""
    count = round(end/dt)+1
    if not 0. < start < end or not 3 <= count <= len(rot):
        raise ValueError('Invalid wind-up interval')
    arm = u.stable_signs(u.unit(rot[:count, chain]))
    smooth = arm.copy()
    for _ in range(iterations):
        smooth[1:-1] = u.unit(.25*smooth[:-2]+.5*smooth[1:-1]+.25*smooth[2:])
    fade = np.clip((np.arange(count)*dt-start)/(end-start), 0., 1.)
    rot[:count, chain] = rotation_mix(arm, smooth, np.cos(.5*np.pi*fade[:, None])**2)


def continuous_twists(rot, *, upper_step=None, forearm_step=None, spread_roll=False):
    """Unwrap first. Multiplying principal angles by 0.5 creates a 180 degree jump at +/-pi."""
    from gen_ec_anims import ARM_TWIST, FOREARM_TWIST1, FOREARM_TWIST2, UPPERARM_TWIST1
    rest = ER.S_REF
    for _, upper, fore, hand, ut1, ut2, ft1, ft2 in ARM_TWIST:
        upper, fore, hand, ut1, ut2, ft1, ft2 = map(u.IDX.get, (upper, fore, hand, ut1, ut2, ft1, ft2))
        for bone, end, twists in ((hand, hand, [(ft1, FOREARM_TWIST1), (ft2, FOREARM_TWIST2)]),
                                  (upper, fore, [(ut1, UPPERARM_TWIST1), (ut2, 0.)])):
            axis = u.unit(rest[end, :3])
            local = axis if bone == hand else ER.qrot(rest[upper, 4:8], axis)
            angle = axial_roll(rot, bone, local)
            step = upper_step if bone == upper else forearm_step
            if step is not None:
                scale_max = max(abs(scale) for _, scale in twists)
                # The swing/twist decomposition is ill-conditioned when the
                # arm points back along its bind axis. Spread only the fast
                # part of the unwrapped roll, never the hand or weapon tracks.
                for _ in range(10):
                    fast = np.abs(np.diff(angle)*scale_max) > np.radians(step)
                    if not fast.any():
                        break
                    mask = fast[:-1] | fast[1:]
                    angle[1:-1] += .28*np.diff(angle, 2)*mask
            if spread_roll and bone == upper:
                _upper_roll(rot, upper, fore, ut1, ut2, angle*UPPERARM_TWIST1)
                continue
            for target, scale in twists:
                roll = angle*scale
                if spread_roll:
                    # Forearm helpers are siblings. Share large excursions
                    # with the palm while preserving the original idle roll.
                    excess = angle-_soft_roll(angle, *np.radians([27., 13.]))
                    roll -= (.13 if target == ft1 else .06)*excess
                rot[:, target] = ER.qmul(u.qexp(roll[:, None]*axis), rest[target, 4:8])


def swivel(pos, rot, side, degrees, shoulder=False):
    """Reposition an elbow around the shoulder-wrist axis, preserving both hand transforms.

    With shoulder=True the clavicle also moves. Always check final shoulder
    bounds and the skinned mesh after this operation.
    """
    clav, upper, fore, hand = u.ARMS[side]
    base = clav if shoulder else upper
    p, g = ER.fk(ER.S_PARENTS, pos, rot)
    axis = u.unit(p[:, hand]-p[:, base])
    delta = u.qexp(axis*np.radians(np.asarray(degrees).reshape(-1, 1)))
    start = ER.qmul(ER.qinv(g[:, ER.S_PARENTS[base]]), delta)
    rot[:, base] = ER.qmul(start, g[:, base])
    rot[:, hand] = ER.qmul(ER.qinv(ER.qmul(delta, g[:, fore])), g[:, hand])
    continuous_twists(rot)


def stabilize_arm_recovery(source, solved, first, last):
    """Bridge the IK offset across a quiet interval using the source motion.

    Independent clearance solves can alternate between two valid poses.
    Keep the animation underneath the correction, and ease only the offset
    between trusted keys. Include one lead-in sample to soften the join.
    """
    if source.shape != solved.shape or not 1 < first < last - 1 < len(solved) - 1:
        raise ValueError('Invalid recovery interval')
    out = solved.copy()
    anchors = np.array([first, last])[:, None]
    offset = u.qlog(ER.qmul(solved[anchors, ARM], ER.qinv(source[anchors, ARM])))
    keys = np.arange(first + 1, last)
    t = (keys - first) / (last - first)
    w = t**3 * (10 + t * (-15 + 6*t))
    correction = offset[0] + w[:, None, None] * (offset[1] - offset[0])
    out[keys[:, None], ARM] = ER.qmul(u.qexp(correction), source[keys[:, None], ARM])
    window = slice(first - 2, last + 1)
    local = u.stable_signs(out[window, ARM].copy())
    for _ in range(3):
        local[1:-1] = u.unit(.25*local[:-2] + .5*local[1:-1] + .25*local[2:])
    out[first-1:last, ARM] = local[1:-1]
    continuous_twists(out)
    solved[first-1:last, ARM + TWIST] = out[first-1:last, ARM + TWIST]


def approach(rows, clip, lean, yaw):
    """Bounded torso adjustment for a missed centre probe at the opening of a swing."""
    if np.hypot(lean, yaw) > 5 or len(clip.times('HitFrame')) != 1:
        raise ValueError('Expected a single strike and at most five degrees of correction')
    start = next(t for t, tag in clip.events if tag.startswith('Collision_Add.'))
    end = clip.times('HitFrame')[0]
    time = np.arange(len(rows))*clip.dt

    def smooth(x):
        x = np.clip(x, 0, 1)
        return x**3*(10+x*(-15+6*x))

    amount = smooth((end+.046-time)/.134)*smooth((time-(start-.34))/.20)
    if amount[0] or amount[-1]:
        raise ValueError('Adjustment would change a clip boundary')
    turn = u.qexp(np.radians(np.array([0, lean, yaw]))*amount[:, None]/len(CHEST))
    q = u.unit(rows[:, :, 4:8].astype(float))
    for bone in CHEST:
        _, world = ER.fk(ER.S_PARENTS, rows[:, :, :3].astype(float), q)
        parent = world[:, ER.S_PARENTS[bone]]
        q[:, bone] = ER.qmul(ER.qmul(ER.qinv(parent), turn), world[:, bone])
    out = rows[:, :, 4:8].copy()
    out[:, CHEST] = q[:, CHEST]
    return out


def release_curve(span):
    """Detect a hand sliding past the gripping hand and moving off the hilt."""
    lateral = u.norm(span[:, :2])
    index = np.arange(len(span))
    falling = np.flatnonzero((lateral[:-1] < 15) & (lateral[1:] >= 15))
    weight = np.zeros(len(span))
    for frame in falling:
        if np.min(np.abs(span[max(0, frame-1):frame+2, 2])) < 5:
            weight = np.maximum(weight, np.exp(-.5*((index-frame)/4.)**2))
    return weight


def solve(action, rows, seed, profile, segments, iterations, clip):
    source, ep, eq, alignment = a.aligned_source(action, rows, {})
    pos = rows[:, :, :3].astype(float)
    ref = u.unit(rows[:, :, 4:8].astype(float))
    start = u.unit(seed[:, :, 4:8].astype(float))
    raw = ref.copy()
    raw[:, PLACEMENT] = u.legacy.soften_fast_rotations(source[:, PLACEMENT].copy())
    raw[:, u.FINGERS] = start[:, u.FINGERS]
    pole = action.category in ('Battleaxe', 'Warhammer', 'Kw Spear_2h')
    grip = u.Grip(a.LIMITS[action.category], segments, allow_forward_grip=pole,
                  allow_reverse_axis=pole, weapon_limb_checks=True)
    profile = dict(profile, minimum_hand_spacing=13 if pole else 11.3)
    span = ER.qrot(ER.qinv(eq[:, ER.E_IDX['R_Weapon']]),
                   (ep[:, ER.E_IDX['L_Finger2']] + ep[:, ER.E_IDX['L_Finger22']]
                    - ep[:, ER.E_IDX['R_Finger2']] - ep[:, ER.E_IDX['R_Finger22']])/2)*u.legacy.cal['motion_scale']
    contact = np.clip((15-u.norm(span[:, :2]))/9, 0, 1)
    contact = contact**2*(3-2*contact)
    if pole:
        axis = np.clip((abs(span[:, 2])-3)/6, 0, 1)
        contact *= axis**2*(3-2*axis)
    release = release_curve(span)
    if release.any():
        iterations = max(iterations, 22)
        phase = np.clip((release-.48)/.44, 0., 1.)
        contact *= 1-phase**2*(3-2*phase)
    p, q = ER.fk(ER.S_PARENTS, pos, raw)
    right = ER.qrot(ER.qinv(q[:, u.WEAPON]), u.legacy.center(p, 'R')-p[:, u.WEAPON])
    target = np.zeros_like(right)
    target[:, 1] = np.clip(right[:, 1]+span[:, 2], *grip.limits)
    raw = skyrim_shoulders(raw)
    # D is already baked into raw. Adding the legacy soft prior would apply it twice.
    solver = CoupledSolver(pos, raw, start, grip, contact, target, body_envelope(), profile, clavicle_prior=0.)
    solver.prepare_shoulders()
    # Keep the original wrist and elbow targets, as in reach_arms. Let the IK
    # solve reach with the corrected basis and two hands sharing the same hilt.
    solver.weapon_pos = p[:, u.WEAPON]
    solver.hand_pos = p[:, u.ARMS['L'][-1]]
    solver.elbow_pos = p[:, [u.ARMS[s][2] for s in 'LR']]
    solver.release = release if release.any() else None
    solver.weapon_rot = ER.qmul(eq[:, ER.E_IDX['R_Weapon']], np.asarray(u.legacy.cal['offsets']['Weapon']))
    # A previous fit can contain a badly twisted wrist as the supporting hand
    # leaves the hilt. Never treat its orientation as the free-hand target.
    solver.hand_rot = ER.qmul(eq[:, ER.E_IDX['L_Hand']], np.asarray(u.legacy.cal['offsets'][ER.S_NAMES[u.ARMS['L'][-1]]]))
    weight = np.zeros(len(rows))
    for when in clip.times('HitFrame'):
        weight = np.maximum(weight, np.exp(-.5*((np.arange(len(rows))*clip.dt-when)/.10)**2))
    solver.direction_weight = np.column_stack((4+6*weight, 2+weight, 4+6*weight))
    solver.pose_smooth_sigma = 2.
    solver.grip_sigma = .065
    solver.grip_axis_sigma = .018
    solver.body_margin[:] = .6
    solver.limb_margin[:] = .55
    solver.stay[:5] = np.radians([4, 4, 4, 6, 6])
    initial = u.qlog(ER.qmul(ER.qinv(raw[:, solver.joints]), start[:, solver.joints]))
    delta = solver.solve(initial=initial, iterations=0, smooth_iterations=iterations)
    solved = solver.rotations(delta)
    continuous_twists(solved)
    solved = u.stable_signs(u.unit(solved))
    metrics = dict(alignment=alignment, keys=solver.measure_pose(solved), shoulders=shoulder_report(pos, solved),
                   arms=bend_report(solved, ARM), twists=bend_report(solved, TWIST), spine=bend_report(solved, CHEST))
    return solved, metrics


def write(source, target, solved, canonical, *, tracks=EDIT):
    data, rows, mapping, full = a.read_interleaved(source)
    intro = 'Intro' in source.stem
    ref = canonical[:1] if intro else canonical
    if mapping != list(range(99)) or (not intro and rows.shape != ref.shape):
        raise ValueError(f'Unsupported variant {source}')
    if not set(tracks).issubset(EDIT):
        raise ValueError('Track outside the editable upper body')
    # Directional templates have different finger curls. They need not
    # match the canonical clip and remain byte-identical unless selected.
    frozen = [i for i in range(99) if i not in EDIT]
    if (not np.allclose(full[:, :, :3], ref[:, :, :3], atol=.004)
            or not np.allclose(abs((full[:, frozen, 4:8]*ref[:, frozen, 4:8]).sum(-1)), 1, atol=.0005)):
        raise ValueError(f'Incompatible directional template {source}')
    rows[:, tracks, 4:8] = (solved[:1] if intro else solved)[:, tracks]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    saved = target.read_bytes()
    if saved != data or not np.isfinite(rows).all():
        raise ValueError(target)
    offset = u.transform_offset(data, rows)
    keep = np.ones(rows.shape, dtype=bool)
    keep[:, tracks, 4:8] = False
    original = source.read_bytes()
    end = offset+rows.nbytes
    if (original[:offset] != saved[:offset] or original[end:] != saved[end:]
            or np.frombuffer(original, '<f4', rows.size, offset).reshape(rows.shape)[keep].tobytes() != rows[keep].tobytes()):
        raise ValueError('Unexpected HKX changes')
    if Clip(saved).events != Clip(original).events:
        raise ValueError('Changed event timeline')


def build(job):
    action, paths, seed_root, out, iterations = job
    preferred = '2HM_AttackRight' if action.name in ('Light1', 'Light3') else '2HM_AttackLeft'
    main = min((p for p in paths if 'Intro' not in p.stem), key=lambda p: (p.stem != preferred, len(p.name), p.name))
    profile = json.loads(PROFILES.read_text(encoding='utf-8'))[action.category]
    segments = a.envelope(action.category)
    rows = a.read_interleaved(EC/main)[3]
    if seed_root:
        seed = a.read_interleaved(seed_root/main)[3]
        if rows.shape != seed.shape or not np.allclose(rows[:, :, :3], seed[:, :, :3], atol=.004):
            raise ValueError(f'Stale seed {main}')
    else:
        rot, _ = a.solve_group(action, rows, u.ube_body(), profile, {}, {action.right: segments}, 15)
        seed = rows.copy()
        seed[:, :, 4:8] = rot
    solved, metrics = solve(action, rows, seed, profile, segments, iterations, Clip((EC/main).read_bytes()))
    for path in paths:
        write(EC/path, out/path, solved, rows)
    print(action.name, len(paths), metrics, flush=True)
    return action.name, dict(metrics=metrics, main=main.as_posix(), paths=[p.as_posix() for p in paths])


def groups(category):
    roots = sources(u.MODS.parent, 'STB')
    result = defaultdict(list)
    for f in sorted((EC/u.OAR).glob(category+'*/**/*.hkx')):
        rel = f.relative_to(EC)
        if a.class_prefix(rel.parts[len(u.OAR.parts)]) != category:
            continue
        if winner(roots, rel) != f:
            raise ValueError(f'Overridden active animation {rel}')
        result[a.identify(rel)].append(rel)
    if not result:
        raise ValueError(category)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--class', dest='category', required=True)
    parser.add_argument('--seed', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--iterations', type=int, default=24)
    parser.add_argument('--action', nargs='+')
    args = parser.parse_args()
    work = [(action, paths, args.seed, args.out, args.iterations) for action, paths in groups(args.category).items()
            if not args.action or action.name in args.action]
    if not work or set(args.action or ()) - {job[0].name for job in work}:
        parser.error('Unknown action in requested class')
    args.out.mkdir(parents=True, exist_ok=False)
    with ProcessPoolExecutor(args.jobs) as pool:
        report = dict(pool.map(build, work))
    (args.out/'build.json').write_text(json.dumps(report, indent=2))

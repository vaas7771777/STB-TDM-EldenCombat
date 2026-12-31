"""Adapt two-handed polearm cuts to the STB battleaxe.
Run in the local Blender Python workspace. The original EC templates supply
the combo clock, per-direction annotations and closed finger poses.
"""
import json
import numpy as np
import universal_retarget_stb as z
import retarget_pairs as pairs
from short_weapon_fit import GRIP
from retarget_scan import rows
from hkx_reader import Clip
from hkx_profiles import OAR

er, u, a = z.ER, z.u, z.a
MOD = pairs.MOD
OUT = pairs.ROOT / 'build/halberd-axe'
CAT = 'Battleaxe'
PROFILE = dict(json.loads(z.PROFILES.read_text())[CAT], minimum_hand_spacing=13.)
AXIS = np.array([0., 1., 0.])
W = u.WEAPON
LH = u.ARMS['L'][-1]


# Use the single-hit swing for both charge levels. Match the clock of the
# existing charge segment and avoid a second visually unregistered strike.
# The two running cuts come from spear and reaper respectively.
ACTIONS = ('Light1', 'Light2', 'Light3', 'Light4', 'Heavy1', 'Heavy1Charge',
           'Heavy2', 'Heavy2Charge', 'RunLight', 'RunHeavy')
EXTRA = {'Heavy1': (9, 'Heavy1', 17.65), 'Heavy2': (9, 'Heavy2', 20.60),
         'RunLight': (8, 'RunLight', 17.45), 'RunHeavy': (18, 'RunLight', 20.65)}


def lookup(name):
    paths, = [v for k, v in z.groups(CAT).items() if k.name == name]
    return paths


def timeline(name, clip):
    strike, = clip.times('HitFrame')
    cancel, = clip.times('AttackWinStart', 'AttackWinStartLeft')
    if name.startswith('Light'):
        step = int(name[-1])
        d = er.action(9, name, True)
        start, end = d['hits'][0][:2]
        at = (start+end)/2 + (0., 0., -.28, -.75)[step-1]
    else:
        weapon, move, at = EXTRA[name.removesuffix('Charge')]
        d = er.action(weapon, move, True)
    n = er.frames_of(d['source'])
    anchor = strike/clip.dt
    anchors = [0, anchor, cancel/clip.dt, clip.frames-1]
    keys = [0, at, d['cancel_light'], n-1]
    if name.startswith('Heavy2'):
        keys[-1] = min(n-1, d['cancel_light'] + (anchors[-1]-anchors[-2])*.63)
    if name.endswith('Charge'):
        hold = 12 if name == 'Heavy1Charge' else 20
        anchors[1:1] = [hold, anchor-21]
        keys[1:1] = [hold*.45, at-10.5]
    time = np.interp(np.arange(clip.frames), anchors, keys)
    for _ in range(5):
        time[1:-1] = .25*time[:-2]+.5*time[1:-1]+.25*time[2:]
    return d, time, anchor


def source(name):
    clip = Clip((MOD/lookup(name)[0]).read_bytes())
    d, time, strike = timeline(name, clip)
    key = d['source']
    names, lib = pairs.bevy()
    bevy = lib[key][1]
    n = len(bevy)
    ep, eq = er.er_globals(key, n)
    assert n == er.frames_of(key)
    assert np.max(u.norm(bevy-ep[:, [er.E_IDX[j] for j in names]])) < .0001
    fingers = Clip((MOD/OAR/CAT/'2HW_AttackRight.hkx').read_bytes())
    pos, rot = er.retarget(key, n, u.legacy.cal)
    pos = u.interpolate(pos, time)
    rot = u.interpolate(rot, time, True)
    rot[:, u.FINGERS] = rows(fingers)[0, u.FINGERS, 4:8]
    u.grip_fingers(rot, np.ones(len(time)), PROFILE)
    rot[:, z.PLACEMENT] = u.legacy.soften_fast_rotations(rot[:, z.PLACEMENT].copy())
    ep, eq = u.interpolate(ep, time), u.interpolate(eq, time, True)
    span = er.qrot(er.qinv(eq[:, er.E_IDX['R_Weapon']]),
                   (ep[:, er.E_IDX['L_Finger2']] + ep[:, er.E_IDX['L_Finger22']]
                    - ep[:, er.E_IDX['R_Finger2']] - ep[:, er.E_IDX['R_Finger22']])/2)*u.legacy.cal['motion_scale']
    world = er.qmul(eq[:, er.E_IDX['R_Weapon']], np.asarray(u.legacy.cal['offsets']['Weapon']))
    # Translate along the handle in hand space, keeping the wrist anchored.
    pos[:, W] += er.qrot(GRIP, AXIS)*18
    rot[:, 39] = er.qmul(rot[:, 39], er.qmul(rot[:, W], er.qinv(GRIP)))
    rot[:, W] = GRIP
    motion = np.column_stack([np.interp(time, np.arange(n), col) for col in np.array(pairs.dlc.era_info(d)['motion']).T])
    return pos, u.stable_signs(u.unit(rot)), span, world, strike, motion


FACE = np.array([-17., 42., 0.])


class AxeFit(z.PairSolver):
    def residuals(self, ids, delta, neighbor=None):
        base = super().residuals(ids, delta, neighbor)
        p, q = self.fk(ids, delta)
        j = self.mapping[W]
        face = p[..., j, :] + er.qrot(q[..., j, :], FACE)
        aim = (face-self.face[ids, None])*self.weight[ids, None, None]/2.3
        bends = []
        for hand in (LH, u.ARMS['R'][-1]):
            local = er.qmul(self.raw[ids, None, hand], u.qexp(delta[..., self.slot[hand], :]))
            bends.append(np.maximum(0., 2*np.sum(local[..., :2]**2, axis=-1, keepdims=True)-.36)*17.)
        return np.concatenate([base, aim, *bends], axis=-1)


def setup(pos, raw, span, world, strike):
    n = len(pos)
    p, q = er.fk(er.S_PARENTS, pos, raw)
    ref = z.skyrim_shoulders(raw)
    grip = u.Grip((-28, 18), a.envelope(CAT), allow_forward_grip=True, weapon_limb_checks=True)
    target = np.zeros((n, 3))
    target[:, 1] = np.clip(-17+span[:, 2], -3, 17)
    s = AxeFit(pos, ref, ref, grip, np.ones(n), target, z.body_envelope(), PROFILE, clavicle_prior=0.)
    s.prepare_shoulders()
    s.grip_low[:] = -4
    s.release = None
    s.weapon_pos = p[:, W]
    s.weapon_rot = world
    s.elbow_pos = p[:, [u.ARMS[side][2] for side in 'LR']]
    w = np.exp(-.5*((np.arange(n)-strike)/6)**2)
    s.weight = w
    face = p[:, W]+er.qrot(world, FACE)
    center = face[round(float(strike))]
    offset = np.clip(np.array([0., 95., 83.])-center, [-17, 0, -11], [17, 28, 12])
    s.face = face + w[:, None]*offset
    s.direction_weight = np.column_stack([3+5*w, 2+3*w, 3+5*w])
    s.pose_smooth_sigma = 1.65
    s.grip_sigma = .075
    s.grip_axis_sigma = .018
    s.body_margin[:] = 1.15
    s.limb_margin[:] = .6
    s.weapon_margin[:] = .7
    s.stay[:5] = np.radians([4,4,4,6,6])
    return s


def clearance(name, pos, rot, time):
    """Clear the axillary folds on both male body weights in source time."""
    rot = rot.copy()

    def band(lo, hi, pad):
        x = np.maximum(0., np.maximum(lo-time, time-hi))
        return .5+.5*np.cos(np.pi*np.minimum(1., x/pad))
    if name.startswith('Heavy1'):
        z.swivel(pos, rot, 'L', 11*band(12, 15, 5), False)
        z.swivel(pos, rot, 'R', 17*band(13, 16, 5), False)
    if name.startswith('Heavy2'):
        z.swivel(pos, rot, 'L', 10*band(0, 2, 4)+5*band(10.5, 11.5, 3), False)
        z.swivel(pos, rot, 'R', 10.5*band(5, 13.5, 3.5) + 4*band(5, 7.5, 3), True)
        z.swivel(pos, rot, 'R', -9*band(5, 14, 4), False)
        # Distribute humeral roll without rotating the forearm in world space.
        roll = 15*band(5, 14, 4)
        delta = u.qexp(u.unit(pos[:, 32])*np.radians(roll[:, None]))
        rot[:, 31] = er.qmul(rot[:, 31], delta)
        rot[:, 32] = er.qmul(er.qinv(delta), rot[:, 32])
        z.continuous_twists(rot)
    return u.stable_signs(u.unit(rot))


def build(name, out):
    pos, raw, span, world, strike, motion = source(name)
    s = setup(pos, raw, span, world, strike)
    initial = np.zeros((len(pos), len(s.joints), 3))
    for _ in range(2):
        initial = s.solve(initial=initial, iterations=0, smooth_iterations=16)
    rot = s.rotations(initial)
    z.continuous_twists(rot)
    rot = u.stable_signs(u.unit(rot))
    paths = lookup(name)
    clip = Clip((MOD/paths[0]).read_bytes())
    d, time, _ = timeline(name, clip)
    if name.startswith('Heavy'):
        rot = clearance(name, pos, rot, time)
    times = np.arange(8*(len(pos)-1)+1)/8
    dense = setup(u.interpolate(pos, times), u.interpolate(raw, times, True),
                  u.interpolate(span, times), u.interpolate(world, times, True), strike*8)
    metrics = dense.measure_pose(u.interpolate(rot, times, True))
    if (metrics['grip_max_error'] > .35 or metrics['grip_axis_max_deg'] > 3 or
            min(metrics[k+'_min_clearance'] for k in ('arm', 'arm_arm', 'weapon', 'weapon_limb')) < -.15):
        raise ValueError(f'Unsafe battleaxe fit {name}: {metrics}')
    stage(name, pos, rot, motion, out)
    return name, dict(source=d['source'], metrics=metrics, paths=[p.as_posix() for p in paths])


def stage(name, pos, rot, motion, out):
    pos = pos.copy()
    # Keep the planted toes inside the vertical range of the EC templates.
    p, _ = er.fk(er.S_PARENTS, pos, rot)
    lift = np.maximum(0., -1.8-p[:, 50:52, 2].min(axis=1))
    pos[:, 4, 2] += np.convolve(np.pad(lift, 4, mode='edge'), np.hanning(9)/4, mode='valid')
    z.check_shoulders(pos, rot)
    paths = lookup(name)
    if name.startswith('Light'):
        assert len(paths) == 36 and sum(p.stem.endswith('Intro') for p in paths) == 18
    else:
        assert len(paths) == (5 if name.startswith('Heavy') else 1)
    cache = {}
    for rel in paths:
        c = Clip((MOD/rel).read_bytes())
        intro = rel.stem.endswith('Intro')
        events = []
        for tm, text in c.events:
            if not intro and text.startswith('animmotion '):
                i = round(tm/c.dt)
                assert abs(tm-i*c.dt) < .00001
                text = 'animmotion %.2f %.2f %.2f' % tuple(motion[i])
            events.append((tm, text))
        key = intro, c.frames, c.duration, tuple(events)
        dest = out/rel
        if key not in cache:
            x, q = (np.repeat(v[:1], c.frames, axis=0) for v in (pos, rot)) if intro else (pos, rot)
            assert len(x) == c.frames
            pairs.b.write_hkx(dest, x, q, c.duration, events)
            data = dest.read_bytes()
            new = Clip(data)
            assert len(new.events) == len(events) and not new.unsorted
            assert all(abs(t0-t1) < 1e-6 and tag0 == tag1
                       for (t0, tag0), (t1, tag1) in zip(events, new.events))
            cache[key] = data
        else:
            dest.write_bytes(cache[key])
    print(f'{name}: {len(paths)} files, {len(cache)} timelines')


if __name__ == '__main__':
    import sys
    for action in sys.argv[1:] or ACTIONS:
        if action not in ACTIONS:
            raise ValueError(action)
        build(action, OUT/'stage')

"""Anatomical limits for fitted dual-wield attacks, in Skyrim joint space."""
import numpy as np
from universal_retarget_stb import ER as er, u, CHEST, continuous_twists
import short_weapon_fit as short

UP = np.array([0., 0., 1.])
FRONT = np.array([0., 1., 0.])


def smooth(v, passes=3):
    v = v.copy()
    for _ in range(passes):
        v[1:-1] = .25*v[:-2]+.50*v[1:-1]+.25*v[2:]
    return v


def spine(pos, raw):
    # The clavicles are children of Spine2. Rebalance the lumbar and
    # thoracic rotations in pelvis space before changing the chest pitch.
    _, g = er.fk(er.S_PARENTS, pos, raw)
    rel = er.qmul(er.qinv(g[:, 4, None]), g[:, CHEST])
    turn = u.qlog(rel[:, -1])
    q = raw.copy()
    for j, portion, pitch in [(0, .22, 1.), (1, .52, 7.)]:
        axis = turn*portion
        axis[:, 0] += np.radians(pitch)
        delta = u.qlog(er.qmul(er.qinv(rel[:, j]), u.qexp(axis)))
        rel[:, j] = er.qmul(rel[:, j], u.qexp(.78*smooth(delta)))
    # Positive rotation about chest X makes the sternum face the sky.
    elevation = np.degrees(np.arcsin(np.clip(er.qrot(g[:, 26], FRONT)[:, 2], -1, 1)))
    offset = -5 - .65*np.maximum(0., elevation-2) + .66*np.maximum(0., -elevation-31)
    offset = smooth(offset, 5)
    delta = u.qexp(np.radians(offset[:, None])*[1., 0., 0.])
    rel[:, 2] = er.qmul(rel[:, 2], delta)
    q[:, 24] = rel[:, 0]
    q[:, 25:27] = er.qmul(er.qinv(rel[:, :2]), rel[:, 1:])
    # Preserve the gaze. Avoid an opposite fold where the neck joins the chest.
    chest = er.qmul(g[:, 4], rel[:, 2])
    local = er.qmul(er.qinv(chest), g[:, 36])
    neck = u.qexp(.45*u.qlog(local)+np.radians([-6., 0., 0.]))
    q[:, 35] = er.qmul(raw[:, 35], u.qexp(.7*smooth(u.qlog(er.qmul(er.qinv(raw[:, 35]), neck)))))
    q[:, 36] = er.qmul(er.qinv(q[:, 35]), local)
    return u.stable_signs(u.unit(q))


class ArmFit(short.ShortFit):
    def features(self, ids, delta):
        p, q = self.fk(ids, delta)
        result = []
        for side, bone, goal, shaft, weight, running, reach_ref, handle, active in self.targets:
            upper, fore, hand = u.ARMS[side][1:]
            shoulder, elbow, wrist = [p[..., self.mapping[k], :] for k in (upper, fore, hand)]
            j = self.mapping[bone]
            head = p[..., j, :]+er.qrot(q[..., j, :], short.HEAD[self.cat])
            axis = er.qrot(q[..., j, :], short.SHAFT)
            w = weight[ids, None, None]
            reach = u.norm(wrist-shoulder)[..., None]
            def local(k):
                return er.qmul(self.raw[ids, None, k], u.qexp(delta[..., self.slot[k], :]))
            # In native DW attacks the elbow folds about local -X. Limit
            # lateral swing even if an unconstrained reach target is feasible.
            v = er.qrot(local(fore), UP)
            palm = er.qrot(local(hand), UP)
            result.extend([(head-goal[ids, None])*(.055+.20*w),
                           (axis-shaft[ids, None])*(4.+4*w),
                           (wrist-self.initial[ids, None, self.mapping[hand]])/9.,
                           (elbow-self.initial[ids, None, self.mapping[fore]])/9.,
                           np.maximum(0., .68-palm[..., 2:])*14.])
            anchor = POLL if self.cat == 'Waraxe' else BUTT
            butt = p[..., j, :]+er.qrot(q[..., j, :], anchor)
            result.append((butt-handle[ids, None])*active[ids, None, None]*.83)
            if running or self.cat == 'Waraxe':
                result.extend([v[..., :1]*11., np.minimum(v[..., 1:2]-.16, 0.)*14.])
            else:
                result.append(np.maximum(0., np.abs(v[..., :1])-.24)*8.)
            if running:
                elbow_local = er.qrot(er.qinv(q[..., self.mapping[26], :]), elbow-shoulder)
                if self.cat == 'Waraxe' and side == 'R':
                    result.append(np.minimum(elbow_local[..., :1]+11., 0.)*1.1)
                result.extend([np.minimum(reach-25., 0.)*.86,
                               np.minimum(elbow_local[..., 1:2]+10., 0.)*1.1])
            if self.cat == 'Waraxe':
                result.extend([(reach-reach_ref[ids, None, None])*.9, np.maximum(0., .81-palm[..., 2:])*21.])
        return np.concatenate(result, axis=-1)


POLL = np.array([6., 31., 0.])
BUTT = np.array([0., -11., 0.])


def apply(cat, step, pos, rotations, hits, dt, geometry):
    running = step == 'run'
    raw = spine(pos, rotations)
    p, q = er.fk(er.S_PARENTS, pos, rotations)
    goal = []
    time = np.arange(len(pos))

    def band(a, b, pad):
        d = np.maximum(0., np.maximum(a-time, time-b))
        return .5+.5*np.cos(np.pi*np.minimum(1., d/pad))

    for mark, side, *_ in hits:
        bone = short.SHIELD if side == 'L' else u.WEAPON
        tip = p[:, bone]+er.qrot(q[:, bone], short.HEAD[cat])
        axis = er.qrot(q[:, bone], short.SHAFT)
        weight = np.exp(-.5*((time-mark/dt)/5.)**2)
        _, upper, fore, hand = u.ARMS[side]
        reach = u.norm(p[:, hand]-p[:, upper])
        if cat == 'Waraxe':
            reach = np.minimum(38.45, reach+1.6+1.5*weight)
            if step != 3:
                reach = np.maximum(24.5, reach)
        butt = p[:, bone]+er.qrot(q[:, bone], POLL if cat == 'Waraxe' else BUTT)
        active = np.zeros(len(time))
        if cat == 'Mace' and step == 3:
            if side == 'L':
                tip += band(22, 26, 7)[:, None]*[1., -8., 4.]
                active = band(67, 110, 10)
                weight = np.maximum(weight, active*.90)
                butt += band(70, 83, 9)[:, None]*er.qrot(q[:, 4], np.array([0., 2., 0.]))
                butt += band(98, 109, 8)[:, None]*[2., 4., 1.]
                tip += band(99, 108, 8)[:, None]*[2., 3., 0.]
                tip += band(74, 92, 9)[:, None]*[0., -3., -4.]
            else:
                active = band(0, 3, 8)
                butt += active[:, None]*er.qrot(q[:, 26], np.array([4., -2., 0.]))
        if cat == 'Mace' and running and side == 'L':
            active = band(36, 40, 6)
            butt += active[:, None]*er.qrot(q[:, 26], np.array([-4., 0., 0.]))
        if cat == 'Waraxe' and side == 'L' and step in (2, 'run'):
            # Keep the back of the axe head in front of the hip on recovery.
            active = band(94 if running else 111, 123, 8)
            butt += active[:, None]*[0., 3., 1.]
            if running:
                butt += band(95, 100, 8)[:, None]*[3., 7., 1.]
        goal.append((side, bone, tip, axis, weight, running, reach, butt, active))
    result = short.optimize(cat, pos, raw, goal, geometry, 'ground', False, ArmFit, short.JOINTS)
    if cat == 'Mace' and step == 2:
        # Keep the elbow clear of the ribcage on the exit into the paired idle.
        from universal_retarget_stb import swivel
        tail = np.clip((time-len(time)+17)/15, 0., 1.)
        swivel(pos, result, 'R', -7.*np.sin(np.pi/2*tail)**2)
    if cat == 'Waraxe' and step in (1, 'run'):
        # Clear the cutting edge during sprint -> 1 and the grip during
        # late 1 -> 2 blends. Move the entire arm to preserve the hinge.
        _, world = er.fk(er.S_PARENTS, pos, result)
        clav, upper, _, _ = u.ARMS['L' if running else 'R']
        if running:
            pitch = 12.*band(96, 101, 8)+5.*band(116, 122, 8)
            angles = pitch[:, None]*[1., 0., 0.]
        else:
            angles = band(67, 73, 9)[:, None]*[0., 5., 0.]
        delta = u.qexp(np.radians(angles))
        result[:, upper] = er.qmul(er.qinv(world[:, clav]), er.qmul(delta, world[:, upper]))
        continuous_twists(result)
    return u.stable_signs(u.unit(result))


def idle_pose(raw):
    """Match the active STB nine-second breathing cycle and balance both shoulders."""
    q = raw.copy()
    # Spread the hunch over the lumbar and thoracic vertebrae, leaving the
    # hips and feet as authored. Counter the neck extension at the same time.
    for joint, pitch in [(24, -2.), (25, 3.), (26, 9.), (35, -4.), (36, 3.)]:
        q[:, joint] = er.qmul(u.qexp(np.radians([pitch, 0., 0.])), raw[:, joint])
    for side in 'LR':
        clav, upper, fore, hand = u.ARMS[side]
        spread = u.qexp(np.radians([7., 15. if side=='L' else -10., 0.]))
        delta = er.qmul(er.qinv(q[:, clav]), er.qmul(spread, q[:, clav]))
        q[:, upper] = er.qmul(delta, q[:, upper])
        # Do not rotate the weapon by the full angle of abduction.
        fore_old = er.qmul(raw[:, clav], er.qmul(raw[:, upper], raw[:, fore]))
        inv = er.qmul(er.qinv(fore_old), er.qmul(er.qinv(spread), fore_old))
        q[:, hand] = er.qmul(u.qexp(.72*u.qlog(inv)), raw[:, hand])
    continuous_twists(q)
    # Close the cycle before smoothing across the compressed block seam.
    loop = u.stable_signs(u.unit(q[:-1]))
    for _ in range(3):
        loop = u.unit(.25*np.roll(loop, 1, axis=0)+.5*loop+.25*np.roll(loop, -1, axis=0))
    return np.concatenate([loop, loop[:1]])


def build_idle(destination):
    """Adapt only the STB player dual mace stance. Keep the shared idle intact."""
    import hkx2era
    import retarget_pairs as pairs
    from hkx_reader import Pack
    from universal_retarget_stb import check_shoulders
    source = u.MODS/'STB Anim/meshes/actors/character/animations/dw1hm1hmidle.hkx'
    pack = Pack(source.read_bytes())
    start, count = pack.array(pack.one('hkaSplineCompressedAnimation')+40, 24)
    if any(pack.array(start+i*24+8, 16)[1] for i in range(count)):
        raise ValueError('Idle now has annotations')
    hkx2era.hkx = er.sky_hkx
    anim = er.sky_hkx.anim(source)
    if not (anim['dur'] == 9. and anim['nfr'] == 271 and list(anim['bones']) == list(range(97))):
        raise ValueError('Unexpected skeleton or idle clock')
    skel = er.S_NAMES, er.S_PARENTS, er.S_REF.tolist()
    poses = [hkx2era.local_pose(skel, anim, i) for i in range(anim['nfr'])]
    pos = np.array([[p[:3] for p, q in pose] for pose in poses])
    rot = np.array([[q[:4] for p, q in pose] for pose in poses])
    pos[:, short.SHIELD], rot[:, short.SHIELD] = pairs.a.shield_transform('Mace', 'Mace')
    q = idle_pose(rot)
    pos[-1] = pos[0]
    check_shoulders(pos, q)
    pairs.b.write_hkx(destination, pos, q, anim['dur'], [])


if __name__ == '__main__':
    from pathlib import Path
    import sys
    build_idle(Path(sys.argv[1]))

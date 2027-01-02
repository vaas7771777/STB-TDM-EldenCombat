"""Fit dual-wield swings to short one-handed heads on the STB skeleton.

The incoming poses retain the source timing and Skyrim shoulder correction.
The DW graph supplies the left attachment. Use the same rigid grip for all
right-hand actions.
"""
import numpy as np
from universal_retarget_stb import ER as er, u, CHEST, CLAVICLES, PairSolver, body_envelope, continuous_twists

SHIELD = er.S_IDX['Shield']
JOINTS = [j for s in 'LR' for j in u.ARMS[s][1:]]
# Neutral closed grip shared by the previous STB one-handed axe and mace.
GRIP = u.unit(np.array([.5250963, .4552235, -.3558377, .6248399]))
# Striking face of the steel axe and centre of the flanged mace head (NIF).
HEAD = {'Waraxe': np.array([-12., 33., 0.]), 'Mace': np.array([.5, 42., 0.])}
SHAFT = np.array([0., 1., 0.])
EDGE = np.array([-1., 0., 0.])


def rigid_grip(cat, rotations):
    q = rotations.copy()
    # A scythe spins around its haft. A symmetric mace can ignore that roll.
    # Transfer the rotation to the hand to preserve the axe edge.
    old = q[:, u.WEAPON]
    swing = er.qmul(old, er.qinv(GRIP))
    if cat == 'Mace':
        a, b = er.qrot(GRIP, SHAFT), er.qrot(old, SHAFT)
        swing = u.unit(np.column_stack([np.cross(a, b), 1 + b @ a]))
    hand = u.ARMS['R'][-1]
    q[:, hand] = er.qmul(q[:, hand], swing)
    q[:, u.WEAPON] = GRIP
    return u.stable_signs(u.unit(q))


def basis(n, spacing):
    # A cubic B-spline prevents independent IK choices at adjacent samples.
    x = np.arange(n)[:, None] / spacing - np.arange(-1, int((n-1)/spacing)+3)
    x = np.abs(x)
    return (np.maximum(2-x, 0)**3 - 4*np.maximum(1-x, 0)**3)/6


def targets(cat, pos, rotations, hits, dt):
    p, q = er.fk(er.S_PARENTS, pos, rotations)
    out = []
    time = np.arange(len(pos))
    for mark, side, _, begin, end, *_ in hits:
        w = SHIELD if side == 'L' else u.WEAPON
        tip = p[:, w] + er.qrot(q[:, w], HEAD[cat])
        axis = er.qrot(q[:, w], SHAFT)
        # Find the central pass of the actual short head inside its own window.
        ts = np.linspace(begin/dt, end/dt, 101)
        sample = u.interpolate(tip, ts)
        cost = sample[:, 0]**2 + np.maximum(0, 55-sample[:, 1])**2
        cost += np.maximum(0, abs(sample[:, 2]-77)-26)**2 + (4*(ts-mark/dt))**2
        at = ts[cost.argmin()]
        center = u.interpolate(tip, np.array([at]))[0]
        # Drive the head through the front, reducing the sideways hook of
        # the long source. Keep a little lateral separation in paired jumps.
        direction = u.unit(np.gradient(tip, axis=0))
        forward = np.array([0., 1., 0.])
        weight = np.exp(-.5*((time-at)/3.3)**2)
        aim = u.unit(axis + .85*weight[:, None]*forward)
        goal = tip.copy()
        goal += weight[:, None]*np.array([-center[0]*.78, np.clip(105-center[1], 3, 18),
                                          np.clip(center[2], 62, 94)-center[2]])
        # Reduce the miss at the actual marker without shifting the event.
        offset = u.interpolate(tip, np.array([mark/dt]))[0, 0]
        goal[:, 0] -= np.exp(-.5*((time-mark/dt)/2.0)**2)*np.clip(.42*offset, -18, 18)
        out.append((w, goal, aim, direction, weight))
    return out


class ShortFit(PairSolver):
    def features(self, ids, delta):
        p, q = self.fk(ids, delta)
        result = []
        for bone, goal, aim, direction, weight in self.targets:
            j = self.mapping[bone]
            head = p[..., j, :] + er.qrot(q[..., j, :], HEAD[self.cat])
            axis = er.qrot(q[..., j, :], SHAFT)
            w = weight[ids, None, None]
            result.extend([(head-goal[ids, None])*(.018+w/.85/4),
                           (axis-aim[ids, None])*w*8])
            if self.cat == 'Waraxe':
                edge = er.qrot(q[..., j, :], EDGE)
                result.append((edge-direction[ids, None])*w*6)
        for side in 'LR':
            fore, hand = [self.mapping[b] for b in u.ARMS[side][2:]]
            result.append((p[..., hand, :]-self.initial[ids, None, hand])/8)
            result.append((p[..., fore, :]-self.initial[ids, None, fore])/6)
            # The hand's local +Z points toward the middle knuckle.
            # Free forearm roll, but avoid folding the wrist against the haft.
            h = u.ARMS[side][-1]
            local = er.qmul(self.raw[ids, None, h], u.qexp(delta[..., self.slot[h], :]))
            bend = 1 - 2*np.sum(local[..., :2]**2, axis=-1, keepdims=True)
            result.append(np.maximum(0, .68-bend)*self.bend_weight)
        return np.concatenate(result, axis=-1)

    def contacts(self, ids, delta):
        p, q = self.fk(ids, delta)
        shape = self.segments(ids, p, q)
        body = self.clearance(p, q, *shape)[:, 0]
        other = self.weapon_clearance(*shape)[:, 0]
        limbs = self.limb_clearance(*shape)[:, 0]
        return body, other, limbs

    def near(self, ids, delta, body, other):
        # Re-evaluate only active contacts for the finite differences.
        p, q = self.fk(ids, delta)
        start, end, radii = self.segments(ids, p, q)
        ts, segments, bones = body
        b = np.asarray(self.body_bones)[bones]
        qp = q[ts, :, b]
        center = p[ts, :, b] + er.qrot(qp, self.body_centers[bones, None])
        inv = er.qinv(er.qmul(qp, self.body_rest[bones, None]))
        size = self.body_radii[bones, None] + radii[segments, None, None]
        a = er.qrot(inv, start[ts, :, segments]-center)/size
        v = er.qrot(inv, end[ts, :, segments]-start[ts, :, segments])/size
        t = np.clip(-np.sum(a*v, -1)/np.maximum(np.sum(v*v, -1), 1e-10), 0, 1)
        gap = (u.norm(a + t[..., None]*v)-1)*np.min(size, axis=-1)
        ts, pairs = other
        left, right = self.weapon_pairs[pairs].T
        gap2 = u.segment_distance(start[ts, :, left], end[ts, :, left],
                                  start[ts, :, right], end[ts, :, right])
        return np.concatenate([gap, gap2-radii[left, None]-radii[right, None]])


def smooth_return(cat, phase, pos, rotations):
    """Detect abrupt hand reversals while returning from a standing cut."""
    if cat != 'Waraxe' or phase != 'ground':
        return False
    p, _ = er.fk(er.S_PARENTS, pos[-16:], rotations[-16:])
    hands = [u.ARMS[s][-1] for s in 'LR']
    return u.norm(np.diff(p[:, hands], 3, axis=0)).max() > 5


def fit(cat, pos, rotations, hits, dt, geometry, phase, verbose=False):
    raw = rigid_grip(cat, rotations)
    # Dampen isolated wrist and elbow excursions. Keep the jump boundary.
    for _ in range(2):
        r = raw[:, JOINTS]
        raw[1:-1, JOINTS] = u.unit(.22*r[:-2]+.56*r[1:-1]+.22*r[2:])
    # Keep the held airborne pose and short landing coincident. The steel
    # axe heel needs a small outward swing near the thigh in that pose.
    if cat == 'Waraxe' and phase in ('air', 'short'):
        distance = np.arange(n) if phase == 'short' else np.arange(n)[::-1]
        w = np.cos(np.pi/2*np.minimum(1, distance/10))**2
        upper = u.ARMS['R'][1]
        raw[:, upper] = er.qmul(raw[:, upper], u.qexp(w[:, None]*np.radians([-2., 0., 0.])))
    if cat == 'Waraxe' and phase == 'run':
        # The old clearance solve moved the torso back and forth while
        # turning out of the sprint. Smooth the spine before fitting both arms.
        joints = CHEST + CLAVICLES
        for start, stop in [(10, 32), (74, 100), (107, 122)]:
            for _ in range(6):
                r = raw[start:stop+1, joints]
                raw[start+1:stop, joints] = u.unit(.25*r[:-2]+.5*r[1:-1]+.25*r[2:])
    if smooth_return(cat, phase, pos, rotations):
        joints = CHEST + CLAVICLES + JOINTS
        for _ in range(5):
            r = raw[-16:, joints]
            raw[-15:-1, joints] = u.unit(.25*r[:-2]+.5*r[1:-1]+.25*r[2:])
    goal = targets(cat, pos, rotations, hits, dt)
    return optimize(cat, pos, raw, goal, geometry, phase, verbose, ShortFit, JOINTS)


def carry_targets(cat, step, pos, rotations, hits, dt):
    """Refine the short weapon follow-through on the already fitted pose."""
    p, q = er.fk(er.S_PARENTS, pos, rotations)
    time = np.arange(len(pos))
    def band(lo, hi, pad):
        dist = np.maximum(0., np.maximum(lo-time, time-hi))
        return .5+.5*np.cos(np.pi*np.minimum(1., dist/pad))
    targets = []
    for mark, side, _, begin, end, *_ in hits:
        if cat == 'Mace' and side == 'R':
            continue
        bone = SHIELD if side == 'L' else u.WEAPON
        head = p[:, bone]+er.qrot(q[:, bone], HEAD[cat])
        axis = er.qrot(q[:, bone], SHAFT)
        weight = np.exp(-.5*((time-(mark/dt-2))/3.2)**2)
        direction = u.unit(np.gradient(head, axis=0))
        aim = axis.copy()
        goal = head.copy()
        if cat == 'Mace':
            # -X is left when seen from behind. Tilt in actor space even
            # when the torso turns through a full revolution.
            if step == 2:
                lean = band(17, 40, 13)
                settle = band(64, 86, 11)
                aim += lean[:, None]*[-.23, -.46, -.09]
            else:
                settle = band(70, 97, 13)
                # Clear the back of the head during the inverted sweep.
                aim += band(23, 26, 7)[:, None]*[0., -.12, .04]
            aim += settle[:, None]*[-.22, -.35, -.15]
            aim = u.unit(aim)
            if step == 2:
                # The shaft passes close to vertical in the wind-up. Keep
                # enough depth to avoid pointing straight up as it turns.
                w = band(24, 34, 8)
                aim[:, 1] = (1-w)*aim[:, 1]+w*np.minimum(aim[:, 1], -.51)
                aim = u.unit(aim)
            goal += (aim-axis)*HEAD[cat][1]
        else:
            # Let the steel heads keep moving past the diagonal cut. Extend
            # toward contact only during the sweep, then fold the elbows.
            contact = mark/dt
            centre = np.exp(-.5*((time-contact+.6)/3.3)**2)
            offset = np.array([-.78, 0., 0.])*u.interpolate(head, np.array([contact]))[0]
            offset += [0., 13., 12.]
            goal += centre[:, None]*offset
            direction = u.unit(np.gradient(goal, axis=0))
            weight = np.maximum(weight, centre)
            if side == 'L':
                goal += band(78, 80, 18)[:, None]*[1., -8., -16.]
                goal += band(96, 98, 16)[:, None]*[-10., 4., -9.]
            else:
                goal += band(76, 80, 17)[:, None]*[17., 4., -14.]
                goal += band(95, 98, 16)[:, None]*[5., 8., -7.]
        targets.append((side, bone, goal, aim, direction, weight))
    return targets


class CarryFit(ShortFit):
    def features(self, ids, delta):
        p, q = self.fk(ids, delta)
        result = []
        for side, bone, goal, aim, direction, weight in self.targets:
            j = self.mapping[bone]
            head = p[..., j, :]+er.qrot(q[..., j, :], HEAD[self.cat])
            axis = er.qrot(q[..., j, :], SHAFT)
            upper, fore, hand = [self.mapping[b] for b in u.ARMS[side][1:]]
            wrist = p[..., hand, :]
            elbow = p[..., fore, :]
            local_hand = u.ARMS[side][-1]
            local = er.qmul(self.raw[ids, None, local_hand], u.qexp(delta[..., self.slot[local_hand], :]))
            bend = 1-2*np.sum(local[..., :2]**2, axis=-1, keepdims=True)
            w = weight[ids, None, None]
            if self.cat == 'Mace':
                result.extend([(axis-aim[ids, None])*15, (head-goal[ids, None])*.13,
                               (wrist-self.initial[ids, None, hand])/3.,
                               (elbow-self.initial[ids, None, fore])/3.,
                               np.maximum(0, .74-bend)*14.])
            else:
                reach = u.norm(wrist-p[..., upper, :])[..., None]
                cosine = np.sum(axis*u.unit(wrist-elbow), axis=-1, keepdims=True)
                edge = er.qrot(q[..., j, :], EDGE)
                result.extend([(head-goal[ids, None])*(.15+.26*w),
                               (edge-direction[ids, None])*w*8.5,
                               (wrist-self.initial[ids, None, hand])/6.,
                               (elbow-self.initial[ids, None, fore])/7.,
                               np.maximum(0, reach-35.3-w*1.35)*1.9,
                               np.maximum(0, .85-bend)*20.,
                               np.maximum(0., cosine-.73)*11.])
        return np.concatenate(result, axis=-1)


def refine_combo(cat, step, pos, rotations, hits, dt, geometry):
    if (cat, step) not in (('Mace', 2), ('Mace', 3), ('Waraxe', 3)):
        return rotations
    goal = carry_targets(cat, step, pos, rotations, hits, dt)
    joints = JOINTS[:3] if cat == 'Mace' else JOINTS
    q = optimize(cat, pos, rotations, goal, geometry, 'ground', False, CarryFit, joints)
    if cat == 'Mace' and step == 2:
        # Keep the right weapon still relative to its original path. Move
        # only the elbow clear of the axillary fold on the final keys.
        from universal_retarget_stb import swivel
        tail = np.maximum(0., np.arange(len(pos))-(len(pos)-13))/8
        swivel(pos, q, 'R', -3.*np.sin(np.pi*.5*np.minimum(1., tail))**2)
        q = u.stable_signs(u.unit(q))
    return q


def optimize(cat, pos, raw, goal, geometry, phase, verbose, solver_class, joints):
    n = len(pos)
    # A single-hand attack must not solve against a phantom second weapon.
    grip = (geometry if isinstance(geometry, u.Grip) else
            u.Grip((-20, 20), geometry, None, geometry, weapon_limb_checks=True))
    names = [er.S_NAMES[j] for j in joints]
    def make(t):
        p = u.interpolate(pos, t)
        q = u.interpolate(raw, t, True)
        s = solver_class(p, q, q, grip, np.zeros(len(t)), np.zeros((len(t), 3)),
                     body_envelope(), joint_names=names, clavicle_prior=0.)
        s.cat = cat
        return s
    solver = make(np.arange(n))
    solver.targets = goal
    solver.initial = er.fk(er.S_PARENTS, pos, raw)[0][:, solver.order]
    dim = 3*len(joints)
    bump = np.vstack([np.zeros(dim), np.eye(dim)*.0001]).reshape(-1, len(joints), 3)
    ids = np.arange(n)
    B = basis(n, 4)
    if phase == 'air':
        B *= np.minimum(1., (n-1-ids)/8)[:, None]**2
    if phase == 'short':
        B *= np.minimum(1., ids/8)[:, None]**2
    size = B.shape[1]*dim
    control = np.zeros((B.shape[1], dim))
    # Penalize angular velocity and acceleration of the corrections.
    regular = B.T@B*1.5 + 13*np.diff(B, axis=0).T@np.diff(B, axis=0)
    regular += 130*np.diff(B, 2, axis=0).T@np.diff(B, 2, axis=0)
    prior = np.kron(regular, np.eye(dim)) + .2*np.eye(size)
    landing = cat == 'Waraxe' and phase == 'full'
    ground_fit = phase == 'anatomy'
    iterations = 35 if ground_fit else (27 if landing or phase == 'run' else 17)
    for it in range(iterations):
        solver.bend_weight = min(10., max(0., (it-10)*1.25)) if landing else 10.
        subdiv = 1 if it < 3 else 2 if it < 6 else 4 if it < 10 else 8
        if ground_fit:
            subdiv = 1 if it < 13 else 2 if it < 26 else 4
        delta = (B@control).reshape(n, -1, 3)
        f = solver.features(ids, delta[:, None]+bump)
        J = ((f[:, 1:]-f[:, :1])*10000).transpose(0, 2, 1)
        rhs = -B.T @ np.einsum('nkd,nk->nd', J, f[:, 0])
        blocks = J.transpose(0, 2, 1)@J
        A = (B.T @ (blocks.reshape(n,-1)[:,:,None]*B[:,None,:]).reshape(n,-1))
        A = A.reshape(len(control),dim,dim,-1).transpose(0,1,3,2).reshape(size,size)
        A += prior
        rhs = rhs.ravel() - prior@control.ravel()
        if it == 0 or subdiv != last:
            tt = np.arange((n-1)*subdiv+1)/subdiv
            dense = make(tt) if subdiv > 1 else solver
            weights = u.interpolate(B, tt)
            last = subdiv
        d = (weights@control).reshape(len(tt), 1, -1, 3)
        if subdiv > 1:
            # Interpolate the solved keys as Havok does. Interpolating a
            # rotation and its correction separately misses fast crossings.
            solved = solver.rotations(delta)[:, joints]
            actual = u.interpolate(solved, tt, True)
            d = u.qlog(er.qmul(er.qinv(dense.raw[:, joints]), actual))[:, None]
        body, other, limbs = dense.contacts(np.arange(len(tt)), d)
        low = np.array([body.min(), other.min(), limbs.min()])
        if verbose:
            print(it, low.round(3), np.max(abs(control)).round(2),flush=True)
        margin = .32
        if ground_fit:
            margin = .75
        bd = np.nonzero(body < margin)
        ot = np.nonzero(other < margin)
        which = np.concatenate([bd[0], ot[0]])
        if len(which):
            used, back = np.unique(which, return_inverse=True)
            count = len(bd[0])
            sample = dense.near(used, d[used]+bump, (back[:count], *bd[1:]), (back[count:], ot[1]))
            C = (sample[:, 1:]-sample[:, :1])*10000
            C = (weights[which, :, None]*C[:, None, :]).reshape(len(which), -1)
            scale = (1.5 if it < 4 else 6. if it < 8 else 45.)/subdiv
            if ground_fit:
                scale = (3. if it < 5 else 18. if it < 16 else 65.)/subdiv
            A += scale*(C.T@C)
            rhs += scale*C.T@(margin-sample[:, 0])
        step = np.linalg.solve(A + np.eye(size)*(.8 if it<6 else 2.), rhs).reshape(control.shape)
        if ground_fit:
            # A deeply embedded blade should not freeze the rest of the
            # sequence. Restrict each spline control's update separately.
            limit = .16 if it < 10 else .09 if it < 24 else .05
            control += step*np.minimum(.55 if it < 10 else .32,
                                       limit/np.maximum(np.max(abs(step), axis=1, keepdims=True), 1.e-9))
        else:
            control += step*min(.65 if it < 7 else .4, .115/max(abs(step).max(), 1.e-9))
    q = solver.rotations((B@control).reshape(n, -1, 3))
    continuous_twists(q)
    return u.stable_signs(u.unit(q))

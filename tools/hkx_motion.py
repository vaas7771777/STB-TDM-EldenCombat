"""Pose and contact measurements in Skyrim units and seconds. No game process required."""
from bisect import bisect_right
from math import acos, ceil, cos, degrees, dist, hypot, radians, sin, sqrt
from hashlib import sha256

# Standing surrogate, feet on the floor. Report a range of offsets, never assume
# the damage callback occurs when the tip first crosses a single fixed distance.
RAYS = [(d, sin(radians(d)), cos(radians(d))) for d in (0, -15, 15, -30, 30)]
RADII = (17, 22, 27)  # combined target and edge radii (sensitivity, not Precision settings)
MIN_DEPTH, MAX_DEPTH = 55, 205
BONES = ("NPC L Foot [Lft ]", "NPC R Foot [Rft ]", "NPC L Toe0 [LToe]", "NPC R Toe0 [RToe]",
         "Shield", "Weapon", "NPC Neck [Neck]", "NPC Head [Head]")


def mul(a, b):
    x, y, z, w = a
    i, j, k, r = b
    return (w*i+x*r+y*k-z*j, w*j+y*r+z*i-x*k, w*k+z*r+x*j-y*i, w*r-x*i-y*j-z*k)


def apply(frame, p):
    (a, b, c), (x, y, z, w), (sx, sy, sz) = frame
    u, v, t = p[0]*sx, p[1]*sy, p[2]*sz
    i, j, k = 2*(y*t-z*v), 2*(z*u-x*t), 2*(x*v-y*u)
    return (a+u+w*i+y*k-z*j, b+v+w*j+z*i-x*k, c+t+w*k+x*j-y*i)


def norm(q):
    length = hypot(*q)
    if not .001 < length < 1000:
        raise ValueError("invalid quaternion")
    return tuple(v/length for v in q)


def angle(a, b):
    dot = abs(a[0]*b[0]+a[1]*b[1]+a[2]*b[2]+a[3]*b[3])
    return degrees(2*acos(min(1., dot)))


def lerp(a, b, f):
    return (a[0]+f*(b[0]-a[0]), a[1]+f*(b[1]-a[1]), a[2]+f*(b[2]-a[2]))


def interpolate(values, index):
    lo = min(len(values)-1, max(0, int(index)))
    return lerp(values[lo], values[min(lo+1, len(values)-1)], max(0, index-lo))


def skeleton_indices(cal):
    parents, names = cal["parents"], cal["names"]
    needed = set()
    for name in BONES:
        i = names.index(name)
        while i >= 0:
            needed.add(i)
            i = parents[i]
    return sorted(needed)


def trajectory(clip):
    motion = []
    for t, tag in clip.events:
        if tag.startswith("animmotion "):
            x, y, z = map(float, tag.split()[1:])
        elif tag.startswith("STB_JumpMotion:"):
            x, y = map(float, tag.split(":")[1].split())
            z = 0.
        elif tag.startswith("animrotation "):
            raise ValueError("rotating AMR is outside the STB profile")
        else:
            continue
        motion.append((t, (x, y, z)))
    if not motion:
        return [(0., 0., 0.)]*clip.frames, []
    times = [t for t, p in motion]
    out = []
    for i in range(clip.frames):
        t = i*clip.dt
        j = bisect_right(times, t)
        if j == 0 or j == len(times):
            out.append(motion[0 if j == 0 else -1][1])
        else:
            out.append(lerp(motion[j-1][1], motion[j][1], (t-times[j-1])/(times[j]-times[j-1])))
    return out, times


def pose(clip, cal, motion, attachment):
    indices = skeleton_indices(cal)
    parents, names = cal["parents"], cal["names"]
    shield = names.index("Shield")
    world = {names[i]: [] for i in indices}
    previous, older = {}, {}
    snap = (0., None, 0., 0.)
    sharpest = (0., None, 0.)
    for f in range(clip.frames):
        row = {}
        local = {}
        for i in indices:
            v = attachment if i == shield and attachment else clip.local(f, i)
            q = local[i] = norm(v[4:8])
            scale = v[8:11]
            if parents[i] < 0:
                x, y, z = motion[f]
                transform = ((x+v[0], y+v[1], z+v[2]), q, scale)
            else:
                parent = row[parents[i]]
                transform = (apply(parent, v), mul(parent[1], q),
                             (parent[2][0]*scale[0], parent[2][1]*scale[1], parent[2][2]*scale[2]))
            row[i] = transform
            world[names[i]].append(transform)
            if previous:
                step = angle(previous[i], q)
                if step > sharpest[0]:
                    sharpest = (step, names[i], f*clip.dt)
                if older and step >= 12:
                    # A one-sample discontinuity goes out and back, a fast turn does not.
                    a = angle(older[i], previous[i])
                    residual = angle(older[i], q)
                    change = min(step, a)
                    if change > snap[0] and residual < .40*change:
                        snap = (change, names[i], (f-1)*clip.dt, residual)
        older, previous = previous, local
    return world, sharpest, snap


def foot_drift(clip, world, cutoff):
    """Both the foot and toe must stay near their low points and drift together."""
    best = None
    if not 0 < clip.dt < .06:
        return None
    span = ceil(.14 / clip.dt)
    end = min(clip.frames, int((cutoff+.00001)/clip.dt)+1)
    for side in "LR":
        foot = [f[0] for f in world[f"NPC {side} Foot [{side}ft ]"]]
        toe = [f[0] for f in world[f"NPC {side} Toe0 [{side}Toe]"]]
        low = min(p[2] for p in foot)
        floor = min(p[2] for p in toe)
        for i in range(end-span):
            j = i+span
            if foot[i][2] > low+4 or toe[i][2] > floor+4:
                continue
            if any(foot[k][2] > low+4 or toe[k][2] > floor+4 for k in range(i, j+1)):
                continue
            if any(max(z)-min(z) > 2.5 for z in ([p[2] for p in track[i:j+1]] for track in (foot, toe))):
                continue
            dx, dy = foot[j][0]-foot[i][0], foot[j][1]-foot[i][1]
            tx, ty = toe[j][0]-toe[i][0], toe[j][1]-toe[i][1]
            drift = min(hypot(dx, dy), hypot(tx, ty))
            if dx*tx+dy*ty < .94*hypot(dx, dy)*hypot(tx, ty):
                continue
            if best is None or drift > best["units"]:
                best = dict(side=side, start=i*clip.dt, end=j*clip.dt, units=drift,
                            dx=dx, dy=dy, height=low, toe_height=floor)
    return best


def blade_samples(sections):
    points = []
    for a, b in zip(sections, sections[1:]):
        n = max(1, ceil(dist(a, b)/5))
        points.extend(lerp(a, b, i/n) for i in range(n))
    points.append(sections[-1])
    return points


def frame_at(clip, cal, motion, bone, attachment, t):
    """Interpolate rotations on the shortest arc before composing child transforms.
    In particular, the tip does not cut across the chord of a fast weapon turn.
    """
    u = min(clip.frames-1, max(0., t/clip.dt))
    i, j = int(u), min(int(u)+1, clip.frames-1)
    frac = u-i
    chain = []
    while bone >= 0:
        chain.append(bone)
        bone = cal["parents"][bone]
    result = interpolate(motion, u), (0., 0., 0., 1.), (1., 1., 1.)
    for k in reversed(chain):
        if attachment and cal["names"][k] == "Shield":
            a = b = attachment
        else:
            a, b = clip.local(i, k), clip.local(j, k)
        qa, qb = a[4:8], b[4:8]
        factor = -frac if sum(x*y for x, y in zip(qa, qb)) < 0 else frac
        q = norm(tuple(x*(1-frac)+y*factor for x, y in zip(qa, qb)))
        scale = lerp(a[8:11], b[8:11], frac)
        result = (apply(result, lerp(a, b, frac)), mul(result[1], q),
                  tuple(x*y for x, y in zip(result[2], scale)))
    return result


def rebound_context(world, bounce, dt):
    if bounce[0] < 20:
        return None
    bone = bounce[1]
    side = "R" if " R " in bone or bone == "Weapon" else "L"
    if any(part in bone for part in ("Calf", "Thigh", "Foot", "Toe")):
        tip = f"NPC {side} Foot [{side}ft ]"
    elif " R " in bone or " L " in bone or bone in ("Weapon", "Shield"):
        tip = f"NPC {side} Hand [{side}Hnd]"
    else:
        tip = "NPC Head [Head]"
    i = round(bounce[2]/dt)
    a, b, c = world[tip][i-1:i+2]
    return dict(bone=tip, midpoint_deviation=dist(lerp(a[0], c[0], .5), b[0]),
                path=dist(a[0], b[0])+dist(b[0], c[0]), net=dist(a[0], c[0]),
                world_turn=[angle(a[1], b[1]), angle(b[1], c[1]), angle(a[1], c[1])])


def landing_seam(air, short, cal, right, earliest):
    """Compare the designed air end pose with Short frame zero in actor space.
    Also sample the earliest recovery switch. The graph can blend at other times.
    """
    names = cal["names"]
    def joint(i):
        a = air.local(air.frames-1, i)
        b = short.local(0, i)
        return angle(norm(a[4:8]), norm(b[4:8])), dist(a[:3], b[:3]), names[i]

    joints = [joint(i) for i in range(min(air.tracks, short.tracks))]
    degrees, _, bone = max(joints)
    translation, translated = max((d, n) for _, d, n in joints)
    still = [(0., 0., 0.)]*max(air.frames, short.frames)
    probes = {"left": "NPC L Hand [LHnd]", "right": "NPC R Hand [RHnd]", "head": "NPC Head [Head]"}
    if right in cal["model"]:
        probes["tip"] = "Weapon"
    end, early = {}, {}
    for label, name in probes.items():
        index = names.index(name)
        local = cal["model"][right][-1] if label == "tip" else (0., 0., 0.)
        start = apply(frame_at(short, cal, still, index, None, 0.), local)
        for sample, t in ((end, air.duration), (early, earliest)):
            sample[label] = dist(start, apply(frame_at(air, cal, still, index, None, t), local))
    return dict(angle=degrees, bone=bone, translation=translation, translated=translated,
                end=end, early=early, earliest=earliest, tracks=[air.tracks, short.tracks])


def contact_times(window, limits, rate):
    lo, hi = limits
    return sorted(set(window).union(i/rate for i in range(ceil(lo*rate), int(hi*rate)+1)))


def contact(frames, sections, base, window):
    """Stationary targets along rays from the root at the marker, in world space.
    Return the forward reach within the Precision window and in the adjacent swing.
    Limit each search to the same hand, away from the adjacent impact windows.
    """
    begin, mark, end = window
    points_local = blade_samples(sections) if sections else [(0., 0., 0.)]
    tips = [apply(tr, points_local[-1]) for t, tr in frames]
    records = []
    closest = float("inf"), None
    tall = float("inf")
    for i, (t, tr) in enumerate(frames):
        edge = [apply(tr, p) for p in points_local]
        points = [(x-base[0], y-base[1], max(0., 34-z, z-112)**2) for x, y, z in edge]
        if begin <= t <= end:
            for x, y, z in edge:
                flat = (x-base[0])**2 + max(0., MIN_DEPTH-y+base[1], y-base[1]-MAX_DEPTH)**2
                gap2 = flat + max(0., 34-z, z-112)**2
                if gap2 < closest[0]:
                    closest = gap2, t
                tall = min(tall, flat + max(0., 34-z, z-140)**2)
        a, b = max(0, i-1), min(len(tips)-1, i+1)
        speed = dist(tips[a], tips[b])/max(1e-8, frames[b][0]-frames[a][0])
        # Minkowski sum of a sampled edge with a vertical capsule.
        depth, widest = [0.]*3, 0.
        angles = []
        for yaw, s, c in RAYS:
            far = 0.
            for x, y, dz2 in points:
                d = x*s + y*c
                if d < MIN_DEPTH-RADII[-1]:
                    continue
                perp2 = (x*c-y*s)**2 + dz2
                if yaw == 0:
                    for k, radius in enumerate(RADII):
                        if perp2 <= radius**2:
                            span = sqrt(radius**2-perp2)
                            if d-span <= MAX_DEPTH and d+span >= MIN_DEPTH:
                                depth[k] = max(depth[k], min(MAX_DEPTH, d+span))
                if perp2 <= RADII[1]**2:
                    span = sqrt(RADII[1]**2-perp2)
                    if d-span <= MAX_DEPTH and d+span >= MIN_DEPTH:
                        far = max(far, min(MAX_DEPTH, d+span))
            if far:
                angles.append(yaw)
                widest = max(widest, far)
        records.append((t, speed, depth, widest, angles, tuple(v-w for v, w in zip(tips[i], base))))
    inside = [v for v in records if begin-1e-6 <= v[0] <= end+1e-6]
    active = max(v[1] for v in inside)
    peak = max(records, key=lambda v: v[1])
    # Ignore an idle blade near the target and distant endpoints after the active swing.
    moving = [v for v in records if v[1] >= max(90., active*.25)]
    near = min((v for v in moving if v[2][1]), key=lambda v: abs(v[0]-mark), default=None)
    reaches = [max(v[2][k] for v in inside) for k in range(3)]
    def gap(t):
        return max(begin-t, t-end, 0.)
    outside = [v for v in moving if gap(v[0]) > 1e-5 and v[2][1] > 0]
    other = max(outside, key=lambda v: v[2][1], default=None)
    angles = sorted({a for v in inside for a in v[4]})
    nearest = min((gap(v[0]) for v in outside), default=None)
    # Stronger evidence requires no forward intersection even with the larger radius,
    # and a moving intersection just outside with the smaller one.
    if not reaches[2] and other and other[2][0] and nearest >= .025:
        flag = "before_open" if other[0] < begin else "after_close"
    elif not angles:
        flag = "no_sector"
    elif 0 not in angles:
        flag = "side_only"
    elif not reaches[0]:
        flag = "edge"
    else:
        flag = "front"
    at = next(v for v in records if v[0] == mark)
    return dict(result=flag, front=reaches[1], radii=reaches, angles=angles, tip=at[5],
                closest_time=closest[1], clearance=sqrt(closest[0])-RADII[1], tall_clearance=sqrt(tall)-RADII[1],
                sector=max(v[3] for v in inside), nearest_ms=(near[0]-mark)*1000 if near else None,
                outside_reach=other[2][1] if other else 0., outside_time=other[0] if other else None,
                gap_ms=nearest*1000 if nearest is not None else None, peak_speed=peak[1],
                peak_time=peak[0], window_speed=active, at_marker=at[2][1])


def motion_signature(clip, indices):
    """Byte-equal body tracks, duration and relevant events, independent of graph slot."""
    sig = sha256()
    stride = 48*clip.tracks
    for i in range(0, len(clip.pose), stride):
        for j in indices:
            sig.update(clip.pose[i+j*48:i+(j+1)*48])
    sig.update(str(clip.duration).encode())
    for t, tag in clip.events:
        if tag.startswith(("Collision_", "HitFrame", "animmotion ", "STB_JumpMotion:", "STB_EC_MoveCancel")):
            sig.update(repr((t, tag)).encode())
    return sig.hexdigest()

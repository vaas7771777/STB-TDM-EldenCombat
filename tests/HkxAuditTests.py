"""Regression tests for the offline auditor. Never load a game process or write HKX."""
import math
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"tools"))

from hkx_audit import classify, jump_check, timeline, validate_transforms
from hkx_motion import angle, apply, contact, contact_times, foot_drift, frame_at, landing_seam, mul, norm, trajectory
from hkx_profiles import ANIM, equipment, OAR
from hkx_reader import Clip, Pack
from hkx_report import compact


IDENTITY = (0., 0., 0., 1.)
ORIGIN = (0., 0., 0.)
SCALE = (1., 1., 1.)


def local(p=ORIGIN, q=IDENTITY):
    return (*p, 0., *q, *SCALE, 0.)


def sample(events):
    clip = SimpleNamespace(unsorted=False, duration=1., events=sorted(events))
    clip.times = lambda *tags: Clip.times(clip, *tags)
    return clip


def swing():
    return [(0., "STB_EC_RootMotion"), (.05, "weaponSwing"), (.09, "preHitFrame"),
            (.1, "Collision_AttackStart"), (.2, "Collision_Add.Node(WEAPON)"),
            (.3, "HitFrame"), (.4, "Collision_Remove.Node(WEAPON)"), (.4, "Collision_AttackEnd"),
            (.5, "AttackWinStart"), (.8, "AttackWinEnd")]


class PairedKatanaTests(unittest.TestCase):
    def test_finisher_wrist_recovery(self):
        clip = Clip((ROOT/"mods/Elden Combat"/OAR/"Kw Katana Paired4"/"DW1HM1HM_PowerAttack.hkx").read_bytes())
        end, = clip.times("Collision_AttackEnd")
        self.assertEqual(round(end/clip.dt), 56)
        # Both wrists settle five samples after contact. Measure the path,
        # since a shaking hand can still finish close to its starting pose.
        parents = {0: -1, 4: 0, 24: 4, 25: 24, 26: 25, 27: 26, 28: 27,
                   29: 28, 38: 29, 30: 26, 31: 30, 32: 31, 39: 32}
        for hand in (38, 39):
            poses = [frame_at(clip, {"parents": parents}, [ORIGIN]*clip.frames, hand, None, i*clip.dt)
                     for i in range(61, clip.frames)]
            travel = [math.dist(a[0], b[0]) for a, b in zip(poses, poses[1:])]
            turn = [angle(a[1], b[1]) for a, b in zip(poses, poses[1:])]
            self.assertLess(sum(turn[:10]), 14, hand)
            self.assertLess(sum(travel[:10]) - math.dist(poses[0][0], poses[10][0]), 1, hand)
            self.assertLess(max(travel), 2.5, hand)

    def test_head_step_in_model_space(self):
        # STB skeleton: root, COM, spine 0/1/2, neck, head. The pelvis is
        # a sibling of spine 0. Check the shipped clips without ER assets.
        for i, limit in enumerate((9, 10, 12, 24), 1):
            path = ROOT/"mods/Elden Combat"/OAR/f"Kw Katana Paired{i}"/"DW1HM1HM_PowerAttack.hkx"
            clip = Clip(path.read_bytes())
            self.assertAlmostEqual(clip.dt, 7/300)
            self.assertEqual(len(clip.times("HitFrame")), 1)
            self.assertEqual(len(clip.times("HitFrame.Left")), 1)
            poses = []
            for frame in range(clip.frames):
                q = IDENTITY
                for bone in (0, 4, 24, 25, 26, 35, 36):
                    q = mul(q, clip.local(frame, bone)[4:8])
                poses.append(norm(q))
            self.assertLess(max(map(angle, poses, poses[1:])), limit, path)


class ShortWeaponTests(unittest.TestCase):
    def test_fitted_mace_spine(self):
        root = ROOT/"mods/Elden Combat"/OAR
        spine = {"parents": {0: -1, 4: 0, 24: 4, 25: 24, 26: 25}}
        for step in (1, 2, 3):
            c = Clip((root/f"Mace Paired{step}"/"DW1HM1HM_PowerAttack.hkx").read_bytes())
            still = [ORIGIN]*c.frames
            for j in range(c.frames):
                chest = frame_at(c, spine, still, 26, None, j*c.dt)
                elevation = apply(chest, (0., 1., 0.))[2]-chest[0][2]
                self.assertLess(elevation, math.sin(math.radians(14)), (step, j))

    def test_original_paired_sequences(self):
        # Original EC clips use animated grips. Check their hand order and
        # actual contact times, including both left hits in the axe finisher.
        root = ROOT/"mods/Elden Combat"/OAR
        def check(path, order, times):
            c = Clip(path.read_bytes())
            errors, warnings, hits = timeline(c, classify(path))
            self.assertFalse(errors or warnings, path)
            self.assertEqual("".join(hit[1] for hit in hits), order)
            self.assertEqual([round(hit[0], 4) for hit in hits], times)
            self.assertGreater(c.times("AttackWinStart")[0], hits[-1][4])

        for i, (hands, times) in enumerate((
            ("LR", [.5756, .9800]), ("RL", [.5756, 1.0111]),
            ("RL", [.6533, .6983]), ("LLR", [.5444, 1.2289, 1.2739]),
        ), 1):
            check(root/f"Waraxe Paired{i}"/"DW1HM1HM_PowerAttack.hkx", hands, times)
        for cat, times in (("Waraxe", [.5309, .8519]), ("Mace", [.5972, .9583])):
            check(root/f"{cat} Paired1"/"1HMLeftHand_AttackForwardSprint.hkx", "LR", times)

    def test_paired_mace_idle_loop(self):
        path = ROOT/"mods/Elden Combat"/OAR/"Mace Paired Idle"/"dw1hm1hmidle.hkx"
        c = Clip(path.read_bytes())
        self.assertEqual((c.duration, c.frames, c.events), (9., 271, []))
        stride = c.tracks*48
        self.assertEqual(c.pose[:stride], c.pose[-stride:])

    def test_paired_mace_tilt(self):
        parents = {0: -1, 4: 0, 24: 4, 25: 24, 26: 25, 27: 26, 28: 27, 29: 28, 38: 29,
                   30: 26, 31: 30, 32: 31, 39: 32, 42: 38, 43: 39}
        # Vanilla DW_ShieldAdjustment supplies the left-hand transform at runtime.
        shield = local((0., -2.43454, 7.15921), (.405542, -.405542, -.578951, -.579558))
        cal = dict(parents=parents, names={k: "Shield" if k == 42 else "" for k in parents})
        root = ROOT/"mods/Elden Combat"/OAR
        def combo(folder):
            return Clip((root/folder/"DW1HM1HM_PowerAttack.hkx").read_bytes())

        def weapon(c, bone, t):
            return frame_at(c, cal, [ORIGIN]*c.frames, bone, shield, t)

        for step, start, end, lateral, elevation in ((2, 20, 34, 20, 65), (2, 65, 86, 23, 45),
                                                      (3, 75, 97, 32, 55)):
            c = combo(f"Mace Paired{step}")
            poses = [weapon(c, 42, j*c.dt) for j in range(start, end+1)]
            self.assertLess(sum(apply(p, (.5, 42., 0.))[0] for p in poses)/len(poses), lateral)
            self.assertLess(max(apply(p, (0., 1., 0.))[2]-p[0][2] for p in poses),
                            math.sin(math.radians(elevation)))

    def test_paired_grip_and_sweep(self):
        parents = {0: -1, 4: 0, 24: 4, 25: 24, 26: 25, 27: 26, 28: 27, 29: 28, 38: 29,
                   30: 26, 31: 30, 32: 31, 39: 32, 42: 38, 43: 39}
        root = ROOT/"mods/Elden Combat"/OAR
        for cat, head in (("Mace", (.5, 42., 0.)), ("Waraxe", (-12., 33., 0.))):
            steps = 4 if cat == "Waraxe" else 3
            paths = [root/f"{cat} Paired{i}"/"DW1HM1HM_PowerAttack.hkx" for i in range(1, steps+1)]
            paths.append(root/f"{cat} Paired1"/"1HMLeftHand_AttackForwardSprint.hkx")
            jump = root/f"{cat} Pair Jump"/"TSW"
            paths.extend(jump/f"{name}.hkx" for name in
                         ("JumpAttackLight", "STB_JumpAttackLandLight", "STB_JumpAttackLandLightShort"))
            for path in paths:
                clip = Clip(path.read_bytes())
                still = [ORIGIN]*clip.frames
                cal = dict(parents=parents, names={k: "Shield" if k == 42 else "" for k in parents})
                shield = local((0., -2.43454, 7.15921), (.405542, -.405542, -.578951, -.579558))
                def pose(bone, t):
                    return frame_at(clip, cal, still, bone, shield, t)
                fitted = cat == "Mace" and "Sprint" not in path.name
                if fitted:
                    for bone in (42, 43):
                        grip = clip.local(0, bone)[:8]
                        self.assertTrue(all(clip.local(i, bone)[:8] == grip for i in range(clip.frames)), path)
                errors, warnings, hits = timeline(clip, classify(path))
                self.assertFalse(errors or warnings, path)
                expected = 3 if path.parent.name == "Waraxe Paired4" else 2
                self.assertEqual(len(hits), 0 if classify(path) == "short" else expected)
                for _, side, _, start, end, *_ in hits:
                    weapon = 42 if side == "L" else 43
                    sweep = (apply(pose(weapon, start + (end-start)*i/60), head) for i in range(61))
                    self.assertTrue(any(abs(x) <= 19 and y >= 70 and 34 <= z <= 112
                                        for x, y, z in sweep), (path, side))
                # Check changes in wrist acceleration after the strike, well
                # outside the cutting arc. Include the short landing itself.
                recovery = round(max((h[4] for h in hits), default=0)/clip.dt) + 6
                for hand in (38, 39):
                    points = [pose(hand, i*clip.dt)[0] for i in range(recovery, clip.frames)]
                    for _ in range(3):
                        points = [tuple(y-x for x, y in zip(a, b)) for a, b in zip(points, points[1:])]
                    self.assertLess(max(map(math.dist, points, [ORIGIN]*len(points))), 4.5, (path, hand))


class GroundAnatomyTests(unittest.TestCase):
    root = ROOT/"mods/Elden Combat"/OAR
    parents = {0: -1, 4: 0, 5: 4, 24: 4, 25: 24, 26: 25, 27: 26, 28: 27,
               29: 28, 38: 29, 30: 26, 31: 30, 32: 31, 39: 32, 35: 26, 36: 35}

    def poses(self, path, bones):
        clip = Clip(path.read_bytes())
        still = [ORIGIN]*clip.frames
        for i in range(clip.frames):
            yield [frame_at(clip, {"parents": self.parents}, still, bone, None, i*clip.dt)[0]
                   for bone in bones]

    def test_waraxe_heavy_recovery(self):
        def between(v, w):
            dot = sum(a*b for a, b in zip(v, w))/(math.hypot(*v)*math.hypot(*w))
            return math.degrees(math.acos(max(-1., min(1., dot))))

        def direction(a, b):
            return [y-x for x, y in zip(a, b)]

        for suffix in ("", " Heavy1 Charge", " Heavy2", " Heavy2 Charge"):
            path = self.root/("Waraxe"+suffix)/"1HM_AttackPower.hkx"
            for low, mid, chest, neck in self.poses(path, [24, 25, 26, 35]):
                self.assertLess(between(direction(low, mid), direction(chest, neck)), 37., path)
                self.assertLess(between(direction(low, neck), (0., 0., 1.)), 69., path)

    def paired_paths(self):
        for cat, steps in (("Waraxe", 4), ("Mace", 3)):
            for step in range(1, steps+1):
                yield self.root/f"{cat} Paired{step}"/"DW1HM1HM_PowerAttack.hkx"
            yield self.root/f"{cat} Paired1"/"1HMLeftHand_AttackForwardSprint.hkx"

    def test_paired_axe_skin_roll_and_opening(self):
        # The second upper-arm helper is a child of the first. Limit the
        # absolute rotation of both against the STB bind frame, not just
        # the change per sample. Otherwise a gradual half-turn passes.
        rest = {54: (-.707107, 0., -.707107, 0.), 55: IDENTITY,
                58: (-.004212, -.707094, -.004212, .707095), 59: IDENTITY,
                52: (-.706703, -.023924, -.706701, .023925),
                56: (-.023927, -.706695, -.023923, .706709)}
        for path in self.paired_paths():
            if not path.parent.name.startswith("Waraxe"):
                continue
            c = Clip(path.read_bytes())
            for j, bind in rest.items():
                limit = 166. if j in (52, 56) else 71. if j in (54, 58) else 23.
                turns = [norm(c.local(i, j)[4:8]) for i in range(c.frames)]
                self.assertLess(max(angle(q, norm(bind)) for q in turns), limit, (path, j))
                if j in (54, 58):
                    self.assertLess(max(map(angle, turns, turns[1:])), 18., (path, j))
        first = self.root/"Waraxe Paired1"/"DW1HM1HM_PowerAttack.hkx"
        dt = Clip(first.read_bytes()).dt
        # Measure the opening across the body relative to the moving shoulder.
        path = [tuple(h-s for h, s in zip(hand, shoulder))
                for i, (shoulder, hand) in enumerate(self.poses(first, [28, 38])) if i*dt <= .30]
        self.assertLess(max(map(math.dist, path, path[1:])), 10.)

    def test_paired_chest_and_guard(self):
        # Model +Y in the Spine2 bind frame. Compare with the Spine-Neck
        # chord, so a whole-body lean or a turn is not counted as arching.
        forward = (-.000002573, .991033479, .133613784)
        cal = {"parents": self.parents}
        idle = Clip((self.root/"Mace Paired Idle"/"dw1hm1hmidle.hkx").read_bytes())
        for path in self.paired_paths():
            c = Clip(path.read_bytes())
            still = [ORIGIN]*c.frames
            for i in range(c.frames):
                low, chest, neck = (frame_at(c, cal, still, j, None, i*c.dt) for j in (24, 26, 35))
                axis = [b-a for a, b in zip(low[0], neck[0])]
                face = [b-a for a, b in zip(chest[0], apply(chest, forward))]
                extension = sum(a*b for a, b in zip(face, axis))/math.hypot(*axis)
                self.assertLess(abs(extension), math.sin(math.radians(12)), (path, i))
            # The root and COM keep their own motion. The spine, cervical
            # joints, shoulders and wrists should settle in the equipped pose.
            for j in (24, 25, 26, 27, 30, 35, 36, 38, 39):
                finish = frame_at(c, cal, still, j, None, c.duration)
                rest = frame_at(idle, cal, [ORIGIN]*idle.frames, j, None, 0.)
                self.assertLess(angle(norm(finish[1]), norm(rest[1])), 1., (path, j))

    def test_dual_shoulder_width_twist_and_sprint_span(self):
        for path in self.paired_paths():
            c = Clip(path.read_bytes())
            spans = []
            for ls, le, lh, rs, re, rh in self.poses(path, [28, 29, 38, 31, 32, 39]):
                self.assertTrue(23. < math.dist(ls, rs) < 32., path)
                arm = (math.dist(ls, le)+math.dist(le, lh)+math.dist(rs, re)+math.dist(re, rh))/2
                spans.append(math.dist(lh, rh)/arm)
            if "Sprint" in path.name:
                self.assertLess(max(spans), 2.3, path)
                self.assertLess(sum(s > 2. for s in spans)*c.dt, .30, path)
            for bone in range(52, 60):
                q = [norm(c.local(i, bone)[4:8]) for i in range(c.frames)]
                self.assertLess(max(map(angle, q, q[1:])), 22. if bone in (53, 57) else 36., (path, bone))


class TimingTests(unittest.TestCase):
    def test_equal_counts_wrong_hand(self):
        c = sample([(t, "HitFrame.Left" if tag == "HitFrame" else tag) for t, tag in swing()])
        errors, _, _ = timeline(c, "ground")
        self.assertIn("hand_count_L", errors)
        self.assertIn("hand_count_R", errors)

    def test_marker_too_late_and_unclosed_window(self):
        errors, _, _ = timeline(sample([(.41 if tag == "HitFrame" else t, tag)
                                        for t, tag in swing()]), "ground")
        self.assertIn("marker_outside_R", errors)
        errors, _, _ = timeline(sample([(t, tag) for t, tag in swing() if "Remove" not in tag]), "ground")
        self.assertIn("missing_close", errors)

    def test_overlap_is_advisory_but_early_cancel_is_not(self):
        c = sample([(.35 if tag == "AttackWinStart" else t, tag) for t, tag in swing()])
        self.assertEqual(timeline(c, "ground")[:2], ([], ["combo_overlaps_collision"]))
        c = sample(swing()+[(.25, "STB_EC_MoveCancel")])
        self.assertIn("exit_before_last_hit", timeline(c, "ground")[0])

    def test_bad_jump_triplet(self):
        def row(kind, path, side):
            return dict(paths=[path+".hkx"], kind=kind, jump_offset=[.6], duration=1., air_hit_end=[.4],
                        contacts=[dict(side=side, marker=.3, start=.2, end=.5)])
        rows = [row("air", "JumpAttackLight", "L"), row("landing", "STB_JumpAttackLandLight", "R"),
                row("short", "STB_JumpAttackLandLightShort", "L")]
        self.assertEqual(set(jump_check(rows, {}, {})[0]["problems"]),
                         {"offset_mismatch", "short_repeats_hit", "timing_diff", "air_hit_end"})
        self.assertEqual(jump_check(rows[:-1], {}, {})[0]["problems"], ["missing_phase"])

    def test_shipped_dual_sprint(self):
        p = ROOT/"mods/Elden Combat"/OAR/"DLC BackhandBlade Pair Sprint/1HM_AttackPowerForwardSprint.hkx"
        clip = Clip(p.read_bytes())
        errors, warnings, hits = timeline(clip, classify(p))
        self.assertEqual((errors, warnings), ([], []))
        self.assertEqual([(h[1], h[2]) for h in hits], [("R", "WEAPON"), ("L", "SHIELD")]*2)
        self.assertEqual(clip.tracks, 99)
        self.assertLess(validate_transforms(clip), .01)

    def test_equipment_and_slot(self):
        p = (OAR/"Pair Jump Waraxe Mace/TSW/JumpAttackLight.hkx").relative_to(ANIM)
        self.assertEqual(equipment(p), ("Waraxe", "Mace"))
        self.assertEqual(classify(Path("STB_JumpAttackLandHeavyShort.hkx")), "short")
        self.assertEqual(classify(Path("1HM_AttackRightIntro.hkx")), "intro")

    def test_corruption(self):
        with self.assertRaises(ValueError):
            Pack(b"not an HKX")
        with self.assertRaisesRegex(ValueError, "nonfinite"):
            validate_transforms(SimpleNamespace(pose=struct.pack("<12f", *local((math.nan, 0., 0.)))))

    def test_cannot_compare_different_mo2_settings(self):
        a = dict(profile="STB", inputs={}, calibration={}, configs={"a": 1})
        with self.assertRaisesRegex(ValueError, "comparison"):
            compact(a, dict(a, configs={}))


class MotionTests(unittest.TestCase):
    def test_shortest_arc_and_attachment(self):
        cal = dict(names=["Root", "Shield"], parents=[-1, 0])
        clip = SimpleNamespace(frames=2, dt=1., local=lambda f, i: local(q=(0., 0., 0., (-1.)**f)))
        adj = local((0., 3., 0.), (0., 0., 1., 0.))
        frame = frame_at(clip, cal, [ORIGIN, (0., 10., 0.)], 1, adj, .5)
        self.assertEqual(apply(frame, (0., 10., 0.)), (0., -2., 0.))

    def test_rotation_before_composition(self):
        cal = dict(names=["Root", "Weapon"], parents=[-1, 0])
        clip = SimpleNamespace(frames=2, dt=1., local=lambda f, i:
                               local((0., 10., 0.)) if i else local(q=(0., 0., f, 1.-f)))
        pos = frame_at(clip, cal, [ORIGIN]*2, 1, None, .5)[0]
        self.assertAlmostEqual(pos[0], -10.)
        self.assertAlmostEqual(pos[1], 0.)

    def test_motion_two_formats(self):
        for tag in ("animmotion 6 8 0", "STB_JumpMotion:6 8"):
            c = SimpleNamespace(frames=3, dt=.5, events=[(0., "animmotion 0 0 0"), (1., tag)])
            self.assertEqual(trajectory(c)[0][1], (3., 4., 0.))

    def test_subframe_windows_and_height(self):
        window = (.2001, .2002, .2003)
        times = contact_times(window, (.2, .201), 120)
        self.assertTrue(set(window).issubset(times))
        def probe(x, z):
            frames = [(t, ((x, 0., z), IDENTITY, SCALE)) for t in times]
            return contact(frames, [(0., 6., 0.), (0., 80., 0.)], ORIGIN, window)
        self.assertEqual(probe(0., 80.)["front"], 102.)
        self.assertEqual(probe(20., 80.)["result"], "edge")
        self.assertEqual(probe(32., 80.)["result"], "side_only")
        high = probe(0., 150.)
        self.assertEqual(high["result"], "no_sector")
        self.assertGreater(high["clearance"], 0.)
        self.assertLess(high["tall_clearance"], 0.)

    def test_jump_seam_uses_terminal_pose_and_ignores_quaternion_sign(self):
        cal = dict(names=["NPC L Hand [LHnd]", "NPC R Hand [RHnd]", "NPC Head [Head]", "Weapon"],
                   parents=[-1]*4, model={"Sword": [(0., 40., 0.)]})
        def make(fn):
            return SimpleNamespace(frames=2, tracks=4, dt=1., duration=1., local=fn)
        air = make(lambda f, i: local(q=(0., 0., 0., -1.)))
        rest = make(lambda f, i: local())
        self.assertEqual(landing_seam(air, rest, cal, "Sword", .65)["angle"], 0.)
        turn = make(lambda f, i: local(q=(0., 0., 1., 0.)) if i == 3 and f == 0 else local())
        result = landing_seam(air, turn, cal, "Sword", .65)
        self.assertEqual((result["bone"], result["angle"], result["end"]["tip"]), ("Weapon", 180., 80.))

    def test_foot_requires_toe_and_stops_at_cancel(self):
        c = SimpleNamespace(frames=10, dt=1/60)
        world = {}
        for side in "LR":
            for name in (f"NPC {side} Foot [{side}ft ]", f"NPC {side} Toe0 [{side}Toe]"):
                world[name] = [((i*6., 0., 0.), IDENTITY, SCALE) for i in range(c.frames)]
        self.assertEqual(foot_drift(c, world, .2)["units"], 54.)
        self.assertIsNone(foot_drift(c, world, .1))
        for side in "LR":
            world[f"NPC {side} Toe0 [{side}Toe]"][4] = ((24., 0., 12.), IDENTITY, SCALE)
        self.assertIsNone(foot_drift(c, world, .2))


if __name__ == "__main__":
    unittest.main()

"""Run with the STB retarget environment and Blender Python, see tools/RETARGET.md."""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import retarget_arm_chain as fit
from universal_retarget_stb import ER as er, u
import universal_retarget_stb as z

MOD = ROOT/'mods/Elden Combat'
EXPERIMENTAL_SWORD = '--experimental-sword' in sys.argv


class ArmChainTests(unittest.TestCase):
    def test_sword_passes_through_by_default(self):
        # Exercise ordinary, intro, sprint and both landing variants together.
        actions = {k: v for k, v in fit.inventory(MOD).items() if k.startswith('G')}
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            for name in actions:
                if 'Land' not in name:
                    fit.run((name, actions, MOD, out, False, False))
            self.assertEqual(fit.template_id(out, actions), fit.template_id(MOD, actions))

    def test_pentadiagonal_solve(self):
        rng = np.random.default_rng(42)
        for n in (3, 5, 23, 100, 170):
            eye = np.eye(n)
            v, a = np.diff(eye, axis=0), np.diff(eye, 2, axis=0)
            reg = eye+12*v.T@v+400*a.T@a
            x = rng.normal(size=(n, 6, 8))
            blocks = x@x.transpose(0, 2, 1)
            y = rng.normal(size=(n, 6))
            dense = np.kron(reg, np.eye(6))
            for i, block in enumerate(blocks):
                dense[6*i:6*i+6, 6*i:6*i+6] += block
            solved = z.band_solve(blocks, reg, y)
            np.testing.assert_allclose(dense@solved.ravel(), y.ravel(), rtol=0., atol=1e-10)
            expected = np.linalg.solve(dense, y.ravel())
            np.testing.assert_allclose(solved.ravel(), expected, rtol=0., atol=1e-11)

    def test_motion_prior_matches_weighted_least_squares(self):
        rng = np.random.default_rng(59)
        n, width, features = 19, 5, 7
        jac = rng.normal(size=(n, width, features))
        obs = rng.normal(size=(n, features))
        weights = rng.uniform(.1, 3., size=(n-1, features))
        blocks = np.zeros((n, width, width))
        rhs = np.zeros((n, width))
        cross = z.motion_prior(blocks, rhs, obs, jac, weights)
        accel = np.diff(np.eye(n), 2, axis=0)
        reg = np.eye(n)+5*accel.T@accel
        actual = z.band_solve(blocks, reg, rhs, cross)
        design = np.zeros(((n-1)*features, n*width))
        for i, w in enumerate(weights):
            edge = design[i*features:(i+1)*features]
            edge[:, i*width:(i+1)*width] = -w[:, None]*jac[i].T
            edge[:, (i+1)*width:(i+2)*width] = w[:, None]*jac[i+1].T
        normal = design.T@design+np.kron(reg, np.eye(width))
        expected = np.linalg.solve(normal, -design.T@(np.diff(obs, axis=0)*weights).ravel())
        np.testing.assert_allclose(actual.ravel(), expected, rtol=0., atol=1e-11)
        # A constant offset can reflect different proportions. It has no velocity.
        rhs.fill(0.)
        z.motion_prior(blocks, rhs, np.broadcast_to(obs[0], obs.shape), jac, weights)
        np.testing.assert_array_equal(rhs, 0.)

    def test_elbow_has_a_direction(self):
        rotation = np.zeros((2, 99, 4))
        rotation[:, :, 3] = 1.
        for _, _, fore, _ in u.ARMS.values():
            rotation[:, fore] = u.qexp(np.radians(np.array([[-22., 0., 0.]])))
        self.assertFalse(z.elbow_overextends(rotation))
        rotation[-1, fore, 0] *= -1.
        self.assertTrue(z.elbow_overextends(rotation))

    def test_mirrored_palms_and_quaternion_signs(self):
        for _, _, fore, hand in u.ARMS.values():
            axes = z.palm_axes(hand)
            np.testing.assert_allclose(np.array(axes)@np.array(axes).T, np.eye(3), atol=1e-5)
            f, h = u.unit(er.S_REF[[fore, hand], 4:8].astype(float))
            values = z.arm_components(f, h, axes)
            flipped = z.arm_components(-f, -h, axes)
            for x, y in zip(values, flipped):
                np.testing.assert_allclose(x, y, atol=1e-8)

    def test_regrip_and_release(self):
        actions = fit.inventory(MOD)
        self.assertEqual(len(actions), 47)
        self.assertEqual(sum(len(x[2]) for x in actions.values()), 469)
        for name in ('GLight2', 'GLight5', 'GHeavy2', 'GHeavy2Charge'):
            key, _, paths = actions[name]
            _, x = fit.read(MOD, paths, False)
            gp, gq, _, _ = fit.reference(name, key, x, False)
            curve = fit.contact_curve(gp, gq)
            self.assertEqual(curve[0], 1.)
            if name == 'GLight5':
                self.assertEqual(curve[-1], 0.)
            else:
                self.assertEqual(curve.min(), 1.)

    def test_paired_recovery_and_sprint(self):
        # Also run on a staged set before publishing. The equipped idle
        # lives outside the 469 generated files and is never refitted.
        idle = ROOT/'mods/Elden Combat'/fit.OAR/'Mace Paired Idle/dw1hm1hmidle.hkx'
        reference = fit.rows(fit.Clip(idle.read_bytes()))[0, z.ARM, 4:8]
        for name, (_, _, paths) in fit.inventory(MOD).items():
            if not (name.startswith('WPairedLight') or name == 'WPairedRun'):
                continue
            clip, x = fit.read(MOD, paths, True)
            rot = u.unit(x[:, :, 4:8])
            err = er.qmul(er.qinv(u.unit(reference)), rot[-1, z.ARM])
            self.assertLess(np.degrees(u.norm(u.qlog(err))).max(), 1., name)
            if name == 'WPairedRun':
                p, _ = er.fk(er.S_PARENTS, x[:, :, :3], rot)
                length = sum(u.norm(p[:, a]-p[:, b]) for a, b in
                             [(28, 29), (29, 38), (31, 32), (32, 39)])/2.
                span = u.norm(p[:, 38]-p[:, 39])/length
                self.assertLess(span.max(), 2.3)
                self.assertLess(np.count_nonzero(span > 2.)*clip.dt, .30)

    def test_baked_actions(self):
        actions = fit.inventory(MOD)
        if not EXPERIMENTAL_SWORD:
            swords = {k: v for k, v in actions.items() if k.startswith('G')}
            self.assertEqual(len(swords), 17)
            self.assertEqual(sum(len(v[2]) for v in swords.values()), 208)
            self.assertEqual(fit.template_id(MOD, swords), fit.SWORD_ID)
        for name, (key, hands, paths) in actions.items():
            with self.subTest(action=name):
                shield = name.startswith('W') and 'L' in hands
                clip, x = fit.read(MOD, paths, shield)
                source = fit.reference(name, key, x, shield)
                if name.startswith('G') and not EXPERIMENTAL_SWORD:
                    # The released sword is the original set, verified above.
                    # Keep checking its source and timing independently.
                    continue
                target = fit.targets(name, hands, x, clip, fit.canonical(paths), source)
                rot = u.unit(x[:, :, 4:8])
                z.check_arm_chain(x[:, :, :3], rot, profile=target['profile'], contact=target.get('contact'))
                if name in ('WPairedLight1', 'WPairedLight2', 'GLight2'):
                    side = 'R' if name == 'WPairedLight1' else 'L'
                    _, _, fore, hand = u.ARMS[side]
                    hinge, radial, _, _, roll, _ = z.arm_components(rot[:, fore], rot[:, hand], z.palm_axes(hand))
                    if name == 'GLight2':
                        self.assertLess(abs(hinge[40, 0]), .10)
                        self.assertLess(abs(radial[43, 0]), .65)
                        self.assertGreater(np.degrees(np.arccos(hinge[43, 2])), 48.)
                        # A good contact pose alone can hide a rapid reversal
                        # of pronation on the way out of the second cut.
                        recovery = np.unwrap(roll[35:62, 0])
                        self.assertLess(np.degrees(np.ptp(recovery)), 30.)
                        upper = rot[34:62, u.ARMS['L'][1]]
                        delta = er.qmul(er.qinv(upper[:-1]), upper[1:])
                        self.assertLess(np.degrees(u.norm(u.qlog(delta))).max(), 20.)
                    else:
                        self.assertLess(radial.max(), .36)
                if name.endswith('LandShort'):
                    _, air = fit.read(MOD, actions[name.removesuffix('LandShort')][2], shield)
                    dot = np.sum(air[-1, fit.TRACKS, 4:8]*rot[0, fit.TRACKS], axis=1)
                    np.testing.assert_allclose(abs(dot), 1., atol=1e-5)


if __name__ == '__main__':
    if EXPERIMENTAL_SWORD:
        sys.argv.remove('--experimental-sword')
    if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
        MOD = Path(sys.argv.pop(1))
    unittest.main()

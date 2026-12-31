"""Run with the workspace Blender Python, NumPy and test-only soulstruct-havok."""
import importlib
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"tools"))
import motion_bank as bank
from hk2014_motion import Pack2014
import MotionFixtures


class Imports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = folder = Path(temp.name)
        MotionFixtures.write(folder)
        cls.a, cls.b = folder/"Alternating.hkx", folder/"Slide.hkx"
        cls.out = folder/"bank"
        cls.summary = bank.build(cls.a, [cls.a, cls.b], cls.out, blend=3.)
        cls.decoder, cls.hkx = bank.tarnished_decoder(bank.TARNISHED)
        cls.rig = bank.load_rig(cls.a.read_bytes(), cls.decoder, {})

    def test_spline_boundary_and_unsigned_headers(self):
        self.assertEqual(self.rig[0], 2014)
        self.assertEqual([r["frames"] for r in self.summary], [61, 61])
        with np.load(self.out/"source-001.npz") as data:
            x = data["local"][:, 0, 0]
            np.testing.assert_allclose(x, .4*(1-abs(np.arange(61)-30)/30), atol=1e-6)
            np.testing.assert_allclose(data["local"][::15, 0, 4], np.sin([0, .2, .4, .2, 0]), atol=1e-6)
            self.assertEqual(data["motion"].shape, (0, 4))
        self.assertFalse((self.out/"root-001.bin").exists())

    def test_sparse_binding_and_rest(self):
        with np.load(self.out/"source-000.npz") as data:
            self.assertEqual(data["local"].shape, (121, 39, 7))
            np.testing.assert_allclose(data["local"][0], data["rest"], atol=1e-6)
            names = list(data["names"])
            self.assertGreater(data["local"][38, names.index("R_UpperArm"), 3], .55)
            self.assertAlmostEqual(data["local"][38, names.index("L_UpperArm"), 3], 0.)
            np.testing.assert_allclose(data["motion"][-1], [0, 0, -.6, 0], atol=1e-6)
        root = np.fromfile(self.out/"root-000.bin", "<f4").reshape(-1, 3)
        np.testing.assert_allclose(root[:, 2], np.arange(61)*.01, atol=1e-6)

    def test_eran_against_independent_tarnished_fk(self):
        sys.path.insert(0, str(bank.TARNISHED/"tools"))
        try:
            skel = importlib.import_module("skel")
        finally:
            sys.path.pop(0)
        with (self.out/"assets/player_anims.bin").open("rb") as f:
            def name():
                return f.read(f.read(1)[0]).decode()
            self.assertEqual(struct.unpack("<4sIII", f.read(16)), (b"ERAN", 38, 3, 2))
            self.assertEqual([name() for _ in range(41)], bank.JOINTS+bank.ORIENTED)
            for i, label in enumerate(("Alternating", "Slide")):
                self.assertEqual(name(), label)
                self.assertEqual(struct.unpack("<fI", f.read(8)), (3., 61))
                rows = np.frombuffer(f.read(61*141*4), "<f4").reshape(61, 47, 3)
                with np.load(self.out/f"source-{i:03}.npz") as data:
                    names, parents, keys = list(data["names"]), data["parents"], data["local"]
                for frame, local in enumerate(keys[::2 if i == 0 else 1]):
                    model = skel.fk(parents, [(k[:3], k[3:]) for k in local])
                    expected = [model[names.index(n)][0] for n in bank.JOINTS]
                    for n in bank.ORIENTED:
                        expected.extend(skel.qrot(model[names.index(n)][1], v) for v in np.eye(3))
                    np.testing.assert_allclose(rows[frame], np.array(expected)*[1, 1, -1], atol=2e-6)
            self.assertEqual(f.read(), b"")

    def test_tarnished_tagfile_decoder(self):
        # Minimal synthetic DATA/ITEM tables for Tarnished, no game assets.
        def section(name, payload, leaf=True):
            return struct.pack(">I4s", (len(payload)+8) | (int(leaf) << 30), name)+payload

        def tagfile(parts):
            table, body = bytearray(), bytearray()
            for data, n in parts:
                table += struct.pack("<III", 1, len(body), n)
                body += data
            return section(b"TAG0", section(b"DATA", body)+section(b"ITEM", table), False)

        _, names, parents, rest, _ = self.rig
        n = len(names)
        transforms = np.zeros((n, 12), dtype="<f4")
        transforms[:, :3], transforms[:, 4:8], transforms[:, 8:11] = rest[:, :3], rest[:, 3:], 1.
        parts = [(np.array(parents, "<i2").tobytes(), n), (bytes(16*n), n), (transforms.tobytes(), n)]
        parts += [(name.encode()+b"\0", len(name)+1) for name in ["probe"]+names]
        rig = bank.load_rig(tagfile(parts), self.decoder, {})
        node = bytearray(192)
        struct.pack_into("<IfI", node, 24, 3, 1., 1)
        struct.pack_into("<III", node, 64, 31, 1, 256)
        struct.pack_into("<f", node, 88, 1/30)
        struct.pack_into("<Q", node, 96, 1)
        struct.pack_into("<Q", node, 160, 2)
        data = struct.pack("<4Bf", 0, 4, 0, 0, -.5)
        file = tagfile([(node, 1), (bytes(4), 1), (data, len(data))])
        samples, source = bank.load_clip(file, rig, self.decoder, self.hkx)
        self.assertEqual(samples.shape, (31, 47, 3))
        np.testing.assert_allclose(samples[:, 0, 2], .5)
        np.testing.assert_allclose(source["local"][:, 0, 2], -.5)

    def test_hemisphere_and_subframes(self):
        raw = np.array([[[0., 0, 0, 0, 0, 0, 1]], [[2., 0, 0, 0, 0, 0, -1]]])
        np.testing.assert_allclose(bank.resample(raw, 3)[1, 0], [1, 0, 0, 0, 0, 0, 1])

    def test_reject_bad_mapping_and_version(self):
        with self.assertRaises(ValueError):
            bank.load_rig(self.a.read_bytes(), self.decoder, {"L_Weapon": "R_Weapon"})
        with self.assertRaises(ValueError):
            bank.load_clip(b"0000TAG0", self.rig, self.decoder, self.hkx)
        with self.assertRaises(ValueError):
            Pack2014(self.a.read_bytes().replace(b"hk_2014", b"hk_2010"))

    def test_invalid_binding_and_additive(self):
        raw = self.a.read_bytes()
        p = Pack2014(raw)
        b = p.one("hkaAnimationBinding")
        for field in [b+80, p.ptr[b+32]]:
            invalid = bytearray(raw)
            invalid[field] = 255
            with self.assertRaises(ValueError):
                bank.load_clip(invalid, self.rig, self.decoder, self.hkx)

    def test_reject_malformed_spline_table(self):
        invalid = bytearray(self.b.read_bytes())
        p = Pack2014(invalid)
        node = p.one("hkaSplineCompressedAnimation")
        struct.pack_into("<I", invalid, p.ptr[node+88]+4, 999999)
        with self.assertRaises(ValueError):
            bank.load_clip(invalid, self.rig, self.decoder, self.hkx)

    def test_never_replace_a_bank_or_publish_partial_data(self):
        with self.assertRaises(ValueError):
            bank.build(self.a, [self.a], self.out)
        for clips in ([self.a, self.a], [self.a, self.folder/"missing.hkx"]):
            with self.assertRaises((ValueError, FileNotFoundError)):
                bank.build(self.a, clips, self.folder/"failed")
            self.assertFalse((self.folder/"failed").exists())

    @unittest.skipUnless(os.environ.get("STB_TEST_CALIBRATION"), "requires STB workspace calibration")
    def test_stb_pose(self):
        from motion_to_stb import convert
        for item in self.summary:
            result = convert(self.out/item["source"])
            self.assertEqual(result["pos"].shape, (121, 99, 3))
            q = result["rot"]
            self.assertEqual(q.shape, (121, 99, 4))
            np.testing.assert_allclose(np.linalg.norm(q, axis=-1), 1, atol=1e-6)
            self.assertTrue(((q[1:]*q[:-1]).sum(axis=-1) >= 0).all())


if __name__ == "__main__":
    unittest.main()

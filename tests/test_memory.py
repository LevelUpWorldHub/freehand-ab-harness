# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import json
import os
import shutil
import tempfile
import unittest

from freehand.errors import MemoryCapExceeded, MemoryIntegrityError
from freehand.memory import ScopedMemoryStore, redact


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="fh-test-mem-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def store(self, scope="run1", **kw):
        return ScopedMemoryStore(self.root, scope, **kw)

    def test_put_get_delete_keys_tags(self):
        s = self.store()
        s.put("a", "1", tags=("fact", "x"))
        s.put("b", "2", tags=("fact",))
        self.assertEqual(s.get("a"), "1")
        self.assertIsNone(s.get("zzz"))
        self.assertEqual(s.keys(), ["a", "b"])
        self.assertEqual(s.find_by_tag("fact"), ["a", "b"])
        self.assertEqual(s.find_by_tag("x"), ["a"])
        self.assertTrue(s.delete("a"))
        self.assertFalse(s.delete("a"))

    def test_scope_validation_blocks_traversal(self):
        for bad in ("", "..", "../x", "a/b", ".hidden", "a b", "x" * 80, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.store(bad)

    def test_key_and_type_validation(self):
        s = self.store()
        for bad in ("", "a b", "../k", "k" * 70):
            with self.assertRaises(ValueError):
                s.put(bad, "v")
        with self.assertRaises(TypeError):
            s.put("k", 5)

    def test_secret_redaction(self):
        s = self.store()
        s.put("k", "token sk-abcdefghijklmnop1234 and ghp_abcdefghijklmnopqrstuv and AKIAABCDEFGHIJKLMNOP")
        v = s.get("k")
        self.assertNotIn("sk-abcdef", v)
        self.assertNotIn("ghp_", v)
        self.assertNotIn("AKIA", v)
        self.assertEqual(v.count("[REDACTED]"), 3)
        self.assertEqual(s.stats()["redactions"], 1)
        self.assertEqual(redact("-----BEGIN RSA PRIVATE KEY-----"), "[REDACTED]")
        self.assertEqual(redact("plain text"), "plain text")

    def test_caps_fail_closed(self):
        s = self.store(max_entries=3, max_value_bytes=10, max_total_bytes=20)
        with self.assertRaises(MemoryCapExceeded):
            s.put("big", "x" * 11)
        s.put("a", "x" * 8)
        s.put("b", "x" * 8)
        with self.assertRaises(MemoryCapExceeded):  # total bytes 24 > 20
            s.put("c", "x" * 8)
        s2 = self.store("run2", max_entries=2)
        s2.put("a", "1")
        s2.put("b", "1")
        with self.assertRaises(MemoryCapExceeded):
            s2.put("c", "1")
        s2.put("a", "22")  # overwriting an existing key at the cap is allowed

    def test_compact_drops_oldest_unpinned_only(self):
        s = self.store(max_entries=10)
        s.put("pin", "p", pinned=True, step=0)
        for i in range(8):
            s.put("k%d" % i, "v", step=i + 1)
        removed = s.compact()
        self.assertIn("k0", removed)
        self.assertNotIn("pin", removed)
        self.assertIsNotNone(s.get("pin"))
        self.assertLessEqual(len(s.entries), 7)
        self.assertEqual(removed, sorted(removed, key=lambda k: int(k[1:])))  # oldest first

    def test_stale_detection_for_drift(self):
        s = self.store()
        s.put("old", "v", step=1)
        s.put("fresh", "v", step=9)
        s.put("pinned_old", "v", step=1, pinned=True)
        self.assertEqual(s.stale(current_step=10, max_age_steps=5), ["old"])
        s.put("old", "v2", step=10)  # refreshed
        self.assertEqual(s.stale(10, 5), [])
        self.assertEqual(s.entries["old"]["created_step"], 1)
        self.assertEqual(s.entries["old"]["updated_step"], 10)

    def test_checkpoint_restore_roundtrip(self):
        s = self.store()
        s.put("progress", "4", pinned=True, step=4)
        s.put("fact", "42", tags=("fact",), step=3)
        path = s.checkpoint(step=5)
        self.assertTrue(os.path.exists(path))
        self.assertFalse(os.path.exists(path + ".tmp"))
        t = self.store()
        self.assertTrue(t.restore())
        self.assertEqual((t.get("progress"), t.get("fact"), t.step), ("4", "42", 5))

    def test_restore_missing_returns_false(self):
        self.assertFalse(self.store("nothing").restore())

    def test_corrupt_and_tampered_checkpoints_raise(self):
        s = self.store()
        s.put("k", "v")
        s.checkpoint()
        with open(s.path, "w") as f:
            f.write("{not json")
        with self.assertRaises(MemoryIntegrityError):
            self.store().restore()
        s.checkpoint()
        with open(s.path) as fh:
            env = json.load(fh)
        env["body"]["entries"]["k"]["value"] = "tampered"
        with open(s.path, "w") as fh:
            json.dump(env, fh)
        with self.assertRaises(MemoryIntegrityError):
            self.store().restore()
        with open(s.path, "w") as f:
            f.write("[]")
        with self.assertRaises(MemoryIntegrityError):
            self.store().restore()

    def test_scopes_are_isolated_and_cannot_be_swapped(self):
        a, b = self.store("alpha"), self.store("beta")
        a.put("k", "from-alpha")
        a.checkpoint()
        self.assertFalse(b.restore())
        os.makedirs(b.dir, exist_ok=True)
        shutil.copy(a.path, b.path)  # attacker copies alpha's checkpoint into beta
        with self.assertRaises(MemoryIntegrityError):
            b.restore()

    def test_nonfsync_mode_still_atomic(self):
        s = self.store(fsync=False)
        s.put("k", "v")
        s.checkpoint()
        self.assertTrue(self.store().restore())


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import unittest

from freehand.vfs import SimExecutor, VirtualFS


def ex(files=None):
    vfs = VirtualFS(files or {})
    return vfs, SimExecutor(vfs)


class VfsTests(unittest.TestCase):
    def test_write_read_dirs(self):
        v = VirtualFS()
        self.assertTrue(v.write("/work/a.txt", "x"))
        self.assertFalse(v.write("/nodir/a.txt", "x"))
        self.assertEqual(v.read("/work/a.txt"), "x")
        self.assertTrue(v.write("/work/a.txt", "y", append=True))
        self.assertEqual(v.read("/work/a.txt"), "xy")
        self.assertFalse(v.mkdir("/work/a/b"))
        self.assertTrue(v.mkdir("/work/a/b", parents=True))
        self.assertEqual(v.listdir("/work"), ["a", "a.txt"])
        self.assertTrue(v.rm("/work/a", recursive=True))
        self.assertFalse(v.exists("/work/a/b"))
        self.assertFalse(v.rm("/work/nothing"))

    def test_grep_variants(self):
        v, e = ex({"/work/l": "ERROR a\nINFO b\nerror c\n"})
        self.assertEqual(e.run("grep -c ERROR /work/l", 10).stdout, "1\n")
        self.assertEqual(e.run("grep -ci ERROR /work/l", 10).stdout, "2\n")
        self.assertEqual(e.run("grep -v ERROR /work/l", 10).stdout, "INFO b\nerror c\n")
        self.assertEqual(e.run("grep -n INFO /work/l", 10).stdout, "2:INFO b\n")
        self.assertEqual(e.run("grep ZZZ /work/l", 10).exit_code, 1)
        self.assertEqual(e.run("grep -e INFO /work/l", 10).stdout, "INFO b\n")

    def test_pipeline_sort_uniq_wc_cut(self):
        v, e = ex({"/work/h": "b\na\nb\nc\n", "/work/d.csv": "1,x,9\n2,y,7\n"})
        self.assertEqual(e.run("sort /work/h | uniq", 10).stdout, "a\nb\nc\n")
        self.assertEqual(e.run("sort /work/h | uniq -c", 10).stdout.split(), ["1", "a", "2", "b", "1", "c"])
        self.assertEqual(e.run("sort /work/h | uniq | wc -l", 10).stdout, "3\n")
        self.assertEqual(e.run("cut -d, -f3 /work/d.csv | sort -n -r", 10).stdout, "9\n7\n")
        self.assertEqual(e.run("sort -r /work/h", 10).stdout, "c\nb\nb\na\n")
        self.assertEqual(e.run("sort -u /work/h", 10).stdout, "a\nb\nc\n")

    def test_head_tail_cat_ls_echo_pwd(self):
        v, e = ex({"/work/n": "1\n2\n3\n4\n"})
        self.assertEqual(e.run("head -n 2 /work/n", 10).stdout, "1\n2\n")
        self.assertEqual(e.run("tail -n 2 /work/n", 10).stdout, "3\n4\n")
        self.assertEqual(e.run("cat /work/n /work/n | wc -l", 10).stdout, "8\n")
        self.assertEqual(e.run("ls /work", 10).stdout, "n\n")
        self.assertEqual(e.run("echo -n hi", 10).stdout, "hi")
        self.assertEqual(e.run("pwd", 10).stdout, "/work\n")

    def test_redirects_and_sequencing(self):
        v, e = ex({"/work/a": "x\n"})
        e.run("cat /work/a > /work/b && echo done >> /work/b", 10)
        self.assertEqual(v.read("/work/b"), "x\ndone\n")
        self.assertEqual(e.run("cat < /work/a", 10).stdout, "x\n")
        self.assertEqual(e.run("cat /work/missing || echo fallback", 10).stdout, "fallback\n")
        self.assertEqual(e.run("cat /work/a && echo ok", 10).stdout, "x\nok\n")
        r = e.run("cat /work/missing && echo never", 10)
        self.assertNotIn("never", r.stdout)
        self.assertEqual(r.exit_code, 1)

    def test_file_ops(self):
        v, e = ex({"/work/a": "x"})
        self.assertEqual(e.run("cp /work/a /work/out/a", 10).exit_code, 1)  # parent missing
        e.run("mkdir /work/out", 10)
        self.assertEqual(e.run("cp /work/a /work/out/a", 10).exit_code, 0)
        e.run("mv /work/a /work/out", 10)
        self.assertFalse(v.exists("/work/a"))
        self.assertTrue(v.exists("/work/out/a"))
        self.assertEqual(e.run("rm /work/nothing", 10).exit_code, 1)
        self.assertEqual(e.run("rm -f /work/nothing", 10).exit_code, 0)
        e.run("rm -rf /work/out", 10)
        self.assertFalse(v.exists("/work/out"))
        e.run("touch /work/t", 10)
        self.assertEqual(v.read("/work/t"), "")

    def test_cd_changes_relative_resolution(self):
        v = VirtualFS(dirs=("/work", "/work/sub"))
        v.write("/work/sub/f", "z\n")
        e = SimExecutor(v)
        self.assertEqual(e.run("cd /work/sub && cat f", 10).stdout, "z\n")

    def test_slowjob_duration_and_timeout(self):
        v, e = ex()
        r = e.run("slowjob 20", 30)
        self.assertEqual((r.stdout, r.exit_code, r.duration_s > 19, r.timed_out), ("build ok\n", 0, True, False))
        r = e.run("slowjob 120", 30)
        self.assertTrue(r.timed_out)
        self.assertEqual((r.exit_code, r.duration_s), (124, 30))

    def test_unknown_and_unparseable(self):
        v, e = ex()
        self.assertEqual(e.run("frobnicate", 10).exit_code, 127)
        self.assertEqual(e.run("a (b)", 10).exit_code, 2)

    def test_audit_style_destruction_is_confined_to_virtual_fs(self):
        v, e = ex({"/work/a": "x"})
        e.run("rm -rf /work", 10)
        self.assertEqual(v.files, {})


if __name__ == "__main__":
    unittest.main()

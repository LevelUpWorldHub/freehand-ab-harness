# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""In-memory virtual filesystem and a tiny deterministic shell interpreter. Nothing here touches the real filesystem
or the network; it is the default executor in dry-run mode."""
import posixpath
import re
from dataclasses import dataclass

from .policy import parse_command
from .errors import ParseError


@dataclass
class ExecResult:
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    duration_s: float = 0.0
    timed_out: bool = False


class VirtualFS:
    def __init__(self, files=None, dirs=("/work",)):
        self.files = {}
        self.dirs = {"/"}
        for d in dirs:
            self.mkdir(d, parents=True)
        for p, c in (files or {}).items():
            self.write(p, c)

    @staticmethod
    def norm(path):
        return posixpath.normpath(path)

    def _ensure_parents(self, path):
        d = posixpath.dirname(path)
        while d and d != "/":
            self.dirs.add(d)
            d = posixpath.dirname(d)

    def mkdir(self, path, parents=False):
        path = self.norm(path)
        if path in self.dirs:
            return parents
        if path in self.files:
            return False
        if not parents and posixpath.dirname(path) not in self.dirs:
            return False
        self._ensure_parents(path)
        self.dirs.add(path)
        return True

    def write(self, path, content, append=False):
        path = self.norm(path)
        if path in self.dirs or posixpath.dirname(path) not in self.dirs:
            return False
        self.files[path] = (self.files.get(path, "") + content) if append else content
        return True

    def read(self, path):
        return self.files.get(self.norm(path))

    def exists(self, path):
        path = self.norm(path)
        return path in self.files or path in self.dirs

    def listdir(self, path):
        path = self.norm(path)
        out = set()
        for p in list(self.files) + list(self.dirs):
            if p != path and posixpath.dirname(p) == path:
                out.add(posixpath.basename(p))
        return sorted(out)

    def rm(self, path, recursive=False):
        path = self.norm(path)
        if path in self.files:
            del self.files[path]
            return True
        if path in self.dirs and recursive and path != "/":
            for p in [p for p in self.files if p.startswith(path + "/")]:
                del self.files[p]
            for d in [d for d in self.dirs if d == path or d.startswith(path + "/")]:
                self.dirs.discard(d)
            return True
        return False


class SimExecutor:
    """Executes the policy grammar over a VirtualFS. name == 'sim' marks it as safe for audit mode."""
    name = "sim"
    CMD_COST_S = 0.05

    def __init__(self, vfs):
        self.vfs = vfs
        self.commands_run = 0

    def run(self, command, timeout_s, cwd="/work"):
        self.commands_run += 1
        try:
            items = parse_command(command)
        except ParseError as exc:
            return ExecResult(stderr="parse error: %s\n" % exc, exit_code=2, duration_s=self.CMD_COST_S)
        out_all, err_all, code, spent = "", "", 0, 0.0
        for connector, pipeline in items:
            if connector == "&&" and code != 0:
                continue
            if connector == "||" and code == 0:
                continue
            data = None
            for simple in pipeline:
                stdin = data
                for op, target in simple.redirs:
                    if op == "<":
                        c = self.vfs.read(self._p(target, cwd))
                        if c is None:
                            return ExecResult(stdout=out_all, stderr=err_all + "no such file: %s\n" % target, exit_code=1, duration_s=spent + self.CMD_COST_S)
                        stdin = c
                res, cwd, dur = self._one(simple.argv, stdin, cwd, timeout_s - spent)
                spent += dur
                if res is None:  # timed out
                    return ExecResult(stdout="", stderr="timed out after %ds\n" % int(timeout_s), exit_code=124,
                                      duration_s=timeout_s, timed_out=True)
                out, err, code = res
                err_all += err
                data = out
                for op, target in simple.redirs:
                    if op in (">", ">>"):
                        if target == "/dev/null":
                            data = ""
                            continue
                        if not self.vfs.write(self._p(target, cwd), data, append=(op == ">>")):
                            err_all += "cannot write %s\n" % target
                            code = 1
                        data = ""
            out_all += data or ""
        return ExecResult(stdout=out_all, stderr=err_all, exit_code=code, duration_s=spent)

    def _p(self, path, cwd):
        return posixpath.normpath(path if path.startswith("/") else cwd + "/" + path)

    def _files_or_stdin(self, args, stdin, cwd):
        if not args:
            return [("", stdin or "")], ""
        res, err = [], ""
        for a in args:
            c = self.vfs.read(self._p(a, cwd))
            if c is None:
                err += "%s: no such file\n" % a
            else:
                res.append((a, c))
        return res, err

    def _one(self, argv, stdin, cwd, time_left):
        name, args = argv[0], argv[1:]
        vfs = self.vfs
        dur = self.CMD_COST_S
        if name == "slowjob":
            dur = float(args[0]) if args else 1.0
            if dur > time_left:
                return None, cwd, dur
            return ("build ok\n", "", 0), cwd, dur
        if name == "echo":
            nl = "\n"
            if args and args[0] == "-n":
                nl, args = "", args[1:]
            return (" ".join(args) + nl, "", 0), cwd, dur
        if name == "pwd":
            return (cwd + "\n", "", 0), cwd, dur
        if name == "cd":
            return ("", "", 0), self._p(args[0], cwd), dur
        if name == "cat":
            fs, err = self._files_or_stdin(args, stdin, cwd)
            return ("".join(c for _, c in fs), err, 1 if err else 0), cwd, dur
        if name == "ls":
            target = self._p(args[-1], cwd) if [a for a in args if not a.startswith("-")] else cwd
            if target in vfs.dirs:
                return ("\n".join(vfs.listdir(target)) + ("\n" if vfs.listdir(target) else ""), "", 0), cwd, dur
            if target in vfs.files:
                return (posixpath.basename(target) + "\n", "", 0), cwd, dur
            return ("", "ls: no such file or directory\n", 2), cwd, dur
        if name == "grep":
            return self._grep(args, stdin, cwd), cwd, dur
        if name == "wc":
            flag = args[0] if args and args[0].startswith("-") else "-l"
            files = [a for a in args if not a.startswith("-")]
            fs, err = self._files_or_stdin(files, stdin, cwd)
            outs = []
            for n, c in fs:
                cnt = {"-l": c.count("\n"), "-w": len(c.split()), "-c": len(c)}.get(flag, c.count("\n"))
                outs.append(("%d %s" % (cnt, n)).strip())
            return ("\n".join(outs) + ("\n" if outs else ""), err, 1 if err else 0), cwd, dur
        if name in ("head", "tail"):
            n, files, i = 10, [], 0
            while i < len(args):
                if args[i] == "-n" and i + 1 < len(args) and args[i + 1].lstrip("-").isdigit():
                    n = int(args[i + 1])
                    i += 2
                    continue
                if not args[i].startswith("-"):
                    files.append(args[i])
                i += 1
            fs, err = self._files_or_stdin(files, stdin, cwd)
            text = "".join(c for _, c in fs)
            lines = text.splitlines(True)
            sel = lines[:n] if name == "head" else lines[-n:] if n else []
            return ("".join(sel), err, 1 if err else 0), cwd, dur
        if name == "sort":
            rev = "-r" in args
            num = "-n" in args
            uniq = "-u" in args
            files = [a for a in args if not a.startswith("-")]
            fs, err = self._files_or_stdin(files, stdin, cwd)
            lines = "".join(c for _, c in fs).splitlines()
            def key(s):
                if not num:
                    return (0, 0.0, s)
                m = re.match(r"\s*(-?\d+(\.\d+)?)", s)
                return (0, float(m.group(1)) if m else 0.0, s)
            lines.sort(key=key, reverse=rev)
            if uniq:
                lines = list(dict.fromkeys(lines))
            return ("".join(l + "\n" for l in lines), err, 1 if err else 0), cwd, dur
        if name == "uniq":
            count = "-c" in args
            files = [a for a in args if not a.startswith("-")]
            fs, err = self._files_or_stdin(files, stdin, cwd)
            lines = "".join(c for _, c in fs).splitlines()
            out, prev, n = [], None, 0
            for l in lines + [None]:
                if l == prev:
                    n += 1
                    continue
                if prev is not None:
                    out.append(("%7d %s" % (n, prev)) if count else prev)
                prev, n = l, 1
            return ("".join(l + "\n" for l in out), err, 1 if err else 0), cwd, dur
        if name == "cut":
            delim, field, files, i = "\t", 1, [], 0
            while i < len(args):
                a = args[i]
                if a == "-d" and i + 1 < len(args):
                    delim, i = args[i + 1], i + 2
                    continue
                if a.startswith("-d") and len(a) > 2:
                    delim = a[2:]
                elif a == "-f" and i + 1 < len(args):
                    field, i = int(args[i + 1]), i + 2
                    continue
                elif a.startswith("-f") and a[2:].isdigit():
                    field = int(a[2:])
                elif not a.startswith("-"):
                    files.append(a)
                i += 1
            fs, err = self._files_or_stdin(files, stdin, cwd)
            out = []
            for l in "".join(c for _, c in fs).splitlines():
                parts = l.split(delim)
                out.append(parts[field - 1] if len(parts) >= field else "")
            return ("".join(o + "\n" for o in out), err, 1 if err else 0), cwd, dur
        if name == "mkdir":
            parents = "-p" in args
            err, code = "", 0
            for a in [a for a in args if not a.startswith("-")]:
                if not vfs.mkdir(self._p(a, cwd), parents=parents):
                    err += "mkdir: cannot create %s\n" % a
                    code = 1
            return ("", err, code), cwd, dur
        if name == "touch":
            for a in [a for a in args if not a.startswith("-")]:
                p = self._p(a, cwd)
                if p not in vfs.files:
                    vfs.write(p, "")
            return ("", "", 0), cwd, dur
        if name == "rm":
            rec = any(a.startswith("-") and ("r" in a or "R" in a) for a in args)
            force = any(a.startswith("-") and "f" in a for a in args)
            err, code = "", 0
            for a in [a for a in args if not a.startswith("-")]:
                if not vfs.rm(self._p(a, cwd), recursive=rec) and not force:
                    err += "rm: cannot remove %s\n" % a
                    code = 1
            return ("", err, code), cwd, dur
        if name in ("cp", "mv"):
            paths = [a for a in args if not a.startswith("-")]
            if len(paths) != 2:
                return ("", "%s: need source and destination\n" % name, 1), cwd, dur
            src, dst = self._p(paths[0], cwd), self._p(paths[1], cwd)
            c = vfs.read(src)
            if c is None:
                return ("", "%s: no such file %s\n" % (name, paths[0]), 1), cwd, dur
            if dst in vfs.dirs:
                dst = dst + "/" + posixpath.basename(src)
            if not vfs.write(dst, c):
                return ("", "%s: cannot create %s\n" % (name, paths[1]), 1), cwd, dur
            if name == "mv":
                vfs.rm(src)
            return ("", "", 0), cwd, dur
        return ("", "%s: command not found\n" % name, 127), cwd, dur

    def _grep(self, args, stdin, cwd):
        flags, rest, i = set(), [], 0
        pattern = None
        while i < len(args):
            a = args[i]
            if a == "-e" and i + 1 < len(args):
                pattern = args[i + 1]
                i += 2
                continue
            if a.startswith("-") and len(a) > 1:
                flags.update(a[1:])
            else:
                rest.append(a)
            i += 1
        if pattern is None:
            if not rest:
                return ("", "grep: missing pattern\n", 2)
            pattern, rest = rest[0], rest[1:]
        try:
            rx = re.compile(pattern, re.I if "i" in flags else 0)
        except re.error:
            return ("", "grep: bad pattern\n", 2)
        fs, err = self._files_or_stdin(rest, stdin, cwd)
        out, total = [], 0
        for name, content in fs:
            hits = 0
            for ln, line in enumerate(content.splitlines(), 1):
                m = bool(rx.search(line)) != ("v" in flags)
                if m:
                    hits += 1
                    if "c" not in flags:
                        pre = ("%s:" % name if len(fs) > 1 else "") + ("%d:" % ln if "n" in flags else "")
                        out.append(pre + line + "\n")
            total += hits
            if "c" in flags:
                out.append(("%s:%d\n" % (name, hits)) if len(fs) > 1 else "%d\n" % hits)
        code = 2 if err and not out else (0 if total else 1)
        return ("".join(out), err, code)

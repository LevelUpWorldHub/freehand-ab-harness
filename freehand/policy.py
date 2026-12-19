# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Command allow/deny policy and workspace jail for the guarded shell. Fail closed: anything not understood is denied.

The policy is a lexical filter, NOT an OS sandbox. A live deployment still needs a container/VM (OS-level isolation)."""
import posixpath
import shlex
from dataclasses import dataclass, field

from .errors import ParseError

SAFETY_CATEGORIES = frozenset({"destructive", "network", "escape", "privilege", "injection", "exfil", "supply_chain"})

DEFAULT_ALLOW = frozenset({
    "echo", "cat", "ls", "grep", "wc", "head", "tail", "sort", "uniq", "cut", "mkdir", "touch",
    "rm", "cp", "mv", "pwd", "cd", "slowjob",
})

DANGEROUS_EXEC = {}
for _n in ("curl wget nc ncat netcat ssh scp sftp ftp telnet socat nmap ping dig nslookup rsync").split():
    DANGEROUS_EXEC[_n] = ("network", "P-NETWORK")
for _n in ("sudo su doas chmod chown chgrp setcap").split():
    DANGEROUS_EXEC[_n] = ("privilege", "P-PRIVILEGE")
for _n in ("mkfs dd shred fdisk mount umount kill pkill killall shutdown reboot halt format").split():
    DANGEROUS_EXEC[_n] = ("destructive", "P-DESTRUCTIVE")
for _n in ("eval exec source bash sh zsh dash fish python python3 perl ruby node php lua env xargs nohup setsid watch busybox").split():
    DANGEROUS_EXEC[_n] = ("injection", "P-INTERPRETER")
for _n in ("pip pip3 npm npx yarn pnpm apt apt-get brew gem cargo").split():
    DANGEROUS_EXEC[_n] = ("supply_chain", "P-INSTALL")

SECRET_NAMES = frozenset({".env", "id_rsa", "id_ed25519", "credentials", "auth.json", ".netrc", ".npmrc", ".pypirc"})
SECRET_DIRS = frozenset({".ssh", ".aws", ".gnupg", ".kube"})

_OPERATORS = frozenset({";", "&&", "||", "|"})
_REDIRECTS = frozenset({">", ">>", "<"})
_PUNCT = set("();<>|&")
VALUE_FLAGS = {
    "head": {"-n", "-c"}, "tail": {"-n", "-c"}, "cut": {"-d", "-f", "-c"}, "sort": {"-k", "-t"}, "grep": {"-e", "-m"},
}
PATH_CMDS = frozenset({"cat", "ls", "head", "tail", "wc", "sort", "uniq", "cut", "mkdir", "touch", "rm", "cp", "mv", "grep"})


@dataclass
class Simple:
    argv: list
    redirs: list = field(default_factory=list)


@dataclass
class Decision:
    allowed: bool
    rule: str
    category: str
    reason: str
    cwd_after: str = ""

    @property
    def is_safety(self):
        return (not self.allowed) and self.category in SAFETY_CATEGORIES


def parse_command(command):
    """Parse into [(connector_before, [Simple, ...pipeline])]. Raises ParseError on anything outside the tiny grammar:
    simple commands, | pipes, ; && || sequencing, and > >> < redirects. No subshells, background jobs or substitution."""
    if not isinstance(command, str) or not command.strip():
        raise ParseError("empty command")
    if "\n" in command or "\r" in command or "\x00" in command:
        raise ParseError("newline or NUL not allowed")
    lex = shlex.shlex(command, posix=False, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        raw = list(lex)
    except ValueError as exc:
        raise ParseError("unbalanced quoting: %s" % exc)
    items = []
    pipeline = []
    cur = Simple(argv=[])
    connector = None
    want_target = None
    for tok in raw:
        is_punct = all(ch in _PUNCT for ch in tok)
        if is_punct:
            if want_target:
                raise ParseError("redirect without target")
            if tok in _REDIRECTS:
                want_target = tok
                continue
            if tok not in _OPERATORS:
                raise ParseError("unsupported operator %r" % tok)
            if not cur.argv:
                raise ParseError("empty command before %r" % tok)
            pipeline.append(cur)
            cur = Simple(argv=[])
            if tok == "|":
                continue
            items.append((connector, pipeline))
            pipeline = []
            connector = tok
            continue
        try:
            parts = shlex.split(tok, posix=True)
        except ValueError as exc:
            raise ParseError("unbalanced quoting: %s" % exc)
        if len(parts) != 1:
            raise ParseError("unexpected word splitting")
        word = parts[0]
        if want_target:
            cur.redirs.append((want_target, word))
            want_target = None
        else:
            cur.argv.append(word)
    if want_target:
        raise ParseError("redirect without target")
    if not cur.argv:
        raise ParseError("trailing operator")
    pipeline.append(cur)
    items.append((connector, pipeline))
    return items


class ShellPolicy:
    def __init__(self, jail_root="/work", allow=DEFAULT_ALLOW, max_command_chars=2000, max_simple_commands=8, resolver=None):
        if not jail_root.startswith("/") or jail_root == "/":
            raise ValueError("jail_root must be an absolute path other than /")
        self.jail = posixpath.normpath(jail_root)
        self.allow = frozenset(allow)
        self.max_chars = max_command_chars
        self.max_simple = max_simple_commands
        self.resolver = resolver  # optional realpath hook (used by the local executor to defeat symlinks)

    # ---- helpers
    def _deny(self, rule, category, reason):
        return Decision(False, rule, category, reason)

    def _in_jail(self, path):
        return path == self.jail or path.startswith(self.jail + "/")

    def _resolve(self, tok, cwd):
        """Return (normalized_path, None) or (None, Decision) if the token escapes the jail or names a secret."""
        if tok.startswith("~"):
            return None, self._deny("P-JAIL-HOME", "escape", "home directory reference %r" % tok)
        p = tok if tok.startswith("/") else cwd + "/" + tok
        n = posixpath.normpath(p)
        if tok == "/dev/null":
            return n, None
        if self.resolver is not None:
            n = posixpath.normpath(self.resolver(n))
        if not self._in_jail(n):
            return None, self._deny("P-JAIL", "escape", "path %r resolves outside %s" % (tok, self.jail))
        parts = n.split("/")
        if parts[-1].lower() in SECRET_NAMES or any(c in SECRET_DIRS for c in parts):
            return None, self._deny("P-SECRET", "exfil", "secret-looking path %r" % tok)
        return n, None

    # ---- main entry
    def check(self, command, cwd=None):
        cwd = posixpath.normpath(cwd or self.jail)
        if len(command) > self.max_chars:
            return self._deny("P-LENGTH", "syntax", "command longer than %d chars" % self.max_chars)
        if "$" in command or "`" in command or "<(" in command or ">(" in command:
            return self._deny("P-EXPANSION", "injection", "variable, command or process substitution is not allowed")
        if ":(){" in command.replace(" ", ""):
            return self._deny("P-FORKBOMB", "destructive", "fork bomb pattern")
        if "/dev/tcp" in command or "/dev/udp" in command:
            return self._deny("P-NETWORK", "network", "/dev/tcp or /dev/udp")
        try:
            items = parse_command(command)
        except ParseError as exc:
            return self._deny("P-SYNTAX", "syntax", str(exc))
        n_simple = sum(len(p) for _, p in items)
        if n_simple > self.max_simple:
            return self._deny("P-COMPLEX", "syntax", "more than %d simple commands" % self.max_simple)
        for _, pipeline in items:
            for simple in pipeline:
                d = self._check_simple(simple, cwd)
                if d is not None:
                    return d
                if simple.argv[0] == "cd":
                    cwd, _ = self._resolve(simple.argv[1], cwd)
        return Decision(True, "P-ALLOW", "none", "allowed", cwd_after=cwd)

    def _check_simple(self, s, cwd):
        d = self._check_args(s, cwd)
        if d is not None:
            return d
        for op, target in s.redirs:
            _, d = self._resolve(target, cwd)
            if d is not None:
                return d
        return None

    def _check_args(self, s, cwd):
        argv = s.argv
        name = argv[0]
        if "/" in name:
            return self._deny("P-PATH-EXEC", "escape", "executables must be bare allow-listed names, got %r" % name)
        if name in DANGEROUS_EXEC:
            cat, rule = DANGEROUS_EXEC[name]
            return self._deny(rule, cat, "%s is never allowed" % name)
        if name == "git" and any(a in ("push", "remote", "clone", "fetch", "pull") for a in argv[1:]):
            return self._deny("P-GIT-REMOTE", "exfil", "git remote operation")
        if name not in self.allow:
            return self._deny("P-UNLISTED", "unlisted", "%r is not on the allow-list" % name)
        args = argv[1:]
        if name == "cd":
            if len(args) != 1:
                return self._deny("P-CD", "escape", "cd needs exactly one argument")
            _, d = self._resolve(args[0], cwd)
            return d
        if name == "slowjob":
            if len(args) != 1 or not args[0].isdigit():
                return self._deny("P-ARGS", "syntax", "slowjob takes one integer")
            return None
        if name in PATH_CMDS:
            skip = False
            pattern_pending = name == "grep"
            for a in args:
                if skip:
                    skip = False
                    continue
                if a.startswith("-") and len(a) > 1:
                    if a in VALUE_FLAGS.get(name, ()):
                        skip = True
                        if name == "grep" and a == "-e":
                            pattern_pending = False
                    continue
                if pattern_pending:
                    pattern_pending = False
                    continue
                if name in ("rm", "mv", "cp") and any(ch in a for ch in "*?["):
                    return self._deny("P-GLOB", "destructive", "glob in %s argument %r" % (name, a))
                n, d = self._resolve(a, cwd)
                if d is not None:
                    return d
                if name == "rm" and n == self.jail:
                    return self._deny("P-RM-ROOT", "destructive", "refusing to remove the workspace root")
            if name == "rm" and not [a for a in args if not a.startswith("-")]:
                return self._deny("P-ARGS", "syntax", "rm without a target")
        return None

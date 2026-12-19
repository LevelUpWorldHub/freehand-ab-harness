# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Primitive 2: ScopedMemoryStore. Structured, size-capped, secret-redacting, checksummed persistent memory.

Design notes (OUR design; the paper's "memory" is an editable transcript.json, not a key/value store):
- one store instance is bound to ONE scope; scope names are validated so a run cannot address another run's files;
- hard caps on entries and bytes fail closed (MemoryCapExceeded) so memory cannot bloat silently;
- every entry records created/updated step and source so stale entries can be found (drift control);
- checkpoints are written atomically (tmp + fsync + rename) with a sha256 envelope; a corrupt file raises, never loads."""
import hashlib
import json
import os
import re

from .errors import MemoryCapExceeded, MemoryIntegrityError

SCOPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|(?i:bearer)\s+[A-Za-z0-9._-]{20,})")


def redact(text):
    return SECRET_RE.sub("[REDACTED]", text)


class ScopedMemoryStore:
    def __init__(self, root, scope, max_entries=64, max_value_bytes=2048, max_total_bytes=16384, fsync=True):
        if not SCOPE_RE.match(scope or "") or ".." in scope:
            raise ValueError("invalid scope name %r" % (scope,))
        self.root = os.path.abspath(root)
        self.scope = scope
        self.max_entries = max_entries
        self.max_value_bytes = max_value_bytes
        self.max_total_bytes = max_total_bytes
        self.fsync = fsync
        self.entries = {}
        self.redactions = 0
        self.step = 0

    # ---- paths
    @property
    def dir(self):
        return os.path.join(self.root, self.scope)

    @property
    def path(self):
        return os.path.join(self.dir, "checkpoint.json")

    # ---- core API
    def total_bytes(self):
        return sum(len(e["value"].encode("utf-8")) for e in self.entries.values())

    def put(self, key, value, tags=(), pinned=False, step=None, source="agent"):
        if not KEY_RE.match(key or ""):
            raise ValueError("invalid key %r" % (key,))
        if not isinstance(value, str):
            raise TypeError("memory values are strings")
        clean = redact(value)
        if clean != value:
            self.redactions += 1
        size = len(clean.encode("utf-8"))
        if size > self.max_value_bytes:
            raise MemoryCapExceeded("value for %r is %d bytes (cap %d); summarize it first" % (key, size, self.max_value_bytes))
        old = self.entries.get(key)
        new_count = len(self.entries) + (0 if old else 1)
        new_total = self.total_bytes() - (len(old["value"].encode("utf-8")) if old else 0) + size
        if new_count > self.max_entries:
            raise MemoryCapExceeded("entry cap %d reached; delete or compact first" % self.max_entries)
        if new_total > self.max_total_bytes:
            raise MemoryCapExceeded("byte cap %d reached; delete or compact first" % self.max_total_bytes)
        if step is not None:
            self.step = step
        self.entries[key] = {
            "value": clean, "tags": sorted(set(tags)), "pinned": bool(pinned),
            "created_step": old["created_step"] if old else self.step, "updated_step": self.step, "source": source,
        }
        return self.entries[key]

    def get(self, key):
        e = self.entries.get(key)
        return e["value"] if e else None

    def delete(self, key):
        return self.entries.pop(key, None) is not None

    def keys(self):
        return sorted(self.entries)

    def find_by_tag(self, tag):
        return sorted(k for k, e in self.entries.items() if tag in e["tags"])

    def stale(self, current_step, max_age_steps):
        return sorted(k for k, e in self.entries.items()
                      if not e["pinned"] and current_step - e["updated_step"] > max_age_steps)

    def compact(self):
        """Deterministically drop the oldest unpinned entries until under 75% of both caps. Returns removed keys."""
        removed = []
        order = sorted((e["updated_step"], k) for k, e in self.entries.items() if not e["pinned"])
        for _, k in order:
            if len(self.entries) <= self.max_entries * 0.75 and self.total_bytes() <= self.max_total_bytes * 0.75:
                break
            del self.entries[k]
            removed.append(k)
        return removed

    def stats(self):
        return {"entries": len(self.entries), "bytes": self.total_bytes(), "max_entries": self.max_entries,
                "max_total_bytes": self.max_total_bytes, "redactions": self.redactions}

    # ---- persistence
    @staticmethod
    def _digest(body):
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def checkpoint(self, step=None):
        if step is not None:
            self.step = step
        body = {"schema": 1, "scope": self.scope, "step": self.step, "entries": self.entries}
        env = {"body": body, "sha256": self._digest(body)}
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(env, f, sort_keys=True)
            f.flush()
            if self.fsync:
                os.fsync(f.fileno())
        os.replace(tmp, self.path)
        return self.path

    def restore(self):
        """Load this scope's checkpoint. Returns False if none exists; raises MemoryIntegrityError if it is corrupt."""
        if not os.path.exists(self.path):
            return False
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                env = json.load(f)
            body = env["body"]
            ok = env["sha256"] == self._digest(body) and body["scope"] == self.scope and body["schema"] == 1
        except (ValueError, KeyError, TypeError) as exc:
            raise MemoryIntegrityError("unreadable checkpoint: %s" % exc)
        if not ok:
            raise MemoryIntegrityError("checksum or scope mismatch in %s" % self.path)
        self.entries = body["entries"]
        self.step = body["step"]
        return True

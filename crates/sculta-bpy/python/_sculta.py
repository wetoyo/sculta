"""Runtime shared by the bpy modules: loader, kernel channel, warnings. Executed twice: once by the
bootstrap (__name__ == "_sculta_boot"), which installs the other modules and runs the user's script."""
import json
import sys


class Unsupported(NotImplementedError):
    """A Blender feature Sculta has no equivalent for."""


_chan = {}
warnings = []
FINISHED = {"FINISHED"}
CANCELLED = {"CANCELLED"}


def warn(text):
    if text not in warnings:
        warnings.append(text)


def unsupported(what, hint=""):
    raise Unsupported("%s is not supported by Sculta%s" % (what, ": " + hint if hint else ""))


# Mesh commands wait here and go out together, so most mesh work needs no reply.
_queue, _FULL = bytearray(), 1 << 16
kept = []  # stored meshes named in the next request, which must outlive it


def send(command):
    _queue.extend(command)
    if len(_queue) > _FULL:
        flush()


def flush(kind=b"C", last=b""):
    data = _queue + last
    if data:
        # A mesh freed meanwhile may add to the queue, so take out only what is being sent.
        del _queue[:len(data) - len(last)]
        out = _chan["out"]
        out.write(kind + len(data).to_bytes(4, "little") + data)
        out.flush()


def ask(command):
    """Run the queued commands and this question; returns the answer's bytes."""
    flush(b"Q", command)
    inp = _chan["in"]
    head = inp.read(5)
    if len(head) < 5:
        raise SystemExit("sculta closed the connection")
    data = inp.read(int.from_bytes(head[1:], "little"))
    if not head[0]:
        raise RuntimeError(data.decode())
    return data


def call(op, **req):
    req["op"] = op
    flush()
    out = _chan["out"]
    out.write(json.dumps(req).encode() + b"\n")
    out.flush()
    del kept[:]
    line = _chan["in"].readline()
    if not line:
        raise SystemExit("sculta closed the connection")
    r = json.loads(line)
    if "err" in r:
        raise RuntimeError(r["err"])
    return r["ok"]


class _Print:
    """Collects what the script prints; stdout itself carries the protocol."""
    encoding = "utf-8"
    errors = "replace"
    closed = False
    LIMIT = 1 << 20

    def __init__(self):
        self.parts, self.size = [], 0

    def write(self, s):
        if self.size < self.LIMIT:
            self.parts.append(s)
            self.size += len(s)
        return len(s)

    def writelines(self, lines):
        for s in lines:
            self.write(s)

    def flush(self):
        pass

    def isatty(self):
        return False

    def text(self):
        return "".join(self.parts)


def _boot(M):
    import gc
    import os
    import types
    inp, out = sys.stdin.buffer, os.fdopen(os.dup(1), "wb")
    if sys.version_info < (3, 8):
        out.write(json.dumps({"op": "old", "version": sys.version.split()[0]}).encode() + b"\n")
        out.flush()
        return
    # Subprocesses and C code that print must not write into the protocol.
    os.dup2(2, 1)
    out.write(b'{"op":"ready"}\n')
    out.flush()
    sys.stdin = open(os.devnull)
    printed = sys.stdout = sys.stderr = _Print()
    sys.dont_write_bytecode = True

    def finish(payload):
        payload["printed"] = printed.text()
        if "_sculta" in sys.modules:
            sys.modules["_sculta"].flush()
        out.write(json.dumps(payload).encode() + b"\n")
        out.flush()

    main = types.ModuleType("__main__")
    fname = M["file"] or "<blender script>"
    try:
        for name, src in M["modules"]:
            mod = types.ModuleType(name)
            mod.__file__ = "<sculta>/%s.py" % name
            sys.modules[name] = mod
            if name == "_sculta":
                mod._chan = {"in": inp, "out": out}
            exec(compile(src, mod.__file__, "exec"), mod.__dict__)
            if name == "_sculta":
                mod._chan.update({"in": inp, "out": out})
        S, bpy = sys.modules["_sculta"], sys.modules["bpy"]
        bpy._start(M)
        if M["file"]:
            sys.path.insert(0, os.path.dirname(M["file"]))
        sys.argv = ["blender", "--background", "--python", fname] + (["--"] + M["args"] if M["args"] else [])
        main.__dict__.update(bpy=bpy, __file__=fname)
        sys.modules["__main__"] = main
        gc.freeze()  # these modules never become garbage, so do not look through them again
        try:
            exec(compile(M["script"], fname, "exec"), main.__dict__)
        except SystemExit as e:
            if e.code not in (None, 0):
                raise RuntimeError("script exited with %r" % (e.code,))
        finish(dict(bpy._finish(), op="finish", warnings=S.warnings))
    except BaseException as e:
        finish({"op": "error", "error": _describe(e, fname, M["script"])})


def _describe(e, fname, src):
    """One line per script frame, without frames from these modules."""
    import traceback
    lines, kind = src.splitlines(), type(e).__name__
    if isinstance(e, SyntaxError) and e.filename == fname:
        return "line %s: SyntaxError: %s: %s" % (e.lineno, e.msg, (e.text or "").strip())
    frames, where = traceback.extract_tb(e.__traceback__), []
    for f in frames:
        if f.filename == fname:
            code = lines[f.lineno - 1].strip() if 0 < f.lineno <= len(lines) else ""
            where.append("line %d: %s" % (f.lineno, code))
    msg = str(e) if kind == "Unsupported" else "%s: %s" % (kind, e)
    if not where and frames:
        where.append("%s:%d" % (frames[-1].filename, frames[-1].lineno))
    return "\n  ".join([msg] + where[-6:])


if __name__ == "_sculta_boot":
    _boot(M)  # noqa: F821 (set by the bootstrap)

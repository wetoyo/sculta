"""mathutils: Vector, Matrix, Euler, Quaternion, Color, plus the noise / geometry / kdtree parts scripts use."""
import math
import struct
import sys
import types
from math import floor

_AX = {"x": 0, "y": 1, "z": 2, "w": 3}


def _nums(v):
    return list(map(float, v))


_new = object.__new__


def _dot(a, b):
    t = 0.0
    for x, y in zip(a, b):
        t += x * y
    return t


class _Seq:
    __slots__ = ("_v",)

    def __len__(self):
        return len(self._v)

    def __iter__(self):
        return iter(self._v)

    def __getitem__(self, i):
        return tuple(self._v[i]) if isinstance(i, slice) else self._v[i]

    def __setitem__(self, i, val):
        if isinstance(i, slice):
            new = list(self._v)
            new[i] = _nums(val)
            if len(new) != len(self._v):
                raise ValueError("slice assignment changes the size")
            self._v[:] = new
        else:
            self._v[i] = float(val)

    def __eq__(self, o):
        try:
            return len(o) == len(self._v) and all(abs(a - b) < 1e-6 for a, b in zip(self._v, o))
        except TypeError:
            return NotImplemented

    def __ne__(self, o):
        r = self.__eq__(o)
        return r if r is NotImplemented else not r

    __hash__ = None

    def copy(self):
        return type(self)(self._v)

    __copy__ = copy

    def __deepcopy__(self, memo):
        return self.copy()

    def freeze(self):
        return self

    def to_tuple(self, precision=None):
        return tuple(self._v if precision is None else (round(c, precision) for c in self._v))

    def __repr__(self):
        return "%s((%s))" % (type(self).__name__, ", ".join("%.4f" % c for c in self._v))


class Vector(_Seq):
    __slots__ = ()

    def __init__(self, seq=(0.0, 0.0, 0.0)):
        self._v = list(map(float, seq))

    def _set(self, seq):
        """Take over the values, keeping the object."""
        self._v[:] = seq._v if type(seq) is Vector else list(map(float, seq))

    @classmethod
    def Fill(cls, size, fill=0.0):
        return cls([fill] * size)

    def _o(self, o):
        if type(o) is Vector:
            o = o._v
        if len(o) != len(self._v):
            raise ValueError("Vector operation: vectors must have the same dimensions")
        return o

    # Scripts spend most of their time in these few, hence the direct forms.
    def __add__(self, o):
        r = _new(Vector)
        r._v = [a + b for a, b in zip(self._v, self._o(o))]
        return r

    __radd__ = __add__

    def __sub__(self, o):
        r = _new(Vector)
        r._v = [a - b for a, b in zip(self._v, self._o(o))]
        return r

    def __rsub__(self, o):
        return Vector([b - a for a, b in zip(self._v, self._o(o))])

    def __iadd__(self, o):
        self._v[:] = [a + b for a, b in zip(self._v, self._o(o))]
        return self

    def __isub__(self, o):
        self._v[:] = [a - b for a, b in zip(self._v, self._o(o))]
        return self

    def __mul__(self, o):
        if isinstance(o, (int, float)):
            r, v = _new(Vector), self._v
            if len(v) == 3:
                x, y, z = v
                r._v = [x * o, y * o, z * o]
            else:
                r._v = [a * o for a in v]
            return r
        if isinstance(o, Vector):
            return Vector([a * b for a, b in zip(self._v, self._o(o))])
        try:
            return Vector([a * float(o) for a in self._v])
        except TypeError:
            return NotImplemented

    __rmul__ = __mul__

    def __imul__(self, o):
        self._v[:] = (self * o)._v
        return self

    def __truediv__(self, o):
        return Vector([a / o for a in self._v])

    def __itruediv__(self, o):
        self._v[:] = [a / o for a in self._v]
        return self

    def __neg__(self):
        return Vector([-a for a in self._v])

    def __pos__(self):
        return self.copy()

    def __matmul__(self, o):
        if isinstance(o, Matrix):
            return o.transposed() @ self
        return self.dot(o)

    def __lt__(self, o):
        return self.length < Vector(o).length

    def __gt__(self, o):
        return self.length > Vector(o).length

    def dot(self, o):
        t = 0.0
        for a, b in zip(self._v, self._o(o)):
            t += a * b
        return t

    def cross(self, o):
        if len(self._v) == 2:
            return self._v[0] * o[1] - self._v[1] * o[0]
        a, b, c = self._v
        x, y, z = o
        return Vector((b * z - c * y, c * x - a * z, a * y - b * x))

    @property
    def length(self):
        t = 0.0
        for a in self._v:
            t += a * a
        return math.sqrt(t)

    @length.setter
    def length(self, val):
        self._v[:] = [a * val for a in self.normalized()._v]

    magnitude = length

    @property
    def length_squared(self):
        return self.dot(self)

    def normalized(self):
        n = self.length
        return Vector([a / n for a in self._v]) if n > 1e-35 else Vector([0.0] * len(self._v))

    def normalize(self):
        self._v[:] = self.normalized()._v

    def negate(self):
        self._v[:] = [-a for a in self._v]

    def zero(self):
        self._v[:] = [0.0] * len(self._v)

    def angle(self, o, fallback=None):
        d = self.length * Vector(o).length
        if d < 1e-35:
            if fallback is not None:
                return fallback
            raise ValueError("Vector.angle(other): zero length vectors have no valid angle")
        return math.acos(max(-1.0, min(1.0, self.dot(o) / d)))

    def angle_signed(self, o, fallback=None):
        if self.length * Vector(o).length < 1e-35 and fallback is not None:
            return fallback
        return -math.atan2(self._v[0] * o[1] - self._v[1] * o[0], self._v[0] * o[0] + self._v[1] * o[1])

    def lerp(self, o, f):
        return Vector([a + (b - a) * f for a, b in zip(self._v, self._o(o))])

    def slerp(self, o, f, fallback=None):
        w = self.angle(o, 0.0)
        if w < 1e-8:
            return self.lerp(o, f)
        s = math.sin(w)
        return self * (math.sin((1 - f) * w) / s) + Vector(o) * (math.sin(f * w) / s)

    def project(self, o):
        o = Vector(o)
        return o * (self.dot(o) / o.length_squared)

    def reflect(self, mirror):
        n = Vector(mirror).normalized()
        return self - n * (2 * self.dot(n))

    def rotate(self, r):
        self._v[:] = (_to_mat3(r) @ self)._v

    def orthogonal(self):
        x, y, z = self._v
        a = [abs(x), abs(y), abs(z)]
        if a[0] >= a[1] and a[0] >= a[2]:
            return Vector((-y - z, x, x))
        if a[1] >= a[2]:
            return Vector((y, -x - z, y))
        return Vector((z, z, -x - y))

    def rotation_difference(self, o):
        a, b = self.normalized(), Vector(o).normalized()
        d = a.dot(b)
        if d < -0.999999:
            return Quaternion(a.orthogonal(), math.pi)
        c = a.cross(b)
        q = Quaternion((1 + d, *c))
        q.normalize()
        return q

    def to_track_quat(self, track="Z", up="Y"):
        return _track_quat(self, track, up)

    def resized(self, n):
        return Vector((self._v + [0.0] * n)[:n])

    def resize(self, n):
        self._v[:] = (self._v + [0.0] * n)[:n]

    def to_2d(self):
        return self.resized(2)

    def to_3d(self):
        return self.resized(3)

    def to_4d(self):
        return Vector((self._v + [0.0, 0.0, 1.0][len(self._v) - 1:] if len(self._v) < 4 else self._v)[:4])


def _axis_prop(i):
    def get(self):
        try:
            return self._v[i]
        except IndexError:
            raise AttributeError("Vector has no component %d" % i) from None

    def put(self, val):
        self._v[i] = float(val)

    return property(get, put)


for _n, _i in _AX.items():
    setattr(Vector, _n, _axis_prop(_i))


def _swizzle(names):
    idx = [_AX[c] for c in names]

    def get(self):
        return Vector([self._v[i] for i in idx])

    def put(self, val):
        for i, c in zip(idx, _nums(val)):
            self._v[i] = c

    return property(get, put if len(set(idx)) == len(idx) else None)


for _a in "xyz":
    for _b in "xyz":
        setattr(Vector, _a + _b, _swizzle(_a + _b))
        for _c in "xyz":
            setattr(Vector, _a + _b + _c, _swizzle(_a + _b + _c))


class Color(_Seq):
    __slots__ = ()

    def __init__(self, rgb=(0.0, 0.0, 0.0)):
        self._v = _nums(rgb)

    @property
    def hsv(self):
        import colorsys
        return colorsys.rgb_to_hsv(*self._v[:3])

    @hsv.setter
    def hsv(self, val):
        import colorsys
        self._v[:3] = colorsys.hsv_to_rgb(*val)

    def _hsv_set(self, i, val):
        c = list(self.hsv)
        c[i] = val
        self.hsv = c

    h = property(lambda s: s.hsv[0], lambda s, v: s._hsv_set(0, v))
    s = property(lambda s: s.hsv[1], lambda s, v: s._hsv_set(1, v))
    v = property(lambda s: s.hsv[2], lambda s, v: s._hsv_set(2, v))

    def from_srgb_to_scene_linear(self):
        return Color([srgb_to_linear(c) for c in self._v])

    def from_scene_linear_to_srgb(self):
        return Color([linear_to_srgb(c) for c in self._v])

    def __mul__(self, f):
        return Color([c * f for c in self._v])

    def __add__(self, o):
        return Color([a + b for a, b in zip(self._v, o)])


Color.r, Color.g, Color.b = _axis_prop(0), _axis_prop(1), _axis_prop(2)


def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(c):
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


class Euler(_Seq):
    __slots__ = ("order",)

    def __init__(self, angles=(0.0, 0.0, 0.0), order="XYZ"):
        self._v = _nums(angles)
        self.order = order

    def copy(self):
        return Euler(self._v, self.order)

    __copy__ = copy

    def __deepcopy__(self, memo):
        return self.copy()

    def to_matrix(self):
        m = Matrix.Identity(3)
        for ax in self.order:
            m = Matrix.Rotation(self._v[_AX[ax.lower()]], 3, ax) @ m
        return m

    def to_quaternion(self):
        return self.to_matrix().to_quaternion()

    def rotate(self, r):
        self._v[:] = (_to_mat3(r) @ self.to_matrix()).to_euler(self.order)._v

    def rotate_axis(self, axis, angle):
        self._v[:] = (self.to_matrix() @ Matrix.Rotation(angle, 3, axis)).to_euler(self.order)._v

    def zero(self):
        self._v[:] = [0.0, 0.0, 0.0]

    def make_compatible(self, other):
        for i in range(3):
            self._v[i] += 2 * math.pi * round((other[i] - self._v[i]) / (2 * math.pi))


Euler.x, Euler.y, Euler.z = _axis_prop(0), _axis_prop(1), _axis_prop(2)


class Quaternion(_Seq):
    __slots__ = ()

    def __init__(self, seq=(1.0, 0.0, 0.0, 0.0), angle=None):
        if angle is not None:
            ax = Vector(seq).normalized()
            s = math.sin(angle / 2)
            self._v = [math.cos(angle / 2), ax[0] * s, ax[1] * s, ax[2] * s]
        elif len(seq) == 3:
            v = Vector(seq)
            self._v = Quaternion(v, v.length)._v if v.length else [1.0, 0.0, 0.0, 0.0]
        else:
            self._v = _nums(seq)

    w, x, y, z = (_axis_prop(i) for i in range(4))

    @property
    def axis(self):
        q = self.normalized()
        v = Vector(q._v[1:])
        return v.normalized() if v.length > 1e-9 else Vector((1, 0, 0))

    @property
    def angle(self):
        return 2 * math.acos(max(-1.0, min(1.0, self.normalized()._v[0])))

    def to_axis_angle(self):
        return self.axis, self.angle

    @property
    def magnitude(self):
        return math.sqrt(sum(c * c for c in self._v))

    def normalized(self):
        n = self.magnitude or 1.0
        return Quaternion([c / n for c in self._v])

    def normalize(self):
        self._v[:] = self.normalized()._v

    def conjugated(self):
        w, x, y, z = self._v
        return Quaternion((w, -x, -y, -z))

    def inverted(self):
        n = sum(c * c for c in self._v) or 1.0
        return Quaternion([c / n for c in self.conjugated()])

    def invert(self):
        self._v[:] = self.inverted()._v

    def identity(self):
        self._v[:] = [1.0, 0.0, 0.0, 0.0]

    def dot(self, o):
        return sum(a * b for a, b in zip(self._v, o))

    def __matmul__(self, o):
        if isinstance(o, Quaternion):
            a, b, c, d = self._v
            e, f, g, h = o._v
            return Quaternion((a * e - b * f - c * g - d * h, a * f + b * e + c * h - d * g,
                               a * g - b * h + c * e + d * f, a * h + b * g - c * f + d * e))
        return self.to_matrix() @ Vector(o)

    def __mul__(self, f):
        return Quaternion([c * f for c in self._v])

    __rmul__ = __mul__

    def __neg__(self):
        return Quaternion([-c for c in self._v])

    def slerp(self, o, f):
        d = self.dot(o)
        b = o._v if d >= 0 else [-c for c in o._v]
        w = math.acos(min(1.0, abs(d)))
        if w < 1e-7:
            return Quaternion([p + (q - p) * f for p, q in zip(self._v, b)]).normalized()
        s = math.sin(w)
        return Quaternion([(p * math.sin((1 - f) * w) + q * math.sin(f * w)) / s for p, q in zip(self._v, b)])

    def rotation_difference(self, o):
        return self.inverted() @ o

    def rotate(self, r):
        self._v[:] = (_to_mat3(r).to_quaternion() @ self)._v

    def to_matrix(self):
        w, x, y, z = self.normalized()._v
        return Matrix(((1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)),
                       (2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)),
                       (2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y))))

    def to_euler(self, order="XYZ", compat=None):
        return self.to_matrix().to_euler(order, compat)


class _Row(Vector):
    """A matrix row: writes go through to the matrix."""
    __slots__ = ()

    def __init__(self, store):
        self._v = store

    def copy(self):
        return Vector(self._v)

    __copy__ = copy


class _Live(list):
    """Numbers that belong to something else, which is told when they change."""
    __slots__ = ("_changed",)

    def __init__(self, vals, changed):
        list.__init__(self, vals)
        self._changed = changed

    def __setitem__(self, k, val):
        list.__setitem__(self, k, val)
        self._changed()


class _LiveRows(_Live):
    __slots__ = ()

    def __init__(self, rows, changed):
        _Live.__init__(self, [_Live(r, changed) for r in rows], changed)

    def __setitem__(self, k, val):
        list.__setitem__(self, k, [_Live(r, self._changed) for r in val] if isinstance(k, slice)
                         else _Live(val, self._changed))
        self._changed()


def _live_vector(vals, put):
    """Vector that hands its values to `put` whenever they change."""
    v = _new(Vector)
    v._v = _Live(vals, lambda: put(v._v))
    return v


class _Cols:
    """Matrix.col"""
    __slots__ = ("_of",)

    def __init__(self, m):
        self._of = m

    def __len__(self):
        return len(self._of._m[0])

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[k] for k in range(len(self))[i]]
        return _live_vector([r[i] for r in self._of._m], lambda vals: self.__setitem__(i, vals))

    def __setitem__(self, i, vals):
        for r, x in zip(self._of._m, _nums(vals)):
            r[i] = x


class Matrix:
    __slots__ = ("_m",)

    def __init__(self, rows=None):
        self._m = [_nums(r) for r in rows] if rows is not None else Matrix.Identity(4)._m

    @classmethod
    def Identity(cls, n):
        return cls([[float(i == j) for j in range(n)] for i in range(n)])

    @classmethod
    def Translation(cls, v):
        m = cls.Identity(4)
        for i in range(3):
            m._m[i][3] = float(v[i])
        return m

    @classmethod
    def Diagonal(cls, v):
        return cls([[float(v[i]) if i == j else 0.0 for j in range(len(v))] for i in range(len(v))])

    @classmethod
    def Rotation(cls, angle, size, axis=None):
        c, s = math.cos(angle), math.sin(angle)
        if size == 2:
            return cls(((c, -s), (s, c)))
        if isinstance(axis, str):
            axis = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}[axis.upper()]
        x, y, z = Vector(axis).normalized()
        t = 1 - c
        m = cls(((t * x * x + c, t * x * y - s * z, t * x * z + s * y),
                 (t * x * y + s * z, t * y * y + c, t * y * z - s * x),
                 (t * x * z - s * y, t * y * z + s * x, t * z * z + c)))
        return m.to_4x4() if size == 4 else m

    @classmethod
    def Scale(cls, factor, size, axis=None):
        m = cls.Identity(size)
        n = min(size, 3)
        if axis is None:
            for i in range(n):
                m._m[i][i] = float(factor)
        else:
            a = Vector(axis).normalized()
            for i in range(n):
                for j in range(n):
                    m._m[i][j] += (factor - 1) * a[i] * a[j]
        return m

    @classmethod
    def LocRotScale(cls, loc, rot, scale):
        r = _to_mat3(rot) if rot is not None else cls.Identity(3)
        m = r.to_4x4()
        for i in range(3):
            for j in range(3):
                m._m[i][j] *= 1.0 if scale is None else scale[j]
            m._m[i][3] = 0.0 if loc is None else float(loc[i])
        return m

    def __len__(self):
        return len(self._m)

    def __iter__(self):
        return (_Row(r) for r in self._m)

    def __getitem__(self, i):
        return [_Row(r) for r in self._m[i]] if isinstance(i, slice) else _Row(self._m[i])

    def __setitem__(self, i, row):
        self._m[i] = _nums(row)

    def __eq__(self, o):
        return isinstance(o, Matrix) and len(o) == len(self) and all(
            _Row(a) == _Row(b) for a, b in zip(self._m, o._m))

    __hash__ = None

    def __repr__(self):
        return "Matrix((%s))" % ", ".join("(%s)" % ", ".join("%.4f" % c for c in r) for r in self._m)

    def copy(self):
        return Matrix(self._m)

    __copy__ = copy

    def __deepcopy__(self, memo):
        return self.copy()

    def freeze(self):
        return self

    row = property(lambda s: list(s))
    col = property(_Cols)

    def _tell(self, changed):
        """Call `changed` with this matrix after every edit to it."""
        self._m = _LiveRows(self._m, lambda: changed(self))
        return self

    @property
    def translation(self):
        return _live_vector([r[3] for r in self._m[:3]], lambda v: setattr(self, "translation", v))

    @translation.setter
    def translation(self, v):
        for i in range(3):
            self._m[i][3] = float(v[i])

    def __matmul__(self, o):
        if isinstance(o, Matrix):
            m = _new(Matrix)
            cols, m._m = list(zip(*o._m)), []
            if len(cols) == 4 and len(o._m) == 4 and len(self._m[0]) == 4:
                for a, b, c, d in self._m:
                    m._m.append([0.0 + a * e + b * f + c * g + d * h for e, f, g, h in cols])
            else:
                for r in self._m:
                    m._m.append([_dot(r, c) for c in cols])
            return m
        v = o._v if type(o) is Vector else list(o)
        if len(self._m) == 4 and len(v) == 3:
            x, y, z = v
            return Vector([r[0] * x + r[1] * y + r[2] * z + r[3] for r in self._m[:3]])
        if len(v) != len(self._m[0]):
            raise ValueError("Matrix multiplication: size mismatch")
        return Vector([_dot(r, v) for r in self._m])

    def __mul__(self, f):
        if isinstance(f, Matrix):
            return Matrix([[a * b for a, b in zip(r, q)] for r, q in zip(self._m, f._m)])
        return Matrix([[a * f for a in r] for r in self._m])

    __rmul__ = __mul__

    def __add__(self, o):
        return Matrix([[a + b for a, b in zip(r, q)] for r, q in zip(self._m, o._m)])

    def __sub__(self, o):
        return Matrix([[a - b for a, b in zip(r, q)] for r, q in zip(self._m, o._m)])

    def transposed(self):
        return Matrix(list(zip(*self._m)))

    def transpose(self):
        self._m[:] = self.transposed()._m

    def determinant(self):
        m, det = [r[:] for r in self._m], 1.0
        n = len(m)
        for c in range(n):
            p = max(range(c, n), key=lambda r: abs(m[r][c]))
            if abs(m[p][c]) < 1e-300:
                return 0.0
            if p != c:
                m[c], m[p] = m[p], m[c]
                det = -det
            det *= m[c][c]
            for r in range(c + 1, n):
                f = m[r][c] / m[c][c]
                m[r] = [a - f * b for a, b in zip(m[r], m[c])]
        return det

    def inverted(self, fallback=None):
        n = len(self._m)
        m = [r[:] + [float(i == j) for j in range(n)] for i, r in enumerate(self._m)]
        for c in range(n):
            p = max(range(c, n), key=lambda r: abs(m[r][c]))
            if abs(m[p][c]) < 1e-14:
                if fallback is not None:
                    return fallback
                raise ValueError("Matrix.invert(ed): matrix does not have an inverse")
            m[c], m[p] = m[p], m[c]
            d = m[c][c]
            m[c] = [a / d for a in m[c]]
            for r in range(n):
                if r != c and m[r][c]:
                    f = m[r][c]
                    m[r] = [a - f * b for a, b in zip(m[r], m[c])]
        return Matrix([r[n:] for r in m])

    def inverted_safe(self):
        return self.inverted(Matrix.Identity(len(self._m)))

    def invert(self, fallback=None):
        self._m[:] = self.inverted(fallback)._m

    def identity(self):
        self._m[:] = Matrix.Identity(len(self._m))._m

    def to_3x3(self):
        return Matrix([r[:3] for r in self._m[:3]])

    def to_4x4(self):
        return Matrix([[self._m[i][j] if i < len(self._m) and j < len(self._m[0]) else float(i == j)
                        for j in range(4)] for i in range(4)])

    def to_translation(self):
        return Vector([r[3] for r in self._m[:3]])

    def to_scale(self):
        s = [Vector(c[:3]).length for c in list(zip(*self._m))[:3]]
        return Vector([-c for c in s] if self.to_3x3().determinant() < 0 else s)

    def normalized(self):
        s = self.to_scale()
        out = self.copy()
        for i in range(3):
            for j in range(3):
                out._m[i][j] = self._m[i][j] / s[j] if s[j] else float(i == j)
        return out

    def to_quaternion(self):
        m = self.normalized()._m
        t = m[0][0] + m[1][1] + m[2][2]
        if t > 0:
            s = math.sqrt(t + 1) * 2
            q = (s / 4, (m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s)
        else:
            i = max(range(3), key=lambda k: m[k][k])
            j, k = (i + 1) % 3, (i + 2) % 3
            s = math.sqrt(max(0.0, 1 + m[i][i] - m[j][j] - m[k][k])) * 2
            q = [0.0] * 4
            q[0] = (m[k][j] - m[j][k]) / s
            q[i + 1] = s / 4
            q[j + 1] = (m[j][i] + m[i][j]) / s
            q[k + 1] = (m[k][i] + m[i][k]) / s
        return Quaternion(q).normalized()

    def to_euler(self, order="XYZ", compat=None):
        m = self.normalized()._m
        i, j, k = (_AX[c.lower()] for c in order)
        sign = 1.0 if (j - i) % 3 == 1 else -1.0
        cy = math.hypot(m[i][i], m[j][i])
        e = [0.0, 0.0, 0.0]
        if cy > 1e-6:
            e[i] = math.atan2(sign * m[k][j], m[k][k])
            e[j] = math.atan2(-sign * m[k][i], cy)
            e[k] = math.atan2(sign * m[j][i], m[i][i])
        else:
            e[i] = math.atan2(-sign * m[j][k], m[j][j])
            e[j] = math.atan2(-sign * m[k][i], cy)
        out = Euler(e, order)
        if compat is not None:
            out.make_compatible(compat)
        return out

    def decompose(self):
        return self.to_translation(), self.to_quaternion(), self.to_scale()

    @property
    def is_negative(self):
        return self.to_3x3().determinant() < 0


def _to_mat3(r):
    if isinstance(r, Matrix):
        return r.to_3x3()
    if isinstance(r, (Euler, Quaternion)):
        return r.to_matrix()
    return Quaternion(r).to_matrix() if len(r) == 4 else Euler(r).to_matrix()


def _f32(x):
    return struct.unpack("f", struct.pack("f", x))[0]


def _track_quat(vec, track, up):
    """Rotation that points local `track` along `vec` with local `up` towards world Z."""
    t = track.replace("TRACK_", "").replace("NEGATIVE_", "-")
    ti, ts = _AX[t[-1].lower()], (-1.0 if t.startswith("-") else 1.0)
    ui = _AX[up.replace("UP_", "")[-1].lower()]
    if ti == ui:
        raise ValueError("Can't have the same axis for track and up")
    # Blender's own construction: swing the axis over, then roll about the vector.
    d = Vector(vec).normalized()
    if d.length < 0.5:
        return Quaternion()
    x, y, z = d * ts
    nor = [[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]][ti]
    if abs(nor[0]) + abs(nor[1]) + abs(nor[2]) < 1e-4:
        nor[(ti + 1) % 3] = 1.0  # signed zeros in the others matter below
    # Single precision decides which way a half or quarter turn rolls.
    half = _f32(math.acos(max(-1.0, min(1.0, (x, y, z)[ti])))) / 2
    n = math.sqrt(sum(c * c for c in nor))
    q = Quaternion((_f32(math.cos(half)), *(_f32(c / n * _f32(math.sin(half))) for c in nor)))
    w, i, j, k = q
    f = [2 * (i * k + w * j), 2 * (j * k - w * i), 1 - 2 * (i * i + j * j)]
    a = {(0, 1): lambda: 0.5 * math.atan2(f[2], f[1]), (0, 2): lambda: -0.5 * math.atan2(f[1], f[2]),
         (1, 0): lambda: -0.5 * math.atan2(f[2], f[0]), (1, 2): lambda: 0.5 * math.atan2(f[0], f[2]),
         (2, 0): lambda: 0.5 * math.atan2(-f[1], -f[0]), (2, 1): lambda: -0.5 * math.atan2(-f[0], -f[1])}[ti, ui]()
    return Quaternion((math.cos(a), *(c * math.sin(a) for c in (x, y, z)))) @ q


# --- mathutils.noise: deterministic gradient noise. Values differ from Blender's tables. ---
def _hash(x, y, z):
    h = (x * 374761393 + y * 668265263 + z * 2147483647) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return h ^ (h >> 16)


def _grad(h, x, y, z):
    h &= 15
    u = x if h < 8 else y
    v = y if h < 4 else (x if h in (12, 14) else z)
    return (u if h & 1 == 0 else -u) + (v if h & 2 == 0 else -v)


_SLOPES = [tuple(_grad(h, *axis) for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))) for h in range(16)]
_cells = {}  # lattice cell -> gradient at each of its corners


def _perlin(p):
    x, y, z = p if len(p) == 3 else (list(p) + [0.0, 0.0])[:3]
    X, Y, Z = floor(x), floor(y), floor(z)
    x, y, z = x - X, y - Y, z - Z
    cell = _cells.get((X, Y, Z))
    if cell is None:
        if len(_cells) > 50_000:
            _cells.clear()
        cell = _cells[X, Y, Z] = [_SLOPES[_hash(X + i, Y + j, Z + k) & 15]
                                  for k in (0, 1) for j in (0, 1) for i in (0, 1)]
    ((ax, ay, az), (bx, by, bz), (cx, cy, cz), (dx, dy, dz),
     (ex, ey, ez), (fx, fy, fz), (gx, gy, gz), (hx, hy, hz)) = cell
    u, v, w = x * x * x * (x * (x * 6 - 15) + 10), y * y * y * (y * (y * 6 - 15) + 10), z * z * z * (z * (z * 6 - 15) + 10)
    i, j, k = x - 1, y - 1, z - 1
    # Mix the corners along x, then y, then z.
    a, c = ax * x + ay * y + az * z, cx * x + cy * j + cz * z
    e, g = ex * x + ey * y + ez * k, gx * x + gy * j + gz * k
    a += (bx * i + by * y + bz * z - a) * u
    c += (dx * i + dy * j + dz * z - c) * u
    e += (fx * i + fy * y + fz * k - e) * u
    g += (hx * i + hy * j + hz * k - g) * u
    a += (c - a) * v
    e += (g - e) * v
    return a + (e - a) * w


noise = types.ModuleType("mathutils.noise")


def _fbm(pos, H, lacunarity, octaves, noise_basis="PERLIN_ORIGINAL"):
    val, amp, p = 0.0, 1.0, Vector(pos)
    for _ in range(max(1, int(octaves))):
        val += _perlin(p) * amp
        amp *= lacunarity ** -H
        p = p * lacunarity
    return val


def _turbulence(pos, octaves, hard, noise_basis="PERLIN_ORIGINAL", amplitude_scale=0.5, frequency_scale=2.0):
    val, amp, p = 0.0, 1.0, Vector(pos)
    for _ in range(max(1, int(octaves))):
        n = _perlin(p)
        val += (abs(n) if hard else n) * amp
        amp *= amplitude_scale
        p = p * frequency_scale
    return val




import random as _random  # noqa: E402

_rng = _random.Random(0)
noise.noise = lambda position, noise_basis="PERLIN_ORIGINAL": _perlin(position)
noise.noise_vector = lambda position, noise_basis="PERLIN_ORIGINAL": Vector(
    [_perlin(Vector(position) + Vector((o, o * 1.7, o * 2.3))) for o in (0.0, 31.4, 71.9)])
noise.fractal = _fbm
noise.multi_fractal = lambda pos, H, lac, octaves, noise_basis="": 1.0 + _fbm(pos, H, lac, octaves)
noise.hetero_terrain = lambda pos, H, lac, octaves, offset, noise_basis="": offset + _fbm(pos, H, lac, octaves)
noise.ridged_multi_fractal = lambda pos, H, lac, octaves, offset, gain, noise_basis="": (
    offset - abs(_fbm(pos, H, lac, octaves))) ** 2
noise.turbulence = _turbulence
noise.cell = lambda p: _hash(*(math.floor(c) for c in p)) / 0xFFFFFFFF
noise.seed_set = lambda seed: _rng.seed(seed)
noise.random = _rng.random


def _random_unit_vector(size=3):
    while True:
        v = Vector([_rng.uniform(-1, 1) for _ in range(size)])
        if 0.01 < v.length <= 1:
            return v.normalized()


noise.random_unit_vector = _random_unit_vector
noise.random_vector = _random_unit_vector

geometry = types.ModuleType("mathutils.geometry")


def _normal(*pts):
    pts = pts[0] if len(pts) == 1 else pts
    n = Vector((0, 0, 0))
    for i, a in enumerate(pts):
        b = pts[(i + 1) % len(pts)]
        n += Vector(((a[1] - b[1]) * (a[2] + b[2]), (a[2] - b[2]) * (a[0] + b[0]), (a[0] - b[0]) * (a[1] + b[1])))
    return n.normalized()


def _intersect_line_plane(a, b, co, no, no_flip=False):
    a, d = Vector(a), Vector(b) - Vector(a)
    den = d.dot(no)
    return None if abs(den) < 1e-12 else a + d * ((Vector(co) - a).dot(no) / den)


def _intersect_point_line(p, a, b):
    a, d = Vector(a), Vector(b) - Vector(a)
    t = (Vector(p) - a).dot(d) / (d.length_squared or 1.0)
    return a + d * t, t


def _interpolate_bezier(k1, h1, h2, k2, resolution):
    k1, h1, h2, k2 = map(Vector, (k1, h1, h2, k2))
    out = []
    for i in range(resolution):
        t = i / (resolution - 1)
        s = 1 - t
        out.append(k1 * s ** 3 + h1 * (3 * s * s * t) + h2 * (3 * s * t * t) + k2 * t ** 3)
    return out


def _tri_area(a, b, c):
    a = Vector(a).to_3d()
    return (Vector(b).to_3d() - a).cross(Vector(c).to_3d() - a).length / 2


geometry.normal = _normal
geometry.intersect_line_plane = _intersect_line_plane
geometry.intersect_point_line = _intersect_point_line
geometry.interpolate_bezier = _interpolate_bezier
geometry.area_tri = _tri_area
geometry.distance_point_to_plane = lambda p, co, no: (Vector(p) - Vector(co)).dot(Vector(no).normalized())

kdtree = types.ModuleType("mathutils.kdtree")


class KDTree:
    def __init__(self, size):
        self._p = []

    def insert(self, co, index):
        self._p.append((Vector(co), index))

    def balance(self):
        pass

    def find_n(self, co, n):
        co = Vector(co)
        return sorted(((p, i, (p - co).length) for p, i in self._p), key=lambda r: r[2])[:n]

    def find(self, co, filter=None):
        best = [r for r in self.find_n(co, len(self._p)) if filter is None or filter(r[1])]
        return best[0] if best else (None, None, None)

    def find_range(self, co, radius):
        return [r for r in self.find_n(co, len(self._p)) if r[2] <= radius]


kdtree.KDTree = KDTree
for _m in (noise, geometry, kdtree):
    sys.modules[_m.__name__] = _m

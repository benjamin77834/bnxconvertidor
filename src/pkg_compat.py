"""Acceso a `packaging` (Version, SpecifierSet, Requirement, Marker) con respaldo SOLO stdlib.

Orden: 1) `packaging`, 2) `pip._vendor.packaging`, 3) la implementacion minima de este archivo
(PEP 440 / PEP 508 / PEP 503), para un Python sin `packaging` ni `pip` (p.ej. python3 de sistema en
un RHEL 8 sin internet). Con BNX_SIN_PACKAGING=1 se fuerza el respaldo (pruebas).

El respaldo cubre: requisitos `nombre[extras] op version, ... ; marker`, operadores
==, !=, <=, >=, <, >, ~=, === y `==x.*`, versiones PEP 440 (pre/post/dev/local/epoch) y markers con
and/or/parentesis, in/not in y comparaciones. NO cubre requisitos por URL (`nombre @ url`): eso
lanza NoSoportado con un mensaje en espanol que dice que hacer.

Compatible con Python 3.8 (corre en el servidor del banco)."""
import os
import platform
import re
import sys

MENSAJE_AYUDA = (
    "Este Python no tiene 'packaging' ni 'pip' y el requisito %r no lo resuelve el respaldo interno "
    "(%s). Usa el Python del portal (.venv/bin/python, el que crea setup.sh), o consigue pip sin "
    "internet: `python3 -m ensurepip --user` (en RHEL tambien: instalar el paquete python3.11-pip)."
)


class NoSoportado(Exception):
    """Requisito que el respaldo sin `packaging` no sabe resolver (mensaje en espanol)."""


def _no_soportado(texto, motivo):
    return NoSoportado(MENSAJE_AYUDA % (texto, motivo))


class InvalidVersion(ValueError):
    pass


class InvalidSpecifier(ValueError):
    pass


class InvalidRequirement(ValueError):
    pass


class InvalidMarker(ValueError):
    pass


class UndefinedEnvironmentName(ValueError):
    pass


# ------------------------------------------------------------------ Version (PEP 440)
_VERSION_RE = re.compile(
    r"^\s*v?(?:(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?P<pre>[-_\.]?(?P<pre_l>alpha|a|beta|b|preview|pre|c|rc)[-_\.]?(?P<pre_n>[0-9]+)?)?"
    r"(?P<post>(?:-(?P<post_n1>[0-9]+))|(?:[-_\.]?(?P<post_l>post|rev|r)[-_\.]?(?P<post_n2>[0-9]+)?))?"
    r"(?P<dev>[-_\.]?(?P<dev_l>dev)[-_\.]?(?P<dev_n>[0-9]+)?)?)"
    r"(?:\+(?P<local>[a-z0-9]+(?:[-_\.][a-z0-9]+)*))?\s*$", re.I)
_PRE_RANK = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "rc": 2, "pre": 2, "preview": 2}


class Version(object):
    def __init__(self, texto):
        m = _VERSION_RE.match(str(texto))
        if not m:
            raise InvalidVersion("Invalid version: %r" % (texto,))
        self.epoch = int(m.group("epoch") or 0)
        self.release = tuple(int(x) for x in m.group("release").split("."))
        self.pre = None
        if m.group("pre_l"):
            self.pre = (_PRE_RANK[m.group("pre_l").lower()], int(m.group("pre_n") or 0))
        self.post = None
        if m.group("post_n1") is not None:
            self.post = int(m.group("post_n1"))
        elif m.group("post_l"):
            self.post = int(m.group("post_n2") or 0)
        self.dev = int(m.group("dev_n") or 0) if m.group("dev_l") else None
        self.local = (tuple(int(p) if p.isdigit() else p.lower()
                            for p in re.split(r"[-_\.]", m.group("local"))) if m.group("local") else None)
        self._texto = str(texto).strip()

    def _clave(self, con_local=True):
        rel = list(self.release)
        while len(rel) > 1 and rel[-1] == 0:
            rel.pop()
        if self.pre is None and self.post is None and self.dev is not None:
            pre = (-1,)
        elif self.pre is None:
            pre = (1,)
        else:
            pre = (0,) + self.pre
        post = (-1,) if self.post is None else (0, self.post)
        dev = (1,) if self.dev is None else (0, self.dev)
        if self.local is None or not con_local:
            local = (0,)
        else:
            local = (1,) + tuple((1, p, "") if isinstance(p, int) else (0, 0, p) for p in self.local)
        return (self.epoch, tuple(rel), pre, post, dev, local)

    @property
    def is_prerelease(self):
        return self.pre is not None or self.dev is not None

    @property
    def is_postrelease(self):
        return self.post is not None

    def _base(self):
        return self._clave()[:2]

    @property
    def public(self):
        return str(self).split("+")[0]

    @property
    def base_version(self):
        return "%s%s" % ("%d!" % self.epoch if self.epoch else "", ".".join(str(x) for x in self.release))

    def __str__(self):
        s = "%s%s" % ("%d!" % self.epoch if self.epoch else "", ".".join(str(x) for x in self.release))
        if self.pre is not None:
            s += ("a", "b", "rc")[self.pre[0]] + str(self.pre[1])
        if self.post is not None:
            s += ".post%d" % self.post
        if self.dev is not None:
            s += ".dev%d" % self.dev
        if self.local is not None:
            s += "+" + ".".join(str(p) for p in self.local)
        return s

    def __repr__(self):
        return "<Version('%s')>" % self

    def __hash__(self):
        return hash(self._clave())

    def _otro(self, otro):
        return otro if isinstance(otro, Version) else None

    def __eq__(self, otro):
        return isinstance(otro, Version) and self._clave() == otro._clave()

    def __ne__(self, otro):
        return not self == otro

    def __lt__(self, otro):
        return self._clave() < otro._clave()

    def __le__(self, otro):
        return self._clave() <= otro._clave()

    def __gt__(self, otro):
        return self._clave() > otro._clave()

    def __ge__(self, otro):
        return self._clave() >= otro._clave()


# ------------------------------------------------------------------ Specifier / SpecifierSet
_SPEC_RE = re.compile(r"^\s*(===|==|~=|!=|<=|>=|<|>)\s*([^\s,;]+)\s*$")


def _sin_local(v):
    return Version(v.public)


class Specifier(object):
    def __init__(self, texto):
        m = _SPEC_RE.match(str(texto))
        if not m:
            raise InvalidSpecifier("Invalid specifier: %r" % (texto,))
        self.operator, self.version = m.group(1), m.group(2)
        self._wild = False
        if self.operator == "===":
            self._v = None
            return
        ver = self.version
        if ver.endswith(".*"):
            if self.operator not in ("==", "!="):
                raise InvalidSpecifier("Invalid specifier: %r" % (texto,))
            self._wild = True
            ver = ver[:-2]
        try:
            self._v = Version(ver)
        except InvalidVersion:
            raise InvalidSpecifier("Invalid specifier: %r" % (texto,))
        if self._wild and (self._v.local is not None):
            raise InvalidSpecifier("Invalid specifier: %r" % (texto,))
        if self.operator == "~=" and len(self._v.release) < 2:
            raise InvalidSpecifier("Invalid specifier: %r" % (texto,))

    def __str__(self):
        return self.operator + self.version

    def __repr__(self):
        return "<Specifier('%s')>" % self

    def __hash__(self):
        return hash(str(self))

    def __eq__(self, otro):
        return isinstance(otro, Specifier) and str(self) == str(otro)

    @property
    def prereleases(self):
        if self.operator in ("==", ">=", "<=", "~=", "===", ">", "<"):
            if self.operator == "===" or self._v is None:
                return False
            return self._v.is_prerelease
        return False

    def _prefijo(self, v):
        """v empieza por la version del comodin (== x.y.*), con epoch."""
        a = self._v
        if v.epoch != a.epoch:
            return False
        n = len(a.release)
        rel = v.release + (0,) * max(0, n - len(v.release))
        return rel[:n] == a.release

    def _cumple(self, v):
        op, a = self.operator, self._v
        if op == "===":
            return str(v).lower() == self.version.lower()
        if op in ("==", "!="):
            if self._wild:
                r = self._prefijo(v)
            else:
                r = (v == a) if a.local is not None else (_sin_local(v) == a)
            return r if op == "==" else not r
        if op == "~=":
            pref = Specifier("==" + ".".join(str(x) for x in a.release[:-1]) + ".*")
            return self._cmp(">=", v, a) and pref._prefijo(v)
        return self._cmp(op, v, a)

    @staticmethod
    def _cmp(op, v, a):
        vv = _sin_local(v)
        if op == "<=":
            return vv <= _sin_local(a)
        if op == ">=":
            return vv >= _sin_local(a)
        if op == "<":
            if not vv < a:
                return False
            if not a.is_prerelease and vv.is_prerelease and vv._base() == a._base():
                return False
            return True
        if op == ">":
            if not vv > a:
                return False
            if not a.is_postrelease and vv.is_postrelease and vv._base() == a._base():
                return False
            if v.local is not None and vv._base() == a._base():
                return False
            return True
        return False

    def contains(self, item, prereleases=None):
        v = item if isinstance(item, Version) else Version(item)
        if prereleases is None:
            prereleases = self.prereleases
        if v.is_prerelease and not prereleases:
            return False
        return self._cumple(v)

    __contains__ = contains


class SpecifierSet(object):
    def __init__(self, texto="", prereleases=None):
        self._specs = []
        for parte in str(texto or "").split(","):
            if parte.strip():
                self._specs.append(Specifier(parte))
            elif str(texto or "").strip():
                raise InvalidSpecifier("Invalid specifier: %r" % (texto,))
        self._pre = prereleases

    def __str__(self):
        return ",".join(sorted(str(s) for s in self._specs))

    def __repr__(self):
        return "<SpecifierSet('%s')>" % self

    def __len__(self):
        return len(self._specs)

    def __iter__(self):
        return iter(self._specs)

    def __hash__(self):
        return hash(str(self))

    def __eq__(self, otro):
        return isinstance(otro, SpecifierSet) and str(self) == str(otro)

    @property
    def prereleases(self):
        if self._pre is not None:
            return self._pre
        if not self._specs:
            return None
        return any(s.prereleases for s in self._specs)

    def contains(self, item, prereleases=None):
        v = item if isinstance(item, Version) else Version(item)
        if prereleases is None:
            prereleases = self.prereleases
        if not prereleases and v.is_prerelease:
            return False
        return all(s._cumple(v) for s in self._specs)

    __contains__ = contains


# ------------------------------------------------------------------ Marker (PEP 508)
_VARIABLES = {
    "python_version", "python_full_version", "os_name", "sys_platform", "platform_release",
    "platform_system", "platform_version", "platform_machine", "platform_python_implementation",
    "implementation_name", "implementation_version", "extra",
}
_ALIAS = {"os.name": "os_name", "sys.platform": "sys_platform", "platform.version": "platform_version",
          "platform.machine": "platform_machine", "platform.python_implementation":
          "platform_python_implementation", "python_implementation": "platform_python_implementation"}
_TOKEN_RE = re.compile(
    r"\s*(?:(?P<par>[()])|(?P<op>===|==|~=|!=|<=|>=|<|>)|(?P<str>\"[^\"]*\"|'[^']*')"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_.]*))")


def _tokens(texto):
    pos, out = 0, []
    texto = texto.rstrip()
    while pos < len(texto):
        m = _TOKEN_RE.match(texto, pos)
        if not m:
            raise InvalidMarker("Marker invalido: %r" % texto)
        pos = m.end()
        if m.group("par"):
            out.append(("par", m.group("par")))
        elif m.group("op"):
            out.append(("op", m.group("op")))
        elif m.group("str") is not None:
            out.append(("str", m.group("str")[1:-1]))
        else:
            w = m.group("word")
            if w in ("and", "or", "in"):
                out.append((w, w))
            elif w == "not":
                out.append(("not", w))
            else:
                w = _ALIAS.get(w, w)
                if w not in _VARIABLES:
                    raise InvalidMarker("Variable de marker desconocida: %r" % w)
                out.append(("var", w))
    return out


def _entorno_host():
    impl = sys.implementation
    ver = getattr(impl, "version", sys.version_info)
    iv = "%d.%d.%d" % (ver.major, ver.minor, ver.micro)
    return {
        "implementation_name": impl.name, "implementation_version": iv,
        "os_name": os.name, "platform_machine": platform.machine(),
        "platform_release": platform.release(), "platform_system": platform.system(),
        "platform_version": platform.version(), "python_full_version": platform.python_version(),
        "platform_python_implementation": platform.python_implementation(),
        "python_version": ".".join(platform.python_version_tuple()[:2]), "sys_platform": sys.platform,
        "extra": "",
    }


def _norm_extra(s):
    return re.sub(r"[-_.]+", "-", str(s)).lower()


def _eval_op(lhs, op, rhs):
    if op in ("in", "not in"):
        return (lhs in rhs) if op == "in" else (lhs not in rhs)
    try:
        spec = Specifier(op + rhs)
    except InvalidSpecifier:
        pass
    else:
        try:
            return spec.contains(lhs, prereleases=True)
        except InvalidVersion:
            pass
    return {"==": lambda a, b: a == b, "!=": lambda a, b: a != b, "<": lambda a, b: a < b,
            "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
            "===": lambda a, b: a == b}.get(op, lambda a, b: False)(lhs, rhs)


class Marker(object):
    def __init__(self, texto):
        self._texto = str(texto).strip()
        self._tok = _tokens(self._texto)
        self._pos = 0
        self._arbol = self._or()
        if self._pos != len(self._tok):
            raise InvalidMarker("Marker invalido: %r" % self._texto)

    def __str__(self):
        return self._texto

    def __repr__(self):
        return "<Marker('%s')>" % self

    def _sig(self):
        return self._tok[self._pos] if self._pos < len(self._tok) else (None, None)

    def _tomar(self, tipo=None):
        t = self._sig()
        if t[0] is None or (tipo and t[0] != tipo):
            raise InvalidMarker("Marker invalido: %r" % self._texto)
        self._pos += 1
        return t

    def _or(self):
        n = [self._and()]
        while self._sig()[0] == "or":
            self._pos += 1
            n.append(self._and())
        return ("or", n) if len(n) > 1 else n[0]

    def _and(self):
        n = [self._atomo()]
        while self._sig()[0] == "and":
            self._pos += 1
            n.append(self._atomo())
        return ("and", n) if len(n) > 1 else n[0]

    def _atomo(self):
        if self._sig() == ("par", "("):
            self._pos += 1
            n = self._or()
            self._tomar("par")
            return n
        izq = self._tomar()
        if izq[0] not in ("var", "str"):
            raise InvalidMarker("Marker invalido: %r" % self._texto)
        t = self._tomar()
        if t[0] == "op":
            op = t[1]
        elif t[0] == "in":
            op = "in"
        elif t[0] == "not":
            self._tomar("in")
            op = "not in"
        else:
            raise InvalidMarker("Marker invalido: %r" % self._texto)
        der = self._tomar()
        if der[0] not in ("var", "str"):
            raise InvalidMarker("Marker invalido: %r" % self._texto)
        return ("cmp", izq, op, der)

    def evaluate(self, environment=None):
        env = _entorno_host()
        env.update(environment or {})
        return self._ev(self._arbol, env)

    def _ev(self, n, env):
        if n[0] == "or":
            return any(self._ev(x, env) for x in n[1])
        if n[0] == "and":
            return all(self._ev(x, env) for x in n[1])
        _, izq, op, der = n

        def valor(t):
            if t[0] == "str":
                return t[1]
            if t[1] not in env:
                raise UndefinedEnvironmentName("%r no esta definido en el entorno" % t[1])
            return env[t[1]]
        lhs, rhs = valor(izq), valor(der)
        if "extra" in (izq[1] if izq[0] == "var" else None, der[1] if der[0] == "var" else None):
            lhs, rhs = _norm_extra(lhs), _norm_extra(rhs)
        return _eval_op(lhs, op, rhs)


# ------------------------------------------------------------------ Requirement
_REQ_RE = re.compile(r"^\s*(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?P<extras>\[[^\]]*\])?\s*(?P<resto>.*)$", re.S)


class Requirement(object):
    def __init__(self, texto):
        orig = str(texto)
        m = _REQ_RE.match(orig)
        if not m:
            raise InvalidRequirement("Requisito invalido: %r" % orig)
        self.name = m.group("name")
        ex = m.group("extras")
        self.extras = set(e.strip() for e in ex[1:-1].split(",") if e.strip()) if ex else set()
        resto = m.group("resto").strip()
        if resto.startswith("@"):
            raise _no_soportado(orig.strip(), "requisito por URL")
        cuerpo, _, marca = resto.partition(";")
        cuerpo = cuerpo.strip()
        if cuerpo.startswith("(") and cuerpo.endswith(")"):
            cuerpo = cuerpo[1:-1]
        try:
            self.specifier = SpecifierSet(cuerpo)
        except InvalidSpecifier:
            raise InvalidRequirement("Requisito invalido: %r" % orig)
        self.url = None
        try:
            self.marker = Marker(marca) if marca.strip() else None
        except InvalidMarker:
            raise InvalidRequirement("Requisito invalido: %r" % orig)

    def __str__(self):
        s = self.name
        if self.extras:
            s += "[%s]" % ",".join(sorted(self.extras))
        if len(self.specifier):
            s += str(self.specifier)
        if self.marker is not None:
            s += "; " + str(self.marker)
        return s

    def __repr__(self):
        return "<Requirement('%s')>" % self


# ------------------------------------------------------------------ acceso
class _Respaldo(object):
    Marker = Marker
    Requirement = Requirement
    SpecifierSet = SpecifierSet
    Version = Version
    usando_respaldo = True


def cargar():
    """(Marker, Requirement, SpecifierSet, Version): packaging, pip._vendor.packaging o el respaldo."""
    if os.environ.get("BNX_SIN_PACKAGING") != "1":
        try:
            from packaging.markers import Marker as M
            from packaging.requirements import Requirement as R
            from packaging.specifiers import SpecifierSet as S
            from packaging.version import Version as V
            return M, R, S, V
        except ImportError:
            pass
        try:
            from pip._vendor.packaging.markers import Marker as M
            from pip._vendor.packaging.requirements import Requirement as R
            from pip._vendor.packaging.specifiers import SpecifierSet as S
            from pip._vendor.packaging.version import Version as V
            return M, R, S, V
        except ImportError:
            pass
    return Marker, Requirement, SpecifierSet, Version


def es_respaldo():
    return cargar()[1] is Requirement

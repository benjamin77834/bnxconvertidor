"""Respaldo stdlib de `packaging` (src/pkg_compat.py): mismo resultado que packaging y mensaje claro."""
import builtins
import os
import re
import sys
import zipfile
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import pkg_compat as pc  # noqa: E402
from src import mlops_pkg as mp  # noqa: E402
from src import vendor_modular as vm  # noqa: E402

packaging_real = pytest.importorskip("packaging.requirements")
from packaging import markers as _pm, requirements as _pr, specifiers as _ps, version as _pv  # noqa: E402

REQS = [
    "numpy>=1.21,<2", "numpy>=1.21,<3", "pandas>=1.3,<3", "py4j==0.10.9.7", "pyspark==3.5.1",
    "pyspark>=3.5,<3.6", "pyspark>=4.0,<4.1", "xgboost-cpu>=1.7", "xgboost", "scikit-learn>=1.0",
    "scipy", "pytest>=7.0", "chispa>=0.9", "threadpoolctl>=3.0", "Foo_Bar[x,y]~=2.1.3", "a==1.*",
    "b!=1.2", "c>1.0.post1", "d<2.0rc1", "e>=1.0.dev1", "f===1.0", "g<=3.8.*".replace("<=", "=="),
]
VERSIONES = ["0.9", "1.0", "1.0.0", "1.0.post1", "1.0rc1", "1.0.dev1", "1.2", "1.21.0", "1.26.4", "2.0.0",
             "2.1.2", "2.1.3", "2.1.9", "2.2", "2.3.5", "3.0", "3.5.1", "3.5.3", "3.8.1", "3.8.20", "4.0.1",
             "4.1.0", "0.10.9.7", "1.0+local", "1!0.5", "2.0.0a1", "1.3.1", "1.7.6", "2.0.2"]
ENTORNO_FRAMEWORK = [
    'pyspark>=3.5,<3.6 ; python_version < "3.12"',
    'pyspark>=4.0,<4.1 ; python_version >= "3.12" and python_version < "3.14"',
    'pyspark>=4.1,<4.2 ; python_version >= "3.14"',
    'xgboost-cpu>=1.7 ; sys_platform != "darwin"', 'xgboost>=1.7 ; sys_platform == "darwin"',
    'numpy>=1.21,<2 ; python_version < "3.13"', 'numpy>=1.21,<3 ; python_version >= "3.13"',
    'colorama ; platform_system == "Windows" and (python_version >= "3.8" or os_name == "nt")',
    'tomli>=1.1 ; python_version < "3.11"', 'x ; extra == "test"', 'y ; platform_machine in "x86_64 aarch64"',
    'z ; implementation_name == "cpython" and python_full_version >= "3.8.1"',
    'w ; "linux" in sys_platform', 'q ; python_version not in "3.8 3.9"',
]


def _bloquear(monkeypatch):
    real = builtins.__import__

    def falso(nombre, *a, **k):
        if nombre.split(".")[0] in ("packaging", "pip"):
            raise ImportError("No module named %r" % nombre.split(".")[0])
        return real(nombre, *a, **k)
    for m in [m for m in sys.modules if m.split(".")[0] in ("packaging", "pip")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.setattr(builtins, "__import__", falso)


def test_sin_packaging_ni_pip_usa_respaldo(monkeypatch):
    assert pc.cargar()[1] is _pr.Requirement or os.environ.get("BNX_SIN_PACKAGING") == "1"
    _bloquear(monkeypatch)
    assert pc.cargar()[1] is pc.Requirement and pc.es_respaldo()


def test_env_fuerza_respaldo(monkeypatch):
    monkeypatch.setenv("BNX_SIN_PACKAGING", "1")
    assert pc.cargar()[1] is pc.Requirement


@pytest.mark.parametrize("linea", REQS)
def test_requisito_y_versiones_igual_que_packaging(linea):
    a, b = _pr.Requirement(linea), pc.Requirement(linea)
    assert (a.name, sorted(a.extras)) == (b.name, sorted(b.extras))
    assert str(a) == str(b)
    for v in VERSIONES:
        for pre in (None, True, False):
            if pre is None and _pv.Version(v).is_prerelease and not a.specifier.prereleases:
                # packaging >= 26 acepta aqui la pre-release; pip y packaging < 26 no. El respaldo sigue
                # a pip (calcular_cierre ya hace dos pasadas: primero finales, luego pre-releases).
                continue
            assert a.specifier.contains(_pv.Version(v), prereleases=pre) == \
                b.specifier.contains(pc.Version(v), prereleases=pre), (linea, v, pre)


def test_orden_de_versiones_igual_que_packaging():
    ordenadas = sorted(VERSIONES, key=_pv.Version)
    assert sorted(VERSIONES, key=pc.Version) == ordenadas


@pytest.mark.parametrize("py", ["3.8", "3.9", "3.11", "3.12", "3.13", "3.14"])
@pytest.mark.parametrize("plat", ["linux", "windows", "macos"])
def test_markers_igual_que_packaging(py, plat):
    env = vm.env_destino(py, plat)
    for ln in ENTORNO_FRAMEWORK:
        ra, rb = _pr.Requirement(ln), pc.Requirement(ln)
        assert ra.marker.evaluate(env) == rb.marker.evaluate(env), (ln, py, plat)


def _reqs(monkeypatch, forzar):
    if forzar:
        monkeypatch.setenv("BNX_SIN_PACKAGING", "1")
    else:
        monkeypatch.delenv("BNX_SIN_PACKAGING", raising=False)
    out = {}
    lineas = ENTORNO_FRAMEWORK[:7] + REQS[:14] + ["# comentario", "-r otro.txt", ""]
    for v in ("3.8", "3.11", "3.12", "3.13", "3.14"):
        for plat in ("linux", "windows", "macos"):
            out[(v, plat)] = mp._reqs_para(v, lineas, True, plat), mp._reqs_para(v, lineas, False, plat)
    return out


def test_reqs_para_igual_con_y_sin_packaging(monkeypatch):
    assert _reqs(monkeypatch, True) == _reqs(monkeypatch, False)


def _whl(d, nombre, requires=()):
    p = os.path.join(str(d), nombre)
    n, ver = nombre.split("-")[:2]
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("%s-%s.dist-info/METADATA" % (n, ver), "Name: %s\nVersion: %s\n" % (n, ver) +
                   "".join("Requires-Dist: %s\n" % r for r in requires))
    return p


def test_cierre_igual_con_y_sin_packaging(tmp_path, monkeypatch):
    ws = [_whl(tmp_path, "pandas-1.5.3-py3-none-any.whl", ["numpy>=1.21 ; python_version < '3.12'", "pytz>=2020.1",
                                                           "tzdata ; extra == 'x'"]),
          _whl(tmp_path, "pandas-2.2.3-py3-none-any.whl", ["numpy>=1.22.4,<2 ; python_version < '3.11'",
                                                           "numpy>=1.23.2,<2 ; python_version >= '3.11'", "pytz>=2020.1"]),
          _whl(tmp_path, "pandas-3.0.0rc1-py3-none-any.whl", ["numpy>=2"]),
          _whl(tmp_path, "numpy-1.26.4-py3-none-any.whl"), _whl(tmp_path, "numpy-2.1.0-py3-none-any.whl"),
          _whl(tmp_path, "pytz-2024.1-py3-none-any.whl")]
    res = {}
    for forzar in (False, True):
        if forzar:
            monkeypatch.setenv("BNX_SIN_PACKAGING", "1")
        else:
            monkeypatch.delenv("BNX_SIN_PACKAGING", raising=False)
        for v in ("3.8", "3.11", "3.12"):
            u, f = vm.calcular_cierre(ws, ["pandas>=1.3,<3", "numpy>=1.21,<2", "faltante>=1"], v, "linux")
            res.setdefault((v,), []).append((sorted(os.path.basename(x) for x in u), f))
    for k, (a, b) in res.items():
        assert a == b, k


def test_caso_no_soportado_da_mensaje_claro(monkeypatch):
    monkeypatch.setenv("BNX_SIN_PACKAGING", "1")
    with pytest.raises(pc.NoSoportado) as e:
        mp._reqs_para("3.11", ["pkg @ https://ejemplo.invalid/pkg.whl"], True)
    msg = str(e.value)
    assert ".venv/bin/python" in msg and "ensurepip" in msg and "python3.11-pip" in msg
    with pytest.raises(pc.NoSoportado):
        vm.calcular_cierre([], ["pkg @ https://ejemplo.invalid/pkg.whl"], "3.11", "linux")


def test_herramienta_imprime_mensaje_en_espanol(monkeypatch, capsys):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import construir_paquete_mlops as t

    def boom(argv=None):
        raise pc.NoSoportado("mensaje de prueba")
    monkeypatch.setattr(t, "main", boom)
    assert t._main_seguro([]) == 2
    assert "mensaje de prueba" in capsys.readouterr().err


def test_parsea_en_python38():
    import ast
    for f in ("src/pkg_compat.py", "src/vendor_modular.py", "tools/construir_paquete_mlops.py"):
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(raiz, f), encoding="utf-8") as fh:
            ast.parse(fh.read(), feature_version=(3, 8))

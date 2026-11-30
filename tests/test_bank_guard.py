"""Verificaciones previas en modo real (src/bank_guard.py): salidas de jobs anteriores, FID y --settings. Datos sinteticos."""
import ast
import json
import os
import shutil

import pytest

from src import bank_guard as bg
from src import mlops_pkg as mp

ENV, COHORT = "uat", "202208"


def _settings(tmp_path):
    s = tmp_path / "pkg" / "settings"
    (s / "m1").mkdir(parents=True, exist_ok=True)
    root = str(tmp_path / "data") + "/"
    (s / "jobs.json").write_text(json.dumps({ENV: {"general_root": root}}))
    (s / "m1" / "score.json").write_text(json.dumps({ENV: {
        "sources": ["fa", "fb"], "pivot_path": "m1/wp/{}/pivot/pop/", "datapull_path": "m1/wp/{}/"}}))
    (s / "m1" / "otro.json").write_text(json.dumps({ENV: {"x": 1}}))
    return str(s), root


def _parquet(carpeta, mtime, size=10):
    os.makedirs(carpeta, exist_ok=True)
    f = os.path.join(carpeta, "part-0.snappy.parquet")
    with open(f, "wb") as fh:
        fh.write(b"x" * size)
    os.utime(f, (mtime, mtime))


def _armar(root, cohort=COHORT, t_pivot=1000, t_prev=2000):
    _parquet("%sm1/wp/%s/pivot/pop" % (root, cohort), t_pivot)
    for f in ("fa", "fb"):
        _parquet("%sm1/wp/%s/%s/vector_assembler" % (root, cohort, f), t_prev)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv(bg.VAR_OMITIR, raising=False)
    monkeypatch.setenv("BNX_PRECHECK_FS", "local")


def _tipos(tmp_path):
    s, _ = _settings(tmp_path)
    p, _a = bg.salidas_previas(s, ENV, "m1", "score", COHORT)
    return sorted((x["fuente"], x["tipo"]) for x in p)


def test_todo_bien(tmp_path):
    _, root = _settings(tmp_path)
    _armar(root)
    assert _tipos(tmp_path) == []


def test_job_sin_salidas_previas_no_aplica(tmp_path):
    s, _ = _settings(tmp_path)
    assert bg.salidas_previas(s, ENV, "m1", "otro", COHORT) == ([], [])
    assert bg.verificar(s, ENV, "m1", "otro", COHORT, "f1") is None


def test_carpeta_faltante(tmp_path):
    _, root = _settings(tmp_path)
    _armar(root)
    shutil.rmtree("%sm1/wp/%s/fb" % (root, COHORT))
    assert _tipos(tmp_path) == [("fb", "falta")]


def test_carpeta_vacia(tmp_path):
    _, root = _settings(tmp_path)
    _armar(root)
    os.remove("%sm1/wp/%s/fa/vector_assembler/part-0.snappy.parquet" % (root, COHORT))
    assert _tipos(tmp_path) == [("fa", "vacia")]


def test_mas_vieja_que_el_pivote(tmp_path):
    _, root = _settings(tmp_path)
    _armar(root, t_pivot=3000, t_prev=2000)
    assert _tipos(tmp_path) == [("fa", "mas_vieja"), ("fb", "mas_vieja")]


def test_otro_cohort(tmp_path):
    _, root = _settings(tmp_path)
    _armar(root, cohort="202611")
    _parquet("%sm1/wp/%s/pivot/pop" % (root, COHORT), 1000)     # el pivote del cohort pedido si existe
    assert _tipos(tmp_path) == [("fa", "otro_cohort"), ("fb", "otro_cohort")]
    s, _ = _settings(tmp_path)
    assert "202611" in bg.verificar(s, ENV, "m1", "score", COHORT, "f1")


def test_pivote_faltante(tmp_path):
    _, root = _settings(tmp_path)
    _armar(root)
    shutil.rmtree("%sm1/wp/%s/pivot" % (root, COHORT))
    assert _tipos(tmp_path) == [("pivote", "pivote_falta")]


def test_mensaje_y_log_con_comandos_exactos(tmp_path):
    s, root = _settings(tmp_path)
    _armar(root, t_pivot=3000, t_prev=2000)
    msg = bg.verificar(s, ENV, "m1", "score", COHORT, "f1")
    assert "NO SE EJECUTA score" in msg and "fa/vector_assembler" in msg and "mas_vieja" in msg
    for job in ("m1_datapull", "m1_score"):
        assert "--source %s --settings %s --env uat --cohort 202208 --fid f1" % (job, s) in msg
    assert bg.VAR_OMITIR in msg
    log = tmp_path / "logs" / "j.log"
    bg.escribir_log(msg, str(log))
    assert "[precheck]" in log.read_text() and "NO SE EJECUTA" in log.read_text()


def test_variable_para_omitir(tmp_path, monkeypatch):
    s, root = _settings(tmp_path)
    _armar(root, t_pivot=3000, t_prev=2000)
    assert bg.verificar(s, ENV, "m1", "score", COHORT, "f1")
    monkeypatch.setenv(bg.VAR_OMITIR, "1")
    assert bg.verificar(s, ENV, "m1", "score", COHORT, "f1") is None


def test_error_de_listado_no_detiene_solo_avisa(tmp_path):
    s, _ = _settings(tmp_path)
    p, a = bg.salidas_previas(s, ENV, "m1", "score", COHORT, ls=lambda r: ("error:sin permiso", []))
    assert p == [] and a


def test_fid_demo_o_ausente_en_real_avisa():
    for fid in (None, "", "demo", "DEMO"):
        av = bg.advertencias_ejecucion(fid, None, "/x", True)
        assert len(av) == 1 and "FID" in av[0] and "--fid" in av[0]
    assert bg.advertencias_ejecucion("fid_real", None, "/x", True) == []
    assert bg.advertencias_ejecucion(None, None, "/x", False) == []     # demo: sin aviso


def _paquete(base, nombre):
    p = base / nombre
    (p / "bank_src" / "settings").mkdir(parents=True)
    (p / "main.py").write_text("")
    return p


def test_settings_de_otro_paquete_avisa(tmp_path):
    v40, v41 = _paquete(tmp_path, "pkg_v40"), _paquete(tmp_path, "pkg_v41")
    sett40 = str(v40 / "bank_src" / "settings")
    av = bg.advertencias_ejecucion("f1", sett40, str(v41), True)
    assert len(av) == 1 and "OTRO paquete" in av[0] and sett40 in av[0]
    assert bg.advertencias_ejecucion("f1", str(v41 / "bank_src" / "settings"), str(v41), True) == []
    ext = tmp_path / "externo" / "settings"
    ext.mkdir(parents=True)
    assert bg.advertencias_ejecucion("f1", str(ext), str(v41), True) == []


def test_viaja_en_el_paquete_y_main_lo_usa():
    src = mp._bank_guard_fuente()
    assert "def verificar" in src
    assert 'files["bank_guard.py"]' in open(mp.__file__, encoding="utf-8").read()
    assert "_bg.verificar(" in mp._MAIN_PY and "_bg.advertencias_ejecucion(" in mp._MAIN_PY
    ast.parse(src, feature_version=(3, 8))

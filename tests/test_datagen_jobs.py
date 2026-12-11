"""src/datagen_jobs.py: trabajos de generacion en proceso hijo (progreso, cancelar, limites, descargas)."""
import json
import os
import time

import pytest

from src import datagen_jobs as dj

COLS = [{"name": "id", "type": "int(9)"}, {"name": "monto", "type": "decimal(12,2)"},
        {"name": "cod", "type": "char(4)"}]


def _solicitud(filas=5000, formatos=("csv", "xlsx", "parquet", "ancho_fijo"), **extra):
    d = {"columnas": COLS, "filas": filas, "formatos": list(formatos), "opciones": {"nombre": "demo"}}
    d.update(extra)
    return d


def _esperar(raiz, job, finales=("completado", "error", "cancelado"), tmax=120):
    t0 = time.time()
    while time.time() - t0 < tmax:
        e = dj.estado(raiz, job)
        if e["estado"] in finales:
            return e
        time.sleep(0.2)
    raise AssertionError("el trabajo no termino: %s" % dj.estado(raiz, job))


@pytest.fixture()
def raiz(tmp_path):
    yield str(tmp_path)
    # no dejar workers vivos
    b = os.path.join(str(tmp_path), "output", "datagen")
    for n in (os.listdir(b) if os.path.isdir(b) else []):
        try:
            if dj.estado(str(tmp_path), n)["estado"] in ("iniciando", "ejecutando"):
                dj.cancelar(str(tmp_path), n)
        except dj.ErrorJob:
            pass


def test_trabajo_5000_filas_en_los_cuatro_formatos(raiz):
    p = dj.iniciar(None, _solicitud(), raiz)
    e = _esperar(raiz, p["job"])
    assert e["estado"] == "completado", e
    assert e["filas"] == 5000 and e["pct"] == 100
    esperados = {"demo.schema.json", "demo.csv", "demo.xlsx", "demo.parquet", "demo.dat", "demo.dml", "demo.cpy"}
    assert esperados <= set(e["archivos"])
    assert {a["nombre"] for a in e["archivos_info"]} == set(e["archivos"])
    ruta = dj.archivo(raiz, p["job"], "demo.csv")
    with open(ruta, encoding="utf-8") as f:
        assert len(f.read().splitlines()) == 5001
    assert os.path.getsize(dj.archivo(raiz, p["job"], "demo.dat")) % 5000 == 0
    assert e["rss_max_kb"] is None or e["rss_max_kb"] > 0


def test_cancelar_a_mitad_no_deja_archivos(raiz, monkeypatch):
    monkeypatch.setenv("BNX_DATAGEN_PAUSA_BLOQUE", "0.5")
    p = dj.iniciar(None, _solicitud(filas=500000, formatos=("csv",)), raiz)
    t0 = time.time()
    while dj.estado(raiz, p["job"])["filas"] == 0 and time.time() - t0 < 60:
        time.sleep(0.1)
    assert dj.estado(raiz, p["job"])["estado"] == "ejecutando"
    c = dj.cancelar(raiz, p["job"])
    assert c["estado"] == "cancelado" and c["archivos"] == []
    d = os.path.join(raiz, "output", "datagen", p["job"])
    assert not [n for n in os.listdir(d) if n.startswith("demo")]
    with pytest.raises(dj.ErrorJob) as e:
        dj.archivo(raiz, p["job"], "demo.csv")
    assert e.value.status == 404
    with pytest.raises(dj.ErrorJob) as e:
        dj.cancelar(raiz, p["job"])
    assert e.value.status == 409


def test_segundo_trabajo_simultaneo_es_409(raiz, monkeypatch):
    monkeypatch.setenv("BNX_DATAGEN_PAUSA_BLOQUE", "0.5")
    p = dj.iniciar(None, _solicitud(filas=500000, formatos=("csv",)), raiz)
    st, r = dj.atender("datagen_iniciar", _solicitud(filas=10, formatos=("csv",)), None, raiz)
    assert st == 409 and "en curso" in r["error"]
    dj.cancelar(raiz, p["job"])
    st, r = dj.atender("datagen_iniciar", _solicitud(filas=10, formatos=("csv",)), None, raiz)
    assert st == 200
    assert _esperar(raiz, r["job"])["estado"] == "completado"


def test_nombres_con_traversal_se_rechazan(raiz):
    p = dj.iniciar(None, _solicitud(filas=100, formatos=("csv",)), raiz)
    _esperar(raiz, p["job"])
    for malo in ("../progreso.json", "..", "/etc/passwd", "a/b.csv", "solicitud.json", "progreso.json",
                 "worker.log", "", "x" * 200, None):
        with pytest.raises(dj.ErrorJob):
            dj.archivo(raiz, p["job"], malo)
    for job in ("../x", "", "0" * 15, "ZZZZZZZZZZZZZZZZ", None):
        with pytest.raises(dj.ErrorJob):
            dj.archivo(raiz, job, "demo.csv")
    # un enlace dentro de la carpeta que apunta fuera tampoco se sirve aunque este listado
    d = os.path.join(raiz, "output", "datagen", p["job"])
    fuera = os.path.join(raiz, "secreto.txt")
    open(fuera, "w").write("x")
    os.symlink(fuera, os.path.join(d, "enlace.csv"))
    prog = json.load(open(os.path.join(d, "progreso.json")))
    prog["archivos"].append("enlace.csv")
    json.dump(prog, open(os.path.join(d, "progreso.json"), "w"))
    with pytest.raises(dj.ErrorJob):
        dj.archivo(raiz, p["job"], "enlace.csv")


def test_ttl_solo_borra_dentro_de_output_datagen(raiz, monkeypatch):
    base = os.path.join(raiz, "output", "datagen")
    viejo, nuevo, otro = "a" * 16, "b" * 16, "no_es_un_id"
    for n in (viejo, nuevo, otro):
        os.makedirs(os.path.join(base, n))
    ajeno = os.path.join(raiz, "output", "otro_proyecto")
    os.makedirs(ajeno)
    hace = time.time() - 48 * 3600
    for d in (os.path.join(base, viejo), os.path.join(base, otro), ajeno):
        os.utime(d, (hace, hace))
    assert dj.limpiar_antiguos(raiz) == [viejo]
    assert not os.path.exists(os.path.join(base, viejo))
    assert os.path.isdir(os.path.join(base, nuevo)) and os.path.isdir(os.path.join(base, otro))
    assert os.path.isdir(ajeno)
    monkeypatch.setenv("BNX_DATAGEN_TTL_H", "100")
    os.utime(os.path.join(base, nuevo), (hace, hace))
    assert dj.limpiar_antiguos(raiz) == []


def test_errores_de_validacion_son_400_en_espanol(raiz):
    casos = [
        (_solicitud(columnas=[{"name": "a", "type": "varchar(99999)"}]), "longitud"),
        (_solicitud(columnas=[{"name": "a", "type": "decimal(5,6)"}]), "escala"),
        (_solicitud(columnas=[{"name": "1a", "type": "int"}]), "columna"),
        (_solicitud(filas=0), "filas"),
        (_solicitud(formatos=[]), "formato"),
        (_solicitud(formatos=["pdf"]), "formato"),
        (_solicitud(columnas=None), "columna"),
    ]
    for data, frag in casos:
        st, r = dj.atender("datagen_iniciar", data, None, raiz)
        assert st == 400 and r["ok"] is False and frag in r["error"].lower(), (data, r)
    assert dj.atender("datagen_estado", {"job": "../x"}, None, raiz)[0] == 400
    assert dj.atender("datagen_estado", {"job": "c" * 16}, None, raiz)[0] == 404
    assert dj.atender("datagen_otra", {}, None, raiz)[0] == 404
    st, r = dj.atender("datagen_tipos", {}, None, raiz)
    assert st == 200 and r["limites"]["max_filas"] > 0 and "csv" in r["formatos"]
    assert not os.path.exists(os.path.join(raiz, "output", "datagen")) or not os.listdir(
        os.path.join(raiz, "output", "datagen"))


def test_el_cliente_no_inyecta_restricciones(raiz):
    cols = dj._columnas_saneadas([{"name": "id", "type": "int(9)", "join_key": True, "pii": "x"}], {})
    assert cols == [{"name": "id", "type": "int(9)"}]
    cols = dj._columnas_saneadas([{"name": "ID", "type": "int(9)"}], {"id": {"join_key": True}})
    assert cols[0]["join_key"] is True


def test_limite_de_segundos_aborta(raiz, monkeypatch):
    monkeypatch.setenv("BNX_DATAGEN_MAX_SEG", "1")
    monkeypatch.setenv("BNX_DATAGEN_PAUSA_BLOQUE", "1.2")
    p = dj.iniciar(None, _solicitud(filas=500000, formatos=("csv",)), raiz)
    e = _esperar(raiz, p["job"])
    assert e["estado"] == "error" and "tiempo maximo" in e["mensaje"] and e["archivos"] == []

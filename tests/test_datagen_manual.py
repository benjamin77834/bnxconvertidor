"""Datos sinteticos > Esquema manual con tipos: acciones datagen_vista / datagen_iniciar sin plan, por HTTP."""
import csv
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
from unittest import mock

import pytest

COLS = [
    {"name": "nombre", "type": "varchar(10)", "pii": "name"},
    {"name": "codigo", "type": "char(4)"},
    {"name": "edad", "type": "int(3)"},
    {"name": "saldo", "type": "decimal(12,3)"},
    {"name": "tasa", "type": "double"},
    {"name": "alta", "type": "date", "formato": "DD/MM/YYYY"},
    {"name": "ts", "type": "timestamp", "formato": "YYYYMMDD HH:MI:SS"},
    {"name": "activo", "type": "boolean"},
]


@pytest.fixture()
def srv(tmp_path):
    import socketserver
    import serve_ui

    class S(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with mock.patch.object(serve_ui.BNXHandler, "_orq_raiz", lambda self: str(tmp_path)):
        httpd = S(("127.0.0.1", 0), serve_ui.BNXHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield {"base": "http://127.0.0.1:%d/orquestador" % httpd.server_address[1], "raiz": str(tmp_path)}
        httpd.shutdown()
        httpd.server_close()


def _post(srv, action, body):
    req = urllib.request.Request("%s/%s" % (srv["base"], action), data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _esperar(srv, job, tmax=900):
    t0 = time.time()
    while time.time() - t0 < tmax:
        st, e = _post(srv, "datagen_estado", {"job": job})
        assert st == 200, e
        if e["estado"] not in ("iniciando", "ejecutando"):
            return e
        time.sleep(0.5)
    raise AssertionError("no termino")


def _bajar(srv, job, nombre):
    with urllib.request.urlopen("%s/datagen_descargar?job=%s&archivo=%s" % (srv["base"], job, nombre), timeout=120) as r:
        return r.read()


def test_vista_instantanea_respeta_tipos_longitudes_y_formatos(srv):
    st, r = _post(srv, "datagen_vista", {"columnas": COLS, "filas": 300, "opciones": {"semilla": 7}})
    assert st == 200 and r["ok"] and r["total"] == 300
    filas = list(csv.reader(io.StringIO(r["csv"])))
    assert filas[0] == [c["name"] for c in COLS] and len(filas) == 301
    import re
    for f in filas[1:]:
        nombre, codigo, edad, saldo, tasa, alta, ts, activo = f
        assert len(nombre) <= 10 and "*" in nombre          # PII name sobre varchar(10), truncado
        assert len(codigo) == 4
        assert edad.isdigit() and len(edad) <= 3
        assert re.fullmatch(r"\d{1,9}\.\d{3}", saldo)       # decimal(12,3): escala 3, <= 9 enteros
        float(tasa)
        assert re.fullmatch(r"\d{2}/\d{2}/\d{4}", alta)
        assert re.fullmatch(r"\d{8} \d{2}:\d{2}:\d{2}", ts)
        assert activo in ("true", "false")
    assert [c["type"] for c in r["columnas"]][:4] == ["varchar(10)", "char(4)", "int(3)", "decimal(12,3)"]
    assert len(r["filas"]) == 50                              # solo las primeras filas para la tabla
    assert r["advertencias"] == []


def test_pii_en_columna_numerica_se_ignora_y_avisa(srv):
    cols = [{"name": "customer_name", "type": "integer", "pii": "card"}, {"name": "ok", "type": "string", "pii": "card"}]
    st, r = _post(srv, "datagen_vista", {"columnas": cols, "filas": 20})
    assert st == 200
    assert len(r["advertencias"]) == 1 and "customer_name" in r["advertencias"][0] and "card" in r["advertencias"][0]
    filas = list(csv.reader(io.StringIO(r["csv"])))[1:]
    assert all(f[0].isdigit() for f in filas)                  # entero real, sin mascara
    assert all(f[1].startswith("****-****-****-") for f in filas)
    info = {c["name"]: c["pii"] for c in r["columnas"]}
    assert info == {"customer_name": None, "ok": "card"}
    # PII invalida -> 400 en espanol
    st, r = _post(srv, "datagen_vista", {"columnas": [{"name": "a", "type": "string", "pii": "zzz"}], "filas": 5})
    assert st == 400 and "PII" in r["error"]


def test_auto_detecta_pii_por_nombre_solo_en_texto(srv):
    cols = [{"name": "email", "type": "string"}, {"name": "email_n", "type": "int(5)", "pii": ""}]
    st, r = _post(srv, "datagen_vista", {"columnas": cols, "filas": 5})
    assert st == 200 and r["advertencias"] == []
    assert "@example.com" in r["csv"]


def test_vista_rechaza_mas_de_10000_filas_y_tipos_invalidos(srv):
    st, r = _post(srv, "datagen_vista", {"columnas": COLS[:2], "filas": 10001})
    assert st == 400 and "10000" in r["error"]
    st, r = _post(srv, "datagen_vista", {"columnas": [{"name": "a", "type": "varchar(5000)"}], "filas": 5})
    assert st == 400 and "longitud" in r["error"].lower()


def test_trabajo_manual_pequeno_en_todos_los_formatos_con_vista(srv):
    st, r = _post(srv, "datagen_iniciar", {"manual": True, "columnas": COLS, "filas": 12000,
                                           "formatos": ["csv", "xlsx", "parquet", "ancho_fijo"],
                                           "opciones": {"nombre": "manual_t", "semilla": 7}})
    assert st == 200, r
    e = _esperar(srv, r["job"])
    assert e["estado"] == "completado" and e["filas"] == 12000
    assert {"manual_t.csv", "manual_t.xlsx", "manual_t.parquet", "manual_t.dat", "manual_t.dml", "manual_t.cpy"} <= set(e["archivos"])
    assert e["vista"]["columnas"][0] == {"name": "nombre", "type": "varchar(10)", "pii": "name"}
    primeras = list(csv.reader(io.StringIO(_bajar(srv, r["job"], "manual_t.csv").decode())))
    assert primeras[1:21] == e["vista"]["filas"]               # la vista es el inicio del archivo


def test_el_cliente_no_inyecta_restricciones_pero_si_pii_en_manual(srv):
    cols = [{"name": "k", "type": "varchar(8)", "join_key": True, "num_satisfy": 5}]
    st, r = _post(srv, "datagen_iniciar", {"manual": True, "columnas": cols, "filas": 50, "formatos": ["csv"]})
    assert st == 200
    e = _esperar(srv, r["job"])
    sol = json.load(open(os.path.join(srv["raiz"], "output", "datagen", r["job"], "solicitud.json")))
    assert "join_key" not in sol["columnas"][0] and "num_satisfy" not in sol["columnas"][0]
    assert e["estado"] == "completado"


def test_un_millon_de_filas_por_el_endpoint_de_la_pagina(srv):
    cols = [{"name": "nombre", "type": "varchar(20)", "pii": "name"}, {"name": "cuenta", "type": "bigint(12)"},
            {"name": "monto", "type": "decimal(14,2)"}, {"name": "fecha", "type": "date", "formato": "YYYYMMDD"}]
    t0 = time.time()
    st, r = _post(srv, "datagen_iniciar", {"manual": True, "columnas": cols, "filas": 1000000, "formatos": ["csv"],
                                           "opciones": {"nombre": "mill"}})
    assert st == 200, r
    e = _esperar(srv, r["job"])
    seg = time.time() - t0
    assert e["estado"] == "completado", e
    crec = None
    if e.get("rss_ini_kb") and e.get("rss_max_kb"):
        crec = (e["rss_max_kb"] - e["rss_ini_kb"]) / 1024.0
    print("\n1.000.000 filas manual/csv en %.1f s; crecimiento rss worker=%s MB" % (seg, None if crec is None else round(crec, 1)))
    assert e["filas"] == 1000000
    ruta = os.path.join(srv["raiz"], "output", "datagen", r["job"], "mill.csv")
    with open(ruta, "rb") as f:
        assert sum(b.count(b"\n") for b in iter(lambda: f.read(1 << 20), b"")) == 1000001
    assert len(e["vista"]["filas"]) == 20
    if crec is not None:
        assert crec < 150

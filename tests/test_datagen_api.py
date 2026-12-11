"""Acciones datagen_* del Orquestador por HTTP: flujo, guarda local, validacion y descargas seguras."""
import ast
import json
import os
import threading
import time
import types
import urllib.error
import urllib.request
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAN = "output/proy/orquestacion_demo.json"
SOL = {"file": PLAN, "columnas": [{"name": "id", "type": "int(9)"}, {"name": "txt", "type": "varchar(23)"}],
       "filas": 2000, "formatos": ["csv"], "opciones": {"nombre": "demo"}}


@pytest.fixture()
def srv(tmp_path):
    import socketserver
    import serve_ui

    class S(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True
    os.makedirs(tmp_path / "output" / "proy")
    (tmp_path / PLAN).write_text(json.dumps({"nombre": "demo", "steps": []}), encoding="utf-8")
    with mock.patch.object(serve_ui.BNXHandler, "_orq_raiz", lambda self: str(tmp_path)):
        httpd = S(("127.0.0.1", 0), serve_ui.BNXHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield {"base": "http://127.0.0.1:%d/orquestador" % httpd.server_address[1]}
        httpd.shutdown()
        httpd.server_close()


def _post(srv, action, body):
    req = urllib.request.Request("%s/%s" % (srv["base"], action), data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _get(srv, action, **qs):
    from urllib.parse import urlencode
    try:
        with urllib.request.urlopen("%s/%s?%s" % (srv["base"], action, urlencode(qs)), timeout=60) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def test_flujo_iniciar_estado_descargar(srv):
    st, d = _post(srv, "datagen_tipos", {"file": PLAN})
    assert st == 200 and d["ok"] and "varchar" in [t["tipo"] for t in d["tipos"]]
    st, d = _post(srv, "datagen_iniciar", SOL)
    assert st == 200 and d["ok"], d
    job = d["job"]
    t0 = time.time()
    while True:
        st, e = _post(srv, "datagen_estado", {"file": PLAN, "job": job})
        assert st == 200
        if e["estado"] not in ("iniciando", "ejecutando"):
            break
        assert time.time() - t0 < 60
        time.sleep(0.2)
    assert e["estado"] == "completado" and e["filas"] == 2000, e
    st, body, h = _get(srv, "datagen_descargar", file=PLAN, job=job, archivo="demo.csv")
    assert st == 200 and h["Content-Length"] == str(len(body))
    assert "attachment" in h["Content-Disposition"] and len(body.decode().splitlines()) == 2001
    st, body, _h = _get(srv, "datagen_descargar", file=PLAN, job=job, archivo="demo.schema.json")
    sch = json.loads(body)
    assert st == 200 and "varchar(23)" in json.dumps(sch)
    for malo in ("../progreso.json", "solicitud.json", "..%2Fx"):
        st, body, _h = _get(srv, "datagen_descargar", file=PLAN, job=job, archivo=malo)
        assert st in (400, 404) and json.loads(body)["ok"] is False
    st, _b, _h = _get(srv, "datagen_descargar", file=PLAN, job="../..", archivo="demo.csv")
    assert st == 400


def test_validacion_400(srv):
    st, d = _post(srv, "datagen_iniciar", dict(SOL, columnas=[{"name": "a", "type": "varchar(99999)"}]))
    assert st == 400 and "longitud" in d["error"].lower()
    st, d = _post(srv, "datagen_iniciar", dict(SOL, file="../x.json"))
    assert st == 400
    st, d = _post(srv, "datagen_iniciar", dict(SOL, file="output/proy/orquestacion_noexiste.json"))
    assert st == 400 and d["ok"] is False


def _handler(ip):
    import serve_ui
    h = types.SimpleNamespace(client_address=(ip, 5000), headers={})
    h._orq_local_only = lambda: serve_ui.BNXHandler._orq_local_only(h)
    sent = []
    h._json_response = lambda st, obj: sent.append((st, obj))
    return h, sent


def test_guarda_remota_403_en_todas_las_acciones(monkeypatch, tmp_path):
    import serve_ui
    monkeypatch.delenv("BNX_PERMITIR_EJECUCION_REMOTA", raising=False)
    for accion in ("datagen_tipos", "datagen_iniciar", "datagen_estado", "datagen_cancelar", "datagen_descargar"):
        h, sent = _handler("10.1.2.3")
        serve_ui.BNXHandler._orq_datagen(h, accion, dict(SOL, job="a" * 16, archivo="demo.csv"),
                                         str(tmp_path), r"orquestacion_[\w.\-()]+\.json")
        assert sent and sent[0][0] == 403 and sent[0][1]["ok"] is False, accion
    assert not os.path.exists(tmp_path / "output" / "datagen")
    monkeypatch.setenv("BNX_PERMITIR_EJECUCION_REMOTA", "1")
    h, sent = _handler("10.1.2.3")
    h._orq_safe = lambda *a: None
    serve_ui.BNXHandler._orq_datagen(h, "datagen_tipos", {}, str(tmp_path), "x")
    assert sent[0][0] == 200 and sent[0][1]["ok"] is True


def test_remoto_http_descarga_403(srv, monkeypatch):
    import serve_ui
    monkeypatch.delenv("BNX_PERMITIR_EJECUCION_REMOTA", raising=False)
    with mock.patch.object(serve_ui.BNXHandler, "_orq_local_only", lambda self: "solo local"):
        st, body, _h = _get(srv, "datagen_descargar", file=PLAN, job="a" * 16, archivo="demo.csv")
    assert st == 403 and json.loads(body)["ok"] is False


def test_sintaxis_python38():
    for rel in ("src/datagen_jobs.py", "serve_ui.py"):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            assert ast.parse(f.read(), feature_version=(3, 8))

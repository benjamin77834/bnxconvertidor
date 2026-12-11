"""Monitor (src/monitor.py + /api/monitor/*): logs, YARN con un `yarn` falso, whitelist y guarda local."""
import json
import os
import socketserver
import stat
import sys
import threading
import urllib.error
import urllib.request
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from src import monitor as mon  # noqa: E402

sin_yarn = pytest.mark.skipif(os.name == "nt", reason="usa un yarn falso (sh)")
APP_OK = "application_1700000000000_0001"
APP_NO = "application_1700000000000_0404"
APP_TRAZA = "application_1700000000000_0500"
APP_OTRO = "application_1700000000000_0002"

FAKE_YARN = r"""#!/bin/sh
echo "$@" >> "$BNX_FAKE_LOG"
echo "Picked up JAVA_TOOL_OPTIONS: -Xmx1g" >&2
echo "WARNING: YARN_OPTS has been replaced by HADOOP_OPTS"
case "$1 $2 $3" in
  "application -list "*)
    echo "Total number of applications (application-types: [], states: [RUNNING] and tags: []):3"
    printf 'Application-Id\tApplication-Name\tApplication-Type\tUser\tQueue\tState\tFinal-State\tProgress\tTracking-URL\n'
    printf 'application_1700000000000_0001\tjob_a\tSPARK\tusr_a\tcola_x\tRUNNING\tUNDEFINED\t45%%\thttp://nodo.example.test:8088/proxy/a/\n'
    printf 'application_1700000000000_0002\tjob_b\tSPARK\totro_u\tcola_x\tACCEPTED\tUNDEFINED\t0%%\tN/A\n'
    printf 'application_1700000000000_0003\tjob_c\tMAPREDUCE\tusr_a\tcola_x\tRUNNING\tUNDEFINED\t10%%\thttp://nodo.example.test:8088/proxy/c/\n'
    ;;
  "application -status application_1700000000000_0001")
    echo "Application Report :"
    echo "	Application-Id : application_1700000000000_0001"
    echo "	Application-Name : job_a"
    echo "	Application-Type : SPARK"
    echo "	User : usr_a"
    echo "	Queue : cola_x"
    echo "	Start-Time : 1700000000000"
    echo "	Finish-Time : 1700000060000"
    echo "	Progress : 100%"
    echo "	State : FAILED"
    echo "	Final-State : FAILED"
    echo "	Tracking-URL : http://nodo.example.test:8088/cluster/app/a"
    echo "	Aggregate Resource Allocation : 2048 MB-seconds, 12 vcore-seconds"
    echo "	Diagnostics : Application failed due to: AM Container exited with 1"
    echo "Failing this attempt. Container logs: nodo.example.test"
    ;;
  "application -status application_1700000000000_0002")
    echo "	Application-Id : application_1700000000000_0002"
    echo "	Application-Name : job_b"
    echo "	User : otro_u"
    echo "	State : ACCEPTED"
    echo "	Final-State : UNDEFINED"
    ;;
  "application -status application_1700000000000_0404")
    echo "Application with id 'application_1700000000000_0404' doesn't exist in RM or Timeline Server."
    exit 255
    ;;
  "application -status "*)
    echo "Exception in thread \"main\" java.lang.IllegalAccessException: nope" >&2
    echo "	at org.apache.hadoop.yarn.Client.run(Client.java:10)" >&2
    echo "Caused by: java.io.IOException: Fail to connect to nodo.example.test:8090" >&2
    exit 255
    ;;
  "logs -applicationId "*)
    i=1
    while [ $i -le 30 ]; do echo "INFO linea $i"; i=$((i+1)); done
    echo "ERROR fallo en executor"
    echo "java.lang.RuntimeException: boom"
    echo "INFO despues"
    ;;
  "application -kill "*)
    echo "Killing application $3"
    ;;
esac
exit 0
"""


@pytest.fixture(autouse=True)
def _sin_cache_del_monitor():
    mon._YARN_CACHE.clear()
    mon._RESUMEN_CACHE.clear()
    yield
    mon._YARN_CACHE.clear()
    mon._RESUMEN_CACHE.clear()
@pytest.fixture
def fake_yarn(tmp_path, monkeypatch):
    b = tmp_path / "bin"
    b.mkdir()
    y = b / "yarn"
    y.write_text(FAKE_YARN)
    y.chmod(y.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "invocaciones.txt"
    monkeypatch.setenv("BNX_FAKE_LOG", str(log))
    monkeypatch.setenv("PATH", str(b) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("JAVA_TOOL_OPTIONS", "-Xmx1g")
    monkeypatch.setattr(mon.getpass, "getuser", lambda: "usr_a")
    return log


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    d = tmp_path / "logs_ok"
    d.mkdir()
    monkeypatch.setattr(mon, "RAIZ", str(tmp_path / "repo"))
    monkeypatch.setenv("BNX_MONITOR_DIRS", str(d))
    return d


def _invocaciones(log):
    return log.read_text().splitlines() if log.exists() else []


# ------------------------------------------------------------------ YARN
@sin_yarn
def test_yarn_apps_parseo_y_solo_mios(fake_yarn):
    st, r = mon.handle("yarn_apps", {"estados": "RUNNING,ACCEPTED"})
    assert st == 200 and len(r["apps"]) == 3
    a = r["apps"][0]
    assert a["id"] == APP_OK and a["usuario"] == "usr_a" and a["cola"] == "cola_x"
    assert a["estado"] == "RUNNING" and a["progreso"] == "45%" and a["url"].startswith("http://nodo.example.test")
    st, r = mon.handle("yarn_apps", {"solo_mios": "1"})
    assert [x["id"] for x in r["apps"]] == [APP_OK, "application_1700000000000_0003"]
    st, r = mon.handle("yarn_apps", {"estados": "RUNNING;rm"})
    assert st == 400


@sin_yarn
def test_yarn_estado_multilinea_y_tiempos(fake_yarn):
    st, r = mon.handle("yarn_estado", {"app_id": APP_OK})
    assert st == 200
    assert (r["estado"], r["estado_final"], r["progreso"], r["cola"], r["usuario"]) == ("FAILED", "FAILED", "100%", "cola_x", "usr_a")
    assert r["inicio"] == "2023-11-14T22:13:20Z" and r["fin"] == "2023-11-14T22:14:20Z"
    assert r["diagnostico"].splitlines() == ["Application failed due to: AM Container exited with 1",
                                             "Failing this attempt. Container logs: nodo.example.test"]
    assert r["memoria_mb_s"] == 2048 and r["vcore_s"] == 12


@sin_yarn
def test_sin_ruido_jvm_ni_yarn_opts(fake_yarn):
    for accion, datos in (("yarn_apps", {}), ("yarn_estado", {"app_id": APP_OK}), ("yarn_logs", {"app_id": APP_OK})):
        st, r = mon.handle(accion, datos)
        txt = json.dumps(r)
        assert "Picked up" not in txt and "YARN_OPTS" not in txt


@sin_yarn
@pytest.mark.parametrize("malo", ["app_1", "application_1_2; rm -rf /", "../x", "", "application_1700000000000_0001 "
                                  "&& id"])
def test_id_invalido_no_llega_a_yarn(fake_yarn, malo):
    for accion in ("yarn_estado", "yarn_logs"):
        st, r = mon.handle(accion, {"app_id": malo})
        assert st == 400 and "ID de aplicacion invalido" in r["error"]
    assert _invocaciones(fake_yarn) == []


@sin_yarn
def test_traza_java_no_llega_al_cliente(fake_yarn):
    st, r = mon.handle("yarn_estado", {"app_id": APP_TRAZA})
    assert st == 502 and "kinit" in r["error"]
    txt = json.dumps(r)
    assert "IllegalAccessException" not in txt and "\\tat " not in txt and "Fail to connect" not in txt


@sin_yarn
def test_app_inexistente_404(fake_yarn):
    st, r = mon.handle("yarn_estado", {"app_id": APP_NO})
    assert st == 404 and r["error"] == "La aplicacion %s no existe en el cluster (o ya fue purgada)" % APP_NO


def test_sin_yarn_en_path(tmp_path, monkeypatch, carpeta):
    monkeypatch.setenv("PATH", str(tmp_path / "no_existe"))
    st, r = mon.handle("yarn_apps", {})
    assert st == 200 and r["ok"] is False and r["yarn_disponible"] is False and "yarn" in r["error"]
    st, r = mon.handle("info", {})
    assert r["yarn_disponible"] is False
    (carpeta / "a.log").write_text("hola\n")
    assert mon.handle("fuentes", {})[1]["fuentes"]
    assert mon.handle("log", {"ruta": str(carpeta / "a.log")})[1]["lineas"] == ["hola"]


@sin_yarn
def test_yarn_logs_tope_y_filtro_errores(fake_yarn):
    st, r = mon.handle("yarn_logs", {"app_id": APP_OK, "max_lineas": "10"})
    assert st == 200 and len(r["lineas"]) == 10 and r["truncado"] is True and r["total"] == 33
    assert r["lineas"][-1] == "INFO despues"
    st, r = mon.handle("yarn_logs", {"app_id": APP_OK, "filtro": "errores"})
    assert r["lineas"] == ["INFO linea 29", "INFO linea 30", "ERROR fallo en executor",
                           "java.lang.RuntimeException: boom", "INFO despues"]
    assert r["truncado"] is False


@sin_yarn
def test_kill_politicas(fake_yarn, monkeypatch):
    monkeypatch.delenv("BNX_MONITOR_PERMITIR_KILL", raising=False)
    st, r = mon.handle("yarn_kill", {"app_id": APP_OK, "confirmar": True})
    assert st == 403 and "BNX_MONITOR_PERMITIR_KILL=1" in r["error"]
    assert not any("-kill" in x for x in _invocaciones(fake_yarn))
    monkeypatch.setenv("BNX_MONITOR_PERMITIR_KILL", "1")
    assert mon.handle("yarn_kill", {"app_id": APP_OK})[0] == 400
    assert mon.handle("yarn_kill", {"app_id": APP_OK, "confirmar": "true"})[0] == 400
    st, r = mon.handle("yarn_kill", {"app_id": APP_OTRO, "confirmar": True})
    assert st == 403 and "usr_a" in r["error"] and "otro_u" in r["error"]
    assert not any("-kill" in x for x in _invocaciones(fake_yarn))
    st, r = mon.handle("yarn_kill", {"app_id": APP_OK, "confirmar": True})
    assert st == 200 and r["ok"] and r["app"] == APP_OK and r["usuario"] == "usr_a"
    assert any("-kill " + APP_OK in x for x in _invocaciones(fake_yarn))


# ------------------------------------------------------------------ whitelist
def test_whitelist(tmp_path, carpeta):
    dentro = carpeta / "x.log"
    dentro.write_text("ok\n")
    fuera = tmp_path / "fuera.log"
    fuera.write_text("secreto\n")
    assert mon.ruta_segura(str(dentro)) == os.path.realpath(str(dentro))
    for malo in (str(carpeta / ".." / "fuera.log"), str(fuera), "", None, "a\x00b"):
        with pytest.raises(mon.MonitorError) as e:
            mon.ruta_segura(malo)
        assert e.value.status in (400, 403)
    if os.name != "nt":
        os.symlink(str(fuera), str(carpeta / "enlace.log"))
        with pytest.raises(mon.MonitorError) as e:
            mon.ruta_segura(str(carpeta / "enlace.log"))
        assert e.value.status == 403
        os.symlink(str(tmp_path), str(carpeta / "dir_enlace"))
        with pytest.raises(mon.MonitorError):
            mon.ruta_segura(str(carpeta / "dir_enlace" / "fuera.log"))
        nombres = [f["nombre"] for f in mon.fuentes_logs()]
        assert "x.log" in nombres and "enlace.log" not in nombres and "fuera.log" not in nombres
    with pytest.raises(mon.MonitorError) as e:
        mon.ruta_segura(str(carpeta / "no_hay.log"))
    assert e.value.status == 404
    assert mon.handle("log", {"ruta": str(fuera)})[0] == 403
    assert mon.handle("descargar", {"ruta": str(fuera)})[0] == 403


# ------------------------------------------------------------------ HTTP
@pytest.fixture
def srv():
    import serve_ui

    class S(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True
    httpd = S(("127.0.0.1", 0), serve_ui.BNXHandler)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    yield "http://127.0.0.1:%d" % httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _http(url, metodo="GET", cuerpo=None):
    req = urllib.request.Request(url, method=metodo, data=json.dumps(cuerpo).encode() if cuerpo is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_guarda_local(srv, carpeta):
    import serve_ui
    (carpeta / "a.log").write_text("hola\n")
    st, b = _http(srv + "/api/monitor/info")
    assert st == 200 and json.loads(b)["ok"] is True
    st, b = _http(srv + "/api/monitor/log?ruta=" + urllib.request.quote(str(carpeta / "a.log")))
    assert st == 200 and json.loads(b)["lineas"] == ["hola"]
    st, b = _http(srv + "/api/monitor/descargar?ruta=" + urllib.request.quote(str(carpeta / "a.log")))
    assert st == 200 and b == b"hola\n"
    assert _http(srv + "/api/monitor/yarn_kill")[0] == 405
    msg = "la ejecucion real solo se acepta desde esta maquina (cliente 10.0.0.9)"
    with mock.patch.object(serve_ui.BNXHandler, "_orq_local_only", return_value=msg):
        for url, met, cuerpo in (("/api/monitor/info", "GET", None),
                                 ("/api/monitor/log?ruta=x", "GET", None),
                                 ("/api/monitor/yarn_kill", "POST", {"app_id": APP_OK, "confirmar": True})):
            st, b = _http(srv + url, met, cuerpo)
            assert st == 403 and json.loads(b) == {"ok": False, "error": msg}


def test_guarda_remota_permitida_por_entorno(monkeypatch):
    import serve_ui
    h = serve_ui.BNXHandler.__new__(serve_ui.BNXHandler)
    h.client_address = ("10.0.0.9", 5555)
    h.headers = {}
    monkeypatch.delenv("BNX_PERMITIR_EJECUCION_REMOTA", raising=False)
    assert "solo se acepta desde esta maquina" in h._orq_local_only()
    monkeypatch.setenv("BNX_PERMITIR_EJECUCION_REMOTA", "1")
    assert h._orq_local_only() is None


# ------------------------------------------------------------------ tail / resumen
def test_tail_incremental(carpeta):
    p = carpeta / "t.log"
    p.write_text("".join("linea %d\n" % i for i in range(1, 6)))
    r = mon.leer_log(str(p), ultimas=3)
    assert r["lineas"] == ["linea 3", "linea 4", "linea 5"] and r["offset"] == p.stat().st_size and r["reiniciado"] is False
    with open(p, "a") as f:
        f.write("##BNX {\"ruta\": \"s1\", \"estado\": \"ok\"}\nlinea 6\nparc")
    r2 = mon.leer_log(str(p), offset=r["offset"])
    assert r2["lineas"] == ["linea 6"]
    with open(p, "a") as f:
        f.write("ial\nlinea 8\n")
    r3 = mon.leer_log(str(p), offset=r2["offset"])
    assert r3["lineas"] == ["parcial", "linea 8"]
    assert mon.leer_log(str(p), offset=r3["offset"])["lineas"] == []
    p.write_text("nuevo\n")
    r4 = mon.leer_log(str(p), offset=r3["offset"])
    assert r4["reiniciado"] is True and r4["lineas"] == ["nuevo"]


def test_tail_filtro_y_offset_avanza(carpeta):
    p = carpeta / "f.log"
    p.write_text("INFO a\nERROR b\n[kernel] c\nerror minuscula\n")
    r = mon.leer_log(str(p), offset=0, filtro="ERROR")
    assert r["lineas"] == ["ERROR b", "error minuscula"] and r["offset"] == p.stat().st_size
    assert mon.leer_log(str(p), offset=0, filtro="[kernel]")["lineas"] == ["[kernel] c"]
    assert mon.leer_log(str(p), offset=0, filtro="ERROR,[kernel]")["lineas"] == ["ERROR b", "[kernel] c", "error minuscula"]
    with pytest.raises(mon.MonitorError):
        mon.leer_log(str(p), filtro="x" * 101)


MLOPS = """[kernel] INICIO job_a (1/3)  model=m job=job_a
[kernel] FIN OK job_a en 12.5 s | log: /tmp/x/job_a.log
[kernel] INICIO job_b (2/3)  model=m job=job_b
[kernel] FIN ERROR job_b en 3.0 s: ValueError: columna x | log: /tmp/x/job_b.log
         traceback (corto): boom
[kernel] INICIO job_c (3/3)  model=m job=job_c
"""


def test_resumen_mlops(carpeta):
    p = carpeta / "bnx_m_job_01_02_03_04.log"
    p.write_text(MLOPS + "RESULTADO jobs del banco: 1 OK, 1 con error, 1 saltados.\n")
    r = mon.resumen_log(str(p))
    assert r["tipo"] == "mlops" and r["estado"] == "fallo"
    assert [(j["nombre"], j["estado"]) for j in r["jobs"]] == [("job_a", "ok"), ("job_b", "fallo"), ("job_c", "corriendo")]
    assert r["jobs"][0]["segundos"] == 12.5 and r["jobs"][0]["log"] == "/tmp/x/job_a.log"
    assert r["jobs"][1]["error"].startswith("[kernel] FIN ERROR job_b") and "ValueError: columna x" in r["error_final"]
    p.write_text(MLOPS)
    assert mon.resumen_log(str(p))["estado"] == "corriendo"
    p.write_text("[kernel] INICIO j (1/1)\n[kernel] FIN OK j en 1.0 s\nRESULTADO jobs del banco: 1 OK, 0 con error, 0 saltados.\n")
    assert mon.resumen_log(str(p))["estado"] == "ok"
    p.write_text("INFO x\nTraceback (most recent call last):\nValueError: y\n")
    r = mon.resumen_log(str(p))
    assert r["estado"] == "fallo" and "Traceback" in r["error_final"]


def test_resumen_orquestador_y_app_ids(carpeta):
    p = carpeta / "orq.log"
    p.write_text('##BNX {"ruta": "s1", "estado": "corriendo"}\n[>] s1 carga [local/shell]: echo\n'
                 'lanzado application_1700000000000_0007 y application_1700000000000_0003\n'
                 '##BNX {"ruta": "s1", "estado": "ok"}\n##BNX {"ruta": "s2", "estado": "corriendo"}\n'
                 '##BNX {"ruta": "s2/a", "estado": "fallo"}\n[x] s2 termino con codigo 1\n##BNX {"ruta": "s2", "estado": "fallo"}\n')
    r = mon.resumen_log(str(p))
    assert r["tipo"] == "orquestador" and r["estado"] == "fallo"
    assert [(j["ruta"], j["estado"]) for j in r["jobs"]] == [("s1", "ok"), ("s2", "fallo"), ("s2/a", "fallo")]
    assert r["jobs"][0]["nombre"] == "carga" and r["error_final"] == "[x] s2 termino con codigo 1"
    assert r["app_ids"] == ["application_1700000000000_0003", "application_1700000000000_0007"]


def test_carpetas_por_defecto_y_tipos(tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(mon, "RAIZ", str(tmp_path / "repo"))
    monkeypatch.delenv("BNX_MONITOR_DIRS", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    c = mon.carpetas_permitidas()
    r = os.path.realpath
    assert r(str(tmp_path / "tmp" / "bnx_runs")) in c and r(str(tmp_path / "repo" / "output")) in c
    assert r(str(tmp_path / "repo" / "logs")) in c
    (tmp_path / "tmp" / "bnx_runs").mkdir(parents=True)
    (tmp_path / "tmp" / "bnx_runs" / "20240101-000000-abc123.log").write_text("x\n")
    m = tmp_path / "repo" / "logs" / "2024_01"
    m.mkdir(parents=True)
    (m / "bnx_modelo_job_05_10_11_12.log").write_text("x\n")
    (tmp_path / "repo" / "logs" / "cadena.log").write_text("x\n")
    (tmp_path / "repo" / "logs" / "nota.md").write_text("x\n")
    tipos = {f["nombre"]: f["tipo"] for f in mon.fuentes_logs()}
    assert tipos == {"20240101-000000-abc123.log": "orquestador", "bnx_modelo_job_05_10_11_12.log": "mlops",
                     "cadena.log": "otro"}

# ------------------------------------------------------------------ refresco cada 2 s: tail por offset, cache, vista unida
def test_tail_offset_con_tope_de_bytes_no_lee_todo(carpeta):
    p = carpeta / "g.log"
    p.write_text("".join("linea %05d\n" % i for i in range(20000)))  # ~220 KB
    r0 = mon.leer_log(str(p), ultimas=2)
    assert r0["lineas"] == ["linea 19998", "linea 19999"]
    with open(p, "a") as f:
        f.write("nueva 1\nnueva 2\n")
    r = mon.leer_log(str(p), offset=r0["offset"])
    assert r["lineas"] == ["nueva 1", "nueva 2"] and r["offset"] == p.stat().st_size
    # desde el inicio: una respuesta nunca pasa del tope de bytes; el offset avanza para pedir el resto
    r1 = mon.leer_log(str(p), offset=0, max_bytes=2048)
    assert r1["offset"] <= 2048 and len(r1["lineas"]) == r1["offset"] // 12 and r1["lineas"][0] == "linea 00000"
    r2 = mon.leer_log(str(p), offset=r1["offset"], max_bytes=2048)
    assert r2["lineas"][0] == "linea %05d" % len(r1["lineas"])
    # sin offset solo se leen los ultimos bytes aunque el archivo sea grande
    with mock.patch.object(mon, "MAX_BYTES_LECTURA", 1024):
        r3 = mon.leer_log(str(p))
        assert len(r3["lineas"]) <= 1024 // 12 + 1 and r3["lineas"][-1] == "nueva 2"
def test_resumen_solo_reanaliza_si_el_archivo_cambia(carpeta):
    p = carpeta / "bnx_m_job_01_02_03_04.log"
    p.write_text(MLOPS)
    with mock.patch.object(mon, "_resumen_log_sin_cache", wraps=mon._resumen_log_sin_cache) as m:
        a = mon.resumen_log(str(p))
        b = mon.resumen_log(str(p))
        assert m.call_count == 1 and a == b
        with open(p, "a") as f:
            f.write("[kernel] FIN OK job_c en 1.0 s | log: /tmp/x/job_c.log\n")
        c = mon.resumen_log(str(p))
        assert m.call_count == 2 and c != a
@sin_yarn
def test_yarn_apps_cache_y_sin_llamadas_solapadas(fake_yarn):
    st, r = mon.handle("yarn_apps", {})
    st, r2 = mon.handle("yarn_apps", {"solo_mios": "1"})
    assert len(_invocaciones(fake_yarn)) == 1 and len(r2["apps"]) == 2 and r2["edad"] >= 0 and r2["actualizado"] == r["actualizado"]
    mon.handle("yarn_apps", {"estados": "FAILED"})            # otros estados: otra consulta
    assert len(_invocaciones(fake_yarn)) == 2
    mon.handle("yarn_apps", {"fresco": "1"})                  # fresco ignora el cache
    assert len(_invocaciones(fake_yarn)) == 3
    with mock.patch.object(mon, "YARN_CACHE_SEG", 0):         # cache vencido: consulta de nuevo
        mon.handle("yarn_apps", {})
    assert len(_invocaciones(fake_yarn)) == 4
    # 6 peticiones simultaneas de un portal con varios navegadores: una sola llamada a yarn
    mon._YARN_CACHE.clear()
    antes = len(_invocaciones(fake_yarn))
    hilos = [threading.Thread(target=mon.handle, args=("yarn_apps", {})) for _ in range(6)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(_invocaciones(fake_yarn)) == antes + 1
def test_todos_vista_unida_filtros_y_origen(carpeta, tmp_path, monkeypatch):
    monkeypatch.setattr(mon, "carpetas_permitidas", lambda: [os.path.realpath(str(carpeta))])
    import time as _t
    a = carpeta / "a.log"
    b = carpeta / "b.log"
    viejo = carpeta / "viejo.log"
    a.write_text("INFO a1\nERROR a2\n")
    b.write_text("[kernel] b1\nINFO b2\n")
    viejo.write_text("ERROR viejo\n")
    os.utime(str(viejo), (_t.time() - 7200, _t.time() - 7200))
    r = mon.leer_todos(minutos=10)
    assert r["archivos"] == 2 and sorted(r["lineas"]) == ["[a.log] ERROR a2", "[a.log] INFO a1", "[b.log] INFO b2", "[b.log] [kernel] b1"]
    assert not any("viejo" in ln for ln in r["lineas"])
    # incremental con cursores: solo lo nuevo, con prefijo
    with open(a, "a") as f:
        f.write("ERROR a3\n")
    r2 = mon.leer_todos(minutos=10, cursores=r["cursores"])
    assert r2["lineas"] == ["[a.log] ERROR a3"]
    assert mon.leer_todos(minutos=10, cursores=r2["cursores"])["lineas"] == []
    # filtros
    assert mon.leer_todos(minutos=10, filtro="ERROR")["lineas"] == ["[a.log] ERROR a2", "[a.log] ERROR a3"]
    assert sorted(mon.leer_todos(minutos=10, filtro="ERROR,[kernel]")["lineas"]) == \
        ["[a.log] ERROR a2", "[a.log] ERROR a3", "[b.log] [kernel] b1"]
    # origen: estos logs son 'otro'; un origen distinto no devuelve nada
    assert mon.leer_todos(origen="mlops", minutos=10)["lineas"] == []
    assert mon.leer_todos(origen="otro", minutos=10)["archivos"] == 2
    with pytest.raises(mon.MonitorError):
        mon.leer_todos(origen="x;rm")
    # tope de lineas
    assert len(mon.leer_todos(minutos=10, max_lineas=2)["lineas"]) == 2
def test_todos_respeta_whitelist_y_cursores_ajenos(carpeta, tmp_path, monkeypatch):
    monkeypatch.setattr(mon, "carpetas_permitidas", lambda: [os.path.realpath(str(carpeta))])
    fuera = tmp_path / "fuera"
    fuera.mkdir()
    (fuera / "secreto.log").write_text("ERROR secreto\n")
    (carpeta / "ok.log").write_text("ERROR ok\n")
    r = mon.leer_todos(minutos=10, cursores={str(fuera / "secreto.log"): 0})
    assert r["lineas"] == ["[ok.log] ERROR ok"] and str(fuera / "secreto.log") not in r["cursores"]
    st, r = mon.handle("todos", {"minutos": "10", "cursores": json.dumps({str(fuera / "secreto.log"): 0})})
    assert st == 200 and all("secreto" not in ln for ln in r["lineas"])
    assert mon.handle("todos", {"origen": "zzz"})[0] == 400
def test_todos_por_http_y_guarda_local(srv, carpeta, monkeypatch):
    import serve_ui
    monkeypatch.setattr(mon, "carpetas_permitidas", lambda: [os.path.realpath(str(carpeta))])
    (carpeta / "h.log").write_text("ERROR h\n")
    st, b = _http(srv + "/api/monitor/todos", "POST", {"minutos": 10, "filtro": "ERROR"})
    assert st == 200 and json.loads(b)["lineas"] == ["[h.log] ERROR h"]
    with mock.patch.object(serve_ui.BNXHandler, "_orq_local_only", return_value="solo local"):
        st, b = _http(srv + "/api/monitor/todos", "POST", {})
        assert st == 403 and json.loads(b) == {"ok": False, "error": "solo local"}

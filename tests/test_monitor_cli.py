"""CLI del Monitor (tools/bnx_monitor.py): subprocess contra el yarn falso y logs sinteticos de test_monitor."""
import ast
import io
import os
import shutil
import stat
import subprocess
import sys
import zipfile
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_monitor import FAKE_YARN, MLOPS, APP_OK, APP_OTRO, APP_NO, APP_TRAZA  # noqa: E402
FUENTE = os.path.join(ROOT, "tools", "bnx_monitor.py")
sin_yarn = pytest.mark.skipif(os.name == "nt", reason="usa un yarn falso (sh)")


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Copia suelta del archivo (como en el servidor), yarn falso en PATH, carpeta de logs permitida."""
    solo = tmp_path / "solo"
    solo.mkdir()
    shutil.copy(FUENTE, str(solo / "bnx_monitor.py"))
    b = tmp_path / "bin"
    b.mkdir()
    y = b / "yarn"
    y.write_text(FAKE_YARN)
    y.chmod(y.stat().st_mode | stat.S_IEXEC)
    logs = tmp_path / "logs_ok"
    logs.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BNX_", "PYTHON"))}
    env.update(PATH=str(b) + os.pathsep + env.get("PATH", ""), BNX_FAKE_LOG=str(tmp_path / "inv.txt"),
               BNX_MONITOR_DIRS=str(logs), LOGNAME="usr_a", USER="usr_a", JAVA_TOOL_OPTIONS="-Xmx1g", NO_COLOR="1")
    return {"script": str(solo / "bnx_monitor.py"), "env": env, "logs": logs, "inv": tmp_path / "inv.txt",
            "cwd": str(tmp_path)}


def cli(e, *args, entrada=None, extra_env=None, aislado=True):
    env = dict(e["env"])
    env.update(extra_env or {})
    cmd = [sys.executable] + (["-I", "-S"] if aislado else []) + [e["script"]] + list(args)
    return subprocess.run(cmd, cwd=e["cwd"], env=env, input=entrada, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=60)


def _inv(e):
    return e["inv"].read_text().splitlines() if e["inv"].exists() else []


# ------------------------------------------------------------------ archivo unico
def test_sintaxis_python38_y_sin_imports_del_repo():
    arbol = ast.parse(open(FUENTE, encoding="utf-8").read(), feature_version=(3, 8))
    prop = {"src", "tools", "ui", "serve_ui"}
    ext = {"argparse", "collections", "datetime", "getpass", "json", "os", "re", "shutil", "subprocess", "sys",
           "tempfile", "threading", "time"}
    mods = set()
    for n in ast.walk(arbol):
        if isinstance(n, ast.Import):
            mods.update(a.name.split(".")[0] for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            assert n.level == 0
            mods.add(n.module.split(".")[0])
    assert not (mods & prop) and mods <= ext, mods


def test_tamano_razonable_para_pegar_por_partes():
    assert os.path.getsize(FUENTE) < 45000


def test_aislado_sin_site_packages_y_desde_otra_carpeta(entorno):
    r = cli(entorno, "info")
    assert r.returncode == 0, r.stderr
    assert "Usuario: usr_a" in r.stdout and str(entorno["logs"]) in r.stdout
    assert "Traceback" not in r.stderr


def test_sin_subcomando_muestra_ayuda(entorno):
    r = cli(entorno)
    assert r.returncode == 2 and "yarn-logs" in r.stdout and "matar" in r.stdout


def test_misma_logica_que_el_portal():
    from src import monitor as mon, bank_guard as bg
    assert mon._FUENTE == FUENTE and mon.handle.__module__ == "src.monitor"
    assert mon._VARS_JVM == bg._VARS_JVM and mon._RUIDO_JVM == bg._RUIDO_JVM and mon._RUIDO_WARN == bg._RUIDO_WARN
    muestra = ("Picked up JAVA_TOOL_OPTIONS: -Xmx1g\nWARNING: YARN_OPTS has been replaced by HADOOP_OPTS\n"
               "WARN util.NativeCodeLoader: x\nlinea util\n  NOTE: Picked up _JAVA_OPTIONS\n")
    assert mon._sin_ruido(muestra) == bg._sin_ruido(muestra) == "linea util"


def test_paquete_mlops_incluye_el_monitor_y_las_notas():
    from src import mlops_pkg as mp
    datos, _ = mp.build_mlops_package()
    z = zipfile.ZipFile(io.BytesIO(datos))
    nombres = [n for n in z.namelist() if n.endswith("/bnx_monitor.py") or n == "bnx_monitor.py"]
    assert len(nombres) == 1
    assert z.read(nombres[0]).decode("utf-8") == open(FUENTE, encoding="utf-8").read()
    notas = [n for n in z.namelist() if n.endswith("NOTAS_EJECUCION.md")][0]
    txt = z.read(notas).decode("utf-8")
    assert "python3 bnx_monitor.py yarn --watch 10" in txt and "resumen" in txt


# ------------------------------------------------------------------ YARN
@sin_yarn
def test_yarn_lista_mis_apps_y_todos(entorno):
    r = cli(entorno, "yarn")
    assert r.returncode == 0, r.stderr
    assert APP_OK in r.stdout and "application_1700000000000_0003" in r.stdout and APP_OTRO not in r.stdout
    assert "Picked up" not in r.stdout + r.stderr and "YARN_OPTS" not in r.stdout + r.stderr
    r = cli(entorno, "yarn", "--todos")
    assert APP_OTRO in r.stdout and "3 aplicacion(es)" in r.stdout
    r = cli(entorno, "yarn", "--estados", "RUNNING;rm")
    assert r.returncode == 1 and "Estado YARN no valido" in r.stderr


@sin_yarn
def test_yarn_watch_refresca(entorno):
    r = cli(entorno, "yarn", "--watch", "1", "--ciclos", "2")
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("Actualizado ") == 2
    assert sum(1 for x in _inv(entorno) if x.startswith("application -list")) == 2


@sin_yarn
def test_estado_muestra_diagnostics(entorno):
    r = cli(entorno, "estado", APP_OK)
    assert r.returncode == 0, r.stderr
    assert "Estado: FAILED" in r.stdout and "Diagnostics:" in r.stdout
    assert "  Application failed due to: AM Container exited with 1" in r.stdout
    assert "2048 MB-seconds" in r.stdout
    r = cli(entorno, "estado", APP_NO)
    assert r.returncode == 1 and "no existe en el cluster" in r.stderr
    r = cli(entorno, "estado", APP_TRAZA)
    assert r.returncode == 1 and "kinit" in r.stderr and "IllegalAccess" not in r.stderr + r.stdout


@sin_yarn
@pytest.mark.parametrize("malo", ["app_1", "application_1_2; rm -rf /", "../x"])
def test_id_invalido_no_llega_a_yarn(entorno, malo):
    for sub in ("estado", "yarn-logs", "matar"):
        r = cli(entorno, sub, malo, extra_env={"BNX_MONITOR_PERMITIR_KILL": "1"})
        assert r.returncode == 1 and "ID de aplicacion invalido" in r.stderr
    assert _inv(entorno) == []


@sin_yarn
def test_yarn_logs_tope_y_errores(entorno):
    r = cli(entorno, "yarn-logs", APP_OK, "--max-lineas", "10")
    assert r.returncode == 0 and len(r.stdout.splitlines()) == 10 and "ultimas 10 de 33" in r.stderr
    r = cli(entorno, "yarn-logs", APP_OK, "--errores")
    assert r.stdout.splitlines() == ["INFO linea 29", "INFO linea 30", "ERROR fallo en executor",
                                     "java.lang.RuntimeException: boom", "INFO despues"]
    r = cli(entorno, "yarn-logs", APP_OK, "--filtro", "Exception")
    assert r.stdout.splitlines() == ["java.lang.RuntimeException: boom"]


def test_sin_yarn_mensaje_claro_y_logs_locales_siguen(entorno, tmp_path):
    vacio = tmp_path / "vacio"
    vacio.mkdir()
    # PATH con solo el directorio del interprete: no hay yarn
    py_dir = os.path.dirname(sys.executable)
    for sub in (["yarn"], ["estado", APP_OK], ["yarn-logs", APP_OK]):
        r = cli(entorno, *sub, extra_env={"PATH": py_dir})
        assert r.returncode == 1 and "yarn no esta disponible" in r.stderr and "Traceback" not in r.stderr
    (entorno["logs"] / "a.log").write_text("hola\n")
    r = cli(entorno, "log", str(entorno["logs"] / "a.log"), extra_env={"PATH": py_dir})
    assert r.returncode == 0 and r.stdout.strip() == "hola"
    assert "NO disponible" in cli(entorno, "info", extra_env={"PATH": py_dir}).stdout


# ------------------------------------------------------------------ kill
@sin_yarn
def test_matar_guardas(entorno):
    r = cli(entorno, "matar", APP_OK, "--si")
    assert r.returncode == 1 and "BNX_MONITOR_PERMITIR_KILL=1" in r.stderr and _inv(entorno) == []
    k = {"BNX_MONITOR_PERMITIR_KILL": "1"}
    r = cli(entorno, "matar", APP_OTRO, "--si", extra_env=k)
    assert r.returncode == 1 and "usr_a" in r.stderr and "otro_u" in r.stderr
    assert not any("-kill" in x for x in _inv(entorno))
    r = cli(entorno, "matar", APP_OK, extra_env=k, entrada="")      # sin TTY y sin --si
    assert r.returncode == 1 and "--si" in r.stderr
    assert not any("-kill" in x for x in _inv(entorno))
    r = cli(entorno, "matar", APP_OK, "--si", extra_env=k)
    assert r.returncode == 0, r.stderr
    assert "Listo" in r.stdout and any("-kill " + APP_OK in x for x in _inv(entorno))


@sin_yarn
def test_matar_confirmacion_interactiva(entorno):
    pty = pytest.importorskip("pty")
    k = {"BNX_MONITOR_PERMITIR_KILL": "1"}
    for resp, mata in ((b"no\n", False), (b"si\n", True)):
        e = dict(entorno["env"])
        e.update(k)
        m, s = pty.openpty()
        p = subprocess.Popen([sys.executable, "-I", "-S", entorno["script"], "matar", APP_OK], stdin=s, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=e, cwd=entorno["cwd"], universal_newlines=True)
        os.write(m, resp)
        out, err = p.communicate(timeout=60)
        os.close(m)
        os.close(s)
        assert "Nombre: job_a   Usuario: usr_a" in out
        assert any("-kill " + APP_OK in x for x in _inv(entorno)) is mata
        assert (p.returncode == 0) is mata


# ------------------------------------------------------------------ logs locales
def test_fuentes_y_whitelist(entorno, tmp_path):
    (entorno["logs"] / "uno.log").write_text("x\n")
    r = cli(entorno, "fuentes")
    assert r.returncode == 0 and "uno.log" in r.stdout and "TIPO" in r.stdout
    fuera = tmp_path / "fuera.log"
    fuera.write_text("secreto\n")
    for sub in ("log", "resumen"):
        r = cli(entorno, sub, str(fuera))
        assert r.returncode == 1 and "Ruta no permitida" in r.stderr and "secreto" not in r.stdout
    r = cli(entorno, "log", str(entorno["logs"] / "no_existe.log"))
    assert r.returncode == 1 and "no existe" in r.stderr
    r = cli(entorno, "log", str(entorno["logs"] / ".." / "fuera.log"))
    assert r.returncode == 1 and "Ruta no permitida" in r.stderr
    sin = cli(entorno, "fuentes", extra_env={"BNX_MONITOR_DIRS": str(tmp_path / "vacia"), "TMPDIR": str(tmp_path / "vacia"),
                                                  "TEMP": str(tmp_path / "vacia")})
    assert "No hay logs" in sin.stdout


@pytest.mark.skipif(os.name == "nt", reason="symlinks")
def test_symlink_fuera_rechazado(entorno, tmp_path):
    fuera = tmp_path / "fuera.log"
    fuera.write_text("secreto\n")
    os.symlink(str(fuera), str(entorno["logs"] / "enlace.log"))
    r = cli(entorno, "log", str(entorno["logs"] / "enlace.log"))
    assert r.returncode == 1 and "Ruta no permitida" in r.stderr


def test_log_filtros_y_lineas(entorno):
    p = entorno["logs"] / "f.log"
    p.write_text("INFO a\nERROR b\n[kernel] c\n[spark] d\nTraceback (most recent call last):\nboom y\n"
                 "[diag-escritura] e\n[limpieza] f\n[cadena] g\nerror minuscula\n")
    assert cli(entorno, "log", str(p), "-n", "2").stdout.splitlines() == ["[cadena] g", "error minuscula"]
    assert cli(entorno, "log", str(p), "--filtro", "ERROR").stdout.splitlines() == ["ERROR b", "error minuscula"]
    for f in ("[kernel]", "[spark]", "[diag-escritura]", "[limpieza]", "[cadena]", "Traceback"):
        sal = cli(entorno, "log", str(p), "--filtro", f).stdout.splitlines()
        assert len(sal) == 1 and f.lower() in sal[0].lower(), f
    assert cli(entorno, "log", str(p), "--filtro", "[kernel]", "--filtro", "[spark]").stdout.splitlines() == \
        ["[kernel] c", "[spark] d"]
    r = cli(entorno, "log", str(p), "--filtro", "x" * 101)
    assert r.returncode == 1 and "demasiado largo" in r.stderr


def test_log_seguir_solo_lineas_nuevas(entorno):
    p = entorno["logs"] / "s.log"
    p.write_text("linea 1\nlinea 2\n")
    cmd = [sys.executable, "-I", "-S", entorno["script"], "log", str(p), "--seguir", "--intervalo", "0.3", "--filtro", "ERROR"]
    proc = subprocess.Popen(cmd, cwd=entorno["cwd"], env=entorno["env"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True)
    import time
    time.sleep(1.0)
    with open(str(p), "a") as f:
        f.write("INFO x\nERROR nuevo\n")
    time.sleep(1.2)
    proc.terminate()
    out, _ = proc.communicate(timeout=30)
    assert out.splitlines() == ["ERROR nuevo"]


def test_seguir_con_ciclos_termina(entorno):
    p = entorno["logs"] / "c.log"
    p.write_text("a\n")
    r = cli(entorno, "log", str(p), "--seguir", "--intervalo", "0.1", "--ciclos", "2")
    assert r.returncode == 0 and r.stdout == "a\n"


def test_resumen_mlops_y_orquestador(entorno):
    p = entorno["logs"] / "bnx_m_job_01_02_03_04.log"
    p.write_text(MLOPS + "RESULTADO jobs del banco: 1 OK, 1 con error, 1 saltados.\n"
                 "lanzado application_1700000000000_0007\n")
    r = cli(entorno, "resumen", str(p))
    assert r.returncode == 0, r.stderr
    assert "Tipo: mlops   Estado: ERROR" in r.stdout
    assert "Jobs: 1 OK, 1 con ERROR, 3 en total" in r.stdout
    assert "Error exacto: [kernel] FIN ERROR job_b en 3.0 s: ValueError: columna x | log: /tmp/x/job_b.log" in r.stdout
    assert "application_1700000000000_0007" in r.stdout
    o = entorno["logs"] / "orq.log"
    o.write_text('##BNX {"ruta": "s1", "estado": "ok"}\n##BNX {"ruta": "s2", "estado": "fallo"}\n[x] s2 termino con codigo 1\n')
    r = cli(entorno, "resumen", str(o))
    assert "Tipo: orquestador   Estado: ERROR" in r.stdout and "Error exacto: [x] s2 termino con codigo 1" in r.stdout


def test_ejecucion_normal_con_site_y_sin_color_en_pipe(entorno):
    p = entorno["logs"] / "e.log"
    p.write_text("ERROR b\n")
    r = cli(entorno, "log", str(p), aislado=False, extra_env={"NO_COLOR": ""})
    assert r.stdout == "ERROR b\n" and "\033" not in r.stdout


def test_seguir_intervalo_por_defecto_2s():
    from src import monitor as mon
    p = mon._parser()
    assert p.parse_args(["log", "x", "--seguir"]).intervalo == 2.0
    assert p.parse_args(["todos", "--seguir"]).intervalo == 2.0
def test_todos_cli_origen_filtro_y_seguir(entorno, tmp_path):
    vacio = tmp_path / "tmp_vacio"
    vacio.mkdir()
    entorno["env"].update(TMPDIR=str(vacio), TEMP=str(vacio), TMP=str(vacio))  # sin bnx_runs reales
    a = entorno["logs"] / "a.log"
    a.write_text("INFO a1\nERROR a2\n")
    r = cli(entorno, "todos", "--filtro", "ERROR")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["[a.log] ERROR a2"]
    r = cli(entorno, "todos", "--origen", "mlops")
    assert r.returncode == 0 and "Ningun log cambio" in r.stdout
    cmd = [sys.executable, "-I", "-S", entorno["script"], "todos", "--seguir", "--intervalo", "0.3", "--filtro", "ERROR"]
    proc = subprocess.Popen(cmd, cwd=entorno["cwd"], env=entorno["env"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True)
    import time
    time.sleep(1.0)
    with open(str(a), "a") as f:
        f.write("INFO x\nERROR nuevo\n")
    time.sleep(1.2)
    proc.terminate()
    out, _ = proc.communicate(timeout=30)
    assert out.splitlines() == ["[a.log] ERROR a2", "[a.log] ERROR nuevo"]
# ------------------------------------------------------------------ ayuda de la pagina
def test_comandos_del_panel_de_ayuda_los_acepta_la_cli():
    import re
    import shlex
    from src import monitor as mon
    comp = os.path.join(ROOT, "ui", "src", "components")
    jsx = open(os.path.join(comp, "GuiaMonitorPanel.jsx"), encoding="utf-8").read()
    tarjeta = open(os.path.join(comp, "TerminalMonitorCard.jsx"), encoding="utf-8").read()
    assert "<TerminalMonitorCard" in open(os.path.join(comp, "MonitorPage.jsx"), encoding="utf-8").read()
    assert "nohup" in tarjeta and "tail -f" in tarjeta and "$env:BNX_MONITOR_DIRS" in tarjeta and "export BNX_MONITOR_DIRS" in tarjeta
    jsx = jsx + "\n" + tarjeta
    assert "BNX_MONITOR_DIRS" in jsx and "BNX_PERMITIR_EJECUCION_REMOTA=1" in jsx and "BNX_MONITOR_PERMITIR_KILL=1" in jsx
    cmds = re.findall(r'texto="([^"]+)"', jsx)
    propios = [c for c in cmds if "bnx_monitor.py" in c and not c.startswith("scp ")]
    subs = set()
    for c in propios:
        c = re.sub(r"application_<[^>]+>_<[^>]+>", APP_OK, c)
        c = re.sub(r"<[^>]+>", "x", c)
        c = re.sub(r"\s+(2?>\s*\S+.*|&)$", "", c)             # redireccion y '&' de nohup: no son de la CLI
        toks = shlex.split(c)
        while "=" in toks[0] and not toks[0].startswith("-"):
            toks.pop(0)                                   # VAR=valor delante del comando
        if toks[0] == "nohup":
            toks.pop(0)
        assert toks[:2] in (["python3", "bnx_monitor.py"], ["python", "bnx_monitor.py"]), c
        a = mon._parser().parse_args(toks[2:])            # SystemExit si la sintaxis no existe
        assert a.f
        subs.add(toks[2])
    assert len(propios) >= 6 and {"yarn", "estado", "yarn-logs", "fuentes", "info", "log", "resumen", "matar"} <= subs
    assert "todos" in subs
    assert "yarn --watch 10" in " ".join(propios)

#!/usr/bin/env python3
# tools/bnx_monitor.py
"""
Monitor BNX en terminal (y fuente unica de la logica del Monitor del portal: src/monitor.py la carga).
UN SOLO ARCHIVO, solo libreria estandar de Python 3.8+: se copia a mano al servidor y se corre desde cualquier carpeta.

  python3 bnx_monitor.py yarn [--todos] [--estados RUNNING,FAILED] [--watch 10]   aplicaciones YARN (mias por defecto)
  python3 bnx_monitor.py estado <application_id>                                  detalle + Diagnostics
  python3 bnx_monitor.py yarn-logs <application_id> [--errores] [--max-lineas N]  yarn logs con filtro y tope
  python3 bnx_monitor.py fuentes                                                  logs en las carpetas permitidas
  python3 bnx_monitor.py log <ruta> [--filtro ERROR] [--seguir]                   ultimas lineas / seguir (tail -f)
  python3 bnx_monitor.py todos [--origen mlops] [--seguir]                        vista unida de los logs que cambiaron
  python3 bnx_monitor.py resumen <ruta>                                           jobs OK/ERROR y linea exacta del error
  python3 bnx_monitor.py matar <application_id> [--si]                            solo con BNX_MONITOR_PERMITIR_KILL=1
  python3 bnx_monitor.py info                                                     yarn, usuario, kill y carpetas

Carpetas de logs permitidas: <raiz>/output, <raiz>/logs, <tmp>/bnx_runs y las de BNX_MONITOR_DIRS (separadas por
os.pathsep). Los IDs de aplicacion se validan antes de lanzar yarn (sin shell). Nunca se muestra una traza Java.
Funciones del Monitor (handle, leer_log, resumen_log, yarn_*): las usa el portal (/api/monitor/*) y esta CLI.
"""
import collections
import datetime
import getpass
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading

import sys
import time

# Ruido que la JVM/yarn imprimen siempre (mismo criterio que src/bank_guard._sin_ruido; un test lo compara).
_RUIDO_JVM = ("Picked up JAVA_TOOL_OPTIONS", "Picked up _JAVA_OPTIONS", "Picked up JDK_JAVA_OPTIONS",
              "NOTE: Picked up", "WARNING: YARN_OPTS has been replaced", "WARNING: HADOOP_OPTS")
_RUIDO_WARN = ("WARN util.NativeCodeLoader", "WARN NativeCodeLoader")
_VARS_JVM = ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS")


def _sin_ruido(txt):
    out = []
    for ln in (txt or "").splitlines():
        t = ln.strip()
        if t.startswith(_RUIDO_JVM) or (t.startswith(_RUIDO_WARN) or ("WARN" in t[:40] and "NativeCodeLoader" in t)):
            continue
        out.append(ln)
    return "\n".join(out)


def _raiz():
    """Raiz del proyecto: padre de tools/ o src/; si el archivo esta suelto (paquete MLOps), su propia carpeta."""
    d = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(d) if os.path.basename(d) in ("tools", "src") else d


RAIZ = _raiz()

APP_ID_RE = re.compile(r"application_\d{10,16}_\d{3,8}")
ESTADOS_YARN = ("NEW", "NEW_SAVING", "SUBMITTED", "ACCEPTED", "RUNNING", "FINISHED", "FAILED", "KILLED")
FILTROS = {"ERROR", "Exception", "Traceback", "[diag-escritura]", "[limpieza]", "[cadena]", "[kernel]", "[spark]"}
MAX_BYTES_LECTURA = 256 * 1024
MAX_BYTES_RESUMEN = 8 * 1024 * 1024
MAX_BYTES_DESCARGA = 50 * 1024 * 1024
MAX_BYTES_YARN_LOGS = 20 * 1024 * 1024
MAX_LINEAS_YARN_LOGS = 2000
MAX_ARCHIVOS = 500
MAX_PROFUNDIDAD = 4
TIMEOUT_YARN = 30
TIMEOUT_YARN_LOGS = 60
MAX_BYTES_TODOS = 512 * 1024      # tope de bytes leidos por respuesta en la vista unida
MAX_BYTES_TODOS_ARCHIVO = 64 * 1024
MAX_ARCHIVOS_TODOS = 40
MAX_LINEAS_TODOS = 2000
YARN_CACHE_SEG = 5                # el portal comparte el resultado de `yarn application -list` este tiempo
ACCIONES_ESCRITURA = {"yarn_kill"}

_MSG_NO_YARN = ("El comando yarn no esta disponible en esta maquina (no esta en el PATH). "
                "Los logs locales siguen disponibles; para ver el cluster ejecute el portal en un nodo borde con yarn.")
_MSG_YARN_FALLO = ("YARN no pudo consultar la aplicacion: revise el ID completo y que el ticket Kerberos "
                   "este vigente (kinit)")
_MSG_ID = "ID de aplicacion invalido: debe ser application_<marca>_<numero> completo"


class MonitorError(Exception):
    def __init__(self, mensaje, status=400, extra=None):
        Exception.__init__(self, mensaje)
        self.mensaje = mensaje
        self.status = status
        self.extra = extra or {}


# ---------------------------------------------------------------- carpetas permitidas
def carpetas_permitidas():
    """Carpetas (ya con realpath) de las que se pueden leer logs. Se recalcula en cada llamada."""
    out = [os.path.join(RAIZ, "output"), os.path.join(RAIZ, "logs"),
           os.path.join(tempfile.gettempdir(), "bnx_runs")]
    for e in os.environ.get("BNX_MONITOR_DIRS", "").split(os.pathsep):
        if e.strip():
            out.append(e.strip())
    res = []
    for c in out:
        r = os.path.realpath(c)
        if r not in res:
            res.append(r)
    return res


def ruta_segura(ruta):
    """Devuelve la ruta real de un archivo regular dentro de las carpetas permitidas o lanza MonitorError."""
    if not isinstance(ruta, str) or not ruta.strip() or "\x00" in ruta:
        raise MonitorError("Indique la ruta del log.", 400)
    p = os.path.realpath(ruta.strip())
    if not any(p == b or p.startswith(b + os.sep) for b in carpetas_permitidas()):
        raise MonitorError("Ruta no permitida: solo se leen logs de las carpetas del Monitor "
                           "(output/, logs/, bnx_runs o BNX_MONITOR_DIRS).", 403)
    if not os.path.exists(p):
        raise MonitorError("El archivo no existe.", 404)
    if not os.path.isfile(p):
        raise MonitorError("La ruta no es un archivo regular.", 400)
    return p


# ---------------------------------------------------------------- listado de fuentes
_RE_MLOPS_NOMBRE = re.compile(r"_\d{2}_\d{2}_\d{2}_\d{2}\.log$")
_RE_MLOPS_DIR = re.compile(r"(^|[\\/])\d{4}_\d{2}$")


def _tipo_log(ruta):
    d = os.path.dirname(ruta)
    n = os.path.basename(ruta)
    if os.path.basename(d) == "bnx_runs":
        return "orquestador"
    if _RE_MLOPS_NOMBRE.search(n) or (_RE_MLOPS_DIR.search(d) and n.endswith(".log")):
        return "mlops"
    return "otro"


ORIGENES = ("mlops", "orquestador", "grafos")
def _origen_log(ruta, tipo):
    """Origen del log: mlops, orquestador, grafos (ejecuciones de grafos convertidos que dejan su .log en output/) u otro."""
    if tipo in ("mlops", "orquestador"):
        return tipo
    base = os.path.realpath(os.path.join(RAIZ, "output"))
    if ruta.startswith(base + os.sep):
        return "grafos"
    return "otro"
def fuentes_logs():
    """Logs encontrados en las carpetas permitidas, el mas reciente primero."""
    res = []
    for base in carpetas_permitidas():
        if not os.path.isdir(base):
            continue
        nivel_base = base.rstrip(os.sep).count(os.sep)
        for dp, dns, fns in os.walk(base, followlinks=False):
            if dp.count(os.sep) - nivel_base >= MAX_PROFUNDIDAD:
                dns[:] = []
            for fn in fns:
                if not fn.lower().endswith((".log", ".txt", ".out")):
                    continue
                try:
                    p = ruta_segura(os.path.join(dp, fn))
                    st = os.stat(p)
                except (MonitorError, OSError):
                    continue
                res.append({"ruta": p, "nombre": fn, "bytes": st.st_size, "mtime": st.st_mtime,
                            "tipo": _tipo_log(p), "origen": _origen_log(p, _tipo_log(p))})
                if len(res) >= MAX_ARCHIVOS:
                    break
            if len(res) >= MAX_ARCHIVOS:
                break
        if len(res) >= MAX_ARCHIVOS:
            break
    res.sort(key=lambda r: r["mtime"], reverse=True)
    return res


# ---------------------------------------------------------------- lectura incremental
def _terminos_filtro(filtro):
    if filtro is None:
        return []
    if isinstance(filtro, (list, tuple)):
        ts = [str(t) for t in filtro if str(t)]
    else:
        f = str(filtro)
        partes = [t.strip() for t in f.split(",") if t.strip()]
        ts = partes if partes and all(t in FILTROS for t in partes) else ([f] if f.strip() else [])
    for t in ts:
        if len(t) > 100:
            raise MonitorError("El filtro es demasiado largo (maximo 100 caracteres).", 400)
    return [t.lower() for t in ts]


def _filtrar(lineas, terminos):
    if not terminos:
        return lineas
    return [ln for ln in lineas if any(t in ln.lower() for t in terminos)]


def _decodificar(b):
    return [ln.rstrip("\r") for ln in b.decode("utf-8", errors="replace").split("\n")]


def leer_log(ruta, offset=None, ultimas=200, filtro=None, max_bytes=MAX_BYTES_LECTURA):
    """Sin offset: ultimas N lineas. Con offset: solo lo nuevo desde ahi (lineas completas).
    Una linea sin '\\n' final no se entrega hasta que se complete."""
    p = ruta_segura(ruta)
    terminos = _terminos_filtro(filtro)
    max_bytes = max(1024, min(int(max_bytes or MAX_BYTES_LECTURA), MAX_BYTES_LECTURA))
    ultimas = max(1, min(int(ultimas or 200), 2000))
    reiniciado = False
    with open(p, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        if offset is None:
            ini = max(0, size - max_bytes)
        else:
            ini = max(0, int(offset))
            if ini > size:
                ini = 0
                reiniciado = True
        fh.seek(ini)
        datos = fh.read(max_bytes)
    if offset is None and ini > 0:
        nl = datos.find(b"\n")  # la primera linea quedo cortada por el seek
        datos = datos[nl + 1:] if nl >= 0 else b""
        ini = size - len(datos)
    k = datos.rfind(b"\n")
    if k >= 0:
        datos = datos[:k + 1]
    elif len(datos) < max_bytes:
        datos = b""  # linea todavia sin terminar: se entrega cuando se complete
    nuevo_offset = ini + len(datos)
    lineas = _decodificar(datos)
    if lineas and lineas[-1] == "":
        lineas.pop()
    lineas = [ln for ln in lineas if not ln.startswith("##BNX ")]
    lineas = _filtrar(lineas, terminos)
    if offset is None:
        lineas = lineas[-ultimas:]
    return {"ok": True, "lineas": lineas, "offset": nuevo_offset, "bytes": size, "reiniciado": reiniciado}


def leer_todos(origen=None, minutos=10, filtro=None, cursores=None, max_lineas=500, inicial=20):
    """Vista unida: lineas nuevas de los logs (de las carpetas permitidas) modificados en los ultimos `minutos`.
    `cursores` {ruta: offset} lo devuelve la llamada anterior; un log sin cursor entrega sus ultimas `inicial` lineas.
    Cada linea lleva el prefijo '[nombre] '. Lee a lo sumo MAX_BYTES_TODOS por llamada."""
    if origen and origen not in ORIGENES + ("otro",):
        raise MonitorError("Origen no valido: %s" % str(origen)[:30], 400)
    terminos = _terminos_filtro(filtro)  # valida el filtro una vez
    minutos = max(1, min(int(minutos or 10), 24 * 60))
    max_lineas = max(1, min(int(max_lineas or 500), MAX_LINEAS_TODOS))
    cursores = cursores if isinstance(cursores, dict) else {}
    limite = time.time() - minutos * 60
    fs = [f for f in fuentes_logs() if f["mtime"] >= limite and (not origen or f["origen"] == origen)]
    fs = sorted(fs[:MAX_ARCHIVOS_TODOS], key=lambda f: f["mtime"])
    nuevos, lineas, presupuesto = {}, [], MAX_BYTES_TODOS
    for f in fs:
        ruta = f["ruta"]
        cur = cursores.get(ruta)
        try:
            cur = None if cur is None else max(0, int(cur))
        except (TypeError, ValueError):
            cur = None
        if cur is not None and cur == f["bytes"]:
            nuevos[ruta] = cur
            continue
        if presupuesto <= 0:
            if cur is not None:
                nuevos[ruta] = cur  # se atiende en la proxima llamada
            continue
        try:
            r = leer_log(ruta, offset=cur, ultimas=inicial, filtro=terminos and [t for t in terminos] or None,
                         max_bytes=min(MAX_BYTES_TODOS_ARCHIVO, presupuesto))
        except (MonitorError, OSError):
            continue
        presupuesto -= max(1, r["offset"] - (cur or 0)) if cur is not None else MAX_BYTES_TODOS_ARCHIVO
        nuevos[ruta] = r["offset"]
        pref = "[%s] " % f["nombre"]
        lineas.extend(pref + ln for ln in r["lineas"])
    return {"ok": True, "lineas": lineas[-max_lineas:], "cursores": nuevos, "archivos": len(fs)}
# ---------------------------------------------------------------- resumen
def _leer_texto_resumen(p):
    size = os.path.getsize(p)
    with open(p, "rb") as fh:
        if size > MAX_BYTES_RESUMEN:
            fh.seek(size - MAX_BYTES_RESUMEN)
            fh.readline()
        return fh.read().decode("utf-8", errors="replace")


_RE_INICIO = re.compile(r"\[kernel\] INICIO (\S+) \((\d+)/(\d+)\)")
_RE_FIN_OK = re.compile(r"\[kernel\] FIN OK (\S+) en ([\d.]+) s")
_RE_FIN_ERR = re.compile(r"\[kernel\] FIN ERROR (\S+)(?: en ([\d.]+) s)?")
_RE_LOG = re.compile(r"\| log: (\S.*)$")
_RE_RESULTADO = re.compile(r"RESULTADO jobs del banco: (\d+) OK, (\d+) con error, (\d+) saltados")
_RE_TABLA = re.compile(r"^\s+(OK|ERROR)\s+(\S+)\s+([\d.]+) s\b\s*(.*)$")
_RE_ERROR_LIBRE = re.compile(r"ERROR|Exception|Traceback")
_RE_NOMBRE_PASO = re.compile(r"^\s*\[[>x-]\]\s+([^\s:]+) (.+?)(?: \[[^\]]*\])?:")


def _resumen_mlops(texto):
    jobs = collections.OrderedDict()
    total = None
    resultado = None
    error_final = None
    for ln in texto.splitlines():
        m = _RE_INICIO.search(ln)
        if m:
            jobs[m.group(1)] = {"nombre": m.group(1), "estado": "corriendo", "segundos": None, "error": None, "log": None}
            total = int(m.group(3))
            continue
        m = _RE_FIN_OK.search(ln)
        if m:
            j = jobs.setdefault(m.group(1), {"nombre": m.group(1), "estado": "ok", "segundos": None, "error": None, "log": None})
            j["estado"] = "ok"
            j["segundos"] = float(m.group(2))
            ml = _RE_LOG.search(ln)
            j["log"] = ml.group(1).strip() if ml else None
            continue
        m = _RE_FIN_ERR.search(ln)
        if m:
            j = jobs.setdefault(m.group(1), {"nombre": m.group(1), "estado": "fallo", "segundos": None, "error": None, "log": None})
            j["estado"] = "fallo"
            j["segundos"] = float(m.group(2)) if m.group(2) else None
            j["error"] = ln.strip()
            ml = _RE_LOG.search(ln)
            j["log"] = ml.group(1).strip() if ml else None
            error_final = ln.strip()
            continue
        m = _RE_RESULTADO.search(ln)
        if m:
            resultado = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            continue
        m = _RE_TABLA.match(ln)
        if m and m.group(2) not in jobs:
            jobs[m.group(2)] = {"nombre": m.group(2), "estado": "ok" if m.group(1) == "OK" else "fallo",
                                "segundos": float(m.group(3)), "error": (m.group(4) or None) if m.group(1) == "ERROR" else None,
                                "log": None}
    lista = list(jobs.values())
    if resultado is not None:
        estado = "fallo" if resultado[1] > 0 else "ok"
    elif any(j["estado"] == "corriendo" for j in lista):
        estado = "corriendo"
    elif any(j["estado"] == "fallo" for j in lista):
        estado = "fallo"
    elif lista and total is not None and len(lista) >= total:
        estado = "ok"
    else:
        estado = "desconocido"
    if error_final is None:
        for j in lista:
            if j["estado"] == "fallo" and j["error"]:
                error_final = j["error"]
    return estado, lista, error_final


def _resumen_orquestador(texto):
    estados = collections.OrderedDict()
    nombres = {}
    error_final = None
    for ln in texto.splitlines():
        if ln.startswith("##BNX "):
            try:
                ev = json.loads(ln[6:])
                estados[str(ev["ruta"])] = str(ev["estado"])
            except (ValueError, KeyError, TypeError):
                pass
            continue
        m = _RE_NOMBRE_PASO.match(ln)
        if m and m.group(1) not in nombres:
            nombres[m.group(1)] = m.group(2).strip()
        if error_final is None and (ln.lstrip().startswith("[x]") or "Traceback" in ln or "Error" in ln):
            error_final = ln.strip()[:500]
    jobs = []
    for ruta, est in estados.items():
        ultimo = ruta.rsplit("/", 1)[-1]
        jobs.append({"nombre": nombres.get(ultimo, ruta), "ruta": ruta, "estado": est, "segundos": None,
                     "error": None, "log": None, "subpaso": "/" in ruta})
    vals = [j["estado"] for j in jobs]
    if "fallo" in vals:
        estado = "fallo"
    elif "corriendo" in vals:
        estado = "corriendo"
    elif "cancelado" in vals:
        estado = "cancelado"
    elif vals:
        estado = "ok"
    else:
        estado = "desconocido"
    return estado, jobs, error_final


_RESUMEN_CACHE = collections.OrderedDict()   # ruta -> (firma, resultado)
def resumen_log(ruta):
    """Resumen de un log. Solo se vuelve a analizar si el archivo cambio (mtime/tamano): sirve para refrescar cada 2 s."""
    p = ruta_segura(ruta)
    st = os.stat(p)
    firma = (st.st_mtime, st.st_size)
    hit = _RESUMEN_CACHE.get(p)
    if hit and hit[0] == firma:
        return dict(hit[1])
    res = _resumen_log_sin_cache(p)
    _RESUMEN_CACHE[p] = (firma, res)
    while len(_RESUMEN_CACHE) > 64:
        _RESUMEN_CACHE.popitem(last=False)
    return dict(res)
def _resumen_log_sin_cache(p):
    texto = _leer_texto_resumen(p)
    app_ids = sorted(set(re.findall(r"application_\d{10,16}_\d{3,8}", texto)))
    tipo = _tipo_log(p)
    if "[kernel] INICIO" in texto or "RESULTADO jobs del banco" in texto:
        tipo = "mlops"
    elif "##BNX " in texto:
        tipo = "orquestador"
    if tipo == "orquestador":
        estado, jobs, error_final = _resumen_orquestador(texto)
    elif "[kernel] " in texto or "RESULTADO jobs del banco" in texto:
        estado, jobs, error_final = _resumen_mlops(texto)
    else:
        jobs = []
        error_final = None
        for ln in texto.splitlines():
            if _RE_ERROR_LIBRE.search(ln):
                error_final = ln.strip()[:500]
        estado = "fallo" if error_final else "desconocido"
    return {"ok": True, "tipo": tipo, "estado": estado, "jobs": jobs, "error_final": error_final, "app_ids": app_ids}


# ---------------------------------------------------------------- YARN (CLI)
def _env_sin_jvm():
    env = dict(os.environ)
    for v in _VARS_JVM:
        env.pop(v, None)
    return env


def _correr_yarn(args, timeout):
    """yarn <args> sin shell y sin variables JAVA_*; stdout/stderr ya filtrados del ruido de la JVM."""
    try:
        r = subprocess.run(["yarn"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=timeout, env=_env_sin_jvm())
    except FileNotFoundError:
        raise MonitorError(_MSG_NO_YARN, 200, {"yarn_disponible": False})
    except subprocess.TimeoutExpired:
        raise MonitorError("YARN no respondio en %d s; intente de nuevo o revise la conexion con el cluster." % timeout, 504)
    r.stdout = _sin_ruido(r.stdout)
    r.stderr = _sin_ruido(r.stderr)
    return r


_RE_TRAZA = re.compile(r"^\s*(at |Caused by|\.\.\. \d+ more)|Exception in thread|^\s*[\w.$]+(Exception|Error)\b")


def _limpio(txt, maximo=500):
    """Texto de la CLI sin lineas de traza Java y acotado."""
    ls = [ln.strip() for ln in (txt or "").splitlines() if ln.strip() and not _RE_TRAZA.search(ln)]
    return " ".join(ls)[:maximo]


def _verificar_yarn(r, app_id=None):
    """Lanza MonitorError si la salida de la CLI indica un fallo. No devuelve nunca la traza Java."""
    txt = (r.stdout or "") + "\n" + (r.stderr or "")
    if "Application with id" in txt and ("doesn't exist" in txt or "not found" in txt.lower()):
        raise MonitorError("La aplicacion %s no existe en el cluster (o ya fue purgada)" % (app_id or ""), 404)
    traza = ("IllegalAccessException" in txt or "Fail to connect to" in txt or "ApplicationNotFoundException" in txt
             or "\tat " in txt or "Caused by" in txt)
    if traza:
        raise MonitorError(_MSG_YARN_FALLO, 502)
    if r.returncode != 0:
        crudo = _limpio(r.stderr) or _limpio(r.stdout)
        raise MonitorError("YARN devolvio un error: %s" % crudo if crudo else _MSG_YARN_FALLO, 502)


def _validar_id(app_id):
    if not isinstance(app_id, str) or not APP_ID_RE.fullmatch(app_id.strip()):
        raise MonitorError(_MSG_ID, 400)
    return app_id.strip()


def yarn_info():
    return {"ok": True, "yarn_disponible": shutil.which("yarn") is not None, "usuario": getpass.getuser(),
            "kill_permitido": os.environ.get("BNX_MONITOR_PERMITIR_KILL") == "1",
            "carpetas": carpetas_permitidas()}


_YARN_CACHE = {}
_YARN_LOCK = threading.Lock()
def yarn_apps(estados=None, solo_mios=False, ttl=0):
    """Lista de apps. Con ttl>0 reutiliza durante ttl segundos el ultimo `yarn application -list` de los mismos
    estados; el candado impide dos llamadas yarn simultaneas (la segunda espera y usa el resultado de la primera)."""
    lista = estados if isinstance(estados, (list, tuple)) else str(estados or "RUNNING,ACCEPTED,SUBMITTED").split(",")
    lista = [e.strip().upper() for e in lista if str(e).strip()]
    for e in lista:
        if e not in ESTADOS_YARN:
            raise MonitorError("Estado YARN no valido: %s (use %s)" % (e[:30], ", ".join(ESTADOS_YARN)), 400)
    if not lista:
        raise MonitorError("Indique al menos un estado YARN.", 400)
    clave = tuple(lista)
    with _YARN_LOCK:
        hit = _YARN_CACHE.get(clave)
        if ttl > 0 and hit and time.time() - hit[0] < ttl:
            t0, todas = hit
        else:
            r = _correr_yarn(["application", "-list", "-appStates", ",".join(lista)], TIMEOUT_YARN)
            _verificar_yarn(r)
            todas = []
            for ln in r.stdout.splitlines():
                t = ln.strip()
                if not t.startswith("application_"):
                    continue
                c = [x.strip() for x in (ln.split("\t") if "\t" in ln else re.split(r"\s{2,}", t))]
                c += [""] * (9 - len(c))
                todas.append({"id": c[0], "nombre": c[1], "tipo": c[2], "usuario": c[3], "cola": c[4], "estado": c[5],
                              "estado_final": c[6], "progreso": c[7], "url": c[8]})
            t0 = time.time()
            _YARN_CACHE[clave] = (t0, todas)
    yo = getpass.getuser()
    apps = [dict(a) for a in todas if not solo_mios or a["usuario"] == yo]
    return {"ok": True, "yarn_disponible": True, "apps": apps, "usuario": yo,
            "actualizado": t0, "edad": round(max(0.0, time.time() - t0), 1)}
_CLAVES_STATUS = collections.OrderedDict([
    ("Application-Id", "id"), ("Application-Name", "nombre"), ("Application-Type", "tipo"), ("User", "usuario"),
    ("Queue", "cola"), ("Application Priority", "prioridad"), ("Start-Time", "inicio"), ("Finish-Time", "fin"),
    ("Progress", "progreso"), ("State", "estado"), ("Final-State", "estado_final"), ("Tracking-URL", "url"),
    ("RPC Port", "rpc_port"), ("AM Host", "am_host"), ("Aggregate Resource Allocation", "recursos_acumulados"),
    ("Log Aggregation Status", "agregacion_logs"), ("Diagnostics", "diagnostico"),
    ("Unmanaged Application", "no_gestionada"), ("Application Node Label Expression", "etiqueta_nodo"),
    ("AM container Node Label Expression", "etiqueta_nodo_am"),
    ("Allocated Resources", "recursos_asignados"), ("Reserved Resources", "recursos_reservados"),
])
_RE_CLAVE = re.compile(r"^\s*(%s)\s*:\s?(.*)$" % "|".join(re.escape(k) for k in sorted(_CLAVES_STATUS, key=len, reverse=True)))


def _iso_ms(v):
    try:
        ms = int(v)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.datetime.fromtimestamp(ms / 1000.0, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parsear_status(texto):
    campos = {}
    actual = None
    for ln in texto.splitlines():
        m = _RE_CLAVE.match(ln)
        if m:
            actual = _CLAVES_STATUS[m.group(1)]
            campos[actual] = m.group(2).strip()
        elif actual == "diagnostico" and ln.strip():
            campos[actual] += "\n" + ln.strip()
    return campos


def yarn_estado(app_id):
    app_id = _validar_id(app_id)
    r = _correr_yarn(["application", "-status", app_id], TIMEOUT_YARN)
    campos = _parsear_status(r.stdout)
    if r.returncode != 0 or "estado" not in campos:
        _verificar_yarn(r, app_id)
        if "estado" not in campos:
            raise MonitorError(_MSG_YARN_FALLO, 502)
    res = {"ok": True, "yarn_disponible": True, "app": app_id}
    for k in ("nombre", "tipo", "usuario", "cola", "progreso", "estado", "estado_final", "url"):
        res[k] = campos.get(k, "")
    res["inicio"] = _iso_ms(campos.get("inicio"))
    res["fin"] = _iso_ms(campos.get("fin"))
    res["diagnostico"] = campos.get("diagnostico", "")[:2000]
    rec = campos.get("recursos_acumulados", "")
    mm = re.search(r"(\d+)\s*MB-seconds", rec)
    mv = re.search(r"(\d+)\s*vcore-seconds", rec)
    res["memoria_mb_s"] = int(mm.group(1)) if mm else None
    res["vcore_s"] = int(mv.group(1)) if mv else None
    res["recursos_asignados"] = campos.get("recursos_asignados", "")
    res["recursos_reservados"] = campos.get("recursos_reservados", "")
    return res


def _leer_yarn_logs(app_id):
    """Salida de `yarn logs` con tope de 20 MB y timeout de 60 s. Devuelve (lineas, truncado, returncode)."""
    try:
        proc = subprocess.Popen(["yarn", "logs", "-applicationId", app_id], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env=_env_sin_jvm())
    except FileNotFoundError:
        raise MonitorError(_MSG_NO_YARN, 200, {"yarn_disponible": False})
    vencio = []

    def _matar():
        vencio.append(1)
        try:
            proc.kill()
        except OSError:
            pass
    t = threading.Timer(TIMEOUT_YARN_LOGS, _matar)
    t.start()
    total = 0
    trozos = []
    truncado = False
    try:
        for ln in iter(proc.stdout.readline, b""):
            total += len(ln)
            if total > MAX_BYTES_YARN_LOGS:
                truncado = True
                proc.kill()
                break
            trozos.append(ln)
        proc.wait()
    finally:
        t.cancel()
        try:
            proc.stdout.close()
        except OSError:
            pass
    if vencio:
        raise MonitorError("YARN no respondio en %d s al pedir los logs." % TIMEOUT_YARN_LOGS, 504)
    texto = _sin_ruido(b"".join(trozos).decode("utf-8", errors="replace"))
    return texto.splitlines(), truncado, proc.returncode


def yarn_logs(app_id, max_lineas=500, filtro=None):
    app_id = _validar_id(app_id)
    max_lineas = max(1, min(int(max_lineas or 500), MAX_LINEAS_YARN_LOGS))
    lineas, truncado, rc = _leer_yarn_logs(app_id)
    if rc != 0 and not truncado:
        _verificar_yarn(subprocess.CompletedProcess(["yarn"], rc, "\n".join(lineas), ""), app_id)
    if filtro == "errores":
        marcar = set()
        for i, ln in enumerate(lineas):
            if re.search(r"ERROR|Exception|Traceback", ln):
                for k in range(max(0, i - 2), min(len(lineas), i + 3)):
                    marcar.add(k)
        lineas = [lineas[i] for i in sorted(marcar)]
    elif filtro:
        lineas = _filtrar(lineas, _terminos_filtro(filtro))
    total = len(lineas)
    if total > max_lineas:
        truncado = True
        lineas = lineas[-max_lineas:]
    return {"ok": True, "yarn_disponible": True, "app": app_id, "lineas": lineas, "truncado": truncado, "total": total}


def kill_app(app_id, confirmar):
    if os.environ.get("BNX_MONITOR_PERMITIR_KILL") != "1":
        raise MonitorError("Terminar aplicaciones esta deshabilitado: defina BNX_MONITOR_PERMITIR_KILL=1 en el "
                           "servidor del portal (y reinicielo).", 403)
    if confirmar is not True:
        raise MonitorError("Falta la confirmacion para terminar la aplicacion (confirmar=true).", 400)
    app_id = _validar_id(app_id)
    est = yarn_estado(app_id)
    yo = getpass.getuser()
    if est["usuario"] != yo:
        raise MonitorError("Solo puede terminar aplicaciones del usuario %s que ejecuta el portal (esta es de %s)."
                           % (yo, est["usuario"]), 403)
    r = _correr_yarn(["application", "-kill", app_id], TIMEOUT_YARN)
    _verificar_yarn(r, app_id)
    return {"ok": True, "app": app_id, "nombre": est["nombre"], "usuario": est["usuario"],
            "mensaje": _limpio(r.stdout) or "Solicitud de terminar la aplicacion enviada."}


# ---------------------------------------------------------------- handle
def _int(v, defecto, minimo, maximo):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return defecto
    return max(minimo, min(maximo, n))


def _bool(v):
    return v is True or str(v).strip().lower() in ("1", "true", "si", "yes")


def handle(action, data):
    data = data if isinstance(data, dict) else {}
    try:
        if action == "info":
            return 200, yarn_info()
        if action == "fuentes":
            return 200, {"ok": True, "fuentes": fuentes_logs(), "carpetas": carpetas_permitidas()}
        if action == "log":
            off = data.get("offset")
            off = None if off in (None, "") else _int(off, None, 0, 1 << 62)
            return 200, leer_log(data.get("ruta"), offset=off, ultimas=_int(data.get("ultimas"), 200, 1, 2000),
                                 filtro=data.get("filtro") or None)
        if action == "resumen":
            return 200, resumen_log(data.get("ruta"))
        if action == "todos":
            cur = data.get("cursores")
            if isinstance(cur, str):
                try:
                    cur = json.loads(cur)
                except ValueError:
                    cur = {}
            return 200, leer_todos(data.get("origen") or None, _int(data.get("minutos"), 10, 1, 1440),
                                   data.get("filtro") or None, cur, _int(data.get("max_lineas"), 500, 1, MAX_LINEAS_TODOS))
        if action == "descargar":
            p = ruta_segura(data.get("ruta"))
            if os.path.getsize(p) > MAX_BYTES_DESCARGA:
                raise MonitorError("El log pesa mas de 50 MB; use la vista con filtro o abra el archivo en el servidor.", 413)
            with open(p, "rb") as fh:
                cont = fh.read()
            return 200, {"ok": True, "binario": (cont, os.path.basename(p), "text/plain")}
        app_id = data.get("app_id") or data.get("id")
        if action == "yarn_apps":
            return 200, yarn_apps(data.get("estados"), _bool(data.get("solo_mios")),
                                  ttl=0 if _bool(data.get("fresco")) else YARN_CACHE_SEG)
        if action == "yarn_estado":
            return 200, yarn_estado(app_id)
        if action == "yarn_logs":
            return 200, yarn_logs(app_id, _int(data.get("max_lineas"), 500, 1, MAX_LINEAS_YARN_LOGS),
                                  data.get("filtro") or None)
        if action == "yarn_kill":
            return 200, kill_app(app_id, data.get("confirmar"))
    except MonitorError as e:
        res = {"ok": False, "error": e.mensaje}
        res.update(e.extra)
        return e.status, res
    return 404, {"ok": False, "error": "accion desconocida: %s" % str(action)[:40]}


# ================================================================ CLI (terminal)
_ESTADO_TXT = {"ok": "OK", "fallo": "ERROR", "corriendo": "CORRIENDO", "cancelado": "CANCELADO",
               "omitido": "OMITIDO", "desconocido": "DESCONOCIDO"}
_COLORES = {"rojo": "31", "verde": "32", "amarillo": "33"}


def _color(txt, nombre):
    """Color ANSI solo si la salida es un terminal (TTY), no hay NO_COLOR y no es la consola vieja de Windows."""
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    if not tty or os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb" or (os.name == "nt" and "WT_SESSION" not in os.environ):
        return txt
    return "\033[%sm%s\033[0m" % (_COLORES[nombre], txt)


def _color_linea(ln):
    if re.search(r"ERROR|Exception|Traceback", ln):
        return _color(ln, "rojo")
    return ln


def _color_estado(e):
    t = (e or "").upper()
    if t in ("FAILED", "KILLED", "ERROR"):
        return _color(e, "rojo")
    if t in ("RUNNING", "FINISHED", "OK"):
        return _color(e, "verde")
    return e


def _err(msg):
    sys.stderr.write("Error: %s\n" % msg)
    return 1


def _tabla(filas, cabecera):
    """Texto en columnas alineadas (sin librerias)."""
    todas = [cabecera] + filas
    ancho = [max(len(str(f[i])) for f in todas) for i in range(len(cabecera))]
    return ["  ".join(str(f[i]).ljust(ancho[i]) for i in range(len(cabecera))).rstrip() for f in todas]


def _cmd_info(a):
    i = yarn_info()
    print("Usuario: %s" % i["usuario"])
    print("yarn: %s" % ("disponible" if i["yarn_disponible"] else "NO disponible (los comandos de logs locales siguen funcionando)"))
    print("Terminar aplicaciones: %s" % ("permitido" if i["kill_permitido"] else "deshabilitado (defina BNX_MONITOR_PERMITIR_KILL=1)"))
    print("Carpetas de logs permitidas:")
    for c in i["carpetas"]:
        print("  %s" % c)
    return 0


def _mostrar_apps(a):
    r = yarn_apps(a.estados, not a.todos)
    filas = [[x["id"], x["nombre"][:30], x["usuario"], x["cola"], x["estado"], x["estado_final"], x["progreso"]]
             for x in r["apps"]]
    if not filas:
        print("No hay aplicaciones YARN en los estados %s%s." % (a.estados, "" if a.todos else " del usuario " + r["usuario"]))
        return
    lineas = _tabla(filas, ["ID", "NOMBRE", "USUARIO", "COLA", "ESTADO", "FINAL", "PROGRESO"])
    print(lineas[0])
    for ln, x in zip(lineas[1:], r["apps"]):
        print(ln.replace(x["estado"], _color_estado(x["estado"]), 1) if x["estado"] else ln)
    print("%d aplicacion(es)%s." % (len(filas), "" if a.todos else " de " + r["usuario"] + " (use --todos para ver todas)"))


def _cmd_yarn(a):
    if not a.watch:
        _mostrar_apps(a)
        return 0
    ciclo = 0
    while True:
        ciclo += 1
        if sys.stdout.isatty():
            sys.stdout.write("\033[H\033[J")
        print("Actualizado %s (cada %d s, Ctrl+C para salir)" % (time.strftime("%Y-%m-%d %H:%M:%S"), a.watch))
        try:
            _mostrar_apps(a)
        except MonitorError as e:
            if e.extra.get("yarn_disponible") is False:
                raise
            _err(e.mensaje)
        sys.stdout.flush()
        if a.ciclos and ciclo >= a.ciclos:
            return 0
        time.sleep(a.watch)


def _cmd_estado(a):
    r = yarn_estado(a.app_id)
    print("Aplicacion: %s" % r["app"])
    for etq, k in (("Nombre", "nombre"), ("Tipo", "tipo"), ("Usuario", "usuario"), ("Cola", "cola"), ("Progreso", "progreso"),
                   ("Inicio", "inicio"), ("Fin", "fin"), ("Tracking URL", "url")):
        if r.get(k):
            print("%s: %s" % (etq, r[k]))
    print("Estado: %s   Estado final: %s" % (_color_estado(r["estado"]), _color_estado(r["estado_final"])))
    if r["memoria_mb_s"] is not None:
        print("Recursos acumulados: %s MB-seconds, %s vcore-seconds" % (r["memoria_mb_s"], r["vcore_s"]))
    print("Diagnostics:")
    for ln in (r["diagnostico"] or "(vacio)").splitlines():
        print("  " + ln)
    return 0


def _cmd_yarn_logs(a):
    r = yarn_logs(a.app_id, a.max_lineas, "errores" if a.errores else (a.filtro or None))
    for ln in r["lineas"]:
        print(_color_linea(ln))
    if r["truncado"]:
        sys.stderr.write("(se muestran las ultimas %d de %d lineas; use --max-lineas, tope %d)\n"
                         % (len(r["lineas"]), r["total"], MAX_LINEAS_YARN_LOGS))
    elif not r["lineas"]:
        sys.stderr.write("(sin lineas que coincidan)\n")
    return 0


def _cmd_fuentes(a):
    fs = fuentes_logs()
    if a.origen:
        fs = [f for f in fs if f["origen"] == a.origen]
    if not fs:
        print("No hay logs en las carpetas permitidas. Agregue carpetas con BNX_MONITOR_DIRS.")
        return 0
    filas = [[f["tipo"], f["origen"], "%d" % f["bytes"], time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(f["mtime"])), f["ruta"]]
             for f in fs[:a.max]]
    print("\n".join(_tabla(filas, ["TIPO", "ORIGEN", "BYTES", "MODIFICADO", "RUTA"])))
    if len(fs) > a.max:
        print("(%d mas; use --max)" % (len(fs) - a.max))
    return 0


def _cmd_log(a):
    filtro = a.filtro or None
    r = leer_log(a.ruta, ultimas=a.lineas, filtro=filtro)
    for ln in r["lineas"]:
        print(_color_linea(ln))
    sys.stdout.flush()
    if not a.seguir:
        return 0
    off, ciclo = r["offset"], 0
    while True:
        if a.ciclos and ciclo >= a.ciclos:
            return 0
        time.sleep(a.intervalo)
        ciclo += 1
        r = leer_log(a.ruta, offset=off, filtro=filtro)
        if r["reiniciado"]:
            print("--- el archivo se reinicio ---")
        for ln in r["lineas"]:
            print(_color_linea(ln))
        sys.stdout.flush()
        off = r["offset"]


def _cmd_todos(a):
    filtro = a.filtro or None
    cur, ciclo, primera = None, 0, True
    while True:
        r = leer_todos(a.origen, a.minutos, filtro, cur, max_lineas=a.lineas)
        if primera and not r["archivos"]:
            print("Ningun log cambio en los ultimos %d min%s." % (a.minutos, " (origen %s)" % a.origen if a.origen else ""))
        primera = False
        for ln in r["lineas"]:
            print(_color_linea(ln))
        sys.stdout.flush()
        cur = r["cursores"]
        if not a.seguir:
            return 0
        ciclo += 1
        if a.ciclos and ciclo >= a.ciclos:
            return 0
        time.sleep(a.intervalo)
def _cmd_resumen(a):
    r = resumen_log(a.ruta)
    print("Tipo: %s   Estado: %s" % (r["tipo"], _color_estado(_ESTADO_TXT.get(r["estado"], r["estado"]))))
    if r["jobs"]:
        filas = [[_ESTADO_TXT.get(j["estado"], j["estado"]), j.get("ruta") or j["nombre"], j["nombre"],
                  "" if j["segundos"] is None else "%s s" % j["segundos"]] for j in r["jobs"]]
        ok = sum(1 for j in r["jobs"] if j["estado"] == "ok")
        er = sum(1 for j in r["jobs"] if j["estado"] == "fallo")
        for ln in _tabla(filas, ["ESTADO", "JOB/PASO", "NOMBRE", "TIEMPO"]):
            print(ln)
        print("Jobs: %d OK, %d con ERROR, %d en total" % (ok, er, len(r["jobs"])))
    if r["error_final"]:
        print("Error exacto: %s" % _color(r["error_final"], "rojo"))
    if r["app_ids"]:
        print("Aplicaciones YARN en el log: %s" % ", ".join(r["app_ids"]))
        print("  (detalle: python3 bnx_monitor.py estado <application_id>)")
    return 0


def _cmd_matar(a):
    if os.environ.get("BNX_MONITOR_PERMITIR_KILL") != "1":
        raise MonitorError("Terminar aplicaciones esta deshabilitado: defina BNX_MONITOR_PERMITIR_KILL=1 en esta "
                           "terminal y vuelva a ejecutar.", 403)
    est = yarn_estado(a.app_id)
    yo = getpass.getuser()
    if est["usuario"] != yo:
        raise MonitorError("Solo puede terminar aplicaciones del usuario %s (esta es de %s)." % (yo, est["usuario"]), 403)
    if not a.si:
        if not sys.stdin.isatty():
            raise MonitorError("Sin terminal interactiva: agregue --si para confirmar que desea terminar la aplicacion.", 400)
        print("Va a terminar la aplicacion %s" % est["app"])
        print("  Nombre: %s   Usuario: %s   Estado: %s" % (est["nombre"], est["usuario"], est["estado"]))
        if input("Escriba 'si' para confirmar: ").strip().lower() not in ("si", "s"):
            print("Cancelado: no se termino nada.")
            return 1
    r = kill_app(a.app_id, True)
    print("Listo: %s (%s, usuario %s)" % (r["mensaje"], r["nombre"], r["usuario"]))
    return 0


def _parser():
    import argparse
    p = argparse.ArgumentParser(prog="bnx_monitor.py", description="Monitor BNX en terminal: YARN y logs de MLOps/Orquestador.")
    sp = p.add_subparsers(dest="cmd")
    sp.add_parser("info", help="yarn, usuario, kill permitido y carpetas de logs").set_defaults(f=_cmd_info)
    s = sp.add_parser("yarn", help="aplicaciones YARN (por defecto las del usuario)")
    s.add_argument("--estados", default="RUNNING,ACCEPTED,SUBMITTED", help="lista separada por comas (RUNNING,FAILED,...)")
    s.add_argument("--todos", action="store_true", help="incluir aplicaciones de otros usuarios")
    s.add_argument("--watch", type=int, default=0, metavar="N", help="refrescar cada N segundos")
    s.add_argument("--ciclos", type=int, default=0, help="con --watch: terminar tras N lecturas (0 = hasta Ctrl+C)")
    s.set_defaults(f=_cmd_yarn)
    s = sp.add_parser("estado", help="detalle de una aplicacion con Diagnostics")
    s.add_argument("app_id")
    s.set_defaults(f=_cmd_estado)
    s = sp.add_parser("yarn-logs", help="yarn logs -applicationId con filtro y tope de lineas")
    s.add_argument("app_id")
    s.add_argument("--errores", action="store_true", help="solo ERROR/Exception/Traceback con 2 lineas de contexto")
    s.add_argument("--filtro", help="texto o uno de: " + ", ".join(sorted(FILTROS)))
    s.add_argument("--max-lineas", type=int, default=500, help="tope de lineas (maximo %d)" % MAX_LINEAS_YARN_LOGS)
    s.set_defaults(f=_cmd_yarn_logs)
    s = sp.add_parser("fuentes", help="logs encontrados en las carpetas permitidas")
    s.add_argument("--max", type=int, default=50)
    s.add_argument("--origen", choices=ORIGENES, help="solo logs de ese origen: mlops, orquestador o grafos")
    s.set_defaults(f=_cmd_fuentes)
    s = sp.add_parser("log", help="ultimas lineas de un log; --seguir para tail -f")
    s.add_argument("ruta")
    s.add_argument("-n", "--lineas", type=int, default=200)
    s.add_argument("--filtro", action="append", help="repetible: ERROR, Exception, Traceback, [diag-escritura], "
                   "[limpieza], [cadena], [kernel], [spark] o texto libre")
    s.add_argument("--seguir", action="store_true", help="seguir el archivo hasta Ctrl+C")
    s.add_argument("--intervalo", type=float, default=2.0, help="segundos entre lecturas con --seguir")
    s.add_argument("--ciclos", type=int, default=0, help="con --seguir: terminar tras N lecturas (0 = hasta Ctrl+C)")
    s.set_defaults(f=_cmd_log)
    s = sp.add_parser("todos", help="vista unida: lineas nuevas de todos los logs que cambiaron en los ultimos N minutos")
    s.add_argument("--origen", choices=ORIGENES, help="solo logs de ese origen: mlops, orquestador o grafos")
    s.add_argument("--minutos", type=int, default=10, help="logs modificados en los ultimos N minutos (10)")
    s.add_argument("-n", "--lineas", type=int, default=50, help="tope de lineas por lectura")
    s.add_argument("--filtro", action="append", help="repetible: ERROR, Exception, Traceback, [diag-escritura], "
                   "[limpieza], [cadena], [kernel], [spark] o texto libre")
    s.add_argument("--seguir", action="store_true", help="seguir hasta Ctrl+C")
    s.add_argument("--intervalo", type=float, default=2.0, help="segundos entre lecturas con --seguir")
    s.add_argument("--ciclos", type=int, default=0, help="con --seguir: terminar tras N lecturas (0 = hasta Ctrl+C)")
    s.set_defaults(f=_cmd_todos)
    s = sp.add_parser("resumen", help="estado por job/paso y linea exacta del error de un log")
    s.add_argument("ruta")
    s.set_defaults(f=_cmd_resumen)
    s = sp.add_parser("matar", help="terminar una aplicacion propia (requiere BNX_MONITOR_PERMITIR_KILL=1)")
    s.add_argument("app_id")
    s.add_argument("--si", action="store_true", help="confirmar sin preguntar")
    s.set_defaults(f=_cmd_matar)
    return p


def main(argv=None):
    for fl in (sys.stdout, sys.stderr):
        try:
            fl.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    p = _parser()
    a = p.parse_args(argv)
    if not getattr(a, "f", None):
        p.print_help()
        return 2
    try:
        return a.f(a)
    except MonitorError as e:
        return _err(e.mensaje)
    except KeyboardInterrupt:
        sys.stderr.write("\nInterrumpido.\n")
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())

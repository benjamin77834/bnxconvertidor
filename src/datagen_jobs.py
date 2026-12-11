"""Trabajos de generacion de datos sinteticos con tipos (millones de filas).

El servidor no genera nada en su propio proceso: `iniciar` valida la solicitud, crea la carpeta
<raiz>/output/datagen/<id>/ y lanza `python -m src.datagen_jobs --worker <carpeta>` como SUBPROCESO
(grupo de procesos propio, como src/orq_runner.py). El worker genera bloques de filas, los reparte
a los formatos pedidos (src/datagen_formatos.Salida) y escribe `progreso.json` tras cada bloque.

Archivos de la carpeta del trabajo:
  solicitud.json  solicitud ya validada (con las restricciones del grafo fusionadas en el servidor)
  progreso.json   estado, filas, porcentaje, segundos, bytes y lista de archivos descargables
  cancelar.flag   lo crea `cancelar`; el worker lo revisa en cada bloque
  worker.log      salida del worker (diagnostico; no se descarga)

Compatible con Python 3.8.
"""
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time

from src import datagen_tipos as dt

_RAIZ_CODIGO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_NOMBRE_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_ACTIVOS = ("iniciando", "ejecutando")
_LOCK = threading.Lock()
_PROCS = {}        # id -> Popen (para no dejar zombies y saber si sigue vivo)


class ErrorJob(Exception):
    """Error de estado/validacion con codigo HTTP sugerido."""
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------------------
# Rutas y archivos de estado
# ---------------------------------------------------------------------------
def _base(raiz):
    return os.path.join(raiz, "output", "datagen")


def _dir_job(raiz, job):
    if not isinstance(job, str) or not _ID_RE.match(job):
        raise ErrorJob("Identificador de trabajo invalido.", 400)
    return os.path.join(_base(raiz), job)


def _leer_json(ruta):
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _escribir_json(ruta, obj):
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, ruta)


def _vivo(job, d):
    p = _PROCS.get(job)
    if p is not None:
        return p.poll() is None
    pid = _leer_json(os.path.join(d, "worker.pid"))
    if not isinstance(pid, int):
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def _progreso(raiz, job):
    """progreso.json del trabajo; si el proceso murio sin cerrar el estado, lo marca como error."""
    d = _dir_job(raiz, job)
    prog = _leer_json(os.path.join(d, "progreso.json"))
    if prog is None:
        raise ErrorJob("Trabajo no encontrado.", 404)
    if prog.get("estado") in _ACTIVOS and not _vivo(job, d):
        prog = _leer_json(os.path.join(d, "progreso.json")) or prog     # el worker pudo cerrar justo ahora
        if prog.get("estado") in _ACTIVOS:
            prog["estado"] = "error"
            prog["mensaje"] = "El proceso de generacion termino inesperadamente (vea worker.log)."
            _escribir_json(os.path.join(d, "progreso.json"), prog)
    return prog


def _hay_activo(raiz):
    b = _base(raiz)
    if not os.path.isdir(b):
        return None
    for n in os.listdir(b):
        if _ID_RE.match(n):
            try:
                if _progreso(raiz, n).get("estado") in _ACTIVOS:
                    return n
            except ErrorJob:
                continue
    return None


# ---------------------------------------------------------------------------
# Restricciones del grafo (se fusionan en el servidor por nombre de columna)
# ---------------------------------------------------------------------------
def _restricciones_grafo(plan, ruta):
    """{nombre_columna_en_minusculas: {clave_permitida: valor}} de la entrada `ruta` del plan."""
    from src import orquestador as orq
    orq.validar_plan(plan)
    cache = {}
    for j, var, r, resuelto, origen in orq._clasificar_entradas(orq._jobs_del_plan(plan)):
        if r != ruta or origen is not None or not resuelto:
            continue
        cols = orq._esquema_de(j, var, r, cache)[0]
        out = {}
        for c in cols:
            ks = dict((k, c[k]) for k in dt.RESTRICCIONES_PERMITIDAS if c.get(k) is not None)
            if ks:
                out[str(c.get("name", "")).lower()] = ks
        return out
    return {}


PII_CATEGORIAS = ("name", "email", "phone", "card", "account", "ssn", "address", "dob", "id", "secret")
VISTA_MAX_FILAS = 10000     # tope de la vista previa instantanea (sin proceso aparte)
VISTA_FILAS_JOB = 20        # filas que el trabajo guarda en vista.json


def _familia_de(tipo):
    m = dt._RE_TIPO.match(tipo) if isinstance(tipo, str) else None
    base = dt._ALIAS.get(m.group(1).lower()) if m else None
    return dt._FAMILIA.get(base)


def _pii_manual(item, c, avisos):
    """Esquema manual: la categoria PII la elige el cliente (vacia = autodeteccion por nombre, como antes).
    Solo enmascara columnas de texto; en una columna numerica/fecha/booleana se ignora y se avisa."""
    pii = c.get("pii")
    if pii in (None, "", "auto"):
        auto = True
        pii = None
    elif pii in ("none", "ninguna", False):
        return
    elif pii in PII_CATEGORIAS:
        auto = False
    else:
        raise dt.ErrorDatagen("Categoria PII invalida en '%s': '%s'. Validas: %s."
                              % (item.get("name"), pii, ", ".join(PII_CATEGORIAS)))
    fam = _familia_de(item.get("type"))
    if fam != "texto":
        if not auto and pii:
            avisos.append("La columna '%s' es %s y la redaccion PII (%s) solo aplica a tipos de texto "
                          "(varchar/char/string): se genera segun su tipo, sin enmascarar."
                          % (item.get("name"), item.get("type"), pii))
        return
    if auto:
        from src import datagen
        pii = datagen.detect_pii(str(item.get("name") or ""))
    if pii:
        item["pii"] = pii


def _columnas_saneadas(columnas, restr, manual=False, avisos=None):
    """Solo name/type/formato/con_signo vienen del cliente; las restricciones, del plan.
    En modo manual (sin plan) tambien se acepta `pii` (validada)."""
    if not isinstance(columnas, list):
        raise dt.ErrorDatagen("Defina al menos una columna.")
    out = []
    for c in columnas:
        if not isinstance(c, dict):
            raise dt.ErrorDatagen("Una de las columnas no es valida.")
        n = c.get("name", c.get("nombre"))
        item = {"name": n, "type": c.get("type", c.get("tipo"))}
        if c.get("formato") not in (None, ""):
            item["formato"] = c.get("formato")
        if c.get("con_signo"):
            item["con_signo"] = True
        if isinstance(n, str):
            item.update(restr.get(n.lower(), {}))
        if manual:
            _pii_manual(item, c, avisos if avisos is not None else [])
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# API del servidor
# ---------------------------------------------------------------------------
def iniciar(plan, data, raiz):
    """Valida, crea la carpeta del trabajo y lanza el worker. Devuelve {'job', 'estado', ...}."""
    if not isinstance(data, dict):
        data = {}
    restr = {}
    ruta = data.get("ruta")
    if plan is not None and isinstance(ruta, str) and ruta:
        try:
            restr = _restricciones_grafo(plan, ruta)
        except Exception as e:  # noqa: BLE001  (un plan raro no debe tumbar la generacion)
            raise ErrorJob("No se pudieron leer las restricciones del plan: %s" % str(e)[:200], 400)
    avisos = []
    columnas = _columnas_saneadas(data.get("columnas"), restr, manual=bool(data.get("manual")), avisos=avisos)
    opciones = data.get("opciones") if isinstance(data.get("opciones"), dict) else {}
    v = dt.validar_solicitud(columnas, data.get("filas"), data.get("formatos"), opciones)
    mb = dt.estimar_mb(v["cols"], v["filas"], v["formatos"])
    with _LOCK:
        limpiar_antiguos(raiz)
        if _hay_activo(raiz):
            raise ErrorJob("Ya hay una generacion en curso. Espere a que termine o cancelela.", 409)
        base = _base(raiz)
        os.makedirs(base, exist_ok=True)
        libre = shutil.disk_usage(base).free
        if libre < 1.2 * mb * 1024 * 1024:
            raise ErrorJob("Espacio en disco insuficiente: se necesitan unos %s MB y hay %s MB libres."
                           % (int(1.2 * mb), int(libre / (1024 * 1024))), 507)
        job = secrets.token_hex(8)
        d = os.path.join(base, job)
        os.makedirs(d)
        _escribir_json(os.path.join(d, "solicitud.json"), {
            "columnas": columnas, "filas": v["filas"], "formatos": v["formatos"],
            "opciones": opciones})
        prog = {"job": job, "estado": "iniciando", "filas": 0, "filas_total": v["filas"], "pct": 0,
                "seg": 0, "bytes": 0, "mb_estimados": mb, "archivos": [], "mensaje": "",
                "advertencias": avisos}
        _escribir_json(os.path.join(d, "progreso.json"), prog)
        env = dict(os.environ)
        env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"})
        if os.name == "nt":
            kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000}
        else:
            kw = {"start_new_session": True}
        cmd = [sys.executable, "-u", "-m", "src.datagen_jobs", "--worker", d]
        try:
            with open(os.path.join(d, "worker.log"), "ab") as lf:
                proc = subprocess.Popen(cmd, cwd=_RAIZ_CODIGO, env=env, stdin=subprocess.DEVNULL,
                                        stdout=lf, stderr=subprocess.STDOUT, **kw)
        except OSError as e:
            shutil.rmtree(d, ignore_errors=True)
            raise ErrorJob("No se pudo lanzar el proceso de generacion: %s" % e, 500)
        _PROCS[job] = proc
        _escribir_json(os.path.join(d, "worker.pid"), proc.pid)
    return prog


def vista(data):
    """Vista instantanea (hasta VISTA_MAX_FILAS filas) con el mismo generador y semilla que el trabajo:
    las primeras filas coinciden con las del archivo. Devuelve columnas, filas (texto) y el CSV completo."""
    data = data if isinstance(data, dict) else {}
    avisos = []
    columnas = _columnas_saneadas(data.get("columnas"), {}, manual=True, avisos=avisos)
    opciones = data.get("opciones") if isinstance(data.get("opciones"), dict) else {}
    v = dt.validar_solicitud(columnas, data.get("filas"), ["csv"], opciones)
    if v["filas"] > VISTA_MAX_FILAS:
        raise ErrorJob("La vista instantanea admite hasta %d filas; use el trabajo en segundo plano." % VISTA_MAX_FILAS, 400)
    import csv
    import io
    cols = v["cols"]
    filas = _filas_texto(cols, v["filas"], v["opciones"]["semilla"], v["filas"])
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=v["opciones"]["delimitador"], lineterminator="\n")
    w.writerow([c.nombre for c in cols])
    w.writerows(filas)
    return {"columnas": _info_cols(cols, columnas), "filas": filas[:50], "total": v["filas"],
            "csv": buf.getvalue(), "advertencias": avisos}


def _info_cols(cols, saneadas):
    return [{"name": c.nombre, "type": c.tipo_texto, "pii": (s.get("pii") if s.get("pii") and c.familia == "texto" else None)}
            for c, s in zip(cols, saneadas)]


def _filas_texto(cols, filas, semilla, maximo):
    """Primeras `maximo` filas como texto (mismo generador por bloques que el trabajo)."""
    out = []
    for _b, _ini, listas in dt.iterar_bloques(cols, min(filas, maximo), semilla):
        for i in range(len(listas[0])):
            out.append([dt.valor_texto(c, listas[k][i]) for k, c in enumerate(cols)])
    return out


def estado(raiz, job):
    prog = _progreso(raiz, job)
    prog["archivos_info"] = []
    if prog.get("estado") == "completado":
        d = _dir_job(raiz, job)
        prog["vista"] = _leer_json(os.path.join(d, "vista.json"))
        for n in prog.get("archivos") or []:
            try:
                prog["archivos_info"].append({"nombre": n, "bytes": os.path.getsize(os.path.join(d, n))})
            except OSError:
                pass
    return prog


def _matar(job, pid):
    p = _PROCS.get(job)
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        for _ in range(30):
            if (p.poll() is not None) if p is not None else not _pid_vivo(pid):
                break
            time.sleep(0.1)
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if p is not None:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


def _pid_vivo(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cancelar(raiz, job):
    d = _dir_job(raiz, job)
    prog = _progreso(raiz, job)
    if prog.get("estado") not in _ACTIVOS:
        raise ErrorJob("El trabajo no esta en ejecucion (estado: %s)." % prog.get("estado"), 409)
    with open(os.path.join(d, "cancelar.flag"), "w") as f:
        f.write("1")
    pid = _leer_json(os.path.join(d, "worker.pid"))
    if isinstance(pid, int):
        _matar(job, pid)
    for n in os.listdir(d):
        if n not in ("solicitud.json", "progreso.json", "cancelar.flag", "worker.log", "worker.pid"):
            try:
                os.remove(os.path.join(d, n))
            except OSError:
                pass
    prog = _leer_json(os.path.join(d, "progreso.json")) or prog
    prog.update({"estado": "cancelado", "archivos": [], "mensaje": "Generacion cancelada."})
    _escribir_json(os.path.join(d, "progreso.json"), prog)
    return prog


def archivo(raiz, job, nombre):
    """Ruta segura de un archivo descargable del trabajo (o lanza ErrorJob 404/400)."""
    d = _dir_job(raiz, job)
    if not isinstance(nombre, str) or not _NOMBRE_RE.match(nombre) or len(nombre) > 100:
        raise ErrorJob("Nombre de archivo invalido.", 400)
    prog = _progreso(raiz, job)
    if prog.get("estado") != "completado" or nombre not in (prog.get("archivos") or []):
        raise ErrorJob("Archivo no disponible.", 404)
    real_dir = os.path.realpath(d)
    ruta = os.path.realpath(os.path.join(real_dir, nombre))
    if not ruta.startswith(real_dir + os.sep) or not os.path.isfile(ruta):
        raise ErrorJob("Archivo no disponible.", 404)
    return ruta


def limpiar_antiguos(raiz):
    """Borra carpetas de trabajos (nombre = id) mas viejas que BNX_DATAGEN_TTL_H, solo en output/datagen."""
    b = _base(raiz)
    if not os.path.isdir(b):
        return []
    real_b = os.path.realpath(b)
    limite = time.time() - dt.limites()["ttl_h"] * 3600
    borradas = []
    for n in os.listdir(b):
        d = os.path.join(real_b, n)
        if not _ID_RE.match(n) or os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            if os.path.getmtime(d) >= limite:
                continue
            if _progreso(raiz, n).get("estado") in _ACTIVOS:
                continue
        except (OSError, ErrorJob):
            pass
        shutil.rmtree(d, ignore_errors=True)
        borradas.append(n)
    return borradas


def atender(accion, data, plan, raiz):
    """Despacha una accion datagen_* y devuelve (status_http, dict)."""
    data = data if isinstance(data, dict) else {}
    try:
        if accion == "datagen_tipos":
            return 200, {"ok": True, "limites": dt.limites(), "tipos": dt.TIPOS_CATALOGO,
                         "formatos": list(dt.FORMATOS_SALIDA)}
        if accion == "datagen_vista":
            return 200, dict(vista(data), ok=True)
        if accion == "datagen_iniciar":
            p = iniciar(plan, data, raiz)
            return 200, {"ok": True, "job": p["job"], "estado": p["estado"], "progreso": p}
        if accion == "datagen_estado":
            return 200, dict(estado(raiz, data.get("job")), ok=True)
        if accion == "datagen_cancelar":
            return 200, dict(cancelar(raiz, data.get("job")), ok=True)
        return 404, {"ok": False, "error": "Accion desconocida: %s" % accion}
    except dt.ErrorDatagen as e:
        return 400, {"ok": False, "error": str(e)}
    except ErrorJob as e:
        return e.status, {"ok": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Worker (proceso hijo)
# ---------------------------------------------------------------------------
def _rss_kb():
    try:
        import resource
        v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(v / 1024) if sys.platform == "darwin" else int(v)
    except Exception:  # noqa: BLE001  (sin modulo resource, p. ej. Windows)
        return None


def _worker(d):
    from src import datagen_formatos as fm
    sol = _leer_json(os.path.join(d, "solicitud.json"))
    ruta_prog = os.path.join(d, "progreso.json")
    prog = _leer_json(ruta_prog) or {}
    t0 = time.time()
    rss0 = _rss_kb()
    salida = None

    def guardar(estado_, **extra):
        prog.update(estado=estado_, seg=round(time.time() - t0, 1), rss_ini_kb=rss0, rss_max_kb=_rss_kb())
        prog.update(extra)
        _escribir_json(ruta_prog, prog)

    try:
        v = dt.validar_solicitud(sol["columnas"], sol["filas"], sol["formatos"], sol["opciones"])
        filas, opc = v["filas"], v["opciones"]
        max_seg = dt.limites()["max_seg"]
        pausa = 0.0
        try:
            pausa = float(os.environ.get("BNX_DATAGEN_PAUSA_BLOQUE", "0"))   # solo pruebas
        except ValueError:
            pass
        guardar("ejecutando", filas_total=filas)
        salida = fm.Salida(d, opc["nombre"], v["cols"], v["formatos"], opc, filas)
        hechas = 0
        flag = os.path.join(d, "cancelar.flag")
        for _b, _ini, listas in dt.iterar_bloques(v["cols"], filas, opc["semilla"]):
            if os.path.exists(flag):
                salida.abortar()
                guardar("cancelado", archivos=[], mensaje="Generacion cancelada.")
                return 0
            if time.time() - t0 > max_seg:
                salida.abortar()
                guardar("error", archivos=[], mensaje="Se supero el tiempo maximo de %d s "
                        "(BNX_DATAGEN_MAX_SEG). Reduzca filas o formatos." % max_seg)
                return 1
            if hechas == 0:      # vista previa = primeras filas del primer bloque, tal como se escriben
                _escribir_json(os.path.join(d, "vista.json"), {
                    "columnas": [{"name": c.nombre, "type": c.tipo_texto,
                                  "pii": (c.restricciones.get("pii") if c.familia == "texto" else None)} for c in v["cols"]],
                    "filas": [[dt.valor_texto(c, listas[k][i]) for k, c in enumerate(v["cols"])]
                              for i in range(min(VISTA_FILAS_JOB, len(listas[0])))]})
            salida.escribir_bloque(listas)
            hechas += len(listas[0])
            guardar("ejecutando", filas=hechas, pct=int(hechas * 100 / filas), bytes=salida.bytes_escritos())
            if pausa:
                time.sleep(pausa)
        archivos = salida.cerrar()
        salida = None
        total = sum(os.path.getsize(os.path.join(d, n)) for n in archivos)
        guardar("completado", filas=hechas, pct=100, bytes=total, archivos=archivos,
                mensaje="Generacion completada.")
        return 0
    except Exception as e:  # noqa: BLE001
        if salida is not None:
            salida.abortar()
        msg = str(e) if isinstance(e, dt.ErrorDatagen) else "%s: %s" % (type(e).__name__, str(e)[:300])
        guardar("error", archivos=[], mensaje=msg)
        return 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        sys.exit(_worker(sys.argv[2]))
    print("uso: python -m src.datagen_jobs --worker <carpeta>")
    sys.exit(2)

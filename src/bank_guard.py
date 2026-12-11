"""Verificaciones de seguridad ANTES de correr un job del banco en modo REAL (solo stdlib, viaja como bank_guard.py).

1. salidas_previas(): los jobs que leen salidas intermedias de jobs anteriores del mismo modelo
   (<general_root><datapull_path.format(cohort)>/<fuente>/vector_assembler, como arma el score) deben
   encontrarlas: que existan, tengan parquet, no sean mas viejas que la entrada propia del job (pivote)
   y, si faltan, avisar si existen para OTRO cohort. Solo listados (ls) de carpetas: nunca lee datos.
2. advertencias_ejecucion(): FID "demo"/no indicado en modo real y --settings de OTRO paquete.

3. verificar_vintage(): antes de un job que une el pivote con salidas previas, compara los vintage distintos
   (select distinct vintage: solo esa columna) del pivote contra cada vector_assembler; si difieren se detiene.
4. Limpieza por cohort (Limpieza): al empezar el PRIMER job pivote/datapull de un modelo en modo REAL, MUEVE (no
   borra) working_path/<cohort> a working_path/<cohort>_respaldo_<fecha_hora> y avisa como restaurarlo.
Variables: BNX_SKIP_PRECHECK_UPSTREAM=1 omite la verificacion de salidas previas y de vintage (a proposito);
BNX_SKIP_CLEAN_COHORT=1 desactiva la limpieza; BNX_PRECHECK_FS=local|hdfs fuerza como se listan/mueven las rutas sin esquema.
"""
import json
import os
import re
import shutil
import subprocess
import time

VAR_OMITIR = "BNX_SKIP_PRECHECK_UPSTREAM"
VAR_NO_LIMPIAR = "BNX_SKIP_CLEAN_COHORT"
SUBCARPETA = "vector_assembler"


def _ahora():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def escribir_log(texto, ruta=None):
    """Agrega el texto al log del job (LOG_FILE_PATH). Nunca falla."""
    ruta = ruta or os.environ.get("LOG_FILE_PATH")
    if not ruta:
        return
    try:
        d = os.path.dirname(ruta)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(ruta, "a", encoding="utf-8") as fh:
            for ln in str(texto).splitlines():
                fh.write("%s [precheck] %s\n" % (_ahora(), ln))
    except Exception:
        pass


# ---------------------------------------------------------------- hdfs CLI (ruido de la JVM)
_RUIDO_JVM = ("Picked up JAVA_TOOL_OPTIONS", "Picked up _JAVA_OPTIONS", "Picked up JDK_JAVA_OPTIONS",
              "NOTE: Picked up", "WARNING: YARN_OPTS has been replaced", "WARNING: HADOOP_OPTS")
_RUIDO_WARN = ("WARN util.NativeCodeLoader", "WARN NativeCodeLoader")
_VARS_JVM = ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS")
def _sin_ruido(txt):
    """Quita las lineas que la JVM/hdfs imprimen siempre (Picked up JAVA_TOOL_OPTIONS..., WARN NativeCodeLoader)."""
    out = []
    for ln in (txt or "").splitlines():
        t = ln.strip()
        if t.startswith(_RUIDO_JVM) or (t.startswith(_RUIDO_WARN) or ("WARN" in t[:40] and "NativeCodeLoader" in t)):
            continue
        out.append(ln)
    return "\n".join(out)
def _correr_hdfs(args, timeout):
    """hdfs dfs <args> sin variables JAVA_* de la JVM (son para Spark, no para esta CLI corta) y con stdout/stderr
    ya filtrados del ruido. Devuelve un CompletedProcess con returncode, stdout y stderr limpios."""
    env = dict(os.environ)
    for v in _VARS_JVM:
        env.pop(v, None)
    r = subprocess.run(["hdfs", "dfs"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=timeout, env=env)
    r.stdout = _sin_ruido(r.stdout)
    r.stderr = _sin_ruido(r.stderr)
    return r
# ---------------------------------------------------------------- listados (ls)
def _listar_local(ruta):
    p = ruta[len("file:"):] if ruta.startswith("file:") else ruta
    p = re.sub(r"^//+", "/", p)
    if not os.path.isdir(p):
        return ("no_existe", []) if not os.path.exists(p) else ("ok", [])
    out = []
    for n in sorted(os.listdir(p)):
        try:
            st = os.stat(os.path.join(p, n))
        except OSError:
            continue
        out.append({"name": n, "dir": os.path.isdir(os.path.join(p, n)), "size": st.st_size, "mtime": st.st_mtime})
    return "ok", out


def _listar_hdfs(ruta):
    try:
        r = _correr_hdfs(["-ls", ruta], 90)
    except Exception as e:
        return "error:%s" % type(e).__name__, []
    if r.returncode != 0:
        txt = (r.stderr or "") + (r.stdout or "")
        if "No such file" in txt:
            return "no_existe", []
        return "error:" + txt.strip().splitlines()[-1][:160] if txt.strip() else "error", []
    out = []
    for ln in r.stdout.splitlines():
        partes = ln.split(None, 7)
        if len(partes) < 8 or not partes[0][:1] in "d-":
            continue
        try:
            mt = time.mktime(time.strptime(partes[5] + " " + partes[6], "%Y-%m-%d %H:%M"))
            sz = int(partes[4])
        except Exception:
            mt, sz = 0.0, 0
        out.append({"name": partes[7].rstrip("/").split("/")[-1], "dir": partes[0][0] == "d", "size": sz, "mtime": mt})
    return "ok", out


def listar(ruta):
    """(estado, entradas): estado 'ok' | 'no_existe' | 'error:<detalle>'. Entrada = {name, dir, size, mtime}."""
    modo = (os.environ.get("BNX_PRECHECK_FS") or "").lower()
    if ruta.startswith("file:") or modo == "local":
        return _listar_local(ruta)
    if ruta.startswith("hdfs:") or modo == "hdfs" or shutil.which("hdfs"):
        return _listar_hdfs(ruta)
    return _listar_local(ruta)


def _parquet(ruta, ls):
    """(estado, [archivos .parquet con size/mtime]). Mira la carpeta y un nivel de subcarpetas (particiones)."""
    est, ents = ls(ruta)
    if est != "ok":
        return est, []
    arch = [e for e in ents if not e["dir"] and e["name"].endswith(".parquet") and e["name"][0] not in "._"]
    for sub in [e for e in ents if e["dir"] and e["name"][0] not in "._"][:50]:
        e2, ents2 = ls(ruta.rstrip("/") + "/" + sub["name"])
        if e2 == "ok":
            arch += [e for e in ents2 if not e["dir"] and e["name"].endswith(".parquet") and e["name"][0] not in "._"]
    return "ok", arch


def _fmt_t(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "?"


# ---------------------------------------------------------------- salidas previas
def _leer_json(ruta):
    try:
        with open(ruta, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def rutas_previas(settings_dir, env, model, job, cohort):
    """Como arma el banco las rutas (concatenacion simple, igual que score/job.py):
    entrada propia = general_root + pivot_path.format(cohort);
    salidas previas = general_root + datapull_path.format(cohort) + '/<fuente>/vector_assembler' por cada fuente de 'sources'.
    Devuelve None si el job no lee salidas previas (sus settings no traen datapull_path + sources)."""
    jobs = _leer_json(os.path.join(settings_dir, "jobs.json")) or {}
    cfg = (_leer_json(os.path.join(settings_dir, model or "", "%s.json" % job)) or {}).get(env) or {}
    root = (jobs.get(env) or {}).get("general_root")
    fuentes, dp = cfg.get("sources"), cfg.get("datapull_path")
    if not (root is not None and isinstance(fuentes, list) and fuentes and isinstance(dp, str) and "{}" in dp):
        return None
    pv = cfg.get("pivot_path")
    return {
        "root": root,
        "base": (root + dp.format(cohort)).rstrip("/"),
        "pivote": (root + pv.format(cohort)) if isinstance(pv, str) and "{}" in pv else None,
        "previas": [(f, (root + dp.format(cohort)).rstrip("/") + "/%s/%s" % (f, SUBCARPETA)) for f in fuentes],
        "dp": dp, "root_cfg": root, "fuentes": list(fuentes)}


def _otros_cohorts(rutas, cohort, fuente, ls):
    """Cohorts hermanos (carpetas de 6 digitos junto a la del cohort pedido) que SI tienen la fuente."""
    base = rutas["base"].rstrip("/")
    padre = base.rsplit("/", 1)[0] if "/" in base else ""
    est, ents = ls(padre)
    if est != "ok":
        return []
    out = []
    for e in ents:
        if e["dir"] and re.fullmatch(r"\d{6}", e["name"]) and e["name"] != str(cohort):
            ruta = padre + "/%s/%s/%s" % (e["name"], fuente, SUBCARPETA)
            if _parquet(ruta, ls)[1]:
                out.append(e["name"])
    return sorted(out)


def salidas_previas(settings_dir, env, model, job, cohort, ls=None):
    """Lista de problemas [{ruta, fuente, tipo, detalle}] (vacia = todo bien o no aplica) y lista de avisos
    (cosas que no se pudieron verificar). tipo: falta | vacia | mas_vieja | otro_cohort | pivote_falta | pivote_vacio."""
    ls = ls or listar
    r = rutas_previas(settings_dir, env, model, job, cohort)
    if not r:
        return [], []
    problemas, avisos = [], []
    pv_t = None
    if r["pivote"]:
        est, arch = _parquet(r["pivote"], ls)
        if est == "no_existe":
            problemas.append({"ruta": r["pivote"], "fuente": "pivote", "tipo": "pivote_falta",
                              "detalle": "la entrada propia del job (pivote) no existe"})
        elif est != "ok":
            avisos.append("no se pudo listar el pivote %s (%s)" % (r["pivote"], est))
        elif not arch or not any(a["size"] for a in arch):
            problemas.append({"ruta": r["pivote"], "fuente": "pivote", "tipo": "pivote_vacio",
                              "detalle": "el pivote no tiene archivos parquet con datos"})
        else:
            pv_t = max(a["mtime"] for a in arch)
    for fuente, ruta in r["previas"]:
        est, arch = _parquet(ruta, ls)
        if est == "no_existe":
            otros = _otros_cohorts(r, cohort, fuente, ls)
            if otros:
                problemas.append({"ruta": ruta, "fuente": fuente, "tipo": "otro_cohort",
                                  "detalle": "no existe para el cohort %s; SI existe para otro cohort: %s" % (cohort, ", ".join(otros))})
            else:
                problemas.append({"ruta": ruta, "fuente": fuente, "tipo": "falta", "detalle": "la carpeta no existe"})
        elif est != "ok":
            avisos.append("no se pudo listar %s (%s)" % (ruta, est))
        elif not arch or not any(a["size"] for a in arch):
            problemas.append({"ruta": ruta, "fuente": fuente, "tipo": "vacia",
                              "detalle": "la carpeta existe pero no tiene archivos parquet con datos"})
        elif pv_t is not None and max(a["mtime"] for a in arch) < pv_t:
            problemas.append({"ruta": ruta, "fuente": fuente, "tipo": "mas_vieja",
                              "detalle": "mas vieja que el pivote que lee el job (vector_assembler: %s, pivote: %s)"
                                         % (_fmt_t(max(a["mtime"] for a in arch)), _fmt_t(pv_t))})
    return problemas, avisos


def mensaje_problemas(problemas, avisos, model, job, cohort, env, fid, settings_dir, main_py="main.py"):
    """Texto en espanol: carpeta, que esta mal y comandos exactos para regenerarla."""
    args = "--settings %s --env %s --cohort %s --fid %s" % (settings_dir, env, cohort, fid)
    L = ["=" * 64,
         "[precheck] NO SE EJECUTA %s: las salidas de jobs anteriores no son validas (cohort %s)." % (job, cohort)]
    for p in problemas:
        L.append("  - [%s] %s" % (p["tipo"], p["ruta"]))
        L.append("      %s" % p["detalle"])
    for a in avisos:
        L.append("  - aviso: %s" % a)
    L.append("  Regenerar con los MISMOS --settings/--env/--cohort/--fid que este job:")
    if any(p["tipo"] == "pivote_falta" or p["tipo"] == "pivote_vacio" for p in problemas):
        L.append("    python %s --source %s_pivot %s" % (main_py, model, args))
    L.append("    python %s --source %s_datapull %s" % (main_py, model, args))
    L.append("    python %s --source %s_%s %s" % (main_py, model, job, args))
    L.append("  Revisa que pivote, datapull y %s usen el mismo --cohort y --fid." % job)
    L.append("  Para saltar esta verificacion a proposito: export %s=1" % VAR_OMITIR)
    L.append("=" * 64)
    return "\n".join(L)


def verificar(settings_dir, env, model, job, cohort, fid, ls=None, main_py="main.py"):
    """None si se puede correr; si no, el mensaje (en espanol) para pantalla y log."""
    if os.environ.get(VAR_OMITIR) == "1":
        return None
    problemas, avisos = salidas_previas(settings_dir, env, model, job, cohort, ls)
    if not problemas:
        return None
    return mensaje_problemas(problemas, avisos, model, job, cohort, env, fid, settings_dir, main_py)


# ---------------------------------------------------------------- FID y settings
def _raiz_paquete(settings_dir):
    """Carpeta de OTRO paquete (con main.py y bank_src/) que contiene a settings_dir, o None."""
    d = os.path.realpath(settings_dir)
    for _ in range(8):
        if os.path.isfile(os.path.join(d, "main.py")) and os.path.isdir(os.path.join(d, "bank_src")):
            return d
        n = os.path.dirname(d)
        if n == d:
            return None
        d = n
    return None


def advertencias_ejecucion(fid_arg, settings_dir, aqui, real):
    """Avisos (solo REAL): FID 'demo' o no indicado; --settings que apunta a otro paquete."""
    if not real:
        return []
    out = []
    if not fid_arg or str(fid_arg).strip().lower() == "demo":
        out.append("[AVISO] FID %s en modo REAL: el FID 'demo' es el valor por defecto y no es un FID del banco; "
                   "la corrida usara ese FID en logs/tablas. Pasa --fid <tu_fid> (el mismo en pivote, datapull y score). "
                   "Se continua (no se detiene) porque algunos ambientes de prueba aceptan cualquier FID."
                   % ("no indicado (default 'demo')" if not fid_arg else "'demo'"))
    if settings_dir:
        otro = _raiz_paquete(settings_dir)
        if otro and os.path.realpath(otro) != os.path.realpath(aqui):
            out.append("[AVISO] --settings apunta a OTRO paquete: %s (este paquete corre desde %s). Los settings "
                       "pueden ser de otra version; usa los de este paquete (bank_src/settings) o confirma que es lo "
                       "que quieres." % (settings_dir, aqui))
    return out

# ---------------------------------------------------------------- vintage (pivote vs salidas previas)
def _fmt_set(v):
    return "{%s}" % ", ".join(sorted(v)) if v else "{} (sin filas)"
def verificar_vintage(settings_dir, env, model, job, cohort, fid, leer, main_py="main.py"):
    """(mensaje o None, avisos). leer(ruta) -> conjunto de vintage distintos (str) de ese parquet.
    Solo aplica a jobs que unen el pivote con vector_assembler (mismos settings que salidas_previas).
    Si no se puede leer algo, solo avisa (no detiene). Mensaje en espanol si los conjuntos difieren."""
    if os.environ.get(VAR_OMITIR) == "1":
        return None, []
    r = rutas_previas(settings_dir, env, model, job, cohort)
    if not r or not r["pivote"]:
        return None, []
    avisos = []
    try:
        piv = set(leer(r["pivote"]))
    except Exception as e:
        return None, ["no se pudo leer el vintage del pivote %s (%s: %s)" % (r["pivote"], type(e).__name__, str(e)[:120])]
    malas = []
    for fuente, ruta in r["previas"]:
        try:
            v = set(leer(ruta))
        except Exception as e:
            avisos.append("no se pudo leer el vintage de %s (%s: %s)" % (ruta, type(e).__name__, str(e)[:120]))
            continue
        if v != piv:
            malas.append((fuente, ruta, v))
    if not malas:
        return None, avisos
    args = "--settings %s --env %s --cohort %s --fid %s" % (settings_dir, env, cohort, fid)
    L = ["=" * 64,
         "[vintage] NO SE EJECUTA %s: el vintage del pivote no coincide con el de las salidas previas (cohort %s)." % (job, cohort),
         "  El join por (numcliente, vintage) dejaria TODAS las features en NULL sin dar error.",
         "  pivote   %s" % r["pivote"],
         "           vintage: %s" % _fmt_set(piv)]
    for fuente, ruta, v in malas:
        L.append("  %-8s %s" % (fuente, ruta))
        L.append("           vintage: %s" % _fmt_set(v))
    L.append("  Ojo: la carpeta del cohort (%s) y el campo vintage (columna dentro del parquet) son cosas distintas;" % cohort)
    L.append("  aqui se comparan los VALORES de la columna vintage, no la fecha de la ruta.")
    L.append("  Causa probable: salidas de corridas anteriores (de otro pivote) en la carpeta del cohort.")
    L.append("  Solucion: correr la cadena completa de nuevo para ese cohort (respalda y regenera todo):")
    L.append("    python %s --cadena %s %s" % (main_py, model, args))
    L.append("  Para saltar esta verificacion a proposito: export %s=1" % VAR_OMITIR)
    L.append("=" * 64)
    return "\n".join(L), avisos
# ---------------------------------------------------------------- limpieza por cohort (mover, no borrar)
class LimpiezaError(Exception):
    """No se pudo respaldar la carpeta del cohort: el job NO debe correr sobre datos viejos."""
_CLAVES_RUTA = ("working_path", "datapull_path", "pivot_path")
def _corte_cohort(plantilla):
    """Texto hasta el segmento '{}' (completo) de una ruta plantilla, o None si no hay ese segmento."""
    segs = plantilla.split("/")
    if "{}" not in segs:
        return None, []
    i = segs.index("{}")
    return "/".join(segs[:i + 1]), [x for x in segs[i + 1:] if x]
def plan_limpieza(settings_dir, env, model, cohort):
    """Carpetas del cohort que escriben los jobs del modelo, derivadas como el banco:
    general_root + <clave>.format(cohort) cortado en el segmento '{}' (working_path/datapull_path/pivot_path/
    output_path de <model>/*.json) y config_custom.json (env.<env>.working_path + cohort; pivot_path).
    Devuelve {"dirs": [...], "conservar": [subcarpeta del pivote]} o None si no se puede derivar.
    Si el cohort no es un nombre simple (p. ej. trae '/'), devuelve None."""
    c = str(cohort or "")
    if not re.fullmatch(r"[A-Za-z0-9_]+", c):
        return None
    jobs = _leer_json(os.path.join(settings_dir, "jobs.json")) or {}
    root = (jobs.get(env) or {}).get("general_root")
    mdir = os.path.join(settings_dir, model or "")
    dirs, conservar, pivotes = [], [], []
    def _agregar(d):
        d = d.rstrip("/")
        if d and d not in dirs:
            dirs.append(d)
    try:
        archivos = sorted(f for f in os.listdir(mdir) if f.endswith(".json"))
    except OSError:
        return None
    for f in archivos:
        data = _leer_json(os.path.join(mdir, f)) or {}
        if f == "config_custom.json":
            cfg = (data.get("env") or {}).get(env) or {}
            wp = cfg.get("working_path")
            if isinstance(wp, str) and wp.startswith("/") and "{}" not in wp:
                _agregar(wp.rstrip("/") + "/" + c)
            elif isinstance(wp, str) and wp.startswith("/") and _corte_cohort(wp)[0]:
                _agregar(_corte_cohort(wp)[0].replace("{}", c))
            v = cfg.get("pivot_path")
            if isinstance(v, str) and v.startswith("/") and _corte_cohort(v)[0]:
                pivotes.append(_corte_cohort(v) + (True,))
            continue
        cfg = data.get(env) or {}
        if not isinstance(cfg, dict) or not isinstance(root, str):
            continue
        for k in _CLAVES_RUTA:
            v = cfg.get(k)
            if not isinstance(v, str) or v.startswith("/"):
                continue
            pref, resto = _corte_cohort(v)
            if not pref:
                continue
            ruta = root + pref.replace("{}", c)
            if k == "working_path":
                _agregar(ruta)
                if f[:-5] in _PIVOTES and resto:
                    pivotes.append((pref, resto, False, ruta))
            elif k == "pivot_path":
                pivotes.append((pref, resto, False, ruta))
    # Solo se mueve lo que cuelga de working_path/<cohort>. datapull_path/pivot_path/output_path fuera de
    # working_path (tablas finales, historicos) nunca se tocan; pivot_path solo sirve para saber que
    # subcarpeta del pivote conservar cuando datapull es el primer job.
    for item in pivotes:
        pref, resto = item[0], item[1]
        ruta = (item[3] if len(item) > 3 else pref.replace("{}", c)).rstrip("/")
        if ruta in dirs and resto and resto[0] not in conservar:
            conservar.append(resto[0])
    if not dirs:
        return None
    return {"dirs": dirs, "conservar": conservar}
_PIVOTES = ("pivot", "pivote")
def _local(ruta):
    p = ruta[len("file:"):] if ruta.startswith("file:") else ruta
    return re.sub(r"^//+", "/", p)
def _es_hdfs(ruta):
    modo = (os.environ.get("BNX_PRECHECK_FS") or "").lower()
    if ruta.startswith("file:") or modo == "local":
        return False
    return ruta.startswith("hdfs:") or modo == "hdfs" or bool(shutil.which("hdfs"))
def _hdfs(args, ruta):
    try:
        return _correr_hdfs(args, 300)
    except Exception as e:
        raise LimpiezaError("no se pudo ejecutar hdfs dfs sobre %s (%s: %s)" % (ruta, type(e).__name__, e))
def _detalle(r):
    t = ((r.stderr or "") + (r.stdout or "")).strip()
    return t.splitlines()[-1][:200] if t else "codigo %s" % r.returncode
def _existe(ruta):
    if _es_hdfs(ruta):
        r = _hdfs(["-test", "-e", ruta], ruta)
        if r.returncode == 0:
            return True
        if r.returncode == 1 and not (r.stderr or "").strip():
            return False
        raise LimpiezaError("no se pudo comprobar si existe %s: %s" % (ruta, _detalle(r)))
    return os.path.exists(_local(ruta))
def _mkdir(ruta):
    if _es_hdfs(ruta):
        r = _hdfs(["-mkdir", "-p", ruta], ruta)
        if r.returncode != 0:
            raise LimpiezaError("no se pudo crear %s: %s" % (ruta, _detalle(r)))
        return
    try:
        os.makedirs(_local(ruta))
    except OSError as e:
        raise LimpiezaError("no se pudo crear %s: %s" % (ruta, e))
def _mover(origen, destino):
    if _es_hdfs(origen):
        r = _hdfs(["-mv", origen, destino], origen)
        if r.returncode != 0:
            raise LimpiezaError("no se pudo mover %s a %s: %s" % (origen, destino, _detalle(r)))
        return
    try:
        os.rename(_local(origen), _local(destino))
    except OSError as e:
        raise LimpiezaError("no se pudo mover %s a %s: %s" % (origen, destino, e))
def _cmd_mv(origen, destino):
    return ("hdfs dfs -mv %s %s" if _es_hdfs(origen) else "mv %s %s") % (origen, destino)
def respaldar_cohort(carpeta, conservar=(), sello=None):
    """Mueve la carpeta del cohort a <carpeta>_respaldo_<AAAAMMDD_HHMMSS> (renombrar, no borra nada).
    Con 'conservar' (subcarpetas, p. ej. la del pivote) mueve solo el resto del contenido a esa carpeta de respaldo.
    Devuelve {"movido": bool, "respaldo": ruta, "restaurar": [comandos], "nada": motivo}. LimpiezaError si falla."""
    carpeta = carpeta.rstrip("/")
    sello = sello or time.strftime("%Y%m%d_%H%M%S")
    resp = "%s_respaldo_%s" % (carpeta, sello)
    if not _existe(carpeta):
        return {"movido": False, "respaldo": None, "restaurar": [], "nada": "la carpeta no existe (primera corrida del cohort)"}
    if _existe(resp):
        raise LimpiezaError("el destino del respaldo ya existe: %s (reintenta en un segundo)" % resp)
    if not conservar:
        _mover(carpeta, resp)
        return {"movido": True, "respaldo": resp, "nada": None, "restaurar": [
            _cmd_mv(carpeta, "%s_nuevo_%s" % (carpeta, sello)) + "    # solo si la corrida nueva ya creo la carpeta",
            _cmd_mv(resp, carpeta)]}
    est, ents = listar(carpeta)
    if est != "ok":
        raise LimpiezaError("no se pudo listar %s (%s)" % (carpeta, est))
    mover = [e["name"] for e in ents if e["name"] not in conservar]
    if not mover:
        return {"movido": False, "respaldo": None, "restaurar": [], "nada": "no hay nada que mover (solo queda: %s)" % ", ".join(conservar)}
    _mkdir(resp)
    hechos = []
    for n in mover:
        _mover("%s/%s" % (carpeta, n), "%s/%s" % (resp, n))
        hechos.append(n)
    return {"movido": True, "respaldo": resp, "nada": None,
            "restaurar": [_cmd_mv("%s/%s" % (resp, n), "%s/%s" % (carpeta, n)) for n in hechos]}
class Limpieza:
    """Una por corrida: limpia el cohort del modelo solo antes del PRIMER job del modelo en esta corrida y solo
    si ese job es pivote (todo el cohort) o datapull (todo menos el pivote). Jobs posteriores (score...) no limpian."""
    def __init__(self):
        self.vistos = set()
    @staticmethod
    def tipo(job):
        j = str(job or "").lower()
        return "pivote" if j in _PIVOTES else ("datapull" if j == "datapull" else None)
    def antes_de(self, settings_dir, env, model, job, cohort, real=True, sello=None):
        """Texto en espanol de lo hecho (o None si no corresponde). Lanza LimpiezaError si no se pudo respaldar."""
        primero = model not in self.vistos
        self.vistos.add(model)
        if not real or not primero or self.tipo(job) is None:
            return None
        if os.environ.get(VAR_NO_LIMPIAR) == "1":
            return "[limpieza] desactivada (%s=1): no se respalda nada del cohort %s de %s." % (VAR_NO_LIMPIAR, cohort, model)
        plan = plan_limpieza(settings_dir, env, model, cohort)
        if not plan:
            return ("[limpieza] AVISO: no se pudo derivar la carpeta del cohort %s desde los settings de %s "
                    "(faltan working_path/datapull_path con '{}'); NO se respaldo nada." % (cohort, model))
        conservar = plan["conservar"] if self.tipo(job) == "datapull" else []
        L = ["[limpieza] cohort %s de %s: antes de %s se mueven (no se borran) las salidas intermedias anteriores." % (cohort, model, job)]
        for d in plan["dirs"]:
            try:
                r = respaldar_cohort(d, conservar, sello)
            except LimpiezaError as e:
                raise LimpiezaError("[limpieza] ERROR: no se pudo respaldar %s: %s. NO se ejecuta %s para no "
                                    "seguir sobre datos viejos. Corrige el permiso/ruta o desactiva la limpieza "
                                    "a proposito con export %s=1." % (d, e, job, VAR_NO_LIMPIAR))
            if not r["movido"]:
                L.append("  %s: %s" % (d, r["nada"]))
                continue
            L.append("  %s -> %s" % (d, r["respaldo"]))
            if conservar:
                L.append("  (se conserva: %s, que es la entrada de datapull)" % ", ".join(conservar))
            L.append("  Para restaurar:")
            L += ["    " + c for c in r["restaurar"]]
        return "\n".join(L)

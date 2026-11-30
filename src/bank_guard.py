"""Verificaciones de seguridad ANTES de correr un job del banco en modo REAL (solo stdlib, viaja como bank_guard.py).

1. salidas_previas(): los jobs que leen salidas intermedias de jobs anteriores del mismo modelo
   (<general_root><datapull_path.format(cohort)>/<fuente>/vector_assembler, como arma el score) deben
   encontrarlas: que existan, tengan parquet, no sean mas viejas que la entrada propia del job (pivote)
   y, si faltan, avisar si existen para OTRO cohort. Solo listados (ls) de carpetas: nunca lee datos.
2. advertencias_ejecucion(): FID "demo"/no indicado en modo real y --settings de OTRO paquete.

Variables: BNX_SKIP_PRECHECK_UPSTREAM=1 omite la verificacion de salidas previas (a proposito);
BNX_PRECHECK_FS=local|hdfs fuerza como se listan las rutas sin esquema.
"""
import json
import os
import re
import shutil
import subprocess
import time

VAR_OMITIR = "BNX_SKIP_PRECHECK_UPSTREAM"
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
        r = subprocess.run(["hdfs", "dfs", "-ls", ruta], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=90)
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
        "base": root + dp.format(cohort),
        "pivote": (root + pv.format(cohort)) if isinstance(pv, str) and "{}" in pv else None,
        "previas": [(f, root + dp.format(cohort) + "/%s/%s" % (f, SUBCARPETA)) for f in fuentes],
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

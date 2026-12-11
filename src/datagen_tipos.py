"""Datos sinteticos con tipos, longitudes y precision (varchar(23), int(9), decimal(23,2)...).

Este modulo NO escribe archivos: valida la solicitud, interpreta los tipos y genera bloques de
valores nativos (listas por columna) que consumen los escritores de `datagen_formatos`.

Valores nativos por familia:
  texto      -> str
  entero     -> int
  decimal    -> int SIN ESCALA (unscaled): 123.45 con decimal(10,2) es 12345
  double/float -> float
  fecha      -> int, dias desde 1970-01-01
  timestamp  -> int, segundos desde 1970-01-01 00:00:00
  boolean    -> bool

La generacion es determinista por (semilla, bloque): cada bloque de BLOQUE_FILAS filas usa
random.Random("<semilla>:<bloque>"), asi la salida no depende de los formatos elegidos.
Compatible con Python 3.8.
"""
import os
import random
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from src import datagen

BLOQUE_FILAS = 50000
MAX_COLUMNAS = 500
MAX_LONGITUD_TEXTO = 4000
FILAS_EXCEL_POR_HOJA = 1048575

FORMATOS_SALIDA = ("csv", "xlsx", "parquet", "ancho_fijo")
FORMATO_FECHA_DEFECTO = "YYYY-MM-DD"
FORMATO_TS_DEFECTO = "YYYY-MM-DD HH:MI:SS"

# Solo estas claves de restriccion de grafo se copian a la columna (nunca del cliente a ciegas).
RESTRICCIONES_PERMITIDAS = ("join_key", "pii", "num_satisfy", "num_not_equal", "num_exact",
                            "str_value", "str_not_equal", "str_value_src", "max_precision")

_RE_NOMBRE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_RE_TIPO = re.compile(r"^\s*([A-Za-z]+)\s*(?:\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?\s*$")
_RE_FMT = re.compile(r"YYYY|YY|MM|DD|HH|MI|SS|[ \-/.:T_]")
_RE_ARCHIVO = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")

_ALIAS = {
    "varchar": "varchar", "char": "char", "string": "string",
    "int": "int", "integer": "int", "bigint": "bigint",
    "decimal": "decimal", "numeric": "decimal",
    "double": "double", "float": "float",
    "date": "date", "timestamp": "timestamp", "boolean": "boolean",
}
_FAMILIA = {"varchar": "texto", "char": "texto", "string": "texto", "int": "entero",
            "bigint": "entero", "decimal": "decimal", "double": "double", "float": "float",
            "date": "fecha", "timestamp": "timestamp", "boolean": "boolean"}

TIPOS_CATALOGO = [
    {"tipo": "varchar", "params": "longitud 1..4000 (defecto 50)"},
    {"tipo": "char", "params": "longitud 1..4000 (defecto 1)"},
    {"tipo": "string", "params": "longitud 1..4000 (defecto 50)"},
    {"tipo": "int", "params": "digitos 1..9 (defecto 9); 10..18 se guarda como 64 bits"},
    {"tipo": "bigint", "params": "digitos 1..18 (defecto 18)"},
    {"tipo": "decimal", "params": "precision 1..38, escala 0..precision (defecto 18,2)"},
    {"tipo": "double", "params": ""},
    {"tipo": "float", "params": ""},
    {"tipo": "date", "params": "formato con YYYY YY MM DD y separadores"},
    {"tipo": "timestamp", "params": "formato con YYYY YY MM DD HH MI SS y separadores"},
    {"tipo": "boolean", "params": ""},
]

# Rango de fechas generadas: 2000-01-01 .. 2026-12-31
DIA_MIN = (date(2000, 1, 1) - date(1970, 1, 1)).days
DIA_MAX = (date(2026, 12, 31) - date(1970, 1, 1)).days
SEG_MIN = DIA_MIN * 86400
SEG_MAX = DIA_MAX * 86400 + 86399


class ErrorDatagen(ValueError):
    """Solicitud invalida; el mensaje esta en espanol y se muestra tal cual al usuario."""


@dataclass(frozen=True, eq=False)
class Col:
    nombre: str
    base: str            # varchar char string int bigint decimal double float date timestamp boolean
    familia: str         # texto entero decimal double float fecha timestamp boolean
    longitud: int = 0    # texto: largo; entero: digitos
    precision: int = 0   # decimal
    escala: int = 0      # decimal
    formato: str = ""    # fecha / timestamp
    con_signo: bool = False
    restricciones: dict = field(default_factory=dict)

    @property
    def tipo_texto(self):
        """Tipo declarado normalizado, p.ej. varchar(23), decimal(23,2), date."""
        if self.familia in ("texto", "entero"):
            return "%s(%d)" % (self.base, self.longitud)
        if self.familia == "decimal":
            return "decimal(%d,%d)" % (self.precision, self.escala)
        return self.base

    @property
    def es_64(self):
        return self.familia == "entero" and self.longitud > 9


# ---------------------------------------------------------------------------
# Limites
# ---------------------------------------------------------------------------
def _env_int(nombre, defecto):
    try:
        v = int(os.environ.get(nombre, ""))
    except (TypeError, ValueError):
        return defecto
    return v if v > 0 else defecto


def limites():
    """Limites vigentes (se leen del entorno en cada llamada)."""
    return {
        "max_filas": _env_int("BNX_DATAGEN_MAX_FILAS", 20000000),
        "max_filas_xlsx": _env_int("BNX_DATAGEN_MAX_FILAS_XLSX", 5000000),
        "max_mb": _env_int("BNX_DATAGEN_MAX_MB", 20480),
        "max_seg": _env_int("BNX_DATAGEN_MAX_SEG", 3600),
        "ttl_h": _env_int("BNX_DATAGEN_TTL_H", 24),
        "max_columnas": MAX_COLUMNAS,
        "bloque_filas": BLOQUE_FILAS,
        "filas_excel_por_hoja": FILAS_EXCEL_POR_HOJA,
    }


def _miles(n):
    return "{:,}".format(int(n)).replace(",", ".")


# ---------------------------------------------------------------------------
# Formatos de fecha
# ---------------------------------------------------------------------------
_CAMPO_IDX = {"YYYY": 0, "YY": 1, "MM": 2, "DD": 3, "HH": 4, "MI": 5, "SS": 6}
_CAMPO_FMT = {"YYYY": "%04d", "YY": "%02d", "MM": "%02d", "DD": "%02d", "HH": "%02d",
              "MI": "%02d", "SS": "%02d"}
_PLANTILLAS = {}
_CACHE_DIA = {}


def _tokens_formato(formato):
    """Lista de tokens; 'MM' justo despues de 'HH:' se lee como minutos (MI)."""
    toks, pos = [], 0
    while pos < len(formato):
        m = _RE_FMT.match(formato, pos)
        if not m:
            return None
        t = m.group(0)
        if t == "MM" and toks[-2:] == ["HH", ":"]:
            t = "MI"
        toks.append(t)
        pos = m.end()
    return toks


def validar_formato(formato, es_timestamp, nombre_col="columna"):
    if not isinstance(formato, str) or not formato.strip() or len(formato) > 32:
        raise ErrorDatagen("Formato de fecha invalido en '%s': use hasta 32 caracteres con YYYY YY MM DD%s."
                           % (nombre_col, " HH MI SS" if es_timestamp else ""))
    toks = _tokens_formato(formato)
    if toks is None:
        raise ErrorDatagen("Formato de fecha invalido en '%s' (%s): solo se admiten YYYY, YY, MM, DD, HH, MI, SS "
                           "y los separadores espacio - / . : T _" % (nombre_col, formato))
    campos = [t for t in toks if t in _CAMPO_IDX]
    if not campos:
        raise ErrorDatagen("El formato de '%s' debe tener al menos un campo (YYYY, MM, DD...)." % nombre_col)
    if len(set(campos)) != len(campos) or ("YYYY" in campos and "YY" in campos):
        raise ErrorDatagen("El formato de '%s' repite un campo (%s)." % (nombre_col, formato))
    if not es_timestamp and any(t in ("HH", "MI", "SS") for t in campos):
        raise ErrorDatagen("El tipo date de '%s' no admite horas, minutos ni segundos; use timestamp." % nombre_col)
    return toks


def formato_strptime(formato):
    """Convierte el formato del portal a un formato de datetime.strptime (para verificar/leer)."""
    mapa = {"YYYY": "%Y", "YY": "%y", "MM": "%m", "DD": "%d", "HH": "%H", "MI": "%M", "SS": "%S"}
    return "".join(mapa.get(t, t) for t in _tokens_formato(formato))


def _plantilla(formato):
    p = _PLANTILLAS.get(formato)
    if p is None:
        partes, orden = [], []
        for t in _tokens_formato(formato):
            if t in _CAMPO_IDX:
                partes.append(_CAMPO_FMT[t])
                orden.append(_CAMPO_IDX[t])
            else:
                partes.append(t)
        p = ("".join(partes), tuple(orden))
        _PLANTILLAS[formato] = p
    return p


def _campos_dia(dias):
    c = _CACHE_DIA.get(dias)
    if c is None:
        d = date(1970, 1, 1) + timedelta(days=dias)
        c = (d.year, d.year % 100, d.month, d.day)
        if len(_CACHE_DIA) < 60000:
            _CACHE_DIA[dias] = c
    return c


def formatear_fecha(col, dias):
    plantilla, orden = _plantilla(col.formato)
    campos = _campos_dia(dias) + (0, 0, 0)
    return plantilla % tuple(campos[i] for i in orden)


def formatear_ts(col, segs):
    plantilla, orden = _plantilla(col.formato)
    dias, resto = divmod(segs, 86400)
    h, resto = divmod(resto, 3600)
    mi, s = divmod(resto, 60)
    campos = _campos_dia(dias) + (h, mi, s)
    return plantilla % tuple(campos[i] for i in orden)


def texto_decimal(sin_escala, escala):
    """Texto exacto de un decimal guardado sin escala: (12345, 2) -> '123.45'."""
    neg = sin_escala < 0
    d = str(abs(sin_escala))
    if escala:
        d = d.rjust(escala + 1, "0")
        d = d[:-escala] + "." + d[-escala:]
    return ("-" + d) if neg else d


def valor_texto(col, v):
    """Texto de un valor nativo (CSV / celdas de texto de Excel)."""
    f = col.familia
    if f == "texto":
        return v
    if f == "entero":
        return str(v)
    if f == "decimal":
        return texto_decimal(v, col.escala)
    if f == "double":
        return "%.6f" % v
    if f == "float":
        return "%.4f" % v
    if f == "fecha":
        return formatear_fecha(col, v)
    if f == "timestamp":
        return formatear_ts(col, v)
    return "true" if v else "false"


def ancho_texto(col):
    """Maximo de caracteres del texto de la columna (para estimar tamanos)."""
    f = col.familia
    if f == "texto":
        return col.longitud
    if f == "entero":
        return col.longitud + (1 if col.con_signo else 0)
    if f == "decimal":
        return col.precision + (1 if col.escala else 0) + (1 if col.con_signo else 0)
    if f == "double":
        return 14
    if f == "float":
        return 10
    if f in ("fecha", "timestamp"):
        return len(col.formato)
    return 5


# ---------------------------------------------------------------------------
# Tipos
# ---------------------------------------------------------------------------
def _entero_param(txt):
    return None if txt is None else int(txt)


def parsear_tipo(texto, nombre_col, formato=None, con_signo=False, restricciones=None):
    """Interpreta 'varchar(23)', 'decimal(23,2)', 'int(9)'... y devuelve una `Col` inmutable."""
    if not isinstance(texto, str):
        raise ErrorDatagen("La columna '%s' no tiene tipo." % nombre_col)
    m = _RE_TIPO.match(texto)
    base = _ALIAS.get(m.group(1).lower()) if m else None
    if base is None:
        raise ErrorDatagen("Tipo desconocido en '%s': '%s'. Tipos validos: varchar, char, string, int, bigint, "
                           "decimal, double, float, date, timestamp, boolean." % (nombre_col, texto))
    p1, p2 = _entero_param(m.group(2)), _entero_param(m.group(3))
    fam = _FAMILIA[base]
    con_signo = bool(con_signo)
    restr = {}
    for k in RESTRICCIONES_PERMITIDAS:
        if restricciones and k in restricciones and restricciones[k] is not None:
            restr[k] = restricciones[k]
    if fam in ("double", "float", "fecha", "timestamp", "boolean") and (p1 is not None):
        raise ErrorDatagen("El tipo %s de '%s' no lleva parametros entre parentesis." % (base, nombre_col))
    if fam in ("texto", "entero") and p2 is not None:
        raise ErrorDatagen("El tipo %s de '%s' solo lleva un numero entre parentesis." % (base, nombre_col))
    if fam == "texto":
        n = p1 if p1 is not None else (1 if base == "char" else 50)
        if not 1 <= n <= MAX_LONGITUD_TEXTO:
            raise ErrorDatagen("La longitud de '%s' (%s) debe estar entre 1 y %d." % (nombre_col, texto.strip(), MAX_LONGITUD_TEXTO))
        return Col(nombre_col, base, fam, longitud=n, restricciones=restr)
    if fam == "entero":
        n = p1 if p1 is not None else (18 if base == "bigint" else 9)
        tope = 18
        if not 1 <= n <= tope:
            raise ErrorDatagen("Los digitos de '%s' (%s) deben estar entre 1 y %d." % (nombre_col, texto.strip(), tope))
        return Col(nombre_col, base, fam, longitud=n, con_signo=con_signo, restricciones=restr)
    if fam == "decimal":
        if p1 is None:
            p, s = 18, 2
        else:
            p, s = p1, (p2 if p2 is not None else 0)
        if not 1 <= p <= 38:
            raise ErrorDatagen("La precision de '%s' (%s) debe estar entre 1 y 38." % (nombre_col, texto.strip()))
        if not 0 <= s <= p:
            raise ErrorDatagen("La escala de '%s' (%s) debe estar entre 0 y la precision (%d)." % (nombre_col, texto.strip(), p))
        return Col(nombre_col, "decimal", fam, precision=p, escala=s, con_signo=con_signo, restricciones=restr)
    if fam in ("fecha", "timestamp"):
        fmt = formato if formato not in (None, "") else (FORMATO_FECHA_DEFECTO if fam == "fecha" else FORMATO_TS_DEFECTO)
        validar_formato(fmt, fam == "timestamp", nombre_col)
        return Col(nombre_col, base, fam, formato=fmt, restricciones=restr)
    return Col(nombre_col, base, fam, restricciones=restr)


def _como_int(valor, etiqueta, minimo, maximo):
    if isinstance(valor, bool):
        raise ErrorDatagen("%s debe ser un numero entero." % etiqueta)
    try:
        v = int(valor)
    except (TypeError, ValueError):
        raise ErrorDatagen("%s debe ser un numero entero." % etiqueta)
    if not minimo <= v <= maximo:
        raise ErrorDatagen("%s debe estar entre %s y %s." % (etiqueta, _miles(minimo), _miles(maximo)))
    return v


def estimar_mb(cols, filas, formatos):
    """Estimacion gruesa (MB) del total escrito por todos los formatos pedidos."""
    ancho = sum(ancho_texto(c) + 1 for c in cols)
    factores = {"csv": 1.0, "xlsx": 0.9, "parquet": 0.5, "ancho_fijo": 1.0}
    total = sum(ancho * filas * factores.get(f, 1.0) for f in formatos)
    return int(total / (1024 * 1024)) + 1


def validar_solicitud(columnas, filas, formatos, opciones=None):
    """Valida y normaliza. Devuelve {'cols','filas','formatos','opciones'} o lanza ErrorDatagen."""
    lim = limites()
    opc = dict(opciones or {})
    if not isinstance(columnas, list) or not columnas:
        raise ErrorDatagen("Defina al menos una columna.")
    if len(columnas) > lim["max_columnas"]:
        raise ErrorDatagen("Maximo %d columnas por archivo (recibidas %d)." % (lim["max_columnas"], len(columnas)))
    filas = _como_int(filas, "Las filas", 1, lim["max_filas"])
    if not isinstance(formatos, (list, tuple)) or not formatos:
        raise ErrorDatagen("Elija al menos un formato de salida.")
    fmts = []
    for f in formatos:
        if f not in FORMATOS_SALIDA:
            raise ErrorDatagen("Formato de salida desconocido: '%s'. Validos: %s." % (f, ", ".join(FORMATOS_SALIDA)))
        if f not in fmts:
            fmts.append(f)
    if "xlsx" in fmts and filas > lim["max_filas_xlsx"]:
        raise ErrorDatagen("Excel admite 1.048.576 filas por hoja; para %s filas use CSV o Parquet "
                           "(límite de Excel en este portal: %s filas)." % (_miles(filas), _miles(lim["max_filas_xlsx"])))
    cols, vistos = [], set()
    for i, c in enumerate(columnas):
        if not isinstance(c, dict):
            raise ErrorDatagen("La columna %d no es valida." % (i + 1))
        nombre = c.get("name", c.get("nombre"))
        if not isinstance(nombre, str) or not _RE_NOMBRE.match(nombre):
            raise ErrorDatagen("Nombre de columna invalido: '%s'. Use letras, numeros y guion bajo (maximo 64, "
                               "sin empezar por numero)." % (nombre,))
        if nombre.lower() in vistos:
            raise ErrorDatagen("Nombre de columna duplicado: '%s'." % nombre)
        vistos.add(nombre.lower())
        tipo = c.get("type", c.get("tipo"))
        cols.append(parsear_tipo(tipo, nombre, c.get("formato"), c.get("con_signo", False), c))
    norm = {}
    norm["semilla"] = _como_int(opc.get("semilla", opc.get("seed", 42)), "La semilla", 0, 2 ** 31 - 1)
    norm["delimitador"] = opc.get("delimitador", ",")
    if norm["delimitador"] not in (",", ";"):
        raise ErrorDatagen("El delimitador del CSV debe ser ',' o ';'.")
    for clave, validos, defecto in (("terminador", ("lf", "crlf", "ninguno"), "lf"),
                                    ("relleno_num", ("cero", "espacio"), "cero"),
                                    ("punto_decimal", ("implicito", "explicito"), "implicito")):
        v = opc.get(clave, defecto)
        if v not in validos:
            raise ErrorDatagen("Opcion '%s' invalida: '%s'. Validas: %s." % (clave, v, ", ".join(validos)))
        norm[clave] = v
    nombre_arch = opc.get("nombre", "datos")
    if not isinstance(nombre_arch, str) or not _RE_ARCHIVO.match(nombre_arch):
        raise ErrorDatagen("Nombre de archivo invalido: use letras, numeros, guion y guion bajo (maximo 64).")
    norm["nombre"] = nombre_arch
    mb = estimar_mb(cols, filas, fmts)
    if mb > lim["max_mb"]:
        raise ErrorDatagen("El tamano estimado (%s MB) supera el limite de %s MB. Reduzca filas, columnas o formatos."
                           % (_miles(mb), _miles(lim["max_mb"])))
    return {"cols": cols, "filas": filas, "formatos": fmts, "opciones": norm}


# ---------------------------------------------------------------------------
# Generacion
# ---------------------------------------------------------------------------
_HEX = "0123456789ABCDEF"


def rng_bloque(semilla, bloque):
    return random.Random("%s:%d" % (semilla, bloque))


def _tipo_datagen(col):
    return {"texto": "string", "entero": "integer", "decimal": "decimal", "double": "decimal",
            "float": "decimal", "fecha": "date", "timestamp": "datetime", "boolean": "boolean"}[col.familia]


def _restringida(col):
    r = col.restricciones
    if r.get("join_key") or r.get("num_satisfy") is not None:
        return True
    if r.get("pii") and col.familia == "texto":
        return True
    return r.get("str_value") is not None and bool(r.get("str_value_src"))


def _a_entero(v):
    """Entero a partir de lo que devuelva datagen._gen_value (numero, texto de pool, fecha)."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v)
    if re.search(r"\d{4}$", s):          # pool de join_key: PREFIJO0001
        return int(s[-4:])
    d = re.findall(r"\d+", s)
    return int(d[-1]) if d else 0


def _a_decimal(v):
    if isinstance(v, bool):
        return Decimal(int(v))
    if isinstance(v, (int, float)):
        return Decimal(repr(v)) if isinstance(v, float) else Decimal(v)
    s = str(v)
    try:
        return Decimal(s)
    except Exception:
        return Decimal(_a_entero(s))


def ajustar(col, v):
    """Fuerza un valor cualquiera (de datagen._gen_value) al tipo declarado y sus limites."""
    f = col.familia
    if f == "texto":
        s = v if isinstance(v, str) else str(v)
        n = col.longitud
        if col.base == "char":
            s = s.replace(" ", "_")
            return s[:n] if len(s) >= n else s.rjust(n, "0")
        s = s[:n].rstrip()
        return s if s else "X"
    if f == "entero":
        lim = 10 ** col.longitud - 1
        x = _a_entero(v)
        if col.con_signo:
            return max(-lim, min(lim, x))
        return min(lim, abs(x))
    if f == "decimal":
        lim = 10 ** col.precision - 1
        if isinstance(v, str) and not re.match(r"^-?\d+(\.\d+)?$", v):
            x = _a_entero(v) * 10 ** col.escala     # clave de join (texto de pool) -> numero
        else:
            x = int((_a_decimal(v).scaleb(col.escala)).to_integral_value(ROUND_HALF_UP))
        if col.con_signo:
            return max(-lim, min(lim, x))
        return min(lim, abs(x))
    if f in ("double", "float"):
        try:
            x = float(v) if not isinstance(v, str) else float(_a_decimal(v))
        except (TypeError, ValueError):
            x = float(_a_entero(v))
        return round(x, 6 if f == "double" else 4)
    if f == "fecha":
        return _a_dia(v)
    if f == "timestamp":
        return _a_segundos(v)
    if isinstance(v, bool):
        return v
    return _a_entero(v) % 2 == 0


def _a_dia(v):
    if isinstance(v, str) and re.match(r"^\d{4}-\d{2}-\d{2}", v):
        return (date(int(v[0:4]), int(v[5:7]), int(v[8:10])) - date(1970, 1, 1)).days
    return DIA_MIN + _a_entero(v) % (DIA_MAX - DIA_MIN + 1)


def _a_segundos(v):
    if isinstance(v, str) and re.match(r"^\d{4}-\d{2}-\d{2}", v):
        base = _a_dia(v) * 86400
        if len(v) >= 19:
            base += int(v[11:13]) * 3600 + int(v[14:16]) * 60 + int(v[17:19])
        return base
    return SEG_MIN + (_a_entero(v) * 86400) % (SEG_MAX - SEG_MIN + 1)


def _columna_restringida(col, rng, fila_ini, n):
    d = dict(col.restricciones)
    if col.familia != "texto":
        d.pop("pii", None)
    d["name"] = col.nombre
    d["type"] = _tipo_datagen(col)
    if d.get("num_satisfy") is not None and col.familia in ("decimal", "double", "float"):
        d["type"] = "decimal"
    return [ajustar(col, datagen._gen_value(d, rng, fila_ini + i)) for i in range(n)]


def _columna_libre(col, rng, n):
    f = col.familia
    if f == "texto":
        ln = col.longitud
        if col.base == "char":
            return ["%0*X" % (ln, rng.getrandbits(4 * ln)) for _ in range(n)]
        lo = max(1, (ln + 1) // 2)
        return ["%0*X" % (k, rng.getrandbits(4 * k)) for k in (rng.randint(lo, ln) for _ in range(n))]
    if f == "entero":
        lim = 10 ** col.longitud - 1
        if col.con_signo:
            return [rng.randint(-lim, lim) for _ in range(n)]
        return [rng.randint(0, lim) for _ in range(n)]
    if f == "decimal":
        tope = 10 ** col.precision
        if col.con_signo:
            return [rng.randrange(tope) * (1 if rng.random() < 0.5 else -1) for _ in range(n)]
        return [rng.randrange(tope) for _ in range(n)]
    if f == "double":
        return [round(rng.random() * 1e6, 6) for _ in range(n)]
    if f == "float":
        return [round(rng.random() * 1e4, 4) for _ in range(n)]
    if f == "fecha":
        return [rng.randint(DIA_MIN, DIA_MAX) for _ in range(n)]
    if f == "timestamp":
        return [rng.randint(SEG_MIN, SEG_MAX) for _ in range(n)]
    return [rng.random() < 0.5 for _ in range(n)]


def generar_bloque(cols, rng, fila_ini, n):
    """n filas a partir del indice global `fila_ini`. Devuelve una lista de valores por columna."""
    return [_columna_restringida(c, rng, fila_ini, n) if _restringida(c) else _columna_libre(c, rng, n)
            for c in cols]


def iterar_bloques(cols, filas, semilla, bloque_filas=BLOQUE_FILAS):
    """Genera (indice_bloque, fila_ini, columnas) hasta completar `filas`."""
    fila_ini, bloque = 0, 0
    while fila_ini < filas:
        n = min(bloque_filas, filas - fila_ini)
        yield bloque, fila_ini, generar_bloque(cols, rng_bloque(semilla, bloque), fila_ini, n)
        fila_ini += n
        bloque += 1

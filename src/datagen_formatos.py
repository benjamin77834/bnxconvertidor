"""Escritores de salida para los datos sinteticos con tipos: CSV, Excel (xlsx), Parquet y
ancho fijo, mas los layouts .dml (Ab Initio), .cpy (COBOL) y .schema.json.

Todo en biblioteca estandar (el servidor del banco no garantiza xlsxwriter, openpyxl ni pyarrow).

CONVENCION DE ANCHO FIJO (la misma que describen el .dml, el .cpy y la UI):
  * ASCII: el texto se translitera con NFKD a ASCII, 1 caracter = 1 byte. El registro mide
    exactamente la suma de los anchos de campo. Sin cabecera, sin delimitadores, sin comillas.
  * Terminador de registro (opcion `terminador`): lf (defecto, \\n), crlf o ninguno (estilo mainframe).
  * Texto, fecha y timestamp: alineados a la izquierda, rellenos con espacios a la derecha.
    Fecha/timestamp miden lo que mide su formato.
  * int(n): alineado a la derecha en n posiciones, relleno `0` (defecto) o espacio
    (opcion `relleno_num`: cero|espacio). Con signo (`con_signo`): n+1 posiciones, signo +/- al
    PRINCIPIO (con relleno cero el signo va primero: -000123): COBOL PIC S9(n) SIGN IS LEADING
    SEPARATE CHARACTER.
  * decimal(p,s): `punto_decimal` implicito (defecto; sin punto, ancho p, COBOL PIC 9(p-s)V9(s)) o
    explicito (con punto, ancho p+1, numerico editado PIC 9(p-s).9(s)). Mismo relleno y signo
    que los enteros. Con s=0 no hay punto en ninguno de los dos modos.
  * double/float no tienen longitud declarada: se escriben con punto explicito en 18 posiciones
    (6 decimales) y 14 (4 decimales).
  * boolean: 1 byte, 1/0.

Compatible con Python 3.8.
"""
import csv
import json
import os
import re
import unicodedata
import zipfile
from xml.sax.saxutils import escape

from src import datagen_tipos as dt
from src.parquet_stream import ParquetStream

FILAS_POR_HOJA = 1048575
# Sintaxis DML del decimal con escala. Aislada en una constante para ajustarla en el banco: no hay
# documentacion de Ab Initio disponible sin conexion y esta forma no esta verificada.
DML_DECIMAL_CON_ESCALA = "decimal({p},{s})"
DML_DECIMAL_ENTERO = "decimal({p})"

EXTENSIONES = {"csv": ".csv", "xlsx": ".xlsx", "parquet": ".parquet", "ancho_fijo": ".dat"}
_TERMINADOR = {"lf": "\n", "crlf": "\r\n", "ninguno": ""}


# ---------------------------------------------------------------------------
# Ancho fijo
# ---------------------------------------------------------------------------
def ancho_campo(col, opc):
    f = col.familia
    signo = 1 if col.con_signo else 0
    if f == "texto":
        return col.longitud
    if f in ("fecha", "timestamp"):
        return len(col.formato)
    if f == "entero":
        return col.longitud + signo
    if f == "decimal":
        punto = 1 if (opc.get("punto_decimal") == "explicito" and col.escala > 0) else 0
        return col.precision + punto + signo
    if f == "double":
        return 18
    if f == "float":
        return 14
    return 1


def layout_fijo(cols, opc):
    """[(col, ancho, inicio_0)], largo_registro (sin terminador)."""
    out, pos = [], 0
    for c in cols:
        w = ancho_campo(c, opc)
        out.append((c, w, pos))
        pos += w
    return out, pos


def a_ascii(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")


def _cuerpo_decimal(col, u, opc):
    """Digitos de |u| con o sin punto, con ceros a la izquierda (relleno cero) o sin ellos."""
    p, s = col.precision, col.escala
    d = str(abs(u)).rjust(p, "0")
    explicito = opc.get("punto_decimal") == "explicito" and s > 0
    if explicito:
        ent, frac = d[:p - s], d[p - s:]
        cuerpo = ent + "." + frac
    else:
        ent, cuerpo = d[:p - s], d
    if opc.get("relleno_num") == "espacio":
        if explicito:
            ent = ent.lstrip("0") or ("0" if p - s > 0 else "")
            return ent + "." + d[p - s:]
        return d.lstrip("0") or "0"
    return cuerpo


def campo_fijo(col, v, opc, ancho):
    f = col.familia
    if f == "texto":
        return a_ascii(v)[:ancho].ljust(ancho)
    if f in ("fecha", "timestamp"):
        return dt.valor_texto(col, v).ljust(ancho)
    if f == "boolean":
        return "1" if v else "0"
    cero = opc.get("relleno_num") != "espacio"
    if f in ("double", "float"):
        cuerpo = dt.valor_texto(col, v)
        return cuerpo.rjust(ancho, "0" if cero else " ")
    if f == "entero":
        cuerpo = str(abs(v))
        base = col.longitud
        signo = ("-" if v < 0 else "+") if col.con_signo else ""
    else:
        cuerpo = _cuerpo_decimal(col, v, opc)
        base = ancho - (1 if col.con_signo else 0)
        signo = ("-" if v < 0 else "+") if col.con_signo else ""
    if cero:
        return signo + cuerpo.rjust(base, "0")
    return (signo + cuerpo).rjust(ancho)


class _EscritorFijo:
    def __init__(self, path, cols, opc):
        self.cols, self.opc = cols, opc
        self.anchos = [ancho_campo(c, opc) for c in cols]
        self.term = _TERMINADOR[opc.get("terminador", "lf")]
        self._f = open(path, "wb")

    def escribir_bloque(self, listas):
        cols = [[campo_fijo(c, v, self.opc, w) for v in vals]
                for c, w, vals in zip(self.cols, self.anchos, listas)]
        t = self.term
        self._f.write("".join(["".join(partes) + t for partes in zip(*cols)]).encode("ascii"))

    def cerrar(self):
        self._f.close()


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------
class _EscritorCsv:
    def __init__(self, path, cols, opc):
        self.cols = cols
        self._f = open(path, "w", newline="", encoding="utf-8")
        self._w = csv.writer(self._f, delimiter=opc.get("delimitador", ","), lineterminator="\n")
        self._w.writerow([c.nombre for c in cols])

    def escribir_bloque(self, listas):
        txt = [vals if c.familia == "texto" else [dt.valor_texto(c, v) for v in vals]
               for c, vals in zip(self.cols, listas)]
        self._w.writerows(zip(*txt))

    def cerrar(self):
        self._f.close()


# ---------------------------------------------------------------------------
# XLSX (escritor en streaming con zipfile)
# ---------------------------------------------------------------------------
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_RE_CTRL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _letra_columna(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


class _EscritorXlsx:
    def __init__(self, path, cols, opc, filas_por_hoja=None):
        self.cols = cols
        self.por_hoja = int(filas_por_hoja or FILAS_POR_HOJA)
        self.letras = [_letra_columna(i) for i in range(len(cols))]
        self._zf = zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True)
        self._hoja = None
        self.hojas = 0
        self._en_hoja = 0
        self._fila = 0
        # texto = True: celda de texto; False: numerica; "b": booleana
        self._modo = []
        for c in cols:
            f = c.familia
            if f in ("texto", "fecha", "timestamp"):
                self._modo.append(True)
            elif f == "entero":
                self._modo.append(c.longitud > 15)
            elif f == "decimal":
                self._modo.append(c.precision > 15)
            elif f == "boolean":
                self._modo.append("b")
            else:
                self._modo.append(False)

    def _celda_texto(self, ref, s):
        return '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, escape(_RE_CTRL.sub("", s)))

    def _abrir_hoja(self):
        self.hojas += 1
        self._hoja = self._zf.open("xl/worksheets/sheet%d.xml" % self.hojas, "w", force_zip64=True)
        self._hoja.write(('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                          '<worksheet xmlns="%s"><sheetData>' % _NS).encode("utf-8"))
        cab = "".join(self._celda_texto("%s1" % l, c.nombre) for l, c in zip(self.letras, self.cols))
        self._hoja.write(('<row r="1">%s</row>' % cab).encode("utf-8"))
        self._en_hoja = 0

    def _cerrar_hoja(self):
        if self._hoja is not None:
            self._hoja.write(b"</sheetData></worksheet>")
            self._hoja.close()
            self._hoja = None

    def escribir_bloque(self, listas):
        n = len(listas[0]) if listas else 0
        i = 0
        while i < n:
            if self._hoja is None or self._en_hoja >= self.por_hoja:
                self._cerrar_hoja()
                self._abrir_hoja()
            k = min(n - i, self.por_hoja - self._en_hoja)
            self._escribir_filas(listas, i, i + k)
            self._en_hoja += k
            i += k

    def _escribir_filas(self, listas, ini, fin):
        cols = []
        for j, (c, vals) in enumerate(zip(self.cols, listas)):
            modo, l = self._modo[j], self.letras[j]
            seg = vals[ini:fin]
            f = c.familia
            if modo is True:
                cols.append([(l, v) for v in seg] if f == "texto" else [(l, dt.valor_texto(c, v)) for v in seg])
            elif modo == "b":
                cols.append([(l, "1" if v else "0") for v in seg])
            elif f == "decimal":
                cols.append([(l, dt.texto_decimal(v, c.escala)) for v in seg])
            elif f in ("double", "float"):
                cols.append([(l, repr(v)) for v in seg])
            else:
                cols.append([(l, str(v)) for v in seg])
        out = []
        r = self._en_hoja + 2   # fila 1 = cabecera
        for fila in zip(*cols):
            celdas = []
            for j, (l, v) in enumerate(fila):
                modo = self._modo[j]
                ref = "%s%d" % (l, r)
                if modo is True:
                    celdas.append(self._celda_texto(ref, v))
                elif modo == "b":
                    celdas.append('<c r="%s" t="b"><v>%s</v></c>' % (ref, v))
                else:
                    celdas.append('<c r="%s"><v>%s</v></c>' % (ref, v))
            out.append('<row r="%d">%s</row>' % (r, "".join(celdas)))
            r += 1
        self._hoja.write("".join(out).encode("utf-8"))

    def cerrar(self):
        if self._hoja is None and self.hojas == 0:
            self._abrir_hoja()
        self._cerrar_hoja()
        n = self.hojas
        z = self._zf
        ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
              '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
              '<Default Extension="xml" ContentType="application/xml"/>'
              '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
              '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
              + "".join('<Override PartName="/xl/worksheets/sheet%d.xml" '
                        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % i
                        for i in range(1, n + 1)) + '</Types>')
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="%s/officeDocument" Target="xl/workbook.xml"/></Relationships>' % _NS_REL)
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="%s" xmlns:r="%s"><sheets>%s</sheets></workbook>'
                   % (_NS, _NS_REL, "".join('<sheet name="Datos_%d" sheetId="%d" r:id="rId%d"/>' % (i, i, i)
                                            for i in range(1, n + 1))))
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s'
                   '<Relationship Id="rId%d" Type="%s/styles" Target="styles.xml"/></Relationships>'
                   % ("".join('<Relationship Id="rId%d" Type="%s/worksheet" Target="worksheets/sheet%d.xml"/>'
                              % (i, _NS_REL, i) for i in range(1, n + 1)), n + 1, _NS_REL))
        z.writestr("xl/styles.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="%s">'
                   '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                   '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                   '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
                   '</styleSheet>' % _NS)
        z.close()

    def abortar(self):
        try:
            self._cerrar_hoja()
        finally:
            self._zf.close()


# ---------------------------------------------------------------------------
# Parquet
# ---------------------------------------------------------------------------
def columnas_parquet(cols):
    out = []
    for c in cols:
        d = {"nombre": c.nombre, "declarado": c.tipo_texto}
        f = c.familia
        if f == "texto":
            d.update(tipo="string", longitud=c.longitud)
        elif f == "entero":
            d.update(tipo="int64" if c.es_64 else "int32", longitud=c.longitud)
        elif f == "decimal":
            d.update(tipo="decimal", precision=c.precision, escala=c.escala)
        elif f in ("double", "float"):
            d.update(tipo=f)
        elif f == "fecha":
            d.update(tipo="date", formato=c.formato)
        elif f == "timestamp":
            d.update(tipo="timestamp", formato=c.formato)
        else:
            d.update(tipo="boolean")
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# Layouts
# ---------------------------------------------------------------------------
def _tipo_dml(col, ancho, opc):
    f = col.familia
    cero = opc.get("relleno_num") != "espacio"
    if f == "entero" and cero and not col.con_signo:
        return DML_DECIMAL_ENTERO.format(p=ancho)
    if (f == "decimal" and cero and not col.con_signo and
            (col.escala == 0 or opc.get("punto_decimal") != "explicito")):
        if col.escala == 0:
            return DML_DECIMAL_ENTERO.format(p=ancho)
        return DML_DECIMAL_CON_ESCALA.format(p=col.precision, s=col.escala)
    return "string(%d)" % ancho


def _comentario_convencion(opc, prefijo):
    return [
        prefijo + "Ancho fijo ASCII, sin cabecera ni delimitadores. Terminador: %s." % opc.get("terminador", "lf"),
        prefijo + "Texto/fecha: izquierda con espacios. Numericos: derecha, relleno %s." % (
            "espacio" if opc.get("relleno_num") == "espacio" else "cero"),
        prefijo + "Decimales: punto %s. Con signo: +/- al principio." % opc.get("punto_decimal", "implicito"),
    ]


def generar_dml(cols, opc):
    """Layout Ab Initio (.dml) del archivo de ancho fijo."""
    lay, total = layout_fijo(cols, opc)
    lineas = ["/* Layout generado por el portal BNX (datos sinteticos con tipos).",
              " * Largo de registro: %d bytes (sin terminador)." % total]
    lineas += [" * " + t for t in _comentario_convencion(opc, "")]
    lineas += [" * Verifique la sintaxis decimal(p,s) segun su version de Ab Initio. */", "record"]
    for c, w, _ in lay:
        lineas.append("  %s %s;" % (_tipo_dml(c, w, opc), c.nombre))
    term = opc.get("terminador", "lf")
    if term == "lf":
        lineas.append('  string("\\n") fin_registro;')
    elif term == "crlf":
        lineas.append('  string("\\r\\n") fin_registro;')
    lineas.append("end;")
    return "\n".join(lineas) + "\n"


def _nombres_cobol(cols):
    usados, out = set(), []
    for c in cols:
        n = re.sub(r"[^A-Z0-9-]", "-", c.nombre.upper().replace("_", "-")).strip("-")[:30] or "CAMPO"
        base, k = n, 1
        while n in usados:
            k += 1
            suf = "-%d" % k
            n = base[:30 - len(suf)] + suf
        usados.add(n)
        out.append(n)
    return out


def _pic(col, ancho, opc):
    f = col.familia
    cero = opc.get("relleno_num") != "espacio"
    sep = " SIGN IS LEADING SEPARATE CHARACTER"
    if f == "entero":
        n = col.longitud
        if col.con_signo:
            return ("PIC S9(%d)%s" % (n, sep)) if cero else "PIC X(%d)" % ancho
        if cero:
            return "PIC 9(%d)" % n
        return "PIC 9" if n == 1 else "PIC Z(%d)9" % (n - 1)
    if f == "decimal":
        p, s = col.precision, col.escala
        ent = p - s
        explicito = opc.get("punto_decimal") == "explicito" and s > 0
        if not cero or (col.con_signo and explicito):
            return "PIC X(%d)" % ancho
        if explicito:
            return "PIC %s.9(%d)" % ("9(%d)" % ent if ent else "", s)
        cuerpo = ("9(%d)" % ent if ent else "") + ("V9(%d)" % s if s else "")
        return "PIC %s%s%s" % ("S" if col.con_signo else "", cuerpo, sep if col.con_signo else "")
    return "PIC X(%d)" % ancho


def generar_copybook(cols, opc):
    """Copybook COBOL (.cpy) del archivo de ancho fijo."""
    lay, total = layout_fijo(cols, opc)
    nombres = _nombres_cobol(cols)
    lineas = ["      * Layout generado por el portal BNX (datos sinteticos con tipos).",
              "      * Largo de registro: %d bytes (sin terminador)." % total]
    lineas += ["      * " + t for t in _comentario_convencion(opc, "")]
    lineas.append("       01  REGISTRO-DATOS.")
    for (c, w, _), n in zip(lay, nombres):
        lineas.append("           05  %-30s %s." % (n, _pic(c, w, opc)))
    return "\n".join(lineas) + "\n"


def generar_schema_json(cols, opc, filas=None):
    lay, total = layout_fijo(cols, opc)
    campos = []
    for c, w, ini in lay:
        d = {"nombre": c.nombre, "tipo": c.tipo_texto, "familia": c.familia, "ancho_fijo": w,
             "inicio_fijo": ini}
        if c.familia == "texto":
            d["longitud"] = c.longitud
        if c.familia == "entero":
            d["digitos"] = c.longitud
        if c.familia == "decimal":
            d["precision"], d["escala"] = c.precision, c.escala
        if c.formato:
            d["formato"] = c.formato
        if c.con_signo:
            d["con_signo"] = True
        campos.append(d)
    doc = {"version": 1, "filas": filas, "columnas": campos, "largo_registro_fijo": total,
           "opciones": {k: opc[k] for k in ("semilla", "delimitador", "terminador", "relleno_num", "punto_decimal")
                        if k in opc}}
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# Salida: abre los formatos pedidos y reparte cada bloque
# ---------------------------------------------------------------------------
class Salida:
    """Salida(directorio, nombre, cols, formatos, opciones, filas=None). Uso:
        s = Salida(...); s.escribir_bloque(listas) por bloque; s.cerrar() -> nombres de archivo.
    Ante un error o cancelacion, `abortar()` borra todo lo escrito."""

    def __init__(self, directorio, nombre, cols, formatos, opciones, filas=None, filas_por_hoja=None):
        self.directorio, self.nombre, self.cols = directorio, nombre, cols
        self.formatos, self.opc, self.filas_total = list(formatos), dict(opciones), filas
        self.filas = 0
        self.archivos = []
        self._esc = {}
        os.makedirs(directorio, exist_ok=True)
        try:
            self._abrir(filas_por_hoja)
        except Exception:
            self.abortar()
            raise

    def _ruta(self, ext):
        nombre = self.nombre + ext
        self.archivos.append(nombre)
        return os.path.join(self.directorio, nombre)

    def _abrir(self, filas_por_hoja):
        opc, cols = self.opc, self.cols
        schema = generar_schema_json(cols, opc, self.filas_total)
        with open(self._ruta(".schema.json"), "w", encoding="utf-8") as f:
            f.write(schema)
        for fm in self.formatos:
            ruta = self._ruta(EXTENSIONES[fm])
            if fm == "csv":
                self._esc[fm] = _EscritorCsv(ruta, cols, opc)
            elif fm == "xlsx":
                self._esc[fm] = _EscritorXlsx(ruta, cols, opc, filas_por_hoja)
            elif fm == "parquet":
                self._esc[fm] = ParquetStream(ruta, columnas_parquet(cols), {"bnx.schema": schema})
            else:
                self._esc[fm] = _EscritorFijo(ruta, cols, opc)
                with open(self._ruta(".dml"), "w", encoding="utf-8") as f:
                    f.write(generar_dml(cols, opc))
                with open(self._ruta(".cpy"), "w", encoding="utf-8") as f:
                    f.write(generar_copybook(cols, opc))

    def escribir_bloque(self, listas):
        for e in self._esc.values():
            e.escribir_bloque(listas)
        self.filas += len(listas[0])

    def bytes_escritos(self):
        total = 0
        for n in self.archivos:
            try:
                total += os.path.getsize(os.path.join(self.directorio, n))
            except OSError:
                pass
        return total

    def cerrar(self):
        for e in self._esc.values():
            e.cerrar()
        self._esc = {}
        return list(self.archivos)

    def abortar(self):
        for e in self._esc.values():
            try:
                if hasattr(e, "abortar"):
                    e.abortar()
                else:
                    e.cerrar()
            except Exception:
                pass
        self._esc = {}
        for n in self.archivos:
            try:
                os.remove(os.path.join(self.directorio, n))
            except OSError:
                pass
        self.archivos = []

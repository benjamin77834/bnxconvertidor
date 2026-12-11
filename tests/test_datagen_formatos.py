"""src/datagen_formatos.py: CSV, xlsx (hojas), ancho fijo, layouts .dml/.cpy/.schema.json y Salida."""
import ast
import csv
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET

import pytest

from src import datagen_formatos as fm
from src import datagen_tipos as dt
from src.parquet_lector import ParquetPuro

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _cols(*tipos):
    return [dt.parsear_tipo(t[0] if isinstance(t, tuple) else t, "c%d" % i,
                            **(t[1] if isinstance(t, tuple) else {})) for i, t in enumerate(tipos)]


def _opc(**kw):
    o = {"semilla": 1, "delimitador": ",", "terminador": "lf", "relleno_num": "cero", "punto_decimal": "implicito"}
    o.update(kw)
    return o


def _bloque(cols, n, ini=0):
    import random
    return dt.generar_bloque(cols, random.Random(3), ini, n)


def _salida(tmp_path, cols, formatos, n, opc=None, **kw):
    s = fm.Salida(str(tmp_path), "t", cols, formatos, opc or _opc(), n, **kw)
    listas = _bloque(cols, n)
    s.escribir_bloque(listas)
    s.cerrar()
    return listas, s


def test_csv_respeta_longitudes(tmp_path):
    cols = _cols("varchar(8)", "char(3)", "int(4)", "decimal(9,2)", "date", "boolean")
    listas, s = _salida(tmp_path, cols, ["csv"], 500)
    filas = list(csv.reader(open(str(tmp_path / "t.csv"), encoding="utf-8")))
    assert filas[0] == ["c0", "c1", "c2", "c3", "c4", "c5"] and len(filas) == 501
    for r in filas[1:]:
        assert 1 <= len(r[0]) <= 8 and len(r[1]) == 3 and 0 <= int(r[2]) <= 9999
        assert re.match(r"^\d+\.\d{2}$", r[3]) and re.match(r"^\d{4}-\d\d-\d\d$", r[4]) and r[5] in ("true", "false")


def test_csv_delimitador_punto_y_coma(tmp_path):
    cols = _cols("int(3)", "int(3)")
    _salida(tmp_path, cols, ["csv"], 3, _opc(delimitador=";"))
    assert open(str(tmp_path / "t.csv")).read().splitlines()[0] == "c0;c1"


def _leer_xlsx(path):
    z = zipfile.ZipFile(path)
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    hojas = [h.get("name") for h in wb.iter(NS + "sheet")]
    datos = []
    for i in range(1, len(hojas) + 1):
        filas = []
        for r in ET.fromstring(z.read("xl/worksheets/sheet%d.xml" % i)).iter(NS + "row"):
            fila = []
            for c in r.iter(NS + "c"):
                t = c.get("t")
                if t == "inlineStr":
                    fila.append(("s", "".join(x.text or "" for x in c.iter(NS + "t"))))
                else:
                    fila.append((t or "n", c.find(NS + "v").text))
            filas.append(fila)
        datos.append(filas)
    return hojas, datos


def test_xlsx_parte_en_hojas(tmp_path):
    cols = _cols("varchar(6)", "int(5)")
    s = fm.Salida(str(tmp_path), "t", cols, ["xlsx"], _opc(), 2500, filas_por_hoja=1000)
    s.escribir_bloque(_bloque(cols, 1700))
    s.escribir_bloque(_bloque(cols, 800, 1700))
    s.cerrar()
    hojas, datos = _leer_xlsx(str(tmp_path / "t.xlsx"))
    assert hojas == ["Datos_1", "Datos_2", "Datos_3"]
    assert [len(h) for h in datos] == [1001, 1001, 501]
    assert all(h[0] == [("s", "c0"), ("s", "c1")] for h in datos)


def test_xlsx_celdas_texto_y_numericas(tmp_path):
    cols = _cols("char(3)", "int(5)", "decimal(10,2)", "decimal(20,2)", "date", "boolean", "double", "int(17)")
    listas, _ = _salida(tmp_path, cols, ["xlsx"], 5)
    _, datos = _leer_xlsx(str(tmp_path / "t.xlsx"))
    fila = datos[0][1]
    assert [t for t, _ in fila] == ["s", "n", "n", "s", "s", "b", "n", "s"]
    assert fila[0][1] == listas[0][0] and fila[2][1] == dt.texto_decimal(listas[2][0], 2)
    assert fila[3][1] == dt.texto_decimal(listas[3][0], 2) and fila[5][1] in ("0", "1")


def test_xlsx_sin_filas_tiene_una_hoja(tmp_path):
    cols = _cols("int(3)")
    fm._EscritorXlsx(str(tmp_path / "v.xlsx"), cols, _opc()).cerrar()
    hojas, datos = _leer_xlsx(str(tmp_path / "v.xlsx"))
    assert hojas == ["Datos_1"] and len(datos[0]) == 1


def test_xlsx_limite_por_hoja_es_el_de_excel():
    assert fm.FILAS_POR_HOJA == 1048575 == dt.FILAS_EXCEL_POR_HOJA


# --- ancho fijo -------------------------------------------------------------
def _fijo(tmp_path, cols, listas, **opc):
    o = _opc(**opc)
    s = fm.Salida(str(tmp_path), "t", cols, ["ancho_fijo"], o, len(listas[0]))
    s.escribir_bloque(listas)
    s.cerrar()
    return open(str(tmp_path / "t.dat"), "rb").read().decode("ascii"), o


def test_ancho_fijo_longitud_exacta_y_alineacion(tmp_path):
    cols = _cols("varchar(6)", "int(5)", "decimal(7,2)", "char(2)", "date", "timestamp", "boolean")
    listas = [["ab", "xyzxyz"], [42, 99999], [12345, 5], ["Zz", "Qq"], [10957, 10958], [946684800, 946684861], [True, False]]
    txt, o = _fijo(tmp_path, cols, listas)
    ancho = 6 + 5 + 7 + 2 + 10 + 19 + 1
    lineas = txt.split("\n")
    assert lineas[-1] == "" and all(len(l) == ancho for l in lineas[:-1]) and len(lineas) == 3
    assert lineas[0] == "ab    " + "00042" + "0012345" + "Zz" + "2000-01-01" + "2000-01-01 00:00:00" + "1"
    assert lineas[1] == "xyzxyz" + "99999" + "0000005" + "Qq" + "2000-01-02" + "2000-01-01 00:01:01" + "0"
    assert len(txt) == 2 * (ancho + 1)


def test_ancho_fijo_relleno_espacio_y_enteros_con_signo(tmp_path):
    cols = _cols("int(5)", ("int(4)", {"con_signo": True}))
    listas = [[42, 0], [-123, 123]]
    txt, _ = _fijo(tmp_path, cols, listas, relleno_num="espacio")
    assert txt.split("\n")[:2] == ["   42" + "-123".rjust(5), "    0" + "+123".rjust(5)]
    txt, _ = _fijo(tmp_path, cols, listas, relleno_num="cero")
    assert txt.split("\n")[:2] == ["00042" + "-0123", "00000" + "+0123"]


def test_ancho_fijo_decimales(tmp_path):
    c = _cols("decimal(7,2)", ("decimal(5,2)", {"con_signo": True}), "decimal(3,3)", "decimal(4,0)")
    listas = [[12345], [-250], [7], [12]]
    txt, _ = _fijo(tmp_path, c, listas)
    assert txt.split("\n")[0] == "0012345" + "-00250" + "007" + "0012"
    txt, _ = _fijo(tmp_path, c, listas, punto_decimal="explicito")
    assert txt.split("\n")[0] == "00123.45" + "-002.50" + ".007" + "0012"
    txt, _ = _fijo(tmp_path, c, listas, punto_decimal="explicito", relleno_num="espacio")
    assert txt.split("\n")[0] == "  123.45" + "  -2.50" + ".007" + "  12"
    assert fm.ancho_campo(c[2], {"punto_decimal": "explicito"}) == 4


def test_ancho_fijo_terminadores_y_ascii(tmp_path):
    cols = _cols("varchar(8)", "double")
    listas = [["Peña ñ", "Ab"], [1.5, 1000000.25]]
    for term, fin in (("lf", "\n"), ("crlf", "\r\n"), ("ninguno", "")):
        txt, _ = _fijo(tmp_path, cols, listas, terminador=term)
        assert len(txt) == 2 * (8 + 18 + len(fin))
        assert txt.startswith("Pena n  " + "1.500000".rjust(18, "0"))
        assert txt.endswith("Ab      " + "1000000.250000".rjust(18, "0") + fin)
        assert (fin == "") or txt.count(fin) == 2


def test_ancho_fijo_aleatorio_todos_los_tipos(tmp_path):
    cols = _cols("varchar(23)", "char(4)", "int(9)", "bigint", "decimal(23,2)", "double", "float", "date",
                 "timestamp", "boolean", ("int(6)", {"con_signo": True}), ("decimal(8,3)", {"con_signo": True}))
    listas = _bloque(cols, 300)
    for opc in ({}, {"relleno_num": "espacio", "punto_decimal": "explicito", "terminador": "crlf"}):
        txt, o = _fijo(tmp_path, cols, listas, **opc)
        _, total = fm.layout_fijo(cols, o)
        term = {"lf": "\n", "crlf": "\r\n"}[o["terminador"]]
        assert len(txt) == 300 * (total + len(term))
        assert all(len(l.rstrip("\r")) == total for l in txt.split("\n")[:-1])


# --- layouts -----------------------------------------------------------------
def _ancho_dml(txt):
    anchos = []
    for l in txt.splitlines():
        m = re.match(r"^\s+(string|decimal)\((\d+)(?:,(\d+))?\)\s+(\w+);$", l)
        if m:
            anchos.append(int(m.group(2)))
    return anchos


def _ancho_pic(pic):
    signo = 1 if "SIGN IS" in pic else 0
    pic = re.sub(r"\s+SIGN IS.*$", "", pic)
    total = 0
    for m in re.finditer(r"([XZ9\.])(?:\((\d+)\))?|V", pic.replace("PIC", "").strip().lstrip("S")):
        if m.group(0) == "V":
            continue
        total += int(m.group(2) or 1)
    return total + signo


def test_dml_y_cpy_suman_el_largo_del_registro(tmp_path):
    cols = _cols("varchar(23)", "char(4)", "int(9)", "bigint", "decimal(23,2)", "double", "float", "date",
                 "timestamp", "boolean", ("int(6)", {"con_signo": True}), ("decimal(8,3)", {"con_signo": True}),
                 "decimal(10,0)", "decimal(4,4)")
    for opc in (_opc(), _opc(relleno_num="espacio", punto_decimal="explicito", terminador="crlf"),
                _opc(punto_decimal="explicito"), _opc(relleno_num="espacio")):
        listas = _bloque(cols, 20)
        d = tmp_path / ("x%d" % len(os.listdir(str(tmp_path))))
        s = fm.Salida(str(d), "t", cols, ["ancho_fijo"], opc, 20)
        s.escribir_bloque(listas)
        s.cerrar()
        total = fm.layout_fijo(cols, opc)[1]
        reg = open(str(d / "t.dat"), "rb").read().decode("ascii")
        term = {"lf": 1, "crlf": 2, "ninguno": 0}[opc["terminador"]]
        assert len(reg) == 20 * (total + term)
        dml = open(str(d / "t.dml"), encoding="utf-8").read()
        assert sum(_ancho_dml(dml)) == total and len(_ancho_dml(dml)) == len(cols)
        assert ('fin_registro' in dml) == (term > 0)
        cpy = open(str(d / "t.cpy"), encoding="utf-8").read()
        pics = [l.split(" PIC ", 1)[1].rstrip(".") for l in cpy.splitlines() if " PIC " in l]
        assert len(pics) == len(cols) and sum(_ancho_pic("PIC " + p) for p in pics) == total, (opc, pics)


def test_dml_cpy_contenido(tmp_path):
    cols = [dt.parsear_tipo("decimal(23,2)", "monto"), dt.parsear_tipo("varchar(23)", "cliente_nombre"),
            dt.parsear_tipo("int(6)", "n", con_signo=True)]
    dml = fm.generar_dml(cols, _opc())
    assert fm.DML_DECIMAL_CON_ESCALA.format(p=23, s=2) + " monto;" in dml and "string(23) cliente_nombre;" in dml
    cpy = fm.generar_copybook(cols, _opc())
    assert "PIC 9(21)V9(2)." in cpy and "PIC X(23)." in cpy and "PIC S9(6) SIGN IS LEADING SEPARATE CHARACTER." in cpy
    assert "CLIENTE-NOMBRE" in cpy


def test_schema_json(tmp_path):
    cols = _cols("varchar(23)", "decimal(23,2)", ("date", {"formato": "DD/MM/YYYY"}))
    j = json.loads(fm.generar_schema_json(cols, _opc(), 10))
    assert j["filas"] == 10 and j["largo_registro_fijo"] == 23 + 23 + 10
    assert [c["tipo"] for c in j["columnas"]] == ["varchar(23)", "decimal(23,2)", "date"]
    assert j["columnas"][2]["formato"] == "DD/MM/YYYY" and j["columnas"][1]["inicio_fijo"] == 23


# --- Salida ------------------------------------------------------------------
def test_salida_todos_los_formatos_y_parquet(tmp_path):
    cols = _cols("varchar(23)", "decimal(23,2)", "int(9)", "date", "timestamp", "boolean")
    s = fm.Salida(str(tmp_path), "demo", cols, ["csv", "xlsx", "parquet", "ancho_fijo"], _opc(), 300)
    for b in range(3):
        s.escribir_bloque(_bloque(cols, 100, b * 100))
    assert s.bytes_escritos() > 0
    nombres = s.cerrar()
    assert set(nombres) == {"demo.schema.json", "demo.csv", "demo.xlsx", "demo.parquet", "demo.dat", "demo.dml", "demo.cpy"}
    pp = ParquetPuro(str(tmp_path / "demo.parquet"))
    assert pp.num_filas == 300 and len(pp.row_groups) == 3
    assert [c.tipo for c in pp.columnas][:2] == ["string", "decimal(23,2)"]
    fila = pp.leer_filas(150, 1)[0]
    assert re.match(r"^\d+\.\d\d$", fila[1])
    assert len(open(str(tmp_path / "demo.csv")).read().splitlines()) == 301


def test_salida_abortar_borra_todo(tmp_path):
    cols = _cols("varchar(5)")
    s = fm.Salida(str(tmp_path / "j"), "t", cols, ["csv", "xlsx", "parquet", "ancho_fijo"], _opc(), 10)
    s.escribir_bloque(_bloque(cols, 10))
    s.abortar()
    assert os.listdir(str(tmp_path / "j")) == []


def test_modulos_parsean_en_python38():
    for n in ("datagen_tipos", "parquet_stream", "datagen_formatos"):
        src = open(os.path.join(ROOT, "src", n + ".py"), encoding="utf-8").read()
        ast.parse(src, feature_version=(3, 8))
    assert os.path.exists(os.path.join(ROOT, "src", "datagen_tipos.py"))

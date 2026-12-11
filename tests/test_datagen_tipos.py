"""src/datagen_tipos.py: tipos con longitud/precision, generacion por bloques y validaciones."""
import random
from datetime import datetime
from decimal import Decimal, localcontext

import pytest

from src import datagen_tipos as dt

N = 20000


def _gen(tipo, n=N, **kw):
    col = dt.parsear_tipo(tipo, "c", **kw)
    return col, dt.generar_bloque([col], random.Random(7), 0, n)[0]


@pytest.mark.parametrize("tipo,base", [("varchar(23)", "varchar"), ("string(7)", "string"), ("varchar", "varchar")])
def test_varchar_no_excede_longitud(tipo, base):
    col, vals = _gen(tipo)
    assert col.base == base
    assert all(1 <= len(v) <= col.longitud for v in vals)
    assert all(v == v.strip() for v in vals)


def test_char_longitud_exacta():
    col, vals = _gen("char(5)")
    assert {len(v) for v in vals} == {5}
    assert dt.parsear_tipo("char", "c").longitud == 1


@pytest.mark.parametrize("tipo,digitos", [("int(3)", 3), ("integer(9)", 9), ("int(12)", 12), ("bigint", 18), ("bigint(5)", 5)])
def test_enteros_dentro_de_digitos(tipo, digitos):
    col, vals = _gen(tipo)
    assert col.longitud == digitos
    assert all(0 <= v <= 10 ** digitos - 1 for v in vals)


def test_enteros_con_signo():
    col, vals = _gen("int(4)", con_signo=True)
    assert min(vals) < 0 < max(vals)
    assert all(abs(v) <= 9999 for v in vals)
    assert col.es_64 is False and dt.parsear_tipo("int(12)", "c").es_64


@pytest.mark.parametrize("tipo,p,s", [("decimal(23,2)", 23, 2), ("numeric(5,5)", 5, 5), ("decimal(10)", 10, 0),
                                       ("decimal", 18, 2), ("decimal(38,10)", 38, 10)])
def test_decimal_escala_exacta(tipo, p, s):
    col, vals = _gen(tipo, n=5000)
    assert (col.precision, col.escala) == (p, s)
    for u in vals:
        assert 0 <= u < 10 ** p
        txt = dt.valor_texto(col, u)
        assert (len(txt.split(".")[1]) if s else 0) == s
        with localcontext() as ctx:
            ctx.prec = 60
            assert Decimal(txt) == Decimal(u).scaleb(-s)
        assert len(txt.replace(".", "").lstrip("0")) <= p


def test_decimal_con_signo():
    col, vals = _gen("decimal(6,2)", con_signo=True)
    assert min(vals) < 0 < max(vals) and all(abs(v) < 10 ** 6 for v in vals)
    assert dt.texto_decimal(-5, 2) == "-0.05"


def test_double_y_float():
    _, d = _gen("double")
    _, f = _gen("float")
    assert all(0 <= v <= 1e6 for v in d) and all(0 <= v <= 1e4 for v in f)
    assert all(v == round(v, 6) for v in d[:100]) and all(v == round(v, 4) for v in f[:100])


@pytest.mark.parametrize("fmt", ["YYYY-MM-DD", "DD/MM/YYYY", "YYYY.MM.DD", "DD-MM-YYYY"])
def test_date_se_lee_con_su_formato(fmt):
    col, vals = _gen("date", n=3000, formato=fmt)
    sp = dt.formato_strptime(fmt)
    for v in vals:
        d = datetime.strptime(dt.formatear_fecha(col, v), sp)
        assert (d - datetime(1970, 1, 1)).days == v


def test_date_rango():
    col, vals = _gen("date")
    assert min(vals) >= dt.DIA_MIN and max(vals) <= dt.DIA_MAX
    assert dt.formatear_fecha(col, dt.DIA_MIN) == "2000-01-01"


@pytest.mark.parametrize("fmt", ["YYYY-MM-DD HH:MI:SS", "DD/MM/YYYY HH:MM:SS", "YYYY-MM-DDTHH:MI:SS"])
def test_timestamp_se_lee_con_su_formato(fmt):
    col, vals = _gen("timestamp", n=3000, formato=fmt)
    sp = dt.formato_strptime(fmt)
    for v in vals:
        d = datetime.strptime(dt.formatear_ts(col, v), sp)
        assert int((d - datetime(1970, 1, 1)).total_seconds()) == v
    assert dt.SEG_MIN <= min(vals) and max(vals) <= dt.SEG_MAX


def test_boolean():
    col, vals = _gen("boolean")
    assert set(vals) == {True, False}
    assert dt.valor_texto(col, True) == "true"


def test_formato_mm_tras_hh_son_minutos():
    assert dt._tokens_formato("HH:MM:SS") == ["HH", ":", "MI", ":", "SS"]
    assert dt._tokens_formato("MM/DD") == ["MM", "/", "DD"]


def test_pii_y_join_key_coinciden_entre_tablas():
    a = dt.parsear_tipo("varchar(20)", "cliente_id", restricciones={"join_key": True})
    b = dt.parsear_tipo("varchar(20)", "cliente_id", restricciones={"join_key": True})
    va = dt.generar_bloque([a], random.Random(1), 0, 100)[0]
    vb = dt.generar_bloque([b], random.Random(99), 0, 100)[0]
    assert va == vb and len(set(va)) == 8
    # se trunca a la longitud declarada y sigue siendo consistente
    c = dt.parsear_tipo("varchar(4)", "cliente_id", restricciones={"join_key": True})
    vc = dt.generar_bloque([c], random.Random(5), 0, 100)[0]
    assert all(len(v) <= 4 for v in vc) and vc == [x[:4] for x in va]
    # join_key numerico: mismo valor entero en ambas tablas
    n1 = dt.parsear_tipo("int(5)", "cliente_id", restricciones={"join_key": True})
    n2 = dt.parsear_tipo("decimal(8,2)", "cliente_id", restricciones={"join_key": True})
    assert dt.generar_bloque([n1], random.Random(1), 0, 16)[0] == dt.generar_bloque([n1], random.Random(2), 0, 16)[0]
    assert all(v % 100 == 0 for v in dt.generar_bloque([n2], random.Random(1), 0, 16)[0])


def test_pii_solo_en_texto():
    p_txt = dt.parsear_tipo("varchar(30)", "correo", restricciones={"pii": "email"})
    p_int = dt.parsear_tipo("int(9)", "correo", restricciones={"pii": "email"})
    t = dt.generar_bloque([p_txt], random.Random(1), 0, 50)[0]
    assert all("@" in v or len(v) == 30 for v in t) and all(len(v) <= 30 for v in t)
    assert all(isinstance(v, int) and 0 <= v <= 999999999 for v in dt.generar_bloque([p_int], random.Random(1), 0, 50)[0])


def test_restriccion_numerica_se_respeta_y_se_acota():
    c = dt.parsear_tipo("int(9)", "monto", restricciones={"num_satisfy": 1000, "num_exact": True})
    assert set(dt.generar_bloque([c], random.Random(1), 0, 20)[0]) == {1000}
    c2 = dt.parsear_tipo("int(2)", "monto", restricciones={"num_satisfy": 1000})
    assert all(0 <= v <= 99 for v in dt.generar_bloque([c2], random.Random(1), 0, 50)[0])
    c3 = dt.parsear_tipo("varchar(10)", "flag", restricciones={"str_value": "Y", "str_value_src": True})
    assert set(dt.generar_bloque([c3], random.Random(1), 0, 10)[0]) == {"Y"}


def test_restricciones_no_permitidas_se_ignoran():
    c = dt.parsear_tipo("varchar(9)", "x", restricciones={"evil": 1, "join_key": True})
    assert c.restricciones == {"join_key": True}


def test_determinista_por_semilla_e_independiente_de_formatos():
    cols = [dt.parsear_tipo(t, "c%d" % i) for i, t in enumerate(["varchar(9)", "decimal(9,2)", "date", "boolean"])]
    a = list(dt.iterar_bloques(cols, 250, 5, bloque_filas=100))
    b = list(dt.iterar_bloques(cols, 250, 5, bloque_filas=100))
    c = list(dt.iterar_bloques(cols, 250, 6, bloque_filas=100))
    assert a == b and a != c
    assert [len(x[2][0]) for x in a] == [100, 100, 50]


def test_tipo_texto_normalizado():
    assert dt.parsear_tipo("VARCHAR( 23 )", "c").tipo_texto == "varchar(23)"
    assert dt.parsear_tipo("numeric(23, 2)", "c").tipo_texto == "decimal(23,2)"
    assert dt.parsear_tipo("integer", "c").tipo_texto == "int(9)"


# --- validaciones -----------------------------------------------------------
@pytest.mark.parametrize("tipo,frag", [
    ("varchar(0)", "entre 1 y 4000"), ("varchar(4001)", "entre 1 y 4000"), ("decimal(5,6)", "escala"),
    ("decimal(39,2)", "precision"), ("int(19)", "digitos"), ("int(0)", "digitos"), ("blob", "Tipo desconocido"),
    ("varchar(5,2)", "solo lleva un numero"), ("double(5)", "no lleva parametros"), ("", "Tipo desconocido"),
])
def test_tipos_invalidos(tipo, frag):
    with pytest.raises(dt.ErrorDatagen) as e:
        dt.parsear_tipo(tipo, "c")
    assert frag in str(e.value)


@pytest.mark.parametrize("fmt", ["YYYY/MM/DD HH", "AAAA-MM-DD", "YYYY-YYYY", "x" * 40, "DD%MM"])
def test_formatos_invalidos(fmt):
    with pytest.raises(dt.ErrorDatagen):
        dt.parsear_tipo("date", "c", formato=fmt)


def _cols(n=1):
    return [{"name": "c%d" % i, "type": "varchar(5)"} for i in range(n)]


def test_validar_ok():
    r = dt.validar_solicitud([{"name": "a", "type": "decimal(23,2)"}, {"name": "b", "type": "date", "formato": "DD/MM/YYYY"}],
                             "1000", ["csv", "csv", "parquet"], {"semilla": 3, "delimitador": ";"})
    assert r["filas"] == 1000 and r["formatos"] == ["csv", "parquet"]
    assert r["opciones"]["semilla"] == 3 and r["opciones"]["terminador"] == "lf"
    assert r["cols"][1].formato == "DD/MM/YYYY"


@pytest.mark.parametrize("filas", [0, -1, "x", None, True])
def test_filas_invalidas(filas):
    with pytest.raises(dt.ErrorDatagen):
        dt.validar_solicitud(_cols(), filas, ["csv"])


def test_validar_errores_en_espanol():
    casos = [
        (_cols(), 10, [], None, "al menos un formato"),
        (_cols(), 10, ["pdf"], None, "desconocido"),
        ([], 10, ["csv"], None, "al menos una columna"),
        ([{"name": "a", "type": "int"}, {"name": "A", "type": "int"}], 10, ["csv"], None, "duplicado"),
        ([{"name": "1a", "type": "int"}], 10, ["csv"], None, "invalido"),
        ([{"name": "a b", "type": "int"}], 10, ["csv"], None, "invalido"),
        (_cols(501), 10, ["csv"], None, "Maximo 500"),
        (_cols(), 10, ["csv"], {"terminador": "x"}, "terminador"),
        (_cols(), 10, ["csv"], {"delimitador": "|"}, "delimitador"),
        (_cols(), 10, ["csv"], {"nombre": "../x"}, "Nombre de archivo"),
    ]
    for cols, filas, fmts, opc, frag in casos:
        with pytest.raises(dt.ErrorDatagen) as e:
            dt.validar_solicitud(cols, filas, fmts, opc)
        assert frag in str(e.value), (frag, str(e.value))


def test_limites_por_entorno(monkeypatch):
    monkeypatch.setenv("BNX_DATAGEN_MAX_FILAS", "1000")
    assert dt.limites()["max_filas"] == 1000
    with pytest.raises(dt.ErrorDatagen) as e:
        dt.validar_solicitud(_cols(), 1001, ["csv"])
    assert "1.000" in str(e.value)
    monkeypatch.setenv("BNX_DATAGEN_MAX_FILAS", "abc")
    assert dt.limites()["max_filas"] == 20000000
    monkeypatch.setenv("BNX_DATAGEN_MAX_FILAS_XLSX", "100")
    with pytest.raises(dt.ErrorDatagen) as e:
        dt.validar_solicitud(_cols(), 101, ["xlsx"])
    assert "Excel admite 1.048.576 filas por hoja" in str(e.value)
    dt.validar_solicitud(_cols(), 101, ["csv", "parquet"])
    monkeypatch.setenv("BNX_DATAGEN_MAX_MB", "1")
    with pytest.raises(dt.ErrorDatagen) as e:
        dt.validar_solicitud([{"name": "a", "type": "varchar(4000)"}], 1000000, ["csv"])
    assert "tamano estimado" in str(e.value)

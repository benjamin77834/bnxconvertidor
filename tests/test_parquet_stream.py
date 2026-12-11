"""src/parquet_stream.py: escritor Parquet por bloques con tipos logicos y metadatos."""
import json
import os
from datetime import date, datetime, timedelta

import pytest

from src.parquet_lector import ParquetPuro
from src.parquet_stream import ParquetStream, metadata_spark

CLAVE = "org.apache.spark.sql.parquet.row.metadata"
COLS = [
    {"nombre": "id", "tipo": "int32", "declarado": "int(9)"},
    {"nombre": "big", "tipo": "int64", "declarado": "bigint(18)"},
    {"nombre": "txt", "tipo": "string", "declarado": "varchar(23)", "longitud": 23},
    {"nombre": "cod", "tipo": "string", "declarado": "char(4)", "longitud": 4},
    {"nombre": "d23", "tipo": "decimal", "precision": 23, "escala": 2, "declarado": "decimal(23,2)"},
    {"nombre": "d9", "tipo": "decimal", "precision": 9, "escala": 3},
    {"nombre": "d15", "tipo": "decimal", "precision": 15, "escala": 0},
    {"nombre": "x", "tipo": "double"},
    {"nombre": "f", "tipo": "float"},
    {"nombre": "fecha", "tipo": "date", "formato": "DD/MM/YYYY"},
    {"nombre": "ts", "tipo": "timestamp", "formato": "YYYY-MM-DD HH:MI:SS"},
    {"nombre": "ok", "tipo": "boolean"},
]


def _bloque(k, n=40):
    base = k * n
    return [
        [base + i - 5 for i in range(n)],
        [(base + i) * 10 ** 12 for i in range(n)],
        ["v%d_é" % (base + i) for i in range(n)],
        ["%04d" % (base + i) for i in range(n)],
        [(base + i) * 100 + 7 - (10 ** 22 if i == 3 else 0) for i in range(n)],
        [(base + i) * 1000 + 1 for i in range(n)],
        [(base + i) * 99991 for i in range(n)],
        [(base + i) / 4.0 for i in range(n)],
        [float(i) + 0.5 for i in range(n)],
        [10957 + base + i for i in range(n)],
        [946684800 + (base + i) * 3661 for i in range(n)],
        [(base + i) % 3 == 0 for i in range(n)],
    ]


@pytest.fixture
def archivo(tmp_path):
    p = str(tmp_path / "t.parquet")
    w = ParquetStream(p, COLS, {"bnx.schema": json.dumps({"filas": 120})})
    for k in range(3):
        w.escribir_bloque(_bloque(k))
    w.cerrar()
    w.cerrar()  # idempotente
    return p


def test_ida_y_vuelta_con_parquet_puro(archivo):
    pp = ParquetPuro(archivo)
    assert pp.num_filas == 120 and len(pp.row_groups) == 3
    assert [c.tipo for c in pp.columnas] == ["int32", "int64", "string", "string", "decimal(23,2)",
                                              "decimal(9,3)", "decimal(15,0)", "double", "float",
                                              "date", "timestamp", "boolean"]
    filas = pp.leer_filas(0, 120)
    assert len(filas) == 120
    b = [x for k in range(3) for x in zip(*_bloque(k))]
    for i in (0, 3, 39, 40, 77, 119):
        r, e = filas[i], b[i]
        assert r[0] == e[0] and r[1] == e[1] and r[2] == e[2] and r[3] == e[3]
        assert r[4] == (("-" if e[4] < 0 else "") + "%d.%02d" % divmod(abs(e[4]), 100))
        assert r[5] == "%d.%03d" % divmod(e[5], 1000)
        assert r[6] == str(e[6])
        assert r[7] == e[7] and r[8] == e[8]
        assert r[9] == (date(1970, 1, 1) + timedelta(days=e[9])).isoformat()
        assert str(r[10]).startswith((datetime(1970, 1, 1) + timedelta(seconds=e[10])).strftime("%Y-%m-%d"))
        assert r[11] == e[11]


def test_pyarrow_esquema_y_metadatos(archivo):
    pq = pytest.importorskip("pyarrow.parquet")
    import pyarrow as pa
    t = pq.read_table(archivo)
    assert t.num_rows == 120
    s = {f.name: f.type for f in t.schema}
    assert s["d23"] == pa.decimal128(23, 2) and s["d9"] == pa.decimal128(9, 3) and s["d15"] == pa.decimal128(15, 0)
    assert s["fecha"] == pa.date32()
    assert pa.types.is_timestamp(s["ts"]) and s["ts"].unit == "us"
    assert s["id"] == pa.int32() and s["big"] == pa.int64() and s["x"] == pa.float64() and s["f"] == pa.float32()
    assert s["ok"] == pa.bool_()
    assert not any(f.nullable for f in t.schema)
    assert t.column("txt")[0].as_py() == "v0_é" and str(t.column("d23")[0].as_py()) == "0.07"
    assert str(t.column("d23")[3].as_py()) == "-99999999999999999996.93"
    md = pq.read_metadata(archivo).metadata
    campos = {f["name"]: f for f in json.loads(md[CLAVE.encode()])["fields"]}
    assert campos["txt"]["metadata"]["__CHAR_VARCHAR_TYPE_STRING"] == "varchar(23)"
    assert campos["txt"]["metadata"]["bnx.longitud"] == 23
    assert campos["cod"]["metadata"]["__CHAR_VARCHAR_TYPE_STRING"] == "char(4)"
    assert campos["d23"]["type"] == "decimal(23,2)" and campos["fecha"]["metadata"]["bnx.formato"] == "DD/MM/YYYY"
    assert json.loads(md[b"bnx.schema"]) == {"filas": 120}
    assert pq.read_metadata(archivo).num_row_groups == 3
    assert pq.read_metadata(archivo).row_group(0).column(0).compression == "GZIP"


def test_metadata_spark_string_sin_char_varchar():
    m = json.loads(metadata_spark([{"nombre": "a", "tipo": "string", "declarado": "string(9)", "longitud": 9}]))
    assert m["fields"][0]["metadata"] == {"bnx.tipo": "string(9)", "bnx.longitud": 9}


def test_abortar_borra_y_validaciones(tmp_path):
    p = str(tmp_path / "a.parquet")
    w = ParquetStream(p, COLS[:1])
    with pytest.raises(ValueError):
        w.escribir_bloque([[1], [2]])
    w.abortar()
    assert not os.path.exists(p)
    with pytest.raises(ValueError):
        ParquetStream(str(tmp_path / "b.parquet"), [])

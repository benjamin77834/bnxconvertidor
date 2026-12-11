"""Escritor Parquet en streaming, Python puro (sin pyarrow, fastparquet ni Spark).

A diferencia de `parquet_puro.escribir` (una tabla entera en memoria), aqui se escribe UN ROW GROUP
POR BLOQUE: la memoria es un bloque. Columnas REQUIRED (el generador nunca produce nulos),
codificacion PLAIN, compresion GZIP (zlib), tipos logicos reales:

  string   -> BYTE_ARRAY UTF8            date      -> INT32 DATE
  int32    -> INT32                      timestamp -> INT64 TIMESTAMP_MICROS
  int64    -> INT64                      boolean   -> BOOLEAN
  decimal  -> DECIMAL sobre INT32 (p<=9), INT64 (p<=18) o FIXED_LEN_BYTE_ARRAY(16) (p<=38)
  float / double

El pie del archivo lleva `key_value_metadata` con la clave de Spark
`org.apache.spark.sql.parquet.row.metadata` (StructType JSON; los varchar/char conservan su
longitud en `__CHAR_VARCHAR_TYPE_STRING` y `bnx.longitud`) mas las claves extra que se pasen.

Cada columna es un dict: {"nombre", "tipo", "precision", "escala", "declarado", "longitud", "formato"}.
Los valores de un bloque llegan como listas por columna, en los valores nativos de datagen_tipos
(decimal sin escala, date en dias, timestamp en segundos). Compatible con Python 3.8.
"""
import json
import os
import struct
import zlib

from src.parquet_puro import _Struct, _varint, _zigzag, _T_I32, _T_BIN, _T_STRUCT

_CLAVE_SPARK = "org.apache.spark.sql.parquet.row.metadata"
# tipo -> (Type fisico, converted_type o None)
_FISICO = {"boolean": (0, None), "int32": (1, None), "int64": (2, None), "float": (4, None),
           "double": (5, None), "string": (6, 0), "date": (1, 6), "timestamp": (2, 10)}
_SPARK = {"string": "string", "int32": "integer", "int64": "long", "float": "float", "double": "double",
          "boolean": "boolean", "date": "date", "timestamp": "timestamp"}


def _fisico_de(col):
    if col["tipo"] == "decimal":
        p = col["precision"]
        return (1 if p <= 9 else 2 if p <= 18 else 7), 5
    return _FISICO[col["tipo"]]


def _valores_plain(col, vals):
    t = col["tipo"]
    n = len(vals)
    if t == "boolean":
        out = bytearray((n + 7) // 8)
        for i, v in enumerate(vals):
            if v:
                out[i // 8] |= 1 << (i % 8)
        return bytes(out)
    if t in ("int32", "date"):
        return struct.pack("<%di" % n, *vals)
    if t == "int64":
        return struct.pack("<%dq" % n, *vals)
    if t == "timestamp":
        return struct.pack("<%dq" % n, *[v * 1000000 for v in vals])
    if t == "float":
        return struct.pack("<%df" % n, *vals)
    if t == "double":
        return struct.pack("<%dd" % n, *vals)
    if t == "decimal":
        p = col["precision"]
        if p <= 9:
            return struct.pack("<%di" % n, *vals)
        if p <= 18:
            return struct.pack("<%dq" % n, *vals)
        return b"".join([v.to_bytes(16, "big", signed=True) for v in vals])
    out = bytearray()
    for s in vals:
        raw = s.encode("utf-8")
        out += struct.pack("<I", len(raw))
        out += raw
    return bytes(out)


def _gzip(datos, nivel):
    c = zlib.compressobj(nivel, zlib.DEFLATED, 31)
    return c.compress(datos) + c.flush()


def metadata_spark(columnas):
    campos = []
    for c in columnas:
        t = c["tipo"]
        meta = {}
        decl = c.get("declarado")
        if decl:
            meta["bnx.tipo"] = decl
        if t == "string" and c.get("longitud"):
            meta["bnx.longitud"] = c["longitud"]
            if decl and decl.split("(")[0] in ("varchar", "char"):
                meta["__CHAR_VARCHAR_TYPE_STRING"] = decl
        if c.get("formato"):
            meta["bnx.formato"] = c["formato"]
        tipo = "decimal(%d,%d)" % (c["precision"], c["escala"]) if t == "decimal" else _SPARK[t]
        campos.append({"name": c["nombre"], "type": tipo, "nullable": False, "metadata": meta})
    return json.dumps({"type": "struct", "fields": campos}, ensure_ascii=False)


class ParquetStream:
    """Escribe un .parquet bloque a bloque. `escribir_bloque(listas)` y al final `cerrar()`."""

    def __init__(self, path, columnas, metadata=None, nivel_gzip=4):
        if not columnas:
            raise ValueError("Parquet necesita al menos una columna")
        self.path = path
        self.columnas = columnas
        self.metadata = dict(metadata or {})
        self.nivel = nivel_gzip
        self.filas = 0
        self._grupos = []
        self._cerrado = False
        self._f = open(path, "wb")
        self._f.write(b"PAR1")
        self._pos = 4

    def escribir_bloque(self, listas):
        if len(listas) != len(self.columnas):
            raise ValueError("el bloque no tiene una lista por columna")
        n = len(listas[0])
        chunks, total_rg = [], 0
        for col, vals in zip(self.columnas, listas):
            if len(vals) != n:
                raise ValueError("columnas con distinto numero de filas")
            ptype, _ = _fisico_de(col)
            crudo = _valores_plain(col, vals)
            pagina = _gzip(crudo, self.nivel)
            dph = _Struct()
            dph.i32(1, n)
            dph.i32(2, 0)   # PLAIN
            dph.i32(3, 3)   # niveles de definicion: RLE (no se escriben: REQUIRED)
            dph.i32(4, 3)
            ph = _Struct()
            ph.i32(1, 0)    # DATA_PAGE
            ph.i32(2, len(crudo))
            ph.i32(3, len(pagina))
            ph.struct(5, dph)
            cab = ph.done()
            offset = self._pos
            self._f.write(cab)
            self._f.write(pagina)
            self._pos += len(cab) + len(pagina)
            comp = len(cab) + len(pagina)
            sin_comp = len(cab) + len(crudo)
            nombre = col["nombre"].encode("utf-8")
            cm = _Struct()
            cm.i32(1, ptype)
            cm.list_(2, _T_I32, [_zigzag(0), _zigzag(3)])
            cm.list_(3, _T_BIN, [_varint(len(nombre)) + nombre])
            cm.i32(4, 2)    # GZIP
            cm.i64(5, n)
            cm.i64(6, sin_comp)
            cm.i64(7, comp)
            cm.i64(9, offset)
            cc = _Struct()
            cc.i64(2, offset)
            cc.struct(3, cm)
            chunks.append(cc.done())
            total_rg += comp
        rg = _Struct()
        rg.list_(1, _T_STRUCT, chunks)
        rg.i64(2, total_rg)
        rg.i64(3, n)
        self._grupos.append(rg.done())
        self.filas += n

    def cerrar(self):
        if self._cerrado:
            return
        self._cerrado = True
        esquema = []
        for c in self.columnas:
            ptype, conv = _fisico_de(c)
            el = _Struct()
            el.i32(1, ptype)
            if ptype == 7:
                el.i32(2, 16)
            el.i32(3, 0)    # REQUIRED
            el.string(4, c["nombre"])
            if conv is not None:
                el.i32(6, conv)
            if c["tipo"] == "decimal":
                el.i32(7, c["escala"])
                el.i32(8, c["precision"])
            esquema.append(el.done())
        raiz = _Struct()
        raiz.string(4, "schema")
        raiz.i32(5, len(self.columnas))
        kv = dict(self.metadata)
        kv[_CLAVE_SPARK] = metadata_spark(self.columnas)
        kvs = []
        for k in sorted(kv):
            e = _Struct()
            e.string(1, k)
            e.string(2, kv[k])
            kvs.append(e.done())
        fm = _Struct()
        fm.i32(1, 1)
        fm.list_(2, _T_STRUCT, [raiz.done()] + esquema)
        fm.i64(3, self.filas)
        fm.list_(4, _T_STRUCT, self._grupos)
        fm.list_(5, _T_STRUCT, kvs)
        fm.string(6, "bnx parquet_stream")
        meta = fm.done()
        self._f.write(meta + struct.pack("<I", len(meta)) + b"PAR1")
        self._f.close()

    def abortar(self):
        """Cierra y borra el archivo parcial."""
        self._cerrado = True
        try:
            self._f.close()
        finally:
            try:
                os.remove(self.path)
            except OSError:
                pass

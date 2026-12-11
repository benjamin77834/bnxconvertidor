"""Un millon de filas en el worker (proceso hijo): filas exactas, memoria acotada y tiempo."""
import os
import time

import pytest

from src import datagen_jobs as dj
from src import datagen_tipos as dt
from src.parquet_lector import ParquetPuro

FILAS = 1000000
COLS = [{"name": "id", "type": "int(9)"}, {"name": "monto", "type": "decimal(12,2)"},
        {"name": "cod", "type": "char(4)"}]


def test_un_millon_de_filas_csv_ancho_fijo_y_parquet(tmp_path):
    raiz = str(tmp_path)
    t0 = time.time()
    p = dj.iniciar(None, {"columnas": COLS, "filas": FILAS, "formatos": ["csv", "ancho_fijo", "parquet"],
                          "opciones": {"nombre": "mill"}}, raiz)
    while True:
        e = dj.estado(raiz, p["job"])
        if e["estado"] not in ("iniciando", "ejecutando"):
            break
        assert time.time() - t0 < 900, e
        time.sleep(0.5)
    seg = time.time() - t0
    assert e["estado"] == "completado", e
    crecimiento_mb = None
    if e.get("rss_ini_kb") and e.get("rss_max_kb"):
        crecimiento_mb = (e["rss_max_kb"] - e["rss_ini_kb"]) / 1024.0
    msg = ("1.000.000 filas en %.1f s (csv+ancho fijo+parquet); worker rss_ini=%s KB rss_max=%s KB "
           "crecimiento=%s MB" % (seg, e.get("rss_ini_kb"), e.get("rss_max_kb"),
                                   None if crecimiento_mb is None else round(crecimiento_mb, 1)))
    print("\n" + msg)
    assert e["filas"] == FILAS, msg
    # CSV: encabezado + filas
    with open(dj.archivo(raiz, p["job"], "mill.csv"), "rb") as f:
        lineas = sum(bloque.count(b"\n") for bloque in iter(lambda: f.read(1 << 20), b""))
    assert lineas == FILAS + 1, msg
    # Ancho fijo: id 9 + monto 12 (implicito) + cod 4 = 25 + LF
    ruta_dat = dj.archivo(raiz, p["job"], "mill.dat")
    assert os.path.getsize(ruta_dat) == FILAS * (9 + 12 + 4 + 1), msg
    # Parquet: filas del pie y varios grupos de filas
    pq = ParquetPuro(dj.archivo(raiz, p["job"], "mill.parquet"))
    assert pq.num_filas == FILAS and len(pq.row_groups) > 1, msg
    if crecimiento_mb is not None:
        assert crecimiento_mb < 150, msg


def test_excel_por_encima_del_techo_se_rechaza_con_mensaje(tmp_path):
    lim = dt.limites()["max_filas_xlsx"]
    st, r = dj.atender("datagen_iniciar", {"columnas": COLS, "filas": lim + 1, "formatos": ["xlsx"]},
                       None, str(tmp_path))
    assert st == 400
    assert "Excel admite 1.048.576 filas por hoja" in r["error"] and "use CSV o Parquet" in r["error"]
    assert not os.path.exists(os.path.join(str(tmp_path), "output", "datagen"))

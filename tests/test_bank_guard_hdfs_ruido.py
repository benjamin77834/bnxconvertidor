"""Limpieza por cohort con un 'hdfs' falso en el PATH que imprime el ruido de la JVM ('Picked up JAVA_TOOL_OPTIONS')."""
import os
import stat
import pytest
from src import bank_guard as bg
FAKE = r'''#!/bin/sh
echo "Picked up JAVA_TOOL_OPTIONS: -Djava.io.tmpdir=/x/.bnx_tmp -Djna.tmpdir=/x/.bnx_tmp" >&2
echo "WARN util.NativeCodeLoader: Unable to load native-hadoop library" >&2
[ "$1" = "dfs" ] && shift
op="$1"; shift
case "$op" in
  -test) [ -e "$2" ] && exit 0; exit 1;;
  -mkdir) shift; mkdir -p "$1"; exit $?;;
  -mv) if [ -n "$FAKE_HDFS_MV_FALLA" ]; then echo "mv: Permission denied: user=u, access=WRITE" >&2; exit 1; fi
       mv "$1" "$2"; exit $?;;
  -ls) [ -d "$1" ] || { echo "ls: \`$1': No such file or directory" >&2; exit 1; }
       echo "Found 1 items"
       for x in "$1"/*; do [ -e "$x" ] && echo "drwxr-xr-x   - u g          0 2026-01-01 10:00 $x"; done; exit 0;;
esac
exit 2
'''
@pytest.fixture
def fake_hdfs(tmp_path, monkeypatch):
    b = tmp_path / "bin"
    b.mkdir()
    f = b / "hdfs"
    f.write_text(FAKE)
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(b) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("BNX_PRECHECK_FS", "hdfs")
    monkeypatch.delenv("FAKE_HDFS_MV_FALLA", raising=False)
    return f
def test_sin_ruido_filtra_lineas_jvm():
    t = "Picked up JAVA_TOOL_OPTIONS: -Da\nPicked up _JAVA_OPTIONS: -Db\nPicked up JDK_JAVA_OPTIONS: -Dc\n" \
        "WARN util.NativeCodeLoader: x\nmv: Permission denied"
    assert bg._sin_ruido(t) == "mv: Permission denied"
def test_existe_con_ruido(fake_hdfs, tmp_path):
    assert bg._existe(str(tmp_path / "no_esta")) is False
    assert bg._existe(str(tmp_path)) is True
def test_respalda_cohort_con_ruido(fake_hdfs, tmp_path):
    c = tmp_path / "wp" / "202208"
    (c / "pivot").mkdir(parents=True)
    r = bg.respaldar_cohort(str(c), sello="20260101_000000")
    assert r["movido"] is True
    assert not c.exists()
    assert (tmp_path / "wp" / "202208_respaldo_20260101_000000" / "pivot").is_dir()
def test_respalda_conservando_con_ruido(fake_hdfs, tmp_path):
    c = tmp_path / "wp" / "202208"
    (c / "pivot").mkdir(parents=True)
    (c / "otro").mkdir()
    r = bg.respaldar_cohort(str(c), conservar=["pivot"], sello="20260101_000000")
    assert r["movido"] is True
    assert (c / "pivot").is_dir() and not (c / "otro").exists()
    assert (tmp_path / "wp" / "202208_respaldo_20260101_000000" / "otro").is_dir()
def test_cohort_inexistente_es_noop(fake_hdfs, tmp_path):
    r = bg.respaldar_cohort(str(tmp_path / "wp" / "202208"), sello="20260101_000000")
    assert r["movido"] is False and "primera corrida" in r["nada"]
    assert not (tmp_path / "wp").exists()
def test_error_real_en_mv_se_detiene_con_mensaje_filtrado(fake_hdfs, tmp_path, monkeypatch):
    c = tmp_path / "wp" / "202208"
    c.mkdir(parents=True)
    monkeypatch.setenv("FAKE_HDFS_MV_FALLA", "1")
    with pytest.raises(bg.LimpiezaError) as e:
        bg.respaldar_cohort(str(c), sello="20260101_000000")
    m = str(e.value)
    assert "Permission denied" in m
    assert "Picked up" not in m and "NativeCodeLoader" not in m
    assert c.exists()
def test_listar_con_ruido(fake_hdfs, tmp_path):
    assert bg.listar(str(tmp_path / "no_esta"))[0] == "no_existe"
    assert bg.listar(str(tmp_path))[0] == "ok"

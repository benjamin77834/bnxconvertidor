"""Limpieza por cohort (mover, no borrar), cadena de jobs y verificacion de vintage. Datos sinteticos."""
import ast
import json
import os
import pytest
from src import bank_guard as bg
from src import mlops_pkg as mp
from tests.test_mlops_kernel import _build, _run, BANK_MAIN, KERNEL_PY, P
ENV, COHORT = "uat", "202208"
def _settings(tmp_path):
    s = tmp_path / "pkg" / "settings"
    (s / "m1").mkdir(parents=True, exist_ok=True)
    root = str(tmp_path / "data") + "/"
    (s / "jobs.json").write_text(json.dumps({ENV: {"general_root": root}}))
    (s / "spark.json").write_text("{}")
    (s / "m1" / "pivot.json").write_text(json.dumps({ENV: {"working_path": "m1/wp/{}/pivot/"}}))
    (s / "m1" / "datapull.json").write_text(json.dumps({ENV: {}}))
    (s / "m1" / "score.json").write_text(json.dumps({ENV: {
        "sources": ["fa", "fb"], "pivot_path": "m1/wp/{}/pivot/pop/", "datapull_path": "m1/wp/{}/",
        "output_path": "m1/wp/{}/score/"}}))
    (s / "m1" / "config_custom.json").write_text(json.dumps({"default": {}, "env": {ENV: {
        "working_path": root + "m1/wp/", "pivot_path": root + "m1/wp/{}/pivot/pop/"}}}))
    return str(s), root
def _poblar(root):
    """cohort 202208 y 202207 con intermedios, y una tabla final fuera de working_path."""
    for c in ("202208", "202207"):
        for sub in ("pivot/pop", "pivot_prepared", "fa/vector_assembler", "fb/vector_assembler", "score"):
            d = os.path.join(root, "m1", "wp", c, sub)
            os.makedirs(d)
            open(os.path.join(d, "part-0.parquet"), "w").write("x")
    os.makedirs(os.path.join(root, "m1", "final_tabla_hist"))
    open(os.path.join(root, "m1", "final_tabla_hist", "part-0.parquet"), "w").write("x")
@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for v in (bg.VAR_NO_LIMPIAR, bg.VAR_OMITIR):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("BNX_PRECHECK_FS", "local")
def _hay(root, *p):
    return os.path.exists(os.path.join(root, *p))
def _respaldos(root):
    return sorted(n for n in os.listdir(os.path.join(root, "m1", "wp")) if "_respaldo_" in n)
# --- limpieza ---------------------------------------------------------------------
def test_plan_deriva_una_carpeta_y_la_del_pivote(tmp_path):
    s, root = _settings(tmp_path)
    plan = bg.plan_limpieza(s, ENV, "m1", COHORT)
    assert plan == {"dirs": [root + "m1/wp/202208"], "conservar": ["pivot"]}
    assert bg.plan_limpieza(s, ENV, "m1", "../x") is None
    assert bg.plan_limpieza(s, ENV, "otro", COHORT) is None
def test_pivote_mueve_solo_su_cohort_y_no_borra(tmp_path):
    s, root = _settings(tmp_path)
    _poblar(root)
    txt = bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT, sello="20240101_101010")
    bak = "m1/wp/202208_respaldo_20240101_101010"
    assert not _hay(root, "m1", "wp", "202208")
    assert _hay(root, bak, "pivot_prepared", "part-0.parquet") and _hay(root, bak, "fa", "vector_assembler")
    assert _hay(root, "m1", "wp", "202207", "pivot_prepared", "part-0.parquet")       # otro cohort intacto
    assert _hay(root, "m1", "final_tabla_hist", "part-0.parquet")                      # tabla final intacta
    assert "Para restaurar" in txt and "mv %s%s %s" % (root, bak, root + "m1/wp/202208") in txt
    assert "202208_nuevo_20240101_101010" in txt
def test_restaurar_con_el_comando_impreso(tmp_path):
    s, root = _settings(tmp_path)
    _poblar(root)
    bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT, sello="20240101_101010")
    os.rename(root + "m1/wp/202208_respaldo_20240101_101010", root + "m1/wp/202208")
    assert _hay(root, "m1", "wp", "202208", "pivot", "pop", "part-0.parquet")
def test_datapull_primero_conserva_el_pivote(tmp_path):
    s, root = _settings(tmp_path)
    _poblar(root)
    txt = bg.Limpieza().antes_de(s, ENV, "m1", "datapull", COHORT, sello="20240101_101010")
    assert _hay(root, "m1", "wp", "202208", "pivot", "pop", "part-0.parquet")          # el pivote sigue
    assert not _hay(root, "m1", "wp", "202208", "pivot_prepared")
    assert _hay(root, "m1", "wp", "202208_respaldo_20240101_101010", "pivot_prepared", "part-0.parquet")
    assert not _hay(root, "m1", "wp", "202208_respaldo_20240101_101010", "pivot")
    assert "pivot_prepared" in txt and "se conserva: pivot" in txt
def test_solo_jobs_posteriores_no_limpian(tmp_path):
    s, root = _settings(tmp_path)
    _poblar(root)
    lim = bg.Limpieza()
    assert lim.antes_de(s, ENV, "m1", "score", COHORT) is None
    assert lim.antes_de(s, ENV, "m1", "pivot", COHORT) is None      # el modelo ya empezo con score: no limpia
    assert _respaldos(root) == [] and _hay(root, "m1", "wp", "202208", "pivot_prepared")
def test_cadena_limpia_una_sola_vez(tmp_path):
    s, root = _settings(tmp_path)
    _poblar(root)
    lim = bg.Limpieza()
    assert lim.antes_de(s, ENV, "m1", "pivot", COHORT, sello="20240101_101010")
    assert lim.antes_de(s, ENV, "m1", "datapull", COHORT) is None
    assert len(_respaldos(root)) == 1
def test_no_limpia_en_demo(tmp_path):
    s, root = _settings(tmp_path)
    _poblar(root)
    assert bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT, real=False) is None
    assert _respaldos(root) == [] and _hay(root, "m1", "wp", "202208", "pivot_prepared")
def test_variable_desactiva_la_limpieza(tmp_path, monkeypatch):
    s, root = _settings(tmp_path)
    _poblar(root)
    monkeypatch.setenv(bg.VAR_NO_LIMPIAR, "1")
    txt = bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT)
    assert bg.VAR_NO_LIMPIAR in txt and _respaldos(root) == [] and _hay(root, "m1", "wp", "202208", "pivot_prepared")
def test_fallo_al_mover_detiene(tmp_path, monkeypatch):
    s, root = _settings(tmp_path)
    _poblar(root)
    def _falla(o, d):
        raise bg.LimpiezaError("permiso denegado")
    monkeypatch.setattr(bg, "_mover", _falla)
    with pytest.raises(bg.LimpiezaError) as ei:
        bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT)
    assert "NO se ejecuta pivot" in str(ei.value) and "permiso denegado" in str(ei.value)
    assert _hay(root, "m1", "wp", "202208", "pivot_prepared")
def test_primera_corrida_sin_carpeta_no_es_error(tmp_path):
    s, root = _settings(tmp_path)
    os.makedirs(root + "m1/wp")
    assert "no existe" in bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT)
def test_hdfs_usa_mv_y_nunca_rm(tmp_path, monkeypatch):
    s, root = _settings(tmp_path)
    monkeypatch.setenv("BNX_PRECHECK_FS", "hdfs")
    llamadas = []
    class R:
        returncode, stdout, stderr = 0, "", ""
    def fake(cmd, **kw):
        llamadas.append(cmd[2:])
        r = R()
        if cmd[2:4] == ["-test", "-e"]:
            r.returncode = 0 if "_respaldo_" not in cmd[4] else 1
        return r
    monkeypatch.setattr(bg.subprocess, "run", fake)
    txt = bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT, sello="20240101_101010")
    movs = [c for c in llamadas if c[0] == "-mv"]
    assert movs == [["-mv", root + "m1/wp/202208", root + "m1/wp/202208_respaldo_20240101_101010"]]
    assert not any(c[0] in ("-rm", "-rmr", "-delete") for c in llamadas)
    assert "hdfs dfs -mv" in txt
# --- vintage ------------------------------------------------------------------------
def _leer(tabla):
    def f(ruta):
        for k, v in tabla.items():
            if ruta.rstrip("/").endswith(k):
                return v
        raise KeyError(ruta)
    return f
def test_vintage_distinto_se_detiene_con_ambos_conjuntos(tmp_path):
    s, root = _settings(tmp_path)
    msg, av = bg.verificar_vintage(s, ENV, "m1", "score", COHORT, "f1", _leer({
        "pivot/pop": {"2022-08-01"}, "fa/vector_assembler": {"2022-08-31"}, "fb/vector_assembler": {"2022-08-01"}}))
    assert "NO SE EJECUTA score" in msg and "2022-08-01" in msg and "2022-08-31" in msg
    assert "fa" in msg and "--cadena m1 --settings %s --env uat --cohort 202208 --fid f1" % s in msg
    assert "fb/vector_assembler" not in msg                                             # la que coincide no se lista
def test_vintage_compara_valores_del_campo_no_la_carpeta(tmp_path):
    s, root = _settings(tmp_path)
    leidas = []
    def leer(ruta):
        leidas.append(ruta)
        return {"2022-08-01"} if ruta.rstrip("/").endswith("pivot/pop") else {"2022-08-31"}
    msg, _ = bg.verificar_vintage(s, ENV, "m1", "score", COHORT, "f1", leer)
    assert "NO SE EJECUTA score" in msg and "{2022-08-01}" in msg and "{2022-08-31}" in msg
    assert "carpeta del cohort (202208) y el campo vintage" in msg and "VALORES" in msg
    # la carpeta es 202208 y el campo vintage es otra fecha: con valores iguales pasa aunque no se parezcan a la carpeta
    v = {"2022-08-31"}
    assert bg.verificar_vintage(s, ENV, "m1", "score", COHORT, "f1", lambda r: v) == (None, [])
    assert all(COHORT in r for r in leidas)
def test_limpieza_se_decide_por_la_carpeta_no_por_el_vintage(tmp_path, monkeypatch):
    s, root = _settings(tmp_path)
    _poblar(root)
    llamado = []
    monkeypatch.setattr(bg, "verificar_vintage", lambda *a, **k: llamado.append(a) or (None, []))
    bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT, sello="20240101_101010")
    assert not llamado
    assert _respaldos(root) == ["202208_respaldo_20240101_101010"]
    assert _hay(root, "m1", "wp", "202207", "pivot_prepared")
def test_vintage_igual_pasa(tmp_path):
    s, _ = _settings(tmp_path)
    v = {"2022-07-31"}
    assert bg.verificar_vintage(s, ENV, "m1", "score", COHORT, "f1", _leer({
        "pivot/pop": v, "fa/vector_assembler": v, "fb/vector_assembler": v})) == (None, [])
def test_vintage_no_aplica_o_se_omite(tmp_path, monkeypatch):
    s, _ = _settings(tmp_path)
    boom = _leer({})
    assert bg.verificar_vintage(s, ENV, "m1", "pivot", COHORT, "f1", boom) == (None, [])   # job sin salidas previas
    monkeypatch.setenv(bg.VAR_OMITIR, "1")
    assert bg.verificar_vintage(s, ENV, "m1", "score", COHORT, "f1", boom) == (None, [])
def test_vintage_error_de_lectura_solo_avisa(tmp_path):
    s, _ = _settings(tmp_path)
    msg, av = bg.verificar_vintage(s, ENV, "m1", "score", COHORT, "f1", _leer({}))
    assert msg is None and av
# --- cadena (main.py generado) -----------------------------------------------------------
def test_cadena_ordena_por_dependencias_y_main_es_py38():
    ast.parse(mp._MAIN_PY, feature_version=(3, 8))
    tree = ast.parse(mp._MAIN_PY)
    nombres = ("_cadena_jobs", "_orden_dependencias", "_cargar_orden", "_aplicar_alias", "_orden_pivote_primero")
    defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in nombres]
    ns = {"os": os, "json": json, "_here": "/nada", "ALIAS": {}, "KERNEL": {
        "m1_score": {"model": "m1", "job": "score"}, "m1_datapull": {"model": "m1", "job": "datapull"},
        "m1_pivot": {"model": "m1", "job": "pivot"}, "m2_x": {"model": "m2", "job": "x"}}}
    exec(compile(ast.Module(body=defs, type_ignores=[]), "main.py", "exec"), ns)
    assert ns["_cadena_jobs"]("M1") == ["m1_pivot", "m1_datapull", "m1_score"]
    assert ns["_cadena_jobs"]("nada") == []
def _fuentes():
    ok = ('import os\nfrom toolbox.kernel import Kernel\n'
          'def run(kernel):\n'
          '    d = os.path.join(os.environ["BNX_TEST_ROOT"], "m1", "wp", kernel.args["cohort"], kernel.args["job"])\n'
          '    os.makedirs(d, exist_ok=True)\n'
          '    open(os.path.join(d, "nuevo.txt"), "w").write("n")\n'
          '    open(os.environ["BNX_TEST_OUT"], "a").write("m1_%s\\n" % kernel.args["job"])\n')
    falla = ok + '    raise RuntimeError("boom")\n'
    return [{"name": "proy/main.py", "code": BANK_MAIN}, {"name": P + "toolbox/kernel.py", "code": KERNEL_PY},
            {"name": P + "jobs/m1/score/job.py", "code": ok}, {"name": P + "jobs/m1/pivot/job.py", "code": ok},
            {"name": P + "jobs/m1/datapull/job.py", "code": falla}]
def test_cadena_real_respalda_una_vez_y_se_detiene_en_el_primer_error(tmp_path, monkeypatch):
    s, root = _settings(tmp_path)
    _poblar(root)
    _, _, _, pkg = _build(tmp_path, _fuentes())
    monkeypatch.setenv("BNX_TEST_ROOT", root)
    r, lineas = _run(pkg, ["--cadena", "m1", "--settings", s, "--env", ENV, "--cohort", COHORT, "--fid", "f1"], tmp_path)
    out = r.stdout + r.stderr
    assert [x for x in lineas if not x.startswith("via=")] == ["m1_pivot", "m1_datapull"], out                  # pivote, datapull (falla); score NO corre
    assert r.returncode == 1 and "SALTADO m1_score" in out and "FIN ERROR m1_datapull" in out
    assert out.count("[limpieza] cohort") == 1 and "Para restaurar" in out
    assert len(_respaldos(root)) == 1
    assert _hay(root, "m1", "wp", "202207", "pivot_prepared", "part-0.parquet")
    assert _hay(root, "m1", "final_tabla_hist", "part-0.parquet")
    assert _hay(root, "m1", "wp", "202208", "pivot", "nuevo.txt") and not _hay(root, "m1", "wp", "202208", "pivot_prepared")
def test_real_solo_score_no_limpia_y_variable_desactiva(tmp_path, monkeypatch):
    s, root = _settings(tmp_path)
    _poblar(root)
    _, _, _, pkg = _build(tmp_path, _fuentes())
    monkeypatch.setenv("BNX_TEST_ROOT", root)
    args = ["--settings", s, "--env", ENV, "--cohort", COHORT, "--fid", "f1"]
    r, lineas = _run(pkg, ["--source", "m1_score"] + args, tmp_path)
    assert "[limpieza]" not in r.stdout and _respaldos(root) == [] and _hay(root, "m1", "wp", "202208", "pivot_prepared")
    monkeypatch.setenv(bg.VAR_NO_LIMPIAR, "1")
    r, lineas = _run(pkg, ["--source", "m1_pivot"] + args, tmp_path)
    assert "desactivada" in r.stdout and _respaldos(root) == [] and _hay(root, "m1", "wp", "202208", "pivot_prepared")
def test_cadena_modelo_inexistente(tmp_path):
    s, _ = _settings(tmp_path)
    _, _, _, pkg = _build(tmp_path, _fuentes())
    r, _l = _run(pkg, ["--cadena", "zzz", "--settings", s, "--env", ENV], tmp_path)
    assert r.returncode != 0 and "no hay jobs del modelo" in (r.stdout + r.stderr)
def test_rutas_fuera_de_working_path_no_se_tocan(tmp_path):
    s, root = _settings(tmp_path)
    sc = os.path.join(s, "m1", "score.json")
    d = json.load(open(sc))
    d[ENV].update({"output_path": "m1/hist/{}/", "datapull_path": "m1/otro/{}/", "pivot_path": "m1/ext/{}/pivot/pop/"})
    json.dump(d, open(sc, "w"))
    _poblar(root)
    for sub in ("hist", "otro", "ext"):
        os.makedirs(os.path.join(root, "m1", sub, COHORT))
        open(os.path.join(root, "m1", sub, COHORT, "part-0.parquet"), "w").write("x")
    plan = bg.plan_limpieza(s, ENV, "m1", COHORT)
    assert plan["dirs"] == [root + "m1/wp/202208"]
    bg.Limpieza().antes_de(s, ENV, "m1", "pivot", COHORT, sello="20240101_101010")
    for sub in ("hist", "otro", "ext"):
        assert _hay(root, "m1", sub, COHORT, "part-0.parquet")
    assert not _hay(root, "m1", "wp", "202208")

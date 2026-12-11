"""Nombre, cola y tags de la app en YARN (src/bnx_sparkconf.py + run.sh/main.py del paquete generado).
Sin red ni YARN: el spark-submit del cluster es un script falso que imprime sus argumentos. Datos sinteticos."""
import json
import os
import stat
import subprocess
import sys
import zipfile
import pytest
from src import bnx_sparkconf as bs
from src import mlops_pkg as mp
META = {"modelo": "mi_modelo", "job": "mi_job", "cohort": "202601", "env": "uat"}
SPARK_JSON = {"default": {"spark.yarn.queue": "root.cola_banco", "spark.executor.cores": "2"},
              "spark_config": "default", "spark_queue_uat": "root.cola_uat_banco"}
def test_nombre_por_defecto():
    assert bs.nombre_app(META, {}) == ("MLOps_mi_modelo_mi_job_202601_uat", "defecto")
    # partes vacias no dejan guiones bajos dobles
    assert bs.nombre_app({"job": "solo"}, {})[0] == "MLOps_solo"
def test_plantilla_env_y_flag():
    n, o = bs.nombre_app(META, {"BNX_APP_NAME": "MLOps_{modelo}_{job}_{cohort}"})
    assert (n, o) == ("MLOps_mi_modelo_mi_job_202601", "BNX_APP_NAME")
    n, o = bs.nombre_app(META, {"BNX_APP_NAME": "fijo", "BNX_APP_NAME_ORIGEN": "--app-name"})
    assert (n, o) == ("fijo", "--app-name")
    assert bs.nombre_app(META, {"BNX_APP_NAME": "x_{raro"})[0] == "x_raro"      # plantilla invalida: no revienta
def test_precedencia_nombre_banco():
    banco = {"spark.app.name": "nombre_del_banco"}
    assert bs.nombre_app(META, {}, banco) == ("nombre_del_banco", "spark.json del banco")   # banco > defecto
    assert bs.nombre_app(META, {"BNX_APP_NAME": "mio"}, banco)[0] == "mio"                  # env > banco
def test_sanitizacion_y_largo():
    n, _ = bs.nombre_app({"modelo": "a b/c;d", "job": "j'\"$(x)", "cohort": "2026 01", "env": "uat"}, {})
    assert n == "MLOps_a_b_c_d_j_x_2026_01_uat"
    largo, _ = bs.nombre_app({"modelo": "m" * 500, "job": "j" * 500, "cohort": "c" * 500, "env": "e" * 500}, {})
    assert len(largo) <= bs.MAX_NOMBRE_APP
    assert len(bs.nombre_app({"modelo": "m" * 500}, {"BNX_APP_NAME": "z" * 500}, None, "probe")[0]) <= bs.MAX_NOMBRE_APP
def test_sufijo_probe():
    n, _ = bs.nombre_app(META, {}, None, "probe")
    assert n == "MLOps_mi_modelo_mi_job_202601_uat_probe"
    assert bs.nombre_app(META, {"BNX_APP_NAME": "mio"}, None, "probe")[0] == "mio_probe"
def test_tags():
    assert bs.tags_yarn(META, {}) == "bnx,mlops,mi_modelo,mi_job,202601,uat"
    t = bs.tags_yarn({"modelo": "Mi Modelo", "job": "x,y"}, {"BNX_YARN_TAGS": "equipo_a, MLOps"}, "del_banco")
    assert t == "bnx,mlops,mi_modelo,x_y,equipo_a,del_banco"
def test_cola_override_gana_sobre_spark_json(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "spark.json").write_text(json.dumps(SPARK_JSON))
    conf, origen = bs.conf_cluster(str(d), "prod", environ={})
    assert conf["spark.yarn.queue"] == "root.cola_banco" and origen["spark.yarn.queue"] == "spark.json"
    conf, origen = bs.conf_cluster(str(d), "uat", environ={})
    assert conf["spark.yarn.queue"] == "root.cola_uat_banco"
    conf, origen = bs.conf_cluster(str(d), "uat", environ={"BNX_YARN_QUEUE": "root.mia"})
    assert conf["spark.yarn.queue"] == "root.mia" and origen["spark.yarn.queue"] == "BNX_YARN_QUEUE"
    assert "cola=root.mia (BNX_YARN_QUEUE)" in bs.resumen_conf(conf, origen)[0]
    # BNX_SPARK_CONF sigue siendo lo ultimo
    conf, _ = bs.conf_cluster(str(d), "uat", environ={"BNX_YARN_QUEUE": "root.mia",
                                                      "BNX_SPARK_CONF": "spark.yarn.queue=root.ultima"})
    assert conf["spark.yarn.queue"] == "root.ultima"
def test_tags_en_conf_y_se_juntan_con_los_del_banco():
    conf, _ = bs.conf_cluster(None, None, environ={}, meta=META)
    assert conf["spark.yarn.tags"] == "bnx,mlops,mi_modelo,mi_job,202601,uat"
    assert "spark.yarn.tags" not in bs.conf_cluster(None, None, environ={})[0]
def test_meta_desde_args():
    m = bs.meta_desde_args(["--cadena", "mod", "--source", "jobs/x/mi_job.py", "--env", "prod", "--cohort", "202602"], {})
    assert m == {"modelo": "mod", "job": "mi_job", "cohort": "202602", "env": "prod"}
class _FakeBuilder:
    def __init__(self, opciones=None):
        self._options = dict(opciones or {})
        self.nombre = None
    def appName(self, n):
        self.nombre = n
        return self
    def config(self, k, v):
        self._options[k] = v
        return self
def test_builder_impone_cola_nombre_y_tags_sobre_el_banco():
    b = _FakeBuilder({"spark.yarn.queue": "root.cola_banco", "spark.yarn.tags": "del_banco"})
    env = {"BNX_META_MODELO": "m", "BNX_META_JOB": "j", "BNX_YARN_QUEUE": "root.mia", "BNX_APP_NAME": "MLOps_{job}"}
    bs.aplicar_a_builder(b, env)
    assert b._options["spark.yarn.queue"] == "root.mia" and b.nombre == "MLOps_j"
    assert b._options["spark.yarn.tags"] == "bnx,mlops,m,j,del_banco"
    # sin overrides no toca ni nombre ni cola del banco
    b = _FakeBuilder({"spark.yarn.queue": "root.cola_banco"})
    bs.aplicar_a_builder(b, {})
    assert b.nombre is None and b._options["spark.yarn.queue"] == "root.cola_banco"
def test_builder_auxiliar_probe():
    b = _FakeBuilder()
    bs.aplicar_a_builder(b, {"BNX_META_MODELO": "m", "BNX_META_JOB": "j"}, sufijo="probe")
    assert b.nombre == "MLOps_m_j_probe" and b._options["spark.yarn.tags"].endswith(",probe")
def test_url_resourcemanager():
    app = "application_1_0001"
    sin_hadoop = lambda k: None
    assert bs.url_resourcemanager({"spark.org.apache.hadoop.yarn.server.webapp.proxy.amfilter.AmIpFilter.param.PROXY_URI_BASES":
                                   "http://rm.ejemplo:8088/proxy/" + app}, sin_hadoop, app) == "http://rm.ejemplo:8088/cluster/app/" + app
    y = {"yarn.resourcemanager.webapp.address": "rm.ejemplo:8088"}
    assert bs.url_resourcemanager({}, y.get, app) == "http://rm.ejemplo:8088/cluster/app/" + app
    y = {"yarn.http.policy": "HTTPS_ONLY", "yarn.resourcemanager.hostname": "rm.ejemplo"}
    assert bs.url_resourcemanager({}, y.get, app) == "https://rm.ejemplo:8090/cluster/app/" + app
    assert bs.url_resourcemanager({}, sin_hadoop, app) is None
def test_lineas_app_con_sc_falso():
    class SC:
        master, applicationId, appName, uiWebUrl = "yarn", "application_1_0001", "MLOps_x", "http://drv.ejemplo:4040"
        def getConf(self):
            class C:
                def getAll(_):
                    return [("spark.yarn.queue", "root.q"), ("spark.yarn.tags", "bnx,mlops"),
                            ("spark.org.apache.hadoop.yarn.server.webapp.proxy.amfilter.AmIpFilter.param.PROXY_URI_BASES",
                             "http://rm.ejemplo:8088/proxy/application_1_0001")]
            return C()
    l = bs.lineas_app(SC())
    assert "app: MLOps_x | applicationId=application_1_0001 | cola=root.q | tags=bnx,mlops" in l[0]
    assert any("UI del job (driver): http://drv.ejemplo:4040" in x for x in l)
    assert any("ResourceManager: http://rm.ejemplo:8088/cluster/app/application_1_0001" in x for x in l)
def test_lineas_previas_mencionan_filtros():
    l = "\n".join(bs.lineas_previas(META, {"BNX_YARN_QUEUE": "root.mia"}))
    assert "MLOps_mi_modelo_mi_job_202601_uat (defecto)" in l and "-appTags" in l and "root.mia" in l
def test_helper_es_python38():
    import ast
    ast.parse(open(bs.__file__, encoding="utf-8").read(), feature_version=(3, 8))
# ---------------------------------------------------------------- paquete generado
def _build(tmp_path):
    out = tmp_path / "pkg.zip"
    f = [{"name": "a.py", "code": "df_out = df\n"}]
    mp.build_package_from_sources(f, convert_fn=lambda c: {"ok": True, "code": "df_out = df", "warnings": [], "unsupported": []},
                                  include_bank_libs=False, out_path=str(out), py_target="py3.11")
    zipfile.ZipFile(out).extractall(tmp_path / "pkg")
    return str(tmp_path / "pkg" / "framework_mlops_v2_pkg")
def _run(pkg, tmp_path, extra_env, args):
    vb = os.path.join(pkg, ".venv", "bin")
    os.makedirs(vb, exist_ok=True)
    open(os.path.join(vb, "python"), "w").write('#!/bin/bash\nexec "%s" "$@"\n' % sys.executable)
    os.chmod(os.path.join(vb, "python"), 0o755)
    open(os.path.join(vb, "activate"), "w").write('export PATH="$PWD/.venv/bin:$PATH"\n')
    fake = tmp_path / "fake-submit"
    fake.write_text('#!/bin/bash\nfor a in "$@"; do echo "ARG:$a"; done\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    st = tmp_path / "settings"
    st.mkdir(exist_ok=True)
    (st / "spark.json").write_text(json.dumps(SPARK_JSON))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BNX_", "SPARK_", "CONF_PATH"))}
    env.update(BNX_SPARK="cluster", BNX_SPARK_SUBMIT=str(fake), HADOOP_CONF_DIR="/x", BNX_DEPS_EXECUTORS="0")
    env.update(extra_env)
    r = subprocess.run(["bash", "run.sh", "--settings", str(st)] + args, cwd=pkg, env=env, capture_output=True,
                       text=True, timeout=120)
    return r, [l[4:] for l in r.stdout.splitlines() if l.startswith("ARG:")]
def test_run_sh_cola_y_tags(tmp_path):
    pkg = _build(tmp_path)
    r, args = _run(pkg, tmp_path, {}, ["--env", "uat", "--cohort", "202601", "--cadena", "mi_modelo", "--source", "mi_job"])
    confs = [args[i + 1] for i, a in enumerate(args) if a == "--conf"]
    assert "spark.yarn.queue=root.cola_uat_banco" in confs
    assert "spark.yarn.tags=bnx,mlops,mi_modelo,mi_job,202601,uat" in confs
    assert "cola=root.cola_uat_banco (spark.json)" in r.stdout
    assert "nombre de la app: MLOps_mi_modelo_mi_job_202601_uat (defecto)" in r.stdout
    assert "-appTags" in r.stdout
    # variable de entorno y flag: el flag gana sobre la variable, y las dos sobre spark.json
    r, args = _run(pkg, tmp_path, {"BNX_YARN_QUEUE": "root.env", "BNX_APP_NAME": "MLOps_{modelo}_{job}"},
                   ["--env", "uat", "--cadena", "mi_modelo", "--source", "mi_job"])
    confs = [args[i + 1] for i, a in enumerate(args) if a == "--conf"]
    assert "spark.yarn.queue=root.env" in confs and "cola=root.env (BNX_YARN_QUEUE)" in r.stdout
    assert "nombre de la app: MLOps_mi_modelo_mi_job (BNX_APP_NAME)" in r.stdout
    r, args = _run(pkg, tmp_path, {"BNX_YARN_QUEUE": "root.env"},
                   ["--env", "uat", "--yarn-queue", "root.flag", "--app-name", "nombre_flag", "--source", "mi_job"])
    confs = [args[i + 1] for i, a in enumerate(args) if a == "--conf"]
    assert "spark.yarn.queue=root.flag" in confs and "cola=root.flag (--yarn-queue)" in r.stdout
    assert "nombre de la app: nombre_flag (--app-name)" in r.stdout
    assert args[-1] == "mi_job" and "--yarn-queue" in args    # main.py los recibe (los acepta su argparse)
def test_main_py_acepta_flags_y_helpers_yarn(tmp_path):
    pkg = _build(tmp_path)
    src = open(os.path.join(pkg, "main.py"), encoding="utf-8").read()
    import ast
    ast.parse(src, feature_version=(3, 8))
    for frase in ('"--app-name"', '"--yarn-queue"', "_bs.instalar_builder()", "_bs.nombre_app(", '"APP_NAME": yarn_app',
                  "_yarn_imprimir(previas=True)", "_yarn_imprimir()"):
        assert frase in src, frase
    pw = open(os.path.join(pkg, "probe_workers.py"), encoding="utf-8").read()
    assert 'sufijo="probe_workers"' in pw
    notas = open(os.path.join(pkg, "NOTAS_EJECUCION.md"), encoding="utf-8").read()
    for frase in ("BNX_APP_NAME", "BNX_YARN_QUEUE", "-appTags", "_probe"):
        assert frase in notas
def test_probe_usa_sufijo():
    import inspect
    assert 'sufijo="probe"' in inspect.getsource(bs.ejecutar_probe)

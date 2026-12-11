"""
BNX Convertidor - Servidor local (Python puro, sin Amplify)
Sirve la UI React compilada + API backend en un solo proceso.

Uso:
  py -3 serve_ui.py

Abre: http://localhost:8080

Prerequisitos:
  1. Compilar la UI una vez: cd ui && npm run build
  2. O usar la UI pre-compilada en ui/dist/
"""
import os
import sys
import json
import time
import re
import tempfile
import http.server

# Windows (cp1252): todo proceso Python hijo (main.py, convertir_lote, pset_map,
# orquestador...) hereda UTF-8; si no, un print('→') revienta la conversion.
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
import socketserver
from urllib.parse import urlparse, parse_qs
from io import BytesIO


def parse_multipart(body, content_type):
    """Parse multipart/form-data sin dependencia de cgi (removido en Python 3.13+)."""
    fields = {}
    files = {}

    if "boundary=" not in content_type:
        return fields, files

    boundary = content_type.split("boundary=")[1].strip()
    if boundary.startswith('"') and boundary.endswith('"'):
        boundary = boundary[1:-1]

    parts = body.split(f"--{boundary}".encode())

    for part in parts[1:]:  # skip preamble
        if part.strip() == b"--" or part.strip() == b"":
            continue

        # Split headers from body
        if b"\r\n\r\n" in part:
            header_data, file_data = part.split(b"\r\n\r\n", 1)
        elif b"\n\n" in part:
            header_data, file_data = part.split(b"\n\n", 1)
        else:
            continue

        # Remove trailing \r\n
        if file_data.endswith(b"\r\n"):
            file_data = file_data[:-2]
        elif file_data.endswith(b"\n"):
            file_data = file_data[:-1]

        headers = header_data.decode("utf-8", errors="replace")
        name = None
        filename = None

        for line in headers.split("\n"):
            line = line.strip()
            if "name=" in line:
                # Extract name
                name_part = line.split("name=")[1].split(";")[0].strip().strip('"')
                name = name_part
            if "filename=" in line:
                fn_part = line.split("filename=")[1].split(";")[0].strip().strip('"')
                filename = fn_part

        if name:
            if filename:
                files[name] = file_data
                fields[f"{name}_filename"] = filename
            else:
                fields[name] = file_data.decode("utf-8", errors="replace")

    return fields, files

# Add project root to path
sys.path.insert(0, os.path.dirname(__file__))

from main import parse_project
from src.dag.builder import build_dag
from src.xfr_parser import parse_xfr
from src.dml_parser import parse_dml
from src.plan_parser import parse_pset
from src.codegen.glue_codegen import generate_glue
from src.codegen.spark_codegen import generate_spark
from src.codegen.flink_codegen import generate_flink
from src.validator.semantic import validate
from src.accuracy import compute_accuracy
from src.py2spark import convert_code as py2spark_convert
from src.py2spark import infer_input_schema as py2spark_infer_schema
from src.metadata import build_all as build_metadata
from src.perf_optimizer import optimize_pyspark
from src.export_bundle import build_export_bundle
from src.cobol_parser import parse_cobol, cobol_to_graph, extract_source_from_bytes
from src.algol_parser import parse_algol, algol_to_graph
from src.direct_transpiler import transpile_direct

# Umbral de "codigo grande": a partir de aqui COBOL/ALGOL se traduce DIRECTO a
# PySpark (procedural, fiel al fuente) en vez de pasar por el grafo. Un override
# por entorno permite ajustarlo sin tocar codigo.
DIRECT_TRANSPILE_MIN_LINES = int(os.environ.get("BNX_DIRECT_MIN_LINES", "1000"))
from src.lang_detect import detect_language
from src.datagen import (
    infer_schema_from_graph,
    build_synthetic_data,
    detect_pii,
    normalize_type,
    mask_records,
)
from src.test_runner import (
    run_pyspark_test,
    stream_pyspark_test,
    build_aws_selfcontained_code,
    BNX_LOCAL_OUTPUT_DIR,
    _describe_graph,
)
from src.equivalence import compare_outputs, read_csv_rows

PORT = int(os.environ.get("BNX_PORT", 8081))
_ARRANQUE = time.time()


def _codigo_desactualizado():
    """True si serve_ui.py o src/mlops_*.py se modificaron despues de arrancar este servidor."""
    try:
        aqui = os.path.dirname(os.path.abspath(__file__))
        fs = [os.path.join(aqui, "serve_ui.py")] + [
            os.path.join(aqui, "src", f) for f in os.listdir(os.path.join(aqui, "src"))
            if f.startswith("mlops_") and f.endswith(".py")]
        return max(os.path.getmtime(f) for f in fs) > _ARRANQUE + 1
    except OSError:
        return False
UI_DIR = os.path.join(os.path.dirname(__file__), "ui", "dist")

# Check if UI is built
if not os.path.isdir(UI_DIR):
    print(f"[!] UI not built. Run: cd ui && npm run build")
    print(f"    Or create ui/dist/ with index.html")
    print(f"    Starting API-only mode on port {PORT}...")
    UI_DIR = None


# Tarea en background de "Bajar/generar cache" (preparar_vendor.py).
_VENDOR_JOB = {"lock": __import__("threading").Lock(), "proc": None, "log": None, "versions": []}
_DESC_JOB = {"lock": __import__("threading").Lock(), "proc": None, "log": None, "versions": []}
def _vendor_job_info(with_log=False, job=None):
    _VENDOR_JOB = job or globals()["_VENDOR_JOB"]
    proc = _VENDOR_JOB.get("proc")
    info = {"started": proc is not None, "running": bool(proc is not None and proc.poll() is None),
            "returncode": (proc.poll() if proc is not None else None),
            "versions": _VENDOR_JOB.get("versions", [])}
    if with_log:
        txt = ""
        try:
            with open(_VENDOR_JOB.get("log") or "", encoding="utf-8", errors="replace") as fh:
                txt = fh.read()[-6000:]
        except OSError:
            pass
        info["log"] = txt
    if info["started"] and not info["running"] and info["returncode"] not in (0, None):
        # Motivo real del fallo (ultima linea de error del log), para que la UI no diga "Listo".
        try:
            with open(_VENDOR_JOB.get("log") or "", encoding="utf-8", errors="replace") as fh:
                lineas = [l.strip() for l in fh.read()[-20000:].splitlines()]
            malas = [l for l in lineas if l.startswith("ERROR") or "no pude" in l or " - falta " in l or l.startswith("- falta")]
            info["motivo"] = (malas[-1] if malas else "fallo (codigo %s)" % info["returncode"])[:400]
        except OSError:
            info["motivo"] = "fallo (codigo %s)" % info["returncode"]
    return info
class BNXHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        if UI_DIR:
            super().__init__(*args, directory=UI_DIR, **kwargs)
        else:
            super().__init__(*args, **kwargs)

    def do_OPTIONS(self):
        self.send_response(200)
        self._cors_headers()
        self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path

        if path in ("/orquestador/datos_subir", "/api/orquestador/datos_subir"):
            self._datos_subir_seguro()
        elif path in ("/orquestador/proyecto_importar", "/api/orquestador/proyecto_importar"):
            self._proyecto_importar_seguro()
        elif path.startswith("/orquestador/") or path.startswith("/api/orquestador/"):
            self._orquestador_seguro(path)
        elif path.startswith(("/monitor/", "/api/monitor/")):
            self._monitor_seguro(path)
        elif path.startswith(("/migracion/", "/api/migracion/")):
            self._migracion_seguro(path)
        elif path.startswith(("/presentacion/", "/api/presentacion/")):
            self._presentacion_seguro(path)
        elif path.startswith(("/mlops/simular/", "/api/mlops/simular/")):
            self._handle_mlops_simular(path)
        elif path in ("/mlops/package/orden", "/api/mlops/package/orden"):
            self._handle_mlops_package_orden()
        elif path.startswith(("/vendor/descargas/", "/api/vendor/descargas/")):
            self._handle_descargas_post(path)
        elif path in ("/vendor/prepare", "/api/vendor/prepare"):
            self._handle_vendor_prepare()
        elif path in ("/vendor/import", "/api/vendor/import"):
            self._handle_vendor_import()
        elif path in ("/vendor/upload", "/api/vendor/upload"):
            self._handle_vendor_upload()
        elif path in ("/vendor/upload/import", "/api/vendor/upload/import"):
            self._handle_vendor_upload_import()
        elif path in ("/vendor/upload/cancel", "/api/vendor/upload/cancel"):
            self._handle_vendor_upload_cancel()
        elif "/library" in path:
            # Biblioteca de grafos LOCAL (no depende del bucket S3 de DataLab,
            # que esta bloqueado por una SCP). Se guarda en ./bnx_library/.
            self._handle_library()
        elif "/pipeline" in path:
            self._proxy_to_datalab(path)
        elif "/datagen/awscode" in path:
            self._handle_awscode()
        elif "/datagen/databricks" in path:
            self._handle_databricks_export()
        elif "/datagen" in path:
            self._handle_datagen()
        elif "/export/bundle" in path:
            self._handle_export_bundle()
        elif "/runtest/graph" in path:
            self._handle_runtest_graph()
        elif "/runtest/stream" in path:
            self._handle_runtest_stream()
        elif "/runtest" in path:
            self._handle_runtest()
        elif "/optimize/compare" in path:
            self._handle_optimize_compare()
        elif "/optimize" in path:
            self._handle_optimize()
        elif "/validate" in path:
            self._handle_validate()
        elif "/py2spark" in path:
            self._handle_py2spark()
        elif "/transactional/test" in path:
            self._handle_transactional_test()
        elif "/mlops/emulate" in path:
            self._handle_mlops_emulate()
        elif "/mlops/package/save" in path:
            self._handle_mlops_package_save()
        elif "/mlops/package/sign" in path:
            self._handle_mlops_package_sign()
        elif "/mlops/package/rebuild" in path:
            self._handle_mlops_package_rebuild()
        elif "/mlops/package/verify" in path:
            self._handle_mlops_package_verify()
        elif "/banklibs" in path:
            self._handle_banklibs()
        elif "/mlops/package/build" in path:
            self._handle_mlops_package_build()
        elif "/emulate" in path:
            self._handle_emulate()
        elif "/pure/bundle" in path:
            self._handle_pure_bundle()
        elif "/pyspark/from_token" in path:
            self._handle_pyspark_from_token()
        elif "/quality/compare" in path:
            self._handle_quality_compare()
        elif "/quality/list" in path:
            self._handle_quality_list()
        elif "/quality/get" in path:
            self._handle_quality_get()
        elif "/convert" in path:
            self._handle_convert()
        elif "/cobol" in path:
            self._handle_cobol()
        elif "/algol" in path:
            self._handle_algol()
        elif "/model/run" in path:
            self._handle_model_run()
        elif "/analyze" in path:
            self._handle_analyze()
        elif "/datasource/fetch" in path:
            self._handle_datasource_fetch()
        elif "/metadata" in path:
            self._handle_metadata()
        elif "/compile" in path or "/api" in path:
            self._handle_compile()
        else:
            self.send_error(404, "Not found")

    def do_GET(self):
        path = urlparse(self.path).path
        # Estado/log incremental de una ejecucion del orquestador (?run=ID&offset=N)
        # y estado del entorno del Orquestador (ZIP offline).
        if path in ("/orquestador/estado", "/api/orquestador/estado",
                    "/orquestador/entorno/estado", "/api/orquestador/entorno/estado",
                    "/orquestador/datagen_descargar", "/api/orquestador/datagen_descargar"):
            self._orquestador_seguro(path)
            return

        # Monitor (logs de ejecucion y YARN): solo desde esta maquina
        if path.startswith(("/monitor/", "/api/monitor/")):
            self._monitor_seguro(path)
            return
        # Migracion de grafos (lotes, grafos, resumen, personas, exportar)
        if path.startswith(("/migracion/", "/api/migracion/")):
            self._migracion_seguro(path)
            return
        # Presentacion ejecutiva (vista previa, PowerPoint y PDF)
        if path.startswith(("/presentacion/", "/api/presentacion/")):
            self._presentacion_seguro(path)
            return
        # Simulacion de jobs del paquete (estado/log incremental, info): solo localhost.
        if path.startswith(("/mlops/simular/", "/api/mlops/simular/")):
            self._handle_mlops_simular(path)
            return
        # API health check (incluye la version de Python que corre el server, para
        # que la GUI avise que bundle offline conviene segun el Python del destino).
        if path == "/api/health":
            import platform as _plat
            vi = sys.version_info
            self._json_response(200, {
                "status": "ok", "version": "V54",
                "python_version": f"{vi.major}.{vi.minor}.{vi.micro}",
                "python_minor": vi.minor,
                "platform": _plat.system(),
                # el codigo cambio en disco despues de arrancar este proceso: hay que reiniciarlo
                # (un servidor viejo genera paquetes con la logica vieja: nombres 'job', 'job_2'...)
                "codigo_desactualizado": _codigo_desactualizado(),
            })
            return

        # Descarga de addons de VS Code (.vsix) generados on-demand.
        # /download/vsix            -> py2spark (Python -> PySpark)
        # /download/vsix/optimizer  -> BNX PySpark Optimizer
        if path in ("/download/vsix/review", "/api/download/vsix/review"):
            self._handle_download_vsix(ext_dir="vscode-extension-review",
                                       filename="bnx-code-review.vsix")
            return
        if path in ("/download/vsix/optimizer", "/api/download/vsix/optimizer"):
            self._handle_download_vsix(ext_dir="vscode-extension-optimizer",
                                       filename="pyspark-optimizer.vsix")
            return
        if path == "/download/vsix" or path == "/api/download/vsix":
            self._handle_download_vsix()
            return

        # Descarga por streaming de un bundle ya preparado (token). Para archivos
        # grandes (offline ~320-760MB): el navegador descarga nativo, sin blob.
        # Descarga del CODIGO COMPLETO (cuando se trunco para la vista por ser
        # enorme). Token generado en _compile_graph; se sirve por streaming.
        if path == "/code/download" or path == "/api/code/download":
            self._handle_code_download()
            return
        # Paginacion del CODIGO COMPLETO para verlo en la GUI sin truncar ni
        # colgar el navegador: sirve una pagina de lineas del archivo por token.
        if path == "/code/page" or path == "/api/code/page":
            self._handle_code_page()
            return
        # Descarga de un reporte de calidad guardado (?id=..&fmt=html|csv|json).
        if path == "/quality/download" or path == "/api/quality/download":
            self._handle_quality_download()
            return
        if path == "/export/download" or path == "/api/export/download":
            self._handle_export_download()
            return

        # Descargas del vendor (codigo, ciencia, pyspark, banco) para colegas de la red interna.
        if path.startswith(("/vendor/descargas/", "/api/vendor/descargas/")):
            self._handle_descargas_get(path)
            return
        # Estado del cache de vendor (.venv/bnx_vendor_cache) y log de la preparacion.
        if path in ("/vendor/status", "/api/vendor/status"):
            self._handle_vendor_status()
            return
        if path in ("/vendor/prepare/log", "/api/vendor/prepare/log"):
            self._handle_vendor_prepare_log()
            return
        # Pasos + ejemplos del Framework MLOps (seccion educativa/operativa).
        if path == "/mlops/framework" or path == "/api/mlops/framework":
            self._handle_mlops_framework()
            return

        # Framework MLOps v2 (mejorado): manifiesto + descarga del paquete ZIP.
        if path == "/mlops/package/manifest" or path == "/api/mlops/package/manifest":
            self._handle_mlops_package_manifest()
            return
        # Listar los archivos de codigo editables de un paquete generado (token).
        if path.startswith("/mlops/package/files") or path.startswith("/api/mlops/package/files"):
            self._handle_mlops_package_files()
            return
        if path.startswith("/mlops/package/download") or path.startswith("/api/mlops/package/download"):
            self._handle_mlops_package_download()
            return

        # Ejemplos de codigo ML (pandas) para la seccion Py->Spark.
        if path == "/py2spark/examples" or path == "/api/py2spark/examples":
            self._handle_py2spark_examples()
            return

        # Ejemplos (config YAML + dataset) de la seccion Modelos.
        if path == "/model/examples" or path == "/api/model/examples":
            self._handle_model_examples()
            return

        # Descarga de resultados de la prueba LOCAL (CSV generados por el runner).
        if path == "/download" or path == "/api/download":
            self._handle_download()
            return

        # Serve static UI files
        if UI_DIR:
            # SPA fallback: serve index.html for all non-file routes
            file_path = os.path.join(UI_DIR, path.lstrip("/"))
            if not os.path.isfile(file_path) and not path.startswith("/api"):
                self.path = "/index.html"
            super().do_GET()
        else:
            self._json_response(200, {"message": "BNX API running", "endpoints": ["/api/health", "/compile (POST)"]})

    def end_headers(self):
        # No-cache headers for all responses
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        super().end_headers()
    def _proxy_to_datalab(self, path):
        """Proxy requests to DataLab API Gateway (for pipeline/library when firewall blocks direct access)."""
        import urllib.request
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        datalab_url = f"https://6lewkixco1.execute-api.us-east-1.amazonaws.com/prod{path}"
        try:
            req = urllib.request.Request(datalab_url, data=body, method="POST")
            req.add_header("Content-Type", content_type)
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = resp.read()
                self.send_response(resp.status)
                self._cors_headers()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(result)
        except Exception as e:
            self._json_response(502, {"error": f"Proxy error: {str(e)}"})

    def _handle_library(self):
        """Biblioteca de grafos LOCAL en disco (./bnx_library/).

        No depende de AWS/S3 (el bucket de DataLab esta bloqueado por una SCP de
        la organizacion). Soporta los dos contratos que usa la UI:
          - GraphLibrary.jsx: action = list | save | delete   (grafos planos)
          - GrafosPage.jsx:   action = list_projects | create_project |
                              list_files | download | upload | delete  (por proyecto)

        Estructura en disco:
          bnx_library/
            _flat/<id>.mp, <id>.xfr        (grafos planos de GraphLibrary)
            <proyecto>/<archivo>.mp/.xfr   (proyectos de GrafosPage)
        """
        import glob as _glob

        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bnx_library")
        flat_dir = os.path.join(root, "_flat")
        os.makedirs(flat_dir, exist_ok=True)

        # Parsear el body (multipart FormData o JSON). Usamos el parse_multipart
        # propio del modulo (cgi fue removido en Python 3.13+).
        content_type = self.headers.get("Content-Type", "")
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        fields = {}
        if "multipart/form-data" in content_type:
            parsed_fields, file_parts = parse_multipart(body, content_type)
            fields = dict(parsed_fields)
            # Los archivos (mp/xfr) pueden venir como file_parts (bytes): decodificar.
            for k, v in (file_parts or {}).items():
                if k not in fields:
                    fields[k] = v.decode("utf-8", errors="replace") if isinstance(v, bytes) else v
        else:
            try:
                fields = json.loads(body.decode("utf-8", errors="replace")) if body else {}
            except (json.JSONDecodeError, UnicodeDecodeError):
                fields = {}

        action = fields.get("action", "list")

        def _safe(name):
            return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(name)).strip("_") or "item"
        def _safe_rel(name):
            """Ruta RELATIVA dentro del proyecto (admite subcarpetas: '9/a.mp').
            Cada parte se sanea y se descartan '.', '..' y vacios: nunca sale del
            proyecto."""
            parts = [x for x in str(name).replace("\\", "/").split("/")
                     if x and x not in (".", "..")]
            return os.path.join(*[_safe(x) for x in parts]) if parts else "item"

        try:
            # ---- Sincronizacion S3 <-> local bajo demanda (boton en Grafos) ----
            if action == "sync":
                self._json_response(200, _library_sync_now(trigger="manual"))
                return
            if action == "sync_status":
                self._json_response(200, dict(_LIBRARY_SYNC_LAST))
                return
            # ---- Contrato GraphLibrary.jsx (grafos planos) ----
            if action == "list":
                graphs = []
                for mp_path in sorted(_glob.glob(os.path.join(flat_dir, "*.mp"))):
                    gid = os.path.splitext(os.path.basename(mp_path))[0]
                    with open(mp_path, "r", encoding="utf-8", errors="replace") as f:
                        mp = f.read()
                    xfr_path = os.path.join(flat_dir, gid + ".xfr")
                    xfr = ""
                    if os.path.exists(xfr_path):
                        with open(xfr_path, "r", encoding="utf-8", errors="replace") as f:
                            xfr = f.read()
                    graphs.append({"id": gid, "name": gid, "mp": mp, "xfr": xfr})
                self._json_response(200, {"graphs": graphs})
                return

            if action == "save":
                name = _safe(fields.get("name", "grafo"))
                mp = fields.get("mp", "") or ""
                xfr = fields.get("xfr", "") or ""
                # 1) Guardado LOCAL (fuente de verdad, siempre).
                with open(os.path.join(flat_dir, name + ".mp"), "w", encoding="utf-8") as f:
                    f.write(mp)
                if xfr:
                    with open(os.path.join(flat_dir, name + ".xfr"), "w", encoding="utf-8") as f:
                        f.write(xfr)
                # 2) Subida a S3 (best-effort; no rompe si falla).
                _s3_upload_library_file(os.path.join("_flat", name + ".mp"), mp)
                if xfr:
                    _s3_upload_library_file(os.path.join("_flat", name + ".xfr"), xfr)
                self._json_response(200, {"saved": {"id": name, "name": name, "mp": mp, "xfr": xfr}})
                return

            # ---- Contrato GrafosPage.jsx (proyectos) ----
            if action == "list_projects":
                projects = []
                for d in sorted(os.listdir(root)):
                    dp = os.path.join(root, d)
                    if os.path.isdir(dp) and d != "_flat":
                        # Contar grafos .mp y tambien fuentes legacy .cbl/.alg, para
                        # que proyectos de solo COBOL/ALGOL aparezcan en la lista.
                        # Contar fuentes legacy sin importar mayus/minus ni
                        # variantes (.CBL, .alg_m, .dma_m, etc.). Antes el conteo
                        # ignoraba esas extensiones y el badge salia bajo.
                        _src_exts = (".mp", ".cbl", ".cob", ".cobol",
                                     ".alg", ".algol", ".alg_m", ".dma_m",
                                     ".cpy", ".dml", ".xfr")
                        count = 0
                        try:
                            for _fn in os.listdir(dp):
                                if os.path.isfile(os.path.join(dp, _fn)) and \
                                   _fn.lower().endswith(_src_exts):
                                    count += 1
                        except OSError:
                            count = 0
                        projects.append({"name": d, "graphs": count})
                self._json_response(200, {"projects": projects})
                return

            if action == "create_project":
                proj = _safe(fields.get("project", ""))
                os.makedirs(os.path.join(root, proj), exist_ok=True)
                self._json_response(200, {"created": proj})
                return

            if action == "list_files":
                proj = _safe(fields.get("project", ""))
                dp = os.path.join(root, proj)
                files_list = []
                if os.path.isdir(dp):
                    # TODO el arbol del proyecto (incluye subcarpetas: p.ej. latam_DAP/9/*.mp).
                    # Antes solo se listaba la raiz y los proyectos con subcarpetas se veian vacios.
                    for rd, dns, fns in os.walk(dp):
                        dns[:] = sorted(d for d in dns if not d.startswith(".") and d != "__pycache__")
                        for fn in sorted(fns):
                            if fn.startswith(".") or fn.endswith(".pyc"):
                                continue
                            fp = os.path.join(rd, fn)
                            rel = os.path.relpath(fp, dp).replace(os.sep, "/")
                            files_list.append({"name": rel, "size": os.path.getsize(fp)})
                self._json_response(200, {"files": files_list})
                return

            if action == "download":
                proj = _safe(fields.get("project", ""))
                fname = _safe_rel(fields.get("file", ""))
                fp = os.path.join(root, proj, fname)
                fname = fname.replace(os.sep, "/")
                if os.path.isfile(fp):
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    self._json_response(200, {"file": fname, "project": proj, "content": content})
                else:
                    self._json_response(200, {"error": "file not found", "content": ""})
                return

            if action == "upload":
                proj = _safe(fields.get("project", "default"))
                os.makedirs(os.path.join(root, proj), exist_ok=True)
                name = _safe(fields.get("name", "grafo"))
                uploaded = []
                mp = fields.get("mp", "") or ""
                xfr = fields.get("xfr", "") or ""
                if mp:
                    with open(os.path.join(root, proj, name + ".mp"), "w", encoding="utf-8") as f:
                        f.write(mp)
                    uploaded.append(name + ".mp")
                    _s3_upload_library_file(os.path.join(proj, name + ".mp"), mp)
                if xfr:
                    with open(os.path.join(root, proj, name + ".xfr"), "w", encoding="utf-8") as f:
                        f.write(xfr)
                    uploaded.append(name + ".xfr")
                    _s3_upload_library_file(os.path.join(proj, name + ".xfr"), xfr)
                # Archivo generico con su extension real (.alg/.cbl/.dml/.pset/.plan)
                # para no renombrar un .alg a .mp. Viene como raw + ext.
                raw = fields.get("raw", "") or ""
                ext = (fields.get("ext", "") or "").lstrip(".")
                if raw and ext:
                    _ext = _safe(ext)
                    fn = name + "." + _ext
                    with open(os.path.join(root, proj, fn), "w", encoding="utf-8") as f:
                        f.write(raw)
                    uploaded.append(fn)
                    _s3_upload_library_file(os.path.join(proj, fn), raw)
                self._json_response(200, {"uploaded": uploaded, "project": proj})
                return

            # ---- delete (ambos contratos) ----
            if action == "delete":
                gid = fields.get("id")
                if gid is not None:  # GraphLibrary plano
                    gid = _safe(gid)
                    for ext in (".mp", ".xfr"):
                        p = os.path.join(flat_dir, gid + ext)
                        if os.path.exists(p):
                            os.unlink(p)
                        _s3_delete_library_file(os.path.join("_flat", gid + ext))
                    self._json_response(200, {"deleted": gid})
                    return
                proj = _safe(fields.get("project", ""))
                fname = fields.get("file")
                if fname:
                    rel = _safe_rel(fname)
                    p = os.path.join(root, proj, rel)
                    if os.path.isfile(p):
                        os.unlink(p)
                    _s3_delete_library_file(os.path.join(proj, rel))
                    self._json_response(200, {"deleted": f"{proj}/{fname}"})
                else:
                    import shutil
                    dp = os.path.join(root, proj)
                    if os.path.isdir(dp):
                        shutil.rmtree(dp)
                    self._json_response(200, {"deleted_project": proj})
                return

            self._json_response(400, {"error": f"accion desconocida: {action}"})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_runtest_graph(self):
        """Regenera el PySpark DESDE el grafo y lo ejecuta con datos sinteticos.

        A diferencia de /runtest (que ejecuta el 'code' que manda el cliente y puede
        estar desactualizado), este endpoint recibe el grafo (.mp/.xfr/.dml/.pset) y
        REGENERA el PySpark en el servidor con la version actual del generador, luego
        lo prueba. Asi la prueba siempre usa codigo fresco.

        Acepta multipart/form-data (campos mp/xfr/dml/pset) o JSON con esas claves.
        Los datasets pueden venir en el campo 'datasets' (JSON string en multipart).
        Respuesta: igual que /runtest, mas 'code' (el PySpark regenerado) y 'warnings'.
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")
        try:
            # Extraer grafo + datasets segun el tipo de contenido.
            datasets = []
            timeout = 120
            job_name = None
            if "multipart/form-data" in content_type:
                try:
                    mp_content, xfr_content, dml_content, pset_content, _target, _mp_filename = \
                        self._parse_compile_request(body, content_type)
                except ValueError as ve:
                    self._json_response(400, {"error": str(ve)})
                    return
                fields, _fp = parse_multipart(body, content_type)
                ds_raw = fields.get("datasets", "")
                if ds_raw:
                    try:
                        datasets = json.loads(ds_raw)
                    except (json.JSONDecodeError, TypeError):
                        datasets = []
                timeout = int(fields.get("timeout", 300) or 300)
                job_name = fields.get("job_name") or fields.get("graph_name")
            else:
                try:
                    data = json.loads(body.decode("utf-8", errors="replace"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._json_response(400, {"error": "Invalid JSON body"})
                    return
                mp_content = data.get("mp", "")
                xfr_content = data.get("xfr", "")
                dml_content = data.get("dml", "")
                pset_content = data.get("pset", "")
                datasets = data.get("datasets", []) or []
                timeout = int(data.get("timeout", 300) or 300)
                job_name = data.get("job_name") or data.get("graph_name")
                if not mp_content:
                    self._json_response(400, {"error": "mp file is required"})
                    return

            # Regenerar el PySpark (target 'spark' SIEMPRE para poder ejecutarlo local).
            compiled = self._compile_graph(
                mp_content, xfr_content, dml_content, pset_content, target="spark"
            )
            code = compiled.get("code", "")
            if not (code or "").strip():
                self._json_response(200, {
                    "ok": False,
                    "error": "No se pudo generar codigo PySpark del grafo (revisa errores).",
                    "errors": compiled.get("errors", []),
                    "warnings": compiled.get("warnings", []),
                    "code": code,
                })
                return

            timeout = max(10, min(timeout, 900))
            if not job_name:
                job_name = compiled.get("graph_name") or None

            result = run_pyspark_test(code, datasets, timeout=timeout, job_name=job_name)
            # Adjuntar el codigo regenerado y warnings para que la UI pueda mostrarlos.
            result["code"] = code
            result["warnings"] = compiled.get("warnings", [])
            result["graph_name"] = compiled.get("graph_name", "")
            self._json_response(200, result)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_runtest(self):
        """Ejecuta una prueba local del código PySpark con datos sintéticos.

        Body JSON:
        {
          "code": "<codigo pyspark>",          # requerido (target spark)
          "datasets": [{"node","io","rows"|"content","format"}],  # datos de entrada
          "timeout": 120                         # opcional
        }
        Respuesta: {ok, exit_code, timed_out, stdout, stderr, reads, writes, summary}
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._json_response(400, {"error": "Invalid JSON body"})
                return

            code = data.get("code", "")
            # Job py2spark: si viene el PYTHON ORIGINAL, reconvertir a PySpark fresco
            # (evita ejecutar PySpark viejo cacheado en el navegador).
            py_src = data.get("python_source", "")
            if py_src.strip() and not data.get("mp"):
                try:
                    conv = py2spark_convert(py_src)
                    if conv.get("ok") and conv.get("code", "").strip():
                        code = conv["code"]
                except Exception:
                    pass
            if not code.strip():
                self._json_response(400, {"error": "Falta 'code' (PySpark)"})
                return

            # Guardar de correr codigo Glue: requiere awsglue/AWS, no ejecutable local
            if "awsglue" in code or "GlueContext" in code:
                self._json_response(400, {
                    "error": "Solo se puede ejecutar localmente el target PySpark. "
                             "El código Glue necesita AWS. Compila con target 'spark'."
                })
                return

            datasets = data.get("datasets", []) or []
            timeout = int(data.get("timeout", 300))
            timeout = max(10, min(timeout, 900))
            job_name = data.get("job_name") or data.get("graph_name")

            result = run_pyspark_test(code, datasets, timeout=timeout, job_name=job_name)
            self._json_response(200, result)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_runtest_stream(self):
        """Ejecuta el PySpark de prueba y transmite el output en vivo (SSE).

        Cada evento SSE es una linea JSON:
          data: {"type":"line","text":"..."}
          data: {"type":"done","ok":true,"summary":"...","reads":[...],"writes":[...]}
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return

        code = data.get("code", "")
        # Si el cliente envia el grafo (.mp), REGENERAMOS el PySpark fresco en el
        # servidor con la version actual del generador. Asi la prueba nunca usa
        # codigo viejo cacheado en el navegador (que puede tener bugs ya corregidos).
        mp_content = data.get("mp", "")
        regen_warning = None
        if mp_content.strip():
            try:
                compiled = self._compile_graph(
                    mp_content,
                    data.get("xfr", ""),
                    data.get("dml", ""),
                    data.get("pset", ""),
                    target="spark",
                )
                fresh = compiled.get("code", "")
                if fresh.strip():
                    code = fresh
                    if not (data.get("job_name") or data.get("graph_name")):
                        data["job_name"] = compiled.get("graph_name") or None
            except Exception as e:
                regen_warning = f"No se pudo regenerar desde el grafo ({e}); se usa el codigo recibido."

        # Job py2spark: si el cliente manda el PYTHON ORIGINAL (python_source),
        # lo reconvertimos a PySpark fresco con la version actual del converter.
        # Asi la prueba nunca usa PySpark viejo cacheado en el navegador.
        py_src = data.get("python_source", "")
        if py_src.strip() and not mp_content.strip():
            try:
                conv = py2spark_convert(py_src)
                if conv.get("ok") and conv.get("code", "").strip():
                    code = conv["code"]
                    regen_warning = None
            except Exception as e:
                regen_warning = f"No se pudo reconvertir el Python ({e}); se usa el codigo recibido."

        if not code.strip():
            self._json_response(400, {"error": "Falta 'code' (PySpark) o 'mp' (grafo)"})
            return
        if "awsglue" in code or "GlueContext" in code:
            self._json_response(400, {
                "error": "Solo se puede ejecutar localmente el target PySpark. "
                         "Compila con target 'spark'."
            })
            return

        datasets = data.get("datasets", []) or []
        timeout = int(data.get("timeout", 300))
        timeout = max(10, min(timeout, 900))
        job_name = data.get("job_name") or data.get("graph_name")

        # Cabeceras SSE
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def _send(obj):
            payload = "data: " + json.dumps(obj, default=str) + "\n\n"
            self.wfile.write(payload.encode("utf-8"))
            self.wfile.flush()

        try:
            if mp_content.strip() and not regen_warning:
                _send({"type": "line", "text": "[*] PySpark regenerado desde el grafo (codigo fresco)"})
            if regen_warning:
                _send({"type": "line", "text": f"[!] {regen_warning}"})
            for event in stream_pyspark_test(code, datasets, timeout=timeout, job_name=job_name):
                _send(event)
        except BrokenPipeError:
            # El cliente cerró la conexión
            return
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                _send({"type": "done", "ok": False, "summary": f"Error interno: {e}",
                       "reads": [], "writes": []})
            except Exception:
                pass

    def _handle_download_vsix(self, ext_dir="vscode-extension", filename="py2spark.vsix"):
        """Genera y sirve un .vsix de extension de VS Code on-demand.

        ext_dir: carpeta de la extension (vscode-extension = py2spark;
        vscode-extension-optimizer = BNX PySpark Optimizer). El .vsix se construye
        con build_vsix.py (no depende de vsce/npm), asi el usuario descarga el
        addon directo del portal.
        """
        try:
            ext_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ext_dir)
            builder_path = os.path.join(ext_dir, "build_vsix.py")
            if not os.path.isfile(builder_path):
                self._json_response(404, {"error": "Extension no disponible (falta la carpeta de la extension)."})
                return
            # Importar el builder por ruta y construir el .vsix en un temporal.
            import importlib.util
            spec = importlib.util.spec_from_file_location("bnx_build_vsix", builder_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            out_tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".vsix")
            out_tmp.close()
            vsix_path = mod.build(out_tmp.name)
            with open(vsix_path, "rb") as fh:
                data = fh.read()
            try:
                os.unlink(vsix_path)
            except OSError:
                pass
            self._binary_response(
                data, filename,
                content_type="application/vsix",
            )
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"No se pudo generar el .vsix: {e}"})

    def _handle_mlops_framework(self):
        """Devuelve los pasos del Framework MLOps (seccion educativa/operativa).

        Respuesta: {"steps": [{id,title,emoji,summary,pandas,framework_ref,
        sample_csv}]}. Cada paso trae un ejemplo PANDAS de negocio (convertible a
        Spark con /py2spark) y una referencia del framework real en PySpark."""
        try:
            import importlib.util as _ilu
            steps_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "examples", "mlops_framework", "steps.py")
            if not os.path.isfile(steps_path):
                self._json_response(200, {"steps": []})
                return
            spec = _ilu.spec_from_file_location("bnx_mlops_steps", steps_path)
            mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(mod)
            findings = mod.get_findings() if hasattr(mod, "get_findings") else []
            self._json_response(200, {"steps": mod.get_steps(), "findings": findings})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_mlops_emulate(self):
        """Emula el pipeline MLOps con datos sinteticos en Spark local, paso a
        paso. Body JSON: {"steps":[{"id","name","code"}], "n_rows"?: int,
        "seed_columns"?: [{"name","type"}]}. Devuelve trace + grafo + resultado."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        steps = data.get("steps") or []
        if not steps:
            self._json_response(400, {"error": "Se requiere al menos un paso (steps)."})
            return
        try:
            from src.mlops_emulator import emulate_pipeline
            report = emulate_pipeline(
                steps, convert_fn=py2spark_convert,
                seed_columns=data.get("seed_columns"),
                n_rows=min(int(data.get("n_rows", 20)), 200),
                timeout=min(int(data.get("timeout", 120)), 180))
            self._json_response(200, report)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_mlops_package_build(self):
        """Arma el Framework MLOps v2 con la LOGICA DEL USUARIO dentro.

        Body JSON: {"sources": [{"name","code"}], "include_bank_libs"?: bool,
        "optimize"?: bool}. Devuelve un token para descargar el ZIP por GET
        (streaming), mas un 'report' por fuente (ok/avisos/revision manual)."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        sources = data.get("sources") or []
        if not sources:
            self._json_response(400, {"error": "Se requiere al menos una fuente (sources)."})
            return
        try:
            from src.mlops_pkg import build_package_from_sources
            include_bank = bool(data.get("include_bank_libs", True))
            optimize = bool(data.get("optimize", True))
            extra_steps = bool(data.get("extra_steps", False))
            ciencia = bool(data.get("ciencia", True))   # pila de ciencia de datos (ON por defecto)
            include_monitoring = bool(data.get("include_monitoring", False))
            separate_monitoring = bool(data.get("separate_monitoring", False))
            full_env = bool(data.get("full_env", False))
            # Modo de PySpark: 'incluido' (wheel en vendor/) | 'servidor' (usa el Spark del servidor;
            # setup.sh pregunta la ruta). Sin indicar: lo decide full_env (compatibilidad).
            spark_modo = data.get("spark_modo") if data.get("spark_modo") in ("incluido", "servidor") else None
            # 'ambas' (default de la UI): dos ZIP en una corrida, mismo codigo y distinto vendor/:
            # framework_mlops_v2_con_pyspark.zip (PySpark offline) y ..._sin_pyspark.zip (usa el del servidor).
            ambas = data.get("variantes") == "ambas" or data.get("spark_modo") == "ambas"
            if ambas:
                spark_modo = "incluido"
            if spark_modo:
                full_env = spark_modo == "incluido"
            # Plataformas EXTRA para correr offline ahi (linux siempre va): macos / windows.
            plataformas = ["linux"] + [p for p in ("macos", "windows") if p in (data.get("plataformas") or [])]
            py_target = data.get("py_target") or "py3.11"
            # Version EXACTA de Python del servidor (py3.8, py3.12: lo mas ligero) o serie.
            if py_target not in ("all", "py38-311", "py312plus", "py314") and \
                    not re.fullmatch(r"py3\.(8|9|10|11|12|13|14)", str(py_target)):
                py_target = "py3.11"
            # Jobs a registrar en el REGISTRY (el resto = modulos de apoyo copiados
            # exactos a bank_src/). Ausente o null = todos registrados (como antes).
            registry = data.get("registry")
            if registry is not None:
                if not isinstance(registry, list) or not all(isinstance(x, str) for x in registry):
                    self._json_response(400, {"error": "'registry' debe ser una lista de nombres"})
                    return
            # El ZIP se escribe DIRECTO a disco (out_path) para no cargar ~700 MB
            # en memoria: en Windows/Python 3.8 de 32 bits eso rompe con
            # 'I/O operation on closed file'. 'zip_out' es la ruta del archivo.
            import uuid as _uuid
            tmpdir = os.path.join(tempfile.gettempdir(), "bnx_bundles")
            os.makedirs(tmpdir, exist_ok=True)
            token = _uuid.uuid4().hex
            zip_path = os.path.join(tmpdir, token + ".zip")
            zip_out, filename, report = build_package_from_sources(
                sources, convert_fn=py2spark_convert, optimize_fn=optimize_pyspark,
                include_bank_libs=include_bank, optimize=optimize,
                extra_steps=extra_steps, include_monitoring=include_monitoring,
                separate_monitoring=separate_monitoring, full_env=full_env,
                py_target=py_target, out_path=zip_path, registry=registry,
                plataformas=plataformas, spark_modo=spark_modo,
                ciencia=ciencia, max_recurso_mb=data.get("max_recurso_mb"))
            # Entorno Linux INCOMPLETO (faltan wheels de deps/ciencia/banco/PySpark incluido): NO se entrega
            # en silencio un paquete sin librerias. Se bloquea salvo confirmacion explicita.
            _m0 = next((r for r in report if r.get("_meta")), {})
            _faltan = list(_m0.get("entorno_faltan") or [])
            _sin_offline = bool(data.get("generar_sin_offline"))
            # Con 'ambas' PySpark solo es obligatorio en la variante 'con': si es lo UNICO que falta se
            # entrega la variante 'sin' y la 'con' se reporta como no generada.
            _solo_spark = bool(ambas and _faltan and all(f.startswith(("pyspark", "py4j")) for f in _faltan))
            if _faltan and not _sin_offline and not _solo_spark:
                try:
                    os.remove(zip_path)
                except OSError:
                    pass
                self._json_response(409, {
                    "ok": False, "bloqueado": True, "entorno_faltan": _faltan,
                    "error": ("El paquete NO trae las librerias (faltan %d): importa las piezas (boton Importar / "
                              "pestana Librerias) o baja el cache. Para generarlo igual marca 'generar sin "
                              "librerias offline (se instalaran por internet en el servidor)'." % len(_faltan)),
                    "vendor_mb": _m0.get("vendor_mb"), "py_target": py_target})
                return
            # Separar el meta (trae los archivos de codigo editables, grandes).
            meta = next((r for r in report if r.get("_meta")), {})
            code_files = meta.pop("_code_files", {}) if meta else {}
            sep_files = meta.pop("_sep_files", {}) if meta else {}

            # Si por alguna razon no se escribio a disco (sin fuentes convertibles,
            # paquete base en memoria), guardarlo ahora.
            if isinstance(zip_out, (bytes, bytearray)):
                with open(zip_path, "wb") as fh:
                    fh.write(zip_out)
            zip_size = os.path.getsize(zip_path)
            with open(os.path.join(tmpdir, token + ".name"), "w", encoding="utf-8") as fh:
                fh.write(filename)
            # Guardar el ESTADO EDITABLE (archivos de codigo + opciones) por token,
            # para listar/editar/rehacer sin reconvertir.
            editdir = os.path.join(tempfile.gettempdir(), "bnx_mlops_edit")
            os.makedirs(editdir, exist_ok=True)
            with open(os.path.join(editdir, token + ".json"), "w", encoding="utf-8") as fh:
                json.dump({"code_files": code_files, "sep_files": sep_files,
                           "full_env": full_env, "py_target": py_target,
                           "plataformas": plataformas, "spark_modo": spark_modo}, fh)
            variantes = None
            if ambas:
                from src.mlops_pkg import zip_from_files as _zff, faltantes_entorno as _fe
                from src.mlops_pkg import ULTIMO_FALTAN_OFFLINE as _UFO, ULTIMO_VENDOR as _UV
                variantes = []
                con_ok = not (_solo_spark and not _sin_offline)
                if con_ok:
                    filename = "framework_mlops_v2_con_pyspark.zip"
                    with open(os.path.join(tmpdir, token + ".name"), "w", encoding="utf-8") as fh:
                        fh.write(filename)
                    variantes.append({"modo": "incluido", "filename": filename, "size": zip_size, "token": token,
                                      "download_url": f"/export/download?token={token}",
                                      "vendor_mb": meta.get("vendor_mb"), "entorno_faltan": _faltan})
                else:
                    variantes.append({"modo": "incluido", "filename": "framework_mlops_v2_con_pyspark.zip",
                                      "error": "no generado: falta PySpark en el cache (" + ", ".join(_faltan) + ")",
                                      "entorno_faltan": _faltan})
                t2 = _uuid.uuid4().hex
                z2 = os.path.join(tmpdir, t2 + ".zip")
                _zff(code_files, sep_files, full_env=False, py_target=py_target, out_path=z2,
                     plataformas=plataformas, spark_modo="servidor")
                f2 = _fe(_UFO, False, _UV.get("bank_faltan"))
                fn2 = "framework_mlops_v2_sin_pyspark.zip"
                with open(os.path.join(tmpdir, t2 + ".name"), "w", encoding="utf-8") as fh:
                    fh.write(fn2)
                with open(os.path.join(editdir, t2 + ".json"), "w", encoding="utf-8") as fh:
                    json.dump({"code_files": code_files, "sep_files": sep_files, "full_env": False,
                               "py_target": py_target, "plataformas": plataformas, "spark_modo": "servidor"}, fh)
                variantes.append({"modo": "servidor", "filename": fn2, "size": os.path.getsize(z2), "token": t2,
                                  "download_url": f"/export/download?token={t2}",
                                  "vendor_mb": _UV.get("mb"), "entorno_faltan": f2})
                if not con_ok:          # el token principal (editar/verificar) pasa a la variante 'sin'
                    try:
                        os.remove(zip_path)
                    except OSError:
                        pass
                    token, filename, zip_size = t2, fn2, os.path.getsize(z2)
            self._json_response(200, {
                "ok": True, "token": token, "filename": filename,
                "size": zip_size, "report": report,
                "download_url": f"/export/download?token={token}",
                "edit_token": token, "variantes": variantes,
            })
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _mlops_edit_path(self, token):
        """Ruta del estado editable de un token (valida contra path-traversal)."""
        if not re.fullmatch(r"[0-9a-fA-F]+", token or ""):
            return None
        editdir = os.path.join(tempfile.gettempdir(), "bnx_mlops_edit")
        return os.path.join(editdir, token + ".json")

    def _handle_mlops_package_files(self):
        """Lista los archivos de CODIGO editables de un paquete generado.
        Query: ?token=<hex>. Devuelve {ok, files:[{path, content, editable}]}."""
        from urllib.parse import urlparse as _up, parse_qs as _pq
        token = (_pq(_up(self.path).query).get("token", [""])[0] or "").strip()
        fp = self._mlops_edit_path(token)
        if not fp or not os.path.isfile(fp):
            self._json_response(404, {"error": "token no encontrado o expirado"})
            return
        with open(fp, "r", encoding="utf-8") as fh:
            state = json.load(fh)
        items = []
        for path, content in (state.get("code_files") or {}).items():
            if isinstance(content, str) and content.startswith("bnx-b64:"):    # recurso binario del banco
                items.append({"path": path, "content": "(binario, %d KB)" % (len(content) * 3 // 4096),
                              "editable": False})
                continue
            items.append({"path": path, "content": content,
                          "editable": path.endswith((".py", ".txt", ".md", ".sh", ".cfg", ".ini"))})
        for path, content in (state.get("sep_files") or {}).items():
            items.append({"path": "[metrics] " + path, "content": content,
                          "editable": path.endswith((".py", ".txt", ".md", ".sh"))})
        items.sort(key=lambda x: x["path"])
        self._json_response(200, {"ok": True, "token": token, "files": items,
                                  "full_env": state.get("full_env", False),
                                  "py_target": state.get("py_target", "all")})

    def _handle_mlops_package_save(self):
        """Guarda la edicion de UN archivo del paquete. Body JSON:
        {token, path, content}. 'path' con prefijo '[metrics] ' edita el paquete
        separado de monitoreo."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        token = (data.get("token") or "").strip()
        path = data.get("path") or ""
        content = data.get("content")
        fp = self._mlops_edit_path(token)
        if not fp or not os.path.isfile(fp):
            self._json_response(404, {"error": "token no encontrado o expirado"})
            return
        if content is None:
            self._json_response(400, {"error": "falta 'content'"})
            return
        with open(fp, "r", encoding="utf-8") as fh:
            state = json.load(fh)
        key = "sep_files" if path.startswith("[metrics] ") else "code_files"
        real_path = path[len("[metrics] "):] if key == "sep_files" else path
        bag = state.get(key) or {}
        if real_path not in bag:
            self._json_response(404, {"error": f"archivo no existe en el paquete: {real_path}"})
            return
        bag[real_path] = content
        state[key] = bag
        with open(fp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        self._json_response(200, {"ok": True, "path": path})

    def _handle_mlops_package_orden(self):
        """Orden de las fuentes del paquete (orden.json). Body JSON:
          {token, action: "get"}                      -> fuentes del REGISTRY + orden actual
          {token, action: "save", sources: {...}}     -> valida y guarda orden.json
        sources: {"<fuente>": {"pivot": bool, "depends_on": [..]}}. Solo se aceptan
        fuentes del REGISTRY del paquete, sin ciclos. Para que entre al ZIP hay que
        rehacerlo (/mlops/package/rebuild)."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        if not isinstance(data, dict):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        token = str(data.get("token") or "").strip()
        fp = self._mlops_edit_path(token)
        if not fp or not os.path.isfile(fp):
            self._json_response(404, {"error": "token no encontrado o expirado"})
            return
        with open(fp, "r", encoding="utf-8") as fh:
            state = json.load(fh)
        code_files = state.get("code_files") or {}
        router = next((v for k, v in code_files.items()
                       if k.endswith("aggregates/router.py")), "")
        # Router perezoso: _FUENTES = {...}; routers viejos: REGISTRY = {...}
        m = re.search(r"(?:_FUENTES|REGISTRY)\s*=\s*\{(.*?)\n\}", router, re.S) or \
            re.search(r"REGISTRY\s*=\s*\{(.*?)\}", router, re.S)
        fuentes = re.findall(r'["\'](\w+)["\']\s*:', m.group(1)) if m else []
        actual = {}
        try:
            actual = (json.loads(code_files.get("orden.json") or "{}") or {}).get("sources") or {}
        except (json.JSONDecodeError, AttributeError):
            actual = {}
        action = data.get("action", "get")
        if action == "get":
            self._json_response(200, {"ok": True, "fuentes": fuentes, "orden": actual,
                                      "tiene_orden": "orden.json" in code_files})
            return
        if action != "save":
            self._json_response(400, {"error": "accion desconocida"})
            return
        src = data.get("sources")
        if not isinstance(src, dict):
            self._json_response(400, {"error": "'sources' debe ser un objeto"})
            return
        limpio = {}
        for nombre, conf in src.items():
            if nombre not in fuentes:
                self._json_response(400, {"error": f"fuente desconocida: {nombre!r}"})
                return
            if not isinstance(conf, dict):
                self._json_response(400, {"error": f"config invalida en {nombre}"})
                return
            item = {}
            if conf.get("pivot") is True:
                item["pivot"] = True
            if "depends_on" in conf:
                deps = conf["depends_on"]
                if (not isinstance(deps, list) or any(d not in fuentes for d in deps)
                        or nombre in deps or len(set(deps)) != len(deps)):
                    self._json_response(400, {"error": f"depends_on invalido en {nombre}"})
                    return
                item["depends_on"] = list(deps)
            if item:
                limpio[nombre] = item
        # Ciclos (mismo criterio que main.py: solo dependencias explicitas)
        estado = {}

        def _ciclo(n, pila):
            if estado.get(n) == 1:
                return pila[pila.index(n):] + [n]
            if estado.get(n) == 2:
                return None
            estado[n] = 1
            for d in (limpio.get(n) or {}).get("depends_on", []):
                c = _ciclo(d, pila + [n])
                if c:
                    return c
            estado[n] = 2
            return None
        for n in limpio:
            c = _ciclo(n, [])
            if c:
                self._json_response(400, {"error": "ciclo de dependencias: " + " -> ".join(c)})
                return
        if limpio:
            code_files["orden.json"] = json.dumps({"sources": limpio}, indent=2, ensure_ascii=False) + "\n"
        else:
            code_files.pop("orden.json", None)   # sin reglas: el orden de siempre
        state["code_files"] = code_files
        with open(fp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        self._json_response(200, {"ok": True, "orden": limpio, "tiene_orden": bool(limpio)})

    def _handle_mlops_package_sign(self):
        """Firma el paquete PySpark generado (SHA-256 + Ed25519), produce un
        MANIFIESTO y verifica si es desplegable. Body JSON: {token}. El manifiesto
        y la clave publica se guardan en el paquete (deploy/) para incluirlos al
        rehacer el ZIP. La clave PRIVADA se devuelve una sola vez (guardala tu)."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        token = (data.get("token") or "").strip()
        fp = self._mlops_edit_path(token)
        if not fp or not os.path.isfile(fp):
            self._json_response(404, {"error": "token no encontrado o expirado"})
            return
        try:
            with open(fp, "r", encoding="utf-8") as fh:
                state = json.load(fh)
            code_files = dict(state.get("code_files") or {})
            sep_files = dict(state.get("sep_files") or {})
            # Firmamos SOLO los .py del paquete (el codigo PySpark real que se
            # despliega); no los wheels de vendor ni binarios.
            to_sign = {p: c for p, c in {**code_files,
                        **{"[metrics] " + k: v for k, v in sep_files.items()}}.items()
                       if p.endswith(".py")}
            from src.mlops_deploy import sign_package, verify_package
            signed = sign_package(to_sign, model_name="framework_mlops_v2",
                                  execution_id=token[:12], expose_private_key=True)
            manifest = signed["manifest"]
            pub_pem = signed["public_key_pem"]
            # Verificacion inmediata (debe dar desplegable).
            check = verify_package(manifest, to_sign, pub_pem)
            # Guardar manifiesto + clave publica DENTRO del paquete (deploy/), para
            # que viajen en el ZIP. La clave privada NO se guarda (se devuelve 1 vez).
            code_files["deploy/execution_manifest.json"] = json.dumps(manifest, indent=2)
            code_files["deploy/signing_public_key.pem"] = pub_pem
            code_files["deploy/VERIFY.md"] = (
                "# Verificacion de despliegue\n\n"
                "Este paquete esta firmado. Para verificar que es desplegable "
                "(firma + hashes intactos):\n\n"
                "```python\n"
                "import json\n"
                "from framework_mlops_v2_deploy import verify  # o usa el verify del portal\n"
                "```\n\n"
                f"- Algoritmos: SHA-256 (integridad) + Ed25519 (autenticidad).\n"
                f"- Artefactos firmados: {manifest['artifact_count']} archivo(s) .py.\n"
                f"- Estado al firmar: deployable={check['deployable']}.\n")
            state["code_files"] = code_files
            state["signed"] = True
            with open(fp, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            self._json_response(200, {
                "ok": True,
                "manifest": manifest,
                "verify": check,
                "public_key_pem": pub_pem,
                "private_key_pem": signed.get("private_key_pem"),
                "signed_files": sorted(to_sign.keys()),
            })
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_mlops_package_rebuild(self):
        """Re-empaqueta el ZIP con las ediciones guardadas. Body JSON: {token}.
        Respeta las opciones (full_env, py_target) guardadas al generar."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        token = (data.get("token") or "").strip()
        fp = self._mlops_edit_path(token)
        if not fp or not os.path.isfile(fp):
            self._json_response(404, {"error": "token no encontrado o expirado"})
            return
        try:
            with open(fp, "r", encoding="utf-8") as fh:
                state = json.load(fh)
            from src.mlops_pkg import zip_from_files
            tmpdir = os.path.join(tempfile.gettempdir(), "bnx_bundles")
            os.makedirs(tmpdir, exist_ok=True)
            zip_path = os.path.join(tmpdir, token + ".zip")
            # Escribir a disco directo (evita cargar el ambiente completo en RAM).
            _out, filename, vendor_list = zip_from_files(
                state.get("code_files") or {}, state.get("sep_files") or {},
                full_env=bool(state.get("full_env")), py_target=state.get("py_target", "all"),
                plataformas=state.get("plataformas") or ["linux"], spark_modo=state.get("spark_modo"),
                out_path=zip_path)
            zip_size = os.path.getsize(zip_path)
            with open(os.path.join(tmpdir, token + ".name"), "w", encoding="utf-8") as fh:
                fh.write(filename)
            from src.mlops_pkg import ULTIMO_FALTAN_OFFLINE, ULTIMO_VENDOR
            self._json_response(200, {
                "ok": True, "filename": filename, "size": zip_size,
                "vendor_series": vendor_list,
                "offline_faltan": dict(ULTIMO_FALTAN_OFFLINE),
                "vendor_mb": ULTIMO_VENDOR.get("mb"),
                "download_url": f"/export/download?token={token}",
            })
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_banklibs(self):
        """Gestor de librerias del banco (pagina 'Librerias del banco').
        Body JSON: {action, ...}. Acciones:
          - list                                  -> inventario del cache
          - import_path {path}                    -> copia libs desde una ruta
          - delete {name, kind}                   -> borra wheel o modulo pkgcode
          - verify {name}                         -> prueba que una mex-lib importe
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        action = (data.get("action") or "list").strip()
        try:
            from src import mlops_pkg as mp
            if action == "list":
                self._json_response(200, {"ok": True, **mp.bank_libs_list()})
            elif action == "import_path":
                res = mp.bank_libs_import_from_path(data.get("path", ""))
                self._json_response(200, {"ok": True, **res, **mp.bank_libs_list()})
            elif action == "delete":
                res = mp.bank_libs_delete(data.get("name", ""), data.get("kind", ""))
                self._json_response(200, {"ok": res.get("ok", False),
                                          "deleted": res.get("deleted"),
                                          **mp.bank_libs_list()})
            elif action == "verify":
                res = mp.bank_lib_verify(data.get("name", ""))
                self._json_response(200, {"ok": True, **res})
            elif action == "vendor_status":
                self._json_response(200, {"ok": True, "series": mp.vendor_cache_status()})
            elif action == "export_vendor":
                serie = data.get("serie", "py38-311")
                if serie not in ("all", "py38-311", "py312plus", "py314"):
                    serie = "py38-311"
                import uuid as _uuid
                tmpdir = os.path.join(tempfile.gettempdir(), "bnx_bundles")
                os.makedirs(tmpdir, exist_ok=True)
                token = _uuid.uuid4().hex
                zip_path = os.path.join(tmpdir, token + ".zip")
                res = mp.export_vendor_zip(zip_path, serie=serie)
                if not res.get("ok"):
                    self._json_response(200, {
                        "ok": False,
                        "error": "El cache de vendor esta vacio para la serie '%s'. "
                                 "Bajalo/generalo con '.venv/bin/python preparar_vendor.py "
                                 "--python 3.X' (o el boton 'Bajar/generar cache') antes de exportar." % serie,
                        "missing": res.get("missing", [])})
                    return
                fname = "bnx_vendor_%s.zip" % serie
                with open(os.path.join(tmpdir, token + ".name"), "w", encoding="utf-8") as fh:
                    fh.write(fname)
                self._json_response(200, {
                    "ok": True, "serie": serie, "filename": fname,
                    "size": res["bytes"], "files": res["files"],
                    "download_url": f"/export/download?token={token}",
                })
            else:
                self._json_response(400, {"error": "accion desconocida: %s" % action})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_mlops_simular(self, path):
        """Simulacion de los jobs de un paquete generado (src/mlops_simular.py). Solo localhost.
        POST iniciar {token, job|'todos', timeout?} | cancelar {run} | reiniciar {token} |
        visor {token, action: datasets|leer_parquet, ...}; GET info?token= | estado?run=&offset=."""
        from src import mlops_simular as _sim
        bloqueo = self._orq_local_only()
        if bloqueo:
            self._json_response(403, {"ok": False, "error": bloqueo})
            return
        accion = path.rstrip("/").rsplit("/", 1)[-1]
        qs = parse_qs(urlparse(self.path).query)
        data = {}
        if self.command == "POST":
            n = int(self.headers.get("Content-Length", 0))
            try:
                data = json.loads(self.rfile.read(n).decode("utf-8", errors="replace")) if n else {}
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._json_response(400, {"ok": False, "error": "Invalid JSON body"})
                return
        else:
            data = dict((k, v[0]) for k, v in qs.items())

        def _zip_de(tok):
            tok = str(tok or "").strip()
            zp = os.path.join(tempfile.gettempdir(), "bnx_bundles", tok + ".zip") if re.fullmatch(r"[0-9a-fA-F]+", tok) else None
            if not zp or not os.path.isfile(zp):
                raise _sim.SimError("token no encontrado o expirado", 404)
            return zp
        try:
            if accion == "info" and self.command == "GET":
                self._json_response(200, _sim.info(_zip_de(data.get("token")), data.get("donde") or "mac"))
            elif accion == "estado" and self.command == "GET":
                self._json_response(200, _sim.estado(data.get("run"), data.get("offset", 0), data.get("moff", 0)))
            elif accion == "espacio" and self.command == "GET":
                self._json_response(200, _sim.espacio_total())
            elif accion == "linux" and self.command == "GET":
                # estado de Linux (Podman, maquina, imagenes) y, con ?offset=, el log de la preparacion
                d = _sim.linux_info()
                if "offset" in data:
                    d["prep"] = _sim.preparacion_estado(data.get("offset", 0))
                self._json_response(200, dict(d, ok=True))
            elif accion == "envs" and self.command == "GET":
                # ambientes (uat/prod/sbx) de una carpeta bin/settings elegida y cual conviene (claves completas)
                self._json_response(200, dict(_sim.analizar_envs(_sim.validar_settings(data.get("path"))), ok=True))
            elif accion == "preparar" and self.command == "POST":
                self._json_response(200, _sim.preparar_linux())
            elif accion == "limpiar" and self.command == "POST":
                # boton 'Limpiar simulaciones': borra todas las inactivas (nunca la que corre)
                self._json_response(200, _sim.limpiar_todas(conservar=data.get("conservar", 0)))
            elif accion == "iniciar" and self.command == "POST":
                tok = data.get("token")
                rid = _sim.iniciar(tok, _zip_de(tok), data.get("job"), data.get("timeout"), data.get("settings"),
                                   data.get("donde") or "mac", data.get("env"))
                self._json_response(200, {"ok": True, "run": rid})
            elif accion == "cancelar" and self.command == "POST":
                self._json_response(200, _sim.cancelar(data.get("run")))
            elif accion == "reiniciar" and self.command == "POST":
                self._json_response(200, _sim.reiniciar(_zip_de(data.get("token")), data.get("donde") or "mac"))
            elif accion == "visor" and self.command == "POST":
                from src import parquet_visor as _pv
                base = _sim.base_visor(_zip_de(data.get("token")), data.get("donde") or "mac")
                try:
                    if data.get("action") == "datasets":
                        self._json_response(200, _pv.listar(base))
                    else:
                        self._json_response(200, _pv.leer(base, "output", data.get("nombre"),
                                                          data.get("limite", _pv.LIMITE_DEFECTO), data.get("offset", 0)))
                except _pv.VisorError as e:
                    self._json_response(400, {"ok": False, "error": str(e), "codigo": e.codigo})
            else:
                self._json_response(404, {"ok": False, "error": "accion desconocida: %s" % accion})
        except _sim.SimError as e:
            self._json_response(e.status, {"ok": False, "error": str(e), "windows": _sim.es_windows()})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})

    def _handle_mlops_package_verify(self):
        """Monta el paquete en un venv real y lo PRUEBA: check_env.py + pytest.
        Body JSON: {token}. Devuelve {ok, log, steps, checks}. El 'log' es la
        salida estilo terminal (stdout+stderr de cada paso) para mostrar en la GUI.
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        token = (data.get("token") or "").strip()
        fp = self._mlops_edit_path(token)
        if not fp or not os.path.isfile(fp):
            self._json_response(404, {"error": "token no encontrado o expirado"})
            return
        try:
            with open(fp, "r", encoding="utf-8") as fh:
                state = json.load(fh)
            from src.mlops_pkg import verify_package_env
            # SIEMPRE emula el servidor Linux del banco (fiel aunque el portal
            # corra en Mac/Windows). Solo se usa el venv local si se pide EXPLICITO
            # emulate_linux=false; run_pytest por si solo NO lo desactiva (evita
            # que un request viejo/cacheado caiga al modo venv con falsos faltantes).
            emulate_linux = data.get("emulate_linux", True) is not False
            run_pytest = bool(data.get("run_pytest", False)) and not emulate_linux
            # py_target: si el paquete se genero 'all', emular py38-311 por defecto
            # (lo mas comun en el banco); el usuario puede pedir py312plus.
            pyt = state.get("py_target", "all")
            # Paquete armado para una version EXACTA: se simula esa. Si se armo para una
            # serie / 'all', la que pida el usuario (default 3.8, la del banco).
            if emulate_linux and not re.fullmatch(r"py3\.\d+", str(pyt)):
                pedida = str(data.get("serie") or "py3.11")
                pyt = pedida if re.fullmatch(r"py3\.\d+|py38-311|py312plus|py314", pedida) else "py3.11"
            result = verify_package_env(
                state.get("code_files") or {},
                full_env=bool(state.get("full_env")),
                py_target=pyt,
                run_pytest=run_pytest,
                emulate_linux=emulate_linux)
            self._json_response(200, {"ok": True, "token": token, **result})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_mlops_package_manifest(self):
        """Describe el paquete Framework MLOps v2 (mejoras + arbol + ejemplos)."""
        try:
            from src.mlops_pkg import package_manifest, get_examples
            m = package_manifest(include_bank_libs=True)
            m["examples"] = get_examples()
            self._json_response(200, m)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_mlops_package_download(self):
        """Genera y sirve el ZIP del Framework MLOps v2 (plantilla base)."""
        try:
            from urllib.parse import urlparse as _up, parse_qs as _pq
            qs = _pq(_up(self.path).query)
            include_bank = (qs.get("bank", ["1"])[0] or "1").lower() not in ("0", "false", "no")
            extra = (qs.get("extra", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            mon = (qs.get("mon", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            sep = (qs.get("sep", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            from src.mlops_pkg import build_mlops_package
            data, filename = build_mlops_package(
                include_bank_libs=include_bank, extra_steps=extra,
                include_monitoring=mon, separate_monitoring=sep)
            self._binary_response(data, filename)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_py2spark_examples(self):
        """Devuelve los ejemplos de codigo ML (pandas) de examples/py2spark/.

        Respuesta: {"examples": [{"id","title","code"}]}. El titulo se toma de la
        primera linea de comentario del archivo (o del nombre).
        """
        try:
            ex_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "examples", "py2spark")
            examples = []
            if os.path.isdir(ex_dir):
                for fname in sorted(os.listdir(ex_dir)):
                    if not fname.endswith(".py"):
                        continue
                    fpath = os.path.join(ex_dir, fname)
                    with open(fpath, "r", encoding="utf-8", errors="replace") as fh:
                        code = fh.read()
                    # Titulo: primera linea de comentario significativa.
                    title = fname[:-3]
                    for line in code.splitlines():
                        s = line.strip()
                        if s.startswith("#") and len(s) > 2:
                            title = s.lstrip("# ").strip()
                            break
                    examples.append({"id": fname[:-3], "title": title, "code": code})
            self._json_response(200, {"examples": examples})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_download(self):
        """Sirve un archivo de resultado de la prueba local para descargarlo.

        Query: ?f=<nombre.csv>  (solo el nombre del archivo, no rutas).
        El archivo debe existir DENTRO de BNX_LOCAL_OUTPUT_DIR. Se valida contra
        path-traversal comparando la ruta real resuelta con la carpeta permitida.
        """
        qs = parse_qs(urlparse(self.path).query)
        fname = (qs.get("f") or qs.get("file") or [""])[0].strip()
        if not fname:
            self._json_response(400, {"error": "Falta parametro 'f' (archivo)"})
            return

        base = os.path.realpath(BNX_LOCAL_OUTPUT_DIR)
        # Solo permitimos el nombre base del archivo (sin separadores de ruta).
        safe_name = os.path.basename(fname)
        target = os.path.realpath(os.path.join(base, safe_name))

        # Anti path-traversal: el objetivo debe quedar dentro de la carpeta base.
        if os.path.commonpath([base, target]) != base or not os.path.isfile(target):
            self._json_response(404, {"error": "Archivo no encontrado"})
            return

        try:
            with open(target, "rb") as fh:
                data = fh.read()
        except OSError as e:
            self._json_response(500, {"error": f"No se pudo leer: {e}"})
            return

        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header(
            "Content-Disposition", f'attachment; filename="{safe_name}"'
        )
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_awscode(self):
        """Genera el código PySpark AUTOCONTENIDO (datos sintéticos embebidos)
        listo para subir al pipeline AWS.

        Body JSON: {"code": "<pyspark>", "datasets": [...], "keep_writes": true}
        Respuesta: {"code": "<pyspark autocontenido>"}
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return

        code = data.get("code", "")
        # Si el cliente envia el grafo (.mp), REGENERAMOS el PySpark fresco para que
        # el codigo enviado a AWS use siempre la version actual del generador (evita
        # que el navegador mande codigo viejo con bugs ya corregidos).
        mp_content = data.get("mp", "")
        if mp_content.strip():
            try:
                compiled = self._compile_graph(
                    mp_content, data.get("xfr", ""), data.get("dml", ""),
                    data.get("pset", ""), target="spark",
                )
                fresh = compiled.get("code", "")
                if fresh.strip():
                    code = fresh
                    if not data.get("job_name"):
                        data["job_name"] = compiled.get("graph_name") or data.get("job_name")
            except Exception as e:
                print(f"  [awscode] no se pudo regenerar desde grafo: {e}")

        if not code.strip():
            self._json_response(400, {"error": "Falta 'code' (PySpark) o 'mp' (grafo)"})
            return
        if "awsglue" in code or "GlueContext" in code:
            self._json_response(400, {
                "error": "El código autocontenido solo se genera para target PySpark. "
                         "Compila con target 'spark'."
            })
            return

        datasets = data.get("datasets", []) or []
        keep_writes = bool(data.get("keep_writes", True))
        bucket = data.get("bucket")
        job_name = data.get("job_name")
        try:
            result = build_aws_selfcontained_code(
                code, datasets, keep_writes=keep_writes, bucket=bucket, job_name=job_name,
            )
            self._json_response(200, {
                "code": result["code"],
                "output_paths": result["output_paths"],
            })
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_databricks_export(self):
        """Genera artefactos de Databricks desde el PySpark del grafo.
        Body JSON: {code|mp, format, job_name?, spark_version?, node_type?, num_workers?}
          format = 'notebook' | 'job_json' | 'asset_bundle' | 'unity_catalog'
        notebook/job_json/unity_catalog -> JSON {filename, content}.
        asset_bundle -> ZIP binario descargable."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        code = data.get("code", "")
        mp_content = data.get("mp", "")
        fmt = (data.get("format") or "notebook").strip()
        job_name = data.get("job_name") or "bnx_job"
        # Si mandan el grafo, regeneramos PySpark fresco (como en /datagen/awscode).
        compiled = None
        if mp_content.strip():
            try:
                compiled = self._compile_graph(
                    mp_content, data.get("xfr", ""), data.get("dml", ""),
                    data.get("pset", ""), target="spark")
                if compiled and compiled.get("code"):
                    code = compiled["code"]
                    job_name = data.get("job_name") or compiled.get("graph_name") or job_name
            except Exception as e:
                print(f"  [databricks] no se pudo regenerar desde grafo: {e}")
        if fmt != "unity_catalog" and not code.strip():
            self._json_response(400, {"error": "Falta 'code' (PySpark) o 'mp' (grafo)"})
            return
        try:
            from src import databricks_export as dbx
            sv = data.get("spark_version", "14.3.x-scala2.12")
            nt = data.get("node_type", "Standard_DS3_v2")
            nw = int(data.get("num_workers", 2) or 2)

            if fmt == "notebook":
                r = dbx.build_notebook(code, job_name=job_name)
                self._json_response(200, {"ok": True, "format": fmt, **r})
            elif fmt == "job_json":
                r = dbx.build_job_json(job_name=job_name, spark_version=sv,
                                       node_type=nt, num_workers=nw)
                self._json_response(200, {"ok": True, "format": fmt, **r})
            elif fmt == "unity_catalog":
                # DDL de linaje: requiere el grafo compilado para la metadata.
                if compiled is None and mp_content.strip():
                    compiled = self._compile_graph(mp_content, data.get("xfr", ""),
                                                   data.get("dml", ""), data.get("pset", ""),
                                                   target="spark")
                if compiled is None:
                    self._json_response(400, {"error": "Unity Catalog necesita el grafo (mp) para la metadata de linaje."})
                    return
                from src.metadata import build_canonical, build_databricks_ddl
                canonical = build_canonical(compiled)
                ddl = build_databricks_ddl(canonical)
                self._json_response(200, {"ok": True, "format": fmt,
                                          "filename": "%s_unity_catalog.sql" % dbx._safe_name(job_name),
                                          "content": ddl})
            elif fmt == "asset_bundle":
                ddl = None
                if compiled is not None:
                    try:
                        from src.metadata import build_canonical, build_databricks_ddl
                        ddl = build_databricks_ddl(build_canonical(compiled))
                    except Exception:
                        ddl = None
                r = dbx.build_asset_bundle(code, job_name=job_name, spark_version=sv,
                                           node_type=nt, num_workers=nw, databricks_ddl=ddl)
                self._binary_response(r["zip_bytes"], r["filename"])
            else:
                self._json_response(400, {"error": "format desconocido: %s" % fmt})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_export_bundle(self):
        """Genera un ZIP descargable para probar el job en Linux.

        El ZIP contenedor incluye:
          - job_bundle.zip: job.py (PySpark) + requirements.txt + run.sh + README
          - data_bundle.zip: data/<nodo>.csv sinteticos + manifest.json

        Acepta el mismo formato de request que /compile (multipart o JSON con
        mp/xfr/dml/pset). SIEMPRE regenera el job en target 'spark' (PySpark puro,
        ejecutable en Linux) y genera datos sinteticos por nodo desde el grafo.
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")
        # Flag include_vendor: si True (default), empaqueta PySpark en vendor/ para
        # instalacion offline (bundle pesado ~300MB). Si False, bundle ligero que
        # instala por internet en destino. Se lee del body JSON o del query string.
        include_vendor = True
        # py_target: que serie(s) de PySpark empaquetar (all | py38-311 | py312plus).
        py_target = "all"
        # prepare: si True, guardamos el zip en disco y devolvemos un token para
        # descargarlo por GET (streaming). Evita cargar 320-760MB como blob en el
        # navegador (que es lo que impide la descarga de bundles grandes).
        prepare = False
        try:
            if "/export/bundle?" in self.path and "vendor=0" in self.path:
                include_vendor = False
            elif content_type.startswith("application/json"):
                _bj = json.loads(body.decode("utf-8", errors="replace"))
                if isinstance(_bj, dict):
                    if "include_vendor" in _bj:
                        include_vendor = bool(_bj.get("include_vendor"))
                    if _bj.get("py_target") in ("all", "py38-311", "py312plus"):
                        py_target = _bj["py_target"]
                    prepare = bool(_bj.get("prepare"))
        except Exception:
            pass
        try:
            try:
                mp_content, xfr_content, dml_content, pset_content, _target, _mp_filename = \
                    self._parse_compile_request(body, content_type)
            except ValueError as ve:
                self._json_response(400, {"error": str(ve)})
                return

            # 1) Regenerar el job en PySpark puro (target spark).
            compiled = self._compile_graph(
                mp_content, xfr_content, dml_content, pset_content, target="spark"
            )
            job_code = compiled.get("code", "") or ""
            if not job_code.strip():
                self._json_response(200, {
                    "ok": False,
                    "error": "No se pudo generar el job PySpark del grafo (revisa errores).",
                    "errors": compiled.get("errors", []),
                })
                return
            job_name = compiled.get("graph_name") or "bnx_job"

            # 2) Generar datos sinteticos por nodo (mismo camino que /datagen modo grafo).
            datasets = self._synthetic_datasets_for_graph(
                mp_content, xfr_content, dml_content
            )

            # 3) Script AUTONOMO de prueba (harness): intercepta lecturas/escrituras
            #    y alimenta los datos por nodo. En Linux, BNX_DATA_DIR sobreescribe
            #    los datos embebidos con los CSV del data_bundle (editables).
            from src.test_runner import build_test_script, extract_referenced_columns, _normalize_inputs
            inputs = _normalize_inputs(datasets)
            required_cols = extract_referenced_columns(job_code)
            run_test_code = build_test_script(
                job_code, inputs, required_cols=required_cols,
                output_dir="./_bnx_work/output", master="local[*]",
            )

            # 4) Capturar los datos de SALIDA reales: ejecutar el job sobre los
            #    datos de entrada sinteticos y recoger los CSV que escribe el
            #    harness (downloads). Asi la salida del bundle es coherente con la
            #    entrada (es lo que el job realmente produce). Si la ejecucion
            #    falla, seguimos sin salidas (el bundle sigue siendo util).
            outputs = self._capture_output_datasets(job_code, datasets)

            # 5) Armar el ZIP contenedor.
            bundle_bytes, filename = build_export_bundle(
                job_code, run_test_code, job_name, datasets, outputs,
                include_vendor=include_vendor, py_target=py_target,
            )
            if prepare:
                # Guardar en disco y devolver un token; la GUI descarga por GET
                # (streaming nativo del navegador, sin cargar el blob en memoria).
                import uuid as _uuid
                tmpdir = os.path.join(tempfile.gettempdir(), "bnx_bundles")
                os.makedirs(tmpdir, exist_ok=True)
                token = _uuid.uuid4().hex
                with open(os.path.join(tmpdir, token + ".zip"), "wb") as fh:
                    fh.write(bundle_bytes)
                # Guardar el nombre deseado junto al token.
                with open(os.path.join(tmpdir, token + ".name"), "w", encoding="utf-8") as fh:
                    fh.write(filename)
                self._json_response(200, {
                    "ok": True, "token": token, "filename": filename,
                    "size": len(bundle_bytes),
                    "download_url": f"/export/download?token={token}",
                })
            else:
                self._binary_response(bundle_bytes, filename)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_code_download(self):
        """Sirve el CODIGO COMPLETO guardado con token en _compile_graph (cuando
        se trunco para la vista). Lee ?token=<hex>. Descarga como .py."""
        from urllib.parse import urlparse as _up, parse_qs as _pq
        qs = _pq(_up(self.path).query)
        token = (qs.get("token", [""])[0] or "").strip()
        if not token or not re.fullmatch(r"[0-9a-f]{8,64}", token):
            self._json_response(400, {"error": "token invalido"})
            return
        fp = os.path.join(tempfile.gettempdir(), "bnx_code_full", token + ".py")
        if not os.path.isfile(fp):
            self._json_response(404, {"error": "codigo no encontrado o expirado"})
            return
        try:
            with open(fp, "rb") as f:
                data = f.read()
        except OSError:
            self._json_response(404, {"error": "codigo no accesible"})
            return
        self._binary_response(data, "pyspark_job.py", content_type="text/x-python")

    def _handle_code_page(self):
        """Devuelve UNA pagina de lineas del codigo completo guardado por token.

        Query: ?token=<hex>&page=<n>&size=<lineas_por_pagina>. Permite ver un
        codigo enorme en la GUI por paginas (sin truncar ni cargar 2 MB en un
        <pre>). Respuesta JSON: {page, pages, size, total_lines, start, code}.
        """
        from urllib.parse import urlparse as _up, parse_qs as _pq
        qs = _pq(_up(self.path).query)
        token = (qs.get("token", [""])[0] or "").strip()
        if not token or not re.fullmatch(r"[0-9a-f]{8,64}", token):
            self._json_response(400, {"error": "token invalido"})
            return
        try:
            page = max(1, int(qs.get("page", ["1"])[0]))
        except ValueError:
            page = 1
        try:
            size = min(max(int(qs.get("size", ["2000"])[0]), 200), 10000)
        except ValueError:
            size = 2000
        fp = os.path.join(tempfile.gettempdir(), "bnx_code_full", token + ".py")
        if not os.path.isfile(fp):
            self._json_response(404, {"error": "codigo no encontrado o expirado"})
            return
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.read().splitlines()
        except OSError:
            self._json_response(404, {"error": "codigo no accesible"})
            return
        total = len(all_lines)
        pages = max(1, (total + size - 1) // size)
        page = min(page, pages)
        start = (page - 1) * size
        chunk = all_lines[start:start + size]
        self._json_response(200, {
            "page": page,
            "pages": pages,
            "size": size,
            "total_lines": total,
            "start": start,                 # indice 0-based de la primera linea
            "code": "\n".join(chunk),
        })

    def _handle_export_download(self):
        """Sirve por STREAMING un bundle preparado (token) y lo borra tras enviar.
        Lee ?token=<hex>. Descarga nativa del navegador, sin blob en memoria."""
        from urllib.parse import urlparse as _up, parse_qs as _pq
        qs = _pq(_up(self.path).query)
        token = (qs.get("token", [""])[0] or "").strip()
        # Sanitizar: solo hex (evita path traversal).
        if not token or not re.fullmatch(r"[0-9a-f]{8,64}", token):
            self._json_response(400, {"error": "token invalido"})
            return
        tmpdir = os.path.join(tempfile.gettempdir(), "bnx_bundles")
        zip_path = os.path.join(tmpdir, token + ".zip")
        name_path = os.path.join(tmpdir, token + ".name")
        if not os.path.isfile(zip_path):
            self._json_response(404, {"error": "bundle no encontrado o expirado"})
            return
        filename = "bnx_export.zip"
        try:
            if os.path.isfile(name_path):
                filename = open(name_path, encoding="utf-8").read().strip() or filename
        except OSError:
            pass
        size = os.path.getsize(zip_path)
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(size))
        self.end_headers()
        # Enviar en bloques (streaming), con reintento ante buffer lleno (macOS).
        import time as _t
        try:
            with open(zip_path, "rb") as fh:
                chunk = 1 << 20
                while True:
                    data = fh.read(chunk)
                    if not data:
                        break
                    sent = 0
                    view = memoryview(data)
                    while sent < len(view):
                        try:
                            self.wfile.write(view[sent:])
                            sent = len(view)
                        except BlockingIOError:
                            _t.sleep(0.01)
                        except OSError as e:
                            if getattr(e, "errno", None) in (55, 11, 35):
                                _t.sleep(0.01); continue
                            raise
        finally:
            # Limpieza: el bundle es de un solo uso.
            for p in (zip_path, name_path):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def _capture_output_datasets(self, job_code, input_datasets):
        """Ejecuta el job sobre los datos de entrada sinteticos y devuelve los
        datasets de SALIDA (resultado real) con su CSV, para empaquetarlos en el
        bundle. Devuelve [] si la ejecucion falla o no hay PySpark local."""
        try:
            from src.test_runner import run_pyspark_test
        except Exception:
            return []
        try:
            result = run_pyspark_test(job_code, input_datasets, timeout=180)
        except Exception:
            import traceback
            traceback.print_exc()
            return []
        if not result or not result.get("ok"):
            # La ejecucion fallo: el bundle se entrega solo con datos de entrada.
            return []
        outputs = []
        # 'downloads' trae {name, path} de cada CSV escrito por los SINKs. Leemos
        # su contenido para embeberlo en data/output del data_bundle.
        for dl in (result.get("downloads") or []):
            path = dl.get("path")
            name = dl.get("name") or ""
            if not path or not os.path.isfile(path):
                continue
            # Excluir el reporte de texto (no es un dataset de salida).
            if name.lower().startswith("reporte_") or path.lower().endswith(".txt"):
                continue
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    content = fh.read()
            except OSError:
                continue
            # Derivar nombre de nodo (sin extension) y conteo de columnas/filas.
            node = os.path.splitext(os.path.basename(path))[0]
            lines = [ln for ln in content.splitlines() if ln.strip() != ""]
            n_cols = len(lines[0].split(",")) if lines else 0
            n_rows = max(len(lines) - 1, 0)  # menos el header
            outputs.append({
                "node": node,
                "node_type": "SINK",
                "io": "output",
                "format": "csv",
                "content": content,
                "columns": n_cols,
                "rows": n_rows,
            })
        return outputs

    def _synthetic_datasets_for_graph(self, mp_content, xfr_content, dml_content):
        """Infiere el esquema del grafo y genera datasets sinteticos por nodo.

        Reutiliza la misma logica que /datagen (infer_schema_from_graph +
        build_synthetic_data). Devuelve la lista de datasets (con 'content' CSV).
        """
        mp_path = self._save_temp(mp_content, ".mp")
        xfr_path = self._save_temp(xfr_content, ".xfr") if xfr_content else None
        dml_path = self._save_temp(dml_content, ".dml") if dml_content else None
        try:
            ast = parse_project(mp_path)
            xfr_rules = parse_xfr(xfr_path) if xfr_path else {}
            xfr_rules = self._prepare_xfr_rules(xfr_rules, ast, mp_path)
            dml_data = parse_dml(dml_path) if dml_path else {}
            dml_schema = dml_data.get("schema", {})
            schema = infer_schema_from_graph(ast, xfr_rules, dml_schema)
            datasets = []
            seen_nodes = set()
            for node_schema in schema:
                # Datos de prueba = solo las SOURCE reales (nodos raiz que LEEN datos).
                # infer_schema_from_graph marca el esquema de entrada de TODOS los
                # nodos (io=input), pero los transforms intermedios los calcula el
                # job; incluirlos como CSV seria ruido. Nos quedamos con node_type
                # SOURCE y su esquema de entrada, evitando duplicar por nodo.
                if node_schema.get("node_type") != "SOURCE":
                    continue
                if node_schema.get("io") not in (None, "input"):
                    continue
                nkey = str(node_schema.get("node", "")).lower()
                if nkey in seen_nodes:
                    continue
                seen_nodes.add(nkey)
                if not node_schema.get("columns"):
                    continue
                gen = build_synthetic_data(node_schema["columns"], n_rows=10, fmt="csv")
                datasets.append({
                    "node": node_schema["node"],
                    "node_type": node_schema.get("node_type"),
                    "io": node_schema.get("io", "input"),
                    "format": gen["format"],
                    "content": gen["content"],
                    "columns": gen["columns"],
                    "rows": gen["rows"],
                })
            return datasets
        finally:
            try:
                os.unlink(mp_path)
            except OSError:
                pass
            if xfr_path:
                try:
                    os.unlink(xfr_path)
                except OSError:
                    pass
            if dml_path:
                try:
                    os.unlink(dml_path)
                except OSError:
                    pass

    def _handle_datagen(self):
        """Genera datos sintéticos redactados.

        Acepta JSON con dos modos:
        1. Desde grafo:  {"mp": "...", "xfr": "...", "dml": "...",
                          "n_rows": 10, "format": "csv"|"json"}
           → infiere el esquema por nodo y genera datos para cada nodo con columnas.
        2. Manual:       {"columns": [{"name","type","pii"?}, ...],
                          "n_rows": 10, "format": "csv"|"json"}
           → genera datos directamente para el esquema provisto.

        Respuesta:
        {
          "schema": [{"node","node_type","columns":[{"name","type","pii"}]}],
          "datasets": [{"node","format","content","columns","rows"}],
          "mode": "graph"|"manual"
        }
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

        try:
            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._json_response(400, {"error": "Invalid JSON body"})
                return

            n_rows = int(data.get("n_rows", 10))
            n_rows = max(1, min(n_rows, 10000))  # límite de seguridad
            fmt = data.get("format", "csv")
            seed = data.get("seed")
            delimiter = data.get("delimiter", ",")

            # --- MODO MANUAL: columnas provistas directamente ---
            manual_columns = data.get("columns")
            if manual_columns:
                gen = build_synthetic_data(
                    manual_columns, n_rows=n_rows, fmt=fmt, seed=seed, delimiter=delimiter
                )
                manual_io = data.get("io", "output")
                self._json_response(200, {
                    "mode": "manual",
                    "schema": [{
                        "node": data.get("node_name", "manual"),
                        "node_type": "MANUAL",
                        "io": manual_io,
                        "columns": gen["columns"],
                    }],
                    "datasets": [{
                        "node": data.get("node_name", "manual"),
                        "node_type": "MANUAL",
                        "io": manual_io,
                        "format": gen["format"],
                        "content": gen["content"],
                        "columns": gen["columns"],
                        "rows": gen["rows"],
                    }],
                })
                return

            # --- MODO PYSPARK: inferir esquema desde CODIGO PySpark (py2spark) ---
            # Cuando el job viene de la seccion Py->Spark (no de un grafo .mp),
            # inferimos las columnas de entrada analizando el codigo y generamos
            # datos sinteticos por cada fuente de lectura. Asi Data Redactada
            # funciona igual para un PySpark que para un grafo.
            pyspark_code = data.get("pyspark_code", "") or data.get("code", "")
            if pyspark_code and not data.get("mp"):
                schema = py2spark_infer_schema(pyspark_code)
                # Si el codigo usa MLlib (pyspark.ml), generamos MAS filas: los
                # estimadores (StandardScaler, RandomForest, etc.) necesitan un
                # minimo de datos para no fallar con 'empty dataset'/'Nothing added
                # to summarizer'. Con 10 filas y filtros/casts el dataset se vacia.
                ml_rows = n_rows
                if "pyspark.ml" in pyspark_code and n_rows < 100:
                    ml_rows = 100
                datasets = []
                for node_schema in schema:
                    gen = build_synthetic_data(
                        node_schema["columns"], n_rows=ml_rows, fmt=fmt,
                        seed=seed, delimiter=delimiter,
                    )
                    datasets.append({
                        "node": node_schema["node"],
                        "node_type": node_schema.get("node_type", "SOURCE"),
                        "io": node_schema.get("io", "input"),
                        "format": gen["format"],
                        "content": gen["content"],
                        "columns": gen["columns"],
                        "rows": gen["rows"],
                    })
                resp = {"mode": "pyspark", "schema": schema, "datasets": datasets}
                if not datasets:
                    resp["message"] = (
                        "No se detectaron fuentes de lectura (spark.read.*) en el codigo. "
                        "Usa el modo Manual para definir el esquema de entrada."
                    )
                self._json_response(200, resp)
                return

            # --- MODO GRAFO: inferir esquema del grafo ---
            mp_content = data.get("mp", "")
            if not mp_content:
                self._json_response(400, {
                    "error": "Provide either 'columns' (manual), 'mp' (graph) or 'pyspark_code'"
                })
                return

            xfr_content = data.get("xfr", "")
            dml_content = data.get("dml", "")

            mp_path = self._save_temp(mp_content, ".mp")
            xfr_path = self._save_temp(xfr_content, ".xfr") if xfr_content else None
            dml_path = self._save_temp(dml_content, ".dml") if dml_content else None

            try:
                ast = parse_project(mp_path)
                xfr_rules = parse_xfr(xfr_path) if xfr_path else {}
                # Desempaquetar reglas especiales (igual que en /compile)
                xfr_rules = self._prepare_xfr_rules(xfr_rules, ast, mp_path)
                dml_data = parse_dml(dml_path) if dml_path else {}
                dml_schema = dml_data.get("schema", {})

                schema = infer_schema_from_graph(ast, xfr_rules, dml_schema)

                # Filtrar solo nodos objetivo (opcional): por defecto todos con columnas
                target_node = data.get("target_node")
                if target_node:
                    schema = [s for s in schema
                              if s["node"].lower() == target_node.lower()]

                datasets = []
                for node_schema in schema:
                    gen = build_synthetic_data(
                        node_schema["columns"], n_rows=n_rows, fmt=fmt,
                        seed=seed, delimiter=delimiter,
                    )
                    datasets.append({
                        "node": node_schema["node"],
                        "node_type": node_schema.get("node_type"),
                        "io": node_schema.get("io", "output"),
                        "format": gen["format"],
                        "content": gen["content"],
                        "columns": gen["columns"],
                        "rows": gen["rows"],
                    })

                resp = {
                    "mode": "graph",
                    "schema": schema,
                    "datasets": datasets,
                }
                if not datasets:
                    resp["message"] = (
                        "No se pudo inferir el esquema de ningun nodo. "
                        "Este grafo no incluye definiciones de campos (.dml o transformaciones "
                        "con columnas). Usa el modo Manual para definir el esquema, "
                        "o adjunta un .dml/.xfr con los campos."
                    )
                self._json_response(200, resp)
            finally:
                os.unlink(mp_path)
                if xfr_path:
                    os.unlink(xfr_path)
                if dml_path:
                    os.unlink(dml_path)

        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _prepare_xfr_rules(self, xfr_rules, ast, mp_path):
        """Desempaqueta _multi_xfr / _raw_dml / _global_dml_fields y aplica
        embedded transforms, igual que /compile, para que la inferencia de
        esquema vea las mismas reglas que el codegen."""
        if "_multi_xfr" in xfr_rules:
            multi = xfr_rules.pop("_multi_xfr")
            transform_nodes = [n for n in ast.get("nodes", [])
                               if n["type"].upper() == "TRANSFORM"]
            from main import _assign_multi_xfr
            _assign_multi_xfr(multi, transform_nodes, xfr_rules)
        elif "_raw_dml" in xfr_rules:
            raw_rule = xfr_rules.pop("_raw_dml")
            if raw_rule.get("dml_fields"):
                xfr_rules["_global_dml_fields"] = raw_rule["dml_fields"]
            else:
                xfr_rules["_global_raw_dml"] = raw_rule

        if "_global_dml_fields" in xfr_rules:
            dml_fields_list = xfr_rules.pop("_global_dml_fields")
            for nd in ast.get("nodes", []):
                if nd["type"].upper() == "TRANSFORM":
                    nid = nd["id"].lower()
                    if nid not in xfr_rules:
                        xfr_rules[nid] = {"dml_fields": dml_fields_list}
                        break

        # Embedded transforms (GDE)
        try:
            from main import _extract_embedded_transforms, _apply_embedded_transforms
            with open(mp_path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read().replace('\x00', '')
            embedded = _extract_embedded_transforms(raw)
            if (embedded.get("transforms") or embedded.get("keys")
                    or embedded.get("keys_by_vertex") or embedded.get("filters")
                    or embedded.get("filters_by_vertex") or embedded.get("keeps")
                    or embedded.get("record_by_vertex")):
                node_map = {}
                for nd in ast.get("nodes", []):
                    vid = nd.get("vertex_id", nd["id"])
                    node_map[vid] = {
                        "name": nd["id"],
                        "comp_type": nd.get("name", nd["id"]),
                        "proto_type": nd.get("type", "TRANSFORM"),
                        "is_sort": nd.get("is_sort", False),
                    }
                _apply_embedded_transforms(node_map, embedded, xfr_rules)
        except Exception as e:
            print(f"  [datagen] embedded transforms skipped: {e}")

        return xfr_rules

    def _compile_graph(self, mp_content, xfr_content="", dml_content="",
                       pset_content="", target="glue", mp_filename=""):
        """Genera el codigo (PySpark/Glue/Flink/Python) desde el grafo Ab Initio.

        Reune todo el pipeline grafo->codigo (parseo .mp/.xfr/.dml/.pset, embedded
        transforms, resolucion de paths, validacion y generacion). Devuelve un dict
        con: code, nodes, edges, errors, warnings, accuracy, graph_name, description,
        extractor_code, params. Reutilizable tanto por /compile como por /runtest/graph
        (asi la prueba SIEMPRE usa codigo recien generado, no el que este en pantalla).
        """
        mp_path = xfr_path = dml_path = None
        try:
            # Save to temp files
            mp_path = self._save_temp(mp_content, ".mp")
            xfr_path = self._save_temp(xfr_content, ".xfr") if xfr_content else None
            dml_path = self._save_temp(dml_content, ".dml") if dml_content else None

            # Parse
            ast = parse_project(mp_path)
            dag = build_dag(ast)
            xfr_rules = parse_xfr(xfr_path) if xfr_path else {}
            
            # Parse PSET and merge into abinitio_params
            pset_params = {}
            if pset_content:
                pset_path_tmp = self._save_temp(pset_content, ".pset")
                try:
                    pset_params = parse_pset(pset_path_tmp)
                    # Merge pset params into ast abinitio_params
                    if "abinitio_params" not in ast:
                        ast["abinitio_params"] = {}
                    ast["abinitio_params"].update(pset_params)
                    print(f"  [pset] Loaded {len(pset_params)} parameters from .pset: {list(pset_params.keys())[:20]}")
                except Exception as e:
                    print(f"  [pset] Warning: could not parse pset: {e}")
                finally:
                    os.unlink(pset_path_tmp)
            # Remove placeholder entries and handle raw DML
            if "_multi_xfr" in xfr_rules:
                multi = xfr_rules.pop("_multi_xfr")
                transform_nodes = [n for n in ast.get("nodes", []) if n["type"].upper() == "TRANSFORM"]
                from main import _assign_multi_xfr
                _assign_multi_xfr(multi, transform_nodes, xfr_rules)
            elif "_raw_dml" in xfr_rules:
                raw_rule = xfr_rules.pop("_raw_dml")
                if raw_rule.get("dml_fields"):
                    xfr_rules["_global_dml_fields"] = raw_rule["dml_fields"]
                else:
                    xfr_rules["_global_raw_dml"] = raw_rule
            xfr_rules = {k: v for k, v in xfr_rules.items()
                         if not (v.get("select") == "*" and v.get("where") is None and len(v) == 2)}
            
            # Apply _global_dml_fields to first TRANSFORM without rules
            if "_global_dml_fields" in xfr_rules:
                dml_fields_list = xfr_rules.pop("_global_dml_fields")
                for nd in ast.get("nodes", []):
                    if nd["type"].upper() == "TRANSFORM":
                        nid = nd["id"].lower()
                        if nid not in xfr_rules:
                            xfr_rules[nid] = {"dml_fields": dml_fields_list}
                            break
            dml_data = parse_dml(dml_path) if dml_path else {}
            dml_schema = dml_data.get("schema", {})

            # Extract embedded transforms from GDE format
            from main import _extract_embedded_transforms, _apply_embedded_transforms
            with open(mp_path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read().replace('\x00', '')
            embedded = _extract_embedded_transforms(raw)
            if embedded["transforms"] or embedded["keys"] or embedded.get("keys_by_vertex") or embedded["filters"] or embedded.get("filters_by_vertex") or embedded.get("keeps"):
                node_map = {}
                for nd in ast.get("nodes", []):
                    vid = nd.get("vertex_id", nd["id"])
                    node_map[vid] = {
                        "name": nd["id"],
                        "comp_type": nd.get("name", nd["id"]),
                        "proto_type": nd.get("type", "TRANSFORM"),
                        "is_sort": nd.get("is_sort", False),
                    }
                _apply_embedded_transforms(node_map, embedded, xfr_rules)

            # Apply data_path from GDE nodes to xfr_rules (SOURCE/SINK path resolution)
            for nd in ast.get("nodes", []):
                if "data_path" in nd:
                    ntype = nd["type"].upper()
                    nid_lower = nd["id"].lower()
                    # Clean the path: extract just the filename/relative part
                    raw_path = nd["data_path"]
                    # Remove system prefixes that shouldn't be in S3 paths
                    clean = raw_path
                    clean = re.sub(r'^file:', '', clean)
                    # Remove unresolved $VAR and $\{VAR\} references (system dirs like AI_SERIAL)
                    clean = re.sub(r'\$\\?\{?\w+\\?\}?/', '', clean)
                    # Normalize double slashes
                    clean = re.sub(r'/+', '/', clean)
                    # Strip leading slash
                    clean = clean.lstrip('/')
                    if not clean:
                        clean = nid_lower
                    if ntype == "SOURCE":
                        if nid_lower not in xfr_rules:
                            xfr_rules[nid_lower] = {}
                        xfr_rules[nid_lower]["path"] = clean  # relative path, codegen adds PARAMS.BASE_PATH
                        xfr_rules[nid_lower]["path_resolved"] = True
                    elif ntype == "SINK":
                        if nid_lower not in xfr_rules:
                            xfr_rules[nid_lower] = {}
                        xfr_rules[nid_lower]["path"] = clean
                        xfr_rules[nid_lower]["path_resolved"] = True

            # Propagar db_source de nodos colapsados (Read_Hive_Table -> SOURCE Hive,
            # Output_Table -> SINK Oracle) a xfr_rules para que el codegen genere una
            # lectura/escritura de tabla real en vez de parquet fantasma. En la
            # prueba local el harness intercepta spark.read.table(...) igual que
            # cualquier otra lectura y le inyecta el dataset sintetico por nombre.
            _graph_params = ast.get("abinitio_params", {}) or {}

            def _resolve_vars(val):
                # Resuelve ${VAR} y $VAR contra los params del grafo. Si no se
                # puede resolver, deja el nombre de variable limpio (sin ${})
                # para que el codigo generado sea legible y editable.
                if not val:
                    return val
                # Limpiar escapes Ab Initio ($\{VAR\} -> ${VAR}) primero, si no
                # los backslashes rompen el literal Python generado.
                val = val.replace("\\{", "{").replace("\\}", "}").replace("\\$", "$")
                def _sub(m):
                    # Solo sustituir si el param existe, tiene valor no vacio y NO
                    # es un script/expresion (bash $( ), backticks, PDL $[ ],
                    # multilinea). En esos casos dejar ${VAR} para que el runtime/
                    # usuario lo resuelva; sustituirlo generaria codigo corrupto.
                    v = _graph_params.get(m.group(1))
                    if not v:
                        return m.group(0)
                    if any(tok in v for tok in ('$(', '`', '$[', '\n')) or '[[' in v:
                        return m.group(0)
                    return v
                out = re.sub(r'\$\{(\w+)\}', _sub, val)
                out = re.sub(r'\$(\w+)', _sub, out)
                return out

            for nd in ast.get("nodes", []):
                db = nd.get("db_source")
                if not db:
                    continue
                ntype = nd["type"].upper()
                nid_lower = nd["id"].lower()
                if nid_lower not in xfr_rules:
                    xfr_rules[nid_lower] = {}
                # El nombre de tabla puede venir como 'table' (subgrafos Hive/
                # Oracle colapsados) o como 'query' (XXGtvertex: table_spec).
                table = _resolve_vars(db.get("table") or db.get("query"))
                if ntype == "SOURCE":
                    xfr_rules[nid_lower]["source_type"] = "hive" if db.get("dbms") == "hive" else "jdbc"
                    if table:
                        xfr_rules[nid_lower]["table"] = table
                    if db.get("database"):
                        xfr_rules[nid_lower]["database"] = _resolve_vars(db["database"])
                    if db.get("filter"):
                        xfr_rules[nid_lower]["source_filter"] = _resolve_vars(db["filter"])
                elif ntype == "SINK":
                    xfr_rules[nid_lower]["sink_type"] = "jdbc"
                    xfr_rules[nid_lower]["dbms"] = db.get("dbms", "oracle")
                    if table:
                        xfr_rules[nid_lower]["table"] = table

            # Detect missing external .xfr references and add warnings
            missing_xfr = []
            with open(mp_path, "r", encoding="utf-8", errors="replace") as f_mp:
                mp_raw = f_mp.read().replace('\x00', '')
            for m in re.finditer(r'XXparameter\|transform\d*\|\$([^|]+\.xfr)\|', mp_raw):
                xfr_ref = m.group(1)
                # Check if any xfr content was provided that might cover this
                if not xfr_content:
                    missing_xfr.append(xfr_ref)
            # Deduplicate
            missing_xfr = list(dict.fromkeys(missing_xfr))

            # Validate
            errors, warnings = validate(dag, xfr_rules, dml_schema)
            
            # Add missing xfr warnings
            if missing_xfr and not xfr_content:
                for xf in missing_xfr[:5]:
                    warnings.insert(0, f"⚠️ XFR externo no proporcionado: {xf}")
                if len(missing_xfr) > 5:
                    warnings.insert(0, f"⚠️ {len(missing_xfr)} archivos .xfr externos referenciados — sube los .xfr para generar transforms completos")

            # Generate code
            code = ""
            blocking = [e for e in errors if "no parent nod" not in e and "nothing to write" not in e and "has no parent" not in e and "needs 2 parents" not in e]
            if blocking:
                print(f"  [!] Blocking errors: {blocking[:3]}")
            if not blocking:
                out_path = self._save_temp("", ".py")
                # Parametros para la clase PARAMS: graph params del .mp (abinitio_params)
                # con el pset mergeado encima (ya se hizo el .update mas arriba).
                all_params_for_codegen = dict(ast.get("abinitio_params", {}))
                print(f"  [params] {len(all_params_for_codegen)} params para PARAMS: {list(all_params_for_codegen.keys())[:20]}")
                if target == "spark":
                    generate_spark(dag, out_path, xfr_rules, pset_params=all_params_for_codegen)
                elif target == "flink":
                    generate_flink(dag, out_path, xfr_rules)
                elif target == "python":
                    from main import _generate_pandas
                    _generate_pandas(dag, out_path, xfr_rules)
                else:
                    generate_glue(dag, out_path, xfr_rules, pset_params=all_params_for_codegen)
                with open(out_path, "r", encoding="utf-8", errors="replace") as f:
                    code = f.read()
                os.unlink(out_path)

            # Accuracy
            acc = compute_accuracy(dag, xfr_rules, dml_schema)

            # Build response
            nodes = []
            node_ids = set()
            for node in dag.execution_order:
                # Adjuntar la regla XFR del nodo (si existe) para que la GUI pueda
                # mostrar el detalle y derivar el LINAJE DE COLUMNAS (out.col <-
                # in.col). Las reglas se indexan por id en minusculas.
                _rule = (xfr_rules.get(node.id.lower())
                         or xfr_rules.get((node.name or "").lower())
                         or {})
                nodes.append({
                    "id": node.id, "name": node.name, "type": node.type,
                    "parents": node.parents, "children": node.children,
                    "rule": _rule,
                })
                node_ids.add(node.id)
            # Filter edges: only include edges where both endpoints exist as nodes
            all_edges = ast.get("edges", [])
            edges = [{"from": e["from"], "to": e["to"]} for e in all_edges
                     if e["from"] in node_ids and e["to"] in node_ids]
            print(f"  [resp] Returning {len(nodes)} nodes, {len(edges)} edges (from {len(all_edges)} raw)")
            if len(edges) != len(all_edges):
                bad = [e for e in all_edges if e["from"] not in node_ids or e["to"] not in node_ids]
                for b in bad[:5]:
                    print(f"  [resp] DROPPED edge: {b['from']} -> {b['to']}")

            # Detect DB sources → generate extractor program
            db_nodes = [n for n in ast.get("nodes", []) if n.get("db_source")]
            extractor_code = ""
            if db_nodes:
                from datetime import datetime
                ext_lines = []
                ext_lines.append(f'"""\n[*] BNX EXTRACTOR — Database to S3\nGenerated at: {datetime.now()}\nThis program extracts data from DB sources and lands it in S3.\nRun this BEFORE the transform job.\n"""\n')
                ext_lines.append("import boto3")
                ext_lines.append("from pyspark.sql import SparkSession\n")
                ext_lines.append("spark = SparkSession.builder.appName('BNX_Extractor').getOrCreate()\n")
                ext_lines.append('print("[*] BNX Extractor Started")\n')
                ext_lines.append("# " + "=" * 50)
                ext_lines.append("# CONFIGURE: Update connection details below")
                ext_lines.append("# " + "=" * 50)
                ext_lines.append('JDBC_URL = "jdbc:teradata://YOUR_HOST/DATABASE=YOUR_DB"')
                ext_lines.append('JDBC_USER = "YOUR_USER"  # Use AWS Secrets Manager in production')
                ext_lines.append('JDBC_PASSWORD = "YOUR_PASSWORD"  # Use AWS Secrets Manager in production')
                ext_lines.append(f'S3_LANDING = "s3://datalake-bnx-scripts-dev/landing/"\n')
                
                for db_node in db_nodes:
                    name = db_node["id"]
                    db = db_node["db_source"]
                    dbms = db.get("dbms", "unknown")
                    query = db.get("query", f"SELECT * FROM {name}")
                    safe_name = name.lower()
                    
                    ext_lines.append(f'# [{dbms.upper()}] {name}')
                    ext_lines.append(f'{safe_name}_df = spark.read.format("jdbc") \\')
                    ext_lines.append(f'    .option("url", JDBC_URL) \\')
                    ext_lines.append(f'    .option("user", JDBC_USER) \\')
                    ext_lines.append(f'    .option("password", JDBC_PASSWORD) \\')
                    ext_lines.append(f'    .option("query", """{query}""") \\')
                    ext_lines.append(f'    .load()')
                    ext_lines.append(f'{safe_name}_df.write.mode("overwrite").parquet(f"{{S3_LANDING}}{safe_name}/")')
                    ext_lines.append(f'print(f"[>] Extracted {{name}}: {{{safe_name}_df.count()}} rows")\n')
                
                ext_lines.append('print("[ok] BNX Extractor Finished")')
                extractor_code = "\n".join(ext_lines)

            # Nombre del grafo. Orden de preferencia:
            #  1) AI_JOBNAME / PLAN_NAME (params, cuando el .mp los declara).
            #  2) Nombre del archivo .mp subido (sin extension) — fallback fiable:
            #     los grafos GDE no siempre traen AI_JOBNAME y el nombre serializado
            #     internamente es inconsistente (a veces es un subgrafo).
            graph_params = ast.get("abinitio_params", {})
            graph_name = graph_params.get("AI_JOBNAME", "") or graph_params.get("PLAN_NAME", "") or ""
            if not graph_name and mp_filename:
                import os as _os
                graph_name = _os.path.splitext(_os.path.basename(mp_filename))[0]

            # Descripcion en lenguaje natural del grafo (determinística) a partir
            # del orden de ejecucion del DAG. reads/writes van vacios porque en el
            # Compiler aun no se ejecuto con datos (solo describimos la estructura).
            desc_steps = [{"type": n.type.upper(), "name": n.name} for n in dag.execution_order]
            graph_description = _describe_graph(desc_steps, [], [], job_name=(graph_name or "grafo"))

            # --- Truncado para la GUI ---------------------------------------
            # Grafos enormes (decenas de miles de nodos) cuelgan el navegador al
            # intentar serializar/persistir/dibujar. Limitamos los nodos y aristas
            # ENVIADOS a la GUI. El codigo (`code`) va SIEMPRE completo e intacto;
            # esto solo afecta la visualizacion del DAG.
            GUI_NODE_LIMIT = 500
            total_nodes = len(nodes)
            total_edges = len(edges)
            nodes_truncated = total_nodes > GUI_NODE_LIMIT
            if nodes_truncated:
                kept_nodes = nodes[:GUI_NODE_LIMIT]
                kept_ids = {n["id"] for n in kept_nodes}
                kept_edges = [e for e in edges
                              if e["from"] in kept_ids and e["to"] in kept_ids]
                print(f"  [resp] TRUNCADO para GUI: {len(kept_nodes)}/{total_nodes} nodos, "
                      f"{len(kept_edges)}/{total_edges} aristas (codigo completo intacto)")
                nodes = kept_nodes
                edges = kept_edges

            # Truncar el CODIGO enviado a la GUI si es gigantesco (grafos de
            # decenas de miles de nodos generan MB de PySpark que congelan el
            # navegador al renderizar). Se envia un prefijo + aviso; la descarga
            # (y el envio a AWS / prueba local) usan el codigo COMPLETO desde el
            # backend, no esta version recortada de visualizacion.
            # 200 KB (~5000 lineas): tamaño que un <pre> renderiza sin colgar el
            # navegador. El codigo COMPLETO se descarga por token
            # (code_download_url); esta version recortada es solo para la vista.
            CODE_GUI_LIMIT = 200_000
            code_full_bytes = len(code or "")
            code_truncated = code_full_bytes > CODE_GUI_LIMIT
            code_for_gui = code
            code_download_url = None
            if code_truncated:
                # Guardar el codigo COMPLETO en disco con un token para que la GUI
                # lo descargue por GET (streaming), ya que no viaja entero en el JSON.
                try:
                    import uuid as _uuid
                    _tok = _uuid.uuid4().hex
                    _dir = os.path.join(tempfile.gettempdir(), "bnx_code_full")
                    os.makedirs(_dir, exist_ok=True)
                    _fp = os.path.join(_dir, _tok + ".py")
                    with open(_fp, "w", encoding="utf-8") as _f:
                        _f.write(code or "")
                    code_download_url = f"/code/download?token={_tok}"
                except Exception as _e:
                    print(f"  [resp] no se pudo preparar descarga de codigo completo: {_e}")
                _cut = (code or "")[:CODE_GUI_LIMIT]
                code_for_gui = (_cut +
                    f"\n\n# ... [CÓDIGO TRUNCADO PARA VISUALIZACIÓN] ...\n"
                    f"# El job completo tiene {code_full_bytes:,} bytes "
                    f"(~{(code or '').count(chr(10)) + 1:,} líneas).\n"
                    f"# Usa 📥 Descargar código para obtener el archivo COMPLETO.\n")

            # Acotar listas/textos que explotan en grafos enormes: miles de
            # warnings y una descripcion que lista decenas de miles de pasos
            # inflan el JSON y congelan el navegador.
            WARN_LIMIT = 300
            warnings_total = len(warnings)
            if warnings_total > WARN_LIMIT:
                warnings = (warnings[:WARN_LIMIT] +
                            [f"... y {warnings_total - WARN_LIMIT} advertencia(s) mas "
                             f"(ocultas para no sobrecargar la vista)."])
            desc_for_gui = graph_description or ""
            if len(desc_for_gui) > 20_000:
                desc_for_gui = desc_for_gui[:20_000] + "\n… (descripción truncada para la vista)"

            return {
                "nodes": nodes,
                "edges": edges,
                "nodes_truncated": nodes_truncated,
                "total_nodes": total_nodes,
                "total_edges": total_edges,
                "errors": errors,
                "warnings": warnings,
                "warnings_total": warnings_total,
                "code": code_for_gui,
                "code_truncated": code_truncated,
                "code_full_bytes": code_full_bytes,
                "code_download_url": code_download_url,
                "extractor_code": extractor_code,
                "has_db_sources": bool(db_nodes),
                "db_sources_count": len(db_nodes),
                "accuracy": acc,
                "graph_name": graph_name,
                "description": desc_for_gui,
                "params": {k: v for k, v in list(ast.get("abinitio_params", {}).items())[:20]},
                # Esquema de columnas por SOURCE (del .dml). Base del linaje de
                # columnas en la GUI: permite trazar out.col -> source.col.
                "dml_schema": dml_schema,
            }
        finally:
            # Cleanup temp files
            try:
                os.unlink(mp_path)
            except OSError:
                pass
            if xfr_path:
                try:
                    os.unlink(xfr_path)
                except OSError:
                    pass
            if dml_path:
                try:
                    os.unlink(dml_path)
                except OSError:
                    pass

    def _parse_compile_request(self, body, content_type):
        """Extrae mp/xfr/dml/pset/target de un request (multipart o JSON).

        Devuelve (mp_content, xfr_content, dml_content, pset_content, target) o
        lanza ValueError con un mensaje si el request es invalido / falta el .mp.
        """
        mp_content = ""
        xfr_content = ""
        dml_content = ""
        pset_content = ""
        target = "glue"
        mp_filename = ""

        if "multipart/form-data" in content_type:
            fields, file_parts = parse_multipart(body, content_type)
            target = fields.get("target", "glue")
            # Nombre del archivo .mp subido (fallback fiable para el nombre del
            # grafo cuando el .mp no trae AI_JOBNAME/PLAN_NAME).
            mp_filename = fields.get("mp_filename", "") or ""
            if "mp" in file_parts:
                mp_content = file_parts["mp"]  # keep as bytes for GDE
            elif "mp" in fields:
                mp_content = fields["mp"]
            if "xfr" in file_parts:
                xfr_content = file_parts["xfr"].decode("utf-8", errors="replace")
            elif "xfr" in fields:
                xfr_content = fields["xfr"]
            if "dml" in file_parts:
                dml_content = file_parts["dml"].decode("utf-8", errors="replace")
            elif "dml" in fields:
                dml_content = fields["dml"]
            if "pset" in file_parts:
                pset_content = file_parts["pset"].decode("utf-8", errors="replace")
            elif "pset" in fields:
                pset_content = fields["pset"]
        else:
            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ValueError("Invalid request format")
            mp_content = data.get("mp", "")
            xfr_content = data.get("xfr", "")
            dml_content = data.get("dml", "")
            pset_content = data.get("pset", "")
            target = data.get("target", "glue")
            mp_filename = data.get("mp_filename", "") or data.get("filename", "") or ""

        # Soporte COBOL/ALGOL: si no vino un .mp pero si codigo fuente COBOL o
        # ALGOL, lo convertimos al grafo COMPLETO aqui (sin truncar). Asi los
        # endpoints que consumen mp/xfr/dml (p.ej. /export/bundle) funcionan
        # directo con un COBOL enorme sin depender de la version recortada que
        # viaja a la GUI.
        if not mp_content:
            cobol_src = ""
            algol_src = ""
            if "multipart/form-data" in content_type:
                if "cobol" in file_parts:
                    _fn = fields.get("cobol_filename", "") or mp_filename or ""
                    cobol_src = extract_source_from_bytes(file_parts["cobol"], prefer_name=_fn)
                elif "cobol" in fields:
                    cobol_src = fields["cobol"]
                if "algol" in file_parts:
                    _fn = fields.get("algol_filename", "") or mp_filename or ""
                    algol_src = extract_source_from_bytes(file_parts["algol"], prefer_name=_fn)
                elif "algol" in fields:
                    algol_src = fields["algol"]
            else:
                cobol_src = data.get("cobol", "") or ""
                algol_src = data.get("algol", "") or ""
            if cobol_src.strip():
                tmp_path = self._save_temp(cobol_src, ".cbl")
                try:
                    graph = cobol_to_graph(parse_cobol(tmp_path))
                finally:
                    os.unlink(tmp_path)
                return (graph["mp"], graph["xfr"], graph["dml"], "",
                        target if target != "glue" else "spark", mp_filename or "cobol_job")
            if algol_src.strip():
                tmp_path = self._save_temp(algol_src, ".alg")
                try:
                    graph = algol_to_graph(parse_algol(tmp_path))
                finally:
                    os.unlink(tmp_path)
                return (graph["mp"], graph["xfr"], graph["dml"], "",
                        target if target != "glue" else "spark", mp_filename or "algol_job")

        if not mp_content:
            raise ValueError("mp file is required")
        return mp_content, xfr_content, dml_content, pset_content, target, mp_filename

    def _handle_optimize(self):
        """Optimiza el PySpark por REGLAS (sin IA) para mejorar performance.

        Body JSON:
          {"code": "<pyspark>"}                      # optimiza el codigo recibido
          {"mp": "...", "xfr": "...", ...}           # regenera fresco y optimiza
        Respuesta:
          {"ok": true, "code": <optimizado>, "original_code": <base>,
           "changes": [...], "total_changes": N, "summary": {...},
           "original_lines": N, "optimized_lines": N}
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return

        code = data.get("code", "")
        # Si viene el grafo, regeneramos PySpark fresco (target spark) antes de optimizar.
        mp_content = data.get("mp", "")
        if mp_content.strip():
            try:
                compiled = self._compile_graph(
                    mp_content, data.get("xfr", ""), data.get("dml", ""),
                    data.get("pset", ""), target="spark",
                )
                fresh = compiled.get("code", "")
                if fresh.strip():
                    code = fresh
            except Exception as e:
                print(f"  [optimize] no se pudo regenerar desde grafo: {e}")

        if not code.strip():
            self._json_response(400, {"error": "Falta 'code' (PySpark) o 'mp' (grafo)"})
            return
        if "awsglue" in code or "GlueContext" in code:
            self._json_response(400, {
                "error": "La optimizacion de performance aplica al target PySpark. "
                         "Compila con target 'spark'."
            })
            return

        try:
            result = optimize_pyspark(code)
            result["ok"] = True
            result["original_code"] = code
            self._json_response(200, result)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_optimize_compare(self):
        """Corre el PySpark ORIGINAL y el OPTIMIZADO con los MISMOS datos, mide
        tiempos y compara salidas para demostrar la mejora de performance.

        Body JSON:
          {"mp": "...", "xfr": "...", "datasets": [...], "timeout": 180}
          (o {"code": "<pyspark>"} si no se envia el grafo)
        Respuesta:
          {"ok": bool,
           "original": {"seconds","ok","writes":[...]},
           "optimized": {"seconds","ok","writes":[...]},
           "speedup": float,          # original/optimizado (>1 = mas rapido)
           "faster_pct": float,       # % de mejora
           "equivalent": bool,        # mismas salidas (nodos+filas)
           "changes": [...], "total_changes": N, "summary": {...}}
        """
        import time as _time

        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return

        code = data.get("code", "")
        mp_content = data.get("mp", "")
        if mp_content.strip():
            try:
                compiled = self._compile_graph(
                    mp_content, data.get("xfr", ""), data.get("dml", ""),
                    data.get("pset", ""), target="spark",
                )
                fresh = compiled.get("code", "")
                if fresh.strip():
                    code = fresh
            except Exception as e:
                print(f"  [optimize/compare] no se pudo regenerar desde grafo: {e}")

        if not code.strip():
            self._json_response(400, {"error": "Falta 'code' (PySpark) o 'mp' (grafo)"})
            return

        datasets = data.get("datasets", []) or []
        timeout = max(10, min(int(data.get("timeout", 180) or 180), 600))

        # Optimizar. 'opt' (con coalesce) es lo que se reporta/descarga.
        # 'bench_code' (sin coalesce) es lo que se MIDE: el coalesce(1) con volumen
        # alto fuerza 1 particion y ralentiza, distorsionando el benchmark.
        opt = optimize_pyspark(code)
        bench_code = optimize_pyspark(code, include_coalesce=False).get("code", code)

        # --- Simulacion tipo nube: 2 workers (local[2]) + datos amplificados ---
        # Con pocos datos en local[1] las optimizaciones no se notan (domina el
        # overhead de arranque). Amplificamos el volumen y usamos 2 cores para que
        # cache/broadcast/coalesce muestren su efecto, como en un cluster real.
        SIM_MASTER = "local[2]"
        SIM_WORKERS = 2
        TARGET_ROWS = 60000  # volumen objetivo del benchmark
        try:
            base_rows = max(
                (len(json.loads(d.get("content", "[]"))) if isinstance(d.get("content"), str) else len(d.get("content", [])))
                for d in datasets
            ) if datasets else 10
        except Exception:
            base_rows = 10
        base_rows = max(1, base_rows)
        amplify = max(1, min(2000, TARGET_ROWS // base_rows))
        sim_rows = base_rows * amplify

        def _run_timed(src):
            t0 = _time.perf_counter()
            res = run_pyspark_test(src, datasets, timeout=timeout,
                                   job_name=data.get("job_name") or "bnx-compare",
                                   master=SIM_MASTER, amplify=amplify)
            secs = _time.perf_counter() - t0
            return {
                "seconds": round(secs, 2),
                "ok": res.get("ok", False),
                "writes": res.get("writes", []),
                "reads": res.get("reads", []),
                "summary": res.get("summary", ""),
                "stderr_tail": (res.get("stderr", "") or "")[-1200:] if not res.get("ok") else "",
            }

        try:
            original = _run_timed(code)
            optimized = _run_timed(bench_code)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})
            return

        # Equivalencia de salidas: mismos nodos con mismas filas.
        def _writes_map(w):
            return {x.get("var"): x.get("rows") for x in (w or [])}
        equivalent = _writes_map(original["writes"]) == _writes_map(optimized["writes"])

        so, sp = original["seconds"], optimized["seconds"]
        speedup = round(so / sp, 2) if sp > 0 else None
        faster_pct = round((so - sp) / so * 100, 1) if so > 0 else None

        self._json_response(200, {
            "ok": original["ok"] and optimized["ok"],
            "original": original,
            "optimized": optimized,
            "speedup": speedup,
            "faster_pct": faster_pct,
            "equivalent": equivalent,
            "changes": opt.get("changes", []),
            "total_changes": opt.get("total_changes", 0),
            "summary": opt.get("summary", {}),
            "optimized_code": opt.get("code", code),
            # Info de la simulacion tipo nube (para mostrar en la UI).
            "sim_workers": SIM_WORKERS,
            "sim_rows": sim_rows,
            "sim_amplify": amplify,
        })

    def _handle_validate(self):
        """Valida EQUIVALENCIA DE DATOS: corre el PySpark generado con los datos
        de entrada y compara sus salidas contra una REFERENCIA (la que produce
        Ab Initio en produccion). Prueba correctitud semantica, no solo que corra.

        Body JSON:
          {
            "mp": "...", "xfr": "...", "dml": "...", "pset": "...",  # o "code"
            "datasets":  [{"node","io":"input","format","content"|"rows"}],
            "reference": [{"table"|"node","format":"csv"|"json","content"|"rows","columns"?}],
            "timeout": 300
          }
        La referencia tambien puede venir dentro de 'datasets' con io=="expected".

        Respuesta:
          {"ok": bool,                 # la ejecucion corrio sin error
           "equivalent": bool,         # TODAS las salidas coinciden con la referencia
           "score": 0..100,            # promedio de equivalencia por sink
           "total_sinks","equivalent_sinks",
           "tables": [ ... compare_outputs ... ],
           "run": {"writes","reads","summary","stderr_tail"}}
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return

        # 1. Codigo PySpark: regenerar desde el grafo (preferido) o usar 'code'.
        code = data.get("code", "")
        mp_content = data.get("mp", "")
        graph_name = None
        if mp_content.strip():
            try:
                compiled = self._compile_graph(
                    mp_content, data.get("xfr", ""), data.get("dml", ""),
                    data.get("pset", ""), target="spark",
                )
                fresh = compiled.get("code", "")
                if fresh.strip():
                    code = fresh
                    graph_name = compiled.get("graph_name")
            except Exception as e:
                print(f"  [validate] no se pudo regenerar desde grafo: {e}")
        if not code.strip():
            self._json_response(400, {"error": "Falta 'code' (PySpark) o 'mp' (grafo)"})
            return
        if "awsglue" in code or "GlueContext" in code:
            self._json_response(400, {
                "error": "Solo se valida el target PySpark (ejecutable local). "
                         "Compila con target 'spark'."
            })
            return

        # 2. Separar datasets de ENTRADA de la REFERENCIA esperada.
        datasets = data.get("datasets", []) or []
        input_datasets = [d for d in datasets if d.get("io") != "expected"]
        ref_from_datasets = [d for d in datasets if d.get("io") == "expected"]
        reference = (data.get("reference") or []) + ref_from_datasets
        if not reference:
            self._json_response(400, {
                "error": "Falta la referencia. Envia 'reference' (salidas esperadas "
                         "de Ab Initio) o datasets con io=='expected'."
            })
            return

        # 3. Construir el dict de tablas de referencia {nombre: {columns, rows}}.
        expected_tables = {}
        for ref in reference:
            name = ref.get("table") or ref.get("node") or ref.get("name") or "salida"
            rows = ref.get("rows")
            cols = ref.get("columns")
            if rows is None and ref.get("content"):
                if ref.get("format") == "json":
                    try:
                        rows = json.loads(ref["content"])
                        cols = cols or (list(rows[0].keys()) if rows else [])
                    except (json.JSONDecodeError, TypeError):
                        rows = []
                else:
                    cols_read, rows = read_csv_rows(ref["content"])
                    cols = cols or cols_read
            rows = rows or []
            if cols is None:
                cols = list(rows[0].keys()) if rows else []
            expected_tables[name] = {"columns": cols, "rows": rows}

        # 4. Ejecutar el PySpark generado con los datos de entrada.
        timeout = max(10, min(int(data.get("timeout", 300) or 300), 900))
        try:
            run = run_pyspark_test(code, input_datasets, timeout=timeout,
                                   job_name=data.get("job_name") or graph_name)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})
            return

        # 5. Recolectar las salidas reales: los CSV que el harness volco a disco.
        #    (downloads trae {name,path}; el .txt del reporte se ignora.)
        actual_tables = {}
        for dl in run.get("downloads", []) or []:
            nm = dl.get("name", "")
            path = dl.get("path", "")
            if not nm.lower().endswith(".csv"):
                continue
            cols, rows = read_csv_rows(path)
            actual_tables[nm] = {"columns": cols, "rows": rows}

        # 6. Comparar equivalencia (esquema + conteo + contenido).
        comparison = compare_outputs(actual_tables, expected_tables)

        self._json_response(200, {
            "ok": run.get("ok", False),
            "equivalent": comparison["equivalent"],
            "score": comparison["score"],
            "total_sinks": comparison["total_sinks"],
            "equivalent_sinks": comparison["equivalent_sinks"],
            "tables": comparison["tables"],
            "graph_name": graph_name,
            "run": {
                "writes": run.get("writes", []),
                "reads": run.get("reads", []),
                "summary": run.get("summary", ""),
                "stderr_tail": (run.get("stderr", "") or "")[-1500:] if not run.get("ok") else "",
            },
        })

    def _handle_compile(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        try:
            try:
                mp_content, xfr_content, dml_content, pset_content, target, mp_filename = \
                    self._parse_compile_request(body, content_type)
            except ValueError as ve:
                self._json_response(400, {"error": str(ve)})
                return

            result = self._compile_graph(
                mp_content, xfr_content, dml_content, pset_content, target,
                mp_filename=mp_filename,
            )
            # Aplicar optimizacion + reduccion de codigo al PySpark generado.
            # Para target 'spark' adjuntamos optimized_code/optimizations SIN pisar
            # el 'code' original. Si el request pide optimize=true, ademas sustituimos
            # el 'code' por el optimizado (compilar ya optimizado).
            apply_opt = self._wants_optimize(body, content_type)
            self._attach_optimized(result, target)
            if apply_opt and result.get("optimized_code"):
                result["code"] = result["optimized_code"]
                result["optimized_applied"] = True
            self._json_response(200, result)

        except Exception as e:
            import traceback
            err_msg = str(e)
            traceback.print_exc()
            self._json_response(500, {"error": err_msg})

    def _handle_metadata(self):
        """Exporta la metadata/linaje del grafo a formatos de catalogo.

        Recibe el grafo (mp/xfr/dml/pset) igual que /compile, lo compila para
        obtener nodos+reglas+dml_schema y devuelve:
          {canonical, openlineage, glue_script, databricks_ddl}
        El cliente descarga el formato que elija. No conecta a ningun catalogo:
        son artefactos para ejecutar en el entorno del usuario (seguro).
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        try:
            try:
                mp_content, xfr_content, dml_content, pset_content, target, mp_filename = \
                    self._parse_compile_request(body, content_type)
            except ValueError as ve:
                self._json_response(400, {"error": str(ve)})
                return

            result = self._compile_graph(
                mp_content, xfr_content, dml_content, pset_content, target,
                mp_filename=mp_filename,
            )
            metadata = build_metadata(result)
            self._json_response(200, metadata)

        except Exception as e:
            import traceback
            err_msg = str(e)
            traceback.print_exc()
            self._json_response(500, {"error": err_msg})

    def _wants_optimize(self, body, content_type):
        """True si el request de /compile pide aplicar la optimizacion al 'code'
        (campo/param 'optimize' = 1/true/yes). Tolerante a multipart y JSON."""
        try:
            if content_type.startswith("application/json"):
                data = json.loads(body.decode("utf-8", errors="replace"))
                return str(data.get("optimize", "")).lower() in ("1", "true", "yes")
            if "multipart/form-data" in content_type:
                fields, _ = parse_multipart(body, content_type)
                return str(fields.get("optimize", "")).lower() in ("1", "true", "yes")
        except Exception:
            pass
        return False

    def _handle_py2spark(self):
        """Convierte codigo Python (pandas) a PySpark 3 usando la libreria py2spark.

        Acepta el codigo por multipart (archivo/campo 'py' o 'code') o por JSON
        ({"code": "..."} / {"python": "..."}). Devuelve
        {ok, code, warnings, unsupported} — el mismo shape que la libreria.
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        try:
            py_code = ""
            add_preamble = True
            if "multipart/form-data" in content_type:
                fields, file_parts = parse_multipart(body, content_type)
                if "py" in file_parts:
                    py_code = file_parts["py"].decode("utf-8", errors="replace")
                elif "code" in file_parts:
                    py_code = file_parts["code"].decode("utf-8", errors="replace")
                else:
                    py_code = fields.get("py", "") or fields.get("code", "") or ""
                if str(fields.get("no_preamble", "")).lower() in ("1", "true", "yes"):
                    add_preamble = False
            else:
                try:
                    data = json.loads(body.decode("utf-8", errors="replace"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._json_response(400, {"error": "Invalid request format"})
                    return
                py_code = data.get("code", "") or data.get("python", "") or data.get("py", "")
                add_preamble = not bool(data.get("no_preamble", False))

            if not py_code.strip():
                self._json_response(400, {"error": "Se requiere codigo Python (campo 'code'/'py')."})
                return

            result = py2spark_convert(py_code, add_preamble=add_preamble)
            self._json_response(200, result)

        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _attach_generated_sources(self, result, graph):
        """Adjunta los .mp/.xfr/.dml generados (COBOL/ALGOL -> grafo) al result,
        pero TRUNCA los que sean enormes para no mandar una respuesta JSON gigante
        que congele el navegador.

        Un COBOL de decenas de miles de parrafos genera .mp/.xfr de varios MB.
        Esos campos son solo para INSPECCION/descarga en la GUI, no criticos: si
        superan el umbral, se recorta lo enviado y se marca *_truncated=True con
        el tamano total. El codigo (`code`) ya lo gestiona _compile_graph."""
        LIMIT = 300_000  # ~300 KB por fuente enviada a la GUI
        for key in ("mp", "xfr", "dml"):
            full = graph.get(key, "") or ""
            field = "generated_" + key
            if len(full) > LIMIT:
                result[field] = full[:LIMIT]
                result[field + "_truncated"] = True
                result[field + "_total_bytes"] = len(full)
            else:
                result[field] = full

    def _direct_transpile_response(self, src_code, lang, scores, target=None):
        """Traduce COBOL/ALGOL GRANDE directo a PySpark/Python puro y responde.

        Shape compatible con la GUI: code (quiza truncado para la vista),
        code_truncated, code_full_bytes, code_download_url, mas stats del
        traductor y 'mode':'direct' para que la UI muestre la vista terminal.
        El codigo COMPLETO se descarga por token (igual que el flujo de grafo).
        """
        # TRANSACCIONAL (tipo CICS) vs BATCH: si el fuente lee por clave
        # (INVALID KEY / READ ... KEY) y NO recorre un archivo (PERFORM UNTIL +
        # AT END), es transaccional -> Python PURO (procesa 1 mensaje), no Spark.
        up = src_code.upper()
        is_transactional = ("INVALID KEY" in up and "PERFORM" in up
                             and "AT END" not in up) or (
            "INVALID KEY" in up and up.count("INVALID KEY") >= 3
            and "PERFORM UNTIL" not in up)
        # target='python' FUERZA Python puro; target='spark/glue/flink' fuerza
        # PySpark; sin target, decide la heuristica transaccional.
        if target == "python":
            pure = True
        elif target in ("spark", "glue", "flink"):
            pure = False
        else:
            pure = is_transactional
        out = transpile_direct(src_code, lang, pure=pure)
        stats = out["stats"]

        # AUTO-CORRECCION de lenguaje: la señal mas fiable de buen parseo son las
        # ASIGNACIONES (MOVE/:=). Un lenguaje mal elegido da ~0 asignaciones
        # (aunque el parser invente 'ifs' sobre texto que no entiende). Si las
        # asignaciones son pobres, probamos el OTRO lenguaje y nos quedamos con el
        # que de MAS asignaciones. Evita la pantalla "vacia" por mala deteccion.
        _n_src = src_code.count("\n") + 1
        _assigns = stats.get("assigns", 0)
        if _n_src > 20 and _assigns < max(3, _n_src // 100):
            other = "algol" if lang == "cobol" else "cobol"
            alt = transpile_direct(src_code, other, pure=pure)
            if alt["stats"].get("assigns", 0) > _assigns:
                print(f"  [direct] parseo pobre como '{lang}' (assigns={_assigns}); "
                      f"'{other}' dio {alt['stats'].get('assigns',0)} -> uso '{other}'")
                lang = other
                out = alt
                stats = alt["stats"]
                scores = dict(scores or {})
                scores["_auto_corrected_to"] = other
        code = out["code"]
        # app.py FastAPI solo en modo puro. El FUENTE se guarda por token SIEMPRE
        # (spark o pure): asi el Emulador y 'Probar transaccion' pueden regenerar
        # el Python puro desde el fuente aunque se haya convertido a PySpark.
        fastapi_app = None
        source_token = None
        if pure:
            from src.direct_transpiler import fastapi_app_code
            fastapi_app = fastapi_app_code(module_name="main", lang=lang)
        try:
            import uuid as _u
            _sdir = os.path.join(tempfile.gettempdir(), "bnx_src_full")
            os.makedirs(_sdir, exist_ok=True)
            source_token = _u.uuid4().hex
            with open(os.path.join(_sdir, source_token + ".txt"), "w",
                      encoding="utf-8", errors="replace") as _sf:
                _sf.write(src_code)
            with open(os.path.join(_sdir, source_token + ".lang"), "w") as _lf:
                _lf.write(lang)
        except Exception as _e:
            print(f"  [direct] no se pudo guardar el fuente para prueba: {_e}")

        # Vista en la GUI: la 1a "pagina" (~100 KB). El resto se navega con
        # /code/page?token=... (paginacion), y el .py completo con code_download_url.
        CODE_GUI_LIMIT = 100_000
        code_full_bytes = len(code)
        code_truncated = code_full_bytes > CODE_GUI_LIMIT
        code_download_url = None
        code_page_url = None
        code_total_lines = code.count("\n") + 1
        code_for_gui = code
        if code_truncated:
            try:
                import uuid as _uuid
                _tok = _uuid.uuid4().hex
                _dir = os.path.join(tempfile.gettempdir(), "bnx_code_full")
                os.makedirs(_dir, exist_ok=True)
                with open(os.path.join(_dir, _tok + ".py"), "w", encoding="utf-8") as _f:
                    _f.write(code)
                code_download_url = f"/code/download?token={_tok}"
                code_page_url = f"/code/page?token={_tok}"  # para paginar en la GUI
            except Exception as _e:
                print(f"  [direct] no se pudo preparar descarga completa: {_e}")
            # La vista previa debe mostrar la LOGICA (funciones de parrafo), no
            # el enorme WORKING_STORAGE del inicio. Buscamos la primera funcion
            # de parrafo y empezamos la previa ahi, para que se vean los def p_...
            _marker = code.find("\ndef p_")
            if _marker == -1:
                _marker = code.find("\ndef procesa_entidad")
            if _marker > 0 and _marker < code_full_bytes - 2000:
                _head = (f"# [VISTA PREVIA] El job completo tiene "
                         f"{stats.get('lines', 0):,} líneas / {code_full_bytes:,} bytes.\n"
                         f"# Se omite aqui el bloque de imports + WORKING_STORAGE "
                         f"({code[:_marker].count(chr(10))} líneas de inicializacion de campos).\n"
                         f"# Debajo, las FUNCIONES de los parrafos (la logica). "
                         f"Usa ◀ ▶ para paginar o 📥 para el archivo COMPLETO.\n\n")
                code_for_gui = _head + code[_marker:_marker + CODE_GUI_LIMIT] + (
                    "\n\n# ... [continua] usa ◀ ▶ para paginar o 📥 para descargar.\n")
            else:
                code_for_gui = (code[:CODE_GUI_LIMIT] +
                    f"\n\n# ... [MOSTRANDO SOLO EL INICIO] ...\n"
                    f"# El job completo tiene {code_full_bytes:,} bytes "
                    f"(~{stats.get('lines', 0):,} líneas).\n"
                    f"# Usa ◀ ▶ para paginar o 📥 para descargar el archivo COMPLETO.\n")

        # AVISO de parseo pobre: si el fuente tiene varias lineas pero casi no se
        # extrajo logica (asignaciones/condiciones/llamadas ~0), la conversion
        # salio "vacia" -> probablemente el formato del COBOL/ALGOL no se
        # reconocio (columnas, encoding, fragmento sin PROCEDURE, o no es COBOL).
        src_lines = src_code.count("\n") + 1
        assigns = stats.get("assigns", 0)
        warnings = []
        if src_lines > 20 and assigns < max(3, src_lines // 100):
            warnings.append(
                f"⚠ Parseo pobre: el fuente tiene {src_lines:,} líneas pero solo se "
                f"reconocieron {assigns} asignaciones. Revisa el formato (columnas "
                f"7-72, encoding) o que incluya PROCEDURE DIVISION completa; puede "
                f"que el lenguaje no se haya detectado bien.")

        self._json_response(200, {
            "ok": True,
            "mode": "direct",             # <- la GUI usa esto para la vista terminal
            "transpile_mode": stats.get("mode", "spark"),  # 'pure' | 'spark'
            "detected_language": lang,
            "detect_scores": scores,
            "target": "python" if pure else "spark",
            "code": code_for_gui,
            "code_truncated": code_truncated,
            "code_full_bytes": code_full_bytes,
            "code_total_lines": code_total_lines,
            "code_download_url": code_download_url,
            "code_page_url": code_page_url,
            # Sin grafo: nodes/edges vacios + total_nodes para que isHugeGraph
            # y la consola muestren el tamaño real.
            "nodes": [],
            "edges": [],
            "nodes_truncated": True,
            "total_nodes": stats.get("paragraphs", 0),
            "total_edges": 0,
            "warnings": warnings,
            "warnings_total": len(warnings),
            "errors": [],
            "direct_stats": stats,
            "graph_name": f"{lang}_direct_job",
            "fastapi_app": fastapi_app,   # app.py FastAPI (solo modo puro)
            "source_token": source_token, # para 'Probar transaccion' sin editor
        })

    def _verify_lang(self, src_code, detected):
        """Confirma el lenguaje probando el PARSEO real de ambos (COBOL/ALGOL) y
        quedandose con el que extrae mas ASIGNACIONES — la señal mas fiable de
        buen parseo. Un ALGOL ruteado como COBOL (o viceversa) da ~0 asignaciones;
        esto lo corrige ANTES de cualquier flujo (spark, glue, python, directo).

        Devuelve (lang_confirmado, corregido_bool). Solo actua para cobol/algol.
        """
        if detected not in ("cobol", "algol"):
            return detected, False
        n = src_code.count("\n") + 1
        if n < 20:
            return detected, False
        try:
            from src.direct_transpiler import transpile_direct as _td
            a = _td(src_code, "cobol", pure=True)["stats"].get("assigns", 0)
            b = _td(src_code, "algol", pure=True)["stats"].get("assigns", 0)
        except Exception:
            return detected, False
        best = "cobol" if a >= b else "algol"
        # Solo corregir si el detectado parsea MUCHO peor que el otro (evita
        # cambiar por diferencias menores).
        cur = a if detected == "cobol" else b
        alt = b if detected == "cobol" else a
        if best != detected and alt > max(5, cur * 3):
            print(f"  [lang] '{detected}' parsea pobre (assigns={cur}); "
                  f"'{best}' da {alt} -> corrijo a '{best}'")
            return best, True
        return detected, False

    def _handle_transactional_test(self):
        """Prueba el PYTHON PURO transaccional: genera lookups + mensajes
        sinteticos y ejecuta procesa_entidad, devolviendo un reporte.

        Body JSON: {"cobol"|"algol": "<fuente>", "lang": "cobol"|"algol",
                    "num_messages": 3, "timeout": 60}
        o {"code": "<python puro ya generado>", "source": "<fuente>", "lang": ...}
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        try:
            lang = (data.get("lang") or "cobol").lower()
            src_code = (data.get("cobol") or data.get("algol")
                        or data.get("source") or data.get("code_source") or "")
            # Fallback: recuperar el fuente por token (lo guarda la conversion
            # directa). Asi 'Probar transaccion' funciona aunque el fuente no
            # este en el editor (p.ej. conversion por el boton 'Convertir .cbl').
            if not src_code.strip():
                tok = (data.get("source_token") or "").strip()
                if tok and re.fullmatch(r"[0-9a-f]{8,64}", tok):
                    sdir = os.path.join(tempfile.gettempdir(), "bnx_src_full")
                    sp = os.path.join(sdir, tok + ".txt")
                    lp = os.path.join(sdir, tok + ".lang")
                    if os.path.isfile(sp):
                        with open(sp, "r", encoding="utf-8", errors="replace") as _f:
                            src_code = _f.read()
                        if os.path.isfile(lp):
                            with open(lp) as _lf:
                                lang = (_lf.read().strip() or lang)
            if not src_code.strip():
                self._json_response(400, {"error": "Se requiere el fuente COBOL/ALGOL (campo 'cobol'/'algol'/'source' o 'source_token')."})
                return
            # Si no mandan el python puro, lo generamos del fuente.
            code = data.get("code") or ""
            if not code.strip():
                code = transpile_direct(src_code, lang, pure=True)["code"]
            num_messages = int(data.get("num_messages", 3))
            timeout = min(int(data.get("timeout", 60)), 120)
            from src.transactional_harness import run_transactional_test
            report = run_transactional_test(code, src_code, lang,
                                            num_messages=num_messages, timeout=timeout)
            self._json_response(200, report)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _resolve_source_and_lang(self, data):
        """Obtiene (src_code, lang) de un body: campo directo o source_token."""
        lang = (data.get("lang") or "cobol").lower()
        src_code = (data.get("cobol") or data.get("algol")
                    or data.get("source") or data.get("code_source") or "")
        if not src_code.strip():
            tok = (data.get("source_token") or "").strip()
            if tok and re.fullmatch(r"[0-9a-f]{8,64}", tok):
                sdir = os.path.join(tempfile.gettempdir(), "bnx_src_full")
                sp = os.path.join(sdir, tok + ".txt")
                lp = os.path.join(sdir, tok + ".lang")
                if os.path.isfile(sp):
                    with open(sp, "r", encoding="utf-8", errors="replace") as _f:
                        src_code = _f.read()
                    if os.path.isfile(lp):
                        with open(lp) as _lf:
                            lang = (_lf.read().strip() or lang)
        return src_code, lang

    def _handle_emulate(self):
        """EMULADOR CICS: ejecuta el COBOL/ALGOL convertido con datos sinteticos,
        tracea el flujo de parrafos y devuelve un grafo (Mermaid) + la traza +
        los datasets sinteticos (para llevar a Data Sintetica).

        Body JSON: {source|cobol|algol|source_token, lang, timeout}.
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        try:
            src_code, lang = self._resolve_source_and_lang(data)
            if not src_code.strip():
                self._json_response(400, {"error": "Se requiere el fuente COBOL/ALGOL (source o source_token)."})
                return
            # El emulador EXIGE codigo Python PURO (con procesa_entidad). Si el
            # 'code' recibido no lo tiene (p.ej. venia PySpark de otro target),
            # regeneramos en modo pure desde el fuente. Asi nunca falla con
            # "no attribute 'procesa_entidad'".
            code = data.get("code") or ""
            if "def procesa_entidad" not in code:
                code = transpile_direct(src_code, lang, pure=True)["code"]
            timeout = min(int(data.get("timeout", 60)), 120)
            from src.cics_emulator import emulate
            report = emulate(code, src_code, lang, timeout=timeout)
            self._json_response(200, report)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_pyspark_from_token(self):
        """Devuelve el PySpark equivalente de un COBOL/ALGOL ya convertido,
        regenerado desde el fuente (source_token). Se usa para 'Enviar a Data
        Sintetica' desde el Emulador: DataGen trabaja con PySpark (spark.read.*),
        no con el Python puro transaccional (que usa lookups).

        Body JSON: {source_token | source, lang}. Respuesta: {code, source, lang}.
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        try:
            src_code, lang = self._resolve_source_and_lang(data)
            if not src_code.strip():
                self._json_response(400, {"error": "Se requiere source o source_token."})
                return
            # PySpark (modo NO puro): tiene spark.read.* por fichero -> DataGen
            # puede inferir el esquema y generar datos sinteticos.
            code = transpile_direct(src_code, lang, pure=False)["code"]
            self._json_response(200, {"code": code, "source": src_code, "lang": lang})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _quality_dir(self):
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "bnx_library", "quality_reports")
        os.makedirs(d, exist_ok=True)
        return d

    def _handle_quality_compare(self):
        """Compara dos salidas (A=Ab Initio baseline, B=convertidor), guarda el
        reporte (local + S3) y lo devuelve. Body JSON:
          {name, key?, tol_pct?, a:{filename,content_b64|content},
           b:{filename,content_b64|content}}
        'content' es texto (CSV); 'content_b64' es base64 (para parquet/binario).
        """
        import base64
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        try:
            from src.data_quality import load_table, compare, report_to_csv, report_to_html

            def _raw(side):
                s = data.get(side) or {}
                if s.get("content_b64"):
                    return base64.b64decode(s["content_b64"]), s.get("filename", "")
                return (s.get("content", "") or "").encode("utf-8"), s.get("filename", "")

            rawA, fnA = _raw("a")
            rawB, fnB = _raw("b")
            if not rawA or not rawB:
                self._json_response(400, {"error": "Se requieren los dos datasets (a y b)."})
                return
            cA, rA = load_table(rawA, fnA)
            cB, rB = load_table(rawB, fnB)
            key = (data.get("key") or "").strip() or None
            tol = float(data.get("tol_pct", 5.0))
            report = compare(cA, rA, cB, rB, key=key, tol_pct=tol)

            # Metadata y persistencia.
            import uuid as _uuid
            from datetime import datetime as _datetime
            rid = _datetime.now().strftime("%Y%m%d_%H%M%S_") + _uuid.uuid4().hex[:6]
            name = (data.get("name") or "comparacion").strip()
            report["id"] = rid
            report["name"] = name
            report["source_a"] = fnA
            report["source_b"] = fnB
            payload = json.dumps(report, default=str)
            qdir = self._quality_dir()
            with open(os.path.join(qdir, rid + ".json"), "w", encoding="utf-8") as f:
                f.write(payload)
            # Guardar tambien HTML y CSV listos para bajar.
            with open(os.path.join(qdir, rid + ".html"), "w", encoding="utf-8") as f:
                f.write(report_to_html(report, title=f"Calidad: {name}"))
            with open(os.path.join(qdir, rid + ".csv"), "w", encoding="utf-8") as f:
                f.write(report_to_csv(report))
            # Subida a S3 (best-effort, mismo patron que la biblioteca).
            try:
                _s3_upload_library_file(os.path.join("quality_reports", rid + ".json"), payload)
            except Exception as _e:
                print(f"  [quality] S3 upload omitido: {_e}")
            self._json_response(200, report)
        except ValueError as ve:
            self._json_response(400, {"error": str(ve)})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _handle_quality_list(self):
        """Lista los reportes de calidad guardados (metadata ligera)."""
        import glob as _glob
        qdir = self._quality_dir()
        items = []
        for fp in sorted(_glob.glob(os.path.join(qdir, "*.json")), reverse=True):
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    r = json.load(f)
                v = r.get("verdict", {})
                items.append({
                    "id": r.get("id") or os.path.splitext(os.path.basename(fp))[0],
                    "name": r.get("name", ""),
                    "generated_at": r.get("generated_at", ""),
                    "grade": v.get("grade"),
                    "quality_pct": v.get("quality_pct"),
                    "columns_total": v.get("columns_total"),
                    "columns_drift": v.get("columns_drift"),
                    "source_a": r.get("source_a", ""),
                    "source_b": r.get("source_b", ""),
                })
            except Exception:
                continue
        self._json_response(200, {"reports": items})

    # ------------------------------------------------------------------
    # Orquestador de planes Ab Initio (GUI). Dry-run y ejecucion real en SEGUNDO PLANO
    # (src/orq_runner.py: subproceso + log + cancelar), esta ultima solo desde localhost
    # (el server tiene CORS abierto), con confirmacion y solo para planes de output/ o abinitio/.
    # Rutas restringidas a output/ (orquestacion_*.json, *_spark.py) y abinitio/.
    # ------------------------------------------------------------------
    def _orq_raiz(self):
        """Raiz del repo (los tests la sustituyen por un directorio temporal)."""
        return os.path.dirname(os.path.abspath(__file__))
    def _orq_zip_bloqueo(self, que):
        """Exportar/importar un proyecto ZIP: localhost, o BNX_PERMITIR_EJECUCION_REMOTA=1. Texto de error o None."""
        if self._orq_local_only() is None:
            return None
        return (f"{que} un proyecto solo se permite desde esta misma maquina. Para hacerlo desde otra maquina "
                "defina la variable de entorno BNX_PERMITIR_EJECUCION_REMOTA=1 en el servidor del portal "
                "(y reinicielo).")
    def _orq_safe(self, rel, base_dir, name_re):
        """Ruta absoluta segura bajo <proyecto>/<base_dir> o None."""
        if not isinstance(rel, str) or not rel:
            return None
        root = self._orq_raiz()
        base = os.path.realpath(os.path.join(root, base_dir))
        p = os.path.realpath(os.path.join(root, rel))
        if not (p == base or p.startswith(base + os.sep)):
            return None
        if not re.fullmatch(name_re, os.path.basename(p)):
            return None
        return p

    def _orquestador_seguro(self, path):
        """TODO handler del orquestador responde JSON: una excepcion no capturada cortaria la
        conexion y el navegador solo diria 'Failed to fetch'."""
        try:
            self._handle_orquestador(path)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:  # noqa: BLE001
            import traceback as _tb
            tb = _tb.format_exc()
            print(f"[!] Error en {path}:\n{tb}")
            try:
                self._json_response(500, {
                    "ok": False, "error": f"{type(e).__name__}: {str(e)[:500]}",
                    "traceback": tb[-1500:]})
            except Exception:  # la respuesta ya estaba a medias
                pass

    def _migracion_seguro(self, path):
        """Pestana 'Migracion de grafos': logica en src/migracion_grafos.py. Siempre responde JSON
        (o el archivo exportado). Las escrituras y los datos de personas: solo desde esta maquina."""
        try:
            from src import migracion_grafos as _mg
            action = path.rstrip("/").rsplit("/", 1)[-1]
            if self.command == "GET":
                q = urlparse(self.path).query
                data = {k: v[0] for k, v in parse_qs(q).items()}
            else:
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n) if n else b""
                try:
                    data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
                except (json.JSONDecodeError, UnicodeDecodeError):
                    data = {}
            if action in _mg.ACCIONES_ESCRITURA or action in ("personas", "exportar"):
                err = self._orq_local_only()
                if err:
                    self._json_response(403, {"ok": False, "error": err})
                    return
            if action in _mg.ACCIONES_ESCRITURA and self.command != "POST":
                self._json_response(405, {"ok": False, "error": "use POST para %s" % action})
                return
            status, res = _mg.handle(action, data)
            if status == 200 and res.get("binario"):
                cont, nombre, ctype = res["binario"]
                self._binary_response(cont, nombre, ctype)
                return
            self._json_response(status, res)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:  # noqa: BLE001
            import traceback as _tb
            tb = _tb.format_exc()
            print(f"[!] Error en {path}:\n{tb}")
            try:
                self._json_response(500, {"ok": False, "error": f"{type(e).__name__}: {str(e)[:500]}"})
            except Exception:
                pass
    def _monitor_seguro(self, path):
        """Pagina 'Monitor': logica en src/monitor.py. Lee logs y consulta YARN: todas las acciones
        solo desde esta maquina. Siempre responde JSON (o el log descargado)."""
        try:
            from src import monitor as _mon
            action = path.rstrip("/").rsplit("/", 1)[-1]
            body = b""
            if self.command != "GET":
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n) if n else b""  # leer antes de responder 403: evita reset de conexion
            err = self._orq_local_only()
            if err:
                self._json_response(403, {"ok": False, "error": err})
                return
            if self.command == "GET":
                q = urlparse(self.path).query
                data = {k: v[0] for k, v in parse_qs(q).items()}
            else:
                try:
                    data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
                except (json.JSONDecodeError, UnicodeDecodeError):
                    data = {}
                if not isinstance(data, dict):
                    data = {}
            if action in _mon.ACCIONES_ESCRITURA and self.command != "POST":
                self._json_response(405, {"ok": False, "error": "use POST para %s" % action})
                return
            status, res = _mon.handle(action, data)
            if status == 200 and res.get("binario"):
                cont, nombre, ctype = res["binario"]
                self._binary_response(cont, nombre, ctype)
                return
            self._json_response(status, res)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:  # noqa: BLE001
            import traceback as _tb
            print(f"[!] Error en {path}:\n{_tb.format_exc()}")
            try:
                self._json_response(500, {"ok": False, "error": f"{type(e).__name__}: {str(e)[:500]}"})
            except Exception:
                pass
    def _presentacion_seguro(self, path):
        """Pestana 'Presentacion': logica en src/presentacion.py. Descargar guarda una copia en
        data/presentacion/, asi que solo se acepta desde esta maquina."""
        try:
            from src import presentacion as _pr
            action = path.rstrip("/").rsplit("/", 1)[-1]
            if self.command == "GET":
                q = urlparse(self.path).query
                data = {k: v[0] for k, v in parse_qs(q).items()}
            else:
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n) if n else b""
                try:
                    data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
                except (json.JSONDecodeError, UnicodeDecodeError):
                    data = {}
            if action in _pr.ACCIONES_ESCRITURA:
                err = self._orq_local_only()
                if err:
                    self._json_response(403, {"ok": False, "error": err})
                    return
                if self.command != "POST":
                    self._json_response(405, {"ok": False, "error": "use POST para %s" % action})
                    return
            status, res = _pr.handle(action, data)
            if status == 200 and res.get("binario"):
                cont, nombre, ctype = res["binario"]
                self._binary_response(cont, nombre, ctype)
                return
            self._json_response(status, res)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:  # noqa: BLE001
            import traceback as _tb
            print(f"[!] Error en {path}:\n{_tb.format_exc()}")
            try:
                self._json_response(500, {"ok": False, "error": f"{type(e).__name__}: {str(e)[:500]}"})
            except Exception:
                pass

    def _orq_local_only(self):
        """Ejecutar/cancelar/escribir en rutas del usuario: solo desde esta misma maquina.
        El server escucha en todas las interfaces ('::') y tiene CORS abierto, asi que se exige
        cliente 127.0.0.1/::1 y, si el navegador manda Origin, que sea localhost.
        BNX_PERMITIR_EJECUCION_REMOTA=1 lo desactiva. Devuelve texto de error o None."""
        if os.environ.get("BNX_PERMITIR_EJECUCION_REMOTA") == "1":
            return None
        ip = str(self.client_address[0]).lower()
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        if ip not in ("127.0.0.1", "::1"):
            return (f"la ejecucion real solo se acepta desde esta maquina (cliente {ip}); "
                    "defina BNX_PERMITIR_EJECUCION_REMOTA=1 para permitir otros")
        origin = self.headers.get("Origin")
        if origin:
            host = (urlparse(origin).hostname or "").lower()
            if host not in ("localhost", "127.0.0.1", "::1"):
                return f"origen no permitido para ejecutar: {origin}"
        return None
    def _orq_datagen(self, action, data, root, orq_re):
        """Datos sinteticos con tipos (src/datagen_jobs.py): escribe en output/datagen, solo local."""
        bloqueo = self._orq_local_only()
        if bloqueo:
            self._json_response(403, {"ok": False, "error": bloqueo})
            return
        from src import datagen_jobs as _dj
        if action == "datagen_descargar":
            try:
                ruta = _dj.archivo(root, data.get("job"), data.get("archivo"))
            except _dj.ErrorJob as e:
                self._json_response(e.status, {"ok": False, "error": str(e)})
                return
            self.send_response(200)
            self._cors_headers()
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(ruta))
            self.send_header("Content-Length", str(os.path.getsize(ruta)))
            self.end_headers()
            with open(ruta, "rb") as fh:
                while True:
                    bloque = fh.read(1 << 20)
                    if not bloque:
                        break
                    self.wfile.write(bloque)
            return
        plan = None
        if data.get("file"):
            fp = self._orq_safe(data.get("file"), "output", orq_re)
            if not fp or not os.path.isfile(fp):
                self._json_response(400, {"ok": False, "error": "plan invalido (debe ser output/**/orquestacion_*.json)"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
        status, resp = _dj.atender(action, data, plan, root)
        self._json_response(status, resp)

    def _proyecto_importar_seguro(self):
        try:
            self._handle_proyecto_importar()
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:
            self.close_connection = True
            try:
                self._json_response(500, {"ok": False, "error": f"{type(e).__name__}: {str(e)[:500]}"})
            except Exception:
                pass
    def _handle_proyecto_importar(self):
        """POST /api/orquestador/proyecto_importar?name=<archivo.zip>[&project=<nombre>] con el cuerpo CRUDO
        del ZIP (streaming a un temporal). Siempre crea un proyecto NUEVO en output/ (si el nombre existe
        agrega _2, _3...); nunca pisa nada ni ejecuta lo importado (ver src/orq_zip.py)."""
        from urllib.parse import parse_qs as _pq
        from src import orq_zip as _oz
        q = {k: v[0] for k, v in _pq(urlparse(self.path).query).items()}
        cl = (self.headers.get("Content-Length") or "").strip()
        total = int(cl) if cl.isdigit() else -1
        limite = int(os.environ.get("BNX_ZIP_MAX_MB") or 1024) * 1048576
        error = None
        bloqueo = self._orq_zip_bloqueo("Importar")
        if bloqueo:
            error = (403, bloqueo)
        elif total < 0:
            error = (411, "falta Content-Length")
        elif total == 0:
            error = (400, "el archivo esta vacio")
        elif total > limite:
            error = (413, "el ZIP pesa %.0f MB y el limite es %.0f MB (BNX_ZIP_MAX_MB)" % (total / 1048576.0, limite / 1048576.0))
        if error:
            if 0 < total <= 64 << 20:
                quedan = total
                while quedan > 0:
                    ch = self.rfile.read(min(4 << 20, quedan))
                    if not ch:
                        break
                    quedan -= len(ch)
            self.close_connection = True
            self._json_response(error[0], {"ok": False, "error": error[1]})
            return
        fd, tmp = tempfile.mkstemp(prefix="bnx_import_", suffix=".zip")
        try:
            leido = 0
            with os.fdopen(fd, "wb") as out:
                while leido < total:
                    chunk = self.rfile.read(min(4 << 20, total - leido))
                    if not chunk:
                        break
                    out.write(chunk)
                    leido += len(chunk)
            if leido != total:
                self.close_connection = True
                self._json_response(400, {"ok": False, "error": "subida incompleta (%d de %d bytes)" % (leido, total)})
                return
            stem = os.path.splitext(os.path.basename((q.get("name") or "").replace("\\", "/")))[0]
            try:
                res = _oz.importar(tmp, self._orq_raiz(), q.get("project") or None, stem or None)
            except _oz.ZipError as e:
                self._json_response(400, {"ok": False, "error": str(e)})
                return
            self._json_response(200, res)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    def _datos_subir_seguro(self):
        try:
            self._handle_datos_subir()
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:
            self.close_connection = True
            try:
                self._json_response(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})
            except Exception:
                pass

    def _handle_datos_subir(self):
        """POST /api/orquestador/datos_subir?file=<orquestacion>&base_path=<base>&name=<archivo>
        con el cuerpo CRUDO del archivo (streaming por bloques de 4 MB, como /vendor/upload) a
        <base>/_staging/<token>/<archivo>. Limite BNX_DATOS_MAX_MB (512). Solo desde localhost.
        Devuelve el token y el analisis (columnas, vista previa, validacion) de la entrada."""
        from urllib.parse import parse_qs as _pq
        from src import datos_propios as _dp
        root = os.path.dirname(os.path.abspath(__file__))
        bloqueo = self._orq_local_only()
        total = int(self.headers.get("Content-Length") or -1) if (self.headers.get("Content-Length") or "").lstrip("-").isdigit() else -1
        q = {k: v[0] for k, v in _pq(urlparse(self.path).query).items()}
        limite = int(_dp.MAX_MB * 1048576)
        error, fp, plan = None, None, None
        if bloqueo:
            error = (403, bloqueo)
        else:
            fp = self._orq_safe(q.get("file"), "output", r"orquestacion_[\w.\-]+\.json")
            if not fp or not os.path.isfile(fp):
                error = (400, "plan invalido")
            elif not _dp.nombre_archivo_valido(q.get("name")):
                error = (400, "nombre de archivo no valido o formato no soportado (CSV, TSV, JSON, JSONL, Parquet, xlsx)")
            elif total < 0:
                error = (411, "falta Content-Length")
            elif total > limite:
                error = (413, "el archivo pesa %.0f MB y el limite es %.0f MB (BNX_DATOS_MAX_MB)" % (total / 1048576.0, _dp.MAX_MB))
        if error is None:
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            base = str(q.get("base_path") or "").strip() or str((plan.get("ejecucion") or {}).get("base_path") or "").strip()
            if not base or base.startswith("s3://"):
                base = os.path.join(os.path.dirname(fp), "datos_sinteticos")
            try:
                _dp._externa(plan, q.get("ruta") or "")
                token, destdir = _dp.nueva_subida(base)
            except ValueError as e:
                error = (400, str(e))
        if error:
            if 0 < total <= 64 << 20:
                quedan = total
                while quedan > 0:
                    ch = self.rfile.read(min(4 << 20, quedan))
                    if not ch:
                        break
                    quedan -= len(ch)
            self.close_connection = True
            self._json_response(error[0], {"ok": False, "error": error[1]})
            return
        final = os.path.join(destdir, q["name"])
        leido = 0
        try:
            with open(final, "wb") as out:
                while leido < total:
                    chunk = self.rfile.read(min(4 << 20, total - leido))
                    if not chunk:
                        break
                    out.write(chunk)
                    leido += len(chunk)
            if leido != total:
                raise IOError("subida incompleta (%d de %d bytes)" % (leido, total))
            res = _dp.analizar(plan, base, q.get("ruta"), {"tipo": "staging", "token": token})
        except _dp.DatosError as e:
            _dp.limpiar_subida(base, token)
            self._json_response(400, {"ok": False, "error": str(e), **e.extra})
            return
        except Exception as e:
            _dp.limpiar_subida(base, token)
            self.close_connection = True
            self._json_response(400, {"ok": False, "error": str(e)[:300]})
            return
        self._json_response(200, {**res, "token": token, "bytes": leido, "base_path": os.path.realpath(base)})

    def _handle_orquestador(self, path):
        import glob as _glob
        import io as _io
        import contextlib as _ctx
        import threading as _th
        from src import orquestador as _orq
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        if self.command == "GET":
            from urllib.parse import parse_qs as _pqs
            data = {k: v[0] for k, v in _pqs(urlparse(self.path).query).items()}
        root = self._orq_raiz()
        action = path.rstrip("/").rsplit("/", 1)[-1]
        orq_re = r"orquestacion_[\w.\-()]+\.json"

        if action.startswith("datagen_") and not data.get("file"):
            # Datos sinteticos > Esquema manual: sin plan (solo desde esta maquina, ver _orq_datagen)
            self._orq_datagen(action, data, root, orq_re)
            return
        if action == "list":
            plans = [os.path.relpath(f, root) for f in sorted(
                _glob.glob(os.path.join(root, "output", "**", "orquestacion_*.json"), recursive=True))]
            maps = [os.path.relpath(f, root) for f in sorted(
                _glob.glob(os.path.join(root, "abinitio", "**", "pset_map.json"), recursive=True))]
            self._json_response(200, {"plans": plans, "maps": maps})
            return
        if action in ("datasets", "leer_parquet"):
            # Visor de datos (SOLO LECTURA): rutas validadas en src/parquet_visor.py
            from src import parquet_visor as _pv
            try:
                if action == "datasets":
                    self._json_response(200, _pv.listar(data.get("base_path")))
                else:
                    self._json_response(200, _pv.leer(
                        data.get("base_path"), data.get("zona"), data.get("nombre"),
                        data.get("limite", _pv.LIMITE_DEFECTO), data.get("offset", 0)))
            except _pv.VisorError as e:
                self._json_response(400, {"ok": False, "error": str(e), "codigo": e.codigo})
            return

        if action == "map":
            fp = self._orq_safe(data.get("file"), "abinitio", r"pset_map\.json")
            if not fp or not os.path.isfile(fp):
                self._json_response(404, {"error": "mapa no encontrado"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                self._json_response(200, json.load(f))
            return

        # ---- Importar psets/planes/grafos desde la GUI y procesarlos ----
        allowed_ext = (".pset", ".plan", ".mp", ".xfr", ".dml", ".ksh", ".dbc")
        proj_re = r"[A-Za-z0-9][\w.\-]{0,63}"

        if action == "projects":
            base = os.path.join(root, "abinitio")
            out = []
            for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
                dp = os.path.join(base, d)
                if not os.path.isdir(dp) or not re.fullmatch(proj_re, d):
                    continue
                files = sorted(f for f in os.listdir(dp) if f.lower().endswith(allowed_ext))
                counts = {}
                for f in files:
                    e = os.path.splitext(f)[1].lower().lstrip(".")
                    counts[e] = counts.get(e, 0) + 1
                odir = os.path.join(root, "output", d)
                out.append({
                    "name": d, "counts": counts, "files": files,
                    "tiene_mapa": os.path.isfile(os.path.join(dp, "pset_map.json")),
                    "orquestaciones": sorted(f for f in (os.listdir(odir) if os.path.isdir(odir) else [])
                                             if re.fullmatch(orq_re, f)),
                })
            self._json_response(200, {"projects": out})
            return

        if action == "upload":
            # Un archivo por peticion (base64) para no armar cuerpos gigantes.
            import base64 as _b64
            proj = str(data.get("project") or "")
            name = os.path.basename(str(data.get("name") or ""))
            if not re.fullmatch(proj_re, proj):
                self._json_response(400, {"error": "nombre de proyecto invalido (letras, numeros, . _ -)"})
                return
            if not name or not name.lower().endswith(allowed_ext) or name.startswith("."):
                self._json_response(400, {"error": f"extension no permitida: {name!r} (permitidas: {', '.join(allowed_ext)})"})
                return
            try:
                raw = _b64.b64decode(data.get("data") or "", validate=True)
            except Exception:
                self._json_response(400, {"error": "contenido base64 invalido"})
                return
            if len(raw) > 200 * 1024 * 1024:
                self._json_response(400, {"error": "archivo mayor a 200 MB"})
                return
            dp = os.path.join(root, "abinitio", proj)
            os.makedirs(dp, exist_ok=True)
            target = os.path.join(dp, name)
            existed = os.path.exists(target)
            with open(target, "wb") as f:
                f.write(raw)
            self._json_response(200, {"ok": True, "file": name, "bytes": len(raw), "replaced": existed})
            return

        if action == "proyecto_exportar":
            # ZIP del proyecto COMPLETO output/<proyecto>/ (planes, __pset, jobs, shell, SQL, DAGs, params...)
            from src import orq_zip as _oz
            bloqueo = self._orq_zip_bloqueo("Exportar")
            if bloqueo:
                self._json_response(403, {"ok": False, "error": bloqueo})
                return
            proj = str(data.get("project") or "")
            if not re.fullmatch(proj_re, proj):
                self._json_response(400, {"ok": False, "error": "nombre de proyecto invalido (letras, numeros, . _ -)"})
                return
            try:
                import uuid as _uuid
                token = _uuid.uuid4().hex
                tmpdir = os.path.join(tempfile.gettempdir(), "bnx_bundles")
                os.makedirs(tmpdir, exist_ok=True)
                zip_path = os.path.join(tmpdir, token + ".zip")
                try:
                    res = _oz.exportar(os.path.join(root, "output", proj), proj, zip_path)
                except Exception:
                    if os.path.exists(zip_path):
                        os.remove(zip_path)
                    raise
                filename = f"bnx_proyecto_{proj}.zip"
                with open(os.path.join(tmpdir, token + ".name"), "w", encoding="utf-8") as fh:
                    fh.write(filename)
                self._json_response(200, {"ok": True, "token": token, "filename": filename,
                                          "archivos": res["archivos"], "size": os.path.getsize(zip_path),
                                          "download_url": f"/export/download?token={token}"})
            except _oz.ZipError as e:
                self._json_response(400, {"ok": False, "error": str(e)})
            return
        if action == "process":
            # Mapa de relaciones + conversion de grafos + orquestaciones de los planes.
            import subprocess as _sp
            proj = str(data.get("project") or "")
            if not re.fullmatch(proj_re, proj) or not os.path.isdir(os.path.join(root, "abinitio", proj)):
                self._json_response(400, {"error": "proyecto no encontrado"})
                return
            lock = BNXHandler.__dict__.get("_orq_lock")
            if lock is None:
                BNXHandler._orq_lock = lock = _th.Lock()
            if not lock.acquire(blocking=False):
                self._json_response(409, {"error": "ya hay un proceso en curso; espera a que termine"})
                return
            try:
                ab = os.path.join("abinitio", proj)
                out_dir = os.path.join("output", proj)
                log = []
                r1 = _sp.run([sys.executable, "-m", "src.pset_map", ab], cwd=root,
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=300)
                log.append((r1.stdout or "") + (r1.stderr or ""))
                r2 = _sp.run([sys.executable, os.path.join("scripts", "convertir_lote.py"), ab,
                              "--out", out_dir, "--target", "spark", "--timeout", "900"],
                             cwd=root, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=3600)
                log.append((r2.stdout or "") + (r2.stderr or ""))
                odir = os.path.join(root, "output", proj)
                plans = sorted(os.path.join("output", proj, f) for f in
                               (os.listdir(odir) if os.path.isdir(odir) else []) if re.fullmatch(orq_re, f))
                ok = r1.returncode == 0 and r2.returncode == 0
                self._json_response(200 if ok else 500, {
                    "ok": ok, "plans": plans, "log": "\n".join(log)[-6000:],
                    "map": os.path.join("abinitio", proj, "pset_map.json")})
            except _sp.TimeoutExpired:
                self._json_response(500, {"error": "tiempo agotado procesando el proyecto"})
            finally:
                lock.release()
            return

        if action == "convertir":
            # "Convertir ahora": convierte UN .mp sin convertir y refresca las acciones de
            # las orquestaciones del proyecto conservando lo editado (dependencias, etc.).
            proj = str(data.get("project") or "")
            mp = os.path.basename(str(data.get("mp") or ""))
            ab = os.path.join(root, "abinitio", proj)
            if not re.fullmatch(proj_re, proj) or not os.path.isdir(ab):
                self._json_response(400, {"error": "proyecto no encontrado"})
                return
            if not mp.lower().endswith(".mp"):
                self._json_response(400, {"error": "indica un archivo .mp"})
                return
            lock = BNXHandler.__dict__.get("_orq_lock")
            if lock is None:
                BNXHandler._orq_lock = lock = _th.Lock()
            if not lock.acquire(blocking=False):
                self._json_response(409, {"error": "ya hay un proceso en curso; espera a que termine"})
                return
            try:
                out_dir = os.path.join(root, "output", proj)
                filas = _orq.convertir_pendientes(ab, out_dir, solo=mp)
                if not filas:
                    self._json_response(404, {"error": f"{mp}: no esta en la carpeta o ya esta convertido"})
                    return
                rutas = _orq.regenerar(ab, out_dir)
                ok = all(r["ok"] for r in filas)
                self._json_response(200 if ok else 500, {
                    "ok": ok, "convertidos": filas,
                    "error": None if ok else filas[0]["err"],
                    "plans": [os.path.relpath(r, root) for r in rutas]})
            finally:
                lock.release()
            return

        if action == "code":
            # Codigo generado de un paso (solo lectura, solo <grafo>_<target>.py bajo output/).
            cp = self._orq_safe(data.get("file"), "output", r"[\w.\-]+_(?:spark|glue|flink|python)\.py")
            if not cp or not os.path.isfile(cp):
                self._json_response(404, {"error": "codigo no encontrado"})
                return
            limit = 400 * 1024
            size = os.path.getsize(cp)
            with open(cp, "r", encoding="utf-8", errors="replace") as f:
                text = f.read(limit)
            self._json_response(200, {"name": os.path.basename(cp), "size": size,
                                      "truncated": size > limit, "code": text})
            return

        if action == "componer":
            # Plan de planes: {planes: [file, ...] (en orden), nombre, cadena?}
            planes = data.get("planes")
            if not isinstance(planes, list) or len(planes) < 2:
                self._json_response(400, {"error": "elige al menos 2 planes"})
                return
            rutas = []
            for p in planes:
                fpp = self._orq_safe(p, "output", orq_re)
                if not fpp or not os.path.isfile(fpp):
                    self._json_response(400, {"error": f"plan invalido: {p!r}"})
                    return
                rutas.append(fpp)
            if len({os.path.dirname(r) for r in rutas}) != 1:
                self._json_response(400, {"error": "todos los planes deben ser del mismo proyecto"})
                return
            try:
                o = _orq.componer(str(data.get("nombre") or ""), rutas,
                                  en_cadena=data.get("cadena", True) is not False)
            except (ValueError, OSError, KeyError) as e:
                self._json_response(400, {"error": str(e)})
                return
            out = _orq.save_all({o["nombre"]: o}, os.path.dirname(rutas[0]))[0]
            self._json_response(200, {"ok": True, "file": os.path.relpath(out, root)})
            return

        if action == "nueva":
            # Orquestacion desde cero (sin .plan): output/<proyecto>/orquestacion_<nombre>.json
            try:
                out = _orq.nueva(str(data.get("nombre") or ""), str(data.get("proyecto") or ""),
                                 base=os.path.join(root, "output"))
            except (ValueError, OSError) as e:
                self._json_response(400, {"error": str(e)})
                return
            self._json_response(200, {"ok": True, "file": os.path.relpath(out, root)})
            return

        if action == "jobs":
            # Jobs ya convertidos del proyecto (para agregar un paso "grafo" a mano)
            proj = str(data.get("proyecto") or "")
            if not re.fullmatch(proj_re, proj):
                self._json_response(400, {"error": "proyecto invalido"})
                return
            odir = os.path.join(root, "output", proj)
            jobs = sorted(os.path.relpath(f, root) for f in _glob.glob(os.path.join(odir, "*_spark.py")))
            self._json_response(200, {"jobs": jobs})
            return

        # ---- Entorno del Orquestador (ZIP offline Python 3.11 / PySpark 3.5) ----
        # IMPORTANTE: se chequea ANTES de la accion "estado" de orq_runner para que
        # /entorno/estado no caiga en el handler de ejecucion real.
        _entorno_sufijos = ("/entorno/estado", "/entorno/bajar", "/entorno/zip")
        _entorno_match = next((s for s in _entorno_sufijos if path.rstrip("/").endswith(s)), None)
        if _entorno_match:
            self._handle_orq_entorno(_entorno_match.lstrip("/"), data)
            return

        # ---- Ejecucion REAL en segundo plano (solo desde esta maquina) ----
        if action in ("preflight", "ejecutar", "estado", "cancelar", "activo"):
            from src import orq_runner as _rn
            bloqueo = self._orq_local_only()
            if bloqueo:
                self._json_response(403, {"ok": False, "error": bloqueo})
                return
            try:
                if action == "estado":
                    self._json_response(200, _rn.estado(str(data.get("run") or ""), data.get("offset", 0)))
                    return
                if action == "cancelar":
                    self._json_response(200, _rn.cancelar(str(data.get("run") or "")))
                    return
                if action == "activo":
                    r = _rn.activo()
                    self._json_response(200, {"ok": True, "run": r.id if r else None,
                                              "plan": os.path.relpath(r.plan, root) if r else None})
                    return
                rel = data.get("plan_json") or data.get("file")
                pf = (self._orq_safe(rel, "output", orq_re) or self._orq_safe(rel, "abinitio", orq_re))
                if not pf or not os.path.isfile(pf):
                    self._json_response(400, {"ok": False, "error": "plan invalido (debe ser un "
                                              "orquestacion_*.json dentro de output/ o abinitio/)"})
                    return
                with open(pf, "r", encoding="utf-8") as f:
                    plan = json.load(f)
                _orq.validar_plan(plan)
                if action == "preflight":
                    p = _rn.validar_solicitud(plan, data, crear_base=False)
                    ok_dry, dry = _rn.dry_run(plan, p)
                    checks = _rn.preflight(plan, p)
                    self._json_response(200, {
                        "ok": True, "params": p, "dry_run": dry, "dry_ok": ok_dry, "checks": checks,
                        "bloqueado": any(c["nivel"] == "error" for c in checks)})
                    return
                # ejecutar: exige confirmacion explicita (la GUI la pide tras mostrar el dry-run)
                if data.get("confirmado") is not True:
                    self._json_response(400, {"ok": False, "error": "falta la confirmacion (confirmado: true)"})
                    return
                p = _rn.validar_solicitud(plan, data, crear_base=True)
                checks = _rn.preflight(plan, p)
                if any(c["nivel"] == "error" for c in checks):
                    self._json_response(412, {"ok": False, "checks": checks, "error": next(
                        c["msg"] for c in checks if c["nivel"] == "error")})
                    return
                run = _rn.iniciar(pf, p)
                self._json_response(200, {"ok": True, "run": run.id, "params": p, "checks": checks})
            except _rn.RunError as e:
                self._json_response(e.status, {"ok": False, "error": str(e), **e.extra})
            except (ValueError, KeyError, TypeError) as e:
                self._json_response(400, {"ok": False, "error": str(e)})
            return

        fp = self._orq_safe(data.get("file"), "output", orq_re)
        if not fp:
            self._json_response(400, {"error": "archivo invalido (debe ser output/**/orquestacion_*.json)"})
            return

        if action in ("ubicacion", "abrir_carpeta"):
            # Donde viven en disco el plan y su DAG de Airflow (siempre en output/<proyecto>/).
            # 'abrir_carpeta' lanza el explorador del SO: solo desde esta maquina y solo dentro de output/.
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            carpeta = os.path.dirname(fp)
            if action == "abrir_carpeta":
                bloqueo = self._orq_local_only()
                if bloqueo:
                    self._json_response(403, {"ok": False, "error": bloqueo})
                    return
                st, res = _orq_abrir_carpeta(root, carpeta)
                self._json_response(st, res)
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            try:
                dag = os.path.join(carpeta, re.sub(r"[^\w.\-]", "_", "dag_" + _orq.dag_id_de(plan)[len("bnx_"):] + ".py"))
            except (ValueError, KeyError, TypeError):
                dag = ""
            self._json_response(200, {"ok": True, "plan": fp, "carpeta": carpeta, "dag": dag,
                                      "dag_existe": bool(dag) and os.path.isfile(dag)})
            return

        if action in ("params", "pset_exportar"):
            # Parametros del pset del plan / de un paso (solo lectura de abinitio/) y export del
            # .pset editado a output/<proyecto>/psets_editados/ (nunca sobre el original).
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            proj = os.path.basename(os.path.dirname(fp))
            ab = os.path.join(root, "abinitio", proj)
            paso = data.get("paso") or None
            try:
                if action == "params":
                    self._json_response(200, {"ok": True, **_orq.params_pset(plan, ab, paso)})
                    return
                bloqueo = self._orq_local_only()
                if bloqueo:
                    self._json_response(403, {"ok": False, "error": bloqueo})
                    return
                out_dir = os.path.join(root, "output", proj, "psets_editados")
                destino, texto = _orq.exportar_pset(plan, ab, out_dir, paso)
                self._json_response(200, {"ok": True, "file": os.path.relpath(destino, root),
                                          "name": os.path.basename(destino), "texto": texto})
            except (ValueError, OSError, KeyError) as e:
                self._json_response(400, {"ok": False, "error": str(e)})
            return

        if action.startswith("datagen_"):
            self._orq_datagen(action, data, root, orq_re)
            return
        if action in ("datos_estado", "datos_analizar", "datos_importar"):
            # Datos de entrada PROPIOS (src/datos_propios.py): estado por entrada externa,
            # validacion contra lo que espera el job e importacion a <base>/raw/<nombre>.
            from src import datos_propios as _dp
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            base = str(data.get("base_path") or "").strip() or str(
                (plan.get("ejecucion") or {}).get("base_path") or "").strip()
            if not base or base.startswith("s3://"):
                base = os.path.join(os.path.dirname(fp), "datos_sinteticos")
            bloqueo = self._orq_local_only()
            if bloqueo:
                self._json_response(403, {"ok": False, "error": bloqueo})
                return
            try:
                if action == "datos_estado":
                    self._json_response(200, {"ok": True, "base_path": base,
                                              "entradas": _dp.estado_entradas(plan, base),
                                              "max_mb": _dp.MAX_MB})
                    return
                kw = dict(mapeo=data.get("mapeo") if isinstance(data.get("mapeo"), dict) else None,
                          delimitador=data.get("delimitador") or None,
                          cabecera=data.get("cabecera") if isinstance(data.get("cabecera"), bool) else None)
                if action == "datos_analizar":
                    self._json_response(200, {**_dp.analizar(plan, base, data.get("ruta"), data.get("fuente"), **kw),
                                              "base_path": base})
                    return
                res = _dp.importar(plan, base, data.get("ruta"), data.get("fuente"),
                                   aceptar_avisos=data.get("aceptar_avisos") is True,
                                   sobrescribir=data.get("sobrescribir") is True, **kw)
                real = os.path.realpath(base)
                if plan.get("ejecucion", {}).get("base_path") != real:
                    plan.setdefault("ejecucion", {})["base_path"] = real
                    with open(fp, "w", encoding="utf-8") as f:
                        json.dump(plan, f, indent=2, ensure_ascii=False)
                self._json_response(200, {**res, "base_path": real})
            except _dp.DatosError as e:
                self._json_response(409 if e.extra.get("codigo") == "existe" else 400,
                                    {"ok": False, "error": str(e), **e.extra})
            except (ValueError, OSError, KeyError, TypeError) as e:
                self._json_response(400, {"ok": False, "error": str(e)})
            return

        if action == "get":
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            try:
                order = _orq.topo_order(plan.get("steps", []))
            except ValueError as e:
                order = []
                plan["_warning"] = str(e)
            self._json_response(200, {"plan": plan, "order": order})
            return

        if action in ("save", "sugerir"):
            # Solo se aplica lo editable (ver orquestador.fusionar_edicion): la accion de
            # cada paso (que se ejecuta) y los pasos no se aceptan desde la GUI.
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                stored = json.load(f)
            try:
                nuevo = _orq.fusionar_edicion(stored, data.get("plan"))
                if action == "sugerir":
                    links = _orq.sugerir_enlaces(nuevo["steps"], nuevo.get("enlaces"))
                    self._json_response(200, {"enlaces": links})
                    return
                order = _orq.topo_order(nuevo["steps"])
            except (ValueError, KeyError, TypeError) as e:
                self._json_response(400, {"error": str(e)})
                return
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(nuevo, f, indent=2, ensure_ascii=False)
            self._json_response(200, {"ok": True, "order": order})
            return

        if action == "datos":
            # Datos sinteticos de entrada. Desde la GUI el destino es FIJO
            # (<carpeta del plan>/datos_sinteticos), no una ruta libre: el server
            # tiene CORS abierto y no debe escribir donde diga el cliente.
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            base = os.path.join(os.path.dirname(fp), "datos_sinteticos")
            if str(data.get("base_path") or "").strip():
                # base_path elegido por el usuario (para ejecutar de verdad con esos datos):
                # solo desde esta maquina, ruta local absoluta (Windows: C:\\x\\, C:/x/ ...)
                bloqueo = self._orq_local_only()
                if bloqueo:
                    self._json_response(403, {"ok": False, "error": bloqueo})
                    return
                base, err = _orq.validar_base_path(str(data["base_path"]), crear=True)
                if err or "://" in base:
                    self._json_response(400, {"ok": False, "error": f"base_path: {err or 'datos sinteticos requiere una ruta local'}"})
                    return
            try:
                n_rows = max(1, min(int(data.get("filas", 20)), 10000))
                solo = data.get("solo_rutas")
                solo = [x for x in solo if isinstance(x, str)] if isinstance(solo, list) else None
                seed = int(data.get("seed", 42))
                rep = _orq.generar_datos(plan, base, n_rows=n_rows, seed=seed, solo_rutas=solo,
                                         sobrescribir=bool(data.get("sobrescribir")),
                                         sobrescribir_propios=data.get("sobrescribir_propios") is True)
            except (ValueError, KeyError, TypeError) as e:
                self._json_response(400, {"ok": False, "error": str(e)})
                return
            except ImportError as e:
                self._json_response(500, {"ok": False, "error": f"falta dependencia: {e}"})
                return
            # Deja el plan apuntando a esos datos para la ejecucion real / Airflow
            plan.setdefault("ejecucion", {})["base_path"] = base
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(plan, f, indent=2, ensure_ascii=False)
            motores = sorted({r["motor"] for r in rep if r.get("motor")})
            self._json_response(200, {"ok": True, "base_path": base, "reporte": rep, "motores": motores})
            return

        if action == "airflow":
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            try:
                code = _orq.generar_airflow(plan)
            except (ValueError, KeyError, TypeError) as e:
                self._json_response(400, {"error": str(e)})
                return
            # nombre por ORQUESTACION (no por plan): las variantes por pset no se pisan
            name = "dag_" + _orq.dag_id_de(plan)[len("bnx_"):] + ".py"
            self._json_response(200, {"name": re.sub(r"[^\w.\-]", "_", name), "code": code})
            return

        if action == "run":
            # DRY-RUN: no ejecuta nada (la ejecucion real es la accion 'ejecutar').
            if not os.path.isfile(fp):
                self._json_response(404, {"error": "no existe"})
                return
            with open(fp, "r", encoding="utf-8") as f:
                plan = json.load(f)
            buf = _io.StringIO()
            try:
                with _ctx.redirect_stdout(buf):
                    ok = _orq.ejecutar(plan, real=False)
            except (ValueError, KeyError, TypeError) as e:
                self._json_response(400, {"error": str(e)})
                return
            self._json_response(200, {"ok": bool(ok), "output": buf.getvalue()})
            return

        self._json_response(404, {"error": "accion desconocida"})

    def _handle_orq_entorno(self, action, data=None):
        """Endpoints del 'Entorno del Orquestador' (ZIP offline RHEL 8 Python 3.11):
          GET  orquestador/entorno/estado   — estado del cache (pyspark/ciencia/banco)
          POST orquestador/entorno/bajar    — lanza bajada del vendor (como /vendor/prepare)
          POST orquestador/entorno/zip      — genera el ZIP; responde token + descarga por /export/download
        'data' ya fue leido por _handle_orquestador; NO releer self.rfile.
        """
        if data is None:
            data = {}
        from src import orq_entorno as _oe
        if action == "entorno/estado":
            try:
                est = _oe.estado_cache()
                self._json_response(200, {"ok": True, **est})
            except Exception as e:
                self._json_response(500, {"ok": False, "error": str(e)})
            return

        # Las acciones de escritura son solo desde localhost
        bloqueo = self._orq_local_only()
        if bloqueo:
            self._json_response(403, {"ok": False, "error": bloqueo})
            return

        if action == "entorno/bajar":
            # Lanza la bajada del vendor (pyspark-py3.11.zip + ciencia-linux-py3.11.zip)
            # usando el mismo job/log que el boton 'Bajar desde GitHub' de MLOps.
            cmd = [sys.executable, "-B",
                   os.path.join(os.path.dirname(os.path.abspath(__file__)), "preparar_vendor.py"),
                   "--python", "3.11", "--plataformas", "linux"]
            if data.get("desde_github"):
                cmd.append("--desde-github")
            st, payload = self._vendor_job_lanzar(cmd, ["3.11"])
            self._json_response(st, payload)
            return

        if action == "entorno/zip":
            # Genera el ZIP offline y lo deja en /tmp/bnx_bundles/<token>.zip
            variante = str(data.get("variante") or "minimo")
            if variante not in ("minimo", "completo"):
                variante = "minimo"
            spark_conf = data.get("spark_conf") if isinstance(data.get("spark_conf"), dict) else None
            logs = []
            try:
                zip_data, sha256, nombre = _oe.generar_zip(
                    variante=variante, spark_conf=spark_conf,
                    log=lambda m: logs.append(m))
                import uuid as _uuid
                token = _uuid.uuid4().hex
                tmpdir = os.path.join(tempfile.gettempdir(), "bnx_bundles")
                os.makedirs(tmpdir, exist_ok=True)
                zip_path = os.path.join(tmpdir, token + ".zip")
                name_path = os.path.join(tmpdir, token + ".name")
                with open(zip_path, "wb") as fh:
                    fh.write(zip_data)
                with open(name_path, "w", encoding="utf-8") as fh:
                    fh.write(nombre)
                mb = round(len(zip_data) / 1048576.0, 1)
                self._json_response(200, {
                    "ok": True, "token": token, "filename": nombre,
                    "size": len(zip_data), "mb": mb, "sha256": sha256,
                    "variante": variante,
                    "download_url": f"/export/download?token={token}",
                    "log": logs,
                })
            except (BrokenPipeError, ConnectionResetError):
                raise
            except Exception as e:
                self._json_response(500, {"ok": False, "error": str(e), "log": logs})
            return

        self._json_response(404, {"ok": False, "error": "accion desconocida"})

    def _handle_quality_get(self):
        """Devuelve el reporte COMPLETO de un id (para reimprimir en la GUI)."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = {}
        rid = (data.get("id") or "").strip()
        if not re.fullmatch(r"[0-9A-Za-z_]+", rid or ""):
            self._json_response(400, {"error": "id invalido"})
            return
        fp = os.path.join(self._quality_dir(), rid + ".json")
        if not os.path.isfile(fp):
            self._json_response(404, {"error": "reporte no encontrado"})
            return
        with open(fp, "r", encoding="utf-8") as f:
            self._json_response(200, json.load(f))

    def _handle_quality_download(self):
        """Descarga un reporte guardado en html/csv/json. ?id=..&fmt=.."""
        from urllib.parse import urlparse as _up, parse_qs as _pq
        qs = _pq(_up(self.path).query)
        rid = (qs.get("id", [""])[0] or "").strip()
        fmt = (qs.get("fmt", ["html"])[0] or "html").lower()
        if not re.fullmatch(r"[0-9A-Za-z_]+", rid or "") or fmt not in ("html", "csv", "json"):
            self._json_response(400, {"error": "parametros invalidos"})
            return
        fp = os.path.join(self._quality_dir(), rid + "." + fmt)
        if not os.path.isfile(fp):
            self._json_response(404, {"error": "archivo no encontrado"})
            return
        with open(fp, "rb") as f:
            data = f.read()
        ctype = {"html": "text/html", "csv": "text/csv", "json": "application/json"}[fmt]
        self._binary_response(data, f"calidad_{rid}.{fmt}", content_type=ctype)

    def _handle_pure_bundle(self):
        """Arma un ZIP del job Python PURO para correrlo fuera: main.py + app.py
        (FastAPI) + README.md (guia 'como correr') + data/ con CSV de lookup
        sinteticos de ejemplo. Body JSON: {source|source_token|code, lang}."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        try:
            src_code, lang = self._resolve_source_and_lang(data)
            if not src_code.strip():
                self._json_response(400, {"error": "Se requiere el fuente (source o source_token)."})
                return
            from src.direct_transpiler import (transpile_direct as _td,
                                               fastapi_app_code, readme_text)
            code = data.get("code") or ""
            if "def procesa_entidad" not in code:
                code = _td(src_code, lang, pure=True)["code"]  # exige Python puro
            # Schema para listar lookups + generar CSV de ejemplo.
            from src.transactional_harness import _extract_lookup_schema, _write_lookup_csvs
            try:
                schema = _extract_lookup_schema(src_code, lang)
            except Exception:
                schema = {}
            lookups = list(schema.keys())

            import io as _io, zipfile as _zip, tempfile as _tf, os as _os, shutil as _sh
            buf = _io.BytesIO()
            with _zip.ZipFile(buf, "w", _zip.ZIP_DEFLATED) as z:
                z.writestr("main.py", code)
                z.writestr("app.py", fastapi_app_code("main", lang))
                z.writestr("README.md", readme_text(lang, lookups))
                z.writestr("requirements.txt", "pandas\nfastapi\nuvicorn\n")
                # CSV de lookup sinteticos de ejemplo en data/.
                tmpd = _tf.mkdtemp(prefix="bnx_pb_")
                try:
                    written = _write_lookup_csvs(_os.path.join(tmpd, "data"), schema, 5) if schema else {}
                    for name, info in written.items():
                        p = info.get("path")
                        if p and _os.path.isfile(p):
                            with open(p, "r", encoding="utf-8") as cf:
                                z.writestr("data/" + name.lower() + ".csv", cf.read())
                finally:
                    _sh.rmtree(tmpd, ignore_errors=True)
            data_bytes = buf.getvalue()
            self._binary_response(data_bytes, f"bnx_{lang}_pure_job.zip")
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})

    def _attach_optimized(self, result, target):
        """Pasa el PySpark generado por el optimizador (cache/broadcast/coalesce)
        y adjunta el resultado al dict 'result' SIN perder el codigo original:
          - result['optimized_code']: codigo refactorizado/optimizado
          - result['optimizations']: lista de cambios aplicados
          - result['optimization_summary']: conteo por regla
        Solo aplica a PySpark (target 'spark'); para otros targets no hace nada.
        Es best-effort: si falla, deja el result intacto."""
        try:
            if target != "spark":
                return
            code = result.get("code") or ""
            if not code.strip():
                return
            # GUARD de tamaño: el optimizador tiene costo super-lineal y con
            # codigos enormes (grafos de decenas de miles de nodos) se cuelga
            # (>10 min). Para esos casos saltamos la optimizacion automatica: el
            # codigo base ya es correcto y descargable. El usuario puede optimizar
            # a mano con /optimize si lo necesita en un fragmento.
            # OJO: medimos el tamaño del codigo COMPLETO (code_full_bytes), no el
            # recortado para la vista: si no, optimizariamos el prefijo truncado
            # y mandariamos un optimized_code redundante que infla el JSON.
            full_bytes = result.get("code_full_bytes") or len(code)
            n_lines = code.count("\n") + 1
            if result.get("code_truncated") or n_lines > 20000 or full_bytes > 1_500_000:
                result["optimization_skipped"] = True
                result["optimization_skip_reason"] = (
                    f"Código muy grande ({full_bytes:,} bytes): se omitió la optimización "
                    "automática para no bloquear. El código generado es correcto.")
                print(f"  [opt] omitida por tamaño: {full_bytes} bytes")
                return
            opt = optimize_pyspark(code, include_coalesce=True)
            if opt and opt.get("code"):
                result["optimized_code"] = opt["code"]
                result["optimizations"] = opt.get("changes", [])
                result["optimization_summary"] = opt.get("summary", {})
                result["optimization_count"] = opt.get("total_changes", 0)
        except Exception as e:
            print(f"  [cobol/algol] optimizacion omitida: {e}")

    def _handle_convert(self):
        """Convierte codigo legacy AUTODETECTANDO el lenguaje (COBOL/ALGOL/Ab Initio).

        El usuario no elige el tipo: se detecta por extension y/o contenido via
        src.lang_detect.detect_language y se despacha al parser correcto.

        Acepta multipart (campo/archivo 'code' o 'file') o JSON ({"code": "...",
        "filename": "...", "target": "spark"}). Opcional 'force_language' para
        forzar el ruteo (cobol|algol|abinitio) cuando la autodeteccion falla.

        Devuelve el mismo shape que /compile mas:
          - detected_language: lenguaje detectado (o forzado)
          - detect_scores: puntuacion por lenguaje (diagnostico)
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        tmp_path = None
        try:
            src_code = ""
            filename = ""
            target = "spark"
            force_language = ""

            if "multipart/form-data" in content_type:
                fields, file_parts = parse_multipart(body, content_type)
                # El archivo puede venir como 'code' o 'file'. Tomamos el primero
                # disponible y recuperamos su nombre si parse_multipart lo expone.
                for key in ("code", "file", "cobol", "algol", "mp"):
                    if key in file_parts:
                        # parse_multipart guarda el nombre real en '{campo}_filename'.
                        filename = fields.get(f"{key}_filename", "") or ""
                        # Puede venir como texto plano o como ZIP (p.ej. un .CBL/
                        # .alg que empaqueta VARIOS fuentes). Pasamos el nombre del
                        # archivo para que, si el ZIP trae un miembro homonimo, se
                        # extraiga ESE (abrir el .alg -> ALGOL, el .CBL -> COBOL).
                        src_code = extract_source_from_bytes(file_parts[key], prefer_name=filename)
                        break
                else:
                    src_code = fields.get("code", "") or ""
                if not filename:
                    filename = fields.get("filename", "") or ""
                target = (fields.get("target", "") or "spark").lower()
                force_language = (fields.get("force_language", "") or "").lower()
            else:
                try:
                    data = json.loads(body.decode("utf-8", errors="replace"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._json_response(400, {"error": "Invalid request format"})
                    return
                src_code = data.get("code", "") or ""
                filename = data.get("filename", "") or ""
                target = (data.get("target", "") or "spark").lower()
                force_language = (data.get("force_language", "") or "").lower()

            if not src_code.strip():
                self._json_response(400, {"error": "Se requiere codigo fuente (campo 'code')."})
                return

            # Autodeteccion (o forzado manual si el usuario lo pidio).
            if force_language in ("cobol", "algol", "abinitio"):
                lang = force_language
                scores = {}
            else:
                lang, scores = detect_language(src_code, filename=filename)
                # Verificar por parseo real: corrige COBOL<->ALGOL mal detectado
                # (p.ej. un .dma/.alg que llega como COBOL y saldria vacio).
                lang, _corr = self._verify_lang(src_code, lang)
                if _corr:
                    scores = dict(scores or {}); scores["_corrected_to"] = lang

            print(f"  [convert] detectado='{lang}' scores={scores} archivo='{filename}'")

            # CODIGO GRANDE (COBOL/ALGOL): traduccion DIRECTA a PySpark procedural
            # (sin grafo). Evita la perdida del pipeline-por-grafo (tope de nodos,
            # aplanado) y produce un .py completo y fiel al fuente.
            n_src_lines = src_code.count("\n") + 1
            if lang in ("cobol", "algol") and n_src_lines >= DIRECT_TRANSPILE_MIN_LINES:
                print(f"  [convert] codigo grande ({n_src_lines} lineas) -> traductor DIRECTO {lang}")
                self._direct_transpile_response(src_code, lang, scores, target=target)
                return

            if lang == "cobol":
                tmp_path = self._save_temp(src_code, ".cbl")
                graph = cobol_to_graph(parse_cobol(tmp_path))
            elif lang == "algol":
                tmp_path = self._save_temp(src_code, ".alg")
                graph = algol_to_graph(parse_algol(tmp_path))
            elif lang == "abinitio":
                # Ab Initio: el .mp va directo a _compile_graph (sin xfr/dml aparte).
                compiled = self._compile_graph(src_code, "", "", target=target)
                result = dict(compiled)
                result["detected_language"] = lang
                result["detect_scores"] = scores
                result["target"] = target
                self._attach_optimized(result, target)
                self._json_response(200, result)
                return
            else:
                self._json_response(422, {
                    "error": "No se pudo detectar el lenguaje del codigo.",
                    "detected_language": "unknown",
                    "detect_scores": scores,
                    "hint": "Usa force_language=cobol|algol|abinitio para forzarlo.",
                })
                return

            compiled = self._compile_graph(
                graph["mp"], graph["xfr"], graph["dml"], target=target
            )
            result = dict(compiled)
            self._attach_generated_sources(result, graph)
            result["target"] = target
            result["detected_language"] = lang
            result["detect_scores"] = scores
            self._attach_optimized(result, target)
            self._json_response(200, result)

        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _handle_cobol(self):
        """Convierte COBOL (.cbl) directo a PySpark (u otro target).

        Flujo: parse_cobol -> cobol_to_graph (.mp/.xfr/.dml) -> _compile_graph.
        Por DEFECTO target='spark' (PySpark puro, COBOL -> PySpark directo).
        Acepta el COBOL por multipart (campo/archivo 'cobol') o por JSON
        ({"cobol": "..."}). Opcional 'target' (spark|glue|flink).
        Devuelve el mismo shape que /compile mas los .mp/.xfr/.dml generados.
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        cobol_path = None
        try:
            cobol_src = ""
            target = "spark"  # COBOL -> PySpark directo por defecto
            if "multipart/form-data" in content_type:
                fields, file_parts = parse_multipart(body, content_type)
                if "cobol" in file_parts:
                    # Puede venir como texto o como ZIP (.CBL empaquetado). El
                    # helper detecta el ZIP y extrae el miembro COBOL real
                    # (usando el nombre del archivo si el ZIP trae homonimo).
                    _fn = fields.get("cobol_filename", "") or fields.get("filename", "") or ""
                    cobol_src = extract_source_from_bytes(file_parts["cobol"], prefer_name=_fn)
                else:
                    cobol_src = fields.get("cobol", "") or ""
                target = (fields.get("target", "") or "spark").lower()
            else:
                try:
                    data = json.loads(body.decode("utf-8", errors="replace"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._json_response(400, {"error": "Invalid request format"})
                    return
                cobol_src = data.get("cobol", "") or data.get("code", "") or ""
                target = (data.get("target", "") or "spark").lower()

            if not cobol_src.strip():
                self._json_response(400, {"error": "Se requiere codigo COBOL (campo 'cobol')."})
                return

            # Verificar lenguaje por parseo real: si el 'cobol' recibido en
            # realidad parsea mucho mejor como ALGOL (p.ej. un .dma/.alg que
            # saldria vacio como COBOL), redirigir al flujo ALGOL.
            _lang, _corr = self._verify_lang(cobol_src, "cobol")
            if _corr and _lang == "algol":
                print("  [cobol] el fuente es ALGOL -> redirijo a _direct ALGOL")
                self._direct_transpile_response(cobol_src, "algol",
                                                {"cobol": 0, "algol": 1, "abinitio": 0},
                                                target=target)
                return

            # COBOL GRANDE: traduccion DIRECTA a PySpark (sin grafo).
            n_src_lines = cobol_src.count("\n") + 1
            if n_src_lines >= DIRECT_TRANSPILE_MIN_LINES:
                print(f"  [cobol] codigo grande ({n_src_lines} lineas) -> traductor DIRECTO")
                self._direct_transpile_response(cobol_src, "cobol",
                                                {"cobol": 1, "algol": 0, "abinitio": 0},
                                                target=target)
                return

            # 1) COBOL -> grafo (.mp/.xfr/.dml). parse_cobol lee de un archivo.
            cobol_path = self._save_temp(cobol_src, ".cbl")
            parsed = parse_cobol(cobol_path)
            graph = cobol_to_graph(parsed)

            # 2) grafo -> codigo del target (spark por defecto -> PySpark directo).
            compiled = self._compile_graph(
                graph["mp"], graph["xfr"], graph["dml"], target=target
            )

            # 3) Respuesta: codigo + grafo generado (para inspeccion/descarga).
            result = dict(compiled)
            self._attach_generated_sources(result, graph)
            result["target"] = target
            # 4) Refactor/optimizacion del PySpark generado (cache/broadcast/coalesce).
            self._attach_optimized(result, target)
            self._json_response(200, result)

        except ValueError as ve:
            # ZIP corrupto u otro problema de entrada -> 400 con mensaje claro.
            self._json_response(400, {"error": str(ve), "errors": [str(ve)],
                                      "nodes": [], "edges": [], "warnings": []})
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})
        finally:
            if cobol_path:
                try:
                    os.unlink(cobol_path)
                except OSError:
                    pass

    def _handle_algol(self):
        """Convierte ALGOL (Unisys MCP/.alg) directo a PySpark (u otro target).

        Flujo: parse_algol -> algol_to_graph (.mp/.xfr/.dml) -> _compile_graph.
        Por DEFECTO target='spark' (ALGOL -> PySpark directo). Acepta el ALGOL por
        multipart (campo/archivo 'algol') o por JSON ({"algol": "..."}). Opcional
        'target'. Devuelve el mismo shape que /compile mas los .mp/.xfr/.dml."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        algol_path = None
        try:
            algol_src = ""
            target = "spark"  # ALGOL -> PySpark directo por defecto
            if "multipart/form-data" in content_type:
                fields, file_parts = parse_multipart(body, content_type)
                if "algol" in file_parts:
                    _fn = fields.get("algol_filename", "") or fields.get("filename", "") or ""
                    algol_src = extract_source_from_bytes(file_parts["algol"], prefer_name=_fn)
                else:
                    algol_src = fields.get("algol", "") or ""
                target = (fields.get("target", "") or "spark").lower()
            else:
                try:
                    data = json.loads(body.decode("utf-8", errors="replace"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._json_response(400, {"error": "Invalid request format"})
                    return
                algol_src = data.get("algol", "") or data.get("code", "") or ""
                target = (data.get("target", "") or "spark").lower()

            if not algol_src.strip():
                self._json_response(400, {"error": "Se requiere codigo ALGOL (campo 'algol')."})
                return

            # ALGOL GRANDE: traduccion DIRECTA a PySpark (sin grafo).
            n_src_lines = algol_src.count("\n") + 1
            if n_src_lines >= DIRECT_TRANSPILE_MIN_LINES:
                print(f"  [algol] codigo grande ({n_src_lines} lineas) -> traductor DIRECTO")
                self._direct_transpile_response(algol_src, "algol",
                                                {"cobol": 0, "algol": 1, "abinitio": 0},
                                                target=target)
                return

            algol_path = self._save_temp(algol_src, ".alg")
            parsed = parse_algol(algol_path)
            graph = algol_to_graph(parsed)

            compiled = self._compile_graph(
                graph["mp"], graph["xfr"], graph["dml"], target=target
            )

            result = dict(compiled)
            self._attach_generated_sources(result, graph)
            result["target"] = target
            # Refactor/optimizacion del PySpark generado (cache/broadcast/coalesce).
            self._attach_optimized(result, target)
            self._json_response(200, result)

        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": str(e)})
        finally:
            if algol_path:
                try:
                    os.unlink(algol_path)
                except OSError:
                    pass

    def _handle_model_run(self):
        """Ejecuta el Framework de Modelos (operacionalizacion) y devuelve el
        resultado: pipeline, manifest (SHA-256 + cifrado + firma Ed25519), audit,
        codigo generado, PMML, correos y 'deployable'. Ademas corre la DEMO de
        integridad (altera el codigo -> rechazo por hash mismatch -> restaura).

        Body JSON (todo opcional):
          {"yaml": "<config>", "csv": "<dataset>", "train": true}
        Si no se envia nada, usa el modelo/datos de ejemplo (riesgo crediticio).
        """
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        yaml_src = csv_src = None
        train = True
        try:
            if content_type.startswith("application/json") and body.strip():
                data = json.loads(body.decode("utf-8", errors="replace"))
                yaml_src = data.get("yaml") or None
                csv_src = data.get("csv") or None
                if "train" in data:
                    train = bool(data.get("train"))
        except Exception:
            pass

        try:
            from src.model_framework import run_framework, verify_manifest
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {
                "error": "Framework de Modelos no disponible: "
                         f"{type(e).__name__}: {e}. Instala pyyaml, cryptography, "
                         "xgboost y scikit-learn en el venv."})
            return

        work_dir = None
        try:
            import tempfile
            work_dir = tempfile.mkdtemp(prefix="bnx_modelfw_")
            result = run_framework(config_yaml=yaml_src, data_csv=csv_src,
                                   work_dir=work_dir, train_model=train)

            # DEMO de control de integridad: alterar el codigo generado, verificar
            # (debe RECHAZAR por hash mismatch) y restaurar (vuelve a deployable).
            try:
                import os as _os
                from pathlib import Path as _P
                wd = _P(result["work_dir"])
                mp = wd / "generated" / "execution_manifest.json"
                pk = wd / "secrets" / "demo_ed25519_public.pem"
                code = wd / "generated" / "generated_score.py"
                original = code.read_text(encoding="utf-8")
                code.write_text(original + "\n# cambio no autorizado (demo)\n", encoding="utf-8")
                tampered = verify_manifest(str(mp), str(pk))
                code.write_text(original, encoding="utf-8")
                restored = verify_manifest(str(mp), str(pk))
                result["integrity_demo"] = {
                    "tampered": tampered,       # deployable False + error hash mismatch
                    "restored": restored,       # deployable True
                }
            except Exception as e:
                result["integrity_demo"] = {"error": f"{type(e).__name__}: {e}"}

            # No devolvemos work_dir real al cliente (ruta interna); lo limpiamos.
            result.pop("work_dir", None)
            self._json_response(200, result)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})
        finally:
            if work_dir and os.path.isdir(work_dir):
                import shutil
                shutil.rmtree(work_dir, ignore_errors=True)

    def _handle_analyze(self):
        """Analisis de calidad (estilo Sonar) del codigo, SOLO RECOMENDACIONES.
        No modifica nada. Body JSON {"code": "<pyspark>"}. Devuelve
        {ok, findings:[{rule,category,severity,line,message}], summary}.
        Cero dependencias obligatorias (usa ast de la stdlib)."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        code = data.get("code", "") or ""
        if not code.strip():
            self._json_response(400, {"error": "Falta 'code' para analizar."})
            return
        try:
            from src.code_review import review_code
            result = review_code(code)
            self._json_response(200, result)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_datasource_fetch(self):
        """Trae datos de una fuente externa (Cloudera/Hive/Impala, Teradata) para
        pruebas PUNTUALES en Data Sintetica. CLAVE: las filas se ENMASCARAN con la
        libreria de PII ANTES de devolverse — el dato real nunca sale de aqui.

        Body JSON:
          {"source_type":"teradata|hive|impala","conn":{url|host|port|database|user|password},
           "table":"...", "query":"...", "limit":50, "driver_jar":"/ruta/driver.jar",
           "columns":[{"name","pii"}]}
        Respuesta: {ok, n, columns, rows} con rows ya ENMASCARADAS."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json_response(400, {"error": "Invalid JSON body"})
            return
        try:
            from src.datasource import fetch_masked
            # apply_pii: por defecto True (enmascara). Solo False si la GUI lo
            # pide explicitamente (el usuario desactivo el PII a propósito).
            apply_pii = data.get("apply_pii")
            apply_pii = True if apply_pii is None else bool(apply_pii)
            result = fetch_masked(
                source_type=(data.get("source_type") or "jdbc"),
                conn=data.get("conn") or {},
                query=data.get("query"), table=data.get("table"),
                limit=data.get("limit", 50),
                driver_jar=data.get("driver_jar"),
                columns=data.get("columns"),
                timeout=int(data.get("timeout", 180)),
                apply_pii=apply_pii,
            )
            # Nunca devolvemos el password. Las filas vienen enmascaradas salvo que
            # el usuario haya desactivado el PII (apply_pii=False) a propósito.
            self._json_response(200, result)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json_response(500, {"error": f"{type(e).__name__}: {e}"})

    def _handle_model_examples(self):
        """Lista los ejemplos (config YAML + dataset CSV) disponibles para la
        seccion Modelos. Empareja cada config de src/model_framework/configs con
        su dataset por el 'data.input_file' declarado. Devuelve:
          {"examples": [{"id","name","model","features","yaml","csv"}]}"""
        import glob as _glob
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "src", "model_framework")
        cfg_dir = os.path.join(base, "configs")
        examples = []
        for cfg_path in sorted(_glob.glob(os.path.join(cfg_dir, "*.yml"))):
            try:
                yaml_src = open(cfg_path, encoding="utf-8").read()
                # Parse ligero sin depender de pyyaml para el listado.
                import re as _re
                def _grab(pat, default=""):
                    m = _re.search(pat, yaml_src)
                    return m.group(1).strip() if m else default
                # Nombre del MODELO (bloque 'model:', no 'framework:').
                model_name = _grab(r'model:\s*\n\s*name:\s*([\w-]+)', "modelo")
                input_file = _grab(r'input_file:\s*"?([^"\n]+)"?')
                feats = _grab(r'features:\s*\[([^\]]*)\]')
                csv_src = ""
                if input_file:
                    csv_path = os.path.join(base, input_file)
                    if os.path.isfile(csv_path):
                        csv_src = open(csv_path, encoding="utf-8").read()
                examples.append({
                    "id": os.path.splitext(os.path.basename(cfg_path))[0],
                    "name": model_name,
                    "features": [f.strip() for f in feats.split(",") if f.strip()],
                    "yaml": yaml_src,
                    "csv": csv_src,
                })
            except Exception as e:
                print(f"  [model/examples] omitido {cfg_path}: {e}")
        self._json_response(200, {"examples": examples})

    def _save_temp(self, content, suffix):
        if isinstance(content, bytes):
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, mode="wb")
            tmp.write(content)
        else:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, mode="w", encoding="utf-8", errors="replace")
            tmp.write(content)
        tmp.close()
        return tmp.name

    def _handle_vendor_status(self):
        """GET: que falta en el cache de vendor por version de Python (3.8 / 3.12)."""
        try:
            from src import vendor_cache as vc
            from src import vendor_modular as vm
            est = vc.estado(list(vc.VERSIONES_DEFAULT))
            host = vm.host_plataforma()
            est["host"] = {"plataforma": host, "python": vm.host_python()[0]}
            # piezas por version, con tamano (real si esta; si no, del manifiesto local/estimado)
            piezas = vm.seleccion(list(vc.VERSIONES_DEFAULT), [host, "linux"] if host != "linux" else ["linux"])
            est["piezas"] = vm.estado_piezas(vc.cache_dir(), piezas)
            est["job"] = _vendor_job_info()
            self._json_response(200, {"ok": True, **est})
        except Exception as e:
            self._json_response(500, {"ok": False, "error": str(e)})
    def _handle_vendor_prepare(self):
        """POST {versions: ["3.11"|"3.14"], piezas: {pyspark, ciencia_host, ciencia_linux}}: lanza
        preparar_vendor.py en background (funciona sin bash: es el boton de la UI, tambien en Windows)."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            data = json.loads(body.decode("utf-8", errors="replace")) if body else {}
            from src import vendor_cache as vc
            versions = [vc.norm_version(v) for v in (data.get("versions") or ["3.11"])]
        except Exception as e:
            self._json_response(400, {"ok": False, "error": str(e)})
            return
        with _VENDOR_JOB["lock"]:
            proc = _VENDOR_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_response(409, {"ok": False, "error": "Ya hay una preparacion en curso.",
                                          "job": _vendor_job_info()})
                return
            import subprocess as _sp
            log_path = os.path.join(tempfile.gettempdir(), "bnx_vendor_prepare.log")
            cmd = [sys.executable, "-B", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                      "preparar_vendor.py")]
            for v in versions:
                cmd += ["--python", v]
            if data.get("extra"):
                cmd.append("--extra")
            pz = data.get("piezas")
            if isinstance(pz, dict):
                from src import vendor_modular as _vm
                if not pz.get("pyspark", True):
                    cmd.append("--sin-pyspark")
                plats = ([_vm.host_plataforma()] if pz.get("ciencia_host", True) else []) + (
                    ["linux"] if pz.get("ciencia_linux", True) else [])
                plats = list(dict.fromkeys(plats))
                if plats:
                    cmd += ["--plataformas", ",".join(plats)]
                else:
                    cmd.append("--sin-ciencia")
            if data.get("podar") in ("mostrar", "si"):   # quitar del cache lo que no sea el minimo
                cmd += ["--podar", "--mostrar"] if data["podar"] == "mostrar" else ["--podar", "--si"]
            logf = open(log_path, "w", encoding="utf-8")
            _VENDOR_JOB.update({"proc": _sp.Popen(cmd, stdout=logf, stderr=_sp.STDOUT,
                                                  stdin=_sp.DEVNULL),
                                "log": log_path, "versions": versions, "logf": logf})
        self._json_response(200, {"ok": True, "job": _vendor_job_info()})
    # ---------------------------------------------------------- importar / subir piezas del vendor
    def _vendor_job_lanzar(self, cmd, versions):
        """Lanza preparar_vendor.py en background (mismo job/log que 'Bajar/generar cache').
        Devuelve (status_http, payload)."""
        with _VENDOR_JOB["lock"]:
            proc = _VENDOR_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                return 409, {"ok": False, "error": "Ya hay una preparacion/importacion en curso.",
                             "job": _vendor_job_info()}
            import subprocess as _sp
            log_path = os.path.join(tempfile.gettempdir(), "bnx_vendor_prepare.log")
            logf = open(log_path, "w", encoding="utf-8")
            _VENDOR_JOB.update({"proc": _sp.Popen(cmd, stdout=logf, stderr=_sp.STDOUT, stdin=_sp.DEVNULL),
                                "log": log_path, "versions": versions, "logf": logf})
        return 200, {"ok": True, "job": _vendor_job_info()}
    def _vendor_cmd_importar(self, ruta, data, borrar=False):
        from src import vendor_cache as vc
        version = vc.norm_version(data.get("version") or "3.11")
        cmd = [sys.executable, "-B", os.path.join(os.path.dirname(os.path.abspath(__file__)), "preparar_vendor.py"),
               "--importar", ruta, "--python", version]
        pz = data.get("piezas") if isinstance(data.get("piezas"), dict) else {}
        if not pz.get("pyspark", True):
            cmd.append("--sin-pyspark")
        # Por defecto SOLO la ciencia Linux (el paquete es para el servidor RHEL 8); host si se pide.
        from src import vendor_modular as _vm
        plats = (["linux"] if pz.get("ciencia_linux", True) else []) + (
            [_vm.host_plataforma()] if pz.get("ciencia_host", False) else [])
        plats = list(dict.fromkeys(plats))
        cmd += ["--plataformas", ",".join(plats)] if plats else ["--sin-ciencia"]
        if borrar:
            cmd.append("--borrar-origen")
        return cmd, [version]
    def _vendor_leer_json(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n > 1 << 20:
            raise ValueError("cuerpo demasiado grande")
        body = self.rfile.read(n) if n else b""
        return json.loads(body.decode("utf-8", errors="replace")) if body else {}
    def _handle_vendor_import(self):
        """POST {path, version, piezas}: importa piezas desde una RUTA LOCAL del servidor (el portal corre
        en la misma maquina): carpeta de release, ZIP de pieza, banco.zip / carpeta mex-lib, o la carpeta
        BNX_interno. Solo lectura de la ruta; solo desde localhost."""
        if self._vendor_bloqueado():
            return
        try:
            data = self._vendor_leer_json()
            ruta = str(data.get("path") or "").strip().strip('"')
            if not ruta or "\x00" in ruta:
                raise ValueError("indica la ruta (carpeta o ZIP)")
            ruta = os.path.expanduser(ruta)
            if not os.path.isabs(ruta):
                raise ValueError("la ruta debe ser ABSOLUTA (p.ej. C:\\Users\\yo\\Downloads\\BNX_interno_v3)")
            ruta = os.path.realpath(ruta)
            if not os.path.exists(ruta):
                raise ValueError("no existe: %s" % ruta)
            if not (os.path.isdir(ruta) or ruta.lower().endswith((".zip", ".tar.gz", ".whl"))):
                raise ValueError("debe ser una carpeta, un .zip o un mex-lib .tar.gz/.whl")
            if not os.access(ruta, os.R_OK):
                raise ValueError("sin permiso de lectura: %s" % ruta)
            cmd, versions = self._vendor_cmd_importar(ruta, data)
        except Exception as e:
            self._json_response(400, {"ok": False, "error": str(e)})
            return
        st, payload = self._vendor_job_lanzar(cmd, versions)
        self._json_response(st, payload)
    def _vendor_descartar_cuerpo(self, tope=64 << 20):
        """Lee y descarta el cuerpo de la peticion (hasta `tope`). Si el servidor responde y cierra sin
        leerlo, el navegador que aun esta subiendo recibe un reset y solo ve 'error de red'."""
        try:
            quedan = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            quedan = 0
        if quedan <= 0 or quedan > tope:
            return
        while quedan > 0:
            ch = self.rfile.read(min(4 << 20, quedan))
            if not ch:
                break
            quedan -= len(ch)
    def _vendor_bloqueado(self):
        """True (y ya respondio 403 con el motivo) si el cliente no puede importar piezas: solo localhost
        o BNX_PERMITIR_EJECUCION_REMOTA=1. Explica la salida por terminal del servidor."""
        bloqueo = self._orq_local_only()
        if not bloqueo:
            return False
        self._vendor_descartar_cuerpo()
        self.close_connection = True
        self._json_response(403, {"ok": False, "bloqueado": True, "error": (
            "Este servidor no acepta importar piezas desde otra maquina (%s). Opciones: (1) en el servidor, "
            "arranque el portal con BNX_PERMITIR_EJECUCION_REMOTA=1 (por ejemplo: "
            "BNX_PERMITIR_EJECUCION_REMOTA=1 python serve_ui.py); o (2) copie las piezas al servidor e "
            "importelas desde su terminal: python preparar_vendor.py --importar <carpeta|zip>" % bloqueo)})
        return True
    def _vendor_subidas_dir(self, lote):
        from src import vendor_cache as vc
        if not re.fullmatch(r"[0-9a-f]{8,64}", str(lote or "")):
            raise ValueError("lote invalido")
        return os.path.join(vc.cache_dir(), "_subidas", lote)
    def _handle_vendor_upload(self):
        """POST /vendor/upload?lote=<hex>&name=<archivo> con el CUERPO CRUDO del archivo (no multipart):
        se escribe por bloques de 4 MB a <cache>/_subidas/<lote>/<archivo>.part y se renombra al terminar.
        Limite BNX_UPLOAD_MAX_MB (default 2048). Solo desde localhost."""
        if self._vendor_bloqueado():
            return
        from urllib.parse import parse_qs as _pq
        from src import vendor_importar as _vi
        q = _pq(urlparse(self.path).query)
        if (q.get("check") or [""])[0] == "1":      # sondeo previo de la UI: solo confirma que se puede subir
            self._json_response(200, {"ok": True})
            return
        nombre = (q.get("name") or [""])[0]
        lote = (q.get("lote") or [""])[0]
        try:
            total = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            total = -1
        limite = int(float(os.environ.get("BNX_UPLOAD_MAX_MB") or 2048) * 1048576)
        error = None
        if not _vi.nombre_valido(nombre):
            error = (400, "nombre de archivo no valido: %r (solo .zip .whl .tar.gz .json o SHA256SUMS, sin rutas)" % nombre)
        elif total < 0:
            error = (411, "falta Content-Length")
        elif total > limite:
            error = (413, "el archivo pesa %.0f MB y el limite es %.0f MB (BNX_UPLOAD_MAX_MB)" % (total / 1048576.0, limite / 1048576.0))
        if error is None:
            try:
                destdir = self._vendor_subidas_dir(lote)
            except ValueError as e:
                error = (400, str(e))
        if error:
            # Cuerpos chicos se descartan (el cliente alcanza a leer el error); los enormes no se leen.
            if 0 < total <= 64 << 20:
                quedan = total
                while quedan > 0:
                    ch = self.rfile.read(min(4 << 20, quedan))
                    if not ch:
                        break
                    quedan -= len(ch)
            self.close_connection = True
            self._json_response(error[0], {"ok": False, "error": error[1]})
            return
        import hashlib as _hl
        os.makedirs(destdir, exist_ok=True)
        final = os.path.join(destdir, nombre)
        parcial = final + ".part"
        h, leido = _hl.sha256(), 0
        try:
            with open(parcial, "wb") as out:
                while leido < total:
                    chunk = self.rfile.read(min(4 << 20, total - leido))
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
                    leido += len(chunk)
            if leido != total:
                raise IOError("subida incompleta (%d de %d bytes)" % (leido, total))
            os.replace(parcial, final)
        except Exception as e:
            try:
                os.remove(parcial)
            except OSError:
                pass
            self.close_connection = True
            try:
                self._json_response(400, {"ok": False, "error": str(e)[:300]})
            except Exception:
                pass
            return
        self._json_response(200, {"ok": True, "name": nombre, "bytes": leido, "sha256": h.hexdigest()})
    def _handle_vendor_upload_import(self):
        """POST {lote, version, piezas}: verifica sha256 (SHA256SUMS / manifiesto, si vinieron) e importa lo
        subido con la misma logica que --importar; borra las subidas al terminar."""
        if self._vendor_bloqueado():
            return
        try:
            from src import vendor_importar as _vi
            data = self._vendor_leer_json()
            d = self._vendor_subidas_dir(data.get("lote"))
            if not os.path.isdir(d) or not [f for f in os.listdir(d) if not f.endswith(".part")]:
                raise ValueError("no hay archivos subidos en ese lote")
            malos = {k: v for k, v in _vi.verificar_sha(d).items() if v != "ok"}
            if malos:
                import shutil as _sh
                _sh.rmtree(d, ignore_errors=True)
                self._json_response(400, {"ok": False, "error": "sha256 no coincide: " + ", ".join(sorted(malos))
                                          + ". No se importo nada; vuelve a subir esos archivos.",
                                          "sha_malos": sorted(malos)})
                return
            cmd, versions = self._vendor_cmd_importar(d, data, borrar=True)
        except Exception as e:
            self._json_response(400, {"ok": False, "error": str(e)})
            return
        st, payload = self._vendor_job_lanzar(cmd, versions)
        self._json_response(st, payload)
    def _handle_vendor_upload_cancel(self):
        if self._vendor_bloqueado():
            return
        try:
            d = self._vendor_subidas_dir(self._vendor_leer_json().get("lote"))
        except Exception as e:
            self._json_response(400, {"ok": False, "error": str(e)})
            return
        import shutil as _sh
        _sh.rmtree(d, ignore_errors=True)
        self._json_response(200, {"ok": True})
    def _handle_vendor_prepare_log(self):
        self._json_response(200, {"ok": True, "job": _vendor_job_info(with_log=True)})
    # ---------------------------------------------------------- descargas del vendor (red interna)
    def _client_ip(self):
        return self.client_address[0]
    def _desc_admin(self):
        """Gestion (compartir/revocar/preparar): solo desde localhost, con Host local y sin Origin ajeno
        (evita que una pagina web cualquiera, o DNS rebinding, active el compartir)."""
        from src import vendor_descargas as vd
        host = (self.headers.get("Host") or "").strip().lower()
        hn = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        org = self.headers.get("Origin")
        ok = vd.es_local(self._client_ip()) and hn in ("localhost", "127.0.0.1", "::1") and (
            not org or urlparse(org).netloc.lower() == host)
        if not ok:
            try:       # vaciar el cuerpo: si no, al cerrar el socket el cliente recibe RST en vez del 403
                self.rfile.read(min(int(self.headers.get("Content-Length", 0) or 0), 65536))
            except (OSError, ValueError):
                pass
            self._json_response(403, {"ok": False, "error": "Solo se puede gestionar desde localhost del servidor."})
        return ok
    def _desc_log(self, msg):
        print("  [DESCARGA] " + msg, flush=True)
    def _desc_auth(self, clave):
        """(status, motivo); responde el error si no es 200."""
        from src import vendor_descargas as vd
        st, motivo = vd.autorizar(self._client_ip(), clave)
        if st != 200:
            self._desc_log("denegado ip=%s motivo=%s" % (self._client_ip(), motivo))
            msgs = {"desactivado": "Las descargas en red no estan activadas en este portal.",
                    "expirada": "La clave de descarga expiro.", "ip_no_permitida": "Tu IP no esta permitida.",
                    "demasiados_intentos": "Demasiados intentos fallidos; espera un minuto.",
                    "clave_requerida": "Falta la clave de descarga.", "clave_incorrecta": "Clave incorrecta."}
            self._json_response(st, {"ok": False, "motivo": motivo, "error": msgs.get(motivo, "Acceso denegado")})
        return st, motivo
    def _desc_body_json(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n > 65536:
            raise ValueError("cuerpo demasiado grande")
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
    def _handle_descargas_get(self, path):
        from src import vendor_descargas as vd
        from src import vendor_cache as vc
        sub = path.split("/vendor/descargas/", 1)[1]
        if sub.startswith("get/"):
            from urllib.parse import unquote
            self._desc_servir(unquote(sub[4:]), self.headers.get("X-BNX-Clave"))
            return
        if sub == "estado":
            local = vd.es_local(self._client_ip())
            if not local and self._desc_auth(self.headers.get("X-BNX-Clave"))[0] != 200:
                return
            try:
                comp = vd.estado_compartir()
                est = vd.estado_archivos(vc.cache_dir())
                arch = est["archivos"]
                if not local and not comp["incluir_banco"]:
                    arch = [a for a in arch if a["tipo"] != "banco"]
                out = {"ok": True, "local": local, "archivos": arch, "generado": est.get("generado"),
                       "commit": est.get("commit"), "desactualizado": est["desactualizado"],
                       "banco_habilitado": comp["incluir_banco"]}
                if local:
                    out["compartir"] = comp
                    out["job"] = _vendor_job_info(job=_DESC_JOB)
                    out["dir"] = vd.descargas_dir()
                self._json_response(200, out)
            except Exception as e:
                self._json_response(500, {"ok": False, "error": str(e)})
            return
        if sub == "prepare/log":
            if self._desc_admin():
                self._json_response(200, {"ok": True, "job": _vendor_job_info(with_log=True, job=_DESC_JOB)})
            return
        self.send_error(404, "Not found")
    def _handle_descargas_post(self, path):
        from src import vendor_descargas as vd
        sub = path.split("/vendor/descargas/", 1)[1]
        if sub.startswith("get/"):               # formulario del navegador: la clave va en el CUERPO, no en la URL
            from urllib.parse import unquote
            n = min(int(self.headers.get("Content-Length", 0) or 0), 4096)
            form = parse_qs((self.rfile.read(n) if n else b"").decode("utf-8", errors="replace"))
            self._desc_servir(unquote(sub[4:]), (form.get("clave") or [""])[0] or self.headers.get("X-BNX-Clave"))
            return
        if not self._desc_admin():
            return
        try:
            data = self._desc_body_json()
            if sub == "compartir":
                clave = vd.compartir(dias=data.get("dias") or vd.DIAS_DEFAULT, ips=data.get("ips"),
                                     incluir_banco=bool(data.get("incluir_banco")))
                self._desc_log("compartir activado (expira en %s dias)" % (data.get("dias") or vd.DIAS_DEFAULT))
                self._json_response(200, {"ok": True, "clave": clave, "compartir": vd.estado_compartir()})
            elif sub == "config":
                vd.configurar(ips=data.get("ips"), incluir_banco=data.get("incluir_banco"), dias=data.get("dias"))
                self._json_response(200, {"ok": True, "compartir": vd.estado_compartir()})
            elif sub == "revocar":
                vd.revocar()
                self._desc_log("compartir revocado")
                self._json_response(200, {"ok": True, "compartir": vd.estado_compartir()})
            elif sub == "prepare":
                self._descargas_prepare(bool(data.get("forzar")))
            else:
                self.send_error(404, "Not found")
        except ValueError as e:
            self._json_response(400, {"ok": False, "error": str(e)})
        except Exception as e:
            self._json_response(500, {"ok": False, "error": str(e)})
    def _descargas_prepare(self, forzar):
        import subprocess as _sp
        with _DESC_JOB["lock"]:
            proc = _DESC_JOB.get("proc")
            if proc is not None and proc.poll() is None:
                self._json_response(409, {"ok": False, "error": "Ya hay una preparacion en curso.",
                                          "job": _vendor_job_info(job=_DESC_JOB)})
                return
            log_path = os.path.join(tempfile.gettempdir(), "bnx_descargas_prepare.log")
            cmd = [sys.executable, "-B", os.path.join(os.path.dirname(os.path.abspath(__file__)), "exportar_vendor.py"),
                   "--descargas"] + (["--forzar"] if forzar else [])
            logf = open(log_path, "w", encoding="utf-8")
            _DESC_JOB.update({"proc": _sp.Popen(cmd, stdout=logf, stderr=_sp.STDOUT, stdin=_sp.DEVNULL),
                              "log": log_path, "logf": logf})
        self._json_response(200, {"ok": True, "job": _vendor_job_info(job=_DESC_JOB)})
    def _desc_servir(self, nombre, clave):
        """Sirve UN archivo de la lista blanca por streaming (Content-Length, attachment, Range)."""
        from src import vendor_descargas as vd
        if not vd.nombre_permitido(nombre):
            self._json_response(400, {"ok": False, "error": "Nombre de archivo no permitido."})
            return
        if self._desc_auth(clave)[0] != 200:
            return
        f, ent = vd.ruta_servible(nombre)
        if not f:
            self._json_response(404, {"ok": False, "error": "El archivo no esta generado. Usa 'Preparar archivos de descarga'."})
            return
        if ent["tipo"] == "banco" and not vd.es_local(self._client_ip()) and not vd.banco_habilitado():
            self._desc_log("denegado ip=%s archivo=%s motivo=banco_no_habilitado" % (self._client_ip(), nombre))
            self._json_response(403, {"ok": False, "motivo": "banco_no_habilitado",
                                      "error": "Las librerias del banco no estan habilitadas para descarga en red."})
            return
        total = os.path.getsize(f)
        ini, fin, code = 0, total - 1, 200
        rng = self.headers.get("Range")
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if not m or (not m.group(1) and not m.group(2)):
                code = 200
            else:
                if m.group(1):
                    ini = int(m.group(1))
                    fin = min(int(m.group(2)), total - 1) if m.group(2) else total - 1
                else:
                    ini, fin = max(0, total - int(m.group(2))), total - 1
                if ini >= total or ini > fin:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % total)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206
        largo = fin - ini + 1
        self.send_response(code)
        self.send_header("Content-Type", "application/json" if nombre.endswith(".json") else
                         ("text/plain; charset=utf-8" if nombre == "SHA256SUMS" else "application/zip"))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % nombre)
        self.send_header("Content-Length", str(largo))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (ini, fin, total))
        self.end_headers()
        enviado = 0
        try:
            with open(f, "rb") as fh:
                fh.seek(ini)
                while enviado < largo:
                    buf = fh.read(min(1 << 20, largo - enviado))
                    if not buf:
                        break
                    try:
                        self.wfile.write(buf)
                    except BlockingIOError:
                        time.sleep(0.01)
                        fh.seek(ini + enviado)
                        continue
                    enviado += len(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self._desc_log("ip=%s archivo=%s bytes=%d/%d%s" % (self._client_ip(), nombre, enviado, largo,
                                                          " (parcial)" if code == 206 else ""))
        self.close_connection = True
    def _json_response(self, status, data):
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data, default=str).encode())

    def _binary_response(self, data_bytes, filename, content_type="application/zip"):
        """Devuelve un archivo binario descargable (p.ej. el ZIP del bundle).

        Escribe en chunks: un write unico de cientos de MB falla en macOS con
        'OSError: [Errno 55] No buffer space available' porque el socket no puede
        mandarlo todo de golpe. Troceamos y reintentamos ante buffer lleno."""
        import time
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(data_bytes)))
        self.end_headers()

        view = memoryview(data_bytes)
        total = len(view)
        chunk = 1 << 20  # 1 MB por escritura
        sent = 0
        while sent < total:
            end = min(sent + chunk, total)
            try:
                self.wfile.write(view[sent:end])
                sent = end
            except BlockingIOError:
                # Buffer del socket lleno: esperar un instante y reintentar.
                time.sleep(0.01)
            except OSError as e:
                # Errno 55 (ENOBUFS) en macOS: reducir el chunk y reintentar.
                if getattr(e, "errno", None) in (55, 11, 35) and chunk > 65536:
                    chunk //= 2
                    time.sleep(0.01)
                    continue
                raise

    def _cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def log_message(self, format, *args):
        # Quieter logging
        if "/api" in str(args[0]) or "POST" in str(args[0]):
            print(f"  [{args[1]}] {args[0]}")


# ============================================================
# Biblioteca de grafos en S3 (cuenta monkey, bucket bnx-e2e-test).
# Los grafos se guardan SIEMPRE en local (./bnx_library/, fuente de verdad y
# fallback) y ADEMAS se suben a S3 best-effort. Si S3 falla (sin credenciales,
# sin red, sin boto3), el guardado local no se ve afectado y la UI sigue.
# Todo es configurable por variables de entorno:
#   BNX_AWS_PROFILE  (perfil ~/.aws)      default: monkeyapp
#   BNX_S3_BUCKET    (bucket de grafos)   default: bnx-e2e-test
#   BNX_S3_PREFIX    (prefijo/carpeta)    default: library/
#   (el sync de ARRANQUE siempre se intenta, con reintentos; BNX_SKIP_* ya no lo apaga)
#   BNX_LIBRARY_SYNC_EVERY   (minutos entre syncs periodicos; 0 = apagado) default: 10
# ============================================================
def _orq_abrir_carpeta(root, carpeta):
    """Abre `carpeta` en el explorador del SO. Solo carpetas reales dentro de <root>/output
    (realpath: sin traversal ni symlinks hacia afuera). Lista de argumentos, sin shell.
    Devuelve (status_http, dict)."""
    import subprocess as _sp
    import shutil as _sh
    base = os.path.realpath(os.path.join(root, "output"))
    real = os.path.realpath(carpeta) if isinstance(carpeta, str) and carpeta else ""
    if not real or not (real == base or real.startswith(base + os.sep)):
        return 400, {"ok": False, "error": "solo se pueden abrir carpetas dentro de output/"}
    if not os.path.isdir(real):
        return 404, {"ok": False, "error": "la carpeta no existe", "carpeta": real}
    if sys.platform == "darwin":
        cmd = ["open", real]
    elif os.name == "nt":
        cmd = ["explorer", real]
    else:
        cmd = ["xdg-open", real]
    if os.name != "nt" and not _sh.which(cmd[0]):
        return 501, {"ok": False, "error": "no hay '%s' en este equipo: abre la carpeta a mano" % cmd[0],
                     "carpeta": real}
    try:
        r = _sp.run(cmd, timeout=15, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
    except (OSError, _sp.SubprocessError) as e:
        return 501, {"ok": False, "error": "no se pudo abrir el explorador: %s" % e, "carpeta": real}
    # explorer.exe devuelve 1 aunque abra la carpeta
    if r.returncode != 0 and os.name != "nt":
        return 500, {"ok": False, "error": "el explorador devolvio codigo %s" % r.returncode, "carpeta": real}
    return 200, {"ok": True, "carpeta": real}


def _library_s3_config():
    """Devuelve (profile, bucket, prefix) de la biblioteca en S3."""
    profile = os.environ.get("BNX_AWS_PROFILE", "monkeyapp")
    bucket = os.environ.get("BNX_S3_BUCKET", "bnx-e2e-test")
    prefix = os.environ.get("BNX_S3_PREFIX", "library/")
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    return profile, bucket, prefix


def _library_s3_client():
    """Cliente boto3 S3 con el perfil configurado, o None si no se puede.
    Best-effort: nunca lanza (si falta boto3/credenciales, devuelve None)."""
    profile, bucket, prefix = _library_s3_config()
    try:
        import boto3
    except Exception:
        return None, bucket, prefix
    try:
        try:
            session = boto3.Session(profile_name=profile)
        except Exception:
            session = boto3.Session()  # cae a credenciales por defecto / env vars
        return session.client("s3"), bucket, prefix
    except Exception:
        return None, bucket, prefix


def _s3_cli_cmd(args, profile):
    """Ejecuta un comando `aws s3api/s3` con el perfil dado. Devuelve True si
    tuvo exito. Best-effort: no lanza."""
    import shutil as _sh, subprocess as _sp
    if not _sh.which("aws"):
        return False
    try:
        proc = _sp.run(args + ["--profile", profile],
                       capture_output=True, text=True, timeout=60)
        return proc.returncode == 0
    except Exception:
        return False


def _s3_upload_library_file(rel_path, content):
    """Sube UN archivo de la biblioteca a s3://<bucket>/<prefix><rel_path>.

    rel_path es la ruta relativa dentro de bnx_library/ (p.ej. '_flat/grafo.mp'
    o 'proyecto/grafo.xfr'). content es texto. Best-effort: usa boto3 si esta;
    si no, cae a AWS CLI. Cualquier fallo se reporta y se ignora (el guardado
    local ya ocurrio)."""
    profile, bucket, prefix = _library_s3_config()
    key = prefix + rel_path.replace(os.sep, "/")
    client, _b, _p = _library_s3_client()
    if client is not None:
        try:
            body = content.encode("utf-8") if isinstance(content, str) else content
            client.put_object(Bucket=bucket, Key=key, Body=body)
            print(f"  [library] subido a S3 (boto3): s3://{bucket}/{key}")
            return True
        except Exception as e:
            print(f"  [library] S3 upload boto3 fallo ({type(e).__name__}: {e}); intento CLI...")
    # Fallback: AWS CLI (escribe el contenido a un temporal y lo sube).
    import tempfile as _tf
    try:
        with _tf.NamedTemporaryFile("w", suffix=".bnxtmp", delete=False, encoding="utf-8") as _tmp:
            _tmp.write(content if isinstance(content, str) else content.decode("utf-8", "replace"))
            _tmp_path = _tmp.name
        ok = _s3_cli_cmd(["aws", "s3", "cp", _tmp_path, f"s3://{bucket}/{key}", "--only-show-errors"], profile)
        os.unlink(_tmp_path)
        if ok:
            print(f"  [library] subido a S3 (cli): s3://{bucket}/{key}")
        else:
            print(f"  [library] S3 upload omitido (sin boto3 ni AWS CLI/credenciales): {key}")
        return ok
    except Exception as e:
        print(f"  [library] S3 upload omitido ({type(e).__name__}: {e})")
        return False


def _s3_delete_library_file(rel_path):
    """Borra UN archivo de la biblioteca en S3 (best-effort: boto3 o AWS CLI)."""
    profile, bucket, prefix = _library_s3_config()
    key = prefix + rel_path.replace(os.sep, "/")
    client, _b, _p = _library_s3_client()
    if client is not None:
        try:
            client.delete_object(Bucket=bucket, Key=key)
            print(f"  [library] borrado en S3 (boto3): s3://{bucket}/{key}")
            return True
        except Exception as e:
            print(f"  [library] S3 delete boto3 fallo ({type(e).__name__}: {e}); intento CLI...")
    ok = _s3_cli_cmd(["aws", "s3", "rm", f"s3://{bucket}/{key}", "--only-show-errors"], profile)
    if ok:
        print(f"  [library] borrado en S3 (cli): s3://{bucket}/{key}")
    return ok


def _sync_library_from_s3(force=False):
    """Sincroniza la biblioteca de grafos desde S3 (DataLab) a ./bnx_library/.

    Los grafos NO viajan por git (bnx_library/ esta en .gitignore); viven en
    s3://datalake-bnx-scripts-dev/library/. Al arrancar, bajamos los nuevos/
    actualizados para que la pestaña Grafos siempre este al dia, sin tener que
    correr sync_library.sh a mano.

    Es best-effort: si no hay AWS CLI o credenciales, se omite en silencio
    (el server sigue funcionando con los grafos que ya haya en disco).
    Se puede desactivar con BNX_SKIP_LIBRARY_SYNC=1.
    """
    if os.environ.get("BNX_SKIP_LIBRARY_SYNC") == "1" and not force:
        return
    dest = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bnx_library")
    os.makedirs(dest, exist_ok=True)
    # Config S3 de la biblioteca (configurable por env). Default: cuenta monkey,
    # bucket bnx-e2e-test, perfil monkeyapp. Los grafos viven en S3 (no en git) y
    # se guardan tambien en local (fallback); al arrancar se bajan los nuevos.
    profile, bucket, prefix = _library_s3_config()

    # Metodo 1: AWS CLI si esta instalado (rapido, incremental).
    import shutil, subprocess
    if shutil.which("aws"):
        print(f"[*] Sincronizando biblioteca de grafos desde S3 (aws cli, perfil {profile})...")
        try:
            proc = subprocess.run(
                ["aws", "s3", "sync",
                 f"s3://{bucket}/{prefix}", dest + os.sep,
                 "--profile", profile, "--only-show-errors",
                 "--exclude", "Repo_Git/*"],
                capture_output=True, text=True, timeout=120,
            )
            if proc.returncode == 0:
                print("[*] Biblioteca de grafos al dia.")
                return
            msg = (proc.stderr or "").strip().splitlines()
            # 'aws s3 sync' SIGUE con el resto de archivos y solo marca error al
            # final. Si los unicos errores son conflictos objeto-vs-carpeta (p.ej.
            # un marcador de carpeta de 0 bytes en S3 sin '/' final, que choca con
            # la carpeta local del mismo nombre), lo demas SI se bajo: no es fallo.
            errs = [m for m in msg if m.strip()]
            conflictos = [m for m in errs if "Is a directory" in m or "Not a directory" in m]
            if errs and len(conflictos) == len(errs):
                print("[*] Biblioteca de grafos al dia "
                      f"({len(conflictos)} objeto(s) de S3 omitidos por chocar con una carpeta local).")
                for m in conflictos[:5]:
                    k = m.split(" to ")[0].replace("download failed: ", "").strip()
                    print(f"    - omitido: {k}  (marcador de carpeta vacio en S3; se puede borrar)")
                return
            print(f"[i] aws cli fallo ({msg[-1] if msg else 'error'}), intento con boto3...")
        except subprocess.TimeoutExpired:
            print("[i] aws cli timeout, intento con boto3...")
        except Exception as e:
            print(f"[i] aws cli error ({e}), intento con boto3...")

    # Metodo 2: boto3 (sin AWS CLI). Requiere el paquete boto3 y credenciales
    # (perfil BNX_AWS_PROFILE en ~/.aws, o variables de entorno AWS_*).
    try:
        import boto3
    except ImportError:
        print("[i] Sync biblioteca omitido: sin AWS CLI ni boto3 (pip install boto3). "
              "El server sigue con los grafos que ya haya en disco.")
        return
    try:
        try:
            session = boto3.Session(profile_name=profile)
        except Exception:
            session = boto3.Session()  # cae a credenciales por defecto / env vars
        s3 = session.client("s3", region_name="us-east-1")
        paginator = s3.get_paginator("list_objects_v2")
        bajados = 0
        print(f"[*] Sincronizando biblioteca de grafos desde S3 (boto3, perfil {profile})...")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                rel = key[len(prefix):]
                if not rel or rel.endswith("/") or rel.startswith("Repo_Git/"):
                    continue
                local_path = os.path.join(dest, *rel.split("/"))
                if os.path.isdir(local_path):
                    continue  # marcador de carpeta en S3 que choca con una carpeta local
                # Descargar solo si falta o cambio de tamano (sync incremental simple).
                if os.path.exists(local_path) and os.path.getsize(local_path) == obj.get("Size", -1):
                    continue
                os.makedirs(os.path.dirname(local_path), exist_ok=True)
                s3.download_file(bucket, key, local_path)
                bajados += 1
        print(f"[*] Biblioteca de grafos al dia (boto3, {bajados} archivo(s) nuevos/actualizados).")
    except Exception as e:
        print(f"[i] Sync biblioteca omitido (boto3): {e}. "
              "El server sigue con los grafos que ya haya en disco.")


def _push_library_to_s3(force=False):
    """Sube a S3 los grafos que estan en LOCAL (./bnx_library/) y faltan o
    cambiaron en el bucket. Complementa al sync de descarga: sin esto, los
    grafos que ya existian en disco ANTES de activar S3 nunca llegaban al bucket
    (el upload por /library solo sube lo que se guarda en el momento).

    Best-effort (AWS CLI primero, luego boto3). Se puede desactivar con
    BNX_SKIP_LIBRARY_PUSH=1. Excluye _flat/ no: _flat SI se sube (son grafos
    planos). Excluye Repo_Git/ y .DS_Store."""
    if os.environ.get("BNX_SKIP_LIBRARY_PUSH") == "1" and not force:
        return
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bnx_library")
    if not os.path.isdir(src):
        return
    profile, bucket, prefix = _library_s3_config()

    # Metodo 1: AWS CLI (sync local -> S3, incremental).
    import shutil, subprocess
    if shutil.which("aws"):
        print(f"[*] Subiendo biblioteca de grafos LOCAL -> S3 (aws cli, perfil {profile})...")
        try:
            proc = subprocess.run(
                ["aws", "s3", "sync", src + os.sep, f"s3://{bucket}/{prefix}",
                 "--profile", profile, "--only-show-errors",
                 "--exclude", "Repo_Git/*", "--exclude", "*.DS_Store",
                 "--exclude", "**/__pycache__/*"],
                capture_output=True, text=True, timeout=180,
            )
            if proc.returncode == 0:
                print("[*] Biblioteca de grafos subida a S3.")
                return
            msg = (proc.stderr or "").strip().splitlines()
            print(f"[i] push aws cli fallo ({msg[-1] if msg else 'error'}), intento boto3...")
        except subprocess.TimeoutExpired:
            print("[i] push aws cli timeout, intento boto3...")
        except Exception as e:
            print(f"[i] push aws cli error ({e}), intento boto3...")

    # Metodo 2: boto3 (recorre disco y sube lo que falte/cambie por tamano).
    try:
        import boto3
    except ImportError:
        print("[i] Push biblioteca omitido: sin AWS CLI ni boto3.")
        return
    try:
        try:
            session = boto3.Session(profile_name=profile)
        except Exception:
            session = boto3.Session()
        s3 = session.client("s3", region_name="us-east-1")
        # tamanos ya en S3 (para subir solo lo nuevo/cambiado)
        sizes = {}
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                sizes[obj["Key"]] = obj.get("Size", -1)
        subidos = 0
        for rootd, _dirs, files in os.walk(src):
            if "Repo_Git" in rootd or "__pycache__" in rootd:
                continue
            for fn in files:
                if fn == ".DS_Store":
                    continue
                fp = os.path.join(rootd, fn)
                rel = os.path.relpath(fp, src).replace(os.sep, "/")
                key = prefix + rel
                if sizes.get(key) == os.path.getsize(fp):
                    continue  # ya esta igual en S3
                s3.upload_file(fp, bucket, key)
                subidos += 1
        print(f"[*] Biblioteca de grafos subida a S3 (boto3, {subidos} archivo(s) nuevos/actualizados).")
    except Exception as e:
        print(f"[i] Push biblioteca omitido (boto3): {e}.")


import threading as _lib_threading
_LIBRARY_SYNC_LOCK = _lib_threading.Lock()
_LIBRARY_SYNC_LAST = {"when": None, "ok": None, "log": [], "trigger": None}


def _library_sync_now(trigger="manual"):
    """Sincroniza la biblioteca S3 <-> local AHORA (baja y sube) y devuelve un
    diagnostico {ok, log, local_files, when}. Captura los mensajes de las
    funciones de sync para mostrarlos en la UI (antes solo iban a la consola y,
    si fallaba, nadie se enteraba)."""
    import contextlib, io as _io, time as _time
    if not _LIBRARY_SYNC_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True, "log": ["Ya hay una sincronizacion en curso."]}
    try:
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            profile, bucket, prefix = _library_s3_config()
            print(f"[*] Destino: s3://{bucket}/{prefix} (perfil AWS '{profile}')")
            try:
                _sync_library_from_s3(force=True)
            except Exception as e:
                print(f"[i] descarga fallo: {type(e).__name__}: {e}")
            try:
                _push_library_to_s3(force=True)
            except Exception as e:
                print(f"[i] subida fallo: {type(e).__name__}: {e}")
        log = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        for ln in log:
            print(ln)   # tambien a la consola del server
        # OK si AMBAS direcciones terminaron (aunque la CLI fallara y boto3 lo resolviera).
        ok = any(("al dia" in ln) for ln in log) and any(("subida a S3" in ln) for ln in log)
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bnx_library")
        n = 0
        for rd, _d, fs in os.walk(root):
            if "Repo_Git" in rd or "__pycache__" in rd:
                continue
            n += sum(1 for f in fs if f != ".DS_Store")
        if not ok:
            log.append("[?] Revisa en esta maquina: 'aws --version', el perfil '%s' en ~/.aws "
                       "(o variables AWS_*), y que la red permita llegar a S3. Variables: "
                       "BNX_AWS_PROFILE / BNX_S3_BUCKET / BNX_S3_PREFIX." % profile)
        res = {"ok": ok, "log": log, "local_files": n,
               "when": _time.strftime("%Y-%m-%d %H:%M:%S"), "trigger": trigger}
        _LIBRARY_SYNC_LAST.update(res)
        return res
    finally:
        _LIBRARY_SYNC_LOCK.release()


def _library_periodic_sync():
    """Sincroniza cada BNX_LIBRARY_SYNC_EVERY minutos (default 10; 0 = apagado).
    Antes solo se sincronizaba al ARRANCAR: lo que otra maquina guardaba despues
    no llegaba hasta reiniciar el server."""
    import time as _time
    try:
        every = float(os.environ.get("BNX_LIBRARY_SYNC_EVERY", "10"))
    except ValueError:
        every = 10.0
    if every <= 0:
        return
    while True:
        _time.sleep(every * 60)
        try:
            _library_sync_now(trigger="periodico")
        except Exception as e:
            print(f"[i] sync periodico fallo: {e}")


def _git_version():
    """Devuelve el commit de git actual (corto + fecha) para saber que version
    del codigo esta corriendo el server. Asi, tras un 'git pull', se ve de un
    vistazo si el server se reinicio con el codigo nuevo (Python NO recarga en
    caliente: hay que matar y relanzar el proceso)."""
    import subprocess
    root = os.path.dirname(os.path.abspath(__file__))
    try:
        out = subprocess.run(
            ["git", "-C", root, "log", "-1", "--format=%h %cd", "--date=format:%Y-%m-%d %H:%M"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip():
            rev = out.stdout.strip()
            # marcar si hay cambios locales sin commitear
            dirty = subprocess.run(["git", "-C", root, "status", "--porcelain"],
                                    capture_output=True, text=True, timeout=5)
            if dirty.returncode == 0 and dirty.stdout.strip():
                rev += " (+cambios locales)"
            return rev
    except Exception:
        pass
    return "desconocida (sin git)"


if __name__ == "__main__":
    print(f"[*] BNX Convertidor - Local Server")
    print(f"[*] Version (git): {_git_version()}")
    print(f"[*] Port: {PORT}")
    if UI_DIR:
        print(f"[*] UI: {UI_DIR}")
    print(f"[*] API: http://localhost:{PORT}/compile (POST)")
    print(f"[*] Open: http://localhost:{PORT}")
    print()

    # Sincronizacion BIDIRECCIONAL de la biblioteca en un hilo aparte (no retrasa
    # el arranque). Primero BAJA de S3 lo que falte en local, luego SUBE a S3 lo
    # que falte en el bucket. Ninguna direccion BORRA: la union local+S3 solo
    # CRECE (cada maquina aporta sus grafos y recibe los de las demas).
    # SIEMPRE se intenta al arrancar (no depende de BNX_SKIP_*). Si falla (red,
    # credenciales, S3 no disponible), se REINTENTA a los 30 s, 2 min y 5 min; el
    # resultado queda en _LIBRARY_SYNC_LAST y la pagina de Grafos lo muestra.
    import threading as _threading
    import time as _sync_time
    def _library_bidirectional_sync():
        for intento, espera in enumerate((0, 30, 120, 300), start=1):
            if espera:
                print(f"[*] Reintento {intento} de sincronizacion de grafos en {espera} s...")
                _sync_time.sleep(espera)
            res = _library_sync_now(trigger="arranque" if intento == 1 else f"arranque (reintento {intento - 1})")
            if res.get("busy"):
                continue
            if res.get("ok"):
                print(f"[*] Grafos sincronizados con S3 al arrancar ({res.get('local_files')} archivos locales).")
                return
            print("[!] No se pudo sincronizar grafos con S3 al arrancar (ver mensajes arriba).")
    _threading.Thread(target=_library_bidirectional_sync, daemon=True).start()
    _threading.Thread(target=_library_periodic_sync, daemon=True).start()

    # Chequeo del cache de vendor al arrancar en Windows (en Mac/Linux lo hace start_server.sh).
    # Solo informa, en un hilo aparte, sin prompts: no retrasa ni bloquea el server.
    def _vendor_check_arranque():
        try:
            from src import vendor_cache as _vc
            print("[vendor] Revisando el cache de vendor (%s)..." % _vc.cache_dir())
            est = _vc.estado(list(_vc.VERSIONES_DEFAULT))
            print(_vc.formatear_estado(est))
            if not all(e["ok"] for e in est["versiones"].values()):
                print("[vendor] AVISO: falta cache de vendor. Baja con el boton 'Bajar/generar cache' de la UI o:")
                print('         "%s" preparar_vendor.py --desde-github --python 3.14   (usa --python 3.11 para 3.11;' % sys.executable)
                print("         sin internet: descarga el ZIP en otra maquina y usa preparar_vendor.py --zip <archivo>)")
            pv = _vc.pip_version()
            if pv is None or pv < _vc.PIP_MIN:
                print("[vendor] AVISO: el pip de este Python es viejo o no existe (%s < %s). Se usara el pip del cache; "
                      "para actualizarlo: \"%s\" -m pip install --upgrade pip"
                      % (".".join(map(str, pv)) if pv else "?", ".".join(map(str, _vc.PIP_MIN)), sys.executable))
        except Exception as _e:
            print("[vendor] no pude revisar el cache: %s" % str(_e)[:200])
    if os.name == "nt" and os.environ.get("BNX_VENDOR_CHECK", "1") != "0":
        _threading.Thread(target=_vendor_check_arranque, daemon=True).start()

    import socket as _socket

    class _BNXServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True  # evita "Address already in use" al reiniciar
        daemon_threads = True

    # DUAL-STACK: escuchar en IPv6 ('::') con IPV6_V6ONLY=0 atiende TANTO IPv6
    # (::1) como IPv4 (127.0.0.1) mapeado. Esto importa porque Node/VS Code en
    # macOS resuelve 'localhost' a ::1 primero; si el server fuera solo IPv4 las
    # extensiones (.vsix) darian ECONNREFUSED ("No se pudo conectar"). Si el SO
    # no soporta dual-stack, caemos a IPv4 puro.
    def _make_server():
        try:
            class _V6(_BNXServer):
                address_family = _socket.AF_INET6
            srv = _V6(("::", PORT), BNXHandler, bind_and_activate=False)
            try:
                srv.socket.setsockopt(_socket.IPPROTO_IPV6, _socket.IPV6_V6ONLY, 0)
            except (AttributeError, OSError):
                pass  # algunas plataformas no exponen V6ONLY; seguimos igual
            srv.server_bind()
            srv.server_activate()
            return srv
        except OSError:
            # Fallback: IPv4 puro (p.ej. IPv6 deshabilitado en el host).
            return _BNXServer(("0.0.0.0", PORT), BNXHandler)

    with _make_server() as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[*] Stopped")

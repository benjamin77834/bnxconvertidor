# src/monitor.py
"""
Monitor de ejecuciones (portal: /api/monitor/*). La logica vive en UN solo archivo autocontenido,
tools/bnx_monitor.py (tambien es la CLI que se copia a mano al servidor del banco). Este modulo lo ejecuta
dentro de su propio espacio de nombres, asi `from src import monitor` expone las mismas funciones (handle,
leer_log, yarn_*...) y los tests pueden parchear RAIZ/getpass aqui. No hay segunda copia que mantener.
"""
import os

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FUENTE = os.path.join(RAIZ, "tools", "bnx_monitor.py")
with open(_FUENTE, encoding="utf-8") as _fh:
    exec(compile(_fh.read(), _FUENTE, "exec"), globals())

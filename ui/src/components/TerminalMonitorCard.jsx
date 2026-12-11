import { Cmd } from './GuiaMonitorPanel'
// Tarjeta siempre visible del Monitor: como correrlo en la terminal (Linux y Windows). Cada comando de
// `texto="..."` lo valida tests/test_monitor_cli.py contra el argparse de tools/bnx_monitor.py. Solo placeholders < >.
export default function TerminalMonitorCard({ t, card }) {
  const h = { fontSize: 13, fontWeight: 700, color: t.text || '#e2e8f0', marginTop: 10 }
  const p = { fontSize: 12.5, color: t.muted || '#94a3b8', margin: '4px 0', lineHeight: 1.5 }
  const lbl = { fontSize: 12, color: t.muted || '#94a3b8', margin: '8px 0 0' }
  return (
    <div style={{ ...card, minWidth: 0, minHeight: 0 }}>
      <h4 style={{ margin: '0 0 6px' }}>💻 Monitor en terminal</h4>
      <p style={p}>Hace lo mismo que esta página, desde la terminal del servidor y sin abrir el portal.</p>
      <div style={h}>1. Dónde está el archivo</div>
      <p style={p}>
        Es un solo archivo, <code>bnx_monitor.py</code>. Viene en la raíz de cada paquete MLOps v2 y en el repositorio como <code>tools/bnx_monitor.py</code>.
        Se puede copiar solo a cualquier servidor: necesita Python 3.8 o superior, sin pip ni internet.
      </p>
      <Cmd t={t} texto="scp tools/bnx_monitor.py <usuario>@<servidor>:~/" />
      <div style={h}>2. Cómo correrlo</div>
      <p style={p}>Entra a la carpeta donde está el archivo y ejecútalo. Si el log está fuera de <code>output/</code>, <code>logs/</code> y las corridas del Orquestador, indica su carpeta con <code>BNX_MONITOR_DIRS</code>.</p>
      <div style={lbl}>Linux (bash):</div>
      <Cmd t={t} texto="cd <carpeta_del_archivo>" />
      <Cmd t={t} texto="export BNX_MONITOR_DIRS=/<carpeta_de_logs>" />
      <Cmd t={t} texto="python3 bnx_monitor.py info" />
      <div style={lbl}>Windows (PowerShell):</div>
      <Cmd t={t} texto="cd <carpeta_del_archivo>" />
      <Cmd t={t} texto="$env:BNX_MONITOR_DIRS='C:\<carpeta_de_logs>'" />
      <Cmd t={t} texto="python bnx_monitor.py info" />
      <p style={p}>En Windows usa <code>python</code> en lugar de <code>python3</code>; los argumentos son los mismos. Varias carpetas se separan con <code>:</code> en bash y <code>;</code> en PowerShell.</p>
      <div style={h}>3. Un comando por función</div>
      <p style={p}>Aplicaciones YARN propias (<code>--todos</code> incluye las de otros usuarios), refrescadas cada 10 s (Ctrl+C para salir):</p>
      <Cmd t={t} texto="python3 bnx_monitor.py yarn --watch 10" />
      <p style={p}>Estado y Diagnostics de una aplicación (ID completo):</p>
      <Cmd t={t} texto="python3 bnx_monitor.py estado application_<marca>_<seq>" />
      <p style={p}>Logs de executors, solo errores:</p>
      <Cmd t={t} texto="python3 bnx_monitor.py yarn-logs application_<marca>_<seq> --errores --max-lineas 200" />
      <p style={p}>Logs disponibles, por origen (<code>mlops</code>, <code>orquestador</code> o <code>grafos</code>):</p>
      <Cmd t={t} texto="python3 bnx_monitor.py fuentes --origen mlops" />
      <p style={p}>Seguir un log en vivo (nuevas líneas cada 2 s; <code>--intervalo</code> lo cambia; <code>--filtro</code> se puede repetir):</p>
      <Cmd t={t} texto="python3 bnx_monitor.py log <ruta_del_log> --seguir --filtro ERROR" />
      <p style={p}>Todos los logs que cambiaron en los últimos 10 minutos, mezclados y con el nombre del log delante, en vivo:</p>
      <Cmd t={t} texto="python3 bnx_monitor.py todos --seguir --origen mlops --filtro ERROR" />
      <p style={p}>Resumen de una corrida (jobs OK/ERROR y la línea exacta del error):</p>
      <Cmd t={t} texto="python3 bnx_monitor.py resumen <ruta_del_log>" />
      <p style={p}>Terminar una aplicación propia (pide confirmar; <code>--si</code> confirma sin preguntar):</p>
      <Cmd t={t} texto="BNX_MONITOR_PERMITIR_KILL=1 python3 bnx_monitor.py matar application_<marca>_<seq>" />
      <p style={p}>Todos los comandos: <code>python3 bnx_monitor.py --help</code>.</p>
      <div style={h}>4. Dejarlo corriendo aunque se cierre la terminal (Linux)</div>
      <Cmd t={t} texto="nohup python3 bnx_monitor.py todos --seguir --filtro ERROR > monitor.log 2>&1 &" />
      <p style={p}>Para ver lo que va guardando, en cualquier terminal:</p>
      <Cmd t={t} texto="tail -f monitor.log" />
    </div>
  )
}

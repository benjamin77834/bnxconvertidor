import { useState } from 'react'
// Ayuda del Monitor (web y terminal). Estilo de GuiaYarnPanel.jsx. Cada comando de `texto="..."` lo valida
// tests/test_monitor_cli.py contra el argparse de tools/bnx_monitor.py. Sin datos del banco: solo placeholders < >.
function Cmd({ t, texto }) {
  const [ok, setOk] = useState(false)
  const copiar = () => {
    navigator.clipboard.writeText(texto).then(() => { setOk(true); setTimeout(() => setOk(false), 1500) }).catch(() => {})
  }
  return (
    <div style={{ position: 'relative', margin: '6px 0' }}>
      <pre style={{
        margin: 0, padding: '10px 70px 10px 12px', borderRadius: 6, fontSize: 12, overflowX: 'auto',
        background: '#0b1220', color: '#e2e8f0', border: `1px solid ${t.border || '#334155'}`, whiteSpace: 'pre-wrap', wordBreak: 'break-all',
      }}>{texto}</pre>
      <button onClick={copiar} style={{
        position: 'absolute', top: 6, right: 6, padding: '3px 8px', fontSize: 11, borderRadius: 5, cursor: 'pointer',
        background: 'transparent', color: t.muted || '#94a3b8', border: `1px solid ${t.border || '#334155'}`,
      }}>{ok ? '✓ Copiado' : '📋 Copiar'}</button>
    </div>
  )
}
export default function GuiaMonitorPanel({ t }) {
  const [open, setOpen] = useState(false)
  const h = { fontSize: 13, fontWeight: 700, color: t.text || '#e2e8f0', marginTop: 12 }
  const p = { fontSize: 12.5, color: t.muted || '#94a3b8', margin: '4px 0', lineHeight: 1.5 }
  const ul = { ...p, paddingLeft: 18 }
  return (
    <div style={{ marginTop: 4, borderTop: `1px solid ${t.border || '#334155'}`, paddingTop: 12 }}>
      <button onClick={() => setOpen(o => !o)} style={{
        background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 13, fontWeight: 700, color: t.text || '#e2e8f0',
      }}>{open ? '▾' : '▸'} 📖 Cómo usar el Monitor (web y terminal)</button>
      {open && (
        <div style={{ marginTop: 6 }}>
          <div style={h}>1. En esta página (web): menú principal → 📈 Monitor</div>
          <p style={p}>El Monitor está en el menú principal y sirve igual para MLOps v2, el Orquestador y los Grafos. Desde el Orquestador, MLOps v2 y Grafos hay un botón «Abrir Monitor».</p>
          <ul style={ul}>
            <li><b>Clúster YARN:</b> lista tus aplicaciones (o todas), con estado, progreso y, al elegir una, el detalle con <code>Diagnostics</code>, recursos y sus logs de executors (con filtro «solo errores» y tope de líneas).</li>
            <li><b>Logs de ejecución:</b> el filtro «Origen» (Todos / MLOps v2 / Orquestador / Grafos) limita la lista de logs; muestra las últimas 200 líneas de un log; «Seguir» agrega solo líneas nuevas cada 2 s; los botones filtran por ERROR, Exception, Traceback, [diag-escritura], [limpieza], [cadena], [kernel] y [spark].</li>
            <li><b>Resumen de la corrida:</b> estado de cada job o paso (OK/ERROR), la línea exacta del error y los <code>application_…</code> detectados, que abren su detalle en YARN.</li>
            <li><b>Terminar aplicación:</b> solo aparece si el servidor la habilita y la app es tuya; pide confirmación con id, nombre y usuario.</li>
          </ul>
          <p style={p}>Origen «Grafos»: la conversión de un grafo no guarda un log propio. Solo se listan los <code>.log</code> que las ejecuciones de grafos convertidos dejan dentro de <code>output/</code>; si no hay ninguno, la lista queda vacía.</p>
          <p style={p}>Carpetas extra de logs (además de <code>output/</code>, <code>logs/</code> y las corridas del Orquestador). Defínelas antes de arrancar el portal; varias se separan con <code>:</code> (en Windows, <code>;</code>):</p>
          <Cmd t={t} texto="export BNX_MONITOR_DIRS=/<carpeta_de_logs>" />
          <p style={p}>El Monitor solo responde en el mismo equipo del portal. Si lo abres desde otro equipo, el servidor lo rechaza salvo que lo habilites al arrancar:</p>
          <Cmd t={t} texto="export BNX_PERMITIR_EJECUCION_REMOTA=1" />
          <p style={p}>Terminar aplicaciones está apagado por defecto. Para habilitarlo (solo apps del mismo usuario del portal) y reiniciar el portal:</p>
          <Cmd t={t} texto="export BNX_MONITOR_PERMITIR_KILL=1" />
          <div style={h}>2. En la terminal del servidor</div>
          <p style={p}>Usa el archivo único <code>tools/bnx_monitor.py</code> (solo Python 3.8+ estándar, sin instalar nada; funciona en bash y PowerShell). Cópialo al servidor o usa el <code>bnx_monitor.py</code> que ya viene en la raíz de cada paquete MLOps v2:</p>
          <Cmd t={t} texto="scp tools/bnx_monitor.py <usuario>@<servidor>:~/" />
          <p style={p}>Si no puedes copiar archivos, pega su contenido por partes en un archivo nuevo <code>bnx_monitor.py</code>. Ejemplos (desde cualquier carpeta; con el paquete: <code>cd &lt;carpeta_paquete&gt;</code>):</p>
          <p style={p}>Listar tus aplicaciones YARN (<code>--todos</code> incluye las de otros usuarios):</p>
          <Cmd t={t} texto="python3 bnx_monitor.py yarn" />
          <p style={p}>Refrescar la lista cada 10 segundos (Ctrl+C para salir):</p>
          <Cmd t={t} texto="python3 bnx_monitor.py yarn --watch 10" />
          <p style={p}>Estado y Diagnostics de una aplicación (ID completo):</p>
          <Cmd t={t} texto="python3 bnx_monitor.py estado application_<marca>_<seq>" />
          <p style={p}>Logs de executors, solo errores y con tope de líneas:</p>
          <Cmd t={t} texto="python3 bnx_monitor.py yarn-logs application_<marca>_<seq> --errores --max-lineas 200" />
          <p style={p}>Seguir un log filtrando (se pueden repetir <code>--filtro</code>):</p>
          <Cmd t={t} texto="python3 bnx_monitor.py log <carpeta_paquete>/logs/<AAAA_MM>/<archivo>.log --seguir --filtro ERROR --filtro '[kernel]'" />
          <p style={p}>Resumen de una corrida (jobs OK/ERROR y la línea exacta del error):</p>
          <Cmd t={t} texto="python3 bnx_monitor.py resumen <carpeta_paquete>/logs/<AAAA_MM>/<archivo>.log" />
          <p style={p}>Listar solo los logs de un origen (<code>mlops</code>, <code>orquestador</code> o <code>grafos</code>):</p>
          <Cmd t={t} texto="python3 bnx_monitor.py fuentes --origen grafos" />
          <p style={p}>Ver los logs disponibles y la ayuda: <code>python3 bnx_monitor.py fuentes</code>, <code>python3 bnx_monitor.py --help</code>. Terminar una app propia (pide confirmar; <code>--si</code> confirma sin preguntar):</p>
          <Cmd t={t} texto="BNX_MONITOR_PERMITIR_KILL=1 python3 bnx_monitor.py matar application_<marca>_<seq>" />
          <div style={h}>3. Errores comunes</div>
          <ul style={ul}>
            <li><b>«ID de aplicacion invalido»:</b> el id debe ir completo, <code>application_&lt;marca&gt;_&lt;seq&gt;</code> (por ejemplo <code>application_1700000000000_0001</code>). Cópialo de <code>yarn</code> o del resumen.</li>
            <li><b>«El comando yarn no esta disponible»:</b> esa máquina no tiene <code>yarn</code> en el PATH (no es un nodo borde). Los comandos de logs (<code>log</code>, <code>resumen</code>, <code>fuentes</code>) siguen funcionando.</li>
            <li><b>«Ruta no permitida»:</b> el log está fuera de las carpetas permitidas; agrégala con <code>BNX_MONITOR_DIRS</code>.</li>
            <li><b>Ruido de la JVM</b> (<code>Picked up JAVA_TOOL_OPTIONS</code>, <code>WARNING: YARN_OPTS has been replaced</code>): el Monitor lo quita solo y nunca muestra trazas Java; si ves «kinit», renueva el ticket Kerberos.</li>
          </ul>
        </div>
      )}
    </div>
  )
}

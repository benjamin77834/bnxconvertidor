import { useState, useEffect, useCallback, useRef } from 'react'
import { MONITOR_URL } from '../config'
import GuiaMonitorPanel from './GuiaMonitorPanel'
import TerminalMonitorCard from './TerminalMonitorCard'
const RUN_COLOR = {
  corriendo: '#3b82f6', ok: '#22c55e', fallo: '#ef4444', omitido: '#94a3b8', cancelado: '#f59e0b',
}
// Contenedor con scroll propio (flex:1 / minHeight:0 / overflowY:auto), igual que Presentación y Migración
const PANEL_SCROLL = { flex: '1 1 0', minHeight: 0, minWidth: 0, overflowY: 'auto' }
// ── Monitor: YARN + logs de ejecucion + resumen de la corrida (API /api/monitor/*) ──
const FILTROS_LOG = ['ERROR', 'Exception', 'Traceback', '[diag-escritura]', '[limpieza]', '[cadena]', '[kernel]', '[spark]']
const ESTADOS_YARN = ['RUNNING', 'ACCEPTED', 'FINISHED', 'FAILED', 'KILLED']
const TOPE_LINEAS = 5000
const TOPE_TODOS = 2000
const INTERVALOS_LOG = [2, 3, 5, 10]   // s; por defecto 2
const INTERVALOS_YARN = [5, 10, 30, 60] // s; por defecto 10, minimo 5 (cada consulta arranca una JVM)
const MINUTOS_TODOS = [5, 15, 60]
const TIPO_LOG = [['mlops', 'MLOps'], ['orquestador', 'Orquestador'], ['grafos', 'Grafos'], ['otro', 'Otros']]
const ORIGENES = [['', 'Todos'], ['mlops', 'MLOps v2'], ['orquestador', 'Orquestador'], ['grafos', 'Grafos']]
const fmtBytes = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : n >= 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`)
const fmtFecha = (s) => (s ? new Date(s * 1000).toLocaleString() : '')
async function mget(accion, params) {
  const q = new URLSearchParams()
  Object.entries(params || {}).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') q.set(k, v) })
  let r
  try { r = await fetch(`${MONITOR_URL}/${accion}?${q}`) } catch {
    return { ok: false, error: 'El servidor no respondió (¿se cayó? revisa la terminal de start_server)' }
  }
  const txt = await r.text()
  let d = {}
  try { d = txt ? JSON.parse(txt) : {} } catch { d = { ok: false, error: txt.slice(0, 300) } }
  if (!r.ok && !d.error) d.error = `HTTP ${r.status}`
  return d
}
async function mpost(accion, body) {
  let r
  try {
    r = await fetch(`${MONITOR_URL}/${accion}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
    })
  } catch { return { ok: false, error: 'El servidor no respondió (¿se cayó? revisa la terminal de start_server)' } }
  const txt = await r.text()
  let d = {}
  try { d = txt ? JSON.parse(txt) : {} } catch { d = { ok: false, error: txt.slice(0, 300) } }
  if (!r.ok && !d.error) d.error = `HTTP ${r.status}`
  return d
}

// 'actualizado hace X s' con su propio reloj para no repintar toda la pagina cada segundo
function Hace({ ts, style }) {
  const [, setN] = useState(0)
  useEffect(() => { const h = setInterval(() => setN((n) => n + 1), 1000); return () => clearInterval(h) }, [])
  if (!ts) return null
  return <span style={style}>actualizado hace {Math.max(0, Math.round((Date.now() - ts) / 1000))} s</span>
}
export default function MonitorPage({ theme, origenInicial }) {
  const t = theme || {}
  const card = { background: t.card || '#1e2433', border: `1px solid ${t.border || '#334155'}`, borderRadius: 10, padding: 12 }
  const btn = (primary) => ({
    padding: '6px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
    background: primary ? (t.accent || '#1a73e8') : 'transparent',
    color: primary ? '#fff' : (t.text || '#e2e8f0'),
    border: `1px solid ${primary ? (t.accent || '#1a73e8') : (t.border || '#334155')}`,
  })
  const [origen, setOrigen] = useState(origenInicial || '')
  const [info, setInfo] = useState(null)
  const [estado, setEstado] = useState('RUNNING')
  const [soloMios, setSoloMios] = useState(true)
  const [autoOn, setAutoOn] = useState(true)
  const [intLog, setIntLog] = useState(2)
  const [intYarn, setIntYarn] = useState(10)
  const [visible, setVisible] = useState(typeof document === 'undefined' || document.visibilityState !== 'hidden')
  const [modo, setModo] = useState('uno')
  const [minutos, setMinutos] = useState(15)
  const [pausado, setPausado] = useState(false)
  const [offVis, setOffVis] = useState(0)
  const [yAct, setYAct] = useState(0)
  const [apps, setApps] = useState([])
  const [yErr, setYErr] = useState('')
  const [appSel, setAppSel] = useState('')
  const [det, setDet] = useState(null)
  const [yLogs, setYLogs] = useState(null)
  const [soloErr, setSoloErr] = useState(true)
  const [kill, setKill] = useState(false)
  const [killMsg, setKillMsg] = useState('')
  const [fuentes, setFuentes] = useState([])
  const [carpetas, setCarpetas] = useState([])
  const [fErr, setFErr] = useState('')
  const [ruta, setRuta] = useState('')
  const [manual, setManual] = useState('')
  const [filtros, setFiltros] = useState([])
  const [lineas, setLineas] = useState([])
  const [lErr, setLErr] = useState('')
  const [res, setRes] = useState(null)
  const yarnRef = useRef(null)
  const logRef = useRef(null)
  const pegado = useRef(true)
  const pausadoRef = useRef(false)
  const offsetRef = useRef(null)
  const cursoresRef = useRef({})
  const yarnBusy = useRef(false)
  const yarnPend = useRef(false)
  const yActRef = useRef(0)
  const fuentesSig = useRef('')
  const fuentesBusy = useRef(false)
  const activo = autoOn && visible
  const filtroStr = filtros.join(',')

  // nunca dos consultas YARN a la vez: si hay una en curso se omite este tick (o se repite al terminar si cambió el filtro)
  const cargarApps = useCallback(async (fresco) => {
    if (yarnBusy.current) { if (fresco === true) yarnPend.current = true; return }
    yarnBusy.current = true
    try {
      const d = await mget('yarn_apps', { estados: estado, solo_mios: soloMios ? '1' : '', fresco: fresco === true ? '1' : '' })
      if (d.ok) { setApps(d.apps || []); setYErr(''); yActRef.current = Date.now() - (d.edad || 0) * 1000; setYAct(yActRef.current) } else { setApps([]); setYErr(d.error || 'Error al consultar YARN') }
    } finally {
      yarnBusy.current = false
      if (yarnPend.current) { yarnPend.current = false; cargarApps(true) }
    }
  }, [estado, soloMios])
  const verApp = useCallback(async (id) => {
    setAppSel(id); setYLogs(null); setKill(false); setKillMsg('')
    const d = await mget('yarn_estado', { app_id: id })
    if (d.ok) { setDet(d); setYErr('') } else { setDet(null); setYErr(d.error || 'Error al consultar la aplicación') }
  }, [])
  const cargarFuentes = useCallback(async () => {
    const d = await mget('fuentes')
    if (d.ok) {
      const sig = JSON.stringify((d.fuentes || []).map((f) => [f.ruta, f.bytes, f.mtime]))
      if (sig !== fuentesSig.current) { fuentesSig.current = sig; setFuentes(d.fuentes || []) }
      setCarpetas(d.carpetas || []); setFErr('')
    } else setFErr(d.error || 'Error al listar logs')
  }, [])

  useEffect(() => {
    let vivo = true
    mget('info').then((d) => { if (vivo) setInfo(d) })
    cargarFuentes()
    return () => { vivo = false }
  }, [cargarFuentes])
  const fuentesVis = origen ? fuentes.filter((f) => f.origen === origen) : fuentes
  const yarnOk = !!info?.yarn_disponible
  useEffect(() => { if (yarnOk) cargarApps(true) }, [yarnOk, cargarApps])
  useEffect(() => {
    const f = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', f)
    return () => document.removeEventListener('visibilitychange', f)
  }, [])
  // YARN: cada intYarn s (minimo 5), solo si la pestaña esta visible; al volver, consulta de inmediato si el dato esta viejo
  useEffect(() => {
    if (!yarnOk || !activo) return undefined
    if (Date.now() - yActRef.current > intYarn * 1000) cargarApps()
    const h = setInterval(() => cargarApps(), Math.max(5, intYarn) * 1000)
    return () => clearInterval(h)
  }, [yarnOk, activo, intYarn, cargarApps])
  // lista de logs: cada intLog s; solo se repinta si cambio algo (ruta, tamaño o mtime)
  useEffect(() => {
    if (!activo) return undefined
    const h = setInterval(async () => {
      if (fuentesBusy.current) return
      fuentesBusy.current = true
      try { await cargarFuentes() } finally { fuentesBusy.current = false }
    }, intLog * 1000)
    return () => clearInterval(h)
  }, [activo, intLog, cargarFuentes])
  // al cambiar de log, filtro o vista se empieza de cero
  useEffect(() => {
    offsetRef.current = null; cursoresRef.current = {}
    pausadoRef.current = false; pegado.current = true
    setLineas([]); setLErr(''); setPausado(false); setOffVis(0)
  }, [ruta, filtroStr, modo, origen, minutos])
  // lectura incremental: primera vez las ultimas 200 lineas; luego solo los bytes nuevos (offset). Sin peticiones solapadas.
  // Con el scroll arriba (pausado) no se pide nada; al volver al final sigue.
  useEffect(() => {
    if (modo === 'uno' && !ruta) return undefined
    let cancel = false
    let ocupado = false
    const tick = async () => {
      if (ocupado) return
      if (offsetRef.current !== null && (pausadoRef.current || !activo)) return
      ocupado = true
      try {
        if (modo === 'todos') {
          const primera = offsetRef.current === null
          const d = await mpost('todos', { origen, minutos, filtro: filtroStr, cursores: cursoresRef.current, max_lineas: 500 })
          if (cancel) return
          if (!d.ok) { setLErr(d.error || 'No se pudo leer los logs'); return }
          setLErr(''); cursoresRef.current = d.cursores || {}; offsetRef.current = 1
          const nuevas = d.lineas || []
          if (primera) setLineas(nuevas.slice(-TOPE_TODOS))
          else if (nuevas.length) setLineas((p) => p.concat(nuevas).slice(-TOPE_TODOS))
        } else {
          const primera = offsetRef.current === null
          const d = await mget('log', primera ? { ruta, ultimas: 200, filtro: filtroStr } : { ruta, offset: offsetRef.current, filtro: filtroStr })
          if (cancel) return
          if (!d.ok) { setLErr(d.error || 'No se pudo leer el log'); return }
          setLErr(''); offsetRef.current = d.offset; setOffVis(d.offset)
          const nuevas = d.lineas || []
          if (primera || d.reiniciado) setLineas(nuevas.slice(-TOPE_LINEAS))
          else if (nuevas.length) setLineas((p) => p.concat(nuevas).slice(-TOPE_LINEAS))
        }
      } finally { ocupado = false }
    }
    tick()
    if (!activo) return () => { cancel = true }
    const h = setInterval(tick, intLog * 1000)
    return () => { cancel = true; clearInterval(h) }
  }, [modo, ruta, filtroStr, origen, minutos, activo, intLog])
  useEffect(() => {
    const el = logRef.current
    if (el && pegado.current) el.scrollTop = el.scrollHeight
  }, [lineas])
  // resumen de la corrida: se vuelve a pedir solo si el archivo cambio (firma bytes:mtime de la lista); el servidor tampoco lo re-analiza si no cambio
  const selFuente = fuentes.find((f) => f.ruta === ruta)
  const firma = selFuente ? `${selFuente.bytes}:${selFuente.mtime}` : ''
  useEffect(() => { setRes(null) }, [ruta])
  useEffect(() => {
    if (!ruta) return undefined
    let cancel = false
    const cargar = async () => {
      const d = await mget('resumen', { ruta })
      if (!cancel) setRes((p) => (JSON.stringify(p) === JSON.stringify(d) ? p : d))
    }
    cargar()
    if (!activo || selFuente) return () => { cancel = true }
    const h = setInterval(cargar, intLog * 1000)
    return () => { cancel = true; clearInterval(h) }
  }, [ruta, firma, activo, intLog]) // eslint-disable-line react-hooks/exhaustive-deps
  const elegir = (r) => { setModo('uno'); setRuta(r); pegado.current = true }
  const irAApp = (id) => { yarnRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }); verApp(id) }
  const verLogsYarn = async () => {
    const d = await mget('yarn_logs', { app_id: appSel, max_lineas: 500, filtro: soloErr ? 'errores' : '' })
    if (d.ok) { setYLogs(d); setYErr('') } else { setYLogs(null); setYErr(d.error || 'Error al leer los logs de YARN') }
  }
  const terminar = async () => {
    const d = await mpost('yarn_kill', { app_id: appSel, confirmar: true })
    setKill(false)
    if (d.ok) { setKillMsg(d.mensaje || `Aplicación ${appSel} terminada`); setYErr(''); cargarApps(true); verApp(appSel) } else setYErr(d.error || 'No se pudo terminar la aplicación')
  }
  const puedeKill = !!(info?.kill_permitido && det && det.usuario === info.usuario)
  const th = { textAlign: 'left', padding: '4px 8px', borderBottom: `1px solid ${t.border || '#334155'}`, whiteSpace: 'nowrap' }
  const td = { padding: '4px 8px', borderBottom: `1px solid ${t.border || '#334155'}` }
  const aviso = (m) => <div role="alert" style={{ color: '#ef4444', fontSize: 12, margin: '6px 0', whiteSpace: 'pre-wrap' }}>{m}</div>
  const caja = { height: '45vh', minHeight: 200, overflow: 'auto', fontFamily: 'monospace', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all', background: '#0b1020', color: '#e2e8f0', borderRadius: 6, padding: 8 }
  const barra = { display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', margin: '6px 0' }
  const inp = { background: 'transparent', color: t.text, border: `1px solid ${t.border || '#334155'}`, borderRadius: 6, padding: '5px 8px', fontSize: 12 }

  const barra0 = { display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center' }
  const inp0 = { background: 'transparent', color: t.text, border: `1px solid ${t.border || '#334155'}`, borderRadius: 6, padding: '3px 6px', fontSize: 12 }
  const hayNuevas = pausado && modo === 'uno' && selFuente && selFuente.bytes > offVis
  const alFinal = () => { const el = logRef.current; if (el) el.scrollTop = el.scrollHeight }
  return (
    <div style={{ ...PANEL_SCROLL, background: t.bg, color: t.text }}>
    <div style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
      <strong style={{ fontSize: 15 }}>📈 Monitor</strong>
      <div style={{ fontSize: 12, color: t.muted }}>Sirve para MLOps v2, Orquestador y Grafos: clúster YARN, logs de ejecución y resumen de la corrida.</div>
      <div style={{ ...card, ...barra0 }}>
        <label style={{ fontSize: 12, fontWeight: 700 }}><input type="checkbox" checked={autoOn} onChange={(e) => setAutoOn(e.target.checked)} /> Actualizar automáticamente</label>
        <label style={{ fontSize: 12 }}>Logs cada{' '}
          <select value={intLog} onChange={(e) => setIntLog(Number(e.target.value))} style={inp0} aria-label="Intervalo de logs">
            {INTERVALOS_LOG.map((n) => <option key={n} value={n}>{n} s</option>)}
          </select>
        </label>
        <span style={{ fontSize: 12, color: t.muted }}>
          {!autoOn ? 'Automático apagado: use Refrescar / Actualizar.' : visible ? 'Activo (se detiene solo si la pestaña queda oculta).' : 'En pausa: la pestaña está oculta.'}
        </span>
      </div>
      <TerminalMonitorCard t={t} card={card} />
      <GuiaMonitorPanel t={t} />
      <div ref={yarnRef} style={{ ...card, minWidth: 0, minHeight: 0 }}>
        <h4 style={{ margin: '0 0 8px' }}>Clúster YARN</h4>
        {info && !yarnOk && <div style={{ fontSize: 12, color: t.muted }}>{info.error || 'YARN no está disponible en este equipo.'} Las secciones de logs siguen funcionando.</div>}
        {yarnOk && (<>
          <div style={barra}>
            <select value={estado} onChange={(e) => setEstado(e.target.value)} style={inp} aria-label="Estado">
              {ESTADOS_YARN.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <label style={{ fontSize: 12 }}><input type="checkbox" checked={soloMios} onChange={(e) => setSoloMios(e.target.checked)} /> Solo mis aplicaciones</label>
            <button style={btn(false)} onClick={() => cargarApps(true)}>Actualizar</button>
            <label style={{ fontSize: 12 }}>Cada{' '}
              <select value={intYarn} onChange={(e) => setIntYarn(Number(e.target.value))} style={inp} aria-label="Intervalo de YARN">
                {INTERVALOS_YARN.map((n) => <option key={n} value={n}>{n} s</option>)}
              </select>
            </label>
            <Hace ts={yAct} style={{ fontSize: 12, color: t.muted }} />
            <span style={{ fontSize: 11, color: t.muted }}>(YARN es más lento: cada consulta arranca una JVM)</span>
          </div>
          <div style={{ overflow: 'auto', maxHeight: '30vh' }}>
            <table style={{ borderCollapse: 'collapse', fontSize: 12, width: '100%' }}>
              <thead><tr>{['ID', 'Nombre', 'Usuario', 'Cola', 'Estado', 'Estado final', 'Progreso'].map((h) => <th key={h} style={th}>{h}</th>)}</tr></thead>
              <tbody>
                {apps.map((a) => (
                  <tr key={a.id} onClick={() => verApp(a.id)} style={{ cursor: 'pointer', background: a.id === appSel ? 'rgba(59,130,246,.18)' : 'transparent' }}>
                    <td style={td}>{a.id}</td><td style={td}>{a.nombre}</td><td style={td}>{a.usuario}</td><td style={td}>{a.cola}</td>
                    <td style={td}>{a.estado}</td><td style={td}>{a.estado_final}</td><td style={td}>{a.progreso}%</td>
                  </tr>
                ))}
                {!apps.length && <tr><td style={{ ...td, color: t.muted }} colSpan={7}>Sin aplicaciones en este estado.</td></tr>}
              </tbody>
            </table>
          </div>
        </>)}
        {yErr && aviso(yErr)}
        {killMsg && <div style={{ color: '#22c55e', fontSize: 12, margin: '6px 0' }}>{killMsg}</div>}
        {det && (
          <div style={{ marginTop: 10, fontSize: 12, minWidth: 0 }}>
            <b>{det.app}</b> · {det.nombre} · {det.usuario} · cola {det.cola} · {det.estado}/{det.estado_final} · {det.progreso}%
            <div>Memoria: {det.memoria_mb_s ?? '—'} MB·s · vcores: {det.vcore_s ?? '—'} · Inicio: {det.inicio || '—'} · Fin: {det.fin || '—'}</div>
            {det.url && <div>Tracking URL: <a href={det.url} target="_blank" rel="noopener noreferrer" style={{ color: t.accent || '#60a5fa' }}>{det.url}</a></div>}
            {det.diagnostico && <><b>Diagnostics:</b><div style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all', fontFamily: 'monospace', color: t.muted }}>{det.diagnostico}</div></>}
            <div style={barra}>
              <button style={btn(false)} onClick={verLogsYarn}>Ver logs de executors</button>
              <label><input type="checkbox" checked={soloErr} onChange={(e) => setSoloErr(e.target.checked)} /> solo errores</label>
              {puedeKill && <button style={{ ...btn(false), color: '#ef4444', borderColor: '#ef4444' }} onClick={() => setKill(true)}>Terminar aplicación</button>}
            </div>
            {kill && (
              <div role="dialog" aria-label="Confirmar terminar aplicación" style={{ ...card, border: '1px solid #ef4444' }}>
                ¿Terminar esta aplicación? Esta acción no se puede deshacer.
                <div><b>ID:</b> {det.app} · <b>Nombre:</b> {det.nombre} · <b>Usuario:</b> {det.usuario}</div>
                <div style={barra}>
                  <button style={{ ...btn(true), background: '#ef4444', borderColor: '#ef4444' }} onClick={terminar}>Confirmar</button>
                  <button style={btn(false)} onClick={() => setKill(false)}>Cancelar</button>
                </div>
              </div>
            )}
            {yLogs && (<>
              {yLogs.truncado && <div style={{ color: '#f59e0b' }}>Se muestran solo las últimas 500 líneas de {yLogs.total}.</div>}
              <div style={caja}>{(yLogs.lineas || []).join('\n') || 'Sin líneas.'}</div>
            </>)}
          </div>
        )}
      </div>

      <div style={{ ...card, minWidth: 0, minHeight: 0 }}>
        <h4 style={{ margin: '0 0 8px' }}>Logs de ejecución</h4>
        <div style={barra}>
          <span style={{ fontSize: 12 }}>Origen:</span>
          {ORIGENES.map(([v, et]) => <button key={v || 'todos'} style={btn(origen === v)} onClick={() => { setOrigen(v); if (ruta && v && fuentes.find((f) => f.ruta === ruta)?.origen !== v) setRuta('') }}>{et}</button>)}
          <button style={btn(false)} onClick={cargarFuentes}>Refrescar</button>
          <button style={btn(modo === 'todos')} onClick={() => setModo(modo === 'todos' ? 'uno' : 'todos')}>Todos los logs (vista unida)</button>
          {modo === 'todos' && (
            <label style={{ fontSize: 12 }}>cambiados en los últimos{' '}
              <select value={minutos} onChange={(e) => setMinutos(Number(e.target.value))} style={inp} aria-label="Minutos">
                {MINUTOS_TODOS.map((n) => <option key={n} value={n}>{n} min</option>)}
              </select>
            </label>
          )}
          <input value={manual} onChange={(e) => setManual(e.target.value)} placeholder="Ruta de log (ej. /tmp/bnx_runs/20250101-000000-abc123.log)" style={{ ...inp, flex: '1 1 260px', minWidth: 0 }} />
          <button style={btn(false)} onClick={() => manual.trim() && elegir(manual.trim())}>Abrir ruta</button>
        </div>
        {fErr && aviso(fErr)}
        {!fuentesVis.length && !fErr && !!fuentes.length && <div style={{ fontSize: 12, color: t.muted }}>No hay logs de este origen.{origen === 'grafos' ? ' La conversión de grafos no deja log propio: solo aparecen los .log que las ejecuciones dejan dentro de output/.' : ''}</div>}
        {!fuentes.length && !fErr && <div style={{ fontSize: 12, color: t.muted }}>No hay logs en las carpetas permitidas. Agregue carpetas con BNX_MONITOR_DIRS{carpetas.length ? ` (actuales: ${carpetas.join(', ')})` : ''}</div>}
        <div style={{ maxHeight: '25vh', overflow: 'auto', fontSize: 12 }}>
          {TIPO_LOG.map(([tp, et]) => {
            const lst = fuentesVis.filter((f) => f.origen === tp)
            return lst.length ? (
              <div key={tp}><b>{et}</b>
                {lst.map((f) => (
                  <div key={f.ruta} onClick={() => elegir(f.ruta)} style={{ cursor: 'pointer', padding: '2px 6px', wordBreak: 'break-all', background: f.ruta === ruta ? 'rgba(59,130,246,.18)' : 'transparent' }}>
                    {f.nombre} · {fmtBytes(f.bytes)} · {fmtFecha(f.mtime)}
                  </div>
                ))}
              </div>
            ) : null
          })}
        </div>
        {(ruta || modo === 'todos') && (<>
          <div style={barra}>
            {modo === 'todos'
              ? <b style={{ fontSize: 12 }}>Todos los logs{origen ? ` (${origen})` : ''} con cambios en los últimos {minutos} min · cada línea lleva el nombre de su log</b>
              : <b style={{ fontSize: 12, wordBreak: 'break-all' }}>{ruta}</b>}
            {modo === 'uno' && <a href={`${MONITOR_URL}/descargar?ruta=${encodeURIComponent(ruta)}`} style={{ ...btn(false), textDecoration: 'none' }}>Descargar</a>}
            {pausado && (
              <button style={{ ...btn(true), background: '#f59e0b', borderColor: '#f59e0b', color: '#111' }} onClick={alFinal}>
                {modo === 'uno' ? (hayNuevas ? '⏸ En pausa: hay líneas nuevas ↓ Ir al final' : '⏸ En pausa ↓ Ir al final') : '⏸ En pausa (puede haber líneas nuevas) ↓ Ir al final'}
              </button>
            )}
          </div>
          <div style={barra}>
            {FILTROS_LOG.map((f) => (
              <button key={f} style={btn(filtros.includes(f))} onClick={() => setFiltros((p) => (p.includes(f) ? p.filter((x) => x !== f) : p.concat(f)))}>{f}</button>
            ))}
            {filtros.length > 0 && <button style={btn(false)} onClick={() => setFiltros([])}>Quitar filtros</button>}
          </div>
          {lErr && aviso(lErr)}
          <div ref={logRef} style={caja} onScroll={(e) => {
            const el = e.currentTarget
            const abajo = el.scrollTop + el.clientHeight >= el.scrollHeight - 20
            pegado.current = abajo; pausadoRef.current = !abajo; setPausado(!abajo)
          }}>
            {lineas.length ? lineas.join('\n') : 'Sin líneas.'}
          </div>
        </>)}
      </div>

      {ruta && (
        <div style={{ ...card, minWidth: 0, minHeight: 0 }}>
          <h4 style={{ margin: '0 0 8px' }}>Resumen de la corrida</h4>
          {res && !res.ok && aviso(res.error || 'No se pudo resumir el log')}
          {res?.ok && (<div style={{ fontSize: 12 }}>
            <div>Estado global: <b style={{ color: RUN_COLOR[res.estado] || t.muted }}>{res.estado}</b> · tipo: {res.tipo}</div>
            {res.error_final && <div style={{ color: '#ef4444', fontFamily: 'monospace', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>Error: {res.error_final}</div>}
            {(res.jobs || []).length > 0 && (
              <div style={{ overflow: 'auto', maxHeight: '30vh' }}>
                <table style={{ borderCollapse: 'collapse', width: '100%' }}>
                  <thead><tr>{['Job / paso', 'Estado', 'Segundos'].map((h) => <th key={h} style={th}>{h}</th>)}</tr></thead>
                  <tbody>{res.jobs.map((j, i) => (
                    <tr key={`${j.ruta || j.nombre}-${i}`}>
                      <td style={td}>{j.nombre}</td>
                      <td style={{ ...td, color: RUN_COLOR[j.estado] || t.muted, fontWeight: 700 }}>{j.estado}</td>
                      <td style={td}>{j.segundos ?? '—'}</td>
                    </tr>))}</tbody>
                </table>
              </div>
            )}
            {(res.app_ids || []).length > 0 && (
              <div style={barra}>Aplicaciones YARN:
                {res.app_ids.map((id) => <button key={id} style={btn(false)} onClick={() => irAApp(id)}>{id}</button>)}
              </div>
            )}
          </div>)}
        </div>
      )}
    </div>
    </div>
  )
}

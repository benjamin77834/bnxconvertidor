import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import ReactFlow, {
  Background, Controls, MiniMap, MarkerType,
  useNodesState, useEdgesState, Handle, Position,
} from 'reactflow'
import 'reactflow/dist/style.css'
import { ORQUESTADOR_URL, MONITOR_URL } from '../config'
import ParquetVisor from './ParquetVisor'
import GuiaMonitorPanel from './GuiaMonitorPanel'
import ParamsPanel from './ParamsPanel'
import DatosEntradasModal from './DatosEntradasModal'

// Colores por estado de la accion del paso
const STATUS_COLOR = {
  ok: '#22c55e',            // tiene .py convertido / script presente
  faltante: '#ef4444',      // referencia un archivo que no esta en la carpeta
  sin_convertir: '#f59e0b', // el grafo existe pero no se convirtio
  no_traducido: '#64748b',  // tarea de programa/script sin traduccion automatica
  editado: '#a855f7',       // accion editada desde la GUI (se puede restaurar la original)
}

// Ubicacion de ejecucion de cada paso: color / icono / etiqueta
const UBIC = {
  local: { label: 'Local', icon: '🖥️', color: '#3b82f6' },
  remoto: { label: 'Remoto', icon: '🔌', color: '#14b8a6' },
  nube: { label: 'Nube', icon: '☁️', color: '#f97316' },
}

// Tipos de paso y campos de su formulario (kind: text|int|list|kv|json|bool|select|job)
const TIPOS_UI = {
  graph: { label: 'Grafo convertido (*_spark.py)', ubic: 'local', fields: [
    { k: 'target', label: 'Job convertido del proyecto', kind: 'job', req: true }] },
  python: { label: 'Python (.py)', ubic: 'local', fields: [
    { k: 'target', label: 'Script .py', kind: 'text', req: true, ph: 'scripts/mi_script.py' },
    { k: 'args', label: 'Argumentos (uno por línea)', kind: 'list' }] },
  shell: { label: 'Shell / .ksh / .sh', ubic: 'local', fields: [
    { k: 'comando', label: 'Comando o script', kind: 'text', req: true, ph: 'prepara_directorios.ksh arg1' }] },
  spark_submit: { label: 'spark-submit', ubic: 'local', fields: [
    { k: 'target', label: 'Job .py', kind: 'text', req: true, ph: 'output/proy/job_spark.py' },
    { k: 'master', label: 'Master', kind: 'text', ph: 'local[*] / yarn' },
    { k: 'spark_args', label: 'Args de spark-submit (uno por línea)', kind: 'list' },
    { k: 'args', label: 'Argumentos del job (uno por línea)', kind: 'list' }] },
  sql: { label: 'SQL / base de datos (secuencia, procedure, insert…)', ubic: 'local', fields: [
    { k: 'motor', label: 'Motor', kind: 'select', opts: ['spark_sql', 'jdbc', 'beeline', 'bteq', 'sqlplus'] },
    { k: 'sentencia', label: 'Sentencia SQL (varias separadas por ;). Admite ${PARAM}', kind: 'area', req: true,
      ph: "INSERT INTO ${ESQUEMA}.log_status VALUES (seq_log.NEXTVAL, 'running')" },
    { k: 'url', label: 'URL JDBC (jdbc:…) / host (bteq) / conexión (sqlplus)', kind: 'text', only: ['jdbc', 'beeline', 'bteq', 'sqlplus'], ph: 'jdbc:oracle:thin:@host:1521/SERVICIO' },
    { k: 'driver', label: 'Clase del driver JDBC', kind: 'text', only: ['jdbc'], ph: 'oracle.jdbc.OracleDriver' },
    { k: 'jar', label: 'Ruta del .jar del driver', kind: 'text', only: ['jdbc'] },
    { k: 'usuario', label: 'Usuario', kind: 'text', only: ['jdbc', 'beeline', 'bteq', 'sqlplus'] },
    { k: 'password_env', label: 'Variable de entorno con la contraseña (solo el NOMBRE)', kind: 'text', only: ['jdbc', 'beeline', 'bteq', 'sqlplus'], ph: 'DB_PASSWORD' },
    { k: 'hivevar', label: '--hivevar (clave=valor por línea)', kind: 'kv', only: ['beeline'] }] },
  esperar_archivo: { label: 'Esperar archivo (sensor)', ubic: 'local', fields: [
    { k: 'ruta', label: 'Ruta local (admite *) o s3://bucket/clave', kind: 'text', req: true },
    { k: 'timeout_s', label: 'Timeout (s)', kind: 'int', ph: '300' },
    { k: 'intervalo_s', label: 'Intervalo (s)', kind: 'int', ph: '10' },
    { k: 'profile', label: 'AWS profile (si es s3://)', kind: 'text' },
    { k: 'region', label: 'AWS region (si es s3://)', kind: 'text' }] },
  ssh: { label: 'SSH (comando remoto)', ubic: 'remoto', fields: [
    { k: 'host', label: 'Host', kind: 'text', req: true, ph: 'servidor.empresa.com' },
    { k: 'usuario', label: 'Usuario', kind: 'text' },
    { k: 'puerto', label: 'Puerto', kind: 'int', ph: '22' },
    { k: 'identidad', label: 'Ruta de la clave (nunca su contenido)', kind: 'text', ph: '~/.ssh/id_ed25519' },
    { k: 'comando', label: 'Comando remoto', kind: 'text', req: true }] },
  http: { label: 'HTTP (webhook / API)', ubic: 'remoto', fields: [
    { k: 'metodo', label: 'Método', kind: 'select', opts: ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'] },
    { k: 'url', label: 'URL', kind: 'text', req: true, ph: 'https://...' },
    { k: 'body', label: 'Body (JSON)', kind: 'json' },
    { k: 'headers', label: 'Headers sin secretos (clave=valor por línea)', kind: 'kv' },
    { k: 'token_env', label: 'Variable de entorno con el token (nombre)', kind: 'text', ph: 'MI_TOKEN' },
    { k: 'timeout_s', label: 'Timeout (s)', kind: 'int', ph: '30' }] },
  glue_job: { label: 'AWS Glue job', ubic: 'nube', fields: [
    { k: 'job_name', label: 'Nombre del job', kind: 'text', req: true },
    { k: 'args', label: 'Argumentos (--clave=valor por línea)', kind: 'kv' },
    { k: 'profile', label: 'AWS profile', kind: 'text' }, { k: 'region', label: 'AWS region', kind: 'text' }] },
  emr_step: { label: 'AWS EMR step (Spark)', ubic: 'nube', fields: [
    { k: 'cluster_id', label: 'Cluster ID', kind: 'text', req: true, ph: 'j-XXXXXXXX' },
    { k: 'script', label: 'Script en S3', kind: 'text', req: true, ph: 's3://bucket/job.py' },
    { k: 'args', label: 'Argumentos (uno por línea)', kind: 'list' },
    { k: 'nombre', label: 'Nombre del step', kind: 'text' },
    { k: 'action_on_failure', label: 'Si falla', kind: 'select', opts: ['CONTINUE', 'CANCEL_AND_WAIT', 'TERMINATE_CLUSTER'] },
    { k: 'profile', label: 'AWS profile', kind: 'text' }, { k: 'region', label: 'AWS region', kind: 'text' }] },
  lambda: { label: 'AWS Lambda', ubic: 'nube', fields: [
    { k: 'function_name', label: 'Función (nombre o ARN)', kind: 'text', req: true },
    { k: 'payload', label: 'Payload (JSON)', kind: 'json' },
    { k: 'profile', label: 'AWS profile', kind: 'text' }, { k: 'region', label: 'AWS region', kind: 'text' }] },
  s3_copy: { label: 'S3 copiar (aws s3 cp)', ubic: 'nube', fields: [
    { k: 'origen', label: 'Origen (local o s3://)', kind: 'text', req: true },
    { k: 'destino', label: 'Destino (local o s3://)', kind: 'text', req: true },
    { k: 'recursivo', label: 'Recursivo (carpeta)', kind: 'bool' },
    { k: 'profile', label: 'AWS profile', kind: 'text' }, { k: 'region', label: 'AWS region', kind: 'text' }] },
}

const ubicDe = (a) => {
  if (!a) return 'local'
  if (a.type === 'sql') return (a.motor || 'spark_sql') === 'spark_sql' ? 'local' : 'remoto'
  if (a.type === 'esperar_archivo') return String(a.ruta || '').startsWith('s3://') ? 'nube' : 'local'
  return TIPOS_UI[a.type]?.ubic || 'local'
}

// Texto corto de lo que hace un paso
const resumenAccion = (a) => {
  if (!a) return ''
  const t = a.type
  if (t === 'python' || t === 'spark_submit' || t === 'graph') return (a.target || '').split('/').pop()
  if (t === 'shell') return a.comando
  if (t === 'ssh') return `${a.usuario ? a.usuario + '@' : ''}${a.host}: ${a.comando}`
  if (t === 'http') return `${a.metodo || 'GET'} ${a.url}`
  if (t === 'esperar_archivo') return a.ruta
  if (t === 'glue_job') return a.job_name
  if (t === 'emr_step') return `${a.cluster_id} ${a.script}`
  if (t === 'lambda') return a.function_name
  if (t === 's3_copy') return `${a.origen} → ${a.destino}`
  if (t === 'sql') { const x = String(a.sentencia || '').replace(/\s+/g, ' '); return `[${a.motor || 'spark_sql'}] ${x.length > 60 ? x.slice(0, 60) + '…' : x}` }
  return ''
}

const campoATexto = (f, v) => {
  if (f.kind === 'bool') return !!v
  if (v === undefined || v === null) return ''
  if (f.kind === 'list') return (v || []).join('\n')
  if (f.kind === 'kv') return Object.entries(v || {}).map(([k, x]) => `${k}=${x}`).join('\n')
  if (f.kind === 'json') return typeof v === 'string' ? v : JSON.stringify(v, null, 2)
  return String(v)
}

// Texto del formulario -> valor del campo (undefined = vacío, no se envía)
const textoACampo = (f, v) => {
  if (f.kind === 'bool') return v ? true : undefined
  const t = String(v ?? '').trim()
  if (!t) return undefined
  if (f.kind === 'int') {
    if (!/^\d+$/.test(t)) throw new Error(`${f.label}: debe ser un entero`)
    return Number(t)
  }
  if (f.kind === 'list') return String(v).split('\n').map(x => x.replace(/\r$/, '')).filter(x => x.trim() !== '')
  if (f.kind === 'kv') {
    const o = {}
    String(v).split('\n').filter(x => x.trim()).forEach(l => {
      const i = l.indexOf('=')
      if (i < 1) throw new Error(`${f.label}: use clave=valor (línea: ${l})`)
      o[l.slice(0, i).trim()] = l.slice(i + 1)
    })
    return o
  }
  if (f.kind === 'area') return String(v).replace(/\r\n/g, '\n').trim()
  if (f.kind === 'json') {
    try { return JSON.parse(t) } catch { throw new Error(`${f.label}: JSON inválido`) }
  }
  return t
}

// Colores del estado de ejecucion de cada nodo (en vivo)
const RUN_COLOR = {
  corriendo: '#3b82f6', ok: '#22c55e', fallo: '#ef4444', omitido: '#94a3b8', cancelado: '#f59e0b',
}
// Panel desplazable dentro de la columna del Orquestador: minHeight:0 evita que el contenido lo
// agrande (sin scroll) y overflow:'auto' muestra la barra (en Windows es clasica, no overlay).
const PANEL_SCROLL = { flex: '1 1 0', minHeight: 0, minWidth: 0, overflow: 'auto' }
const RUN_LABEL = { corriendo: 'corriendo', ok: 'ok', fallo: 'falló', omitido: 'omitido', cancelado: 'cancelado' }
// Un server arrancado ANTES de existir el ZIP de proyecto no conoce la accion y la trata como un plan
const SERVER_VIEJO = 'el servidor corre una versión anterior sin "Proyecto ZIP": reinícialo (start_server) para usarlo'
const esServerViejo = (m) => /archivo invalido \(debe ser output/.test(m || '')
const NIVEL = { ok: { icon: '✔', color: '#22c55e' }, warn: { icon: '⚠', color: '#f59e0b' }, error: { icon: '✖', color: '#ef4444' } }

async function post(path, body) {
  let r
  try {
    r = await fetch(`${ORQUESTADOR_URL}/${path}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    })
  } catch {
    // 'Failed to fetch' = la conexion se corto o el server no respondio
    throw Object.assign(new Error('El servidor no respondió (¿se cayó? revisa la terminal de start_server)'), { data: {} })
  }
  const txt = await r.text()
  let d = {}
  try { d = txt ? JSON.parse(txt) : {} } catch { d = { error: txt.slice(0, 300) } }
  if (!r.ok) throw Object.assign(new Error(d.error || `HTTP ${r.status}`), { data: d })
  return d
}

// Booleano persistido en localStorage ('1'/'0'); sin storage (modo privado) funciona en memoria
function usePersist(key, def) {
  const [v, setV] = useState(() => {
    try { const x = localStorage.getItem(key); return x === null ? def : x === '1' } catch { return def }
  })
  const set = useCallback((n) => setV(prev => {
    const nv = typeof n === 'function' ? n(prev) : n
    try { localStorage.setItem(key, nv ? '1' : '0') } catch { /* sin storage */ }
    return nv
  }), [key])
  return [v, set]
}

// Boton de cabecera para colapsar/expandir un panel
function ToggleBtn({ abierto, onClick, label, btn, controls }) {
  return (
    <button style={{ ...btn(false), padding: '0 8px', fontSize: 13, lineHeight: '20px' }} onClick={onClick}
      aria-expanded={abierto} aria-controls={controls}
      aria-label={`${abierto ? 'Colapsar' : 'Expandir'} ${label}`} title={`${abierto ? 'Colapsar' : 'Expandir'} ${label}`}>
      {abierto ? '▾' : '▸'}</button>
  )
}

// Datasets (parquet/csv) de <base>/output y <base>/raw, clicables para abrir el visor
function DatasetsRapidos({ t, btn, base, onAbrir, refresco }) {
  const [lista, setLista] = useState(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    let vivo = true
    post('datasets', { base_path: base }).then(d => { if (vivo) { setLista(d.datasets || []); setErr('') } })
      .catch(e => { if (vivo) { setLista([]); setErr(e.message) } })
    return () => { vivo = false }
  }, [base, refresco])
  if (err) return <div style={{ fontSize: 11, color: t.muted, marginTop: 4 }}>Visor: {err}</div>
  if (!lista) return null
  const grupo = (zona) => lista.filter(d => d.zona === zona)
  return (
    <div style={{ marginTop: 6, fontSize: 12 }}>
      <b>Ver datos</b> <span style={{ color: t.muted }}>(clic para abrir el visor)</span>
      {['output', 'raw'].map(z => (
        <div key={z} style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center', marginTop: 3 }}>
          <span style={{ color: t.muted, width: 48 }}>{z}</span>
          {grupo(z).length === 0 && <span style={{ color: t.muted }}>(vacío)</span>}
          {grupo(z).map(d => (
            <button key={d.nombre} style={{ ...btn(false), padding: '0 6px', fontSize: 11, wordBreak: 'break-all' }}
              onClick={() => onAbrir(z, d.nombre)} aria-label={`Ver datos de ${z}/${d.nombre}`}>
              {d.nombre}</button>))}
        </div>))}
    </div>
  )
}

const EXT_OK = ['.pset', '.plan', '.mp', '.xfr', '.dml', '.ksh', '.dbc']
const extOf = (n) => (n.match(/\.[^.]+$/) || [''])[0].toLowerCase()

// File -> base64 (por trozos: String.fromCharCode con arrays enormes revienta la pila)
async function toB64(file) {
  const buf = new Uint8Array(await file.arrayBuffer())
  let bin = ''
  for (let i = 0; i < buf.length; i += 0x8000) {
    bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000))
  }
  return btoa(bin)
}

// Orden en niveles: nivel = camino mas largo desde una raiz (sin dependencias)
function layout(steps) {
  const byId = Object.fromEntries(steps.map(s => [s.id, s]))
  const memo = {}
  const lvl = (id, seen = new Set()) => {
    if (memo[id] !== undefined) return memo[id]
    if (seen.has(id)) return 0
    seen.add(id)
    const deps = (byId[id]?.depends_on || []).filter(d => byId[d])
    memo[id] = deps.length ? 1 + Math.max(...deps.map(d => lvl(d, seen))) : 0
    return memo[id]
  }
  const cols = {}
  steps.forEach(s => { (cols[lvl(s.id)] ||= []).push(s.id) })
  const pos = {}
  Object.entries(cols).forEach(([c, ids]) => ids.forEach((id, i) => {
    pos[id] = { x: Number(c) * 290, y: i * 110 }
  }))
  return pos
}

// true si anadir "step depende de dep" crearia un ciclo
function createsCycle(steps, stepId, depId) {
  if (stepId === depId) return true
  const byId = Object.fromEntries(steps.map(s => [s.id, s]))
  const seen = new Set()
  const stack = [depId]
  while (stack.length) {
    const cur = stack.pop()
    if (cur === stepId) return true
    if (seen.has(cur)) continue
    seen.add(cur)
    ;(byId[cur]?.depends_on || []).forEach(d => stack.push(d))
  }
  return false
}

function StepNode({ data }) {
  const s = data.step
  const color = STATUS_COLOR[s.action?.status] || '#64748b'
  const tgt = s.action?.target ? s.action.target.split(/[\\/]/).pop() : (s.action?.source || '')
  const nuevo = s.action?.type in TIPOS_UI && s.action.type !== 'graph'
  const u = s.action?.type === 'plan' ? null : UBIC[ubicDe(s.action)]
  const rc = data.run ? RUN_COLOR[data.run] : null
  return (
    <div style={{
      width: 230, padding: '8px 10px', borderRadius: 8,
      background: data.theme.card || '#1e2433', color: data.theme.text || '#e2e8f0',
      border: `${rc ? 3 : 2}px ${s.solo_en_fallo ? 'dashed' : 'solid'} ${data.selected ? '#38bdf8' : (rc || color)}`,
      ...(rc ? { background: `${rc}22` } : {}),
      boxShadow: u ? `inset 6px 0 0 ${u.color}` : undefined,
      opacity: s.enabled ? 1 : 0.45, fontSize: 12,
    }}>
      <Handle type="target" position={Position.Left} />
      {u && <div style={{ fontSize: 10, fontWeight: 700, color: u.color }}>{u.icon} {u.label}</div>}
      <div style={{ fontWeight: 700, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
        {s.name}
      </div>
      <div style={{ fontSize: 10, color: data.theme.muted || '#94a3b8', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
        {s.action?.type === 'plan'
          ? `${s.id} · 🧩 plan · ${s.action.pasos ?? '?'} pasos${s.action.pset ? ` · pset ${s.action.pset}` : ''}`
          : nuevo ? `${s.id} · ${s.action.type}: ${resumenAccion(s.action)}`
          : `${s.id} · ${s.action?.type}${tgt ? `: ${tgt}` : ''}`}
      </div>
      <div style={{ fontSize: 10, marginTop: 2 }}>
        <span style={{ color }}>● {s.action?.status === 'sin_convertir' ? 'sin convertir' : s.action?.status}</span>
        {s.editado && <span style={{ color: STATUS_COLOR.editado, fontWeight: 700 }} title="Acción editada desde la GUI"> · ✎ editado</span>}
        {s.agregado && <span style={{ color: '#38bdf8', fontWeight: 700 }}> · ＋ agregado</span>}
        {s.params && Object.keys(s.params).length > 0 && <span style={{ color: '#c084fc' }} title="Parámetros override"> · ⚙{Object.keys(s.params).length}</span>}
        {s.solo_en_fallo && <span style={{ color: '#fb923c' }}> · solo en fallo</span>}
        {!s.enabled && <span> · deshabilitado</span>}
        {data.run && <span style={{ color: rc, fontWeight: 700 }}> · {data.run === 'corriendo' ? '⏳' : '●'} {RUN_LABEL[data.run]}</span>}
      </div>
      <Handle type="source" position={Position.Right} />
    </div>
  )
}
const nodeTypes = { step: StepNode }

// true si el paso 'a' corre antes que 'b' (b depende de a, directa o transitivamente)
function runsBefore(steps, a, b) {
  const byId = Object.fromEntries(steps.map(s => [s.id, s]))
  const seen = new Set()
  const stack = [...(byId[b]?.depends_on || [])]
  while (stack.length) {
    const cur = stack.pop()
    if (cur === a) return true
    if (seen.has(cur)) continue
    seen.add(cur)
    ;(byId[cur]?.depends_on || []).forEach(d => stack.push(d))
  }
  return false
}

// Panel de configuracion de ejecucion (python / spark-submit) y enlaces de datos
function EjecucionPanel({ t, btn, ej, setEj, plan, nameOf, sugerir, addEnlace, toggleEnlace, delEnlace, verDatos }) {
  const [nuevo, setNuevo] = useState({ desde: '', salida: '', hacia: '', entrada: '' })
  const [argsTxt, setArgsTxt] = useState((ej.spark_args || []).join(' '))
  useEffect(() => { setArgsTxt((ej.spark_args || []).join(' ')) }, [plan.plan])  // eslint-disable-line
  const input = { ...btn(false), width: '100%', boxSizing: 'border-box', textAlign: 'left' }
  const jobs = plan.steps.filter(s => s.action?.type === 'graph' && s.action?.target)
  const ioDe = (id, kind) => (plan.steps.find(s => s.id === id)?.action?.io?.[kind] || []).map(x => x.ruta)
  return (
    <div style={{ marginTop: 16, display: 'flex', flexDirection: 'column', gap: 6, color: t.text }}>
      <div style={{ fontWeight: 700 }}>Ejecución</div>
      <label>Modo
        <select value={ej.modo || 'python'} onChange={e => setEj('modo', e.target.value)} style={input}>
          <option value="python">python job.py</option>
          <option value="spark-submit">spark-submit</option>
        </select></label>
      {ej.modo === 'spark-submit' && <label>Args de spark-submit
        <input value={argsTxt} onChange={e => setArgsTxt(e.target.value)}
          onBlur={() => setEj('spark_args', argsTxt.trim() ? argsTxt.trim().split(/\s+/) : [])}
          placeholder="--master local[*]" style={input} /></label>}
      <label>Base path (BNX_BASE_PATH)
        <input value={ej.base_path || ''} onChange={e => setEj('base_path', e.target.value)}
          placeholder="/ruta/local o s3://bucket/prefijo" style={input} /></label>
      <div style={{ fontSize: 10, color: t.muted }}>
        Se usa en la ejecución real (botón "Ejecutar plan (real)", terminal o Airflow) y en "Datos sintéticos".
        En Windows: <code>C:\Users\usuario\bnx</code> o <code>C:/Users/usuario/bnx</code> (carpeta local, sin comillas).
      </div>
      <button style={btn(false)} onClick={() => verDatos()} disabled={!(ej.base_path || '').trim()}
        aria-label="Ver datos parquet de raw y output en el Base path"
        title="Abre el visor de los parquet/csv de <base>/raw y <base>/output">🔍 Ver datos</button>

      <div style={{ fontWeight: 700, marginTop: 10 }}>Enlaces de datos</div>
      <div style={{ fontSize: 10, color: t.muted }}>
        Antes del job destino se copia la salida del origen a su entrada.
      </div>
      {(plan.enlaces || []).length === 0 && <div style={{ fontSize: 11, color: t.muted }}>(ninguno)</div>}
      {(plan.enlaces || []).map(e => (
        <div key={e.id} style={{ fontSize: 11, borderTop: `1px solid ${t.border}`, paddingTop: 4, opacity: e.habilitado === false ? 0.5 : 1 }}>
          <div><b>{e.id}</b> {nameOf(e.desde)} → {nameOf(e.hacia)} <span style={{ color: t.muted }}>({e.origen})</span></div>
          <div style={{ color: t.muted, wordBreak: 'break-all' }}>{e.salida} ⇒ {e.entrada}</div>
          <span style={{ display: 'flex', gap: 4 }}>
            <button style={{ ...btn(false), padding: '0 6px' }} onClick={() => toggleEnlace(e.id)}>
              {e.habilitado === false ? 'Habilitar' : 'Deshabilitar'}</button>
            <button style={{ ...btn(false), padding: '0 6px' }} onClick={() => delEnlace(e.id)}>✕</button>
          </span>
        </div>))}
      <button style={btn(false)} onClick={sugerir}>✨ Sugerir por nombre de dataset</button>
      {jobs.length < 2 && <div style={{ fontSize: 10, color: '#f59e0b' }}>
        Hacen falta al menos 2 pasos con job convertido para enlazar.</div>}
      {jobs.length >= 2 && (<>
        <div style={{ fontSize: 11, fontWeight: 600 }}>Nuevo enlace</div>
        <select value={nuevo.desde} onChange={e => setNuevo({ ...nuevo, desde: e.target.value, salida: '' })} style={input}>
          <option value="">Desde (job origen)…</option>
          {jobs.map(s => <option key={s.id} value={s.id}>{s.name} ({s.id})</option>)}
        </select>
        <input list="io-salidas" value={nuevo.salida} onChange={e => setNuevo({ ...nuevo, salida: e.target.value })}
          placeholder="salida, ej. output/op_x" style={input} />
        <datalist id="io-salidas">{ioDe(nuevo.desde, 'escribe').map(r => <option key={r} value={r} />)}</datalist>
        <select value={nuevo.hacia} onChange={e => setNuevo({ ...nuevo, hacia: e.target.value, entrada: '' })} style={input}>
          <option value="">Hacia (job destino)…</option>
          {jobs.filter(s => !nuevo.desde || runsBefore(plan.steps, nuevo.desde, s.id))
            .map(s => <option key={s.id} value={s.id}>{s.name} ({s.id})</option>)}
        </select>
        <input list="io-entradas" value={nuevo.entrada} onChange={e => setNuevo({ ...nuevo, entrada: e.target.value })}
          placeholder="entrada, ej. raw/input_y" style={input} />
        <datalist id="io-entradas">{ioDe(nuevo.hacia, 'lee').map(r => <option key={r} value={r} />)}</datalist>
        <button style={btn(true)} onClick={() => { addEnlace(nuevo); setNuevo({ desde: '', salida: '', hacia: '', entrada: '' }) }}>+ Añadir enlace</button>
      </>)}
    </div>
  )
}

// Guia "Cómo se usa" (pasos 1-6). Cada paso con pestaña tiene un boton para ir a ella.
const PASOS = [
  { n: 1, titulo: 'Subir los archivos', tab: 'imp', ir: 'Ir a Importar',
    texto: 'En "Importar pset / plan": escribe un nombre de proyecto y arrastra JUNTOS el .plan, sus .pset y los .mp de los grafos que el plan ejecuta (y .xfr/.dml/.ksh si los tienes). Pulsa "Subir". El plan no trae los grafos adentro, solo su ruta: si falta el .mp, ese paso saldrá en rojo.' },
  { n: 2, titulo: 'Procesar', tab: 'imp', ir: 'Ir a Importar',
    texto: 'Junto a tu proyecto pulsa "Procesar": genera el mapa de relaciones, convierte cada .mp a PySpark y crea la orquestación del plan. Al terminar te lleva a "Orquestación".' },
  { n: 3, titulo: 'Revisar el resultado', tab: 'orq', ir: 'Ir a Orquestación',
    texto: 'Cada cuadro es una tarea del plan en su orden. Borde verde = job PySpark listo, rojo = falta un archivo, gris = tarea de Ab Initio sin traducción, punteado = solo corre si algo falla. Clic en un paso con job → "Ver código PySpark". En "Mapa pset ↔ grafo" ves qué pset usa cada grafo y qué falta. Si subiste varios planes, todos aparecen en el selector; si un plan tiene sus psets, además hay una variante por pset (plan__pset) con sus parámetros aplicados.' },
  { n: 4, titulo: 'Acomodar el orden (si hace falta)', tab: 'orq', ir: 'Ir a Orquestación',
    texto: 'Arrastra del punto derecho de un paso al izquierdo de otro: el segundo corre después. Para quitar una dependencia, selecciona la flecha y pulsa Supr. En el panel derecho: deshabilitar, "solo si falla", "continuar si falla". "Invertir flechas" si el orden salió al revés. Pulsa "Guardar" (un ciclo se rechaza). Para encadenar VARIOS planes (uno después de otro): "🧩 Plan de planes", marca los planes en orden y pulsa Crear; luego se acomoda igual.' },
  { n: 5, titulo: 'Preparar la ejecución', tab: 'orq', ir: 'Ir a Orquestación',
    texto: 'Sin ningún paso seleccionado, el panel derecho muestra "Ejecución": elige python o spark-submit y escribe el Base path (carpeta local absoluta, ej. C:\\Users\\tu_usuario\\bnx, o s3://bucket/prefijo). Si un job usa la salida de otro, en "Enlaces de datos" pulsa "Sugerir" o créalos. "Datos sintéticos" genera entradas de prueba en <base>/raw (con ese Base path). "Dry-run" muestra qué correría y en qué orden, sin ejecutar nada.' },
  { n: 6, titulo: 'Ejecutar de verdad desde aquí', tab: null,
    texto: '"▶▶ Ejecutar plan (real)" corre el plan completo (o el plan de planes); al seleccionar un paso, "Ejecutar este paso" corre solo ese y "Desde aquí" corre ese y los que dependen de él. Antes se muestra el dry-run y un chequeo previo (pyspark, Java, en Windows winutils/HADOOP_HOME, datos en <base>/raw) y debes confirmar. Los pasos remotos/nube (ssh, http, Glue, EMR, Lambda, S3) se omiten salvo que marques "permitir pasos remotos/nube". Verás el log en vivo, el estado de cada cuadro (azul corriendo, verde ok, rojo falló, gris omitido) y puedes Cancelar. Al terminar se listan las salidas en <base>/output.',
    extra: 'Por terminal sigue disponible: .venv/bin/python -m src.orquestador ejecutar output/<proyecto>/orquestacion_<plan>.json --ejecutar --base-path <carpeta> [--paso ID | --desde ID]. Para Airflow: "DAG Airflow" y descarga el .py.' },
]

// Crear un "plan de planes": elegir 2+ orquestaciones del proyecto en el orden en que corren.
function ComponerPanel({ t, btn, card, planes, actual, onCreado, onError }) {
  const [orden, setOrden] = useState(() => (actual && !/orquestacion_PLANES_/.test(actual) ? [actual] : []))
  const [nombre, setNombre] = useState('')
  const [cadena, setCadena] = useState(true)
  const [busy, setBusy] = useState(false)
  const etiqueta = (f) => f.split('/').pop().replace(/^orquestacion_/, '').replace(/\.json$/, '')
  const toggle = (f) => setOrden(o => o.includes(f) ? o.filter(x => x !== f) : [...o, f])
  const crear = async () => {
    if (orden.length < 2) { onError('Elige al menos 2 planes.'); return }
    if (!/^[A-Za-z0-9][\w.-]{0,80}$/.test(nombre.trim())) { onError('Escribe un nombre (letras, números, . _ -).'); return }
    setBusy(true)
    try {
      const d = await post('componer', { planes: orden, nombre: nombre.trim(), cadena })
      onCreado(d.file)
    } catch (e) { onError(`No se creó: ${e.message}`) }
    setBusy(false)
  }
  return (
    <div style={{ ...card, margin: '0 12px 8px', fontSize: 12 }}>
      <div style={{ fontWeight: 700, marginBottom: 4 }}>🧩 Nuevo plan de planes</div>
      <div style={{ color: t.muted, marginBottom: 6 }}>
        Marca los planes en el orden en que deben correr (el número indica el orden). Puedes usar el plan base o
        una variante por pset (<code>plan__pset</code>).
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 4, maxHeight: 160, overflowY: 'auto' }}>
        {planes.map(f => (
          <label key={f} style={{ display: 'flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
            <input type="checkbox" checked={orden.includes(f)} onChange={() => toggle(f)} />
            <span style={{ width: 18, textAlign: 'right', color: '#38bdf8', fontWeight: 700 }}>
              {orden.includes(f) ? orden.indexOf(f) + 1 : ''}</span>
            <span style={{ wordBreak: 'break-all' }}>{etiqueta(f)}</span>
          </label>))}
        {planes.length < 2 && <div style={{ color: '#f59e0b' }}>Este proyecto tiene menos de 2 planes.</div>}
      </div>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 8, flexWrap: 'wrap' }}>
        <input value={nombre} onChange={e => setNombre(e.target.value)} placeholder="Nombre, ej. cierre_mensual"
          style={{ ...btn(false), textAlign: 'left', minWidth: 220 }} />
        <label><input type="checkbox" checked={cadena} onChange={e => setCadena(e.target.checked)} /> En cadena (cada uno espera al anterior)</label>
        <button style={btn(true)} onClick={crear} disabled={busy || orden.length < 2}>Crear</button>
      </div>
    </div>
  )
}

// Crear una orquestacion desde cero (sin .plan)
function NuevaPanel({ t, btn, card, proyectos, proyectoInicial, onCreada, onError }) {
  const [nombre, setNombre] = useState('')
  const [proyecto, setProyecto] = useState(proyectoInicial || '')
  const [busy, setBusy] = useState(false)
  const ok = /^[A-Za-z0-9][\w.-]{0,80}$/.test(nombre.trim()) && /^[A-Za-z0-9][\w.-]{0,63}$/.test(proyecto.trim())
  const crear = async () => {
    setBusy(true)
    try {
      const d = await post('nueva', { nombre: nombre.trim(), proyecto: proyecto.trim() })
      onCreada(d.file)
    } catch (e) { onError(`No se creó: ${e.message}`) }
    setBusy(false)
  }
  const inp = { ...btn(false), textAlign: 'left', minWidth: 200 }
  return (
    <div style={{ ...card, margin: '0 12px 8px', fontSize: 12 }}>
      <div style={{ fontWeight: 700, marginBottom: 4 }}>✨ Nueva orquestación (desde cero)</div>
      <div style={{ color: t.muted, marginBottom: 6 }}>
        Crea una orquestación vacía en <code>output/&lt;proyecto&gt;/orquestacion_&lt;nombre&gt;.json</code>; después agrega pasos
        (grafos convertidos, scripts, SSH, HTTP, AWS...) en el panel derecho.
      </div>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <input value={nombre} onChange={e => setNombre(e.target.value)} placeholder="Nombre, ej. cierre_diario" style={inp} />
        <input list="nueva-proyectos" value={proyecto} onChange={e => setProyecto(e.target.value)}
          placeholder="Proyecto (carpeta en output/)" style={inp} />
        <datalist id="nueva-proyectos">{proyectos.map(p => <option key={p} value={p} />)}</datalist>
        <button style={btn(true)} onClick={crear} disabled={busy || !ok}>Crear</button>
      </div>
    </div>
  )
}

// Formulario para agregar/editar un paso de una orquestacion manual
function PasoForm({ t, btn, plan, inicial, proyecto, depsIniciales, titulo, onGuardar, onCancelar, onError }) {
  const esPlan = plan.origen !== 'manual'          // paso de un plan generado desde .plan
  const tipoInicial = (() => {
    const ty = inicial?.action?.type
    if (ty && ty in TIPOS_UI) return ty
    return ty === 'script' ? 'shell' : (inicial ? 'sql' : 'shell')   // noop / no traducido -> SQL por defecto
  })()
  const [tipo, setTipo] = useState(tipoInicial)
  const [nombre, setNombre] = useState(inicial?.name || '')
  const [vals, setVals] = useState(() => {
    const v = {}
    const def = TIPOS_UI[inicial?.action?.type]
    ;(def?.fields || []).forEach(f => { v[f.k] = campoATexto(f, inicial.action[f.k]) })
    if (inicial?.action?.type === 'script') v.comando = inicial.action.target || ''
    return v
  })
  const [deps, setDeps] = useState(inicial?.depends_on || depsIniciales || [])
  const [jobs, setJobs] = useState([])
  const def = TIPOS_UI[tipo]
  const input = { ...btn(false), width: '100%', boxSizing: 'border-box', textAlign: 'left', fontFamily: 'inherit' }
  const motor = vals.motor || 'spark_sql'
  const campos = def.fields.filter(f => !f.only || f.only.includes(motor))
  useEffect(() => {
    if (tipo !== 'graph' || !proyecto) return
    post('jobs', { proyecto }).then(d => setJobs(d.jobs || [])).catch(() => setJobs([]))
  }, [tipo, proyecto])
  const otros = plan.steps.filter(s => s.id !== inicial?.id)
  const u = UBIC[ubicDe({ type: tipo, ruta: vals.ruta, motor })]
  const guardar = () => {
    try {
      if (!nombre.trim()) throw new Error('Escribe un nombre para el paso.')
      const action = { type: tipo }
      campos.forEach(f => {
        const v = textoACampo(f, vals[f.k])
        if (v === undefined && f.req) throw new Error(`Falta: ${f.label}`)
        if (v !== undefined) action[f.k] = v
      })
      onGuardar({ name: nombre.trim(), action, depends_on: deps })
    } catch (e) { onError(e.message) }
  }
  return (
    <div style={{ fontSize: 12, display: 'flex', flexDirection: 'column', gap: 6, color: t.text }}>
      <div style={{ fontWeight: 700, fontSize: 14 }}>{titulo || (inicial ? `Editar paso ${inicial.id}` : 'Agregar paso')}</div>
      {esPlan && inicial && !inicial.agregado && <div style={{ fontSize: 11, color: '#c084fc' }}>
        Paso de Ab Initio ({inicial.action?.type}/{inicial.action?.status}). Al cambiar su acción queda “editado”
        y puedes restaurar la original.</div>}
      <label>Tipo
        <select value={tipo} disabled={!!inicial && !esPlan} onChange={e => { setTipo(e.target.value); setVals({}) }} style={input}>
          {Object.entries(UBIC).map(([k, ub]) => (
            <optgroup key={k} label={`${ub.icon} ${ub.label}`}>
              {Object.entries(TIPOS_UI).filter(([, d]) => d.ubic === k)
                .map(([tk, d]) => <option key={tk} value={tk}>{d.label}</option>)}
            </optgroup>))}
        </select></label>
      <div style={{ color: u.color, fontWeight: 700 }}>{u.icon} Se ejecuta: {u.label}</div>
      <label>Nombre del paso
        <input value={nombre} onChange={e => setNombre(e.target.value)} style={input}
          readOnly={esPlan && !!inicial && !inicial.agregado && !inicial.editado}
          title={esPlan && inicial && !inicial.agregado ? 'El nombre enlaza el paso con el .plan' : undefined} /></label>
      {campos.map(f => (
        <label key={f.k}>{f.label}{f.req ? ' *' : ''}
          {f.kind === 'bool' ? (
            <input type="checkbox" checked={!!vals[f.k]} style={{ marginLeft: 6 }}
              onChange={e => setVals({ ...vals, [f.k]: e.target.checked })} />
          ) : f.kind === 'select' ? (
            <select value={vals[f.k] || f.opts[0]} onChange={e => setVals({ ...vals, [f.k]: e.target.value })} style={input}>
              {f.opts.map(o => <option key={o} value={o}>{o}</option>)}</select>
          ) : f.kind === 'job' ? (<>
            <input list="paso-jobs" value={vals[f.k] || ''} onChange={e => setVals({ ...vals, [f.k]: e.target.value })}
              placeholder={jobs.length ? 'Elige un *_spark.py' : 'output/<proyecto>/<grafo>_spark.py'} style={input} />
            <datalist id="paso-jobs">{jobs.map(j => <option key={j} value={j} />)}</datalist>
            {!jobs.length && <div style={{ fontSize: 10, color: '#f59e0b' }}>
              No hay *_spark.py en output/{proyecto || '<proyecto>'}. Procesa el .mp en "Importar" primero.</div>}
          </>) : (f.kind === 'list' || f.kind === 'kv' || f.kind === 'json') ? (
            <textarea value={vals[f.k] || ''} rows={3} onChange={e => setVals({ ...vals, [f.k]: e.target.value })}
              placeholder={f.ph} style={{ ...input, resize: 'vertical' }} />
          ) : (
            <input value={vals[f.k] ?? ''} onChange={e => setVals({ ...vals, [f.k]: e.target.value })}
              placeholder={f.ph} style={input} />)}
        </label>))}
      {tipo === 'ssh' && <div style={{ fontSize: 10, color: t.muted }}>Usa tu clave / ssh-agent (BatchMode). No se guardan contraseñas.</div>}
      {tipo === 'http' && <div style={{ fontSize: 10, color: t.muted }}>El token se lee de la variable de entorno al ejecutar; no se guarda en el JSON.</div>}
      {tipo === 'sql' && <div style={{ fontSize: 10, color: t.muted }}>
        <b>spark_sql</b>: spark.sql en local[*]. <b>jdbc</b>: DriverManager (secuencias, CALL, INSERT…) vía PySpark o jaydebeapi.
        <b> beeline / bteq / sqlplus</b>: requieren ese cliente instalado. La contraseña nunca se guarda: se lee de la
        variable de entorno indicada. <code>${'{PARAM}'}</code> se expande con los parámetros del pset/plan y el entorno.</div>}
      {def.ubic === 'nube' && <div style={{ fontSize: 10, color: t.muted }}>Usa la CLI <code>aws</code> con tus credenciales; profile/region vacíos toman los de Ejecución.</div>}
      <div style={{ fontWeight: 600 }}>Corre después de:</div>
      {otros.length === 0 && <div style={{ color: t.muted }}>(no hay otros pasos)</div>}
      {otros.map(s => {
        const ciclo = inicial && createsCycle(plan.steps, inicial.id, s.id)
        return (
          <label key={s.id} style={{ opacity: ciclo ? 0.4 : 1 }}>
            <input type="checkbox" disabled={ciclo} checked={deps.includes(s.id)}
              onChange={e => setDeps(e.target.checked ? [...deps, s.id] : deps.filter(x => x !== s.id))} /> {s.name} <span style={{ color: t.muted }}>({s.id})</span>
          </label>)
      })}
      <div style={{ display: 'flex', gap: 6 }}>
        <button style={btn(true)} onClick={guardar}>{inicial ? 'Aplicar' : 'Agregar'}</button>
        <button style={btn(false)} onClick={onCancelar}>Cancelar</button>
      </div>
      <div style={{ fontSize: 10, color: t.muted }}>Aplica al diagrama; pulsa “Guardar” arriba para escribirlo al archivo.</div>
    </div>
  )
}

// ── Monitor: YARN + logs de ejecucion + resumen de la corrida (API /api/monitor/*) ──
const FILTROS_LOG = ['ERROR', 'Exception', 'Traceback', '[diag-escritura]', '[limpieza]', '[cadena]', '[kernel]', '[spark]']
const ESTADOS_YARN = ['RUNNING', 'ACCEPTED', 'FINISHED', 'FAILED', 'KILLED']
const TOPE_LINEAS = 5000
const TIPO_LOG = [['mlops', 'MLOps'], ['orquestador', 'Orquestador'], ['otro', 'Otros']]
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

function MonitorPanel({ t, btn, card }) {
  const [info, setInfo] = useState(null)
  const [estado, setEstado] = useState('RUNNING')
  const [soloMios, setSoloMios] = useState(true)
  const [auto, setAuto] = useState(false)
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
  const [seguir, setSeguir] = useState(false)
  const [lineas, setLineas] = useState([])
  const [lErr, setLErr] = useState('')
  const [res, setRes] = useState(null)
  const yarnRef = useRef(null)
  const logRef = useRef(null)
  const pegado = useRef(true)
  const filtroStr = filtros.join(',')

  const cargarApps = useCallback(async () => {
    const d = await mget('yarn_apps', { estados: estado, solo_mios: soloMios ? '1' : '' })
    if (d.ok) { setApps(d.apps || []); setYErr('') } else { setApps([]); setYErr(d.error || 'Error al consultar YARN') }
  }, [estado, soloMios])
  const verApp = useCallback(async (id) => {
    setAppSel(id); setYLogs(null); setKill(false); setKillMsg('')
    const d = await mget('yarn_estado', { app_id: id })
    if (d.ok) { setDet(d); setYErr('') } else { setDet(null); setYErr(d.error || 'Error al consultar la aplicación') }
  }, [])
  const cargarFuentes = useCallback(async () => {
    const d = await mget('fuentes')
    if (d.ok) { setFuentes(d.fuentes || []); setCarpetas(d.carpetas || []); setFErr('') } else setFErr(d.error || 'Error al listar logs')
  }, [])

  useEffect(() => {
    let vivo = true
    mget('info').then((d) => { if (vivo) setInfo(d) })
    cargarFuentes()
    return () => { vivo = false }
  }, [cargarFuentes])
  const yarnOk = !!info?.yarn_disponible
  useEffect(() => { if (yarnOk) cargarApps() }, [yarnOk, cargarApps])
  useEffect(() => {
    if (!yarnOk || !auto) return undefined
    const h = setInterval(cargarApps, 10000)
    return () => clearInterval(h)
  }, [yarnOk, auto, cargarApps])

  // lectura del log: ultimas 200 lineas y, con "Seguir", solo las nuevas (offset); sin peticiones solapadas
  useEffect(() => {
    setLineas([]); setLErr('')
    if (!ruta) return undefined
    let cancel = false
    let ocupado = false
    let offset = null
    const tick = async () => {
      if (ocupado) return
      ocupado = true
      const d = await mget('log', offset === null ? { ruta, ultimas: 200, filtro: filtroStr } : { ruta, offset, filtro: filtroStr })
      ocupado = false
      if (cancel) return
      if (!d.ok) { setLErr(d.error || 'No se pudo leer el log'); return }
      setLErr('')
      offset = d.offset
      const nuevas = d.lineas || []
      if (d.reiniciado) setLineas(nuevas.slice(-TOPE_LINEAS))
      else if (nuevas.length) setLineas((p) => p.concat(nuevas).slice(-TOPE_LINEAS))
    }
    tick()
    if (!seguir) return () => { cancel = true }
    const h = setInterval(tick, 2000)
    return () => { cancel = true; clearInterval(h) }
  }, [ruta, filtroStr, seguir])
  useEffect(() => {
    const el = logRef.current
    if (el && pegado.current) el.scrollTop = el.scrollHeight
  }, [lineas])

  useEffect(() => {
    setRes(null)
    if (!ruta) return undefined
    let cancel = false
    const cargar = async () => { const d = await mget('resumen', { ruta }); if (!cancel) setRes(d) }
    cargar()
    if (!seguir) return () => { cancel = true }
    const h = setInterval(cargar, 5000)
    return () => { cancel = true; clearInterval(h) }
  }, [ruta, seguir])

  const elegir = (r) => { setSeguir(false); setRuta(r); pegado.current = true }
  const irAApp = (id) => { yarnRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }); verApp(id) }
  const verLogsYarn = async () => {
    const d = await mget('yarn_logs', { app_id: appSel, max_lineas: 500, filtro: soloErr ? 'errores' : '' })
    if (d.ok) { setYLogs(d); setYErr('') } else { setYLogs(null); setYErr(d.error || 'Error al leer los logs de YARN') }
  }
  const terminar = async () => {
    const d = await mpost('yarn_kill', { app_id: appSel, confirmar: true })
    setKill(false)
    if (d.ok) { setKillMsg(d.mensaje || `Aplicación ${appSel} terminada`); setYErr(''); cargarApps(); verApp(appSel) } else setYErr(d.error || 'No se pudo terminar la aplicación')
  }
  const puedeKill = !!(info?.kill_permitido && det && det.usuario === info.usuario)
  const th = { textAlign: 'left', padding: '4px 8px', borderBottom: `1px solid ${t.border || '#334155'}`, whiteSpace: 'nowrap' }
  const td = { padding: '4px 8px', borderBottom: `1px solid ${t.border || '#334155'}` }
  const aviso = (m) => <div role="alert" style={{ color: '#ef4444', fontSize: 12, margin: '6px 0', whiteSpace: 'pre-wrap' }}>{m}</div>
  const caja = { height: '45vh', minHeight: 200, overflow: 'auto', fontFamily: 'monospace', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all', background: '#0b1020', color: '#e2e8f0', borderRadius: 6, padding: 8 }
  const barra = { display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', margin: '6px 0' }
  const inp = { background: 'transparent', color: t.text, border: `1px solid ${t.border || '#334155'}`, borderRadius: 6, padding: '5px 8px', fontSize: 12 }

  return (
    <div style={{ ...PANEL_SCROLL, padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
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
            <button style={btn(false)} onClick={cargarApps}>Actualizar</button>
            <label style={{ fontSize: 12 }}><input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} /> Autoactualizar (10 s)</label>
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
          <button style={btn(false)} onClick={cargarFuentes}>Refrescar</button>
          <input value={manual} onChange={(e) => setManual(e.target.value)} placeholder="Ruta de log (ej. /tmp/bnx_runs/20250101-000000-abc123.log)" style={{ ...inp, flex: '1 1 260px', minWidth: 0 }} />
          <button style={btn(false)} onClick={() => manual.trim() && elegir(manual.trim())}>Abrir ruta</button>
        </div>
        {fErr && aviso(fErr)}
        {!fuentes.length && !fErr && <div style={{ fontSize: 12, color: t.muted }}>No hay logs en las carpetas permitidas. Agregue carpetas con BNX_MONITOR_DIRS{carpetas.length ? ` (actuales: ${carpetas.join(', ')})` : ''}</div>}
        <div style={{ maxHeight: '25vh', overflow: 'auto', fontSize: 12 }}>
          {TIPO_LOG.map(([tp, et]) => {
            const lst = fuentes.filter((f) => (tp === 'otro' ? f.tipo !== 'mlops' && f.tipo !== 'orquestador' : f.tipo === tp))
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
        {ruta && (<>
          <div style={barra}>
            <b style={{ fontSize: 12, wordBreak: 'break-all' }}>{ruta}</b>
            <label style={{ fontSize: 12 }}><input type="checkbox" checked={seguir} onChange={(e) => setSeguir(e.target.checked)} /> Seguir</label>
            <a href={`${MONITOR_URL}/descargar?ruta=${encodeURIComponent(ruta)}`} style={{ ...btn(false), textDecoration: 'none' }}>Descargar</a>
          </div>
          <div style={barra}>
            {FILTROS_LOG.map((f) => (
              <button key={f} style={btn(filtros.includes(f))} onClick={() => setFiltros((p) => (p.includes(f) ? p.filter((x) => x !== f) : p.concat(f)))}>{f}</button>
            ))}
            {filtros.length > 0 && <button style={btn(false)} onClick={() => setFiltros([])}>Quitar filtros</button>}
          </div>
          {lErr && aviso(lErr)}
          <div ref={logRef} style={caja} onScroll={(e) => { const el = e.currentTarget; pegado.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 20 }}>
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
  )
}

function GuiaUso({ t, btn, irA, cerrar }) {
  return (
    <section id="orq-ayuda" aria-label="Cómo se usa el Orquestador"
      style={{ margin: '10px 16px 0', padding: 12, borderRadius: 10, background: t.card || '#152a52',
               border: `1px solid ${t.border || '#1e3a6e'}`, color: t.text || '#e8edf5', maxHeight: '45vh', overflowY: 'auto', flexShrink: 0 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
        <h3 style={{ margin: 0, fontSize: 14 }}>❓ Cómo se usa el Orquestador</h3>
        <span style={{ fontSize: 11, color: t.muted || '#8fa3c4' }}>
          Prueba rápida: abre el proyecto <code>demo_plan_pset_mp</code> (ya procesado) y sigue desde el paso 3.
        </span>
        <button style={{ ...btn(false), marginLeft: 'auto', padding: '2px 8px' }} onClick={cerrar}
          aria-label="Cerrar la guía">✕</button>
      </div>
      <ol style={{ margin: 0, paddingLeft: 0, listStyle: 'none', display: 'grid',
                   gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 8 }}>
        {PASOS.map(p => (
          <li key={p.n} style={{ border: `1px solid ${t.border || '#1e3a6e'}`, borderRadius: 8, padding: 10, fontSize: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
              <span aria-hidden="true" style={{ width: 22, height: 22, borderRadius: 11, display: 'inline-flex',
                alignItems: 'center', justifyContent: 'center', fontWeight: 700, fontSize: 12,
                background: t.accent || '#1a73e8', color: '#fff' }}>{p.n}</span>
              <strong>{p.titulo}</strong>
            </div>
            <p style={{ margin: '0 0 6px', lineHeight: 1.45, color: t.muted || '#8fa3c4' }}>{p.texto}</p>
            {p.cmd && <pre style={{ margin: '0 0 6px', padding: 6, borderRadius: 6, fontSize: 10.5, whiteSpace: 'pre-wrap',
              wordBreak: 'break-all', background: t.codeBg || '#081220' }}>{p.cmd}</pre>}
            {p.extra && <p style={{ margin: '0 0 6px', color: t.muted || '#8fa3c4' }}>{p.extra}</p>}
            {p.tab && <button style={{ ...btn(false), padding: '2px 8px', fontSize: 11 }} onClick={() => irA(p.tab)}>{p.ir} →</button>}
          </li>
        ))}
      </ol>
    </section>
  )
}

// Panel "Entorno de ejecucion" (ZIP offline RHEL 8, Python 3.11 / PySpark 3.5)
const YARN_CONF_DEFAULTS = [
  { k: 'spark.yarn.queue',                     v: 'default',  label: 'Cola YARN' },
  { k: 'spark.executor.instances',             v: '2',        label: 'Executors' },
  { k: 'spark.executor.cores',                 v: '2',        label: 'Cores/executor' },
  { k: 'spark.executor.memory',                v: '4g',       label: 'Mem/executor' },
  { k: 'spark.executor.memoryOverhead',        v: '1g',       label: 'Mem overhead' },
  { k: 'spark.driver.memory',                  v: '2g',       label: 'Mem driver' },
  { k: 'spark.sql.shuffle.partitions',         v: '200',      label: 'Shuffle parts' },
  { k: 'spark.dynamicAllocation.enabled',      v: 'false',    label: 'Dynamic alloc' },
  { k: 'spark.dynamicAllocation.minExecutors', v: '1',        label: 'Min executors' },
  { k: 'spark.dynamicAllocation.maxExecutors', v: '10',       label: 'Max executors' },
]

function EntornoPanel({ t, btn, ej, setEj, flash, guardarSiHaceFalta }) {
  const [abierto, setAbierto] = usePersist('bnx_orq_col_entorno', false)
  const [estado, setEstado] = useState(null)
  const [estadoErr, setEstadoErr] = useState('')
  const [bajando, setBajando] = useState(false)
  const [bajandoLog, setBajandoLog] = useState('')
  const [variante, setVariante] = useState('minimo')
  const [generando, setGenerando] = useState(false)
  const [zipRes, setZipRes] = useState(null)   // {token, filename, mb, sha256, download_url}
  const [zipErr, setZipErr] = useState('')
  // Conf YARN: se guarda en ej.spark_conf (en la orquestacion)
  const sparkConf = ej?.spark_conf || {}
  const setConf = (k, v) => setEj('spark_conf', { ...sparkConf, [k]: v })
  const [mostrarConf, setMostrarConf] = useState(false)

  const cargarEstado = useCallback(async () => {
    setEstadoErr('')
    try {
      const r = await fetch(`${ORQUESTADOR_URL}/entorno/estado`)
      const d = await r.json()
      if (d.ok) setEstado(d)
      else setEstadoErr(d.error || 'Error al leer el estado')
    } catch (e) { setEstadoErr(String(e)) }
  }, [])

  useEffect(() => { if (abierto) cargarEstado() }, [abierto]) // eslint-disable-line

  const bajar = async () => {
    setBajando(true); setBajandoLog('')
    try {
      const r = await fetch(`${ORQUESTADOR_URL}/entorno/bajar`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ desde_github: true }),
      })
      const d = await r.json()
      if (!d.ok) { setBajandoLog('Error: ' + (d.error || 'desconocido')); return }
      setBajandoLog('Bajando… ver log en la pestaña Librerías/Vendor.')
      setTimeout(() => { cargarEstado(); setBajando(false) }, 3000)
    } catch (e) { setBajandoLog('Error de red: ' + e.message) }
    finally { if (!bajando) setBajando(false) }
  }

  const generarZip = async () => {
    setGenerando(true); setZipRes(null); setZipErr('')
    try {
      await guardarSiHaceFalta()
      const r = await fetch(`${ORQUESTADOR_URL}/entorno/zip`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ variante, spark_conf: Object.keys(sparkConf).length ? sparkConf : null }),
      })
      const d = await r.json()
      if (!d.ok) { setZipErr(d.error || 'Error al generar'); return }
      setZipRes(d)
      flash('ok', `ZIP generado: ${d.filename} (${d.mb} MB)`)
    } catch (e) { setZipErr(String(e)) }
    setGenerando(false)
  }

  const inp = { ...btn(false), width: '100%', boxSizing: 'border-box', textAlign: 'left', fontSize: 11 }
  const pyspark = estado?.pyspark || {}
  const ciencia = estado?.ciencia || {}

  return (
    <div style={{ marginTop: 14, color: t.text, fontSize: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: abierto ? 6 : 0 }}>
        <ToggleBtn abierto={abierto} onClick={() => setAbierto(v => !v)} label="entorno de ejecucion" btn={btn} controls="orq-entorno-panel" />
        <strong>Entorno de ejecución</strong>
        <span style={{ color: t.muted, fontSize: 11 }}>Python 3.11 / PySpark 3.5</span>
      </div>
      {abierto && (
        <div id="orq-entorno-panel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {/* Estado del cache */}
          <div style={{ fontSize: 11, color: t.muted }}>
            Cache para RHEL 8 Linux x86_64:
          </div>
          {estadoErr && <div style={{ color: '#f87171', fontSize: 11 }}>{estadoErr}</div>}
          {estado && (
            <div style={{ fontSize: 11, display: 'flex', flexDirection: 'column', gap: 2 }}>
              <div>
                <span style={{ color: pyspark.ok ? '#22c55e' : '#f87171' }}>
                  {pyspark.ok ? '✅' : '✖'} PySpark+py4j</span>
                {pyspark.ok
                  ? <span style={{ color: t.muted }}> {pyspark.mb} MB ({pyspark.wheels?.length || 0} wheels)</span>
                  : <span style={{ color: '#f87171' }}> FALTA: {(pyspark.falta || []).join(', ')}</span>}
              </div>
              <div>
                <span style={{ color: ciencia.ok ? '#22c55e' : '#fca5a5' }}>
                  {ciencia.ok ? '✅' : '⚠'} Ciencia Linux</span>
                {ciencia.ok
                  ? <span style={{ color: t.muted }}> {ciencia.mb} MB ({ciencia.n_wheels} wheels)</span>
                  : <span style={{ color: '#fca5a5' }}> {(ciencia.falta || []).join(', ')} (opcional)</span>}
              </div>
            </div>
          )}
          {!estado && !estadoErr && (
            <div style={{ color: t.muted, fontSize: 11 }}>Cargando estado…</div>
          )}
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button style={{ ...btn(false), padding: '3px 8px', fontSize: 11 }}
              onClick={cargarEstado}>↻ Actualizar</button>
            <button style={{ ...btn(false), padding: '3px 8px', fontSize: 11 }}
              onClick={bajar} disabled={bajando} title="Baja pyspark-py3.11.zip + ciencia-linux-py3.11.zip desde GitHub">
              {bajando ? 'Bajando…' : '⬇ Bajar desde GitHub'}</button>
          </div>
          {bajandoLog && <div style={{ color: '#fca5a5', fontSize: 11 }}>{bajandoLog}</div>}

          {/* Variante */}
          <div style={{ marginTop: 4 }}>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>Variante del ZIP</div>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 2 }}>
              <input type="radio" name="orq-variante" value="minimo" checked={variante === 'minimo'}
                onChange={() => setVariante('minimo')} />
              <span><b>Mínimo</b> — PySpark + pandas + pyarrow + pytest + deps</span>
            </label>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="radio" name="orq-variante" value="completo" checked={variante === 'completo'}
                onChange={() => setVariante('completo')} />
              <span><b>Completo</b> — + xgboost, scikit-learn, scipy, joblib</span>
            </label>
          </div>

          {/* Configuracion YARN (colapsable) */}
          <div>
            <button style={{ ...btn(false), padding: '2px 8px', fontSize: 11 }}
              onClick={() => setMostrarConf(v => !v)}
              aria-expanded={mostrarConf}>
              {mostrarConf ? '▾' : '▸'} Recursos YARN (bnx_spark_resources.conf)
            </button>
            {mostrarConf && (
              <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4 }}>
                <div style={{ color: t.muted, fontSize: 10 }}>
                  Se incluyen en el ZIP como <code>bnx_spark_resources.conf</code>. Se activan con <code>BNX_SPARK=cluster bash run.sh job.py</code>.
                </div>
                {YARN_CONF_DEFAULTS.map(({ k, v: defVal, label }) => (
                  <label key={k} style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                    <span style={{ width: 110, color: t.muted, flexShrink: 0 }}>{label}</span>
                    <input value={sparkConf[k] !== undefined ? sparkConf[k] : defVal}
                      onChange={e => setConf(k, e.target.value)}
                      style={{ ...inp, width: 100 }} />
                  </label>
                ))}
                <button style={{ ...btn(false), padding: '2px 8px', fontSize: 11, marginTop: 2 }}
                  onClick={() => setEj('spark_conf', {})}>↺ Resetear a defaults</button>
              </div>
            )}
          </div>

          {/* Generar ZIP */}
          <button style={{ ...btn(true), fontSize: 12, marginTop: 2 }}
            onClick={generarZip} disabled={generando || !estado}
            title={!estado ? 'Actualiza el estado primero' : `Genera bnx_orq_env_py3.11_linux.zip (variante ${variante})`}>
            {generando ? '⏳ Generando ZIP…' : `📦 Generar entorno ZIP (${variante})`}
          </button>
          {zipErr && <div style={{ color: '#f87171', fontSize: 11 }}>{zipErr}</div>}
          {zipRes && (
            <div style={{ fontSize: 11, display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ color: '#22c55e' }}>✅ {zipRes.filename} · {zipRes.mb} MB</div>
              <div style={{ color: t.muted, wordBreak: 'break-all' }}>sha256: {zipRes.sha256?.slice(0, 20)}…</div>
              <a href={`${ORQUESTADOR_URL.replace('/api/orquestador', '')}${zipRes.download_url}`}
                download={zipRes.filename} style={{ color: '#818cf8', textDecoration: 'underline' }}>
                📥 Descargar {zipRes.filename}</a>
              <div style={{ color: t.muted }}>
                En RHEL 8: <code>unzip {zipRes.filename} &amp;&amp; bash setup.sh</code>
                {' '}luego: <code>bash run.sh job_spark.py</code>
              </div>
            </div>
          )}
          <div style={{ color: t.muted, fontSize: 10, marginTop: 2 }}>
            Para YARN: <code>BNX_SPARK=cluster bash run.sh job.py</code> — edita <code>bnx_spark_resources.conf</code> para queue/memoria/cores.
          </div>
        </div>
      )}
    </div>
  )
}

export default function OrquestadorPage({ theme }) {
  const t = theme || {}
  const [tab, setTab] = useState('orq')
  // Guia de uso: abierta la primera vez; luego se recuerda si el usuario la cerro.
  const [ayuda, setAyuda] = useState(() => {
    try { return localStorage.getItem('bnx_orq_ayuda') !== '0' } catch { return true }
  })
  const toggleAyuda = (v) => setAyuda(prev => {
    const n = typeof v === 'boolean' ? v : !prev
    try { localStorage.setItem('bnx_orq_ayuda', n ? '1' : '0') } catch { /* sin storage */ }
    return n
  })
  const [files, setFiles] = useState([])
  const [maps, setMaps] = useState([])
  const [file, setFile] = useState('')
  const [plan, setPlan] = useState(null)       // plan en edicion
  const [dirty, setDirty] = useState(false)
  const [selId, setSelId] = useState(null)
  const [msg, setMsg] = useState(null)         // {kind:'ok'|'err', text}
  const [dry, setDry] = useState(null)         // salida del dry-run
  const [busy, setBusy] = useState(false)
  const [pmap, setPmap] = useState(null)
  const [mapFile, setMapFile] = useState('')
  const [projects, setProjects] = useState([])
  const [projName, setProjName] = useState('')
  const [picked, setPicked] = useState([])      // File[] elegidos para subir
  const [upState, setUpState] = useState(null)  // {done,total,current}
  const [procLog, setProcLog] = useState(null)  // {ok, log}
  const [zipProj, setZipProj] = useState('')    // proyecto de output/ a exportar como ZIP
  const [zipNombre, setZipNombre] = useState('') // nombre pedido para el proyecto importado (opcional)
  const [zipRes, setZipRes] = useState(null)    // {ok, texto, avisos} resultado de exportar/importar ZIP
  const [processing, setProcessing] = useState(false)
  const [code, setCode] = useState(null)      // {name,size,truncated,code}
  const [ubic, setUbic] = useState(null)      // {plan, carpeta, dag, dag_existe}: donde esta en disco
  const [componiendo, setComponiendo] = useState(false)   // panel "Plan de planes"
  const [creando, setCreando] = useState(false)           // panel "Nueva orquestación"
  const [form, setForm] = useState(null)                  // formulario de paso: {id?} (manual)
  const [nodes, setNodes, onNodesChange] = useNodesState([])
  const [edges, setEdges, onEdgesChange] = useEdgesState([])
  // ---- ejecucion REAL ----
  const [permitirRem, setPermitirRem] = useState(false)     // permitir pasos remotos/nube
  const [confirmar, setConfirmar] = useState(null)          // modal {body, alcance, dry_run, checks, bloqueado, error}
  const [run, setRun] = useState(null)                      // {id, plan, alcance, estado, pasos, log, offset, activa, ...}
  const logRef = useRef(null)
  // ---- paneles colapsables (se recuerdan en localStorage) y visor de datos ----
  const [colGrafo, setColGrafo] = usePersist('bnx_orq_col_grafo', false)
  const [colLog, setColLog] = usePersist('bnx_orq_col_log', false)
  const [colPanel, setColPanel] = usePersist('bnx_orq_col_panel', false)
  const [datosModal, setDatosModal] = useState(null)   // {base} modal de datos de entrada (sintéticos / propios)
  const [visor, setVisor] = useState(null)            // {basePath, zona?, nombre?}
  const cerrarVisor = useCallback(() => setVisor(null), [])

  const card = { background: t.card || '#1e2433', border: `1px solid ${t.border || '#334155'}`, borderRadius: 10, padding: 12 }
  const btn = (primary) => ({
    padding: '6px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
    background: primary ? (t.accent || '#1a73e8') : 'transparent',
    color: primary ? '#fff' : (t.text || '#e2e8f0'),
    border: `1px solid ${primary ? (t.accent || '#1a73e8') : (t.border || '#334155')}`,
  })
  const flash = (kind, text) => { setMsg({ kind, text }); setTimeout(() => setMsg(null), 6000) }
  // abre el visor de datos con un base_path (el del plan por defecto); s3:// no se puede leer aqui
  const abrirVisor = (zona, nombre, base) => {
    const bp = String(base ?? plan?.ejecucion?.base_path ?? '').trim()
    if (!bp) { flash('err', 'Indica el Base path (panel Ejecución) para ver datos.'); return }
    if (bp.startsWith('s3://')) { flash('err', 'El visor solo lee rutas locales; s3:// no está soportado.'); return }
    setVisor({ basePath: bp, zona, nombre, k: Date.now() })
  }
  // estado en vivo de cada paso del plan que se esta viendo (si la ejecucion es de este plan)
  const runPasos = run && run.plan === file ? run.pasos : null
  const corriendo = !!run && run.estado === 'corriendo'

  // ---- carga ----
  const loadList = useCallback(async () => {
    try {
      const d = await post('list')
      setFiles(d.plans || []); setMaps(d.maps || [])
      if (d.plans?.length && !file) setFile(d.plans[0])
      setProjects((await post('projects')).projects || [])
    } catch (e) { flash('err', `No se pudo listar: ${e.message}`) }
  }, [file])
  useEffect(() => {
    // al abrir la pagina: si hay una ejecucion en curso en el servidor, retomar su avance
    loadList().then(() => post('activo').then(d => {
      if (d.run) {
        setRun({ id: d.run, plan: d.plan, alcance: 'en curso', estado: 'corriendo', pasos: {}, subpasos: {},
          log: '', offset: 0, activa: true })
        if (d.plan) setFile(d.plan)
      }
    }).catch(() => {}))
  }, [])  // eslint-disable-line

  const loadPlan = useCallback(async (f) => {
    if (!f) return
    try {
      const d = await post('get', { file: f })
      setPlan(d.plan); setDirty(false); setSelId(null); setDry(null)
      if (d.plan._warning) flash('err', d.plan._warning)
    } catch (e) { flash('err', e.message) }
  }, [])
  useEffect(() => { loadPlan(file) }, [file, loadPlan])

  useEffect(() => {
    if (tab !== 'map' || !maps.length) return
    const f = maps.includes(mapFile) ? mapFile : maps[0]
    post('map', { file: f }).then(setPmap).catch(e => flash('err', e.message))
  }, [tab, maps, mapFile])

  // ---- plan -> nodos/aristas ----
  const relayout = useCallback((p) => {
    const pos = layout(p.steps)
    setNodes(p.steps.map(s => ({
      id: s.id, type: 'step', position: pos[s.id] || { x: 0, y: 0 },
      data: { step: s, theme: t, selected: false, run: runPasos?.[s.id] },
    })))
  }, [setNodes, t])   // eslint-disable-line

  useEffect(() => { if (plan) relayout(plan) }, [file, plan?.plan])  // eslint-disable-line

  // ---- encuadre automatico: mostrar SIEMPRE todos los pasos ----
  const [rf, setRf] = useState(null)         // instancia de ReactFlow (onInit)
  const lienzoRef = useRef(null)
  const verTodo = useCallback(() => {
    if (!rf) return
    // doble rAF: esperar a que React pinte los nodos y el layout cambie de tamaño
    requestAnimationFrame(() => requestAnimationFrame(() => rf.fitView({ padding: 0.15, duration: 250 })))
  }, [rf])
  // al cambiar de plan, al (re)acomodar y al abrir/cerrar paneles que cambian el alto
  useEffect(() => { verTodo() }, [verTodo, file, nodes.length, !!code, !!dry, ayuda, tab, colGrafo, colPanel])  // eslint-disable-line
  // al cambiar el tamaño del lienzo (ventana, paneles laterales)
  useEffect(() => {
    const el = lienzoRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    let timer = null
    const ro = new ResizeObserver(() => { clearTimeout(timer); timer = setTimeout(verTodo, 120) })
    ro.observe(el)
    return () => { ro.disconnect(); clearTimeout(timer) }
  }, [verTodo, tab, colGrafo])

  // Mantener datos/aristas sincronizados con el plan sin mover posiciones
  useEffect(() => {
    if (!plan) return
    setNodes(prev => {
      const have = new Set(prev.map(n => n.id))
      if (plan.steps.length !== prev.length || plan.steps.some(s => !have.has(s.id))) return prev
      const byId = Object.fromEntries(plan.steps.map(s => [s.id, s]))
      return prev.map(n => ({ ...n, data: { step: byId[n.id], theme: t, selected: n.id === selId, run: runPasos?.[n.id] } }))
    })
    setEdges(plan.steps.flatMap(s => s.depends_on.map(d => {
      const fl = s.dep_flags?.[d]
      return {
        id: `${d}->${s.id}`, source: d, target: s.id,
        label: fl ? `flag ${fl}` : undefined,
        markerEnd: { type: MarkerType.ArrowClosed },
        style: { stroke: t.muted || '#94a3b8' },
        labelStyle: { fontSize: 10 },
      }
    })).concat((plan.enlaces || []).filter(e => e.habilitado !== false).map(e => ({
      // Enlaces de datos: punteados en violeta. No se borran con Supr (id 'enlace:')
      id: `enlace:${e.id}`, source: e.desde, target: e.hacia, deletable: false,
      label: `📦 ${e.salida.split('/').pop()}`, animated: true,
      style: { stroke: '#a855f7', strokeDasharray: '4 3' }, labelStyle: { fontSize: 10, fill: '#a855f7' },
    }))))
  }, [plan, selId, t, setNodes, setEdges, runPasos])

  // Quitar una dependencia puede dejar enlaces invalidos: tambien se limpian
  const limpiarEnlaces = (p) => {
    const before = (p.enlaces || []).length
    p.enlaces = (p.enlaces || []).filter(e => runsBefore(p.steps, e.desde, e.hacia))
    if (p.enlaces.length !== before) flash('err', `${before - p.enlaces.length} enlace(s) quitados: su destino ya no corre después del origen`)
  }

  const mutate = (fn) => {
    setPlan(prev => {
      const next = JSON.parse(JSON.stringify(prev))
      fn(next)
      return next
    })
    setDirty(true)
  }

  // ---- interacciones ----
  const onConnect = useCallback((c) => {
    if (!plan || !c.source || !c.target) return
    if (plan.steps.find(s => s.id === c.target)?.depends_on.includes(c.source)) return
    if (createsCycle(plan.steps, c.target, c.source)) {
      flash('err', 'Esa dependencia crearia un ciclo: no se agrego.')
      return
    }
    mutate(p => { p.steps.find(s => s.id === c.target).depends_on.push(c.source) })
  }, [plan])  // eslint-disable-line

  const onEdgesDelete = useCallback((del) => {
    del = del.filter(e => !String(e.id).startsWith('enlace:'))  // los enlaces se quitan desde el panel
    if (!del.length) return
    mutate(p => {
      del.forEach(e => {
        const s = p.steps.find(x => x.id === e.target)
        if (s) {
          s.depends_on = s.depends_on.filter(d => d !== e.source)
          if (s.dep_flags) delete s.dep_flags[e.source]
        }
      })
      limpiarEnlaces(p)
    })
  }, [])  // eslint-disable-line

  const invertir = () => mutate(p => {
    const rev = {}
    p.steps.forEach(s => s.depends_on.forEach(d => { (rev[d] ||= []).push(s.id) }))
    p.steps.forEach(s => { s.depends_on = rev[s.id] || []; s.dep_flags = {} })
    p.direccion = p.direccion === 'inversa' ? 'prior' : 'inversa'
    limpiarEnlaces(p)  // los enlaces dependen del orden
  })

  // ---- ejecucion (spark-submit) / enlaces / airflow ----
  const ej = plan?.ejecucion || { modo: 'python', base_path: '', spark_args: [] }
  const setEj = (k, v) => mutate(p => { p.ejecucion = { ...(p.ejecucion || {}), [k]: v } })

  const sugerir = async () => {
    try {
      const d = await post('sugerir', { file, plan })
      const nuevos = d.enlaces.length - (plan.enlaces || []).length
      mutate(p => { p.enlaces = d.enlaces })
      flash('ok', nuevos > 0 ? `${nuevos} enlace(s) sugeridos (falta Guardar)` : 'No hay enlaces nuevos por nombre de dataset.')
    } catch (e) { flash('err', e.message) }
  }

  const addEnlace = (e) => {
    if (!e.desde || !e.hacia || !e.salida || !e.entrada) { flash('err', 'Completa los 4 campos del enlace.'); return }
    if (!runsBefore(plan.steps, e.desde, e.hacia)) { flash('err', 'El paso destino debe correr después del origen.'); return }
    mutate(p => {
      const n = Math.max(0, ...(p.enlaces || []).map(x => Number(String(x.id).replace(/\D/g, '')) || 0)) + 1
      p.enlaces = [...(p.enlaces || []), { id: `e${n}`, ...e, origen: 'manual', habilitado: true }]
    })
  }

  const verAirflow = async () => {
    try {
      if (dirty) { await post('save', { file, plan }); setDirty(false) }
      const d = await post('airflow', { file })
      setCode({ name: d.name, size: d.code.length, truncated: false, code: d.code, descargable: true })
    } catch (e) { flash('err', `No se pudo generar el DAG: ${e.message}`) }
  }

  // ---- ubicacion en disco del plan y su DAG ----
  useEffect(() => {
    let vivo = true
    setUbic(null)
    if (!file) return undefined
    post('ubicacion', { file }).then(d => { if (vivo) setUbic(d) }).catch(() => {})
    return () => { vivo = false }
  }, [file, code?.name])

  const abrirCarpeta = async () => {
    try { await post('abrir_carpeta', { file }); flash('ok', 'Carpeta abierta en el explorador.') }
    catch (e) { flash('err', `No se pudo abrir la carpeta (copia la ruta): ${e.message}`) }
  }

  const descargarTexto = (name, text) => {
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/x-python' }))
    a.download = name; a.click(); URL.revokeObjectURL(a.href)
  }

  const guardar = async () => {
    setBusy(true)
    try {
      await post('save', { file, plan })
      setDirty(false); flash('ok', 'Guardado.')
      await loadPlan(file)   // el servidor normaliza las acciones (y marca editado/restaurado)
    } catch (e) { flash('err', `No se guardo: ${e.message}`) }
    setBusy(false)
  }

  const dryRun = async () => {
    setBusy(true)
    try {
      if (dirty) await post('save', { file, plan })   // el dry-run usa el archivo guardado
      setDirty(false)
      setDry(await post('run', { file }))
    } catch (e) { flash('err', e.message) }
    setBusy(false)
  }

  // ---- ejecucion REAL (subproceso en el servidor; log y estado por polling) ----
  const cuerpoEjecucion = (alcance) => ({
    plan_json: file, modo: ej.modo || 'python', base_path: (ej.base_path || '').trim(),
    spark_args: ej.spark_args || [], permitir_remotos: permitirRem, real: true,
    ...(alcance.paso ? { paso: alcance.paso } : {}), ...(alcance.desde_paso ? { desde_paso: alcance.desde_paso } : {}),
  })
  const prepararEjecucion = async (alcance = {}) => {
    if (corriendo) { flash('err', 'Ya hay una ejecución en curso: espera o cancélala.'); return }
    if (!(ej.base_path || '').trim()) {
      setSelId(null)
      flash('err', 'Indica el Base path (panel Ejecución, sin paso seleccionado): carpeta local absoluta o s3://…')
      return
    }
    setBusy(true)
    try {
      if (dirty) { await post('save', { file, plan }); setDirty(false) }
      const body = cuerpoEjecucion(alcance)
      const d = await post('preflight', body)
      const etiqueta = alcance.paso ? `solo el paso ${nameOf(alcance.paso)} (${alcance.paso})`
        : alcance.desde_paso ? `desde el paso ${nameOf(alcance.desde_paso)} (${alcance.desde_paso}) y lo que depende de él`
        : plan.tipo === 'plan_de_planes' ? 'el plan de planes completo' : 'el plan completo'
      setConfirmar({ body: { ...body, base_path: d.params.base_path }, etiqueta, dry_run: d.dry_run, dry_ok: d.dry_ok,
        checks: d.checks, bloqueado: d.bloqueado, error: null, enviando: false })
    } catch (e) { flash('err', `No se pudo preparar la ejecución: ${e.message}`) }
    setBusy(false)
  }
  // Desde el modal de confirmacion: genera SOLO las entradas que faltan (no sobrescribe)
  // en el mismo base path y vuelve a correr el chequeo previo para refrescar los avisos.
  const generarEntradasFaltantes = async () => {
    const c = confirmar
    if (!c || c.enviando) return
    setConfirmar({ ...c, enviando: true, error: null })
    try {
      await post('datos', { file, filas: 20, base_path: c.body.base_path })
      const d = await post('preflight', c.body)
      setConfirmar({ ...c, enviando: false, error: null, dry_run: d.dry_run, dry_ok: d.dry_ok,
        checks: d.checks, bloqueado: d.bloqueado })
      flash('ok', 'Datos de entrada generados en ' + c.body.base_path + '/raw')
    } catch (e) {
      setConfirmar({ ...c, enviando: false, error: `No se pudieron generar los datos: ${e.message}` })
    }
  }
  const lanzarEjecucion = async () => {
    const c = confirmar
    if (!c || c.enviando) return
    setConfirmar({ ...c, enviando: true, error: null })
    try {
      const d = await post('ejecutar', { ...c.body, confirmado: true })
      setConfirmar(null)
      setColLog(false)
      setRun({ id: d.run, plan: file, alcance: c.etiqueta, estado: 'corriendo', pasos: {}, subpasos: {},
        log: '', offset: 0, activa: true, base_path: c.body.base_path })
    } catch (e) {
      if (e.data?.run) {      // 409: ya corre -> mostrar su avance
        setConfirmar(null)
        flash('err', `${e.message}: mostrando su avance`)
        setColLog(false)
        setRun({ id: e.data.run, plan: file, alcance: 'en curso', estado: 'corriendo', pasos: {}, subpasos: {},
          log: '', offset: 0, activa: true })
      } else {
        setConfirmar({ ...c, enviando: false, error: e.message, checks: e.data?.checks || c.checks,
          bloqueado: (e.data?.checks || c.checks).some(x => x.nivel === 'error') })
      }
    }
  }
  const cancelarEjecucion = async () => {
    if (!run || !window.confirm('¿Cancelar la ejecución? Se detiene el proceso y los jobs que haya lanzado.')) return
    try { await post('cancelar', { run: run.id }) } catch (e) { flash('err', `No se pudo cancelar: ${e.message}`) }
  }
  // polling del estado + log incremental mientras la ejecucion esta activa
  useEffect(() => {
    if (!run?.id || !run.activa) return undefined
    let stop = false, off = run.offset || 0, ocupado = false
    const tick = async () => {
      if (ocupado) return
      ocupado = true
      try {
        const d = await post('estado', { run: run.id, offset: off })
        if (stop) return
        off = d.offset
        setRun(prev => (prev && prev.id === d.run ? {
          ...prev, estado: d.estado, pasos: d.pasos, subpasos: d.subpasos, rc: d.rc, segundos: d.segundos,
          log: (prev.log + d.log).slice(-200000), offset: d.offset, base_path: d.base_path || prev.base_path,
          salidas: d.salidas, salidas_dir: d.salidas_dir,
          activa: !(d.estado !== 'corriendo' && d.salidas),
        } : prev))
      } catch (e) {
        if (!stop) {
          setRun(prev => (prev ? { ...prev, activa: false, errorPoll: e.message } : prev))
          flash('err', `Se perdió el seguimiento: ${e.message}`)
        }
      } finally { ocupado = false }
    }
    const iv = setInterval(tick, 1000)
    tick()
    return () => { stop = true; clearInterval(iv) }
  }, [run?.id, run?.activa])  // eslint-disable-line
  useEffect(() => { if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight }, [run?.log])
  useEffect(() => {
    if (!confirmar) return undefined
    const k = (e) => { if (e.key === 'Escape' && !confirmar.enviando) setConfirmar(null) }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [confirmar])

  const descargar = () => {
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([JSON.stringify(plan, null, 2)], { type: 'application/json' }))
    a.download = file.split('/').pop(); a.click()
    URL.revokeObjectURL(a.href)
  }

  // ---- importar / procesar ----
  const pickFiles = (list) => {
    const arr = Array.from(list || [])
    const bad = arr.filter(f => !EXT_OK.includes(extOf(f.name)))
    if (bad.length) flash('err', `Ignorados (extensión no soportada): ${bad.map(f => f.name).join(', ')}`)
    setPicked(prev => {
      const names = new Set(prev.map(f => f.name))
      return [...prev, ...arr.filter(f => EXT_OK.includes(extOf(f.name)) && !names.has(f.name))]
    })
  }

  const subir = async () => {
    const name = projName.trim()
    if (!/^[A-Za-z0-9][\w.\-]{0,63}$/.test(name)) { flash('err', 'Nombre de proyecto inválido (letras, números, . _ -).'); return }
    if (!picked.length) { flash('err', 'Elige archivos primero.'); return }
    setBusy(true)
    try {
      for (let i = 0; i < picked.length; i++) {
        setUpState({ done: i, total: picked.length, current: picked[i].name })
        await post('upload', { project: name, name: picked[i].name, data: await toB64(picked[i]) })
      }
      setPicked([]); flash('ok', `${picked.length} archivo(s) subidos a "${name}".`)
      await loadList()
    } catch (e) { flash('err', `Falló la subida: ${e.message}`) }
    setUpState(null); setBusy(false)
  }

  const proyectosOut = useMemo(
    () => [...new Set(files.map(f => (f.match(/^output\/([^/]+)\//) || [])[1]).filter(Boolean))].sort(), [files])
  const exportarZip = async () => {
    const proy = zipProj || proyectosOut[0] || ''
    if (!proy) { flash('err', 'Elige un proyecto.'); return }
    setBusy(true); setZipRes(null)
    try {
      const d = await post('proyecto_exportar', { project: proy })
      const a = document.createElement('a')
      a.href = `${ORQUESTADOR_URL.replace('/api/orquestador', '')}${d.download_url}`
      a.download = d.filename; a.click()
      setZipRes({ ok: true, texto: `ZIP de "${proy}" generado: ${d.archivos} archivo(s), ${(d.size / 1048576).toFixed(1)} MB.`, avisos: [] })
    } catch (e) { setZipRes({ ok: false, texto: `No se pudo exportar: ${esServerViejo(e.message) ? SERVER_VIEJO : e.message}`, avisos: [] }) }
    setBusy(false)
  }
  const importarZip = async (f) => {
    if (!f) return
    if (!/\.zip$/i.test(f.name)) { flash('err', 'Elige un archivo .zip.'); return }
    setBusy(true); setZipRes(null)
    try {
      const q = new URLSearchParams({ name: f.name })
      if (zipNombre.trim()) q.set('project', zipNombre.trim())
      const r = await fetch(`${ORQUESTADOR_URL}/proyecto_importar?${q}`, {
        method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: f })
      const txt = await r.text()
      let d = {}
      try { d = txt ? JSON.parse(txt) : {} } catch { d = { error: txt.slice(0, 300) } }
      if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`)
      setZipRes({ ok: true, texto: `Importado como proyecto NUEVO "${d.proyecto}": ${d.archivos} archivo(s), ${d.planes.length} orquestación(es), ${d.reescritas} ruta(s) reescritas a este equipo.`, avisos: d.avisos || [] })
      const list = await post('list')
      setFiles(list.plans || []); setMaps(list.maps || [])
      if (d.planes?.length) setFile(d.planes[0])
    } catch (e) { setZipRes({ ok: false, texto: `No se pudo importar: ${esServerViejo(e.message) ? SERVER_VIEJO : e.message}`, avisos: [] }) }
    setBusy(false)
  }
  const procesar = async (name) => {
    setProcessing(true); setProcLog(null)
    try {
      const d = await post('process', { project: name })
      setProcLog({ ok: true, log: d.log })
      const list = await post('list')
      setFiles(list.plans || []); setMaps(list.maps || [])
      setProjects((await post('projects')).projects || [])
      setMapFile(d.map)
      if (d.plans?.length) {
        setFile(d.plans[0]); setTab('orq')
        flash('ok', `Listo: ${d.plans.length} orquestación(es) generadas.`)
      } else {
        flash('ok', 'Procesado. El proyecto no tiene planes (.plan); revisa el mapa.')
        setTab('map')
      }
    } catch (e) {
      setProcLog({ ok: false, log: e.data?.log || e.message })
      flash('err', `Falló el proceso: ${e.message}`)
    }
    setProcessing(false)
  }

  const nombreOk = /^[A-Za-z0-9][\w.\-]{0,63}$/.test(projName.trim())

  const convertirAhora = async (mp) => {
    setProcessing(true)
    try {
      const d = await post('convertir', { project: proyectoDe(file), mp })
      await loadPlan(file)
      flash('ok', `Convertido: ${mp}. Orquestación actualizada (${(d.plans || []).length} archivo/s).`)
    } catch (e) { flash('err', `No se pudo convertir ${mp}: ${e.data?.error || e.message}`) }
    setProcessing(false)
  }

  const verCodigo = async (target) => {
    try { setCode(await post('code', { file: target })) }
    catch (e) { flash('err', `No se pudo leer el código: ${e.message}`) }
  }

  // ---- pasos de una orquestacion manual ----
  const proyectoDe = (f) => (plan?.proyecto || f.split(/[\\/]/).slice(-2, -1)[0] || '')
  const esManual = plan?.origen === 'manual'
  const editable = !!plan && plan.tipo !== 'plan_de_planes'      // pasos editables (manual o de un .plan)
  const hayCiclo = (steps) => {
    const by = Object.fromEntries(steps.map(x => [x.id, x]))
    const estado = {}
    const visita = (id) => {
      if (estado[id] === 1) return true
      if (estado[id] === 2) return false
      estado[id] = 1
      for (const d of by[id]?.depends_on || []) if (by[d] && visita(d)) return true
      estado[id] = 2
      return false
    }
    return steps.some(x => visita(x.id))
  }
  // Acción comparable (solo los campos del formulario) para saber si el usuario la cambió
  const accionComparable = (a) => {
    const def = TIPOS_UI[a?.type]
    if (!def) return JSON.stringify({ type: a?.type, target: a?.target })
    const o = { type: a.type }
    def.fields.forEach(f => { if (a[f.k] !== undefined && a[f.k] !== '' && !(Array.isArray(a[f.k]) && !a[f.k].length)) o[f.k] = a[f.k] })
    return JSON.stringify(o, Object.keys(o).sort())
  }
  const aplicarPaso = (datos, id, pos) => {
    const next = JSON.parse(JSON.stringify(plan))
    let nid = id
    if (id) {
      const st = next.steps.find(x => x.id === id)
      const cambio = !esManual && accionComparable(datos.action) !== accionComparable(st.action)
      Object.assign(st, { depends_on: datos.depends_on })
      if (esManual || st.agregado || st.editado) st.name = datos.name
      if (esManual) st.action = datos.action
      else if (cambio) {
        st.action = { ...datos.action, status: datos.action.type === 'graph' ? 'ok' : 'editado' }
        st.editado = true            // el servidor guarda accion_original la primera vez
      }
      st.dep_flags = Object.fromEntries(Object.entries(st.dep_flags || {}).filter(([k]) => datos.depends_on.includes(k)))
      limpiarEnlaces(next)
    } else {
      const n = Math.max(0, ...next.steps.map(x => Number(String(x.id).replace(/\D/g, '')) || 0)) + 1
      nid = `t${n}`
      next.steps.push({ id: nid, name: datos.name, action: datos.action, depends_on: datos.depends_on,
        dep_flags: {}, solo_en_fallo: false, enabled: true, continue_on_error: false, ...(esManual ? {} : { agregado: true }) })
      if (pos?.ref) {
        if (pos.modo === 'despues') {        // los que corrían tras REF ahora corren tras el nuevo
          next.steps.forEach(x => {
            if (x.id !== nid && x.depends_on.includes(pos.ref)) {
              x.depends_on = [...new Set(x.depends_on.map(d => (d === pos.ref ? nid : d)))]
              if (x.dep_flags && pos.ref in x.dep_flags) { x.dep_flags[nid] = x.dep_flags[pos.ref]; delete x.dep_flags[pos.ref] }
            }
          })
        } else {                              // 'antes': REF pasa a depender del nuevo
          const ref = next.steps.find(x => x.id === pos.ref)
          ref.depends_on = [...new Set([...ref.depends_on.filter(d => !datos.depends_on.includes(d)), nid])]
        }
      }
      if (!esManual) next.estructura = true
    }
    if (hayCiclo(next.steps)) { onErrorForm('Esa combinación de dependencias crea un ciclo.'); return }
    setForm(null); setPlan(next); setDirty(true); setSelId(nid); relayout(next)
  }
  const onErrorForm = (m) => flash('err', m)
  const restaurarAccion = (id) => {
    if (!window.confirm('¿Restaurar la acción original de Ab Initio de este paso? (guarda para aplicar)')) return
    const next = JSON.parse(JSON.stringify(plan))
    const st = next.steps.find(x => x.id === id)
    if (st.accion_original) { st.action = st.accion_original; delete st.accion_original }
    st.editado = false
    setPlan(next); setDirty(true)
  }
  const borrarPaso = (id) => {
    if (!window.confirm('¿Borrar este paso y sus dependencias/enlaces?')) return
    const next = JSON.parse(JSON.stringify(plan))
    next.steps = next.steps.filter(x => x.id !== id)
    next.steps.forEach(x => {
      x.depends_on = x.depends_on.filter(d => d !== id)
      if (x.dep_flags) delete x.dep_flags[id]
    })
    next.enlaces = (next.enlaces || []).filter(e => e.desde !== id && e.hacia !== id)
    if (!esManual) next.estructura = true
    setPlan(next); setDirty(true); setSelId(null); setForm(null); relayout(next)
  }
  useEffect(() => { setForm(null) }, [file])

  const sel = useMemo(() => plan?.steps.find(s => s.id === selId), [plan, selId])
  const nameOf = (id) => plan?.steps.find(s => s.id === id)?.name || id

  // ---- mapa pset <-> grafo ----
  const mapRows = useMemo(() => {
    if (!pmap) return []
    return Object.values(pmap.nodes).filter(n => n.kind === 'pset' && n.present).map(n => {
      const proto = (n.prototype || '').split('/').pop().replace(/^\d+_/, '')
      const tgt = pmap.nodes[proto]
      return { pset: n.name, proto: proto || '(sin prototype)', ok: !!(tgt && tgt.present), kind: tgt?.kind, np: Object.keys(n.params || {}).length }
    })
  }, [pmap])

  return (
    <div style={{ flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden', background: t.bg, color: t.text }}>
      <div style={{ padding: '10px 16px', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', flexShrink: 0, borderBottom: `1px solid ${t.border}` }}>
        <strong style={{ fontSize: 14 }}>🧭 Orquestador</strong>
        <button style={btn(tab === 'orq')} onClick={() => setTab('orq')}>Orquestación</button>
        <button style={btn(tab === 'map')} onClick={() => setTab('map')}>Mapa pset ↔ grafo</button>
        <button style={btn(tab === 'imp')} onClick={() => setTab('imp')}>⬆ Importar pset / plan</button>
        <button style={btn(tab === 'zip')} onClick={() => setTab('zip')}>📦 Proyecto ZIP</button>
        <button style={btn(tab === 'monitor')} onClick={() => setTab('monitor')}>📈 Monitor</button>
        <button style={{ ...btn(ayuda), marginLeft: 'auto' }} onClick={() => toggleAyuda()}
          aria-expanded={ayuda} aria-controls="orq-ayuda">❓ Cómo se usa</button>
        {msg && <span style={{ marginLeft: 12, fontSize: 12, color: msg.kind === 'ok' ? '#22c55e' : '#f87171' }}>{msg.text}</span>}
      </div>
      {ayuda && <GuiaUso t={t} btn={btn} irA={(x) => setTab(x)} cerrar={() => toggleAyuda(false)} />}

      {tab === 'orq' && (
        <div style={{ flex: 1, display: 'flex', overflow: 'hidden' }}>
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0, overflowY: 'auto' }}>
            <div style={{ padding: 10, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <select value={file} onChange={e => {
                if (dirty && !window.confirm('Hay cambios sin guardar. ¿Descartarlos?')) return
                setFile(e.target.value)
              }} style={{ ...btn(false), maxWidth: 360 }}>
                {files.length === 0 && <option value="">(sin orquestaciones)</option>}
                {files.map(f => <option key={f} value={f}>{f.replace(/^output\//, '')}</option>)}
              </select>
              <button style={btn(false)} onClick={loadList}>↻ Recargar lista</button>
              <button style={btn(true)} onClick={guardar} disabled={!dirty || busy}>💾 Guardar{dirty ? ' *' : ''}</button>
              <button style={btn(false)} onClick={() => { if (plan) { relayout(plan); verTodo() } }}>⇄ Reacomodar</button>
              <button style={btn(false)} onClick={verTodo} disabled={!plan} title="Encuadrar el diagrama para ver todos los pasos">⛶ Ver todo</button>
              <button style={btn(false)} onClick={invertir} disabled={!plan}>⇅ Invertir flechas</button>
              <button style={btn(false)} onClick={() => { if (!dirty || window.confirm('¿Descartar cambios?')) loadPlan(file) }} disabled={!dirty}>↺ Descartar</button>
              <button style={btn(false)} onClick={dryRun} disabled={!plan || busy}>▶ Dry-run</button>
              <button style={{ ...btn(true), background: '#16a34a', borderColor: '#16a34a' }} onClick={() => prepararEjecucion({})}
                disabled={!plan || busy || corriendo}
                title="Ejecuta DE VERDAD el plan completo (en segundo plano). Pide confirmación mostrando el dry-run.">
                ▶▶ Ejecutar {plan?.tipo === 'plan_de_planes' ? 'plan de planes' : 'plan'} (real)</button>
              <label style={{ fontSize: 11, display: 'flex', gap: 4, alignItems: 'center' }}
                title="Sin marcar, los pasos ssh/http/Glue/EMR/Lambda/S3 se omiten en la ejecución real">
                <input type="checkbox" checked={permitirRem} onChange={e => setPermitirRem(e.target.checked)} />
                permitir pasos remotos/nube</label>
              <button style={btn(false)} onClick={verAirflow} disabled={!plan || busy}>🌀 DAG Airflow</button>
              <button style={btn(false)} onClick={async () => {
                try { if (dirty) { await post('save', { file, plan }); setDirty(false) } } catch (e) { flash('err', e.message); return }
                const bp = (ej.base_path || '').trim()
                setDatosModal({ base: bp && !bp.startsWith('s3://') ? bp : '' })
              }} disabled={!plan || busy}
                title="Entradas externas del plan: genera datos sintéticos o usa los tuyos (CSV/Parquet/JSON/Excel, ruta local o pegado)">🧪 Datos de entrada</button>
              <button style={btn(false)} onClick={descargar} disabled={!plan}>📥 JSON</button>
              <button style={btn(creando)} onClick={() => setCreando(v => !v)}
                title="Crea una orquestación vacía sin .plan y arma los pasos a mano">✨ Nueva orquestación</button>
              <button style={btn(componiendo)} onClick={() => setComponiendo(v => !v)} disabled={!file}
                title="Une 2 o más planes de este proyecto en un plan de planes">🧩 Plan de planes</button>
            </div>
            {ubic && (
              <div style={{ margin: '0 12px 6px', fontSize: 11, color: t.muted, display: 'flex', flexDirection: 'column', gap: 3 }}>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span>📁 Plan guardado en:</span>
                  <code style={{ wordBreak: 'break-all', userSelect: 'all' }}>{ubic.plan}</code>
                  <button style={btn(false)} onClick={() => navigator.clipboard?.writeText(ubic.plan)}>Copiar</button>
                  <button style={btn(false)} onClick={abrirCarpeta}
                    title={`Abre ${ubic.carpeta} en el explorador de archivos (solo desde este equipo)`}>📂 Abrir carpeta</button>
                </div>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span>🌀 DAG Airflow {ubic.dag_existe ? 'guardado en:' : '(aún no generado en disco; con "DAG Airflow" lo ves y lo descargas) se guardaría en:'}</span>
                  <code style={{ wordBreak: 'break-all', userSelect: 'all' }}>{ubic.dag}</code>
                  <button style={btn(false)} onClick={() => navigator.clipboard?.writeText(ubic.dag)}>Copiar</button>
                </div>
                <div>Carpeta: <code style={{ wordBreak: 'break-all' }}>{ubic.carpeta}</code></div>
              </div>
            )}
            {creando && (
              <NuevaPanel t={t} btn={btn} card={card}
                proyectos={[...new Set([...projects.map(p => p.name), ...files.map(f => f.split('/')[1]).filter(Boolean)])]}
                proyectoInicial={file ? proyectoDe(file) : ''}
                onCreada={async (nuevo) => {
                  setCreando(false)
                  const d = await post('list'); setFiles(d.plans || []); setMaps(d.maps || [])
                  setFile(nuevo); flash('ok', 'Orquestación creada. Agrega pasos en el panel derecho.')
                }}
                onError={(m) => flash('err', m)} />
            )}
            {componiendo && (
              <ComponerPanel t={t} btn={btn} card={card} actual={file}
                planes={files.filter(f => f.split('/').slice(0, -1).join('/') === file.split('/').slice(0, -1).join('/')
                  && !/orquestacion_PLANES_/.test(f))}
                onCreado={async (nuevo) => {
                  setComponiendo(false)
                  const d = await post('list'); setFiles(d.plans || []); setMaps(d.maps || [])
                  setFile(nuevo); flash('ok', 'Plan de planes creado.')
                }}
                onError={(m) => flash('err', m)} />
            )}
            {plan?.origen === 'manual' && (
              <div style={{ margin: '0 12px 6px', fontSize: 12, color: '#38bdf8' }}>
                ✨ <b>Orquestación manual</b> (sin .plan): agrega, edita y borra pasos en el panel derecho.
                {Object.values(UBIC).map(ub => <span key={ub.label} style={{ marginLeft: 10, color: ub.color }}>{ub.icon} {ub.label}</span>)}
              </div>
            )}
            {plan?.tipo === 'plan_de_planes' && (
              <div style={{ margin: '0 12px 6px', fontSize: 12, color: '#a78bfa' }}>
                🧩 <b>Plan de planes</b>: cada cuadro es una orquestación completa. Acomoda el orden igual que en un plan;
                “Abrir este plan” entra a cada una. El <i>base path</i> de aquí, si lo pones, se comparte con todos.
              </div>
            )}
            {plan?.pset && (
              <details style={{ margin: '0 12px 6px', fontSize: 12 }}>
                <summary style={{ cursor: 'pointer', color: '#38bdf8' }}>
                  Variante del pset <b>{plan.pset}</b> · {Object.keys(plan.ejecucion?.env || {}).length} parámetro(s) aplicados
                  {Object.keys(plan.params_pendientes || {}).length > 0 &&
                    <span style={{ color: '#f59e0b' }}> · {Object.keys(plan.params_pendientes).length} sin resolver</span>}
                </summary>
                <div style={{ color: t.muted, marginTop: 4 }}>
                  Se pasan como variables de entorno a cada job (ganan sobre el valor por defecto del grafo).
                  {Object.entries(plan.ejecucion?.env || {}).map(([k, v]) => <div key={k}><code>{k}={v}</code></div>)}
                  {Object.entries(plan.params_pendientes || {}).map(([k, v]) =>
                    <div key={k} style={{ color: '#f59e0b' }}><code>{k}</code>: {v}</div>)}
                </div>
              </details>
            )}
            <div style={{ fontSize: 11, color: t.muted, padding: '0 12px 6px' }}>
              Arrastra del punto derecho de un paso al izquierdo de otro para añadir una dependencia (el primero corre antes).
              Selecciona una flecha y pulsa Supr para quitarla. “▶▶ Ejecutar plan (real)” ejecuta de verdad (pide confirmación).
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '0 12px 4px', fontSize: 12 }}>
              <ToggleBtn abierto={!colGrafo} onClick={() => setColGrafo(v => !v)} label="el grafo" btn={btn} controls="orq-grafo" />
              <strong>Grafo</strong>
              {plan && <span style={{ color: t.muted }}>{plan.steps.length} paso{plan.steps.length === 1 ? '' : 's'}
                {colGrafo && runPasos ? ` · ${Object.entries(Object.values(runPasos).reduce((a, v) => ({ ...a, [v]: (a[v] || 0) + 1 }), {}))
                  .map(([k, n]) => `${n} ${RUN_LABEL[k] || k}`).join(' · ')}` : ''}</span>}
            </div>
            {!colGrafo && <div id="orq-grafo" ref={lienzoRef} style={{ flex: 1, minHeight: 360 }}>
              <ReactFlow
                nodes={nodes} edges={edges} nodeTypes={nodeTypes}
                onNodesChange={onNodesChange} onEdgesChange={onEdgesChange}
                onConnect={onConnect} onEdgesDelete={onEdgesDelete}
                onNodeClick={(_, n) => setSelId(n.id)} onPaneClick={() => setSelId(null)}
                onInit={setRf}
                deleteKeyCode={['Delete', 'Backspace']} fitView fitViewOptions={{ padding: 0.15 }} minZoom={0.1}
              >
                <Background /><Controls />
                {/* Minimapa con colores del tema (por defecto es blanco y tapa el diagrama en modo oscuro) */}
                <MiniMap pannable zoomable
                  style={{ background: t.card || '#152a52', border: `1px solid ${t.border || '#1e3a6e'}`, width: 160, height: 100 }}
                  maskColor={(t.bg || '#0a1628') + 'aa'}
                  nodeColor={n => (plan?.origen === 'manual' && n.data?.step
                    ? UBIC[ubicDe(n.data.step.action)].color
                    : STATUS_COLOR[n.data?.step?.action?.status] || '#64748b')}
                  nodeStrokeWidth={2} />
              </ReactFlow>
            </div>}
            {code && (
              <div style={{ ...card, margin: 10 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, marginBottom: 6, fontSize: 12 }}>
                  <strong>{code.name} <span style={{ color: t.muted }}>({(code.size / 1024).toFixed(0)} KB)</span></strong>
                  <span style={{ display: 'flex', gap: 6 }}>
                    <button style={btn(false)} onClick={() => navigator.clipboard?.writeText(code.code)}>Copiar</button>
                    {code.descargable && <button style={btn(false)} onClick={() => descargarTexto(code.name, code.code)}>📥 Descargar</button>}
                    <button style={btn(false)} onClick={() => setCode(null)}>✕</button>
                  </span>
                </div>
                {code.truncated && <div style={{ color: '#f59e0b', fontSize: 11, marginBottom: 4 }}>
                  Vista parcial (primeros 400 KB). El archivo completo está en la ruta indicada arriba.</div>}
                <pre style={{ margin: 0, maxHeight: 220, overflow: 'auto', fontSize: 11, background: t.codeBg || '#0b1220', padding: 8, borderRadius: 6 }}>{code.code}</pre>
              </div>
            )}
            {dry && (
              <div style={{ ...card, margin: 10, position: 'relative' }}>
                <button style={{ ...btn(false), position: 'absolute', top: 6, right: 6, padding: '0 6px' }}
                  onClick={() => setDry(null)} aria-label="Cerrar resultado">✕</button>
                <pre style={{ margin: 0, maxHeight: 160, overflow: 'auto', fontSize: 11, whiteSpace: 'pre-wrap', paddingRight: 28 }}>
                  {dry.output}{'\n'}{dry.ok ? '✔ sin problemas' : '✖ hay archivos faltantes o fallos (ver arriba)'}
                </pre>
              </div>
            )}
            {run && (() => {
              const actuales = Object.entries(run.pasos || {}).filter(([, v]) => v === 'corriendo').map(([id]) => (run.plan === file ? nameOf(id) : id))
              const cuerpoVisible = !colLog
              return (
              <div style={{ ...card, margin: 10, ...(colGrafo && cuerpoVisible ? { flex: 1, minHeight: 200, display: 'flex', flexDirection: 'column' } : {}) }}
                role="region" aria-label="Ejecución real">
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: cuerpoVisible ? 6 : 0, fontSize: 12 }}>
                  <ToggleBtn abierto={cuerpoVisible} onClick={() => setColLog(v => !v)} label="la ejecución real" btn={btn} controls="orq-log" />
                  <strong>Ejecución real</strong>
                  <span role="status" style={{ color: RUN_COLOR[run.estado] || t.muted, fontWeight: 700 }}>
                    {run.estado === 'corriendo' ? '⏳ corriendo…' : `● ${RUN_LABEL[run.estado] || run.estado}${run.rc != null ? ` (código ${run.rc})` : ''}`}</span>
                  {run.estado === 'corriendo' && actuales.length > 0 &&
                    <span style={{ color: t.text }}>paso: <b>{actuales.join(', ')}</b></span>}
                  <span style={{ color: t.muted }}>{run.alcance}{run.segundos != null ? ` · ${run.segundos}s` : ''}
                    {run.plan !== file ? ` · plan ${run.plan?.split('/').pop()}` : ''}</span>
                  <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
                    {run.estado === 'corriendo' && <button style={{ ...btn(false), borderColor: '#ef4444', color: '#ef4444' }}
                      onClick={cancelarEjecucion}>⏹ Cancelar</button>}
                    {run.estado !== 'corriendo' && <button style={btn(false)} onClick={() => setRun(null)} aria-label="Cerrar la consola">✕</button>}
                  </span>
                </div>
                {cuerpoVisible && <div id="orq-log" style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
                {Object.keys(run.subpasos || {}).length > 0 && (
                  <div style={{ fontSize: 11, color: t.muted, marginBottom: 4, wordBreak: 'break-word' }}>
                    Sub-pasos: {Object.entries(run.subpasos).map(([k, v]) => (
                      <span key={k} style={{ marginRight: 8, color: RUN_COLOR[v] }}>{k}:{RUN_LABEL[v] || v}</span>))}
                  </div>)}
                <pre ref={logRef} style={{ margin: 0, maxHeight: colGrafo ? 'none' : 260, flex: colGrafo ? 1 : undefined, minHeight: 60, overflow: 'auto',
                  fontSize: 11, whiteSpace: 'pre-wrap', background: t.codeBg || '#0b1220', padding: 8, borderRadius: 6 }}>{run.log || '(esperando salida…)'}</pre>
                {run.errorPoll && <div style={{ color: '#f87171', fontSize: 12, marginTop: 4 }}>{run.errorPoll}</div>}
                {run.estado !== 'corriendo' && run.salidas_dir && (
                  <div style={{ fontSize: 12, marginTop: 6 }}>
                    <b>Salidas</b> en <code style={{ wordBreak: 'break-all' }}>{run.salidas_dir}</code>{' '}
                    <button style={{ ...btn(false), padding: '0 6px' }} onClick={() => navigator.clipboard?.writeText(run.salidas_dir)}>Copiar ruta</button>
                    {(run.salidas || []).length === 0
                      ? <div style={{ color: t.muted }}>(sin archivos en output/)</div>
                      : <ul style={{ margin: '4px 0 0', paddingLeft: 18, maxHeight: 120, overflow: 'auto' }}>
                          {run.salidas.map(x => <li key={x.ruta}><code>{x.ruta}</code> <span style={{ color: t.muted }}>{x.bytes} B</span></li>)}
                        </ul>}
                    {run.base_path && !String(run.base_path).startsWith('s3://') &&
                      <DatasetsRapidos t={t} btn={btn} base={run.base_path} refresco={run.id}
                        onAbrir={(z, n) => abrirVisor(z, n, run.base_path)} />}
                  </div>)}
                </div>}
              </div>)
            })()}
          </div>

          <div id="orq-panel" style={{ width: colPanel ? 40 : 290, flexShrink: 0, borderLeft: `1px solid ${t.border}`,
            padding: colPanel ? '12px 6px' : 12, overflowY: colPanel ? 'hidden' : 'auto' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: colPanel ? 0 : 6 }}>
              <ToggleBtn abierto={!colPanel} onClick={() => setColPanel(v => !v)} label="el panel de detalles" btn={btn} controls="orq-panel-cuerpo" />
              {!colPanel && <strong style={{ fontSize: 12 }}>{sel ? 'Paso' : 'Ejecución'}</strong>}
            </div>
            {colPanel && <div style={{ writingMode: 'vertical-rl', fontSize: 11, color: t.muted, marginTop: 8 }}>
              {sel ? `Paso: ${sel.name}` : 'Detalles / Ejecución'}</div>}
            {!colPanel && <div id="orq-panel-cuerpo">
            {form && plan && (
              <PasoForm key={form.id || 'nuevo'} t={t} btn={btn} plan={plan}
                inicial={form.id ? plan.steps.find(x => x.id === form.id) : null}
                proyecto={proyectoDe(file)} depsIniciales={form.deps} titulo={form.titulo}
                onGuardar={(datos) => aplicarPaso(datos, form.id, form.pos)} onCancelar={() => setForm(null)}
                onError={(m) => flash('err', m)} />)}
            {!form && !sel && <div style={{ fontSize: 12, color: t.muted }}>
              Selecciona un paso para ver y editar sus datos.
              {editable && <div style={{ marginTop: 8 }}>
                <button style={btn(true)} onClick={() => setForm({})}>+ Agregar paso</button></div>}
              <div style={{ marginTop: 12 }}>
                {Object.entries(STATUS_COLOR).map(([k, c]) =>
                  <div key={k} style={{ fontSize: 11 }}><span style={{ color: c }}>●</span> {k}</div>)}
                <div style={{ fontSize: 11 }}>┄ borde punteado: solo en fallo</div>
                {Object.values(UBIC).map(ub => <div key={ub.label} style={{ fontSize: 11 }}>
                  <span style={{ color: ub.color }}>▌</span> {ub.icon} {ub.label}</div>)}
              </div>
              {plan && <EjecucionPanel t={t} btn={btn} ej={ej} setEj={setEj} plan={plan}
                nameOf={nameOf} sugerir={sugerir} addEnlace={addEnlace} verDatos={() => abrirVisor()}
                toggleEnlace={(id) => mutate(p => { const e = p.enlaces.find(x => x.id === id); e.habilitado = !e.habilitado })}
                delEnlace={(id) => mutate(p => { p.enlaces = p.enlaces.filter(x => x.id !== id) })} />}
              {plan && editable && <div style={{ marginTop: 14, color: t.text }}>
                <ParamsPanel key={`plan-${file}`} t={t} btn={btn} post={post} file={file} paso={null}
                  overrides={plan.ejecucion?.params}
                  onChange={(n) => mutate(p => { p.ejecucion = { ...(p.ejecucion || {}), params: n } })}
                  guardarSiHaceFalta={async () => { if (dirty) { await post('save', { file, plan }); setDirty(false); await loadPlan(file) } }}
                  flash={flash} /></div>}
              {plan && <EntornoPanel t={t} btn={btn} ej={ej} setEj={setEj} flash={flash}
                guardarSiHaceFalta={async () => { if (dirty) { await post('save', { file, plan }); setDirty(false); await loadPlan(file) } }} />}
            </div>}
            {!form && sel && (
              <div style={{ fontSize: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ fontWeight: 700, fontSize: 14 }}>{sel.name}</div>
                <div style={{ color: t.muted }}>{sel.id} · {sel.action?.type} · {sel.action?.status}
                  {sel.action?.type !== 'plan' && <span style={{ color: UBIC[ubicDe(sel.action)].color }}>
                    {' '}· {UBIC[ubicDe(sel.action)].icon} {UBIC[ubicDe(sel.action)].label}</span>}</div>
                {sel.action?.type in TIPOS_UI && sel.action.type !== 'graph' &&
                  <div style={{ wordBreak: 'break-all', color: t.muted }}>{resumenAccion(sel.action)}</div>}
                {editable && (
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <button style={btn(true)} onClick={() => setForm({ id: sel.id })}
                      title="Cambiar qué hace este paso (SQL, shell, python, spark-submit, ssh, http, nube…)">
                      ✏️ {esManual ? 'Editar paso' : 'Editar acción'}</button>
                    {sel.editado && <button style={btn(false)} onClick={() => restaurarAccion(sel.id)}
                      title="Vuelve a la acción original de Ab Initio">↩ Restaurar original</button>}
                    <button style={btn(false)} onClick={() => borrarPaso(sel.id)}>🗑 Borrar</button>
                    <button style={btn(false)} onClick={() => setForm({ pos: { modo: 'antes', ref: sel.id }, deps: sel.depends_on,
                      titulo: `Insertar paso ANTES de ${sel.name}` })}>⤒ Insertar antes</button>
                    <button style={btn(false)} onClick={() => setForm({ pos: { modo: 'despues', ref: sel.id }, deps: [sel.id],
                      titulo: `Insertar paso DESPUÉS de ${sel.name}` })}>⤓ Insertar después</button>
                  </div>)}
                {sel.editado && sel.accion_original && <div style={{ fontSize: 11, color: '#c084fc' }}>
                  ✎ Editado. Original de Ab Initio: {sel.accion_original.type}/{sel.accion_original.status}
                  {sel.accion_original.target ? ` · ${sel.accion_original.target}` : ''}</div>}
                {editable && <details style={{ marginTop: 2 }}>
                  <summary style={{ cursor: 'pointer', fontWeight: 600 }}>⚙ Parámetros de este paso
                    {sel.params && Object.keys(sel.params).length > 0 ? ` (${Object.keys(sel.params).length} override)` : ''}</summary>
                  <ParamsPanel key={`${file}-${sel.id}`} t={t} btn={btn} post={post} file={file} paso={sel.id}
                    overrides={sel.params}
                    onChange={(n) => mutate(p => { const st = p.steps.find(x => x.id === sel.id); if (Object.keys(n).length) st.params = n; else st.params = {} })}
                    guardarSiHaceFalta={async () => { if (dirty) { await post('save', { file, plan }); setDirty(false); await loadPlan(file) } }}
                    flash={flash} /></details>}
                {sel.action?.target && <div style={{ wordBreak: 'break-all', color: t.muted }}>{sel.action.target}</div>}
                {['lee', 'escribe'].some(k => (sel.action?.io?.[k] || []).length > 0) && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                    {[['lee', 'Entradas'], ['escribe', 'Salidas']].map(([k, titulo]) => (sel.action.io[k] || []).length > 0 && (
                      <div key={k}>
                        <div style={{ fontWeight: 600 }}>{titulo} (datasets)</div>
                        {sel.action.io[k].map(x => {
                          const [zona, ...resto] = String(x.ruta).split('/')
                          const nombre = resto.join('/')
                          const ok = (zona === 'raw' || zona === 'output') && nombre && x.resuelto !== false && !nombre.includes('/')
                          return (
                            <div key={x.ruta} style={{ display: 'flex', gap: 6, alignItems: 'center', justifyContent: 'space-between' }}>
                              <code style={{ wordBreak: 'break-all', fontSize: 11 }}>{x.ruta}</code>
                              <button style={{ ...btn(false), padding: '0 6px', flexShrink: 0 }} disabled={!ok}
                                onClick={() => abrirVisor(zona, nombre)} aria-label={`Ver datos de ${x.ruta}`}
                                title={ok ? 'Abrir en el visor (Base path del plan)' : 'Ruta con parámetros sin resolver'}>🔍</button>
                            </div>)
                        })}
                      </div>))}
                  </div>)}
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  <button style={{ ...btn(true), background: '#16a34a', borderColor: '#16a34a' }} disabled={busy || corriendo || !sel.enabled}
                    onClick={() => prepararEjecucion({ paso: sel.id })}
                    title="Ejecuta de verdad solo este paso (usa los datos que ya existan en el base path)">▶ Ejecutar este paso</button>
                  <button style={btn(false)} disabled={busy || corriendo || !sel.enabled}
                    onClick={() => prepararEjecucion({ desde_paso: sel.id })}
                    title="Ejecuta este paso y todos los que dependen de él">⏭ Desde aquí</button>
                </div>
                {runPasos?.[sel.id] && <div style={{ color: RUN_COLOR[runPasos[sel.id]], fontWeight: 700 }}>
                  Última ejecución: {RUN_LABEL[runPasos[sel.id]]}</div>}
                {sel.action?.type === 'graph' && sel.action?.target &&
                  <button style={btn(true)} onClick={() => verCodigo(sel.action.target)}>👁 Ver código PySpark</button>}
                {sel.action?.type === 'plan' && sel.action?.target &&
                  <button style={btn(true)} onClick={() => {
                    if (dirty && !window.confirm('Hay cambios sin guardar en este plan de planes. ¿Descartarlos?')) return
                    setFile(sel.action.target)
                  }}>📂 Abrir este plan</button>}
                {sel.action?.status === 'sin_convertir' && <>
                  <div style={{ color: '#f59e0b' }}>El grafo <b>{sel.action.source}</b> está en la carpeta pero aún no se convierte.</div>
                  <button style={btn(true)} disabled={processing || busy}
                    onClick={() => convertirAhora(sel.action.source)}>
                    {processing ? 'Convirtiendo…' : '⚙ Convertir ahora'}</button>
                </>}
                {sel.action?.status === 'faltante' && sel.action?.source && !sel.action?.target &&
                  <div style={{ color: '#f87171' }}>Falta: {sel.action.source}{sel.action.pset ? ` (grafo del pset ${sel.action.pset})` : ''}</div>}
                {sel.action?.nota && <div style={{ color: t.muted }}>{sel.action.nota}</div>}
                <label><input type="checkbox" checked={sel.enabled}
                  onChange={e => mutate(p => { p.steps.find(s => s.id === sel.id).enabled = e.target.checked })} /> Habilitado</label>
                <label><input type="checkbox" checked={!!sel.solo_en_fallo}
                  onChange={e => mutate(p => { p.steps.find(s => s.id === sel.id).solo_en_fallo = e.target.checked })} /> Solo corre si algo falla</label>
                <label><input type="checkbox" checked={!!sel.continue_on_error}
                  onChange={e => mutate(p => { p.steps.find(s => s.id === sel.id).continue_on_error = e.target.checked })} /> Continuar si falla</label>
                <div style={{ fontWeight: 600 }}>Corre después de:</div>
                {sel.depends_on.length === 0 && <div style={{ color: t.muted }}>(inicio del plan)</div>}
                {sel.depends_on.map(d => (
                  <div key={d} style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                    <span>{nameOf(d)} <span style={{ color: t.muted }}>({d})</span></span>
                    <button style={{ ...btn(false), padding: '0 6px' }} title="Quitar dependencia"
                      onClick={() => mutate(p => {
                        const s = p.steps.find(x => x.id === sel.id)
                        s.depends_on = s.depends_on.filter(x => x !== d)
                        limpiarEnlaces(p)
                      })}>✕</button>
                  </div>
                ))}
                <select value="" onChange={e => {
                  const d = e.target.value
                  if (!d) return
                  if (createsCycle(plan.steps, sel.id, d)) { flash('err', 'Crearía un ciclo.'); return }
                  mutate(p => p.steps.find(s => s.id === sel.id).depends_on.push(d))
                }} style={btn(false)}>
                  <option value="">+ añadir dependencia…</option>
                  {plan.steps.filter(s => s.id !== sel.id && !sel.depends_on.includes(s.id))
                    .map(s => <option key={s.id} value={s.id}>{s.name} ({s.id})</option>)}
                </select>
              </div>
            )}
            </div>}
          </div>
        </div>
      )}

      {tab === 'map' && (
        <div style={{ ...PANEL_SCROLL, padding: 16 }}>
          {!maps.length && <div style={{ color: t.muted }}>
            No hay <code>pset_map.json</code>. Genéralo con <code>python -m src.pset_map abinitio/&lt;carpeta&gt;</code>.
          </div>}
          {maps.length > 1 && (
            <select value={maps.includes(mapFile) ? mapFile : maps[0]} onChange={e => setMapFile(e.target.value)}
              style={{ ...btn(false), marginBottom: 8 }}>
              {maps.map(m => <option key={m} value={m}>{m.replace(/^abinitio\//, '').replace(/\/pset_map\.json$/, '')}</option>)}
            </select>
          )}
          {pmap && (<>
            <div style={{ color: t.muted, fontSize: 12, marginBottom: 8 }}>
              {maps.includes(mapFile) ? mapFile : maps[0]} · {mapRows.length} psets · {pmap.missing?.length || 0} referencias faltantes
            </div>
            <table style={{ width: '100%', fontSize: 12, borderCollapse: 'collapse' }}>
              <thead><tr style={{ textAlign: 'left', color: t.muted }}>
                <th>Pset</th><th>Instancia</th><th>Tipo</th><th>Estado</th><th>Params</th></tr></thead>
              <tbody>{mapRows.map(r => (
                <tr key={r.pset} style={{ borderTop: `1px solid ${t.border}` }}>
                  <td>{r.pset}</td><td>{r.proto}</td><td>{r.kind || '-'}</td>
                  <td style={{ color: r.ok ? '#22c55e' : '#ef4444' }}>{r.ok ? 'presente' : 'FALTANTE'}</td>
                  <td>{r.np}</td></tr>))}</tbody>
            </table>
            <h4>Faltantes</h4>
            <div style={{ fontSize: 12, columns: 2 }}>
              {(pmap.missing || []).map(m => <div key={m}>{pmap.nodes[m]?.kind} · {m}</div>)}
            </div>
            <h4>Grafos sin pset</h4>
            <div style={{ fontSize: 12 }}>{(pmap.graphs_without_pset || []).join(', ') || 'ninguno'}</div>
          </>)}
        </div>
      )}

      {tab === 'monitor' && <MonitorPanel t={t} btn={btn} card={card} />}
      {tab === 'zip' && (
        <div style={{ ...PANEL_SCROLL, padding: 16, display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start', alignContent: 'flex-start' }}>
          <div style={{ ...card, flex: '1 1 380px', maxWidth: 560 }}>
            <h4 style={{ margin: '0 0 8px' }}>⬇ Exportar proyecto completo</h4>
            <div style={{ fontSize: 12, color: t.muted, marginBottom: 8 }}>
              Descarga un ZIP con TODO <code>output/&lt;proyecto&gt;/</code>: todas las orquestaciones (y variantes __pset),
              los jobs PySpark, shell, SQL, los DAGs de Airflow y los demás archivos. Se abre en otro equipo
              (Mac, Windows o Linux) con "Importar proyecto ZIP".
            </div>
            <select value={zipProj || proyectosOut[0] || ''} onChange={e => setZipProj(e.target.value)}
              style={{ ...btn(false), width: '100%', boxSizing: 'border-box', marginBottom: 8, textAlign: 'left' }}>
              {proyectosOut.map(n => <option key={n} value={n}>{n}</option>)}
            </select>
            <button style={{ ...btn(true), opacity: proyectosOut.length ? 1 : 0.5 }} onClick={exportarZip}
              disabled={busy || !proyectosOut.length}>⬇ Exportar ZIP</button>
          </div>
          <div style={{ ...card, flex: '1 1 380px', maxWidth: 560 }}>
            <h4 style={{ margin: '0 0 8px' }}>⬆ Importar proyecto ZIP</h4>
            <div style={{ fontSize: 12, color: t.muted, marginBottom: 8 }}>
              Sube un ZIP exportado desde otra máquina, o un ZIP con un JSON de orquestación y sus archivos
              (PySpark, shell, SQL...). Siempre se crea un proyecto NUEVO (si el nombre existe se agrega _2, _3...);
              nada existente se pisa. Las rutas del equipo de origen (Windows o Linux) se ajustan a este equipo.
            </div>
            <input value={zipNombre} onChange={e => setZipNombre(e.target.value)}
              placeholder="Nombre del proyecto nuevo (opcional)"
              style={{ ...btn(false), width: '100%', boxSizing: 'border-box', marginBottom: 8, textAlign: 'left' }} />
            <label style={{ ...btn(true), display: 'inline-block', cursor: busy ? 'default' : 'pointer', opacity: busy ? 0.5 : 1 }}>
              ⬆ Elegir ZIP…
              <input type="file" accept=".zip" disabled={busy} style={{ display: 'none' }}
                onChange={e => { importarZip(e.target.files[0]); e.target.value = '' }} />
            </label>
          </div>
          {zipRes && (
            <div style={{ ...card, flex: '1 1 100%', border: `1px solid ${zipRes.ok ? '#22c55e' : '#ef4444'}`, fontSize: 12 }}>
              <div>{zipRes.texto}</div>
              {zipRes.avisos.map((a, i) => <div key={i} style={{ color: '#f59e0b' }}>⚠ {a}</div>)}
            </div>)}
        </div>
      )}
      {tab === 'imp' && (
        <div style={{ ...PANEL_SCROLL, padding: 16, display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start', alignContent: 'flex-start' }}>
          <div style={{ ...card, flex: '1 1 380px', maxWidth: 560 }}>
            <h4 style={{ margin: '0 0 8px' }}>1. Subir archivos</h4>
            <div style={{ fontSize: 12, color: t.muted, marginBottom: 8 }}>
              Sube los <code>.pset</code>, <code>.plan</code> y <code>.mp</code> juntos (y .xfr/.dml/.ksh/.dbc si los tienes).
              Se guardan en <code>abinitio/&lt;proyecto&gt;/</code>. Un archivo con el mismo nombre se reemplaza.
            </div>
            <input list="proj-list" value={projName} onChange={e => setProjName(e.target.value)}
              placeholder="Nombre del proyecto (nuevo o existente)"
              style={{ ...btn(false), width: '100%', boxSizing: 'border-box', marginBottom: 8, textAlign: 'left' }} />
            <datalist id="proj-list">{projects.map(p => <option key={p.name} value={p.name} />)}</datalist>
            <div
              onDragOver={e => e.preventDefault()}
              onDrop={e => { e.preventDefault(); pickFiles(e.dataTransfer.files) }}
              style={{ border: `2px dashed ${t.border}`, borderRadius: 8, padding: 16, textAlign: 'center', fontSize: 12 }}>
              Arrastra archivos aquí o{' '}
              <label style={{ color: t.accent, cursor: 'pointer', textDecoration: 'underline' }}>
                elígelos
                <input type="file" multiple accept={EXT_OK.join(',')} style={{ display: 'none' }}
                  onChange={e => { pickFiles(e.target.files); e.target.value = '' }} />
              </label>
            </div>
            {picked.length > 0 && (
              <div style={{ marginTop: 8, fontSize: 12, maxHeight: 220, overflow: 'auto' }}>
                {picked.map(f => (
                  <div key={f.name} style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                    <span>{f.name} <span style={{ color: t.muted }}>({(f.size / 1024).toFixed(0)} KB)</span></span>
                    <button style={{ ...btn(false), padding: '0 6px' }}
                      onClick={() => setPicked(prev => prev.filter(x => x !== f))}>✕</button>
                  </div>))}
              </div>)}
            <div style={{ marginTop: 10, display: 'flex', gap: 8, alignItems: 'center' }}>
              <button style={{ ...btn(true), opacity: nombreOk && picked.length ? 1 : 0.5 }} onClick={subir}
                disabled={busy || !picked.length || !nombreOk}>⬆ Subir {picked.length || ''}</button>
              {picked.length > 0 && !nombreOk && <span style={{ fontSize: 12, color: '#f59e0b' }}>
                Escribe un nombre de proyecto (letras, números, . _ -)</span>}
              {upState && <span style={{ fontSize: 12, color: t.muted }}>
                {upState.done + 1}/{upState.total} · {upState.current}</span>}
            </div>
          </div>

          <div style={{ ...card, flex: '2 1 460px' }}>
            <h4 style={{ margin: '0 0 8px' }}>2. Procesar proyecto</h4>
            <div style={{ fontSize: 12, color: t.muted, marginBottom: 8 }}>
              Procesar = generar el mapa de relaciones, convertir los grafos a PySpark y crear la orquestación de cada plan.
              Puede tardar con grafos grandes.
            </div>
            {projects.length === 0 && <div style={{ fontSize: 12, color: t.muted }}>No hay proyectos todavía.</div>}
            {projects.map(p => (
              <div key={p.name} style={{ borderTop: `1px solid ${t.border}`, padding: '8px 0', fontSize: 12 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'center' }}>
                  <strong>{p.name}</strong>
                  <button style={btn(true)} onClick={() => procesar(p.name)} disabled={processing || busy}>
                    {processing ? 'Procesando…' : '⚙ Procesar'}
                  </button>
                </div>
                <div style={{ color: t.muted }}>
                  {Object.entries(p.counts).map(([k, v]) => `${v} .${k}`).join(' · ') || 'sin archivos'}
                  {p.tiene_mapa ? ' · con mapa' : ''}
                  {p.orquestaciones.length ? ` · ${p.orquestaciones.length} orquestación(es)` : ''}
                </div>
                {!p.counts.plan && <div style={{ color: '#f59e0b' }}>Sin .plan: se generará el mapa y la conversión, pero no orquestación.</div>}
                {p.counts.plan && !p.counts.pset && <div style={{ color: '#f59e0b' }}>Hay planes pero no psets.</div>}
              </div>))}
            {processing && <div style={{ marginTop: 8, fontSize: 12 }}>⏳ Convirtiendo… no cierres la pestaña.</div>}
            {procLog && (
              <pre style={{ marginTop: 8, maxHeight: 260, overflow: 'auto', fontSize: 11, whiteSpace: 'pre-wrap',
                border: `1px solid ${procLog.ok ? '#22c55e' : '#ef4444'}`, borderRadius: 6, padding: 8 }}>{procLog.log}</pre>)}
          </div>
        </div>
      )}
      {datosModal && <DatosEntradasModal t={t} btn={btn} post={post} file={file} base={datosModal.base}
        onClose={async () => {
          const c = confirmar
          setDatosModal(null)
          await loadPlan(file)
          if (c && !c.enviando) { try { const d = await post('preflight', c.body); setConfirmar({ ...c, dry_run: d.dry_run, dry_ok: d.dry_ok, checks: d.checks, bloqueado: d.bloqueado }) } catch { /* se mantiene el aviso anterior */ } }
        }}
        abrirVisor={(z, n, b) => abrirVisor(z, n, b)} />}
      {visor && <ParquetVisor key={visor.k} t={t} btn={btn} post={post} basePath={visor.basePath}
        inicial={visor.nombre ? { zona: visor.zona, nombre: visor.nombre } : (visor.zona ? { zona: visor.zona } : null)}
        onClose={cerrarVisor} />}
      {confirmar && (
        <div role="dialog" aria-modal="true" aria-labelledby="orq-confirm-t"
          style={{ position: 'fixed', inset: 0, background: '#000a', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 50 }}>
          <div style={{ ...card, width: 'min(880px, 94vw)', maxHeight: '88vh', display: 'flex', flexDirection: 'column', gap: 8,
            background: t.bg || '#0a1628' }}>
            <h3 id="orq-confirm-t" style={{ margin: 0, fontSize: 15 }}>Ejecutar de verdad: {confirmar.etiqueta}</h3>
            <div style={{ fontSize: 12, color: t.muted }}>
              Modo <b>{confirmar.body.modo}</b> · Base path <code>{confirmar.body.base_path}</code>
              {confirmar.body.permitir_remotos ? ' · pasos remotos/nube PERMITIDOS' : ' · pasos remotos/nube se omiten'}
            </div>
            <div style={{ fontSize: 12 }}>
              {confirmar.checks.map(c => (
                <div key={c.id} style={{ color: NIVEL[c.nivel].color, marginBottom: 2 }}>
                  {NIVEL[c.nivel].icon} <span style={{ color: t.text }}>{c.msg}</span>
                  {c.ayuda && <div style={{ color: t.muted, marginLeft: 16 }}>→ {c.ayuda}</div>}
                </div>))}
            </div>
            <div style={{ fontSize: 12, fontWeight: 600 }}>Esto es lo que se va a ejecutar (dry-run):</div>
            <pre style={{ margin: 0, flex: 1, minHeight: 80, overflow: 'auto', fontSize: 11, whiteSpace: 'pre-wrap',
              background: t.codeBg || '#0b1220', padding: 8, borderRadius: 6 }}>{confirmar.dry_run}</pre>
            {!confirmar.dry_ok && <div style={{ color: '#f59e0b', fontSize: 12 }}>
              El dry-run reporta archivos faltantes: esos pasos fallarán.</div>}
            {confirmar.error && <div style={{ color: '#f87171', fontSize: 12 }}>✖ {confirmar.error}</div>}
            {confirmar.checks.some(c => c.id === 'entradas' && c.nivel === 'warn') &&
              !String(confirmar.body.base_path || '').startsWith('s3://') &&
              <div style={{ fontSize: 12, display: 'flex', gap: 8, alignItems: 'center' }}>
                <button style={btn(true)} onClick={generarEntradasFaltantes} disabled={confirmar.enviando}
                  aria-label="Generar los datos sintéticos de entrada que faltan en este base path">
                  {confirmar.enviando ? 'Generando…' : '🧪 Generar datos de entrada que faltan'}</button>
                <button style={btn(false)} disabled={confirmar.enviando}
                  onClick={() => setDatosModal({ base: confirmar.body.base_path })}
                  title="Ver qué espera cada job y subir tus propios datos (CSV/Parquet/JSON/Excel) o indicar una ruta">📂 Usar mis datos…</button>
                <span style={{ color: t.muted }}>20 filas por dataset; no sobrescribe lo que ya existe ni tus datos propios.</span>
              </div>}
            {confirmar.checks.some(c => c.nivel === 'warn') && !confirmar.bloqueado &&
              <div style={{ fontSize: 12, color: '#f59e0b' }}>Hay avisos (⚠): puedes continuar bajo tu responsabilidad.</div>}
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button style={btn(false)} onClick={() => setConfirmar(null)} disabled={confirmar.enviando}>Cancelar</button>
              <button style={{ ...btn(true), background: '#16a34a', borderColor: '#16a34a', opacity: confirmar.bloqueado ? 0.5 : 1 }}
                onClick={lanzarEjecucion} disabled={confirmar.bloqueado || confirmar.enviando}>
                {confirmar.enviando ? 'Lanzando…' : confirmar.checks.some(c => c.nivel === 'warn') ? 'Continuar y ejecutar' : 'Ejecutar'}</button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

import { useState, useEffect, useRef } from 'react'
import { ORQUESTADOR_URL } from '../config'

// Esquema manual con tipos y longitudes (mismo generador que "Usar mis datos…": src/datagen_tipos.py).
// Hasta UMBRAL_VISTA filas y solo CSV: vista instantanea. Si no, trabajo en segundo plano con progreso,
// cancelar y descarga; el navegador nunca construye las filas.
export const TIPOS = ['varchar', 'char', 'string', 'int', 'integer', 'bigint', 'decimal', 'numeric', 'double', 'float', 'date', 'timestamp', 'boolean']
export const PII_CATEGORIES = ['name', 'email', 'phone', 'card', 'account', 'ssn', 'address', 'dob', 'id', 'secret']
const UMBRAL_VISTA = 10000
const TEXTO = ['varchar', 'char', 'string']
const ENTERO = ['int', 'integer', 'bigint']
const DECIMAL = ['decimal', 'numeric']
const FECHA = ['date', 'timestamp']
const DEF_LONG = { varchar: 50, char: 1, string: 50, int: 9, integer: 9, bigint: 18 }
const FORMATOS = [
  { id: 'csv', label: 'CSV' },
  { id: 'xlsx', label: 'Excel (.xlsx)' },
  { id: 'parquet', label: 'Parquet' },
  { id: 'ancho_fijo', label: 'Ancho fijo (.dat + .dml/.cpy)' },
]
// Tipos que ya usaba la pagina o que infiere el grafo -> tipo de esta lista
const LEGACY = { datetime: 'timestamp', bool: 'boolean', text: 'varchar', long: 'bigint', short: 'int', number: 'decimal' }

// Fila editable a partir de {name, type, pii} (type puede ser "decimal(12,2)", "integer", "datetime"...)
export function columnaDe(c) {
  const m = /^\s*([A-Za-z]+)\s*(?:\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?\s*$/.exec(String(c.type || 'string'))
  let base = m ? m[1].toLowerCase() : 'string'
  base = LEGACY[base] || base
  if (!TIPOS.includes(base)) base = 'string'
  const p1 = m && m[2] ? Number(m[2]) : null
  const p2 = m && m[3] ? Number(m[3]) : null
  return {
    name: c.name || '', type: base, pii: c.pii || '',
    len: TEXTO.includes(base) || ENTERO.includes(base) ? (p1 || DEF_LONG[base]) : '',
    prec: DECIMAL.includes(base) ? (p1 || 18) : '', esc: DECIMAL.includes(base) ? (p1 ? (p2 || 0) : 2) : '',
    formato: c.formato || '', signo: !!c.signo,
  }
}
export function tipoTexto(c) {
  if (TEXTO.includes(c.type) || ENTERO.includes(c.type)) return `${c.type}(${Number(c.len) || DEF_LONG[c.type]})`
  if (DECIMAL.includes(c.type)) return `${c.type}(${Number(c.prec) || 18},${Number(c.esc) || 0})`
  return c.type
}
// PII solo enmascara texto; en otros tipos se ignora (el servidor tambien lo hace y avisa)
export const avisoPii = (c) => (c.pii && c.pii !== 'none' && !TEXTO.includes(c.type)
  ? `La redacción PII «${c.pii}» solo se aplica a varchar/char/string. En una columna ${tipoTexto(c)} se ignora y se genera el valor según su tipo. Cambie el tipo a string o varchar para enmascarar.`
  : '')
const mb = (b) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`)

export default function ManualTipadoPanel({ t, btn, inputStyle, label, columns, setColumns, nodeName, onResult, onError }) {
  const [lim, setLim] = useState(null)
  const [filas, setFilas] = useState(100)
  const [seed, setSeed] = useState(42)
  const [fmts, setFmts] = useState({ csv: true, xlsx: false, parquet: false, ancho_fijo: false })
  const [opc, setOpc] = useState({ delimitador: ',', terminador: 'lf', relleno_num: 'cero', punto_decimal: 'implicito' })
  const [err, setErr] = useState('')
  const [avisos, setAvisos] = useState([])
  const [ocupado, setOcupado] = useState(false)
  const [job, setJob] = useState(null)
  const [prog, setProg] = useState(null)
  const timer = useRef(null)
  const activo = prog && (prog.estado === 'iniciando' || prog.estado === 'ejecutando')
  const maxFilas = lim?.limites?.max_filas || 20000000
  const elegidos = FORMATOS.filter(f => fmts[f.id]).map(f => f.id)
  const instantaneo = Number(filas) <= UMBRAL_VISTA && elegidos.length === 1 && elegidos[0] === 'csv'
  const nombre = String(nodeName || 'datos').replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 64) || 'datos'

  const post = async (accion, body) => {
    let r
    try {
      r = await fetch(`${ORQUESTADOR_URL}/${accion}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })
    } catch { throw new Error('El servidor no respondió (¿se cayó? revisa la terminal de start_server)') }
    const txt = await r.text()
    let d = {}
    try { d = txt ? JSON.parse(txt) : {} } catch { d = { error: txt.slice(0, 300) } }
    if (!r.ok || d.ok === false) throw new Error(d.error || `HTTP ${r.status}`)
    return d
  }
  useEffect(() => {
    post('datagen_tipos', {}).then(setLim).catch(() => setLim({ limites: {} }))
    return () => clearInterval(timer.current)
  }, [])   // eslint-disable-line

  const set = (i, k, v) => setColumns(cs => cs.map((c, j) => (j === i ? { ...c, [k]: v } : c)))
  const cambiarTipo = (i, ty) => setColumns(cs => cs.map((x, j) => (j !== i ? x : {
    ...x, type: ty,
    len: TEXTO.includes(ty) || ENTERO.includes(ty)
      ? ((TEXTO.includes(x.type) ? TEXTO : ENTERO).includes(ty) && x.len ? x.len : DEF_LONG[ty]) : '',
    prec: DECIMAL.includes(ty) ? (x.prec || 18) : '', esc: DECIMAL.includes(ty) ? (x.esc === '' ? 2 : x.esc) : '',
    formato: FECHA.includes(ty) ? x.formato : '',
  })))
  const cuerpo = () => ({
    manual: true, filas: Number(filas), formatos: elegidos,
    columnas: columns.map(c => ({
      name: c.name, type: tipoTexto(c), pii: c.pii || '',
      ...(FECHA.includes(c.type) && c.formato ? { formato: c.formato } : {}),
      ...(c.signo && (ENTERO.includes(c.type) || DECIMAL.includes(c.type)) ? { con_signo: true } : {}),
    })),
    opciones: { semilla: Number(seed) || 0, nombre, ...opc },
  })
  const sondear = (id) => {
    clearInterval(timer.current)
    timer.current = setInterval(async () => {
      try {
        const d = await post('datagen_estado', { job: id })
        setProg(d)
        if (d.estado !== 'iniciando' && d.estado !== 'ejecutando') clearInterval(timer.current)
      } catch (e) { setErr(e.message); clearInterval(timer.current) }
    }, 1000)
  }
  const generar = async () => {
    setErr(''); setProg(null); setJob(null); setAvisos([]); onError('')
    setOcupado(true)
    try {
      if (instantaneo) {
        const b = cuerpo()
        const d = await post('datagen_vista', { columnas: b.columnas, filas: b.filas, opciones: b.opciones })
        setAvisos(d.advertencias || [])
        onResult({
          mode: 'manual',
          schema: [{ node: nodeName, node_type: 'MANUAL', io: 'output', columns: d.columnas }],
          datasets: [{
            node: nodeName, node_type: 'MANUAL', io: 'output', format: 'csv', content: d.csv, columns: d.columnas,
            rows: d.filas.map(f => Object.fromEntries(d.columnas.map((c, k) => [c.name, f[k]]))), total: d.total,
          }],
        })
      } else {
        onResult(null)
        const d = await post('datagen_iniciar', cuerpo())
        setAvisos(d.progreso?.advertencias || [])
        setJob(d.job); setProg(d.progreso); sondear(d.job)
      }
    } catch (e) { setErr(e.message) } finally { setOcupado(false) }
  }
  const cancelar = async () => {
    try { setProg(await post('datagen_cancelar', { job })) } catch (e) { setErr(e.message) }
    clearInterval(timer.current)
  }
  const url = (a) => `${ORQUESTADOR_URL}/datagen_descargar?job=${job}&archivo=${encodeURIComponent(a)}`
  const sm = { ...inputStyle, fontSize: 12, padding: '4px 6px', boxSizing: 'border-box' }
  const lbl = { display: 'flex', flexDirection: 'column', gap: 2, color: t.muted || '#94a3b8', fontSize: 12 }
  const vista = prog?.estado === 'completado' ? prog.vista : null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10, minHeight: 0 }}>
      <div style={{ fontSize: 11, color: t.dim }}>
        Cada columna lleva su tipo y longitud (varchar/char/string(n), int/bigint(dígitos), decimal(p,s), double, float, date/timestamp con formato, boolean);
        ningún valor excede lo declarado. Hasta {maxFilas.toLocaleString('es')} filas.
      </div>
      <div style={{ overflowX: 'auto', display: 'flex', flexDirection: 'column', gap: 6, minHeight: 0 }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(140px,2fr) 110px minmax(220px,2.4fr) minmax(110px,1fr) 40px', gap: 8, fontSize: 10, color: t.dim, textTransform: 'uppercase', minWidth: 720 }}>
          <span>Nombre</span><span>Tipo</span><span>Parámetros</span><span>PII (redacción)</span><span></span>
        </div>
        {columns.map((c, i) => {
          const av = avisoPii(c)
          return (
            <div key={i} style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 720 }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(140px,2fr) 110px minmax(220px,2.4fr) minmax(110px,1fr) 40px', gap: 8, alignItems: 'center' }}>
                <input value={c.name} onChange={e => set(i, 'name', e.target.value)} style={sm} placeholder="nombre_campo" disabled={activo} />
                <select value={c.type} onChange={e => cambiarTipo(i, e.target.value)} style={sm} disabled={activo}>
                  {TIPOS.map(ty => <option key={ty} value={ty}>{ty}</option>)}
                </select>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', fontSize: 11, color: t.dim }}>
                  {(TEXTO.includes(c.type) || ENTERO.includes(c.type)) && (
                    <label title={TEXTO.includes(c.type) ? 'Longitud máxima (1–4000)' : 'Dígitos máximos (1–18)'}>
                      {TEXTO.includes(c.type) ? 'long.' : 'dígitos'} <input type="number" min={1} max={TEXTO.includes(c.type) ? 4000 : 18}
                        value={c.len} onChange={e => set(i, 'len', e.target.value)} style={{ ...sm, width: 64 }} disabled={activo} /></label>)}
                  {DECIMAL.includes(c.type) && (<>
                    <label>prec. <input type="number" min={1} max={38} value={c.prec} onChange={e => set(i, 'prec', e.target.value)} style={{ ...sm, width: 56 }} disabled={activo} /></label>
                    <label>escala <input type="number" min={0} max={38} value={c.esc} onChange={e => set(i, 'esc', e.target.value)} style={{ ...sm, width: 56 }} disabled={activo} /></label></>)}
                  {(ENTERO.includes(c.type) || DECIMAL.includes(c.type)) && (
                    <label><input type="checkbox" checked={c.signo} onChange={e => set(i, 'signo', e.target.checked)} disabled={activo} /> con signo</label>)}
                  {FECHA.includes(c.type) && (
                    <label>formato <input value={c.formato} onChange={e => set(i, 'formato', e.target.value)} style={{ ...sm, width: 150 }} disabled={activo}
                      placeholder={c.type === 'date' ? 'YYYY-MM-DD' : 'YYYY-MM-DD HH:MI:SS'} /></label>)}
                </div>
                <select value={c.pii} onChange={e => set(i, 'pii', e.target.value)} style={sm} disabled={activo}>
                  <option value="">(auto)</option><option value="none">(ninguna)</option>
                  {PII_CATEGORIES.map(p => <option key={p} value={p}>{p}</option>)}
                </select>
                <button onClick={() => setColumns(cs => cs.filter((_, k) => k !== i))} disabled={activo}
                  style={{ ...btn(false, '#ef4444'), padding: '4px', fontSize: 14 }} title="Quitar columna">✕</button>
              </div>
              {av && <div style={{ fontSize: 11, color: '#f59e0b' }}>⚠ {av}</div>}
            </div>)
        })}
      </div>
      <button disabled={activo || columns.length >= (lim?.limites?.max_columnas || 500)}
        onClick={() => setColumns(cs => [...cs, columnaDe({ name: `campo_${cs.length + 1}`, type: 'string' })])}
        style={{ ...btn(false, '#22c55e'), alignSelf: 'flex-start' }}>➕ Agregar columna</button>

      <div style={{ display: 'flex', gap: 16, alignItems: 'flex-end', flexWrap: 'wrap' }}>
        <label style={lbl}>Filas
          <input type="number" min={1} max={maxFilas} value={filas} onChange={e => setFilas(e.target.value)} disabled={activo} style={{ ...sm, width: 120 }} /></label>
        <label style={lbl}>Semilla
          <input type="number" value={seed} onChange={e => setSeed(e.target.value)} disabled={activo} style={{ ...sm, width: 90 }} /></label>
        <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center', fontSize: 12, color: t.muted }}>
          <b>Formato:</b>
          {FORMATOS.map(f => (
            <label key={f.id}><input type="checkbox" checked={!!fmts[f.id]} disabled={activo}
              onChange={e => setFmts(s => ({ ...s, [f.id]: e.target.checked }))} /> {f.label}</label>))}
        </div>
      </div>
      {fmts.csv && (
        <label style={{ ...lbl, flexDirection: 'row', alignItems: 'center', gap: 6 }}>Delimitador CSV
          <select style={sm} value={opc.delimitador} disabled={activo} onChange={e => setOpc(o => ({ ...o, delimitador: e.target.value }))}>
            <option value=",">coma (,)</option><option value=";">punto y coma (;)</option></select></label>)}
      {fmts.ancho_fijo && (
        <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
          <label style={lbl}>Terminador de registro
            <select style={sm} value={opc.terminador} disabled={activo} onChange={e => setOpc(o => ({ ...o, terminador: e.target.value }))}>
              <option value="lf">salto de línea (LF)</option><option value="crlf">CRLF</option><option value="ninguno">ninguno (mainframe)</option></select></label>
          <label style={lbl}>Relleno numérico
            <select style={sm} value={opc.relleno_num} disabled={activo} onChange={e => setOpc(o => ({ ...o, relleno_num: e.target.value }))}>
              <option value="cero">ceros a la izquierda</option><option value="espacio">espacios a la izquierda</option></select></label>
          <label style={lbl}>Punto decimal
            <select style={sm} value={opc.punto_decimal} disabled={activo} onChange={e => setOpc(o => ({ ...o, punto_decimal: e.target.value }))}>
              <option value="implicito">implícito (COBOL V)</option><option value="explicito">explícito (.)</option></select></label>
        </div>)}
      <ul style={{ margin: 0, paddingLeft: 18, color: t.dim, fontSize: 11, display: 'flex', flexDirection: 'column', gap: 2 }}>
        <li>{instantaneo ? 'Vista instantánea: hasta 10.000 filas en CSV.' : 'Se generará en segundo plano (más de 10.000 filas o formato distinto de CSV); los archivos quedan en output/datagen/ y se descargan aquí.'}</li>
        {fmts.xlsx && <li>Excel: con más de 1.048.575 filas el libro se divide en hojas; límite del portal {(lim?.limites?.max_filas_xlsx || 5000000).toLocaleString('es')} filas.</li>}
        {fmts.parquet && <li>Parquet: la longitud declarada queda en los metadatos y en el archivo <code>.schema.json</code>.</li>}
        {fmts.ancho_fijo && <li>Ancho fijo: se descargan también el layout <code>.dml</code> y el copybook <code>.cpy</code>.</li>}
        <li>PII: solo enmascara columnas de texto. «(auto)» detecta por el nombre (como antes) y solo aplica a texto.</li>
      </ul>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <button onClick={generar} disabled={ocupado || activo || !elegidos.length || !columns.length}
          style={{ padding: '10px 24px', borderRadius: 8, cursor: 'pointer', background: '#22c55e', color: '#000', border: 'none', fontSize: 14, fontWeight: 700,
            opacity: ocupado || activo || !elegidos.length ? 0.6 : 1 }}>
          {ocupado ? '⏳ Generando...' : (instantaneo ? '🧪 Generar datos' : '🧬 Generar en segundo plano')}</button>
        {activo && <button style={btn(false, '#ef4444')} onClick={cancelar}>⛔ Cancelar</button>}
      </div>
      {err && <div style={{ color: '#ef4444', fontSize: 13 }}>⚠ {err}</div>}
      {avisos.map((a, k) => <div key={k} style={{ color: '#f59e0b', fontSize: 12 }}>⚠ {a}</div>)}
      {prog && (
        <div style={{ border: `1px solid ${t.border || '#334155'}`, borderRadius: 8, padding: 8, display: 'flex', flexDirection: 'column', gap: 6, fontSize: 12 }}>
          <div style={{ height: 10, background: t.border || '#334155', borderRadius: 5, overflow: 'hidden' }}>
            <div style={{ width: `${prog.pct || 0}%`, height: '100%', background: prog.estado === 'error' ? '#ef4444' : '#22c55e', transition: 'width .3s' }} />
          </div>
          <div style={{ color: t.text }}>
            <b>{prog.estado}</b> · {(prog.filas || 0).toLocaleString('es')} / {(prog.filas_total || 0).toLocaleString('es')} filas ({prog.pct || 0} %)
            · {prog.seg || 0} s · {mb(prog.bytes || 0)}
          </div>
          {prog.mensaje && prog.estado !== 'completado' && <div style={{ color: prog.estado === 'error' ? '#f87171' : t.muted }}>{prog.mensaje}</div>}
          {prog.estado === 'completado' && (
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
              {(prog.archivos_info || []).map(a => (
                <a key={a.nombre} href={url(a.nombre)} download={a.nombre} style={{ color: '#38bdf8' }}>⬇ {a.nombre} ({mb(a.bytes)})</a>))}
            </div>)}
          {vista && vista.filas?.length > 0 && (
            <div style={{ overflowX: 'auto', border: `1px solid ${t.border || '#334155'}`, borderRadius: 8 }}>
              <div style={{ padding: '4px 8px', color: t.dim, fontSize: 11 }}>Vista previa: primeras {vista.filas.length} filas del archivo generado</div>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                <thead><tr>{vista.columnas.map(c => (
                  <th key={c.name} style={{ padding: '6px 10px', textAlign: 'left', whiteSpace: 'nowrap', color: t.muted, borderBottom: `1px solid ${t.border || '#334155'}` }}>
                    {c.name}<span style={{ fontSize: 9, color: t.dim, marginLeft: 4 }}>{c.type}</span>
                    {c.pii && <span style={{ fontSize: 9, color: '#ef4444', marginLeft: 4 }}>🔒{c.pii}</span>}</th>))}</tr></thead>
                <tbody>{vista.filas.map((f, ri) => (
                  <tr key={ri}>{f.map((v, k) => (
                    <td key={k} style={{ padding: '4px 10px', whiteSpace: 'nowrap', color: t.text, borderBottom: `1px solid ${(t.border || '#334155')}40` }}>{v}</td>))}</tr>))}
                </tbody>
              </table>
            </div>)}
        </div>)}
    </div>
  )
}

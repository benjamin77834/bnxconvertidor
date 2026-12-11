import { useState, useEffect, useRef } from 'react'
import { ORQUESTADOR_URL } from '../config'

const TIPOS = ['varchar', 'char', 'string', 'int', 'bigint', 'decimal', 'double', 'float', 'date', 'timestamp', 'boolean']
const CON_LONGITUD = ['varchar', 'char', 'string', 'int', 'bigint']
const DEF_LONG = { varchar: 50, char: 1, string: 50, int: 9, bigint: 18 }
const FORMATOS = [
  { id: 'csv', label: 'CSV' },
  { id: 'xlsx', label: 'Excel (.xlsx)' },
  { id: 'parquet', label: 'Parquet' },
  { id: 'ancho_fijo', label: 'Ancho fijo (.dat + .dml/.cpy)' },
]
const ALIAS = { integer: 'int', numeric: 'decimal', datetime: 'timestamp', bool: 'boolean', long: 'bigint', short: 'int', text: 'varchar' }

// "decimal(23,2)" / "varchar(23)" / "string" -> fila editable
function filaDe(c) {
  const m = /^\s*([A-Za-z]+)\s*(?:\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?\s*$/.exec(String(c.type || c.tipo || 'string'))
  let base = m ? m[1].toLowerCase() : 'varchar'
  base = ALIAS[base] || base
  if (!TIPOS.includes(base)) base = 'varchar'
  const p1 = m && m[2] ? Number(m[2]) : null
  const p2 = m && m[3] ? Number(m[3]) : null
  return {
    name: c.name || c.nombre || '', base,
    len: CON_LONGITUD.includes(base) ? (p1 || DEF_LONG[base]) : '',
    prec: base === 'decimal' ? (p1 || 18) : '', esc: base === 'decimal' ? (p1 ? (p2 || 0) : 2) : '',
    formato: '', signo: false,
  }
}

function tipoTexto(f) {
  if (CON_LONGITUD.includes(f.base)) return `${f.base}(${Number(f.len) || DEF_LONG[f.base]})`
  if (f.base === 'decimal') return `decimal(${Number(f.prec) || 18},${Number(f.esc) || 0})`
  return f.base
}

const mb = (b) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`)

// Generación con tipos y longitudes (hasta millones de filas) en un proceso aparte del servidor.
// Se abre desde una entrada de "Datos de entrada del plan"; las columnas vienen precargadas.
export default function DatagenTiposPanel({ t, btn, post, file, entrada, onClose }) {
  const [lim, setLim] = useState(null)
  const [cols, setCols] = useState(() => (entrada.columnas || []).map(filaDe))
  const [filas, setFilas] = useState(100000)
  const [seed, setSeed] = useState(42)
  const [fmts, setFmts] = useState({ csv: true, xlsx: false, parquet: false, ancho_fijo: false })
  const [opc, setOpc] = useState({ delimitador: ',', terminador: 'lf', relleno_num: 'cero', punto_decimal: 'implicito' })
  const [nombre, setNombre] = useState(String(entrada.nombre || 'datos').replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 64) || 'datos')
  const [err, setErr] = useState('')
  const [job, setJob] = useState(null)
  const [prog, setProg] = useState(null)
  const timer = useRef(null)
  const input = { ...btn(false), textAlign: 'left', boxSizing: 'border-box' }
  const activo = prog && (prog.estado === 'iniciando' || prog.estado === 'ejecutando')

  useEffect(() => {
    post('datagen_tipos', { file }).then(setLim).catch(e => setErr(e.message))
    return () => clearInterval(timer.current)
  }, [])   // eslint-disable-line

  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape' && !activo) onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [activo, onClose])

  const sondear = (id) => {
    clearInterval(timer.current)
    timer.current = setInterval(async () => {
      try {
        const d = await post('datagen_estado', { file, job: id })
        setProg(d)
        if (d.estado !== 'iniciando' && d.estado !== 'ejecutando') clearInterval(timer.current)
      } catch (e) { setErr(e.message); clearInterval(timer.current) }
    }, 1000)
  }

  const set = (i, k, v) => setCols(cs => cs.map((c, j) => (j === i ? { ...c, [k]: v } : c)))
  const elegidos = FORMATOS.filter(f => fmts[f.id]).map(f => f.id)
  const maxFilas = lim?.limites?.max_filas || 20000000

  const generar = async () => {
    setErr(''); setProg(null)
    try {
      const d = await post('datagen_iniciar', {
        file, ruta: entrada.ruta, filas: Number(filas), formatos: elegidos,
        columnas: cols.map(c => ({
          name: c.name, type: tipoTexto(c),
          ...(c.base === 'date' || c.base === 'timestamp' ? (c.formato ? { formato: c.formato } : {}) : {}),
          ...(c.signo && (c.base === 'int' || c.base === 'bigint' || c.base === 'decimal') ? { con_signo: true } : {}),
        })),
        opciones: { semilla: Number(seed) || 0, nombre, ...opc },
      })
      setJob(d.job); setProg(d.progreso); sondear(d.job)
    } catch (e) { setErr(e.message) }
  }

  const cancelar = async () => {
    try { setProg(await post('datagen_cancelar', { file, job })) } catch (e) { setErr(e.message) }
    clearInterval(timer.current)
  }

  const url = (a) => `${ORQUESTADOR_URL}/datagen_descargar?file=${encodeURIComponent(file)}&job=${job}&archivo=${encodeURIComponent(a)}`
  const lbl = { display: 'flex', flexDirection: 'column', gap: 2, color: t.muted }

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="datagen-t"
      style={{ position: 'fixed', inset: 0, background: '#000a', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 70 }}>
      <div style={{ width: 'min(1000px, 96vw)', maxHeight: '92vh', minHeight: 0, display: 'flex', flexDirection: 'column',
        background: t.bg || '#0a1628', color: t.text, border: `1px solid ${t.border}`, borderRadius: 10, fontSize: 12 }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '12px 14px 8px' }}>
          <h3 id="datagen-t" style={{ margin: 0, fontSize: 15 }}>🧬 Generar con tipos · <code>{entrada.ruta}</code></h3>
          <button style={{ ...btn(false), marginLeft: 'auto' }} onClick={onClose} disabled={activo}>✕ Cerrar</button>
        </div>
        <div style={{ flex: '1 1 0', minHeight: 0, overflow: 'auto', padding: '0 14px 14px', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ color: t.muted }}>
            Defina el tipo y la longitud de cada columna (varchar/char, int(n), decimal(p,s), fechas con formato…). La generación corre en un
            proceso aparte, admite hasta {maxFilas.toLocaleString('es')} filas y escribe en <code>output/datagen/</code>.
            No se aplica el filtrado 80 % ni las filas HDR/TRL del sintético simple; sí se respetan las claves de join y los datos personales enmascarados del plan.
          </div>
          {err && <div style={{ color: '#f87171' }}>✖ {err}</div>}
          <div style={{ overflowX: 'auto' }}>
            <table style={{ borderCollapse: 'collapse', width: '100%' }}>
              <thead><tr style={{ color: t.muted, textAlign: 'left' }}>
                <th>Columna</th><th>Tipo</th><th>Longitud / dígitos</th><th>Precisión</th><th>Escala</th><th>Formato fecha</th><th>Con signo</th></tr></thead>
              <tbody>
                {cols.map((c, i) => (
                  <tr key={i}>
                    <td><input style={{ ...input, width: 150 }} value={c.name} disabled={activo} onChange={e => set(i, 'name', e.target.value)} /></td>
                    <td><select style={input} value={c.base} disabled={activo} onChange={e => {
                      const b = e.target.value
                      setCols(cs => cs.map((x, j) => (j === i ? { ...x, base: b,
                        len: CON_LONGITUD.includes(b) ? (x.len || DEF_LONG[b]) : '',
                        prec: b === 'decimal' ? (x.prec || 18) : '', esc: b === 'decimal' ? (x.esc === '' ? 2 : x.esc) : '' } : x)))
                    }}>{TIPOS.map(x => <option key={x}>{x}</option>)}</select></td>
                    <td>{CON_LONGITUD.includes(c.base) && <input type="number" min={1} max={c.base === 'int' || c.base === 'bigint' ? 18 : 4000}
                      style={{ ...input, width: 80 }} value={c.len} disabled={activo} onChange={e => set(i, 'len', e.target.value)} />}</td>
                    <td>{c.base === 'decimal' && <input type="number" min={1} max={38} style={{ ...input, width: 64 }} value={c.prec}
                      disabled={activo} onChange={e => set(i, 'prec', e.target.value)} />}</td>
                    <td>{c.base === 'decimal' && <input type="number" min={0} max={38} style={{ ...input, width: 64 }} value={c.esc}
                      disabled={activo} onChange={e => set(i, 'esc', e.target.value)} />}</td>
                    <td>{(c.base === 'date' || c.base === 'timestamp') && <input style={{ ...input, width: 170 }} value={c.formato}
                      placeholder={c.base === 'date' ? 'YYYY-MM-DD' : 'YYYY-MM-DD HH:MI:SS'} disabled={activo} onChange={e => set(i, 'formato', e.target.value)} />}</td>
                    <td>{['int', 'bigint', 'decimal'].includes(c.base) && <input type="checkbox" checked={c.signo} disabled={activo}
                      onChange={e => set(i, 'signo', e.target.checked)} />}</td>
                  </tr>))}
              </tbody>
            </table>
          </div>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
            <button style={btn(false)} disabled={activo || cols.length >= (lim?.limites?.max_columnas || 500)}
              onClick={() => setCols(cs => [...cs, filaDe({ name: `col${cs.length + 1}`, type: 'varchar(50)' })])}>＋ Columna</button>
            <button style={btn(false)} disabled={activo || cols.length < 2} onClick={() => setCols(cs => cs.slice(0, -1))}>－ Quitar última</button>
            <label style={lbl}>Filas <input type="number" min={1} max={maxFilas} value={filas} disabled={activo} style={{ ...input, width: 120 }}
              onChange={e => setFilas(e.target.value)} /></label>
            <label style={lbl}>Semilla <input type="number" value={seed} disabled={activo} style={{ ...input, width: 90 }}
              onChange={e => setSeed(e.target.value)} /></label>
            <label style={lbl}>Nombre de archivo <input value={nombre} disabled={activo} style={{ ...input, width: 160 }}
              onChange={e => setNombre(e.target.value)} /></label>
          </div>
          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
            <b>Formatos:</b>
            {FORMATOS.map(f => (
              <label key={f.id}><input type="checkbox" checked={!!fmts[f.id]} disabled={activo}
                onChange={e => setFmts(s => ({ ...s, [f.id]: e.target.checked }))} /> {f.label}</label>))}
          </div>
          {fmts.csv && <label style={{ ...lbl, flexDirection: 'row', alignItems: 'center', gap: 6 }}>Delimitador CSV
            <select style={input} value={opc.delimitador} disabled={activo} onChange={e => setOpc(o => ({ ...o, delimitador: e.target.value }))}>
              <option value=",">coma (,)</option><option value=";">punto y coma (;)</option></select></label>}
          {fmts.ancho_fijo && (
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
              <label style={lbl}>Terminador de registro
                <select style={input} value={opc.terminador} disabled={activo} onChange={e => setOpc(o => ({ ...o, terminador: e.target.value }))}>
                  <option value="lf">salto de línea (LF)</option><option value="crlf">CRLF</option><option value="ninguno">ninguno (estilo mainframe)</option></select></label>
              <label style={lbl}>Relleno numérico
                <select style={input} value={opc.relleno_num} disabled={activo} onChange={e => setOpc(o => ({ ...o, relleno_num: e.target.value }))}>
                  <option value="cero">ceros a la izquierda</option><option value="espacio">espacios a la izquierda</option></select></label>
              <label style={lbl}>Punto decimal
                <select style={input} value={opc.punto_decimal} disabled={activo} onChange={e => setOpc(o => ({ ...o, punto_decimal: e.target.value }))}>
                  <option value="implicito">implícito (COBOL V)</option><option value="explicito">explícito (.)</option></select></label>
            </div>)}
          <ul style={{ margin: 0, paddingLeft: 18, color: t.muted, display: 'flex', flexDirection: 'column', gap: 2 }}>
            {fmts.xlsx && <li>Excel admite 1.048.576 filas por hoja: con más filas el libro se divide en hojas (Datos_1, Datos_2…, con encabezado en cada una).
              Límite de Excel en este portal: {(lim?.limites?.max_filas_xlsx || 5000000).toLocaleString('es')} filas; por encima use CSV o Parquet.</li>}
            {fmts.parquet && <li>En Parquet, varchar/char se guardan como texto; la longitud declarada queda en los metadatos del campo y en el archivo <code>.schema.json</code>.</li>}
            {fmts.ancho_fijo && <li>Ancho fijo: ASCII, texto a la izquierda con espacios, números a la derecha (ceros o espacios), sin delimitadores ni comillas.
              Se descargan también el layout <code>.dml</code> (Ab Initio; la sintaxis decimal(p,s) está sin verificar) y el copybook <code>.cpy</code>.</li>}
            <li>Los tipos y longitudes declarados se respetan siempre: ningún valor excede su longitud o precisión.</li>
          </ul>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <button style={btn(true)} disabled={activo || !elegidos.length || !cols.length || !lim} onClick={generar}>🧬 Generar</button>
            {activo && <button style={btn(false)} onClick={cancelar}>⛔ Cancelar</button>}
          </div>
          {prog && (
            <div style={{ border: `1px solid ${t.border}`, borderRadius: 8, padding: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
              <div style={{ height: 10, background: t.border, borderRadius: 5, overflow: 'hidden' }}>
                <div style={{ width: `${prog.pct || 0}%`, height: '100%', background: prog.estado === 'error' ? '#ef4444' : '#22c55e', transition: 'width .3s' }} />
              </div>
              <div>
                <b>{prog.estado}</b> · {(prog.filas || 0).toLocaleString('es')} / {(prog.filas_total || 0).toLocaleString('es')} filas ({prog.pct || 0} %)
                · {prog.seg || 0} s · {mb(prog.bytes || 0)}
              </div>
              {prog.mensaje && prog.estado !== 'completado' && <div style={{ color: prog.estado === 'error' ? '#f87171' : t.muted }}>{prog.mensaje}</div>}
              {prog.estado === 'completado' && (
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                  {(prog.archivos_info || []).map(a => (
                    <a key={a.nombre} href={url(a.nombre)} download={a.nombre} style={{ color: '#38bdf8' }}>⬇ {a.nombre} ({mb(a.bytes)})</a>))}
                </div>)}
            </div>)}
        </div>
      </div>
    </div>
  )
}

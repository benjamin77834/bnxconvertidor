import { useState, useCallback, useRef, useEffect } from 'react'
import FileUpload from './components/FileUpload'
import DagViewer from './components/DagViewer'
import MetricsPage from './components/MetricsPage'
import DesignerPage from './components/DesignerPage'
import OcrPage from './components/OcrPage'
import BankingModelPage from './components/BankingModelPage'
import GovernancePage from './components/GovernancePage'
import ArchitecturePage from './components/ArchitecturePage'
import ExecutivePage from './components/ExecutivePage'
import RoadmapPage from './components/RoadmapPage'
import HistoryPage from './components/HistoryPage'
import PipelinePage from './components/PipelinePage'
import GraphLibrary from './components/GraphLibrary'
import GrafosPage from './components/GrafosPage'
import OrquestadorPage from './components/OrquestadorPage'
import MigracionGrafosPage from './components/MigracionGrafosPage'
import PresentacionPage from './components/PresentacionPage'
import MonitorPage from './components/MonitorPage'
import BankLibsPage from './components/BankLibsPage'
import EmulatorPage from './components/EmulatorPage'
import ModelFrameworkPage from './components/ModelFrameworkPage'
import QualityPage from './components/QualityPage'
import DataQualityPage from './components/DataQualityPage'
import CodeQualityPanel from './components/CodeQualityPanel'
import DataGenPage from './components/DataGenPage'
import DataSourcePanel from './components/DataSourcePanel'
import CostEstimateCard from './components/CostEstimateCard'
import Py2SparkPage from './components/Py2SparkPage'
import MLOpsFrameworkPage from './components/MLOpsFrameworkPage'
import MLOpsPackagePage from './components/MLOpsPackagePage'
import MLOpsEmulatorPage from './components/MLOpsEmulatorPage'
import { metricsFromResult } from './costEstimator'
import { COMPILE_URL } from './config'

// ── Themes ──────────────────────────────────────────────────
const dark = {
  bg: '#0a1628', sidebar: '#0f1f3d', header: '#122448',
  card: '#152a52', border: '#1e3a6e', text: '#e8edf5',
  muted: '#8fa3c4', dim: '#5a7399', codeBg: '#081220',
  accent: '#1a73e8', accentBg: '#1a73e820', accentBorder: '#1a73e840',
  flowBg: '#0f1f3d',
}
const light = {
  bg: '#f5f0e8', sidebar: '#fdf6e3', header: '#2E7D32',
  card: '#ffffff', border: '#4CAF50', text: '#1a1a1a',
  muted: '#2d4a2e', dim: '#5a7a5c', codeBg: '#f9f9f5',
  accent: '#1B5E20', accentBg: '#1B5E2018', accentBorder: '#1B5E2030',
  flowBg: '#f5f0e8', headerText: '#ffffff',
}

const LEGEND = [
  { type: 'SOURCE',      color: '#22c55e', desc: 'Lectura de datos desde S3, DB o archivos (Scan)' },
  { type: 'TRANSFORM',   color: '#6366f1', desc: 'SELECT, WHERE, GROUP BY (Reformat/Rollup)' },
  { type: 'ROLLUP',      color: '#7c3aed', desc: 'Agrupación y agregaciones (SUM, COUNT, AVG, MAX)' },
  { type: 'JOIN',        color: '#f59e0b', desc: 'Combina dos o más datasets por una key' },
  { type: 'DEDUP',       color: '#06b6d4', desc: 'Elimina registros duplicados por key (Dedup Sort)' },
  { type: 'NORMALIZE',   color: '#a855f7', desc: 'Expande un registro en múltiples filas' },
  { type: 'LOOKUP',      color: '#ec4899', desc: 'Enriquece con tabla de referencia (broadcast)' },
  { type: 'CONCATENATE', color: '#14b8a6', desc: 'Une datasets sin key (unionByName)' },
  { type: 'GATHER',      color: '#8b5cf6', desc: 'Merge múltiples streams en uno' },
  { type: 'PARTITION',   color: '#f97316', desc: 'Reparticiona por key a N particiones' },
  { type: 'FILTER',      color: '#eab308', desc: 'Filtra con puerto de rechazo (2 salidas)' },
  { type: 'SINK',        color: '#ef4444', desc: 'Escritura final a S3, DB o Kafka' },
]

// ── Helpers ─────────────────────────────────────────────────
function download(content, filename, mime = 'text/plain') {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = filename; a.click()
  URL.revokeObjectURL(url)
}

export default function App() {
  const [files, setFiles]       = useState({ mp: [], xfr: [], dml: [] })
  // Codigo PySpark generado por Py->Spark (py2spark). Cuando tiene valor, Data
  // Redactada opera en "modo py2spark" (usa este codigo en vez de un grafo .mp).
  // Se declara ANTES de setResult para poder LIMPIARLO cuando llega un resultado
  // de compilacion de grafo: asi compilar un grafo "gana" sobre un py2spark
  // previo y Data Redactada vuelve a trabajar con el grafo (antes quedaba
  // pegado en modo py2spark y el grafo no funcionaba).
  const [py2sparkCode, setPy2sparkCode] = useState('')
  // Python ORIGINAL de py2spark: se envia al runtest para reconvertir fresco en
  // el servidor (evita ejecutar PySpark viejo cacheado).
  const [py2sparkSource, setPy2sparkSource] = useState('')
  // Pasos que el generador del Framework MLOps v2 manda al Emulador MLOps
  // ("Emular estas fuentes"). [{id,name,code}]. Se consume al abrir el emulador.
  const [mlopsEmuSteps, setMlopsEmuSteps] = useState(null)
  // Defensa frontend: trunca nodes/edges de un result a 500 para no colgar la
  // vista. Aplica al leer de localStorage (grafos viejos guardados ANTES del
  // truncado de backend) y a cualquier result entrante. NUNCA toca `code`.
  const GUI_NODE_LIMIT = 500
  const capResult = (r) => {
    if (!r || !Array.isArray(r.nodes)) return r
    const total = r.nodes.length
    if (r.nodes_truncated || total <= GUI_NODE_LIMIT) return r
    const kept = r.nodes.slice(0, GUI_NODE_LIMIT)
    const keptIds = new Set(kept.map(n => n.id))
    const keptEdges = (r.edges || []).filter(e => keptIds.has(e.from) && keptIds.has(e.to))
    return {
      ...r, nodes: kept, edges: keptEdges,
      nodes_truncated: true, total_nodes: total, total_edges: (r.edges || []).length,
    }
  }

  // result persiste en localStorage para que el codigo compilado sobreviva a
  // recargas de pagina (asi Data Redactada / Pipeline no pierden el codigo).
  const [result, _setResult]    = useState(() => {
    try {
      const saved = localStorage.getItem('bnx_last_result')
      if (!saved) return null
      const parsed = JSON.parse(saved)
      // NO restaurar resultados del modo DIRECTO (COBOL/ALGOL grande): su code
      // puede haberse guardado truncado por la cuota de localStorage y
      // reaparecer "vacio"/parcial al recargar, confundiendo. Esos se regeneran
      // convirtiendo de nuevo. Solo restauramos grafos normales.
      if (parsed && (parsed.mode === 'direct' || parsed._code_persist_truncated)) {
        localStorage.removeItem('bnx_last_result')
        return null
      }
      return capResult(parsed)
    } catch { return null }
  })
  const setResult = (raw) => {
    const val = capResult(raw)   // recorta nodos gigantes antes de dibujar/guardar
    // Decidir "Solo código" de forma SINCRONA (antes de renderizar). Si el grafo
    // es grande (truncado, > umbral de dibujo, o conversion COBOL/ALGOL), forzar
    // codeOnly YA: si lo dejamos a un useEffect posterior, el primer render monta
    // ReactFlow con cientos de nodos y cuelga el navegador (pantalla en blanco).
    try {
      const n = val?.nodes_truncated ? val.total_nodes : (val?.nodes?.length || 0)
      const esLegacy = Boolean(val?.generated_mp)
      if (val?.code && (val?.nodes_truncated || n > DAG_RENDER_LIMIT || esLegacy)) {
        _setCodeOnly(true)
        try { localStorage.setItem('bnx_code_only', '1') } catch { /* ignore */ }
      }
    } catch { /* ignore */ }
    _setResult(val)
    // Nuevo resultado: resetear el "forzar DAG" (grafos grandes no se pintan solos).
    setForceDag(false)
    // Un resultado de grafo con codigo desactiva el modo py2spark (fuente activa
    // = la ultima accion del usuario: compilar un grafo).
    if (val && val.code) setPy2sparkCode('')
    try {
      if (val && val.code) {
        // Persistir en localStorage, PERO no un codigo gigante: si el code pesa
        // mucho (modo directo COBOL/ALGOL ~1-2 MB) revienta la cuota (~5 MB) y
        // al restaurar queda un result corrupto/vacio (parecia "2 funciones").
        // Para esos, guardamos una version LIGERA sin el code completo; el
        // codigo se vuelve a pedir del server (code_page_url / descarga).
        const LS_CODE_LIMIT = 300000  // ~300 KB
        let toSave = val
        if ((val.code || '').length > LS_CODE_LIMIT || val.mode === 'direct') {
          toSave = { ...val, code: (val.code || '').slice(0, LS_CODE_LIMIT),
                     _code_persist_truncated: true }
        }
        try {
          localStorage.setItem('bnx_last_result', JSON.stringify(toSave))
        } catch {
          // Aun asi no cupo: no dejar un resultado viejo que confunda.
          localStorage.removeItem('bnx_last_result')
        }
      } else if (!val) {
        localStorage.removeItem('bnx_last_result')
      }
    } catch { /* localStorage no disponible: ignorar */ }
  }
  const [loading, setLoading]   = useState(false)
  const [codeOpen, setCodeOpen] = useState(false)
  const [isDark, setIsDark]     = useState(true)
  const [target, _setTarget]    = useState(() => {
    try { return localStorage.getItem('bnx_last_target') || 'glue' } catch { return 'glue' }
  })
  const setTarget = (val) => {
    _setTarget(val)
    try { localStorage.setItem('bnx_last_target', val) } catch { /* ignore */ }
  }
  const [page, setPage]         = useState('compiler')
  const [menuOpen, setMenuOpen] = useState(false)  // menú hamburguesa de secciones
  const [expandedPanel, setExpandedPanel] = useState(null)  // 'code' | 'dag' | 'editor-mp' | 'editor-xfr' | 'editor-pset' | null
  // Grafos MUY grandes (COBOL/ALGOL productivos: 1000+ nodos) congelan ReactFlow.
  // Por defecto NO los renderizamos; el usuario puede forzarlo bajo su riesgo.
  const [forceDag, setForceDag] = useState(false)
  const DAG_RENDER_LIMIT = 300  // umbral de nodos para render automatico del DAG
  // Modo "Solo código": oculta por completo el area del DAG (los chips de nodos
  // que tapan la pantalla en grafos grandes) y deja el codigo a pantalla completa.
  // Persiste para que el usuario no tenga que reactivarlo en cada compilacion.
  const [codeOnly, _setCodeOnly] = useState(() => {
    try {
      if (localStorage.getItem('bnx_code_only') === '1') return true
      // Si el result RESTAURADO de localStorage es un grafo grande, arrancar en
      // "Solo código" para no montar ReactFlow al abrir (pantalla en blanco).
      const saved = localStorage.getItem('bnx_last_result')
      if (saved) {
        const r = JSON.parse(saved)
        const n = r?.nodes_truncated ? r.total_nodes : (r?.nodes?.length || 0)
        if (r?.code && (r?.nodes_truncated || n > 300 || r?.generated_mp)) return true
      }
      return false
    } catch { return false }
  })
  const setCodeOnly = (v) => {
    _setCodeOnly(v)
    try { localStorage.setItem('bnx_code_only', v ? '1' : '0') } catch { /* ignore */ }
  }

  // Mostrar/ocultar la descripcion del grafo (toggle como "Solo código").
  // Persiste la preferencia. Por defecto ENCENDIDA (se muestra la descripcion).
  const [showDescription, _setShowDescription] = useState(() => {
    try { return localStorage.getItem('bnx_show_description') !== '0' } catch { return true }
  })
  const setShowDescription = (v) => {
    _setShowDescription(v)
    try { localStorage.setItem('bnx_show_description', v ? '1' : '0') } catch { /* ignore */ }
  }

  // Cerrar fullscreen con Escape
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') { setExpandedPanel(null); setMenuOpen(false) }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [])

  // Si el grafo compilado es GRANDE (truncado o > DAG_RENDER_LIMIT nodos),
  // activar "Solo código" ANTES de que se dibuje nada grafico, para que los
  // chips de nodos no tapen la pantalla. El usuario puede desactivarlo luego
  // con el boton. Solo se fuerza para grafos grandes; los pequenos quedan como
  // esten (respeta la preferencia guardada).
  useEffect(() => {
    const n = result?.nodes_truncated ? result.total_nodes : (result?.nodes?.length || 0)
    // Grafo grande (truncado o > umbral) O conversion COBOL/ALGOL (viene con
    // generated_mp y suele ser codigo largo): abrir en "Solo código" para que
    // los chips de nodos no metan ruido. El usuario puede desactivar el toggle.
    const esLegacy = Boolean(result?.generated_mp)
    if (result?.code && (result?.nodes_truncated || n > DAG_RENDER_LIMIT || esLegacy)) {
      setCodeOnly(true)
      setCodeOpen(true)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [result])
  const dagRef                  = useRef(null)
  const cobolRef                = useRef(null)
  const algolRef                = useRef(null)
  const autoRef                 = useRef(null)
  const planRef                 = useRef(null)
  const psetRef                 = useRef(null)
  const [psetFile, setPsetFile] = useState(null)
  const [planXfrFile, setPlanXfrFile] = useState(null)
  const planXfrRef              = useRef(null)
  const [mpFiles, setMpFiles]   = useState([])
  const mpFilesRef              = useRef(null)
  const mpFilesData             = useRef([])  // Persist mp files across re-renders
  const refactorRef             = useRef(null)
  const [refactorResult, setRefactorResult] = useState(null)
  const [optimizeResult, setOptimizeResult] = useState(null)
  const [optimizing, setOptimizing] = useState(false)
  const [optimizeFullscreen, setOptimizeFullscreen] = useState(false)
  const [showEditor, setShowEditor] = useState(false)
  const [editorTab, setEditorTab] = useState('mp')
  // Los editores persisten en localStorage para que Data Redactada tenga el
  // grafo (.mp/.xfr) aun despues de recargar la pagina.
  const _lsGet = (k) => { try { return localStorage.getItem(k) || '' } catch { return '' } }
  const _lsSet = (k, v) => { try { if (v) localStorage.setItem(k, v); else localStorage.removeItem(k) } catch { /* ignore */ } }
  const [editorMp, _setEditorMp] = useState(() => _lsGet('bnx_editor_mp'))
  const [editorXfr, _setEditorXfr] = useState(() => _lsGet('bnx_editor_xfr'))
  const [editorPset, _setEditorPset] = useState(() => _lsGet('bnx_editor_pset'))
  const setEditorMp = (v) => { _setEditorMp(v); _lsSet('bnx_editor_mp', v) }
  const setEditorXfr = (v) => { _setEditorXfr(v); _lsSet('bnx_editor_xfr', v) }
  const setEditorPset = (v) => { _setEditorPset(v); _lsSet('bnx_editor_pset', v) }

  const t = isDark ? dark : light

  // Grafo "enorme": COBOL/ALGOL o grafos de miles de nodos. Para estos NO se
  // dibuja el DAG (ReactFlow con cientos/miles de nodos congela el navegador —
  // pantalla en blanco) y se muestra SOLO el código. Es determinista: no depende
  // del toggle "Solo código". Un grafo asi es ilegible como diagrama de todos
  // modos; el valor esta en el codigo generado (visible y descargable).
  // "Enorme" = por TAMAÑO real, no por ser COBOL/ALGOL. Un COBOL chico debe
  // mostrar su DAG normal; solo los gigantes (miles de nodos o código pesado
  // que satura el navegador) pasan a la vista tipo terminal + descarga total.
  const HUGE_CODE_BYTES = 80_000  // ~2000 líneas: a partir de aquí el <pre> sufre
  const isHugeGraph = Boolean(
    result && result.code && (
      result.mode === 'direct' ||       // traducción directa: no hay grafo que dibujar
      result.nodes_truncated ||
      (Array.isArray(result.nodes) && result.nodes.length > DAG_RENDER_LIMIT) ||
      result.code_truncated ||
      (typeof result.code_full_bytes === 'number' && result.code_full_bytes > HUGE_CODE_BYTES)
    )
  )

  // Debug: track mpFiles state changes
  console.log('RENDER - target:', target, 'mpFiles:', mpFiles.length, mpFiles.map(f => f.name))

  const [compileTime, setCompileTime] = useState(null)

  // Limpiar TODO el estado del Compiler para empezar con otro grafo: resultado
  // compilado, editores (.mp/.xfr/.pset), archivos subidos y resultados de
  // optimizar/refactor. Tambien borra las claves de localStorage para que no
  // reaparezca el grafo anterior al recargar.
  const clearCompiler = () => {
    setResult(null)              // borra bnx_last_result (via setResult)
    setEditorMp('')              // borra bnx_editor_mp (via setEditorMp)
    setEditorXfr('')             // borra bnx_editor_xfr
    setEditorPset('')            // borra bnx_editor_pset
    setOptimizeResult(null)
    setRefactorResult(null)
    setCompileTime(null)
    setCodeOpen(false)
    setFiles({ mp: [], xfr: [], dml: [] })
    setMpFiles([])
    mpFilesData.current = []
    setPsetFile(null)
    setPlanXfrFile(null)
    // Limpiar inputs de archivo (para poder re-subir el mismo nombre).
    ;[cobolRef, algolRef, autoRef, planRef, psetRef, planXfrRef, mpFilesRef, refactorRef].forEach(r => {
      if (r && r.current) { try { r.current.value = '' } catch { /* ignore */ } }
    })
    // Barrido total de estado persistido (mata cualquier resultado fantasma de
    // conversiones viejas que reaparecia al recargar).
    try {
      Object.keys(localStorage).forEach(k => {
        if (k.startsWith('bnx_')) localStorage.removeItem(k)
      })
    } catch { /* ignore */ }
  }

  const compile = async (selected) => {
    setLoading(true)
    const startTime = Date.now()
    const form = new FormData()
    form.append('mp', selected.mp)
    // Guardar el contenido del .mp en el editor para que Data Redactada lo tenga
    // (aunque se haya compilado subiendo archivos, no pegando en el editor).
    try {
      if (selected.mp && typeof selected.mp.text === 'function') {
        selected.mp.text().then(txt => setEditorMp(txt)).catch(() => {})
      }
    } catch { /* ignore */ }
    // Handle multiple .xfr files — concatenate them into one
    if (selected.allXfr && Array.isArray(selected.xfr) && selected.xfr.length > 0) {
      // Read all xfr files and concatenate
      const xfrContents = []
      for (const f of selected.xfr) {
        const text = await f.text()
        xfrContents.push(`# === ${f.name} ===\n${text}`)
      }
      const combined = xfrContents.join('\n\n')
      form.append('xfr', new File([combined], 'combined.xfr'))
      setEditorXfr(combined)
    } else if (selected.xfr && !Array.isArray(selected.xfr)) {
      form.append('xfr', selected.xfr)
      try {
        if (typeof selected.xfr.text === 'function') {
          selected.xfr.text().then(txt => setEditorXfr(txt)).catch(() => {})
        }
      } catch { /* ignore */ }
    }
    // Handle multiple .dml files — concatenate them with the same "# ===" marker
    // that parse_dml understands (mismo mecanismo que los .xfr).
    if (selected.allDml && Array.isArray(selected.dml) && selected.dml.length > 0) {
      const dmlContents = []
      for (const f of selected.dml) {
        const text = await f.text()
        dmlContents.push(`# === ${f.name} ===\n${text}`)
      }
      form.append('dml', new File([dmlContents.join('\n\n')], 'combined.dml'))
    } else if (selected.dml && !Array.isArray(selected.dml)) {
      form.append('dml', selected.dml)
    }
    if (selected.pset) form.append('pset', selected.pset)
    form.append('target', target)
    try {
      const res = await fetch(COMPILE_URL, { method: 'POST', body: form })
      const data = await res.json()
      setCompileTime(Date.now() - startTime)
      setResult(data)
      if (data.code) setCodeOpen(true)
    } catch (e) {
      setCompileTime(Date.now() - startTime)
      setResult({ errors: [`Network error: ${e.message}`], warnings: [], nodes: [], edges: [] })
    } finally { setLoading(false) }
  }

  const downloadCode = useCallback(() => {
    // Si el codigo se trunco para la vista (grafos gigantes), descargar el
    // COMPLETO del servidor por su URL con token; si no, el que ya tenemos.
    if (result?.code_truncated && result?.code_download_url) {
      const base = COMPILE_URL.replace('/compile', '')
      const a = document.createElement('a')
      a.href = base + result.code_download_url
      a.download = target === 'spark' ? 'pyspark_job.py' : target === 'flink' ? 'flink_job.py' : 'glue_job.py'
      document.body.appendChild(a); a.click(); document.body.removeChild(a)
      return
    }
    if (result?.code) download(result.code, target === 'spark' ? 'pyspark_job.py' : target === 'flink' ? 'flink_job.py' : 'glue_job.py')
  }, [result, target])

  // Descarga del PAQUETE COMPLETO ("todo el software"): job PySpark entero +
  // harness de prueba + datos de entrada/salida + README, en un solo ZIP. Para
  // COBOL/ALGOL enormes mandamos el fuente del editor al backend, que regenera
  // el grafo COMPLETO (sin el truncado de la vista) y arma el bundle.
  const [bundleState, setBundleState] = useState('idle') // idle | preparing | error
  const downloadBundle = useCallback(async () => {
    const base = COMPILE_URL.replace('/compile', '')
    const lang = (result?.detected_language || detectEditorLanguage(editorMp) || '').toLowerCase()
    try {
      setBundleState('preparing')
      // Cuerpo: si el editor trae COBOL/ALGOL, lo mandamos como tal (el backend
      // lo convierte entero). Si no, mandamos mp/xfr para un grafo normal.
      // MODO PYTHON PURO: bundle ligero (main.py + app.py + README + data/) via
      // /pure/bundle, usando el source_token (el backend tiene el fuente completo).
      if (result?.transpile_mode === 'pure') {
        const res = await fetch(base + '/pure/bundle', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            source_token: result?.source_token || undefined,
            source: editorMp || undefined,
            lang: result?.detected_language || lang || 'cobol',
          }),
        })
        if (!res.ok) throw new Error(`Error ${res.status}`)
        const blob = await res.blob()
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `bnx_${(result?.detected_language || 'cobol')}_pure_job.zip`
        document.body.appendChild(a); a.click(); document.body.removeChild(a)
        URL.revokeObjectURL(url)
        setBundleState('idle')
        return
      }

      // MODO PYSPARK: bundle completo (job + harness + datos) via /export/bundle.
      const body = { target: 'spark', prepare: true }
      if (lang === 'cobol') body.cobol = editorMp
      else if (lang === 'algol') body.algol = editorMp
      else { body.mp = editorMp; if (editorXfr?.trim()) body.xfr = editorXfr }

      const res = await fetch(base + '/export/bundle', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = await res.json()
      if (!res.ok || !data.ok || !data.download_url) {
        throw new Error(data.error || `Error ${res.status}`)
      }
      // Descarga nativa por GET (streaming): no carga el ZIP en memoria.
      const a = document.createElement('a')
      a.href = base + data.download_url
      a.download = data.filename || 'bnx_export.zip'
      document.body.appendChild(a); a.click(); document.body.removeChild(a)
      setBundleState('idle')
    } catch (e) {
      console.error('bundle error', e)
      setBundleState('error')
      setTimeout(() => setBundleState('idle'), 4000)
    }
  }, [result, editorMp, editorXfr])

  // Prueba del PYTHON PURO transaccional: genera lookups + mensajes sinteticos
  // y ejecuta procesa_entidad, mostrando el reporte (cuantos corrieron, errores).
  const [txTest, setTxTest] = useState(null)  // null | 'running' | reporte
  const runTransactionalTest = useCallback(async () => {
    const base = COMPILE_URL.replace('/compile', '')
    const lang = (result?.detected_language || detectEditorLanguage(editorMp) || 'cobol').toLowerCase()
    try {
      setTxTest('running')
      const res = await fetch(base + '/transactional/test', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        // Preferir source_token (el backend tiene el fuente completo); si no,
        // el editor. Asi funciona aunque el COBOL no este en el editor.
        body: JSON.stringify({
          source_token: result?.source_token || undefined,
          source: editorMp || undefined,
          lang, num_messages: 3, timeout: 60,
        }),
      })
      const data = await res.json()
      setTxTest(data)
    } catch (e) {
      setTxTest({ ok: false, error: e.message })
    }
  }, [result, editorMp])

  // Paginacion del codigo COMPLETO (cuando es enorme y la vista inicial solo
  // trae el inicio). Pide /code/page?token=...&page=N y muestra esa pagina.
  const [codePage, setCodePage] = useState(null)   // { page, pages, code, start } | null
  const [codePageLoading, setCodePageLoading] = useState(false)
  const fetchCodePage = useCallback(async (page) => {
    if (!result?.code_page_url) return
    const base = COMPILE_URL.replace('/compile', '')
    try {
      setCodePageLoading(true)
      const res = await fetch(`${base}${result.code_page_url}&page=${page}&size=2000`)
      const data = await res.json()
      if (data.code != null) setCodePage(data)
    } catch (e) {
      console.error('code page error', e)
    } finally {
      setCodePageLoading(false)
    }
  }, [result])
  // Al cambiar de resultado, resetear la paginacion.
  useEffect(() => { setCodePage(null) }, [result])

  const downloadReport = useCallback(() => {
    if (!result) return
    const counts = {}
    result.nodes.forEach(n => { counts[n.type] = (counts[n.type] || 0) + 1 })
    const acc = result.accuracy || {}

    let report = `BNX CONVERTIDOR - COMPILATION REPORT\n`
    report += `${'='.repeat(50)}\n`
    report += `Generated: ${new Date().toISOString()}\n`
    report += `Target: ${target.toUpperCase()}\n\n`

    report += `GRAPH SUMMARY\n${'-'.repeat(30)}\n`
    report += `Total Nodes: ${result.nodes.length}\n`
    report += `Total Edges: ${result.edges.length}\n`
    report += `Subgraphs: ${result.subgraphs?.length || 0}\n\n`

    report += `NODES BY TYPE\n${'-'.repeat(30)}\n`
    Object.entries(counts).forEach(([type, count]) => {
      report += `  ${type}: ${count}\n`
    })

    report += `\nACCURACY\n${'-'.repeat(30)}\n`
    report += `  Overall: ${acc.overall_accuracy || 0}%\n`
    report += `  Nodes: ${acc.resolved_nodes || 0}/${acc.total_nodes || 0} (${acc.node_accuracy || 0}%)\n`
    report += `  Edges: ${acc.resolved_edges || 0}/${acc.total_edges || 0} (${acc.edge_accuracy || 0}%)\n`
    report += `  Transforms: ${acc.resolved_transforms || 0}/${acc.total_transforms || 0} (${acc.transform_accuracy || 0}%)\n`
    report += `  Joins: ${acc.resolved_joins || 0}/${acc.total_joins || 0} (${acc.join_accuracy || 0}%)\n`

    if (result.warnings?.length) {
      report += `\nWARNINGS (${result.warnings.length})\n${'-'.repeat(30)}\n`
      result.warnings.forEach(w => { report += `  ${w}\n` })
    }
    if (result.errors?.length) {
      report += `\nERRORS (${result.errors.length})\n${'-'.repeat(30)}\n`
      result.errors.forEach(e => { report += `  ${e}\n` })
    }

    report += `\nEXECUTION ORDER\n${'-'.repeat(30)}\n`
    result.nodes.forEach((n, i) => {
      const rule = n.rule || {}
      let detail = ''
      if (rule.select && rule.select !== '*') detail += ` SELECT ${rule.select}`
      if (rule.where) detail += ` WHERE ${rule.where}`
      if (rule.group_by) detail += ` GROUP BY ${Array.isArray(rule.group_by) ? rule.group_by.join(', ') : rule.group_by}`
      if (rule.join_key) detail += ` JOIN ON ${rule.join_key} (${rule.join_type || 'inner'})`
      if (rule.dedup_keys) detail += ` DEDUP BY ${rule.dedup_keys.join(', ')}`
      if (rule.explode_col) detail += ` EXPLODE ${rule.explode_col}`
      if (rule.split_col) detail += ` SPLIT ${rule.split_col}`
      if (rule.lookup_key) detail += ` LOOKUP ON ${rule.lookup_key}`
      report += `  ${i + 1}. ${n.name} (${n.type})${n.subgraph ? ` [${n.subgraph}]` : ''}${detail}\n`
      if (n.parents?.length) report += `     ← ${n.parents.join(', ')}\n`
    })

    if (result.code) {
      report += `\n${'='.repeat(50)}\nGENERATED CODE\n${'='.repeat(50)}\n\n`
      report += result.code
    }

    if (result.generated_mp) {
      report += `\n${'='.repeat(50)}\nGENERATED .MP\n${'='.repeat(50)}\n\n`
      report += result.generated_mp
    }
    if (result.generated_xfr) {
      report += `\n${'='.repeat(50)}\nGENERATED .XFR\n${'='.repeat(50)}\n\n`
      report += result.generated_xfr
    }
    if (result.generated_dml) {
      report += `\n${'='.repeat(50)}\nGENERATED .DML\n${'='.repeat(50)}\n\n`
      report += result.generated_dml
    }

    download(report, 'bnx_report.txt')
  }, [result, target])

  const compileCobol = async (file) => {
    setLoading(true)
    const form = new FormData()
    form.append('cobol', file)
    form.append('target', target)
    try {
      const res = await fetch(COMPILE_URL.replace('/compile', '/cobol'), { method: 'POST', body: form })
      const data = await res.json()
      setResult(data)
      if (data.code) setCodeOpen(true)
    } catch (e) {
      setResult({ errors: [`Network error: ${e.message}`], warnings: [], nodes: [], edges: [] })
    } finally { setLoading(false) }
  }

  const compileAlgol = async (file) => {
    setLoading(true)
    const form = new FormData()
    form.append('algol', file)
    form.append('target', target)
    try {
      const res = await fetch(COMPILE_URL.replace('/compile', '/algol'), { method: 'POST', body: form })
      const data = await res.json()
      setResult(data)
      if (data.code) setCodeOpen(true)
    } catch (e) {
      setResult({ errors: [`Network error: ${e.message}`], warnings: [], nodes: [], edges: [] })
    } finally { setLoading(false) }
  }

  // Heuristica de lenguaje para el contenido pegado en el editor del Compiler.
  // Devuelve 'cobol' | 'algol' | 'mp'. El objetivo: si el usuario pega codigo
  // ALGOL/COBOL (en vez de un .mp), enrutar a /convert (autodeteccion real del
  // backend) en lugar de /compile, que lo parsearia como grafo -> nodos basura.
  // Conservador: ante la duda, 'mp' (comportamiento actual).
  const detectEditorLanguage = (text) => {
    const s = (text || '')
    // Un .mp de Ab Initio: formato BNX ('NODE X : TIPO' / 'A -> B') o GDE nativo
    // serializado (XXGpvertex/XXGgraph/XXGvertex...). Si parece .mp, es .mp.
    if (/\bXXG\w*vertex\b|\bXXGgraph\b|\bXXGrepository\b/.test(s)) return 'mp'
    if (/^\s*NODE\s+\w+\s*:/m.test(s) || /^\s*\w+\s*->\s*\w+/m.test(s)) return 'mp'
    const up = s.toUpperCase()
    // COBOL: divisiones y clausulas tipicas.
    if (/\bIDENTIFICATION\s+DIVISION\b|\bPROCEDURE\s+DIVISION\b|\bDATA\s+DIVISION\b|\bWORKING-STORAGE\b/.test(up)
        || (/\bPERFORM\b/.test(up) && /\bPIC\b|\bPICTURE\b/.test(up))) {
      return 'cobol'
    }
    // ALGOL (Unisys MCP): BEGIN/END., PROCEDURE, FILE/EBCDIC, ARRAY, DISPLAY.
    if (/\bBEGIN\b[\s\S]*\bEND\s*\.?/.test(up)
        && (/\bPROCEDURE\b|\bARRAY\b|\bEBCDIC\b|\bDISPLAY\b|\bFILE\b|\bREPLACE\b/.test(up))) {
      return 'algol'
    }
    return 'mp'
  }

  // Conversion AUTOMATICA: el backend detecta el lenguaje (COBOL/ALGOL/Ab Initio)
  // por extension y contenido, y convierte directo. No hay que elegir el tipo.
  // Acepta .cbl/.cob/.alg/.mp/.txt. forceLanguage opcional si la deteccion falla.
  const convertAuto = async (file, forceLanguage) => {
    setLoading(true)
    const form = new FormData()
    form.append('code', file)
    form.append('filename', file.name || '')
    form.append('target', target)
    if (forceLanguage) form.append('force_language', forceLanguage)
    try {
      const res = await fetch(COMPILE_URL.replace('/compile', '/convert'), { method: 'POST', body: form })
      const data = await res.json()
      if (!res.ok || data.error) {
        setResult({
          errors: [data.error || `Error ${res.status}`,
            data.detected_language === 'unknown' ? 'No se detectó el lenguaje. Usa los botones COBOL/ALGOL para forzarlo.' : ''
          ].filter(Boolean),
          warnings: [], nodes: [], edges: [],
        })
      } else {
        setResult(data)
        if (data.code) setCodeOpen(true)
      }
    } catch (e) {
      setResult({ errors: [`Network error: ${e.message}`], warnings: [], nodes: [], edges: [] })
    } finally { setLoading(false) }
  }

  const refactorCode = async (file) => {
    setLoading(true)
    const form = new FormData()
    form.append('code', file)
    form.append('source_version', 'all')
    try {
      const res = await fetch(COMPILE_URL.replace('/compile', '/refactor'), { method: 'POST', body: form })
      const data = await res.json()
      setRefactorResult(data)
      if (data.code) {
        setResult({ nodes: [], edges: [], code: data.code, errors: [], warnings: [],
          refactor: true, changes: data.changes, total_changes: data.total_changes,
          original_lines: data.original_lines, refactored_lines: data.refactored_lines })
        setCodeOpen(true)
      }
    } catch (e) {
      setRefactorResult({ error: e.message })
    } finally { setLoading(false) }
  }

  // Optimiza el PySpark generado por REGLAS (sin IA): cache en DataFrames
  // reusados, broadcast en joins con catalogos, coalesce antes de escrituras.
  // Regenera fresco desde el grafo (editorMp) para no optimizar codigo viejo.
  const optimizeCode = async () => {
    if (!result?.code) return
    setOptimizing(true)
    setOptimizeResult(null)
    try {
      const res = await fetch(COMPILE_URL.replace('/compile', '/optimize'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: result.code, mp: editorMp, xfr: editorXfr }),
      })
      const data = await res.json()
      if (data.error) { setOptimizeResult({ error: data.error }); return }
      setOptimizeResult(data)
      // Reemplaza el codigo mostrado por el optimizado (para verlo y descargarlo),
      // conservando nodes/edges del grafo actual. Guardamos el original por si acaso.
      setResult(prev => ({ ...prev, code: data.code, _original_code: data.original_code,
        optimized: true, opt_summary: data.summary, opt_total: data.total_changes }))
      setCodeOpen(true)
    } catch (e) {
      setOptimizeResult({ error: e.message })
    } finally { setOptimizing(false) }
  }

  const compilePlan = async (planFile, psetFile) => {
    setLoading(true)
    const startTime = Date.now()
    const form = new FormData()
    form.append('plan', planFile)
    if (psetFile) form.append('pset', psetFile)
    if (planXfrFile) form.append('xfr', planXfrFile)
    console.log('MP FILES COUNT:', mpFilesData.current.length, mpFilesData.current.map(f => f.name))
    mpFilesData.current.forEach((f, i) => form.append(`mp_file_${i}`, f))
    form.append('target', target)
    try {
      const res = await fetch(COMPILE_URL.replace('/compile', '/plan'), { method: 'POST', body: form })
      const data = await res.json()
      setCompileTime(Date.now() - startTime)
      setResult(data)
      if (data.code) setCodeOpen(true)
    } catch (e) {
      setCompileTime(Date.now() - startTime)
      setResult({ errors: [`Network error: ${e.message}`], warnings: [], nodes: [], edges: [] })
    } finally { setLoading(false) }
  }

  const downloadDag = useCallback(() => {
    if (!dagRef.current) return
    const svgEl = dagRef.current.querySelector('.react-flow__viewport')
    if (!svgEl) return
    // Clone the SVG and serialize
    const flowEl = dagRef.current.querySelector('svg.react-flow__edges')
      || dagRef.current.querySelector('svg')
    if (flowEl) {
      const clone = flowEl.cloneNode(true)
      const svgData = new XMLSerializer().serializeToString(clone)
      const blob = new Blob([svgData], { type: 'image/svg+xml' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url; a.download = 'bnx_dag.svg'; a.click()
      URL.revokeObjectURL(url)
    }
  }, [])

  const msgBox = (type) => ({
    background: type === 'error' ? '#7f1d1d30' : '#78350f30',
    border: `1px solid ${type === 'error' ? '#ef444440' : '#f59e0b40'}`,
    borderRadius: 6, padding: '8px 12px', fontSize: 14,
    color: type === 'error' ? '#fca5a5' : '#fcd34d',
    maxHeight: 200, overflowY: 'auto',
  })

  const iconBtn = {
    padding: '8px 14px', borderRadius: 6, border: `1px solid ${t.border}`,
    background: t.card, color: t.muted, fontSize: 14, cursor: 'pointer',
    display: 'flex', alignItems: 'center', gap: 4,
  }

  // Secciones agrupadas por categoría para el menú hamburguesa.
  const NAV_GROUPS = [
    {
      group: 'Principal',
      items: [
        { id: 'executive', label: '🎯 Executive' },
        { id: 'compiler', label: '🔧 Compiler' },
        { id: 'designer', label: '🎨 Designer' },
        { id: 'grafos', label: '📁 Grafos' },
        { id: 'orquestador', label: '🧭 Orquestador' },
        { id: 'migracion', label: '🚚 Migración de grafos' },
        { id: 'monitor', label: '📈 Monitor' },
        { id: 'presentacion', label: '📽️ Presentación' },
      ],
    },
    {
      group: 'Conversión',
      items: [
        { id: 'py2spark', label: '🐍 Py→Spark' },
        { id: 'mlops', label: '🧬 Framework MLOps' },
        { id: 'mlops_pkg', label: '📦 Framework MLOps v2' },
        { id: 'banklibs', label: '📚 Librerías del banco' },
        { id: 'mlops_emu', label: '🔬 Emulador MLOps' },
        { id: 'emulator', label: '🔬 Emulador CICS' },
        { id: 'ocr', label: '📷 OCR' },
      ],
    },
    {
      group: 'Datos y Calidad',
      items: [
        { id: 'datagen', label: '🧪 Data Sintética' },
        { id: 'datasource', label: '🛢️ Datos Remotos' },
        { id: 'quality', label: '🛡️ Calidad de Código' },
        { id: 'dataquality', label: '⚖️ Comparador de Datos' },
      ],
    },
    {
      group: 'Modelos y Negocio',
      items: [
        { id: 'banking', label: '🏦 Banking' },
        { id: 'models', label: '🔐 Modelos' },
      ],
    },
    {
      group: 'Análisis',
      items: [
        { id: 'architecture', label: '🏗️ Architecture' },
        { id: 'metrics', label: '📊 Metrics' },
        { id: 'roadmap', label: '🗺️ Roadmap' },
        { id: 'pipeline', label: '🧪 Pipeline' },
        { id: 'history', label: '📜 History' },
      ],
    },
  ]
  const ALL_NAV = NAV_GROUPS.flatMap(g => g.items)
  const currentNav = ALL_NAV.find(i => i.id === page)

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh', background: t.bg, color: t.text, transition: 'background .4s ease, color .4s ease' }}>
      <style>{`@keyframes blink { 0%,100%{opacity:1} 50%{opacity:0.4} }
        @keyframes bnxspin { to { transform: rotate(360deg) } }
        @keyframes bnxpulse { 0%,100%{opacity:1} 50%{opacity:.5} }`}</style>

      {/* Overlay GLOBAL de "procesando": se muestra mientras loading=true, para
          que el usuario sepa que esta trabajando (compilaciones grandes tardan). */}
      {loading && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 9999,
          background: 'rgba(2,6,20,0.72)', backdropFilter: 'blur(2px)',
          display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 18,
        }}>
          <div style={{
            width: 56, height: 56, borderRadius: '50%',
            border: '5px solid rgba(99,102,241,0.25)', borderTopColor: '#6366f1',
            animation: 'bnxspin 0.9s linear infinite',
          }} />
          <div style={{ fontSize: 18, fontWeight: 800, color: '#e2e8f0', animation: 'bnxpulse 1.6s ease-in-out infinite' }}>
            ⚙️ Procesando…
          </div>
          <div style={{ fontSize: 13, color: '#94a3b8', maxWidth: 420, textAlign: 'center', lineHeight: 1.5 }}>
            Compilando y generando el código. Los grafos grandes (COBOL/ALGOL o miles de nodos)
            pueden tardar varios segundos. No cierres la pestaña.
          </div>
        </div>
      )}

      {/* Fullscreen Overlay: Optimizacion de performance */}
      {optimizeFullscreen && optimizeResult && !optimizeResult.error && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 10000,
          background: t.bg, display: 'flex', flexDirection: 'column',
        }}>
          {/* Header */}
          <div style={{
            display: 'flex', alignItems: 'center', justifyContent: 'space-between',
            padding: '14px 24px', background: t.header, borderBottom: `1px solid ${t.border}`,
          }}>
            <span style={{ fontSize: 22, fontWeight: 800, color: '#f59e0b' }}>
              ⚡ Optimización de performance — {optimizeResult.total_changes} cambios
            </span>
            <div style={{ display: 'flex', gap: 10 }}>
              <button onClick={() => { if (optimizeResult.code) download(optimizeResult.code, 'pyspark_job_optimizado.py') }} style={{
                padding: '8px 16px', borderRadius: 8, fontSize: 15, cursor: 'pointer', fontWeight: 600,
                background: '#f59e0b20', border: '1px solid #f59e0b', color: '#f59e0b',
              }}>📥 Descargar optimizado</button>
              <button onClick={() => setOptimizeFullscreen(false)} style={{
                padding: '8px 16px', borderRadius: 8, fontSize: 15, cursor: 'pointer', fontWeight: 600,
                background: '#ef444420', border: '1px solid #ef4444', color: '#ef4444',
              }}>✕ Cerrar</button>
            </div>
          </div>

          {/* Resumen + reglas aplicadas (letra grande) */}
          <div style={{ padding: '16px 24px', borderBottom: `1px solid ${t.border}` }}>
            <div style={{ display: 'flex', gap: 24, flexWrap: 'wrap', marginBottom: 12 }}>
              <span style={{ fontSize: 18, color: t.text }}>🧠 cache: <strong style={{ color: '#f59e0b' }}>{optimizeResult.summary?.cache_reused || 0}</strong></span>
              <span style={{ fontSize: 18, color: t.text }}>📡 broadcast: <strong style={{ color: '#f59e0b' }}>{optimizeResult.summary?.broadcast_join || 0}</strong></span>
              <span style={{ fontSize: 18, color: t.text }}>🗜️ coalesce: <strong style={{ color: '#f59e0b' }}>{optimizeResult.summary?.coalesce_write || 0}</strong></span>
              <span style={{ fontSize: 18, color: t.muted }}>{optimizeResult.original_lines} → {optimizeResult.optimized_lines} líneas</span>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 160, overflowY: 'auto' }}>
              {(optimizeResult.changes || []).map((c, i) => (
                <div key={i} style={{ fontSize: 16, color: '#f59e0b', lineHeight: 1.5 }}>• {c.detail}</div>
              ))}
            </div>
          </div>

          {/* Comparacion de codigo: original vs optimizado lado a lado */}
          <div style={{ flex: 1, overflow: 'hidden', display: 'flex', gap: 1, background: t.border }}>
            {[
              { title: 'Original', code: optimizeResult.original_code || '', highlight: false },
              { title: 'Optimizado', code: optimizeResult.code || '', highlight: true },
            ].map((pane, pi) => (
              <div key={pi} style={{ flex: 1, display: 'flex', flexDirection: 'column', background: t.codeBg || '#081220', minWidth: 0 }}>
                <div style={{
                  padding: '8px 16px', fontSize: 15, fontWeight: 700,
                  color: pane.highlight ? '#f59e0b' : t.muted,
                  background: t.header, borderBottom: `1px solid ${t.border}`,
                }}>{pane.title === 'Optimizado' ? '⚡ ' : '📄 '}{pane.title}</div>
                <div style={{ flex: 1, overflow: 'auto', padding: '8px 0' }}>
                  {pane.code.split('\n').map((ln, li) => {
                    const isOpt = pane.highlight && /# BNX-PERF|\.cache\(\)|\.coalesce\(|broadcast\(/.test(ln)
                    return (
                      <div key={li} style={{
                        display: 'flex', fontFamily: 'monospace', fontSize: 14, lineHeight: 1.55,
                        background: isOpt ? '#f59e0b22' : 'transparent',
                        borderLeft: isOpt ? '3px solid #f59e0b' : '3px solid transparent',
                      }}>
                        <span style={{ color: t.dim, minWidth: 46, textAlign: 'right', paddingRight: 12, userSelect: 'none', flexShrink: 0 }}>{li + 1}</span>
                        <span style={{ color: isOpt ? '#fbbf24' : t.muted, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{ln || ' '}</span>
                      </div>
                    )
                  })}
                </div>
              </div>
            ))}
          </div>
          <div style={{ padding: '8px 24px', fontSize: 13, color: t.dim, background: t.header, borderTop: `1px solid ${t.border}` }}>
            Las líneas resaltadas en ámbar son las optimizaciones aplicadas (cache, broadcast, coalesce). La lógica del job no cambia.
          </div>
        </div>
      )}

      {/* Fullscreen Overlay */}
      {expandedPanel && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 9999,
          background: t.bg, display: 'flex', flexDirection: 'column',
        }}>
          {/* Fullscreen header */}
          <div style={{
            display: 'flex', alignItems: 'center', justifyContent: 'space-between',
            padding: '10px 20px', background: t.header, borderBottom: `1px solid ${t.border}`,
          }}>
            <span style={{ fontSize: 16, fontWeight: 700, color: t.headerText || t.text }}>
              {expandedPanel === 'code' && `📄 Generated ${target === 'flink' ? 'Flink' : target === 'spark' ? 'Spark' : 'Glue'} Code`}
              {expandedPanel === 'dag' && '🔀 DAG Graph'}
              {expandedPanel === 'editor-mp' && '📄 Editor .mp'}
              {expandedPanel === 'editor-xfr' && '🔄 Editor .xfr'}
              {expandedPanel === 'editor-pset' && '⚙️ Editor .pset'}
            </span>
            <div style={{ display: 'flex', gap: 8 }}>
              {expandedPanel === 'code' && result?.code && (
                <button onClick={downloadCode} style={{
                  padding: '6px 14px', borderRadius: 6, fontSize: 13, cursor: 'pointer',
                  background: '#22c55e20', border: '1px solid #22c55e', color: '#22c55e', fontWeight: 600,
                }}>📥 Download</button>
              )}
              <button onClick={() => setExpandedPanel(null)} style={{
                padding: '6px 14px', borderRadius: 6, fontSize: 13, cursor: 'pointer',
                background: '#ef444420', border: '1px solid #ef4444', color: '#ef4444', fontWeight: 600,
              }}>✕ Cerrar</button>
            </div>
          </div>
          {/* Fullscreen content */}
          <div style={{ flex: 1, overflow: 'hidden', display: 'flex', flexDirection: 'column' }}>
            {expandedPanel === 'code' && result?.code && (
              <pre style={{
                flex: 1, padding: 20, fontSize: 14, color: t.muted,
                fontFamily: 'monospace', whiteSpace: 'pre', overflowY: 'auto',
                lineHeight: 1.6, margin: 0, background: t.codeBg,
              }}>{result.code}</pre>
            )}
            {expandedPanel === 'dag' && result?.nodes?.length > 0 && (
              <div style={{ flex: 1, width: '100%', height: '100%' }}>
                <DagViewer data={result} theme={t} />
              </div>
            )}
            {expandedPanel === 'editor-mp' && (
              <textarea
                value={editorMp}
                onChange={e => setEditorMp(e.target.value)}
                placeholder="Pega tu contenido .mp aquí..."
                style={{
                  flex: 1, padding: 20, margin: 0, border: 'none', outline: 'none', resize: 'none',
                  background: t.codeBg || '#081220', color: '#22c55e',
                  fontSize: 14, fontFamily: 'monospace', lineHeight: 1.6,
                }}
              />
            )}
            {expandedPanel === 'editor-xfr' && (
              <textarea
                value={editorXfr}
                onChange={e => setEditorXfr(e.target.value)}
                placeholder="Pega tu contenido .xfr aquí..."
                style={{
                  flex: 1, padding: 20, margin: 0, border: 'none', outline: 'none', resize: 'none',
                  background: t.codeBg || '#081220', color: '#6366f1',
                  fontSize: 14, fontFamily: 'monospace', lineHeight: 1.6,
                }}
              />
            )}
            {expandedPanel === 'editor-pset' && (
              <textarea
                value={editorPset}
                onChange={e => setEditorPset(e.target.value)}
                placeholder="Pega tu contenido .pset aquí..."
                style={{
                  flex: 1, padding: 20, margin: 0, border: 'none', outline: 'none', resize: 'none',
                  background: t.codeBg || '#081220', color: '#f59e0b',
                  fontSize: 14, fontFamily: 'monospace', lineHeight: 1.6,
                }}
              />
            )}
          </div>
        </div>
      )}

      {/* Header */}
      <header style={{
        padding: '12px 24px', background: t.header, borderBottom: `1px solid ${t.border}`,
        display: 'flex', alignItems: 'center', gap: 16,
      }}>
        <span style={{ fontSize: 20, fontWeight: 700, color: t.headerText || t.text }}>🚀 BNX Compiler</span>
        <span style={{
          fontSize: 13, padding: '3px 10px', borderRadius: 99,
          background: t.accentBg, color: t.accent, border: `1px solid ${t.accentBorder}`,
        }} title="Sello del build cargado. Si no cambia tras recargar, el navegador tiene cache.">V54 · build {typeof __BUILD_ID__ !== 'undefined' ? __BUILD_ID__ : '?'}</span>

        {result && (
          <span style={{
            fontSize: 13, padding: '3px 10px', borderRadius: 99,
            background: t.accentBg, color: t.accent, border: `1px solid ${t.accentBorder}`,
          }}>
            {result.nodes_truncated ? result.total_nodes : result.nodes?.length} nodes · {result.nodes_truncated ? result.total_edges : result.edges?.length} edges
          </span>
        )}

        {/* Menú hamburguesa: botón que muestra la sección activa y abre el drawer */}
        <button
          onClick={() => setMenuOpen(o => !o)}
          title="Secciones"
          style={{
            display: 'flex', alignItems: 'center', gap: 8, marginLeft: 8,
            padding: '6px 14px', borderRadius: 8, cursor: 'pointer', fontSize: 13,
            background: t.accent + '20', border: `1px solid ${t.accent}`,
            color: t.headerText || t.accent, fontWeight: 600,
          }}
        >
          <span style={{ fontSize: 15, lineHeight: 1 }}>☰</span>
          <span>{currentNav?.label || 'Secciones'}</span>
          <span style={{ fontSize: 10, opacity: 0.7 }}>▾</span>
        </button>

        <div style={{ flex: 1 }} />

        {/* Downloads */}
        {result?.code && (
          <button style={{
            ...iconBtn,
            background: '#22c55e20',
            border: '1px solid #22c55e',
            color: '#22c55e',
            fontWeight: 700,
            animation: result.code.length > 200000 ? 'blink 1.5s ease-in-out infinite' : 'none',
          }} onClick={downloadCode}>📥 Code</button>
        )}
        {result?.nodes?.length > 0 && (
          <button style={iconBtn} onClick={downloadDag}>🖼️ DAG</button>
        )}

        {/* Theme toggle */}
        <button
          style={{ ...iconBtn, fontSize: 16, padding: '4px 10px' }}
          onClick={() => setIsDark(d => !d)}
        >
          {isDark ? '☀️' : '🌙'}
        </button>
      </header>

      {/* Drawer del menú hamburguesa */}
      {menuOpen && (
        <>
          {/* Backdrop: clic fuera cierra */}
          <div
            onClick={() => setMenuOpen(false)}
            style={{
              position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.45)', zIndex: 40,
            }}
          />
          <nav style={{
            position: 'fixed', top: 0, left: 0, bottom: 0, width: 288, zIndex: 50,
            background: t.card, borderRight: `1px solid ${t.border}`,
            boxShadow: '2px 0 16px rgba(0,0,0,0.3)', overflowY: 'auto',
            display: 'flex', flexDirection: 'column',
          }}>
            <div style={{
              display: 'flex', alignItems: 'center', justifyContent: 'space-between',
              padding: '14px 16px', borderBottom: `1px solid ${t.border}`,
            }}>
              <span style={{ fontSize: 15, fontWeight: 800, color: t.text }}>Secciones</span>
              <button onClick={() => setMenuOpen(false)} style={{
                background: 'transparent', border: 'none', cursor: 'pointer',
                color: t.muted, fontSize: 18, lineHeight: 1, padding: 2,
              }}>✕</button>
            </div>
            <div style={{ padding: '8px 8px 16px' }}>
              {NAV_GROUPS.map(({ group, items }) => (
                <div key={group} style={{ marginBottom: 10 }}>
                  <div style={{
                    fontSize: 10, fontWeight: 800, letterSpacing: 0.6, textTransform: 'uppercase',
                    color: t.muted, padding: '8px 10px 4px',
                  }}>{group}</div>
                  {items.map(item => {
                    const active = page === item.id
                    return (
                      <button key={item.id}
                        onClick={() => { setPage(item.id); setMenuOpen(false) }}
                        style={{
                          display: 'flex', alignItems: 'center', width: '100%', textAlign: 'left',
                          gap: 8, padding: '9px 12px', borderRadius: 8, cursor: 'pointer',
                          fontSize: 13, marginBottom: 2,
                          background: active ? t.accent + '20' : 'transparent',
                          border: `1px solid ${active ? t.accent : 'transparent'}`,
                          color: active ? (t.accent) : t.text,
                          fontWeight: active ? 700 : 500,
                        }}
                      >{item.label}</button>
                    )
                  })}
                </div>
              ))}
            </div>
          </nav>
        </>
      )}

      <div style={{ display: 'flex', flex: 1, overflow: 'hidden' }}>
        {page === 'executive' ? (
          <ExecutivePage theme={t} />
        ) : page === 'metrics' ? (
          <MetricsPage theme={t} />
        ) : page === 'roadmap' ? (
          <RoadmapPage theme={t} />
        ) : page === 'history' ? (
          <HistoryPage theme={t} />
        ) : page === 'pipeline' ? (
          <PipelinePage theme={t} compiledCode={result?.code || ''} compiledTarget={target} extractorCode={result?.extractor_code || ''} hasDbSources={result?.has_db_sources || false} />
        ) : page === 'banklibs' ? (
          <BankLibsPage theme={t} />
        ) : page === 'orquestador' ? (
          <OrquestadorPage theme={t} onIrMonitor={() => setPage('monitor')} />
        ) : page === 'migracion' ? (
          <MigracionGrafosPage theme={t} onIrOrquestador={() => setPage('orquestador')} />
        ) : page === 'monitor' ? (
          <MonitorPage theme={t} />
        ) : page === 'presentacion' ? (
          <PresentacionPage theme={t} />
        ) : page === 'grafos' ? (
          <GrafosPage theme={t} onIrMonitor={() => setPage('monitor')} onLoadToCompiler={(g) => {
            setEditorMp(g.mp || '')
            setEditorXfr(g.xfr || '')
            if (g.pset) setEditorPset(g.pset)
            setShowEditor(true)
            setEditorTab(g.xfr ? 'xfr' : 'mp')
            setPage('compiler')
            // Si viene resultado convertido (COBOL/ALGOL ya pasaron por /cobol
            // o /algol en GrafosPage, que usan el traductor directo para codigo
            // grande), mostrarlo directo. En modo directo NO sobreescribir code
            // con optimized_code (el optimizador se salta en codigo enorme).
            if (g.result) {
              const res = { ...g.result }
              if (res.mode !== 'direct' && res.optimized_code) res.code = res.optimized_code
              setResult(res)
              setCodeOpen(true)
              return
            }
            // Grafo normal: auto-compilar tras cargar.
            setTimeout(() => {
              const compileBtn = document.querySelector('[data-compile-btn]')
              if (compileBtn) compileBtn.click()
            }, 500)
          }} />
        ) : page === 'emulator' ? (
          <EmulatorPage theme={t}
            sourceToken={result?.source_token || ''}
            code={result?.transpile_mode === 'pure' ? (result?.code || '') : ''}
            lang={result?.detected_language || 'cobol'}
            onSendToDataGen={async (code, emu) => {
              // Data Sintetica trabaja con PySpark (spark.read.* por fichero),
              // NO con el Python puro transaccional (lookups). Pedimos el PySpark
              // equivalente al backend (desde el source_token) y lo mandamos a
              // DataGen, que genera datos para cada lectura.
              try {
                const base = COMPILE_URL.replace('/compile', '')
                const res = await fetch(base + '/pyspark/from_token', {
                  method: 'POST', headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    source_token: result?.source_token || undefined,
                    lang: result?.detected_language || 'cobol',
                  }),
                })
                const d = await res.json()
                if (!res.ok || d.error || !d.code) throw new Error(d.error || `Error ${res.status}`)
                setPy2sparkCode(d.code)
                setPy2sparkSource('')
                setPage('datagen')
              } catch (e) {
                alert('No se pudo preparar Data Sintética: ' + e.message)
              }
            }} />
        ) : page === 'py2spark' ? (
          <Py2SparkPage theme={t} onSendToDataGen={(code, source) => {
            // Enviar el PySpark generado a Data Redactada. Se pasa como
            // compiledCode y se limpia el grafo .mp para que DataGen use el
            // codigo directo (genera datos sinteticos por los spark.read.* y
            // lo ejecuta en el harness local igual que un grafo compilado).
            // Tambien pasamos el Python ORIGINAL para que el runtest lo
            // reconvierta fresco en el servidor (nunca PySpark viejo cacheado).
            setPy2sparkCode(code)
            setPy2sparkSource(source || '')
            setPage('datagen')
          }} />
        ) : page === 'mlops' ? (
          <MLOpsFrameworkPage theme={t} onSendToDataGen={(code, source) => {
            // Mismo flujo que Py->Spark: el PySpark generado va a Data Sintetica.
            setPy2sparkCode(code)
            setPy2sparkSource(source || '')
            setPage('datagen')
          }} />
        ) : page === 'mlops_pkg' ? (
          <MLOpsPackagePage theme={t} onIrMonitor={() => setPage('monitor')} onEmulate={(steps) => {
            // Mandar las fuentes del generador al Emulador MLOps.
            setMlopsEmuSteps(steps)
            setPage('mlops_emu')
          }} />
        ) : page === 'mlops_emu' ? (
          <MLOpsEmulatorPage theme={t}
            initialSteps={mlopsEmuSteps}
            onConsumeInitial={() => setMlopsEmuSteps(null)} />
        ) : page === 'datagen' ? (
          <DataGenPage theme={t}
            graphMp={py2sparkCode ? '' : editorMp} graphXfr={py2sparkCode ? '' : editorXfr}
            compiledCode={py2sparkCode || result?.code || ''} compiledTarget={py2sparkCode ? 'spark' : target}
            pythonSource={py2sparkCode ? py2sparkSource : ''}
            graphName={py2sparkCode ? 'py2spark_job' : (result?.graph_name || '')}
            graphDescription={py2sparkCode ? 'Job PySpark generado desde Python (pandas) con py2spark.' : (result?.description || '')} />
        ) : page === 'datasource' ? (
          <div style={{ flex: 1, overflowY: 'auto', padding: 24, display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div>
              <h2 style={{ margin: 0, fontSize: 22, color: t.text }}>🛢️ Datos Remotos</h2>
              <p style={{ margin: '4px 0 0', fontSize: 13, color: t.muted }}>
                Conéctate a Teradata, Cloudera (Hive/Impala), MariaDB, MySQL o PostgreSQL y descarga datos
                enmascarados por PII. Independiente del Compiler: funciona sin grafo ni código. Guarda hasta 3
                conexiones por fuente (sin contraseña).
              </p>
            </div>
            <DataSourcePanel theme={t} />
          </div>
        ) : page === 'quality' ? (
          <QualityPage theme={t} compiledCode={py2sparkCode || result?.code || ''} />
        ) : page === 'dataquality' ? (
          <DataQualityPage theme={t} />
        ) : page === 'models' ? (
          <ModelFrameworkPage theme={t} />
        ) : page === 'designer' ? (
          <DesignerPage theme={t} />
        ) : page === 'ocr' ? (
          <OcrPage theme={t} />
        ) : page === 'banking' ? (
          <BankingModelPage theme={t} />
        ) : page === 'architecture' ? (
          <ArchitecturePage theme={t} />
        ) : (
        <>
        {/* Sidebar */}
        <aside style={{
          width: 360, padding: 24, background: t.sidebar, flexShrink: 0,
          borderRight: `1px solid ${t.border}`, display: 'flex',
          flexDirection: 'column', gap: 20, overflowY: 'auto',
        }}>
          <FileUpload files={files} setFiles={setFiles} onCompile={compile} loading={loading} theme={t} />

          {/* Biblioteca de Grafos (S3) */}
          <GraphLibrary theme={t} onLoad={(g) => {
            setEditorMp(g.mp || '')
            setEditorXfr(g.xfr || '')
            setShowEditor(true)
            setEditorTab('mp')
          }} />
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>✏️ Editor</span>
              <button onClick={() => setShowEditor(e => !e)} style={{
                padding: '2px 8px', borderRadius: 4, fontSize: 11, cursor: 'pointer',
                background: showEditor ? t.accent + '20' : 'transparent',
                border: `1px solid ${showEditor ? t.accent : t.border}`,
                color: showEditor ? t.accent : t.dim,
              }}>{showEditor ? 'Cerrar' : 'Abrir'}</button>
            </div>
            {showEditor && (
              <>
                <span style={{ fontSize: 11, color: t.dim }}>Pega o escribe .mp, .xfr, .pset directamente</span>
                {/* Tab selector */}
                <div style={{ display: 'flex', gap: 4 }}>
                  {[
                    { id: 'mp', label: '📄 .mp', color: '#22c55e' },
                    { id: 'xfr', label: '🔄 .xfr', color: '#6366f1' },
                    { id: 'pset', label: '⚙️ .pset', color: '#f59e0b' },
                  ].map(tab => (
                    <button key={tab.id} onClick={() => setEditorTab(tab.id)} style={{
                      flex: 1, padding: '4px 8px', borderRadius: 6, cursor: 'pointer', fontSize: 11,
                      background: editorTab === tab.id ? tab.color + '20' : 'transparent',
                      border: `1px solid ${editorTab === tab.id ? tab.color : t.border}`,
                      color: editorTab === tab.id ? tab.color : t.dim, fontWeight: editorTab === tab.id ? 600 : 400,
                    }}>{tab.label}</button>
                  ))}
                </div>
                {/* Editor area */}
                {editorTab === 'mp' && (
                  <>
                  <div style={{ display: 'flex', gap: 4, justifyContent: 'flex-end' }}>
                    <button onClick={() => setExpandedPanel('editor-mp')} style={{
                      padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                      background: 'transparent', border: `1px solid #22c55e40`, color: '#22c55e',
                    }}>🔲 Expandir</button>
                    <button onClick={() => { navigator.clipboard.writeText(editorMp) }} style={{
                      padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                      background: 'transparent', border: `1px solid #22c55e40`, color: '#22c55e',
                    }}>📋 Copiar</button>
                    <button onClick={() => { const ta = document.getElementById('editor-mp'); if(ta){ ta.select(); ta.focus() } }} style={{
                      padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                      background: 'transparent', border: `1px solid #22c55e40`, color: '#22c55e',
                    }}>✅ Seleccionar</button>
                  </div>
                  <textarea
                    id="editor-mp"
                    value={editorMp}
                    onChange={e => setEditorMp(e.target.value)}
                    placeholder={`NODE ReadCSV : SOURCE\nNODE Transform : TRANSFORM\nNODE WriteOut : SINK\n\nReadCSV -> Transform\nTransform -> WriteOut\n\n# También soporta formato nativo Ab Initio:\n# {timestamp|XXGpvertex|id|...|name|...}`}
                    style={{
                      width: '100%', minHeight: 140, maxHeight: 300, padding: 10, borderRadius: 8,
                      background: t.codeBg || '#081220', border: `1px solid #22c55e40`,
                      color: '#22c55e', fontSize: 12, fontFamily: 'monospace', lineHeight: 1.5,
                      resize: 'vertical', outline: 'none',
                    }}
                  />
                  </>
                )}
                {editorTab === 'xfr' && (
                  <>
                    {editorXfr && editorXfr.includes('# ===') && (
                      <div style={{ fontSize: 11, color: '#6366f1', marginBottom: 4, padding: '4px 8px', borderRadius: 4, background: '#6366f110', border: '1px solid #6366f130' }}>
                        📎 {(editorXfr.match(/# ===/g) || []).length} archivo(s) .xfr concatenados
                      </div>
                    )}
                    <div style={{ display: 'flex', gap: 4, justifyContent: 'flex-end' }}>
                      <button onClick={() => setExpandedPanel('editor-xfr')} style={{
                        padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                        background: 'transparent', border: `1px solid #6366f140`, color: '#6366f1',
                      }}>🔲 Expandir</button>
                      <button onClick={() => { navigator.clipboard.writeText(editorXfr) }} style={{
                        padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                        background: 'transparent', border: `1px solid #6366f140`, color: '#6366f1',
                      }}>📋 Copiar</button>
                      <button onClick={() => { const ta = document.getElementById('editor-xfr'); if(ta){ ta.select(); ta.focus() } }} style={{
                        padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                        background: 'transparent', border: `1px solid #6366f140`, color: '#6366f1',
                      }}>✅ Seleccionar</button>
                    </div>
                    <textarea
                      id="editor-xfr"
                      value={editorXfr}
                      onChange={e => setEditorXfr(e.target.value)}
                      placeholder={`ReadCSV:\n  source_type s3\n  path s3://bucket/data\n  format csv\n\nTransform:\n  select id, name, amount\n  where amount > 0\n\nWriteOut:\n  sink_type s3\n  path s3://output\n  format parquet`}
                      style={{
                        width: '100%', minHeight: 140, maxHeight: 300, padding: 10, borderRadius: 8,
                        background: t.codeBg || '#081220', border: `1px solid #6366f140`,
                        color: '#6366f1', fontSize: 12, fontFamily: 'monospace', lineHeight: 1.5,
                        resize: 'vertical', outline: 'none',
                      }}
                    />
                  </>
                )}
                {editorTab === 'pset' && (
                  <>
                  <div style={{ display: 'flex', gap: 4, justifyContent: 'flex-end' }}>
                    <button onClick={() => setExpandedPanel('editor-pset')} style={{
                      padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                      background: 'transparent', border: `1px solid #f59e0b40`, color: '#f59e0b',
                    }}>🔲 Expandir</button>
                    <button onClick={() => { navigator.clipboard.writeText(editorPset) }} style={{
                      padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                      background: 'transparent', border: `1px solid #f59e0b40`, color: '#f59e0b',
                    }}>📋 Copiar</button>
                    <button onClick={() => { const ta = document.getElementById('editor-pset'); if(ta){ ta.select(); ta.focus() } }} style={{
                      padding: '2px 8px', borderRadius: 4, fontSize: 10, cursor: 'pointer',
                      background: 'transparent', border: `1px solid #f59e0b40`, color: '#f59e0b',
                    }}>✅ Seleccionar</button>
                  </div>
                  <textarea
                    id="editor-pset"
                    value={editorPset}
                    onChange={e => setEditorPset(e.target.value)}
                    placeholder={`# Formato simple:\nS3_INPUT = s3://datalake/raw\nS3_OUTPUT = s3://datalake/curated\n\n# O formato nativo Ab Initio:\n# !prototype|P|||path\n# KEY||||VALUE`}
                    style={{
                      width: '100%', minHeight: 140, maxHeight: 300, padding: 10, borderRadius: 8,
                      background: t.codeBg || '#081220', border: `1px solid #f59e0b40`,
                      color: '#f59e0b', fontSize: 12, fontFamily: 'monospace', lineHeight: 1.5,
                      resize: 'vertical', outline: 'none',
                    }}
                  />
                  </>
                )}
                {/* Status indicators */}
                <div style={{ display: 'flex', gap: 8, fontSize: 10, color: t.dim }}>
                  {editorMp.trim() && <span style={{ color: '#22c55e' }}>✅ MP ({editorMp.split('\n').length} líneas)</span>}
                  {editorXfr.trim() && <span style={{ color: '#6366f1' }}>✅ XFR</span>}
                  {editorPset.trim() && <span style={{ color: '#f59e0b' }}>✅ PSET</span>}
                  {!editorMp.trim() && <span style={{ color: '#ef4444' }}>⚠️ MP requerido</span>}
                </div>
                <button
                  onClick={() => {
                    if (!editorMp.trim()) return
                    // AUTODETECCION: si el editor trae codigo ALGOL o COBOL (no un
                    // .mp de Ab Initio), enrutar a /convert (que detecta el lenguaje
                    // y lo convierte bien). Pegar ALGOL/COBOL y mandarlo a /compile
                    // lo parseaba como grafo .mp -> miles de nodos basura.
                    const _lang = detectEditorLanguage(editorMp)
                    setLoading(true)
                    const startTime = Date.now()
                    if (_lang === 'cobol' || _lang === 'algol') {
                      const form = new FormData()
                      form.append('code', new File([editorMp], _lang === 'cobol' ? 'editor.cbl' : 'editor.alg'))
                      form.append('filename', _lang === 'cobol' ? 'editor.cbl' : 'editor.alg')
                      form.append('target', target)
                      form.append('force_language', _lang)
                      fetch(COMPILE_URL.replace('/compile', '/convert'), { method: 'POST', body: form })
                        .then(res => res.json())
                        .then(data => { setCompileTime(Date.now() - startTime); setResult(data); if (data.code) setCodeOpen(true) })
                        .catch(e => { setCompileTime(Date.now() - startTime); setResult({ errors: [`Error: ${e.message}`], warnings: [], nodes: [], edges: [] }) })
                        .finally(() => setLoading(false))
                      return
                    }
                    const form = new FormData()
                    form.append('mp', new File([editorMp], 'editor.mp'))
                    if (editorXfr.trim()) form.append('xfr', new File([editorXfr], 'editor.xfr'))
                    form.append('target', target)
                    fetch(COMPILE_URL, { method: 'POST', body: form })
                      .then(res => res.json())
                      .then(data => { setCompileTime(Date.now() - startTime); setResult(data); if (data.code) setCodeOpen(true) })
                      .catch(e => { setCompileTime(Date.now() - startTime); setResult({ errors: [`Error: ${e.message}`], warnings: [], nodes: [], edges: [] }) })
                      .finally(() => setLoading(false))
                  }}
                  disabled={!editorMp.trim() || loading}
                  data-compile-btn="true"
                  style={{
                    padding: '8px 16px', borderRadius: 8, cursor: editorMp.trim() ? 'pointer' : 'not-allowed',
                    background: editorMp.trim() ? t.accent : t.border,
                    color: '#fff', border: 'none', fontSize: 13, fontWeight: 600,
                  }}
                >{loading ? '⏳...' : '🚀 Compile Editor'}</button>
              </>
            )}
          </div>

          {/* Target selector */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Target</span>
            <div style={{ display: 'flex', gap: 8 }}>
              {[
                { id: 'glue', label: '🔧 Glue', desc: 'AWS Glue + GlueContext' },
                { id: 'spark', label: '⚡ PySpark', desc: 'PySpark puro + SparkSession' },
                { id: 'flink', label: '🌊 Flink', desc: 'PyFlink + Table API / Flink SQL' },
                { id: 'python', label: '🐍 Python', desc: 'Python puro transaccional (CICS): procesa 1 mensaje, sin Spark' },
              ].map(opt => (
                <button key={opt.id}
                  onClick={() => setTarget(opt.id)}
                  style={{
                    flex: 1, padding: '8px 12px', borderRadius: 8, cursor: 'pointer',
                    background: target === opt.id ? t.accent + '20' : t.card,
                    border: `2px solid ${target === opt.id ? t.accent : t.border}`,
                    color: target === opt.id ? t.text : t.muted,
                    fontSize: 13, fontWeight: target === opt.id ? 600 : 400,
                    textAlign: 'center',
                  }}
                  title={opt.desc}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Conversion AUTOMATICA (autodetecta COBOL/ALGOL/Ab Initio) */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <span style={{ fontSize: 14, color: '#22c55e', textTransform: 'uppercase', letterSpacing: 1, fontWeight: 700 }}>✨ Conversión automática</span>
            <span style={{ fontSize: 12, color: t.dim }}>Sube cualquier archivo legacy (.cbl, .cob, .alg, .mp o .txt) y se detecta el lenguaje y se convierte directo a {target === 'spark' ? 'PySpark' : target.toUpperCase()}. No tienes que elegir el tipo.</span>
            <button
              style={{
                padding: '10px 16px', borderRadius: 8, cursor: 'pointer', fontWeight: 700,
                background: '#22c55e', border: 'none', color: '#000', fontSize: 13,
              }}
              onClick={() => autoRef.current.click()}
            >✨ Detectar y convertir → {target === 'spark' ? 'PySpark' : target.toUpperCase()}</button>
            <input ref={autoRef} type="file" accept=".cbl,.cob,.cobol,.alg,.algol,.mp,.txt" hidden
              onChange={(e) => { if (e.target.files[0]) convertAuto(e.target.files[0]); e.target.value = '' }}
            />
          </div>

          {/* COBOL upload (forzar tipo COBOL si la autodeteccion falla) */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>COBOL Migration</span>
            <span style={{ fontSize: 12, color: t.dim }}>Fuerza el tipo COBOL. Sube un .cbl y se convierte directo al target ({target.toUpperCase()}). Detecta FILE SECTION, PROCEDURE DIVISION, PIC/COMP-3.</span>
            <button
              style={{
                padding: '8px 16px', borderRadius: 8, cursor: 'pointer',
                background: t.card, border: `1px dashed ${t.border}`,
                color: t.muted, fontSize: 13,
              }}
              onClick={() => cobolRef.current.click()}
            >📋 Convertir .cbl → {target === 'spark' ? 'PySpark' : target.toUpperCase()}</button>
            <input ref={cobolRef} type="file" accept=".cbl,.cob,.cobol" hidden
              onChange={(e) => { if (e.target.files[0]) compileCobol(e.target.files[0]); e.target.value = '' }}
            />
          </div>

          {/* ALGOL upload (mainframe Unisys MCP) */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>ALGOL Migration</span>
            <span style={{ fontSize: 12, color: t.dim }}>Sube un .alg (Unisys MCP) y se convierte directo al target ({target.toUpperCase()}). Detecta FILE, RECORD/campos, PROCEDURE, IF, acumuladores.</span>
            <button
              style={{
                padding: '8px 16px', borderRadius: 8, cursor: 'pointer',
                background: t.card, border: `1px dashed ${t.border}`,
                color: t.muted, fontSize: 13,
              }}
              onClick={() => algolRef.current.click()}
            >🧮 Convertir .alg → {target === 'spark' ? 'PySpark' : target.toUpperCase()}</button>
            <input ref={algolRef} type="file" accept=".alg,.algol" hidden
              onChange={(e) => { if (e.target.files[0]) compileAlgol(e.target.files[0]); e.target.value = '' }}
            />
          </div>

          {/* Refactor Legacy Code */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Refactorización</span>
            <span style={{ fontSize: 12, color: t.dim }}>Sube código Spark 2 / Python 2 / Glue 2 y se refactoriza automáticamente</span>
            <button
              style={{
                padding: '8px 16px', borderRadius: 8, cursor: 'pointer',
                background: t.card, border: `1px dashed ${t.border}`,
                color: t.muted, fontSize: 13,
              }}
              onClick={() => refactorRef.current.click()}
            >🔄 Upload .py file</button>
            <input ref={refactorRef} type="file" hidden
              onChange={(e) => { if (e.target.files[0]) refactorCode(e.target.files[0]); e.target.value = '' }}
            />
            {refactorResult && !refactorResult.error && (
              <div style={{
                background: t.card, borderRadius: 8, padding: 10,
                border: `1px solid ${t.border}`, display: 'flex', flexDirection: 'column', gap: 6,
              }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontSize: 13, fontWeight: 600, color: '#22c55e' }}>
                    ✅ {refactorResult.total_changes} cambios aplicados
                  </span>
                  <button onClick={() => {
                    if (refactorResult.code) download(refactorResult.code, 'refactored.py')
                  }} style={{
                    padding: '3px 8px', borderRadius: 4, fontSize: 11, cursor: 'pointer',
                    background: '#22c55e20', border: '1px solid #22c55e40', color: '#22c55e',
                  }}>📥 Download</button>
                </div>
                <div style={{ fontSize: 11, color: t.dim }}>
                  {refactorResult.original_lines} → {refactorResult.refactored_lines} líneas
                </div>
                {refactorResult.changes?.map((c, i) => (
                  <div key={i} style={{ fontSize: 11, color: c.action.includes('WARNING') ? '#f59e0b' : '#22c55e' }}>
                    {c.action} {c.name} ({c.count}x)
                  </div>
                ))}
              </div>
            )}
            {refactorResult?.error && (
              <div style={{ fontSize: 11, color: '#ef4444', padding: 6 }}>❌ {refactorResult.error}</div>
            )}
          </div>

          {/* Optimizar performance (solo target Spark, con codigo generado) */}
          {result?.code && target === 'spark' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Performance</span>
              <span style={{ fontSize: 12, color: t.dim }}>Optimiza el PySpark por reglas (cache, broadcast, coalesce). No cambia la lógica.</span>
              <button
                style={{
                  padding: '8px 16px', borderRadius: 8, cursor: optimizing ? 'wait' : 'pointer',
                  background: '#f59e0b15', border: `1px solid #f59e0b`,
                  color: '#f59e0b', fontSize: 13, fontWeight: 600,
                  opacity: optimizing ? 0.6 : 1,
                }}
                disabled={optimizing}
                onClick={optimizeCode}
              >{optimizing ? '⏳ Optimizando...' : '⚡ Optimizar performance'}</button>
              {optimizeResult && !optimizeResult.error && (
                <div style={{
                  background: t.card, borderRadius: 8, padding: 12,
                  border: `1px solid #f59e0b40`, display: 'flex', flexDirection: 'column', gap: 8,
                }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 16, fontWeight: 700, color: '#f59e0b' }}>
                      ⚡ {optimizeResult.total_changes} optimizaciones
                    </span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button onClick={() => setOptimizeFullscreen(true)} style={{
                        padding: '5px 10px', borderRadius: 6, fontSize: 13, cursor: 'pointer', fontWeight: 600,
                        background: '#f59e0b20', border: '1px solid #f59e0b', color: '#f59e0b',
                      }}>⛶ Pantalla completa</button>
                      <button onClick={() => {
                        if (optimizeResult.code) download(optimizeResult.code, 'pyspark_job_optimizado.py')
                      }} style={{
                        padding: '5px 10px', borderRadius: 6, fontSize: 13, cursor: 'pointer',
                        background: '#f59e0b20', border: '1px solid #f59e0b40', color: '#f59e0b',
                      }}>📥 Descargar</button>
                    </div>
                  </div>
                  <div style={{ fontSize: 14, color: t.text || '#e2e8f0', display: 'flex', gap: 14, flexWrap: 'wrap' }}>
                    <span>🧠 cache: <strong>{optimizeResult.summary?.cache_reused || 0}</strong></span>
                    <span>📡 broadcast: <strong>{optimizeResult.summary?.broadcast_join || 0}</strong></span>
                    <span>🗜️ coalesce: <strong>{optimizeResult.summary?.coalesce_write || 0}</strong></span>
                  </div>
                  <div style={{ fontSize: 13, color: t.muted }}>
                    {optimizeResult.original_lines} → {optimizeResult.optimized_lines} líneas
                  </div>
                  {(optimizeResult.changes || []).slice(0, 8).map((c, i) => (
                    <div key={i} style={{ fontSize: 14, color: '#f59e0b', lineHeight: 1.5 }}>
                      • {c.detail}
                    </div>
                  ))}
                  <div style={{ fontSize: 14, color: '#22c55e', marginTop: 4 }}>
                    Ahora ve a 🧪 Data Sintética para comparar tiempos original vs optimizado.
                  </div>
                </div>
              )}
              {optimizeResult?.error && (
                <div style={{ fontSize: 13, color: '#ef4444', padding: 6 }}>❌ {optimizeResult.error}</div>
              )}
            </div>
          )}

          {/* Ab Initio PLAN/PSET upload */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Ab Initio PLAN</span>
            <span style={{ fontSize: 12, color: t.dim }}>Sube en orden: 1° PSET, 2° XFR, 3° MP files (opcional), 4° PLAN (compila al subir PLAN)</span>
            {psetFile && (
              <span style={{ fontSize: 11, color: '#22c55e' }}>✅ 1. PSET: {psetFile.name}</span>
            )}
            {planXfrFile && (
              <span style={{ fontSize: 11, color: '#6366f1' }}>✅ 2. XFR: {planXfrFile.name}</span>
            )}
            <div style={{ display: 'flex', gap: 6 }}>
              <button style={{
                flex: 1, padding: '8px 12px', borderRadius: 8, cursor: 'pointer',
                background: psetFile ? '#22c55e15' : t.card,
                border: `1px dashed ${psetFile ? '#22c55e' : t.border}`,
                color: psetFile ? '#22c55e' : t.muted, fontSize: 12,
              }} onClick={() => psetRef.current.click()}>1° ⚙️ .pset</button>
              <button style={{
                flex: 1, padding: '8px 12px', borderRadius: 8, cursor: 'pointer',
                background: planXfrFile ? '#6366f115' : t.card,
                border: `1px dashed ${planXfrFile ? '#6366f1' : t.border}`,
                color: planXfrFile ? '#6366f1' : t.muted, fontSize: 12,
              }} onClick={() => planXfrRef.current.click()}>2° 🔄 .xfr</button>
              <button style={{
                flex: 1, padding: '8px 12px', borderRadius: 8, cursor: 'pointer',
                background: mpFilesData.current.length > 0 ? '#f59e0b15' : t.card,
                border: `1px dashed ${mpFilesData.current.length > 0 ? '#f59e0b' : t.border}`,
                color: mpFilesData.current.length > 0 ? '#f59e0b' : t.muted, fontSize: 12,
              }} onClick={() => { console.log('MP BUTTON CLICKED'); mpFilesRef.current.click() }}>3° 📦 .mp ({mpFilesData.current.length})</button>
              <button style={{
                flex: 1, padding: '8px 12px', borderRadius: 8, cursor: 'pointer',
                background: t.card, border: `1px dashed ${t.accent || '#6366f1'}`,
                color: t.accent || '#6366f1', fontSize: 12, fontWeight: 600,
              }} onClick={() => planRef.current.click()}>4° 📄 .plan</button>
            </div>
            {(mpFiles.length > 0 || mpFilesData.current.length > 0) && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                <span style={{ fontSize: 11, color: '#f59e0b' }}>📦 {mpFilesData.current.length} MP file{mpFilesData.current.length > 1 ? 's' : ''}:</span>
                {mpFilesData.current.map((f, i) => (
                  <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 11 }}>
                    <span style={{ color: t.muted, flex: 1 }}>{f.name}</span>
                    <button onClick={() => { mpFilesData.current = mpFilesData.current.filter((_, j) => j !== i); setMpFiles([...mpFilesData.current]) }} style={{
                      background: 'none', border: 'none', color: '#ef4444', cursor: 'pointer', fontSize: 11, padding: '0 4px',
                    }}>❌</button>
                  </div>
                ))}
              </div>
            )}
            <div style={{
              fontSize: 11, color: t.dim, lineHeight: 1.5, padding: '6px 8px',
              background: t.bg, borderRadius: 6, border: `1px solid ${t.border}`,
            }}>
              📄 <span style={{ color: t.muted }}>PLAN</span> = orquestación (qué grafos y en qué orden)<br/>
              ⚙️ <span style={{ color: t.muted }}>PSET</span> = parámetros (paths S3, Kafka, DB)<br/>
              🔄 <span style={{ color: t.muted }}>XFR</span> = lógica de negocio (select, where, joins)<br/>
              📦 <span style={{ color: t.muted }}>MP</span> = grafos externos (Grafo de Grafos)<br/>
              <span style={{ color: '#22c55e' }}>PLAN + MP files = Mega-DAG unificado</span>
            </div>
            <input ref={planRef} type="file" hidden
              onChange={(e) => { if (e.target.files[0]) compilePlan(e.target.files[0], psetFile); e.target.value = '' }}
            />
            <input ref={psetRef} type="file" hidden
              onChange={(e) => { if (e.target.files[0]) { setPsetFile(e.target.files[0]) }; e.target.value = '' }}
            />
            <input ref={planXfrRef} type="file" accept=".xfr" hidden
              onChange={(e) => { if (e.target.files[0]) { setPlanXfrFile(e.target.files[0]) }; e.target.value = '' }}
            />
            <input ref={mpFilesRef} type="file" multiple hidden
              onChange={(e) => {
                if (e.target.files.length) {
                  const newFiles = Array.from(e.target.files)
                  mpFilesData.current = [...mpFilesData.current, ...newFiles]
                  setMpFiles([...mpFilesData.current])
                  console.log('MP FILES STORED:', mpFilesData.current.length, mpFilesData.current.map(f => f.name))
                }
                e.target.value = ''
              }}
            />
          </div>

          {/* Legend */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Legend</span>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {LEGEND.map(l => (
                <div key={l.type} style={{ display: 'flex', alignItems: 'flex-start', gap: 8 }}>
                  <span style={{
                    width: 12, height: 12, borderRadius: '50%', background: l.color,
                    marginTop: 3, flexShrink: 0,
                  }} />
                  <div>
                    <span style={{ fontSize: 13, color: t.text, fontWeight: 600 }}>{l.type}</span>
                    <div style={{ fontSize: 12, color: t.dim, marginTop: 1 }}>{l.desc}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Subgraphs */}
          {result?.subgraphs?.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>
                Subgraphs ({result.subgraphs.length})
              </span>
              {result.subgraphs.map(sg => (
                <span key={sg} style={{ fontSize: 14, color: t.muted }}>• {sg}</span>
              ))}
            </div>
          )}

          {/* Warnings */}
          {result?.warnings?.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Warnings</span>
              <div style={msgBox('warning')}>
                {result.warnings.map((w, i) => <div key={i}>{w}</div>)}
              </div>
            </div>
          )}

          {/* Errors */}
          {result?.errors?.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Errors</span>
              <div style={msgBox('error')}>
                {result.errors.map((e, i) => <div key={i}>{e}</div>)}
              </div>
            </div>
          )}

          {/* Accuracy */}
          {result?.accuracy && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>Accuracy</span>
              <div style={{
                background: t.card, borderRadius: 8, padding: 12,
                border: `1px solid ${t.border}`, display: 'flex', flexDirection: 'column', gap: 8,
              }}>
                <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 8 }}>
                  <span style={{
                    fontSize: 28, fontWeight: 700,
                    color: result.accuracy.overall_accuracy >= 90 ? '#22c55e'
                         : result.accuracy.overall_accuracy >= 70 ? '#f59e0b' : '#ef4444',
                  }}>
                    {result.accuracy.overall_accuracy}%
                  </span>
                  <span style={{ fontSize: 13, color: t.dim }}>overall</span>
                </div>
                {[
                  { label: 'Nodes', val: result.accuracy.node_accuracy, n: result.accuracy.resolved_nodes, t: result.accuracy.total_nodes },
                  { label: 'Edges', val: result.accuracy.edge_accuracy, n: result.accuracy.resolved_edges, t: result.accuracy.total_edges },
                  { label: 'Transforms', val: result.accuracy.transform_accuracy, n: result.accuracy.resolved_transforms, t: result.accuracy.total_transforms },
                  { label: 'Joins', val: result.accuracy.join_accuracy, n: result.accuracy.resolved_joins, t: result.accuracy.total_joins },
                ].map(m => (
                  <div key={m.label} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{ fontSize: 13, color: t.dim, width: 80 }}>{m.label}</span>
                    <div style={{ flex: 1, height: 6, background: t.bg, borderRadius: 3, overflow: 'hidden' }}>
                      <div style={{
                        width: `${m.val}%`, height: '100%', borderRadius: 3,
                        background: m.val >= 90 ? '#22c55e' : m.val >= 70 ? '#f59e0b' : '#ef4444',
                      }} />
                    </div>
                    <span style={{ fontSize: 13, color: t.muted, width: 50, textAlign: 'right' }}>{m.n}/{m.t}</span>
                  </div>
                ))}
              </div>

              {/* Accuracy explanation */}
              <div style={{
                marginTop: 4, padding: 10, borderRadius: 6,
                background: t.bg, border: `1px solid ${t.border}`,
                fontSize: 12, color: t.dim, lineHeight: 1.6,
              }}>
                <div style={{ fontWeight: 600, color: t.muted, marginBottom: 4 }}>¿Cómo se calcula?</div>
                <div>Mide qué tan completa es la traducción del grafo al código:</div>
                <div style={{ marginTop: 4 }}>
                  <div>• <span style={{ color: '#22c55e' }}>Nodes</span> — nodos con padre válido o SOURCE</div>
                  <div>• <span style={{ color: '#22c55e' }}>Edges</span> — conexiones donde ambos nodos existen</div>
                  <div>• <span style={{ color: '#6366f1' }}>Transforms</span> — nodos con regla XFR (select/where/group_by)</div>
                  <div>• <span style={{ color: '#f59e0b' }}>Joins</span> — nodos JOIN con join_key configurada</div>
                </div>
                <div style={{ marginTop: 6, fontFamily: 'monospace', fontSize: 11, color: t.muted }}>
                  Overall = Nodes×30% + Edges×20% + Transforms×30% + Joins×20%
                </div>
                <div style={{ marginTop: 4 }}>
                  <span style={{ color: '#22c55e' }}>90%+</span> producción ·{' '}
                  <span style={{ color: '#f59e0b' }}>70-89%</span> ajustes ·{' '}
                  <span style={{ color: '#ef4444' }}>&lt;70%</span> faltan reglas
                </div>
              </div>
            </div>
          )}
        </aside>

        {/* Main */}
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
          {/* Stats bar */}
          {result?.nodes?.length > 0 && (() => {
            const counts = {}
            result.nodes.forEach(n => { counts[n.type] = (counts[n.type] || 0) + 1 })
            const TYPE_COLOR = {
              SOURCE: '#22c55e', TRANSFORM: '#6366f1', XFR: '#6366f1',
              JOIN: '#f59e0b', DEDUP: '#06b6d4', NORMALIZE: '#a855f7',
              LOOKUP: '#ec4899', SINK: '#ef4444',
            }
            return (
              <>
              <div style={{
                display: 'flex', gap: 12, padding: '10px 20px', flexWrap: 'wrap',
                background: t.sidebar, borderBottom: `1px solid ${t.border}`,
                alignItems: 'center',
              }}>
                <span style={{
                  fontSize: 15, fontWeight: 700, color: t.text,
                  marginRight: 8,
                }}>
                  {result.detected_language && (
                    <span style={{
                      color: '#22c55e', fontSize: 12, fontWeight: 700,
                      padding: '2px 8px', borderRadius: 5, marginRight: 8,
                      background: '#22c55e15', border: '1px solid #22c55e30',
                    }}>✨ {result.detected_language.toUpperCase()} detectado</span>
                  )}
                  {result.graph_name && <span style={{ color: t.accent || '#6366f1' }}>{result.graph_name} — </span>}
                  {result.nodes_truncated ? result.total_nodes : result.nodes.length} nodes · {result.nodes_truncated ? result.total_edges : result.edges.length} edges
                  {result.nodes_truncated && <span style={{ color: '#f59e0b' }}> (vista: {result.nodes.length})</span>}
                  {result.subgraphs?.length > 0 && ` · ${result.subgraphs.length} subgraphs`}
                </span>
                <span style={{ width: 1, height: 20, background: t.border }} />
                {compileTime && (
                  <span style={{
                    fontSize: 13, color: '#22c55e', fontWeight: 600,
                    padding: '3px 10px', borderRadius: 6,
                    background: '#22c55e15', border: '1px solid #22c55e30',
                  }}>⚡ {compileTime}ms</span>
                )}
                {Object.entries(counts).map(([type, count]) => (
                  <span key={type} style={{
                    display: 'flex', alignItems: 'center', gap: 5,
                    padding: '3px 10px', borderRadius: 6,
                    background: (TYPE_COLOR[type] || '#64748b') + '15',
                    border: `1px solid ${(TYPE_COLOR[type] || '#64748b')}30`,
                    fontSize: 13, color: TYPE_COLOR[type] || '#64748b', fontWeight: 600,
                  }}>
                    <span style={{
                      width: 8, height: 8, borderRadius: '50%',
                      background: TYPE_COLOR[type] || '#64748b',
                    }} />
                    {count} {type}
                  </span>
                ))}
                <span style={{ flex: 1 }} />
                {result.code && (
                  <button onClick={downloadCode} style={{
                    padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                    background: t.card, border: `1px solid ${t.border}`, color: t.muted,
                  }}>📥 Code</button>
                )}
                <button onClick={() => { const v = !codeOnly; setCodeOnly(v); if (v) setCodeOpen(true) }}
                  title="Oculta el grafo y muestra solo el código generado a pantalla completa"
                  style={{
                    padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer', fontWeight: 700,
                    background: codeOnly ? '#22c55e' : t.card,
                    border: `1px solid ${codeOnly ? '#22c55e' : t.border}`,
                    color: codeOnly ? '#000' : t.muted,
                  }}>{codeOnly ? '✓ Solo código' : '📄 Solo código'}</button>

                {result.description && (
                  <button onClick={() => setShowDescription(!showDescription)}
                    title="Muestra u oculta la descripción en lenguaje natural del grafo"
                    style={{
                      padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer', fontWeight: 700,
                      background: showDescription ? '#818cf8' : t.card,
                      border: `1px solid ${showDescription ? '#818cf8' : t.border}`,
                      color: showDescription ? '#000' : t.muted,
                    }}>{showDescription ? '✓ Descripción' : '📝 Descripción'}</button>
                )}
                <button onClick={downloadDag} style={{
                  padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                  background: t.card, border: `1px solid ${t.border}`, color: t.muted,
                }}>🖼️ DAG</button>
                <button onClick={downloadReport} style={{
                  padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                  background: '#6366f115', border: `1px solid #6366f130`, color: '#818cf8',
                }}>📋 Full Report</button>
                {result.stepfunctions && (
                  <button onClick={() => download(result.stepfunctions, 'step_functions.json')} style={{
                    padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                    background: t.card, border: `1px solid ${t.border}`, color: t.muted,
                  }}>⚡ StepFn</button>
                )}
                {result.terraform && (
                  <button onClick={() => download(result.terraform, 'main.tf')} style={{
                    padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                    background: t.card, border: `1px solid ${t.border}`, color: t.muted,
                  }}>🏗️ Terraform</button>
                )}
                {result.airflow && (
                  <button onClick={() => download(result.airflow, 'airflow_dag.py')} style={{
                    padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                    background: t.card, border: `1px solid ${t.border}`, color: t.muted,
                  }}>🌀 Airflow</button>
                )}
                <span style={{ width: 1, height: 20, background: t.border }} />
                <button onClick={clearCompiler}
                  title="Limpia el grafo, el código y los editores para compilar otro grafo"
                  style={{
                    padding: '4px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                    background: '#ef444415', border: '1px solid #ef444440', color: '#ef4444',
                    fontWeight: 600,
                  }}>🧹 Limpiar</button>
              </div>
              {/* Descripcion en lenguaje natural del grafo (toggle 'Descripción') */}
              {result.description && showDescription && (
                <details style={{
                  padding: '8px 20px', background: t.sidebar,
                  borderBottom: `1px solid ${t.border}`,
                  fontSize: 13, color: t.muted, lineHeight: 1.5,
                }}>
                  <summary style={{
                    cursor: 'pointer', color: t.accent || '#818cf8', fontWeight: 600,
                    userSelect: 'none', outline: 'none',
                  }}>📝 Descripción (clic para ver)</summary>
                  <div style={{ marginTop: 8 }}>{result.description}</div>
                </details>
              )}
              {/* Costo estimado en AWS segun la complejidad del grafo */}
              {result.nodes && (
                <div style={{ padding: '8px 20px', borderBottom: `1px solid ${t.border}` }}>
                  {(() => {
                    const m = metricsFromResult(result)
                    return <CostEstimateCard theme={t} nodes={m.nodes} joins={m.joins} edges={m.edges} />
                  })()}
                </div>
              )}
              </>
            )
          })()}
          {/* GRAFO ENORME (COBOL/ALGOL o miles de nodos): NO montar el DAG. Un
              diagrama de miles de nodos es ilegible y ReactFlow cuelga el
              navegador. Mostramos SOLO el código (abajo) con un aviso compacto. */}
          {isHugeGraph ? (
            /* CONVERSIÓN ENORME: en vez del DAG (ilegible y cuelga el navegador)
               mostramos una CONSOLA tipo terminal con el resultado del proceso y
               la descarga del paquete COMPLETO. El código de abajo es solo una
               vista previa truncada; lo entero va en la descarga. */
            (() => {
              const totalNodes = result.nodes_truncated ? result.total_nodes : (result.nodes?.length || 0)
              const totalLines = result.code_full_bytes
                ? Math.round(result.code_full_bytes / 50) // aprox líneas (~50 bytes/línea)
                : (result.code || '').split('\n').length
              const kb = result.code_full_bytes ? Math.round(result.code_full_bytes / 1024) : null
              const nWith = (result.code || '').match(/withColumn/g)?.length || 0
              const nWhere = (result.code || '').match(/\.where\(/g)?.length || 0
              const nRead = (result.code || '').match(/spark\.read/g)?.length || 0
              const term = isDark ? '#0b0f14' : '#0b0f14'
              const green = '#22ff88', dim = '#5b6b7a', amber = '#ffcc66', cyan = '#67e8f9'
              const isDirect = result.mode === 'direct'
              const ds = result.direct_stats || {}
              return (
              <div style={{ padding: 16, borderBottom: `1px solid ${t.border}`, background: t.sidebar }}>
                <div style={{
                  background: term, borderRadius: 10, border: '1px solid #1c2733',
                  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 12.5,
                  lineHeight: 1.7, padding: '14px 16px', color: '#cfe', boxShadow: '0 2px 14px #0006',
                }}>
                  <div style={{ color: dim }}>$ bnx convert <span style={{ color: cyan }}>
                    {(result.detected_language || 'cobol').toUpperCase()}</span> → <span style={{ color: cyan }}>
                    {target.toUpperCase()}</span>{isDirect ? <span style={{ color: dim }}>  (modo directo, sin grafo)</span> : null}</div>
                  <div style={{ color: green }}>✓ Fuente decodificada y parseada</div>
                  {isDirect ? (
                    <>
                      <div style={{ color: green }}>✓ Traducción directa procedural (fiel al fuente)</div>
                      <div style={{ color: green }}>✓ Procedimientos/párrafos: <b>{(ds.paragraphs||0).toLocaleString()}</b> funciones · archivos: <b>{ds.files||0}</b></div>
                      <div style={{ color: green }}>✓ Asignaciones: <b>{(ds.assigns||0).toLocaleString()}</b> · condiciones: <b>{(ds.ifs||0).toLocaleString()}</b> · llamadas: <b>{(ds.calls||0).toLocaleString()}</b></div>
                    </>
                  ) : (
                    <>
                      <div style={{ color: green }}>✓ Grafo construido: <b>{totalNodes}</b> nodos · {result.total_edges ?? result.edges?.length ?? 0} aristas</div>
                      <div style={{ color: green }}>✓ Lecturas de origen: <b>{nRead || '—'}</b> · filtros (where): <b>{nWhere}</b> · columnas (withColumn): <b>{nWith}</b> <span style={{ color: dim }}>(muestra visible)</span></div>
                    </>
                  )}
                  <div style={{ color: green }}>✓ Código {target.toUpperCase()} generado: <b>~{(isDirect ? (ds.lines||totalLines) : totalLines).toLocaleString()}</b> líneas{kb ? <> · <b>{kb.toLocaleString()} KB</b></> : null}</div>
                  {result.warnings_total > 0 && (
                    <>
                      <div style={{ color: amber }}>⚠ {result.warnings_total} advertencia(s):</div>
                      {(result.warnings || []).slice(0, 3).map((w, i) => (
                        <div key={i} style={{ color: amber, paddingLeft: 14 }}>{w}</div>
                      ))}
                    </>
                  )}
                  {/* Aviso FUERTE cuando la conversion salio casi vacia: el archivo
                      no se reconocio como COBOL/ALGOL (archivo equivocado o no es
                      codigo fuente legacy). */}
                  {isDirect && ds && (ds.assigns || 0) === 0 && (ds.paragraphs || 0) <= 3 && (
                    <div style={{
                      marginTop: 8, padding: '8px 10px', borderRadius: 6,
                      background: '#3a1414', border: '1px solid #ef4444', color: '#ffd4d4',
                    }}>
                      ⛔ No se extrajo lógica (0 asignaciones). Este archivo no se reconoció como
                      COBOL/ALGOL. Verifica que sea el <b>.CBL/.alg correcto</b> (no un .ipynb, .txt
                      u otro) y que sea código fuente legacy, no un binario.
                    </div>
                  )}
                  <div style={{ color: dim, marginTop: 6 }}>
                    # {isDirect
                        ? 'Traducción directa fuente→PySpark para código grande (sin DAG).'
                        : `El diagrama de ${totalNodes} nodos no se dibuja (ilegible y pesado).`}
                  </div>
                  <div style={{ color: dim }}>
                    # Debajo verás una <b>vista previa</b>; descarga el paquete para el software completo.
                  </div>
                  <div style={{ marginTop: 12, display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                    <button onClick={downloadBundle} disabled={bundleState === 'preparing'} style={{
                      padding: '9px 16px', borderRadius: 8, fontSize: 13, fontWeight: 700,
                      cursor: bundleState === 'preparing' ? 'wait' : 'pointer', border: 'none',
                      background: bundleState === 'error' ? '#ef4444' : '#22c55e', color: '#04210f',
                    }}>
                      {bundleState === 'preparing' ? '⏳ Preparando paquete…'
                        : bundleState === 'error' ? '✕ Error — reintentar'
                        : '📦 Descargar software completo (.zip)'}
                    </button>
                    <button onClick={downloadCode} style={{
                      padding: '9px 16px', borderRadius: 8, fontSize: 13, fontWeight: 700, cursor: 'pointer',
                      background: 'transparent', border: `1px solid ${t.border}`, color: t.text,
                    }}>📥 Solo el código ({result.transpile_mode === 'pure' ? '.py' : target === 'spark' ? '.py' : target === 'flink' ? 'flink.py' : 'glue.py'})</button>
                    {/* Probar transacción: solo para Python puro (transaccional) */}
                    {result.transpile_mode === 'pure' && (
                      <button onClick={runTransactionalTest} disabled={txTest === 'running'} style={{
                        padding: '9px 16px', borderRadius: 8, fontSize: 13, fontWeight: 700,
                        cursor: txTest === 'running' ? 'wait' : 'pointer', border: 'none',
                        background: '#6366f1', color: '#fff',
                      }}>{txTest === 'running' ? '⏳ Probando…' : '🧪 Probar transacción'}</button>
                    )}
                  </div>
                  {/* Reporte de la prueba transaccional */}
                  {txTest && txTest !== 'running' && (
                    <div style={{
                      marginTop: 10, padding: '10px 12px', borderRadius: 8,
                      border: `1px solid ${txTest.ok ? '#22c55e55' : '#ef444455'}`,
                      background: txTest.ok ? '#06240f' : '#2a0d0d', fontSize: 12, color: '#cfe',
                    }}>
                      <div style={{ fontWeight: 700, color: txTest.ok ? green : '#ff8a8a' }}>
                        {txTest.ok ? '✓ Prueba transaccional OK' : '✕ Prueba con fallos'}
                      </div>
                      {typeof txTest.passed === 'number' && (
                        <div style={{ color: dim }}>
                          Mensajes procesados: <b>{txTest.passed}</b>/<b>{txTest.total}</b>
                          {txTest.lookups?.length ? <> · lookups: {txTest.lookups.length}</> : null}
                        </div>
                      )}
                      {txTest.error && <div style={{ color: '#ff8a8a' }}># {String(txTest.error).slice(0, 160)}</div>}

                      {/* QUÉ se probó: tablas de lookup generadas */}
                      {txTest.lookups?.length > 0 && (
                        <div style={{ marginTop: 8 }}>
                          <div style={{ color: dim, textTransform: 'uppercase', fontSize: 10, letterSpacing: 1 }}>Tablas de lookup generadas (CSV sintéticos)</div>
                          <div style={{ color: cyan, fontFamily: 'monospace', fontSize: 11 }}>
                            {txTest.lookups.join(' · ')}
                          </div>
                        </div>
                      )}

                      {/* QUÉ se probó: mensaje de entrada de ejemplo */}
                      {txTest.messages?.[0] && (
                        <div style={{ marginTop: 8 }}>
                          <div style={{ color: dim, textTransform: 'uppercase', fontSize: 10, letterSpacing: 1 }}>Mensaje de entrada (ejemplo)</div>
                          <pre style={{ margin: '2px 0 0', color: '#cfe', fontSize: 11, whiteSpace: 'pre-wrap',
                            maxHeight: 90, overflowY: 'auto', background: '#0b0f14', padding: '6px 8px', borderRadius: 6 }}>
{JSON.stringify(
  Object.fromEntries(Object.entries(txTest.messages[0]).slice(0, 10)), null, 1
)}</pre>
                        </div>
                      )}

                      {/* QUÉ produjo: salida de muestra por mensaje */}
                      {(txTest.runs || []).map((r, i) => (
                        <div key={i} style={{ marginTop: 8 }}>
                          <div style={{ color: r.ok ? green : amber, fontSize: 11, fontWeight: 700 }}>
                            {r.ok ? '✓' : '⚠'} Mensaje {r.i}{r.error ? `: ${r.error}` : ''}
                          </div>
                          {r.ok && r.resp_sample && Object.keys(r.resp_sample).length > 0 && (
                            <pre style={{ margin: '2px 0 0', color: '#9fe', fontSize: 11, whiteSpace: 'pre-wrap',
                              maxHeight: 120, overflowY: 'auto', background: '#0b0f14', padding: '6px 8px', borderRadius: 6 }}>
{Object.entries(r.resp_sample).slice(0, 12).map(([k, v]) => `${k} = ${v}`).join('\n')}
{Object.keys(r.resp_sample).length > 12 ? `\n… +${Object.keys(r.resp_sample).length - 12} campos más` : ''}</pre>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                  <div style={{ color: dim, marginTop: 8, fontSize: 11 }}>
                    {result.transpile_mode === 'pure'
                      ? 'Python puro transaccional: procesa 1 mensaje a la vez (sin Spark). “Probar transacción” genera lookups + mensajes sintéticos y lo ejecuta.'
                      : 'El .zip trae el job completo, el harness de prueba (setup.sh/run.sh) y datos de ejemplo.'}
                  </div>
                </div>
              </div>
              )
            })()
          ) : (
          <div ref={dagRef} style={{
            flex: codeOnly ? '0 0 0' : 1, position: 'relative', minHeight: 0,
            display: codeOnly ? 'none' : 'block',
          }}>
            {/* En modo "Solo código" NO montamos nada del DAG: con display:none
                React igual montaria ReactFlow y, con cientos de nodos, cuelga el
                navegador (pantalla en blanco). Al no renderizarlo, no hay costo. */}
            {!codeOnly && result?.nodes?.length > 0 && (
              <button onClick={() => setExpandedPanel('dag')} style={{
                position: 'absolute', top: 10, right: 10, zIndex: 10,
                padding: '6px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                background: t.card, border: `1px solid ${t.border}`, color: t.muted,
                display: 'flex', alignItems: 'center', gap: 4,
              }}>🔲 Fullscreen</button>
            )}
            {codeOnly ? null : (
             result?.nodes?.length > 0 && result.nodes.length > DAG_RENDER_LIMIT && !forceDag ? (
              // Grafo MUY grande: no renderizar ReactFlow (congela la UI). Mostrar
              // aviso con stats y permitir forzar bajo advertencia.
              <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center',
                justifyContent: 'center', gap: 14, padding: 24, textAlign: 'center' }}>
                <span style={{ fontSize: 44 }}>🗺️</span>
                <span style={{ fontSize: 16, fontWeight: 700, color: t.text }}>
                  Grafo muy grande para dibujar: {result.nodes_truncated ? result.total_nodes : result.nodes.length} nodos
                  {!result.nodes_truncated && <> · {result.edges?.length || 0} edges</>}
                </span>
                <span style={{ fontSize: 13, color: t.muted, maxWidth: 540, lineHeight: 1.5 }}>
                  {result.nodes_truncated
                    ? `El grafo tiene ${result.total_nodes} nodos. Para no congelar el navegador solo se cargaron los primeros ${result.nodes.length} para visualizar. La compilación SÍ procesó el grafo COMPLETO: el código de abajo está entero y es descargable.`
                    : `Dibujar más de ${DAG_RENDER_LIMIT} nodos congela el navegador. La compilación SÍ funcionó (el código está abajo y es descargable). Usa el buscador del DAG en pantalla completa, o fuérzalo bajo tu riesgo.`}
                </span>
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', justifyContent: 'center' }}>
                  <button onClick={() => { setForceDag(true); }} style={{
                    padding: '10px 18px', borderRadius: 8, cursor: 'pointer', fontSize: 13, fontWeight: 700,
                    background: '#f59e0b', color: '#000', border: 'none',
                  }}>⚠️ Dibujar {result.nodes.length} nodos cargados</button>
                  {result.code && (
                    <button onClick={downloadCode} style={{
                      padding: '10px 18px', borderRadius: 8, cursor: 'pointer', fontSize: 13, fontWeight: 700,
                      background: '#22c55e', color: '#000', border: 'none',
                    }}>📥 Descargar código</button>
                  )}
                </div>
              </div>
            ) : result?.nodes?.length > 0
              ? <DagViewer data={result} theme={t} onEditNode={(nodeId, newRule) => {
                  // Update the node rule in result and recompile
                  const updatedNodes = result.nodes.map(n =>
                    n.id === nodeId ? { ...n, rule: { ...n.rule, ...newRule } } : n
                  )
                  const updatedResult = { ...result, nodes: updatedNodes }
                  setResult(updatedResult)

                  // Build XFR from updated rules and recompile
                  let xfr = ''
                  updatedNodes.forEach(n => {
                    const r = n.rule || {}
                    const hasRule = Object.values(r).some(v => v)
                    if (!hasRule) return
                    xfr += `${n.name}:\n`
                    Object.entries(r).forEach(([k, v]) => { if (v) xfr += `  ${k} ${v}\n` })
                    xfr += '\n'
                  })

                  // Build MP from nodes/edges
                  let mp = ''
                  updatedNodes.forEach(n => { mp += `NODE ${n.name} : ${n.type}\n` })
                  mp += '\n'
                  result.edges.forEach(e => { mp += `${e.from} -> ${e.to}\n` })

                  const form = new FormData()
                  form.append('mp', new File([mp], 'edited.mp'))
                  if (xfr.trim()) form.append('xfr', new File([xfr], 'edited.xfr'))
                  form.append('target', target)

                  setLoading(true)
                  const startTime = Date.now()
                  fetch(COMPILE_URL, { method: 'POST', body: form })
                    .then(res => res.json())
                    .then(data => { setCompileTime(Date.now() - startTime); setResult(data) })
                    .finally(() => setLoading(false))
                }} />
              : <div style={{
                  position: 'absolute', inset: 0, display: 'flex',
                  alignItems: 'center', justifyContent: 'center', color: t.dim, fontSize: 14,
                }}>Upload a .mp file and click Compile to visualize the DAG</div>
            )}
          </div>
          )}

          {/* DB Sources Alert — Two Programs */}
          {result?.has_db_sources && (
            <div style={{
              borderTop: `1px solid #f59e0b40`, background: '#f59e0b08',
              padding: '12px 20px', display: 'flex', alignItems: 'center', gap: 16,
            }}>
              <span style={{ fontSize: 24 }}>🗄️</span>
              <div style={{ flex: 1 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: '#f59e0b' }}>
                  Se detectaron {result.db_sources_count} fuente(s) de base de datos — Se generan 2 programas
                </div>
                <div style={{ fontSize: 11, color: t.dim, marginTop: 2 }}>
                  Programa 1: Extractor (DB → S3) | Programa 2: Transformer (S3 → S3)
                </div>
              </div>
              <button onClick={() => {
                const blob = new Blob([result.extractor_code], { type: 'text/plain' })
                const url = URL.createObjectURL(blob); const a = document.createElement('a')
                a.href = url; a.download = 'bnx_extractor_job.py'; a.click(); URL.revokeObjectURL(url)
              }} style={{
                padding: '8px 16px', borderRadius: 6, cursor: 'pointer',
                background: '#f59e0b', color: '#000', border: 'none', fontSize: 12, fontWeight: 700,
              }}>📥 Extractor</button>
              <button onClick={() => {
                const code = result.code || '# No transform code generated'
                const blob = new Blob([code], { type: 'text/plain' })
                const url = URL.createObjectURL(blob); const a = document.createElement('a')
                a.href = url; a.download = `bnx_${target}_transform_job.py`; a.click(); URL.revokeObjectURL(url)
              }} style={{
                padding: '8px 16px', borderRadius: 6, cursor: 'pointer',
                background: '#22c55e', color: '#000', border: 'none', fontSize: 12, fontWeight: 700,
              }}>📥 Transformer</button>
            </div>
          )}

          {/* Code panel */}
          {result?.code && (
            <div style={{
              borderTop: `1px solid ${t.border}`, background: t.codeBg,
              display: 'flex', flexDirection: 'column', overflow: 'hidden',
              // En modo "Solo código" el panel ocupa todo el espacio disponible.
              flex: codeOnly ? 1 : 'none',
              height: codeOnly ? 'auto' : (codeOpen ? '50vh' : 36),
              transition: 'height .3s ease',
            }}>
              <div
                style={{
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                  padding: '8px 16px', background: t.sidebar, cursor: 'pointer',
                  borderBottom: `1px solid ${t.border}`,
                }}
                onClick={() => setCodeOpen(o => !o)}
              >
                <span style={{ fontSize: 14, color: t.muted, textTransform: 'uppercase', letterSpacing: 1 }}>
                  {result.refactor
                    ? `🔄 Refactored Code (${result.refactored_lines} lines — ${result.total_changes} changes)`
                    : `Generated ${target === 'flink' ? 'Flink' : target === 'spark' ? 'Spark' : 'Glue'} Code (${result.code.split('\n').length} lines)`
                  }
                </span>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <button
                    style={{ ...iconBtn, padding: '4px 10px', fontSize: 13 }}
                    onClick={(e) => { e.stopPropagation(); setExpandedPanel('code') }}
                  >🔲 Fullscreen</button>
                  <button
                    style={{ ...iconBtn, padding: '4px 10px', fontSize: 13 }}
                    onClick={(e) => { e.stopPropagation(); downloadCode() }}
                  >📥 Download</button>
                  <button style={{
                    fontSize: 13, color: t.accent, background: 'none',
                    border: `1px solid ${t.accentBorder}`, borderRadius: 4, padding: '4px 10px', cursor: 'pointer',
                  }}>
                    {codeOpen ? '▼ Collapse' : '▲ Expand'}
                  </button>
                </div>
              </div>
              {(codeOpen || codeOnly) && (
                // Umbral alto (200 KB): el codigo generado SIEMPRE se ve salvo que
                // sea gigantesco de verdad. 11 KB (COBOL grande) se muestra sin problema.
                result.code && result.code.length > 200000 ? (
                  <div style={{ padding: 20, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12, flex: 1, justifyContent: 'center' }}>
                    <style>{`@keyframes blink { 0%,100%{opacity:1} 50%{opacity:0.4} }`}</style>
                    <span style={{ fontSize: 48 }}>⚠️</span>
                    <span style={{ fontSize: 16, color: t.text, fontWeight: 700, textAlign: 'center' }}>
                      CÓDIGO MUY GRANDE — DESCARGA REQUERIDA
                    </span>
                    <span style={{ fontSize: 13, color: t.muted, textAlign: 'center' }}>
                      {result.code.split('\n').length} líneas · {(result.code.length / 1024).toFixed(1)} KB — El código no se puede mostrar en pantalla
                    </span>
                    <button onClick={() => {
                      const blob = new Blob([result.code], { type: 'text/plain' })
                      const url = URL.createObjectURL(blob)
                      const a = document.createElement('a')
                      a.href = url; a.download = `bnx_${target}_job.py`; a.click()
                      URL.revokeObjectURL(url)
                    }} style={{
                      padding: '14px 32px', borderRadius: 8, cursor: 'pointer',
                      background: '#22c55e', color: '#000', border: 'none',
                      fontSize: 16, fontWeight: 700,
                      animation: 'blink 1.5s ease-in-out infinite',
                      boxShadow: '0 0 20px rgba(34,197,94,0.4)',
                    }}>📥 DESCARGAR CÓDIGO AQUÍ</button>
                    <pre style={{
                      padding: 12, fontSize: 11, color: t.dim,
                      fontFamily: 'monospace', whiteSpace: 'pre', overflowY: 'auto',
                      maxHeight: 120, width: '100%', margin: 0,
                      background: t.bg || '#0f1117', borderRadius: 6,
                      border: `1px solid ${t.border}`,
                    }}>{result.code.slice(0, 600)}...{'\n\n'}# ... ({result.code.split('\n').length - 15} líneas más)</pre>
                  </div>
                ) : (
                  <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflowY: 'auto' }}>
                    {/* Analizar/editar calidad del codigo Spark generado (solo target spark) */}
                    {target === 'spark' && !result.refactor && (
                      <div style={{ padding: '8px 16px 0' }}>
                        <CodeQualityPanel theme={t} code={result.code}
                          onApply={(c) => setResult(prev => ({ ...prev, code: c }))} />
                      </div>
                    )}
                    {/* PAGINACION del codigo completo (cuando es enorme). La vista
                        inicial trae el inicio; estos controles navegan el resto
                        sin truncar ni colgar el navegador. */}
                    {result.code_truncated && result.code_page_url && (
                      <div style={{
                        display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
                        padding: '8px 16px', borderBottom: `1px solid ${t.border}`,
                        background: t.sidebar, fontSize: 12, color: t.muted,
                      }}>
                        <button disabled={codePageLoading || (codePage?.page || 1) <= 1}
                          onClick={() => fetchCodePage((codePage?.page || 1) - 1)}
                          style={{ padding: '4px 10px', borderRadius: 6, cursor: 'pointer',
                            background: t.card, border: `1px solid ${t.border}`, color: t.text }}>
                          ◀ Anterior
                        </button>
                        <span>
                          {codePage
                            ? <>Página <b>{codePage.page}</b> / {codePage.pages} · líneas {codePage.start + 1}–{codePage.start + codePage.code.split('\n').length}</>
                            : <>Mostrando el inicio · {(result.code_total_lines || 0).toLocaleString()} líneas en total</>}
                        </span>
                        <button disabled={codePageLoading || (codePage && codePage.page >= codePage.pages)}
                          onClick={() => fetchCodePage(codePage ? codePage.page + 1 : 2)}
                          style={{ padding: '4px 10px', borderRadius: 6, cursor: 'pointer',
                            background: t.card, border: `1px solid ${t.border}`, color: t.text }}>
                          Siguiente ▶
                        </button>
                        {codePage && (
                          <button onClick={() => setCodePage(null)}
                            style={{ padding: '4px 10px', borderRadius: 6, cursor: 'pointer',
                              background: 'transparent', border: `1px solid ${t.border}`, color: t.dim }}>
                            ↩ Volver al inicio
                          </button>
                        )}
                        {codePageLoading && <span style={{ color: t.accent }}>cargando…</span>}
                      </div>
                    )}
                    <pre style={{
                      padding: 16, fontSize: 14, color: t.muted,
                      fontFamily: 'monospace', whiteSpace: 'pre', overflowY: 'auto',
                      flex: 1, lineHeight: 1.6, margin: 0,
                    }}>{codePage ? codePage.code : result.code}</pre>
                  </div>
                )
              )}
            </div>
          )}
        </div>
        </>
        )}
      </div>
    </div>
  )
}

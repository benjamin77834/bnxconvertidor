import { useState } from 'react'
// Guia "Correr en YARN (cluster)" del paquete Framework MLOps v2 (Cloudera, spark3-submit).
// Comandos verificados contra src/mlops_pkg.py (run.sh, probe_workers.py y main.py del paquete).
// --source = NOMBRE DEL JOB del banco (rps_datapull...), nunca un archivo (main.py).
// Sin datos del banco: solo placeholders entre < >.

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

export default function GuiaYarnPanel({ t, fuentes }) {
  const [open, setOpen] = useState(false)
  const lista = (fuentes || []).filter(n => n && n !== 'main')
  const src = lista[0] || '<job_del_banco>'
  const h = { fontSize: 13, fontWeight: 700, color: t.text || '#e2e8f0', marginTop: 12 }
  const p = { fontSize: 12.5, color: t.muted || '#94a3b8', margin: '4px 0', lineHeight: 1.5 }
  return (
    <div style={{ marginTop: 14, borderTop: `1px solid ${t.border || '#334155'}`, paddingTop: 12 }}>
      <button onClick={() => setOpen(o => !o)} style={{
        background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 13, fontWeight: 700, color: t.text || '#e2e8f0',
      }}>{open ? '▾' : '▸'} 🚀 Correr en YARN (clúster)</button>
      {open && (
        <div style={{ marginTop: 6 }}>
          <p style={p}>Guía para el servidor del banco (RHEL 8, Python 3.11, Cloudera con <code>spark3-submit</code>). Los comandos se ejecutan en el edge node, dentro de la carpeta del paquete.</p>

          <div style={h}>1. Regenerar el paquete (Python 3.11)</div>
          <p style={p}>Genera el paquete de nuevo desde este portal con destino Python 3.11 y descárgalo. El ZIP incluye <code>probe_workers.py</code> y un <code>run.sh</code> que usa el Python de los nodos si ya tiene numpy/pandas (si no, envía las librerías del venv).</p>

          <div style={h}>2. Probar qué Python ven los nodos</div>
          <p style={p}>No instala nada ni toca datos. Correr sin exportar <code>PYSPARK_PYTHON</code>.</p>
          <Cmd t={t} texto="spark3-submit --master yarn --deploy-mode client probe_workers.py" />
          <p style={p}>Al final imprime la línea exacta <code>BNX_EXECUTOR_PYTHON=&lt;ruta&gt;</code> si los nodos ya tienen Python 3.11 con <code>numpy=True</code> y <code>pandas=True</code>. Cópiala tal cual al paso 3. Si los nodos no tienen numpy/pandas, no pongas esa variable: <code>run.sh</code> envía las librerías.</p>
          <p style={p}>Si falla con «different version», prueba con otro Python 3.11 de los nodos:</p>
          <Cmd t={t} texto="spark3-submit --master yarn --deploy-mode client --conf spark.pyspark.python=<ruta_python3.11_de_los_nodos> probe_workers.py" />

          <div style={h}>3. Correr un job del banco en YARN</div>
          <p style={p}><code>--source</code> es el <b>nombre del job</b> del banco, no un archivo ni <code>main</code>. Con <code>--settings</code> y <code>--env</code> corre el job real (sin <code>--source</code> corren todos, el pivote primero).{lista.length > 0 ? ' Jobs de este paquete: ' : ' Los nombres válidos los lista el error si te equivocas.'}{lista.length > 0 && lista.map((n, i) => <span key={n}>{i > 0 ? ', ' : ''}<code>{n}</code></span>)}</p>
          <Cmd t={t} texto={`BNX_EXECUTOR_PYTHON=<ruta_python_de_los_nodos> BNX_SPARK=cluster bash run.sh --settings <ruta>/bin/settings --env prod --source ${src}`} />
          <p style={p}>Corre <code>pivot</code>, <code>datapull</code> y <code>score</code> con los <b>mismos</b> <code>--settings</code> (los de este paquete), <code>--env</code>, <code>--cohort</code> y <code>--fid</code>. En modo real el paquete avisa si el FID es «demo»/no se pasó o si <code>--settings</code> es de otro paquete, y el score no corre si las carpetas <code>vector_assembler</code> del datapull faltan, están vacías, son de otro cohort o más viejas que el pivote (se omite a propósito con <code>BNX_SKIP_PRECHECK_UPSTREAM=1</code>).</p>
          <p style={p}><b>Cadena completa (recomendado):</b> un solo comando corre todos los jobs del modelo en orden (pivote, datapull, score), con los mismos <code>--settings</code>, <code>--env</code>, <code>--cohort</code> y <code>--fid</code>. Se detiene en el primer job que falla e imprime un resumen. <code>&lt;modelo&gt;</code> es la parte del nombre del job antes del guion bajo (en <code>rps_pivot</code>, <code>rps</code>).</p>
          <Cmd t={t} texto="BNX_EXECUTOR_PYTHON=<ruta_python_de_los_nodos> BNX_SPARK=cluster bash run.sh --cadena <modelo> --settings <ruta>/bin/settings --env prod --cohort <AAAAMM> --fid <fid>" />
          <ul style={{ ...p, paddingLeft: 18 }}>
            <li><b>Limpieza por cohort (modo real):</b> al empezar el primer job de un modelo en esa corrida (pivote, o datapull si corres solo datapull), el paquete <b>mueve, no borra</b>, <code>working_path/&lt;cohort&gt;</code> a <code>working_path/&lt;cohort&gt;_respaldo_&lt;AAAAMMDD_HHMMSS&gt;</code>. Solo toca ese cohort: otros cohorts y las tablas finales (historial de score) no se tocan. Si corres solo datapull se conserva la carpeta del pivote. Si corres solo score no se limpia nada. Si no se puede mover (permisos), se detiene con un mensaje y no sigue sobre datos viejos. En DEMO no toca HDFS. Se desactiva con <code>BNX_SKIP_CLEAN_COHORT=1</code>.</li>
            <li><b>Restaurar:</b> el paquete imprime el comando exacto. Es: <code>hdfs dfs -mv &lt;working_path&gt;/&lt;cohort&gt; &lt;working_path&gt;/&lt;cohort&gt;_nuevo_&lt;fecha&gt;</code> (solo si la corrida nueva ya creó la carpeta) y luego <code>hdfs dfs -mv &lt;working_path&gt;/&lt;cohort&gt;_respaldo_&lt;fecha&gt; &lt;working_path&gt;/&lt;cohort&gt;</code>. Los respaldos ocupan espacio: bórralos tú cuando ya no los necesites.</li>
            <li><b>Verificación de vintage antes del score:</b> compara <code>select distinct vintage</code> del pivote contra cada <code>vector_assembler</code>. Si difieren (el join dejaría todas las features en NULL), el score no corre y el mensaje lista ambos conjuntos. Solución: correr la cadena de nuevo para ese cohort. Se omite con <code>BNX_SKIP_PRECHECK_UPSTREAM=1</code>.</li>
          </ul>
          <ul style={{ ...p, paddingLeft: 18 }}>
            <li><code>BNX_EXECUTOR_PYTHON</code> es la línea que imprimió el paso 2. Con ella <code>run.sh</code> usa ese Python en los executors y no envía el venv. Sin ella, <code>run.sh</code> hace el mismo probe y, si los nodos tienen numpy/pandas, también lo usa solo.</li>
            <li>Si los nodos no tienen numpy/pandas: quita esa variable y agrega <code>BNX_DEPS_HDFS=hdfs:///user/&lt;usuario&gt;/bnx/deps</code>. La primera corrida sube las librerías (<code>bnxdeps_&lt;hash&gt;.tgz</code>) a HDFS y las siguientes las reutilizan. No se instala nada en los nodos.</li>
            <li>Si el Python de los workers no sirve y las UDF simples (<code>quita_acentos</code>, <code>rmeans</code>, <code>rt_mod</code>, <code>df_mod</code>) se pueden reemplazar, se cambian solas por expresiones nativas de Spark (<code>BNX_UDF_NATIVAS</code>, automático; <code>BNX_UDF_NATIVAS=0</code> lo apaga).</li>
            <li><code>run.sh</code> imprime «python de los EXECUTORS» al arrancar. Los executors nunca reciben el Python del <code>.venv</code> (solo existe en el edge): si <code>PYSPARK_PYTHON</code> o <code>BNX_EXECUTOR_PYTHON</code> apuntan al <code>.venv</code>, lo ignora o aborta con un mensaje. Si ves <code>Cannot run program ".../.venv/bin/python": error=2</code>, regenera el paquete y usa <code>BNX_EXECUTOR_PYTHON</code>. Si quedó una carpeta de salida a medias en HDFS (<code>working_path/&lt;periodo&gt;/...</code>), bórrala antes de volver a correr.</li>
            <li><code>BNX_DEPS_ENVIAR=1</code> fuerza enviar el venv aunque los nodos ya tengan numpy/pandas.</li>
          </ul>

          <div style={h}>4. Rutas de salida y temporales en HDFS</div>
          <p style={p}>Un job del banco escribe donde dicen sus settings (<code>general_root</code> de <code>jobs.json</code>): esa ruta HDFS debe ser tuya. Para bajar tablas con un <code>--config</code> usa <code>--base-path &lt;ruta HDFS&gt;</code> (o <code>BNX_BASE_PATH</code>). Si ves «SIN PERMISO de escritura», cambia a una ruta donde puedas escribir. Los temporales del modo DEMO (sin <code>--source</code> de un job) usan tu HOME en HDFS (<code>/user/&lt;usuario&gt;/.bnx_tmp</code>), nunca la carpeta del paquete; se cambian con:</p>
          <Cmd t={t} texto="BNX_HDFS_TMP=/user/<usuario>/bnx_tmp BNX_SPARK=cluster bash run.sh" />

          <div style={h}>5. Limpiar dependencias viejas en HDFS</div>
          <Cmd t={t} texto="BNX_DEPS_HDFS=hdfs:///user/<usuario>/bnx/deps bash run.sh --limpiar-deps-hdfs" />
          <p style={p}>Borra los <code>bnxdeps_*.tgz</code> que no son del entorno actual. Pide confirmación en terminal; sin terminal solo lista (<code>BNX_LIMPIAR_SI=1</code> confirma).</p>

          <div style={h}>6. Encontrar tu corrida en el portal de Hadoop</div>
          <p style={p}>En YARN la app se llama <code>MLOps_&lt;modelo&gt;_&lt;job&gt;_&lt;cohort&gt;_&lt;env&gt;</code> y lleva los tags <code>bnx, mlops, &lt;modelo&gt;, &lt;job&gt;, &lt;cohort&gt;, &lt;env&gt;</code>. Los mini jobs de verificación (probe de executors) llevan el sufijo <code>_probe</code>: no son el job real. Al arrancar y al terminar cada job, el paquete imprime las líneas <code>[yarn]</code> con el nombre, el <code>applicationId</code> y la URL del ResourceManager.</p>
          <ul style={{ ...p, paddingLeft: 18 }}>
            <li><b>Portal (ResourceManager):</b> menú <code>Applications</code> &gt; <code>All applications</code> (no «Running»: una corrida terminada solo sale ahí) &gt; caja <code>Search</code>: escribe el nombre, el modelo, el <code>applicationId</code> o un tag. La columna <code>Queue</code> muestra la cola.</li>
            <li><b>Consola:</b> filtra por tag o por nombre.</li>
          </ul>
          <Cmd t={t} texto="yarn application -list -appStates ALL -appTags mlops" />
          <Cmd t={t} texto="yarn application -list -appStates ALL | grep <modelo>" />
          <p style={p}>Para cambiar el nombre o la cola sin tocar el <code>spark.json</code> del banco (la variable o el flag ganan sobre el <code>spark.json</code>; <code>run.sh</code> imprime <code>cola=... (origen)</code>). El nombre admite <code>{'{modelo} {job} {cohort} {env}'}</code>:</p>
          <Cmd t={t} texto="BNX_APP_NAME='MLOps_{modelo}_{job}_{cohort}' BNX_YARN_QUEUE=<cola> BNX_SPARK=cluster bash run.sh --cadena <modelo> --settings <ruta>/bin/settings --env prod --cohort <AAAAMM> --fid <fid>" />
          <p style={p}>Equivalentes: <code>--app-name</code> y <code>--yarn-queue</code>. Tags extra: <code>BNX_YARN_TAGS=a,b</code>. Si el <code>spark.json</code> del banco trae <code>spark.app.name</code>, se respeta salvo que fijes <code>BNX_APP_NAME</code>.</p>
          <div style={h}>7. Qué mandar si falla</div>
          <ul style={{ ...p, paddingLeft: 18 }}>
            <li>La salida completa del paso 2.</li>
            <li>El log completo de la corrida de <code>run.sh</code>.</li>
            <li>El <code>application_id</code> de YARN (<code>application_…</code>).</li>
          </ul>
        </div>
      )}
    </div>
  )
}

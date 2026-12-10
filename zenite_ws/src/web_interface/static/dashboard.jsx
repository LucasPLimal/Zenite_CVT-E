// Dashboard do Zênite: 3 indicadores + 3 gráficos (React + Recharts).
// Lê /api/dashboard/missoes e /api/dashboard/missoes/<id>/trajetoria.

if (!window.React || !window.ReactDOM || !window.Recharts) {
  document.getElementById('root').innerHTML =
    '<p class="dash-vazio dash-erro">Não foi possível carregar o React/Recharts. ' +
    'Confira a conexão com a internet e recarregue a página.</p>';
  throw new Error('React/Recharts não carregaram');
}

const { useState, useEffect, useMemo, useCallback } = React;
const {
  ResponsiveContainer, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip,
  PieChart, Pie, Cell, ScatterChart, Scatter, ZAxis, ReferenceDot,
} = Recharts;

const REFRESH_MS = 10000;

const STATUS = {
  1: { nome: 'Em andamento', cor: '#eab308' },
  2: { nome: 'Não concluída', cor: '#ef4444' },
  3: { nome: 'Concluída', cor: '#22c55e' },
};

const COR_BARRAS = '#a78bfa';
const COR_TRAJETO = '#38bdf8';
const COR_INICIO = '#a78bfa';
const COR_ALVO = '#f472b6';

// ---------------------------------------------------------------- cálculos
// (funções puras, sem React)

const pad = (n) => String(n).padStart(2, '0');
const fmtDiaMes = (d) => `${pad(d.getDate())}/${pad(d.getMonth() + 1)}`;
const fmtHora = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;

function contarPorStatus(missoes) {
  const c = { 1: 0, 2: 0, 3: 0 };
  for (const m of missoes) if (c[m.status] !== undefined) c[m.status] += 1;
  return c;
}

// Realizadas = todas as missões registradas.
// Taxa de sucesso = concluídas / finalizadas (concluídas + não concluídas);
// as que ainda estão em andamento não entram na conta.
function indicadores(missoes) {
  const c = contarPorStatus(missoes);
  const finalizadas = c[2] + c[3];
  return {
    realizadas: missoes.length,
    concluidas: c[3],
    taxa: finalizadas > 0 ? (c[3] / finalizadas) * 100 : null,
  };
}

function missoesPorDia(missoes) {
  if (!missoes.length) return [];
  const contagem = {};
  let min = Infinity;
  let max = -Infinity;
  for (const m of missoes) {
    const d = new Date(m.inicio);
    d.setHours(0, 0, 0, 0);
    const t = d.getTime();
    contagem[t] = (contagem[t] || 0) + 1;
    min = Math.min(min, t);
    max = Math.max(max, t);
  }
  const limite = new Date(max);
  limite.setDate(limite.getDate() - 59);               // no máximo 60 dias
  const dados = [];
  for (let d = new Date(Math.max(min, limite.getTime()));
       d.getTime() <= max; d.setDate(d.getDate() + 1)) {
    dados.push({ rotulo: fmtDiaMes(d), missoes: contagem[d.getTime()] || 0 });
  }
  return dados;
}

// Horas (0–23) do dia da missão mais recente.
function missoesPorHora(missoes) {
  if (!missoes.length) return { dia: '', dados: [] };
  const ultimo = new Date(Math.max(...missoes.map((m) => new Date(m.inicio).getTime())));
  const dia = fmtDiaMes(ultimo);
  const horas = Array.from({ length: 24 }, (_, h) => ({ rotulo: `${pad(h)}h`, missoes: 0 }));
  for (const m of missoes) {
    const d = new Date(m.inicio);
    if (fmtDiaMes(d) === dia && d.getFullYear() === ultimo.getFullYear()) {
      horas[d.getHours()].missoes += 1;
    }
  }
  return { dia, dados: horas };
}

// Mesmo tamanho nos dois eixos, para a trajetória não ficar deformada.
function dominioIgual(pontos) {
  const xs = pontos.map((p) => p[0]);
  const ys = pontos.map((p) => p[1]);
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minY = Math.min(...ys), maxY = Math.max(...ys);
  const span = Math.max(maxX - minX, maxY - minY, 0.5) * 1.15;
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  return { x: [cx - span / 2, cx + span / 2], y: [cy - span / 2, cy + span / 2], span };
}

// ---------------------------------------------------------------- dados

async function getJSON(url) {
  const r = await fetch(url, { headers: { Accept: 'application/json' } });
  if (r.status === 401) {
    window.location.href = '/login';
    throw new Error('Sessão expirada');
  }
  if (!r.ok) throw new Error(`Erro ${r.status} ao ler ${url}`);
  return r.json();
}

// ---------------------------------------------------------------- visual

const tooltipProps = {
  contentStyle: {
    background: 'var(--tip-bg)', color: 'var(--tip-fg)',
    border: '1px solid var(--tip-border)', borderRadius: 8,
  },
  labelStyle: { color: 'var(--tip-fg)' },
  itemStyle: { color: 'var(--tip-fg)' },
};
const tickProps = { fill: 'currentColor', fontSize: 12 };
const gridProps = { stroke: 'currentColor', strokeOpacity: 0.15 };

function Indicador({ titulo, valor, nota }) {
  return (
    <div className="sectionTab">
      <h2>{titulo}</h2>
      <div className="kpi-valor">{valor}</div>
      {nota && <div className="kpi-nota">{nota}</div>}
    </div>
  );
}

function GraficoMissoesPorTempo({ missoes }) {
  const [agrupar, setAgrupar] = useState('dia');
  const porHora = useMemo(() => missoesPorHora(missoes), [missoes]);
  const dados = agrupar === 'dia' ? missoesPorDia(missoes) : porHora.dados;

  return (
    <section className="sectionTab dash-card">
      <h2>Missões por tempo</h2>
      <div className="dash-seg">
        <button type="button" className="buttonSecondary" aria-pressed={agrupar === 'dia'}
                onClick={() => setAgrupar('dia')}>Por dia</button>
        <button type="button" className="buttonSecondary" aria-pressed={agrupar === 'hora'}
                onClick={() => setAgrupar('hora')}>Por hora</button>
      </div>
      {agrupar === 'hora' && porHora.dia && (
        <div className="dash-nota">Horas do dia {porHora.dia} (missão mais recente)</div>
      )}
      {dados.length === 0 ? (
        <p className="dash-vazio">Ainda não há missões.</p>
      ) : (
        <ResponsiveContainer width="100%" height={260}>
          <BarChart data={dados} margin={{ top: 8, right: 8, left: -16, bottom: 0 }}>
            <CartesianGrid {...gridProps} vertical={false} />
            <XAxis dataKey="rotulo" tick={tickProps} stroke="currentColor"
                   interval="preserveStartEnd" />
            <YAxis allowDecimals={false} tick={tickProps} stroke="currentColor" />
            <Tooltip {...tooltipProps} cursor={{ fill: 'currentColor', fillOpacity: 0.1 }} />
            <Bar dataKey="missoes" name="Missões" fill={COR_BARRAS}
                 radius={[4, 4, 0, 0]} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      )}
    </section>
  );
}

function GraficoStatus({ missoes }) {
  const c = contarPorStatus(missoes);
  const total = missoes.length;
  const dados = [3, 2, 1]
    .map((s) => ({ status: s, name: STATUS[s].nome, value: c[s], cor: STATUS[s].cor }))
    .filter((d) => d.value > 0);

  return (
    <section className="sectionTab dash-card">
      <h2>Status das missões</h2>
      {total === 0 ? (
        <p className="dash-vazio">Ainda não há missões.</p>
      ) : (
        <>
          <ResponsiveContainer width="100%" height={240}>
            <PieChart>
              <Pie data={dados} dataKey="value" nameKey="name" outerRadius="85%"
                   stroke="none" isAnimationActive={false}>
                {dados.map((d) => <Cell key={d.status} fill={d.cor} />)}
              </Pie>
              <Tooltip {...tooltipProps} />
            </PieChart>
          </ResponsiveContainer>
          <ul className="dash-legenda">
            {dados.map((d) => (
              <li key={d.status}>
                <i style={{ background: d.cor }} />
                {d.name}: {d.value} ({Math.round((d.value / total) * 100)}%)
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function GraficoTrajetoria({ missoes, selecionada, setSelecionada, trajetoria }) {
  const missao = missoes.find((m) => m.id === selecionada);
  const pontos = trajetoria.map((p) => ({ x: p.x, y: p.y }));
  const inicio = pontos[0];
  const alvo = missao && missao.destino_x != null && missao.destino_y != null
    ? { x: missao.destino_x, y: missao.destino_y } : null;

  const dom = useMemo(() => {
    const todos = pontos.map((p) => [p.x, p.y]);
    if (alvo) todos.push([alvo.x, alvo.y]);
    return todos.length ? dominioIgual(todos) : null;
  }, [trajetoria, missao]);

  const casas = dom && dom.span < 2 ? 2 : 1;
  const fmt = (v) => Number(v).toFixed(casas);

  return (
    <section className="sectionTab dash-card">
      <h2>Trajetória do robô</h2>
      {missoes.length === 0 ? (
        <p className="dash-vazio">Ainda não há missões.</p>
      ) : (
        <>
          <select className="dash-select" value={selecionada ?? ''}
                  onChange={(e) => setSelecionada(Number(e.target.value))}
                  aria-label="Escolher missão">
            {missoes.map((m) => (
              <option key={m.id} value={m.id}>
                {`#${m.id} — ${fmtDiaMes(new Date(m.inicio))} ${fmtHora(new Date(m.inicio))} — ${STATUS[m.status].nome}`}
              </option>
            ))}
          </select>
          {pontos.length === 0 ? (
            <p className="dash-vazio">Esta missão não tem posições gravadas.</p>
          ) : (
            <div className="dash-traj">
              <ResponsiveContainer width="100%" aspect={1}>
                <ScatterChart margin={{ top: 16, right: 16, left: 0, bottom: 16 }}>
                  <CartesianGrid {...gridProps} />
                  <XAxis type="number" dataKey="x" name="x" domain={dom.x} allowDataOverflow
                         tickFormatter={fmt} tick={tickProps} stroke="currentColor"
                         label={{ value: 'x (m)', position: 'insideBottom', offset: -8, fill: 'currentColor' }} />
                  <YAxis type="number" dataKey="y" name="y" domain={dom.y} allowDataOverflow
                         tickFormatter={fmt} tick={tickProps} stroke="currentColor"
                         label={{ value: 'y (m)', angle: -90, position: 'insideLeft', fill: 'currentColor' }} />
                  <ZAxis range={[28, 28]} />
                  <Tooltip {...tooltipProps} cursor={{ strokeDasharray: '3 3' }}
                           formatter={(v) => `${Number(v).toFixed(3)} m`} />
                  <Scatter data={pontos} name="Trajetória" fill={COR_TRAJETO}
                           line={{ stroke: COR_TRAJETO, strokeWidth: 2 }} lineType="joint"
                           isAnimationActive={false} />
                  {inicio && (
                    <ReferenceDot x={inicio.x} y={inicio.y} r={7} fill={COR_INICIO}
                                  stroke="none" ifOverflow="visible"
                                  label={{ value: 'Início', position: 'top', fill: 'currentColor', fontSize: 12 }} />
                  )}
                  {alvo && (
                    <ReferenceDot x={alvo.x} y={alvo.y} r={7} fill={COR_ALVO}
                                  stroke="none" ifOverflow="visible"
                                  label={{ value: 'Alvo', position: 'top', fill: 'currentColor', fontSize: 12 }} />
                  )}
                </ScatterChart>
              </ResponsiveContainer>
            </div>
          )}
        </>
      )}
    </section>
  );
}

function App() {
  const [missoes, setMissoes] = useState(null);
  const [erro, setErro] = useState(null);
  const [selecionada, setSelecionada] = useState(null);
  const [trajetoria, setTrajetoria] = useState([]);

  const carregar = useCallback(async () => {
    try {
      setMissoes(await getJSON('/api/dashboard/missoes'));
      setErro(null);
      const el = document.getElementById('dash-atualizado');
      if (el) el.textContent = `Atualizado às ${new Date().toLocaleTimeString()}`;
    } catch (e) {
      setErro(e.message);
    }
  }, []);

  useEffect(() => {
    carregar();
    const timer = setInterval(carregar, REFRESH_MS);
    const botao = document.getElementById('dash-atualizar');
    if (botao) botao.addEventListener('click', carregar);
    return () => {
      clearInterval(timer);
      if (botao) botao.removeEventListener('click', carregar);
    };
  }, [carregar]);

  // Por padrão mostra a trajetória da missão mais recente.
  useEffect(() => {
    if (missoes && missoes.length && !missoes.some((m) => m.id === selecionada)) {
      setSelecionada(missoes[0].id);
    }
  }, [missoes, selecionada]);

  useEffect(() => {
    if (selecionada == null) { setTrajetoria([]); return undefined; }
    let ativo = true;
    getJSON(`/api/dashboard/missoes/${selecionada}/trajetoria`)
      .then((d) => { if (ativo) setTrajetoria(d); })
      .catch(() => {});
    return () => { ativo = false; };
  }, [selecionada, missoes]);

  if (!missoes) {
    return erro
      ? <p className="dash-vazio dash-erro">{erro}</p>
      : <p className="dash-vazio">Carregando…</p>;
  }

  const ind = indicadores(missoes);
  const taxaTexto = ind.taxa === null ? '—' : `${ind.taxa.toFixed(1).replace('.', ',')}%`;

  return (
    <>
      {erro && <p className="dash-erro">Falha ao atualizar: {erro}</p>}
      <div className="dash-kpis">
        <Indicador titulo="Missões realizadas" valor={ind.realizadas}
                   nota="Total de missões registradas" />
        <Indicador titulo="Missões concluídas" valor={ind.concluidas}
                   nota="Status “Concluída”" />
        <Indicador titulo="Taxa de sucesso" valor={taxaTexto}
                   nota="Concluídas ÷ finalizadas (não conta as em andamento)" />
      </div>
      <main className="dash-grid">
        <GraficoMissoesPorTempo missoes={missoes} />
        <GraficoStatus missoes={missoes} />
        <GraficoTrajetoria missoes={missoes} selecionada={selecionada}
                           setSelecionada={setSelecionada} trajetoria={trajetoria} />
      </main>
    </>
  );
}

ReactDOM.createRoot(document.getElementById('root')).render(<App />);
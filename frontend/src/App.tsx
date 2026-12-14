import { useCallback, useEffect, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import axios from 'axios';
import {
  Activity, AlertCircle, ArrowDownToLine, BarChart3, Check, CheckCircle2, ChevronDown,
  CircleHelp, Clock3, Database, FileClock, RefreshCw, Server, Sparkles,
  TrendingDown, TrendingUp, XCircle,
} from 'lucide-react';
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Line, LineChart,
  Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import './index.css';

type JobState = 'queued' | 'running' | 'completed' | 'failed' | 'timed_out';
type Dataset = {
  dataset_id: string; symbol?: string; source?: string; data_provider?: string; feed?: string | null;
  start_date?: string; end_date?: string; data_type?: string; record_count?: number;
  trade_count?: number; quote_count?: number; bars_count?: number | null; created_at?: string;
  status?: string; schema_version?: number; synthetic?: boolean; is_synthetic?: boolean;
  backtest_compatible?: boolean; data_quality_summary?: Record<string, unknown>;
};
type DatasetDetails = Dataset & {
  file_size_bytes?: number; validation_status?: string; files_present?: boolean;
  timestamp_range?: { start_ns?: number; end_ns?: number };
};
type ImportState = {
  job_id: string; status: JobState; stage: string; error?: string | null;
  metadata?: Dataset; stage_events?: { stage: string; at: string }[];
  updated_at?: string; created_at?: string;
};
type Metrics = {
  total_return_pct: number; annualized_return_pct?: number | null; sharpe_ratio: number;
  max_drawdown_pct: number; profit_factor?: number | null; win_rate_pct?: number | null;
  completed_trades: number; average_trade_pnl?: number | null; ticks_processed: number;
  ticks_per_second?: number; avg_latency_us: number; p50_latency_us: number;
  p95_latency_us: number; p99_latency_us: number; elapsed_ms: number;
};
type Analytics = {
  equity_curve?: { timestamp_ns: number; equity: number; drawdown_pct: number; cumulative_return_pct: number }[];
  trade_pnl_histogram?: { lower_bound: number; upper_bound: number; count: number }[];
  daily_returns?: { day_start_ns: number; return_pct: number }[];
};
type BacktestJob = {
  job_id: string; status: JobState; current_stage?: string; updated_at?: string;
  stage_events?: { stage: string; at: string; message?: string }[];
  result?: {
    approved?: boolean; reflection_notes?: string; iteration_log?: string[]; iteration?: number; max_iterations?: number;
    refinement_status?: string; refinement_message?: string;
    outcome?: { status: string; metrics?: Metrics; analytics?: Analytics };
  };
  error?: { code: string; message: string } | null;
};
type AlpacaStatus = {
  credentials_configured: boolean; connection_verified: boolean; status: string;
  feed: string; message: string;
};
type ReadinessStatus = {
  status: string;
  components?: Partial<Record<'mongodb' | 'redis' | 'rabbitmq' | 'consumer' | 'worker', 'available' | 'unavailable'>>;
};
type ApiStatus = 'checking' | 'available' | 'unavailable';
type Account = { user_id: string; name: string; email: string };

const api = axios.create({ baseURL: import.meta.env.VITE_API_BASE_URL || '' });
api.interceptors.request.use((request) => {
  const token = window.sessionStorage.getItem('hypertick.api_token');
  if (token) request.headers.Authorization = `Bearer ${token}`;
  return request;
});
const TERMINAL = ['completed', 'failed', 'timed_out'];
const IMPORT_STAGES = ['QUEUED', 'DOWNLOADING_TRADES', 'DOWNLOADING_QUOTES', 'DOWNLOADING_BARS', 'VALIDATING', 'NORMALIZING', 'GENERATING_ARROW', 'REGISTERING', 'COMPLETED', 'FAILED'];
const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));
const formatNumber = (n?: number | null, digits = 2) => Number.isFinite(n) ? Number(n).toLocaleString(undefined, { maximumFractionDigits: digits }) : '—';
const formatBytes = (n?: number) => !Number.isFinite(n) ? '—' : n! < 1024 ** 2 ? `${(n! / 1024).toFixed(1)} KB` : `${(n! / 1024 ** 2).toFixed(2)} MB`;
const dateFromNs = (ns?: number) => ns != null && Number.isFinite(ns) ? new Date(ns / 1_000_000).toLocaleString() : 'Not available';
const accountStorageKey = (userId: string, key: string) => `hypertick.user.${userId}.${key}`;
const errorText = (cause: unknown, fallback: string) => axios.isAxiosError(cause)
  ? cause.response?.data?.detail?.message || cause.response?.data?.message || cause.message || fallback
  : fallback;

function App() {
  const [account, setAccount] = useState<Account | null>(null);
  const [checkingSession, setCheckingSession] = useState(true);

  useEffect(() => {
    const token = window.sessionStorage.getItem('hypertick.api_token');
    if (!token) { setCheckingSession(false); return; }
    api.get<Account>('/api/auth/me')
      .then(({ data }) => setAccount(data))
      .catch(() => window.sessionStorage.removeItem('hypertick.api_token'))
      .finally(() => setCheckingSession(false));
  }, []);

  const signOut = () => {
    window.sessionStorage.removeItem('hypertick.api_token');
    setAccount(null);
  };

  if (checkingSession) return <div className="auth-shell"><div className="auth-card"><Brand /><p>Opening your workspace…</p></div></div>;
  return account
    ? <Dashboard account={account} onSignOut={signOut} />
    : <AuthScreen onAuthenticated={(nextAccount, token) => {
      window.sessionStorage.setItem('hypertick.api_token', token);
      setAccount(nextAccount);
    }} />;
}

function AuthScreen({ onAuthenticated }: { onAuthenticated: (account: Account, token: string) => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault(); setBusy(true); setError('');
    try {
      const route = mode === 'signup' ? '/api/auth/signup' : '/api/auth/login';
      const payload = mode === 'signup' ? { name, email, password } : { email, password };
      const { data } = await api.post<{ access_token: string; user: Account }>(route, payload);
      onAuthenticated(data.user, data.access_token);
    } catch (cause) {
      setError(errorText(cause, 'We could not sign you in. Please try again.'));
    } finally { setBusy(false); }
  };

  return <main className="auth-shell">
    <section className="auth-card">
      <Brand />
      <div className="auth-heading"><div className="eyebrow">YOUR RESEARCH WORKSPACE</div><h1>{mode === 'signup' ? 'Create your account' : 'Welcome back'}</h1><p>Your strategies and backtest history stay with your account.</p></div>
      <div className="auth-tabs"><button className={mode === 'login' ? 'active' : ''} onClick={() => { setMode('login'); setError(''); }}>Log in</button><button className={mode === 'signup' ? 'active' : ''} onClick={() => { setMode('signup'); setError(''); }}>Sign up</button></div>
      <form className="auth-form" onSubmit={(event) => void submit(event)}>
        {mode === 'signup' && <label>Your name<input autoComplete="name" value={name} onChange={(event) => setName(event.target.value)} minLength={2} maxLength={80} required placeholder="Name shown in your workspace" /></label>}
        <label>Email address<input type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} maxLength={254} required placeholder="you@example.com" /></label>
        <label>Password<input type="password" autoComplete={mode === 'signup' ? 'new-password' : 'current-password'} value={password} onChange={(event) => setPassword(event.target.value)} minLength={mode === 'signup' ? 10 : 1} maxLength={128} required placeholder={mode === 'signup' ? 'At least 10 characters' : 'Your password'} /></label>
        {error && <div className="auth-error"><AlertCircle size={15} />{error}</div>}
        <button className="button button-primary auth-submit" disabled={busy}>{busy ? 'Please wait…' : mode === 'signup' ? 'Create account' : 'Log in'}</button>
      </form>
      <small className="auth-footnote">Account access is private to you. Your login is not used for market data providers.</small>
    </section>
  </main>;
}

function Brand() {
  return <a className="brand" href="#top"><span className="brand-mark">H</span><span>Hyper<span>Tick</span></span></a>;
}

function Dashboard({ account, onSignOut }: { account: Account; onSignOut: () => void }) {
  const [prompt, setPrompt] = useState('Use a moving average crossover on the selected instrument. Avoid look-ahead and explain the assumptions.');
  const [description, setDescription] = useState('');
  const [instrument, setInstrument] = useState('SPY');
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [library, setLibrary] = useState<Dataset[]>([]);
  const [datasetId, setDatasetId] = useState(() => localStorage.getItem(accountStorageKey(account.user_id, 'dataset_id')) || '');
  const [details, setDetails] = useState<DatasetDetails | null>(null);
  const [preview, setPreview] = useState<Record<string, unknown>[] | null>(null);
  const [sourceTab, setSourceTab] = useState<'alpaca' | 'synthetic'>('alpaca');
  const [alpacaStatus, setAlpacaStatus] = useState<AlpacaStatus | null>(null);
  const [apiStatus, setApiStatus] = useState<ApiStatus>('checking');
  const [readinessStatus, setReadinessStatus] = useState<ReadinessStatus | null>(null);
  const [symbol, setSymbol] = useState('SPY');
  const [customSymbol, setCustomSymbol] = useState('');
  const [feed, setFeed] = useState('iex');
  const [dataType, setDataType] = useState('combined');
  const [includeBars, setIncludeBars] = useState(false);
  const [timeframe, setTimeframe] = useState('1Min');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [maxQuoteAge, setMaxQuoteAge] = useState('1000');
  const [importId, setImportId] = useState(() => localStorage.getItem(accountStorageKey(account.user_id, 'import_id')) || '');
  const [importJob, setImportJob] = useState<ImportState | null>(null);
  const [jobId, setJobId] = useState(() => localStorage.getItem(accountStorageKey(account.user_id, 'job_id')) || '');
  const [job, setJob] = useState<BacktestJob | null>(null);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [checkingAlpaca, setCheckingAlpaca] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const refreshDatasets = useCallback(async () => {
    const [compatible, all] = await Promise.all([
      api.get<{ datasets: Dataset[] }>('/api/datasets'),
      api.get<{ datasets: Dataset[] }>('/api/datasets/library'),
    ]);
    setDatasets(compatible.data.datasets);
    setLibrary(all.data.datasets);
    setDatasetId((current) => {
      const next = compatible.data.datasets.some((item) => item.dataset_id === current)
        ? current : compatible.data.datasets[0]?.dataset_id || '';
      if (next) localStorage.setItem(accountStorageKey(account.user_id, 'dataset_id'), next);
      else localStorage.removeItem(accountStorageKey(account.user_id, 'dataset_id'));
      return next;
    });
  }, [account.user_id]);

  const checkAlpaca = useCallback(async () => {
    setCheckingAlpaca(true);
    try {
      const response = await api.get<AlpacaStatus>('/api/data-sources/alpaca/status');
      setAlpacaStatus(response.data);
    } catch (cause) {
      setAlpacaStatus({ credentials_configured: false, connection_verified: false, status: 'unavailable', feed: 'iex', message: errorText(cause, 'Could not read Alpaca status.') });
    } finally { setCheckingAlpaca(false); }
  }, []);

  const refreshBackendStatus = useCallback(async () => {
    try {
      const { data } = await api.get<{ status: string }>('/api/health');
      setApiStatus(data.status === 'ok' ? 'available' : 'unavailable');
    } catch {
      setApiStatus('unavailable');
    }
    try {
      const { data } = await api.get<ReadinessStatus>('/api/ready');
      setReadinessStatus(data);
    } catch (cause) {
      const responseData = axios.isAxiosError(cause) ? cause.response?.data as ReadinessStatus | undefined : undefined;
      setReadinessStatus(responseData?.components ? responseData : { status: 'unavailable' });
    }
  }, []);

  useEffect(() => {
    let active = true;
    void Promise.all([refreshDatasets(), checkAlpaca(), refreshBackendStatus()]).catch((cause) => {
      if (active) setError(errorText(cause, 'Could not load dashboard data. Check that the API is running.'));
    });
    const statusTimer = window.setInterval(() => { void refreshBackendStatus(); void checkAlpaca(); }, 60_000);
    return () => { active = false; window.clearInterval(statusTimer); };
  }, [refreshDatasets, checkAlpaca, refreshBackendStatus]);

  useEffect(() => {
    if (!importId) return;
    let active = true;
    const poll = async () => {
      while (active) {
        try {
          const { data } = await api.get<ImportState>(`/api/datasets/import/${encodeURIComponent(importId)}`);
          if (!active) return;
          setImportJob(data);
          if (TERMINAL.includes(data.status)) {
            setImporting(false);
            if (data.status === 'completed') {
              setNotice(`Import completed: ${data.metadata?.dataset_id || importId}`);
              await refreshDatasets();
            }
            return;
          }
        } catch (cause) {
          if (active) { setError(errorText(cause, 'Could not retrieve import progress.')); setImporting(false); }
          return;
        }
        await sleep(1500);
      }
    };
    void poll();
    return () => { active = false; };
  }, [importId, refreshDatasets]);

  useEffect(() => {
    if (!jobId) return;
    let active = true;
    const poll = async () => {
      while (active) {
        try {
          const { data } = await api.get<BacktestJob>(`/api/backtests/${encodeURIComponent(jobId)}`);
          if (!active) return;
          setJob(data);
          if (TERMINAL.includes(data.status)) return;
        } catch (cause) {
          if (active) setError(errorText(cause, 'Could not retrieve backtest status.'));
          return;
        }
        await sleep(1800);
      }
    };
    void poll();
    return () => { active = false; };
  }, [jobId]);

  useEffect(() => {
    if (!datasetId) { setDetails(null); setPreview(null); return; }
    let active = true;
    void Promise.all([
      api.get<DatasetDetails>(`/api/datasets/${encodeURIComponent(datasetId)}`),
      api.get<{ rows: Record<string, unknown>[] }>(`/api/datasets/${encodeURIComponent(datasetId)}/preview`),
    ]).then(([detailResponse, previewResponse]) => {
      if (!active) return;
      setDetails(detailResponse.data);
      setPreview(previewResponse.data.rows);
      setInstrument(detailResponse.data.symbol || 'SPY');
    }).catch(() => { if (active) { setDetails(null); setPreview(null); } });
    return () => { active = false; };
  }, [datasetId, library]);

  const selectedImportSymbol = customSymbol.trim() || symbol;
  const importTypeSelection = dataType === 'combined' ? ['trades', 'quotes', ...(includeBars ? ['bars'] : [])] : [dataType];
  const runBusy = loading || job?.status === 'queued' || job?.status === 'running';
  const importBusy = importing || importJob?.status === 'queued' || importJob?.status === 'running';
  const result = job?.result;
  const metrics = result?.outcome?.metrics;
  const analytics = result?.outcome?.analytics;
  const equity = analytics?.equity_curve || [];
  const winLoss = metrics && Number.isFinite(metrics.win_rate_pct)
    ? [{ name: 'Winning', value: metrics.win_rate_pct || 0 }, { name: 'Non-winning', value: Math.max(0, 100 - (metrics.win_rate_pct || 0)) }]
    : [];

  const handleImport = async () => {
    setError(''); setNotice(''); setImportJob(null);
    if (!startDate || !endDate) { setError('Select a start and end date for the import.'); return; }
    if (Date.parse(startDate) > Date.parse(endDate)) { setError('Start date must be on or before the end date.'); return; }
    const numericAge = Number(maxQuoteAge);
    if (dataType === 'combined' && (!Number.isFinite(numericAge) || numericAge < 0)) { setError('Enter a valid non-negative quote age.'); return; }
    setImporting(true);
    try {
      const { data } = await api.post<{ job_id: string; status: JobState }>('/api/datasets/import/alpaca', {
        symbol: selectedImportSymbol, start_date: startDate, end_date: endDate, feed,
        data_types: importTypeSelection, timeframe, max_quote_age_ms: numericAge,
      });
      localStorage.setItem(accountStorageKey(account.user_id, 'import_id'), data.job_id);
      setImportId(data.job_id);
      setImportJob({ job_id: data.job_id, status: 'queued', stage: 'QUEUED' });
    } catch (cause) {
      setImporting(false); setError(errorText(cause, 'Could not start the data import.'));
    }
  };

  const handleBacktest = async () => {
    if (!prompt.trim()) { setError('Enter a strategy hypothesis before submitting.'); return; }
    if (!datasetId) { setError('Choose a backtest-compatible Arrow dataset first.'); return; }
    setLoading(true); setError(''); setNotice(''); setJob(null);
    try {
      const composedPrompt = description.trim() ? `${prompt.trim()}\n\nAdditional strategy description: ${description.trim()}\n\nSelected instrument: ${instrument}` : `${prompt.trim()}\n\nSelected instrument: ${instrument}`;
      const { data } = await api.post<{ job_id: string; status: JobState }>('/api/backtests', {
        prompt: composedPrompt, dataset_id: datasetId, max_iterations: 3,
      });
      localStorage.setItem(accountStorageKey(account.user_id, 'job_id'), data.job_id);
      setJobId(data.job_id); setJob({ job_id: data.job_id, status: 'queued' });
    } catch (cause) { setError(errorText(cause, 'Could not submit the backtest.')); }
    finally { setLoading(false); }
  };

  const titleForStage = (stage: string) => stage.replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, (letter) => letter.toUpperCase());
  const stageLabel = (stage: string) => {
    const labels: Record<string, string> = { researcher: 'Research', coder: 'Strategy', compiler: 'Code check', backtesting_worker: 'Backtest', evaluator: 'Evaluation' };
    return labels[stage.toLowerCase()] || titleForStage(stage);
  };
  const importStageLabel = (stage: string) => {
    const labels: Record<string, string> = { DOWNLOADING_TRADES: 'Downloading trades', DOWNLOADING_QUOTES: 'Downloading quotes', DOWNLOADING_BARS: 'Downloading bars', GENERATING_ARROW: 'Preparing dataset', REGISTERING: 'Adding dataset to library', COMPLETED: 'Dataset ready', FAILED: 'Import stopped' };
    return labels[stage] || titleForStage(stage);
  };
  const jobStage = result?.iteration_log?.at(-1)?.match(/^\[([^\]]+)\]/)?.[1] || job?.current_stage || job?.status || 'queued';
  const stageEvents = job?.stage_events || [];
  const sampleDataset = datasets.find((item) => item.dataset_id === 'sample_spy_ticks') || datasets.find((item) => item.synthetic || item.source === 'synthetic');
  const dependenciesReady = readinessStatus?.status === 'ready';
  const workerAvailable = readinessStatus?.components?.worker === 'available';
  const alpacaLabel = apiStatus === 'unavailable' ? 'Unavailable' : checkingAlpaca || !alpacaStatus ? 'Checking' : alpacaStatus.connection_verified ? 'Connection verified' : !alpacaStatus.credentials_configured ? 'Not configured' : alpacaStatus.status === 'temporarily_unavailable' ? 'Unavailable' : alpacaStatus.status === 'authentication_failed' ? 'Authentication failed' : alpacaStatus.status === 'permission_denied' ? 'Access denied' : 'Unverified';

  return (
    <main className="app-shell">
      <header className="topbar">
        <Brand />
        <div className="account-controls"><span>Hi, {account.name.split(/\s+/)[0]}</span><button className="button button-quiet" onClick={onSignOut}>Sign out</button></div>
      </header>

      <div className="page-content" id="top">
        <section className="page-heading">
          <div><div className="eyebrow">QUANTITATIVE RESEARCH WORKSPACE</div><h1>Research, test, refine.</h1><p>Explore historical data and evaluate event-driven strategies with HyperTick.</p></div>
          <div className="heading-side" aria-label="Live service status">
            <span className="health-heading">LIVE SERVICE STATUS</span>
            {apiStatus === 'unavailable' && <strong className="health-backend-down">Backend unavailable</strong>}
            <div className="health-list">
              <HealthRow label="API" value={apiStatus === 'available' ? 'Available' : apiStatus === 'unavailable' ? 'Unavailable' : 'Checking'} tone={apiStatus === 'available' ? 'good' : apiStatus === 'unavailable' ? 'bad' : 'pending'} />
              <HealthRow label="Dependencies" value={dependenciesReady ? 'Ready' : apiStatus === 'unavailable' ? 'Unavailable' : readinessStatus ? 'Not ready' : 'Checking'} tone={dependenciesReady ? 'good' : apiStatus === 'unavailable' || readinessStatus ? 'bad' : 'pending'} />
              <HealthRow label="Worker" value={workerAvailable ? 'Available' : readinessStatus ? 'Unavailable' : 'Checking'} tone={workerAvailable ? 'good' : readinessStatus ? 'bad' : 'pending'} />
              <HealthRow label="Alpaca" value={alpacaLabel} tone={alpacaStatus?.connection_verified ? 'good' : checkingAlpaca || !alpacaStatus ? 'pending' : apiStatus === 'unavailable' || alpacaStatus.credentials_configured ? 'bad' : 'neutral'} title={alpacaStatus?.message} />
            </div>
          </div>
        </section>

        {(error || notice) && <div className={`banner ${error ? 'banner-error' : 'banner-success'}`} role={error ? 'alert' : 'status'}>
          {error ? <AlertCircle size={18} /> : <CheckCircle2 size={18} />}<span>{error || notice}</span>
          <button className="icon-button" onClick={() => { setError(''); setNotice(''); }} aria-label="Dismiss message"><XCircle size={17} /></button>
        </div>}

        <section className="section-block" aria-labelledby="data-title">
          <div className="section-heading"><div className="section-index">01</div><div><h2 id="data-title">Historical market data</h2><p>Import provider data or choose a local synthetic sample.</p></div><button className="button button-quiet push-right" onClick={() => { void refreshDatasets(); void checkAlpaca(); void refreshBackendStatus(); }}><RefreshCw size={15} /> Refresh</button></div>
          <div className="workspace-grid">
            <div className="panel data-panel">
              <div className="tabs" role="tablist" aria-label="Market data source">
                <button role="tab" aria-selected={sourceTab === 'alpaca'} className={sourceTab === 'alpaca' ? 'active' : ''} onClick={() => setSourceTab('alpaca')}><Activity size={16} /> Real market data</button>
                <button role="tab" aria-selected={sourceTab === 'synthetic'} className={sourceTab === 'synthetic' ? 'active' : ''} onClick={() => setSourceTab('synthetic')}><Sparkles size={16} /> Synthetic data</button>
              </div>
              {sourceTab === 'alpaca' ? <div className="panel-body">
                <div className={`provider-status provider-${alpacaStatus?.status || 'loading'}`}>
                  <div className="provider-icon">{alpacaStatus?.connection_verified ? <Check size={17} /> : <Server size={17} />}</div>
                  <div><strong>{apiStatus === 'unavailable' ? 'Backend unavailable' : alpacaStatus?.connection_verified ? 'Connection verified' : alpacaStatus?.credentials_configured ? 'Credentials configured · connection unverified' : 'Backend credentials required'}</strong><span>{alpacaStatus?.message || 'Checking Alpaca connection…'}</span></div>
                  <button className="icon-button" disabled={checkingAlpaca} onClick={() => void checkAlpaca()} aria-label="Verify Alpaca connection"><RefreshCw size={15} className={checkingAlpaca ? 'spin' : ''} /></button>
                </div>
                <div className="form-grid">
                  <label>Symbol<select value={symbol} onChange={(event) => { setSymbol(event.target.value); setCustomSymbol(''); }}><option>SPY</option><option>QQQ</option><option>AAPL</option><option>MSFT</option><option>Custom symbol…</option></select></label>
                  {symbol === 'Custom symbol…' && <label>Other supported symbol<input maxLength={20} value={customSymbol} onChange={(event) => setCustomSymbol(event.target.value.toUpperCase())} placeholder="NVDA" /></label>}
                  <label>Feed<select value={feed} onChange={(event) => setFeed(event.target.value)}><option value="iex">IEX</option><option value="sip">SIP</option><option value="boats">BOATS</option><option value="otc">OTC</option></select></label>
                  <label>Data type<select value={dataType} onChange={(event) => setDataType(event.target.value)}><option value="combined">Trade-enriched quote data</option><option value="trades">Historical trades (raw)</option><option value="quotes">Historical quotes (raw)</option><option value="bars">Historical bars (raw)</option></select></label>
                  <label>Start date<input type="date" value={startDate} onChange={(event) => setStartDate(event.target.value)} /></label>
                  <label>End date<input type="date" value={endDate} onChange={(event) => setEndDate(event.target.value)} /></label>
                  {(dataType === 'bars' || (dataType === 'combined' && includeBars)) && <label>Bar timeframe<select value={timeframe} onChange={(event) => setTimeframe(event.target.value)}><option>1Min</option><option>5Min</option><option>15Min</option><option>30Min</option><option>1Hour</option><option>1Day</option></select></label>}
                  {dataType === 'combined' && <label>Maximum quote age (ms)<input type="number" min="0" max="86400000" value={maxQuoteAge} onChange={(event) => setMaxQuoteAge(event.target.value)} /><span className="field-hint">Older or missing as-of quotes fail validation.</span></label>}
                </div>
                {dataType === 'combined' && <label className="check-row"><input type="checkbox" checked={includeBars} onChange={(event) => setIncludeBars(event.target.checked)} /> Also download OHLCV bars</label>}
                <div className="panel-actions"><span className="quiet-note"><CircleHelp size={14} /> Feed access depends on your Alpaca subscription.</span><button className="button button-primary" onClick={() => void handleImport()} disabled={importBusy || !alpacaStatus?.credentials_configured}><ArrowDownToLine size={16} />{importBusy ? 'Import in progress' : 'Download data'}</button></div>
                {importJob && <div className="import-progress" aria-live="polite">
                  <div className="progress-title"><div><strong>{importJob.status === 'failed' ? 'Import failed' : importJob.status === 'completed' ? 'Import complete' : `Import ${importJob.status}`}</strong><span>{importStageLabel(importJob.stage)}</span></div></div>
                  <div className="stage-track">{IMPORT_STAGES.map((stage) => {
                    const occurred = (importJob.stage_events || []).some((event) => event.stage === stage);
                    const current = importJob.stage === stage && !['completed', 'failed'].includes(importJob.status);
                    return <div key={stage} className={`stage-item ${occurred && stage !== 'FAILED' ? 'done' : ''} ${current ? 'current' : ''} ${stage === 'FAILED' && occurred ? 'failed' : ''}`}><span className="stage-dot" /><small>{titleForStage(stage)}</small></div>;
                  })}</div>
                  {importJob.error && <p className="inline-error">{importJob.error}</p>}
                  {importJob.metadata && <p className="inline-success"><CheckCircle2 size={15} /> {importJob.metadata.dataset_id} · {formatNumber(importJob.metadata.record_count, 0)} records</p>}
                </div>}
              </div> : <div className="panel-body synthetic-panel">
                <div className="synthetic-badge"><Sparkles size={18} /> Synthetic research data</div>
                <p>Use a locally generated sample to explore the backtest workflow. Synthetic prices are for software validation and do not represent historical market activity.</p>
                <div className="synthetic-summary"><Database size={17} /><span><strong>{datasets.filter((item) => item.synthetic || item.source === 'synthetic').length} available</strong><small>Backtest-ready sample datasets</small></span></div>
                <button className="button button-secondary" onClick={() => { void refreshDatasets(); setNotice('Dataset library refreshed.'); }}><RefreshCw size={15} /> Refresh datasets</button>
              </div>}
            </div>

            <aside className="panel library-panel">
              <div className="panel-title-row"><div><div className="eyebrow">DATASET LIBRARY</div><h3>Available datasets</h3></div><span className="count-badge">{library.length}</span></div>
              <div className="dataset-list">
                {library.length === 0 && <div className="empty-state"><Database size={24} /><strong>No datasets yet</strong><span>Import provider data or generate a synthetic sample.</span></div>}
                {library.map((item) => <button key={item.dataset_id} className={`dataset-item ${datasetId === item.dataset_id ? 'selected' : ''}`} onClick={() => {
                  setDatasetId(item.backtest_compatible ? item.dataset_id : datasetId);
                  if (!item.backtest_compatible) void Promise.all([
                    api.get<DatasetDetails>(`/api/datasets/${encodeURIComponent(item.dataset_id)}`),
                    api.get<{ rows: Record<string, unknown>[] }>(`/api/datasets/${encodeURIComponent(item.dataset_id)}/preview`),
                  ]).then(([detail, rows]) => { setDetails(detail.data); setPreview(rows.data.rows); }).catch(() => undefined);
                  else localStorage.setItem(accountStorageKey(account.user_id, 'dataset_id'), item.dataset_id);
                }}>
                  <span className={`dataset-mark ${item.synthetic || item.source === 'synthetic' ? 'synthetic' : 'real'}`}>{item.synthetic || item.source === 'synthetic' ? <Sparkles size={15} /> : <Activity size={15} />}</span>
                  <span className="dataset-main"><strong>{item.symbol || 'Market'} <small>{item.synthetic || item.source === 'synthetic' ? 'SYNTHETIC' : `REAL · ${(item.data_provider || item.source || 'DATA').toUpperCase()}`}</small></strong><span>{item.dataset_id}</span><span className="dataset-subline">{item.feed ? `${item.feed.toUpperCase()} · ` : ''}{item.start_date ? `${item.start_date} – ${item.end_date || item.start_date} · ` : ''}{formatNumber(item.record_count, 0)} rows</span></span>
                  <span className={`compatibility ${item.backtest_compatible ? 'ready' : 'raw'}`}>{item.backtest_compatible ? 'Backtest ready' : 'Raw only'}</span>
                </button>)}
              </div>
              <div className="library-footer"><Database size={14} /> Raw-only imports are preserved but cannot be selected for backtesting.</div>
            </aside>
          </div>
          {details && <section className="panel details-panel">
            <div className="panel-title-row"><div><div className="eyebrow">DATASET DETAILS</div><h3>{details.dataset_id}</h3></div><button className="button button-quiet" onClick={() => setDetails(null)}>Close <ChevronDown size={15} /></button></div>
            <div className="detail-grid">
              <Detail label="Status" value={details.validation_status || details.status || '—'} />
              <Detail label="Coverage" value={details.start_date ? `${details.start_date} to ${details.end_date || details.start_date}` : 'Not provided'} />
              <Detail label="Records" value={formatNumber(details.record_count, 0)} />
              <Detail label="Trades / quotes" value={`${formatNumber(details.trade_count, 0)} / ${formatNumber(details.quote_count, 0)}`} />
              <Detail label="Raw bars" value={formatNumber(details.bars_count, 0)} />
              <Detail label="File size" value={formatBytes(details.file_size_bytes)} />
              <Detail label="Schema version" value={details.schema_version?.toString() || 'Not provided'} />
              <Detail label="Created" value={details.created_at ? new Date(details.created_at).toLocaleString() : 'Not provided'} />
              <Detail label="Timestamp range" value={`${dateFromNs(details.timestamp_range?.start_ns)} – ${dateFromNs(details.timestamp_range?.end_ns)}`} />
              <Detail label="Missing / stale quotes" value={`${String(details.data_quality_summary?.missing_quotes ?? 'Not reported')} / ${String(details.data_quality_summary?.stale_quotes ?? 'Not reported')}`} />
            </div>
            {preview && preview.length > 0 && <div className="preview-wrap"><h4>Safe preview · first {preview.length} records</h4><div className="table-scroll"><table><thead><tr>{Object.keys(preview[0]).slice(0, 8).map((key) => <th key={key}>{key}</th>)}</tr></thead><tbody>{preview.slice(0, 8).map((row, index) => <tr key={index}>{Object.keys(preview[0]).slice(0, 8).map((key) => <td key={key}>{String(row[key] ?? '—')}</td>)}</tr>)}</tbody></table></div></div>}
          </section>}
        </section>

        <section className="section-block" aria-labelledby="strategy-title">
          <div className="section-heading"><div className="section-index">02</div><div><h2 id="strategy-title">Strategy configuration</h2><p>Describe a testable hypothesis; the selected Arrow dataset is passed to the existing agent and C++ execution workflow.</p></div></div>
          <div className="panel strategy-panel">
            <div className="strategy-form">
              <label>Strategy hypothesis<textarea value={prompt} onChange={(event) => setPrompt(event.target.value)} maxLength={20_000} rows={3} placeholder="What market behavior should this strategy test?" disabled={runBusy} /></label>
              <div className="form-grid strategy-meta"><label>Additional description <span className="optional">OPTIONAL</span><input value={description} onChange={(event) => setDescription(event.target.value)} maxLength={5_000} placeholder="Risk limits, entry/exit details, assumptions…" disabled={runBusy} /></label><label>Instrument<select value={instrument} onChange={(event) => setInstrument(event.target.value)}>{['SPY','QQQ','AAPL','MSFT'].map((item) => <option key={item}>{item}</option>)}{instrument && !['SPY','QQQ','AAPL','MSFT'].includes(instrument) && <option>{instrument}</option>}</select></label></div>
              <div className="selected-dataset-bar"><Database size={16} /><div><small>BACKTEST DATASET</small><strong>{datasets.find((item) => item.dataset_id === datasetId)?.dataset_id || 'No backtest-compatible dataset selected'}</strong></div><select aria-label="Select a backtest dataset" value={datasetId} onChange={(event) => { setDatasetId(event.target.value); localStorage.setItem(accountStorageKey(account.user_id, 'dataset_id'), event.target.value); }}><option value="">Choose dataset</option>{datasets.map((item) => <option key={item.dataset_id} value={item.dataset_id}>{item.symbol || item.dataset_id} · {item.synthetic ? 'Synthetic' : `${item.feed || 'Real'}`} · {formatNumber(item.record_count, 0)} rows</option>)}</select></div>
              <div className="sample-choice"><button className="button button-secondary" disabled={!sampleDataset || runBusy} onClick={() => { if (!sampleDataset) return; setDatasetId(sampleDataset.dataset_id); localStorage.setItem(accountStorageKey(account.user_id, 'dataset_id'), sampleDataset.dataset_id); }}><Sparkles size={15} /> Use sample SPY data</button><span>{sampleDataset ? `${formatNumber(sampleDataset.record_count, 0)} synthetic ticks · quick workflow check` : 'Generate the built-in sample dataset to enable this option.'}</span></div>
              <div className="strategy-actions"><span className="quiet-note"><Clock3 size={14} /> Runs asynchronously; you can return to this job after refresh.</span><button className="button button-primary button-run" onClick={() => void handleBacktest()} disabled={runBusy || !datasetId}>{runBusy ? <><Activity size={16} className="spin" /> {job?.status === 'running' ? 'Running strategy…' : 'Submitting…'}</> : <><BarChart3 size={16} /> Execute backtest</>}</button></div>
            </div>
          </div>
        </section>

        <section className="section-block" aria-labelledby="monitor-title">
          <div className="section-heading"><div className="section-index">03</div><div><h2 id="monitor-title">Execution monitoring</h2><p>Track execution separately from the strategy evaluation decision.</p></div></div>
          <div className="monitor-grid">
            <div className="panel monitor-panel">
              <div className="panel-title-row"><div><div className="eyebrow">STRATEGY RUN</div><h3>{jobId ? 'Backtest progress' : 'No active strategy'}</h3></div>{job && <StatusBadge status={job.status} result={job.result} />}</div>
              {!job && <div className="empty-state compact"><FileClock size={23} /><strong>Execution history</strong><span>Submit a strategy to see its workflow log and result.</span></div>}
              {job && <>
                <div className="execution-steps">{['researcher','coder','compiler','backtesting_worker','evaluator'].map((stage, i) => {
                  const aliases: Record<string, string[]> = { researcher: ['researcher'], coder: ['coder'], compiler: ['compiler'], backtesting_worker: ['backtesting_worker'], evaluator: ['evaluator'] };
                  const found = stageEvents.some((event) => aliases[stage].includes(event.stage.toLowerCase()));
                  const complete = job.status === 'completed' ? found || (stage === 'evaluator' && Boolean(result?.outcome)) : found;
                  const currentStage = (job.current_stage || jobStage).toLowerCase();
                  const current = job.status === 'running' && !complete && aliases[stage].includes(currentStage);
                  return <div key={stage} className={`execution-step ${complete ? 'done' : ''} ${current ? 'current' : ''}`}><span>{complete ? <Check size={14} /> : i + 1}</span><small>{titleForStage(stage)}</small></div>;
                })}</div>
                <div className="log-list">
                  {stageEvents.length ? stageEvents.filter((event) => !['execution_completed', 'completed', 'failed'].includes(event.stage.toLowerCase())).map((event, index) => <div className="log-row" key={`${index}-${event.stage}-${event.at}`}><span className="log-time">{new Date(event.at).toLocaleTimeString()}</span><span className="log-stage">{stageLabel(event.stage)}</span><span>{event.message || titleForStage(event.stage)}</span></div>) : (result?.iteration_log || []).length ? result!.iteration_log!.map((line, index) => <div className="log-row" key={`${index}-${line}`}><span className="log-time">{job.updated_at ? new Date(job.updated_at).toLocaleTimeString() : '—'}</span><span className="log-stage">{stageLabel(line.match(/^\[([^\]]+)\]/)?.[1] || 'workflow')}</span><span>{line.replace(/^\[[^\]]+\]\s*/, '')}</span></div>) : <div className="empty-log">{job.status === 'queued' || job.status === 'running' ? 'Preparing your strategy run…' : job.error?.message || 'The strategy run could not produce a result.'}</div>}
                </div>
                {job.status === 'failed' && <div className="inline-error"><AlertCircle size={15} /> {job.result?.outcome?.status === 'success' ? 'Strategy refinement stopped before a final decision. The latest backtest results are shown below.' : job.error?.message || 'We could not complete this strategy run. Try adjusting the strategy description or dataset.'}</div>}
              </>}
            </div>
            <div className="panel decision-panel">
              <div className="eyebrow">EVALUATION DECISION</div>
              {job?.status === 'queued' || job?.status === 'running' ? <div className="decision-empty"><div className="decision-icon"><Activity size={20} /></div><strong>Evaluation in progress</strong><span>The strategy will be checked after each backtest.</span></div>
                : job?.status === 'failed' && result?.outcome?.status !== 'success' ? <div className="decision-content rejected"><div className="decision-icon"><XCircle size={21} /></div><strong>Strategy run stopped</strong><span>We couldn't complete a backtest. Review the selected data and strategy description, then try again.</span></div>
                : result?.approved ? <div className="decision-content approved"><div className="decision-icon"><CheckCircle2 size={21} /></div><strong>Strategy approved</strong><span>The backtest completed and the configured evaluation criteria were met.</span></div>
                  : <div className="decision-content rejected"><div className="decision-icon"><TrendingDown size={21} /></div><strong>{result?.refinement_status === 'stopped' ? `Latest completed result · attempt ${result.iteration || 1}` : job?.status === 'completed' ? `Not approved after ${result?.iteration || result?.max_iterations || 3} ${(result?.iteration || result?.max_iterations || 3) === 1 ? 'attempt' : 'attempts'}` : 'Latest attempt not approved'}</strong><span>{result?.refinement_message || result?.reflection_notes || 'The strategy did not meet the configured evaluation criteria.'}</span></div>}
              {job?.updated_at && <small className="decision-updated">Last update {new Date(job.updated_at).toLocaleString()}</small>}
            </div>
          </div>
        </section>

        <section className="section-block results-section" aria-labelledby="results-title">
          <div className="section-heading"><div className="section-index">04</div><div><h2 id="results-title">Backtest analytics</h2><p>Trading performance and engine performance are reported in separate groups.</p></div></div>
          {!metrics ? <div className="panel analytics-empty"><BarChart3 size={25} /><strong>{job?.status === 'failed' ? 'No successful metrics returned' : 'Results will appear here'}</strong><span>Charts and KPIs appear only when the execution returns those measurements.</span></div> : <>
            <div className="eyebrow metric-group-label">TRADING PERFORMANCE</div>
            <div className="metric-cards">
              <Metric label="Total return" value={`${formatNumber(metrics.total_return_pct)}%`} tone={metrics.total_return_pct >= 0 ? 'positive' : 'negative'} icon={<TrendingUp size={16} />} />
              {metrics.annualized_return_pct != null && <Metric label="Annualized return" value={`${formatNumber(metrics.annualized_return_pct)}%`} icon={<TrendingUp size={16} />} />}
              <Metric label="Sharpe ratio" value={formatNumber(metrics.sharpe_ratio, 3)} icon={<Activity size={16} />} />
              <Metric label="Maximum drawdown" value={`${formatNumber(metrics.max_drawdown_pct)}%`} tone="negative" icon={<TrendingDown size={16} />} />
              {metrics.profit_factor != null && <Metric label="Profit factor" value={formatNumber(metrics.profit_factor, 3)} icon={<BarChart3 size={16} />} />}
              {metrics.win_rate_pct != null && <Metric label="Win rate" value={`${formatNumber(metrics.win_rate_pct)}%`} icon={<CheckCircle2 size={16} />} />}
              <Metric label="Completed trades" value={formatNumber(metrics.completed_trades, 0)} icon={<Activity size={16} />} />
              {metrics.average_trade_pnl != null && <Metric label="Average trade P&L" value={formatNumber(metrics.average_trade_pnl)} tone={metrics.average_trade_pnl >= 0 ? 'positive' : 'negative'} icon={<TrendingUp size={16} />} />}
            </div>
            <div className="eyebrow metric-group-label engine-label">ENGINE PERFORMANCE</div>
            <div className="metric-cards engine-cards">
              <Metric label="Ticks processed" value={formatNumber(metrics.ticks_processed, 0)} icon={<Database size={16} />} />
              {metrics.ticks_per_second != null && metrics.ticks_per_second > 0 && <Metric label="Throughput" value={`${formatNumber(metrics.ticks_per_second, 0)} ticks/s`} icon={<Activity size={16} />} />}
              <Metric label="Execution duration" value={`${formatNumber(metrics.elapsed_ms)} ms`} icon={<Clock3 size={16} />} />
              <Metric label="Tick latency p50 / p95 / p99" value={`${formatNumber(metrics.p50_latency_us, 3)} / ${formatNumber(metrics.p95_latency_us, 3)} / ${formatNumber(metrics.p99_latency_us, 3)} µs`} icon={<Activity size={16} />} />
            </div>
            <div className="chart-grid">
              {equity.length > 1 && <ChartPanel title="Portfolio equity" subtitle="Sampled mark-to-market equity"><ResponsiveContainer width="100%" height={240}><AreaChart data={equity}><defs><linearGradient id="equityFill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#50d5ad" stopOpacity={0.25} /><stop offset="100%" stopColor="#50d5ad" stopOpacity={0.01} /></linearGradient></defs><CartesianGrid strokeDasharray="3 3" vertical={false} /><XAxis dataKey="timestamp_ns" tickFormatter={(n) => new Date(n / 1e6).toLocaleDateString()} minTickGap={28} /><YAxis tickFormatter={(n) => `$${Number(n).toLocaleString()}`} width={84} /><Tooltip labelFormatter={(n) => new Date(Number(n) / 1e6).toLocaleString()} formatter={(value) => [`$${formatNumber(Number(value))}`, 'Equity']} /><Area type="monotone" dataKey="equity" stroke="#0e9f79" fill="url(#equityFill)" strokeWidth={2} dot={false} /></AreaChart></ResponsiveContainer></ChartPanel>}
              {equity.length > 1 && <ChartPanel title="Drawdown & cumulative return" subtitle="Sampled from the worker equity curve"><ResponsiveContainer width="100%" height={240}><LineChart data={equity}><CartesianGrid strokeDasharray="3 3" vertical={false} /><XAxis dataKey="timestamp_ns" tickFormatter={(n) => new Date(n / 1e6).toLocaleDateString()} minTickGap={28} /><YAxis unit="%" /><Tooltip labelFormatter={(n) => new Date(Number(n) / 1e6).toLocaleString()} formatter={(value, name) => [`${formatNumber(Number(value))}%`, name === 'drawdown_pct' ? 'Drawdown' : 'Cumulative return']} /><Line type="monotone" dataKey="drawdown_pct" name="Drawdown" stroke="#e46f75" dot={false} strokeWidth={2} /><Line type="monotone" dataKey="cumulative_return_pct" name="Cumulative return" stroke="#5793ef" dot={false} strokeWidth={2} /></LineChart></ResponsiveContainer></ChartPanel>}
              {winLoss.length > 0 && <ChartPanel title="Winning vs non-winning trades" subtitle="Closed-trade win rate"><ResponsiveContainer width="100%" height={220}><PieChart><Pie data={winLoss} dataKey="value" nameKey="name" innerRadius={57} outerRadius={82} paddingAngle={3}>{winLoss.map((entry, index) => <Cell key={entry.name} fill={index === 0 ? '#0e9f79' : '#e8edf3'} />)}</Pie><Tooltip formatter={(value) => [`${formatNumber(Number(value))}%`, 'Share']} /></PieChart></ResponsiveContainer></ChartPanel>}
              {!!analytics?.trade_pnl_histogram?.length && <ChartPanel title="Trade P&L distribution" subtitle="Counts of completed trades by realized P&L range"><ResponsiveContainer width="100%" height={220}><BarChart data={analytics.trade_pnl_histogram}><CartesianGrid strokeDasharray="3 3" vertical={false} /><XAxis dataKey="lower_bound" tickFormatter={(n) => formatNumber(n, 0)} /><YAxis allowDecimals={false} /><Tooltip formatter={(value) => [value, 'Trades']} labelFormatter={(n) => `P&L bucket starts at ${formatNumber(Number(n))}`} /><Bar dataKey="count" fill="#5793ef" radius={[4,4,0,0]} /></BarChart></ResponsiveContainer></ChartPanel>}
              {!!analytics?.daily_returns?.length && <ChartPanel title="Daily returns" subtitle="UTC date buckets available in the source timestamps"><ResponsiveContainer width="100%" height={220}><BarChart data={analytics.daily_returns}><CartesianGrid strokeDasharray="3 3" vertical={false} /><XAxis dataKey="day_start_ns" tickFormatter={(n) => new Date(n / 1e6).toLocaleDateString()} minTickGap={24} /><YAxis unit="%" /><Tooltip labelFormatter={(n) => new Date(Number(n) / 1e6).toLocaleDateString()} formatter={(value) => [`${formatNumber(Number(value))}%`, 'Return']} /><Bar dataKey="return_pct" fill="#50b998" /></BarChart></ResponsiveContainer></ChartPanel>}
            </div>
            {!equity.length && <div className="analytics-note"><CircleHelp size={15} /> The worker did not return an equity series for this job, so time-series charts are omitted.</div>}
          </>}
        </section>
        <footer className="app-footer"><span>HyperTick Research Workspace</span><span>Historical simulation · Results are not investment advice</span></footer>
      </div>
    </main>
  );
}

function Detail({ label, value }: { label: string; value: string }) { return <div className="detail-item"><span>{label}</span><strong>{value}</strong></div>; }
function HealthRow({ label, value, tone, title }: { label: string; value: string; tone: 'good' | 'bad' | 'pending' | 'neutral'; title?: string }) {
  return <div className="health-row" title={title}><span>{label}</span><strong className={`health-value health-${tone}`}><i />{value}</strong></div>;
}
function StatusBadge({ status, result }: { status: JobState; result?: BacktestJob['result'] }) {
  const label = status === 'completed' && result?.approved ? 'Strategy approved'
    : status === 'completed' && result?.refinement_status === 'stopped' ? 'Latest result available'
      : status === 'completed' ? `Not approved · ${result?.iteration || result?.max_iterations || 3} ${(result?.iteration || result?.max_iterations || 3) === 1 ? 'attempt' : 'attempts'}`
      : status === 'failed' && result?.outcome?.status === 'success' ? 'Results available'
        : status === 'failed' ? 'Run stopped'
          : status === 'timed_out' ? 'Timed out' : status === 'running' ? 'In progress' : 'Queued';
  const tone = status === 'completed' && result?.approved ? 'completed' : status === 'completed' || status === 'failed' ? 'failed' : status;
  return <span className={`job-badge badge-${tone}`}><span />{label}</span>;
}
function Metric({ label, value, icon, tone = '' }: { label: string; value: string; icon: ReactNode; tone?: string }) {
  return <div className={`metric-card ${tone}`}><div className="metric-card-top"><span>{label}</span><i>{icon}</i></div><strong>{value}</strong></div>;
}
function ChartPanel({ title, subtitle, children }: { title: string; subtitle: string; children: ReactNode }) {
  return <article className="panel chart-panel"><div className="chart-heading"><div><h3>{title}</h3><span>{subtitle}</span></div></div>{children}</article>;
}

export default App;

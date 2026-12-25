// @ts-check
// Shared UI state. app.js reads and writes these through `S` (window.tqState); modules import it directly.
export const S = {
  status: null,
  queue: [],
  history: [],
  cfg: {},
  workers: [],
  queueTotal: 0,
  /** @type {Record<string, number> | null} task count per status for the current view (status chips) */
  queueStatusCounts: null,
  /** @type {Record<string, number> | null} task count per project for the queue's other filters (project picker) */
  queueProjectCounts: null,
  queueNarrowed: false,  // the counts above come from a filtered queue: projects without a match are left out
  historyTotal: 0,
  brokenDeps: [],
  brokenDepsBannerDismissedCount: null,
  queuePage: 0,
  forceStarting: {},   // 'project/task' -> epoch ms; set from a confirmed Force until the task runs
  historyPage: 0,
  historyOffset: 0,
  historyLimit: 20,
  projects: [],
  myProjects: [],       // R8: projects for current operator (mine scope)
  operator: '',         // R8: prefs / X-TQ-Operator (localStorage tq_operator)
  mineOnly: false,      // R8: default true when operator set; View all clears it
  selectedProject: 'all',
  selectedProjects: [],   // multi-check project chips (empty = all in set scope)
  cpuTotalCores: 0,
  health: null,           // last health answer (core/refresh.js), read by the Needs you line
  openViewMissing: false,  // the daemon is older than this page and does not know status=open
  queueFolded: [],         // queue sections shown as a heading only (queueGroupOf names)
  queueStatusFilter: 'open',  // 'open' = everything except completed, disabled, cancelled
  historyStatusFilter: 'all',
  queueProjectFilter: 'all',
  queueActiveOnly: false,
  queueNewFailedOnly: false,
  projBarExpanded: false,   // project chips: all of them, with a search box
  tagFilter: null,
  groupFilter: null,
  setFilter: null,          // project-set path or __unset__; null = all sets
  projectSets: null,        // last /api/project-sets (or dashboard.project_sets)
  projectSetMap: {},        // project → set path
  _setCollapsed: {},        // path → collapsed in set tree UI
  _cfgSetFocus: '',         // config modal: project-set path currently selected
  allTags: [],
  allTagProjects: {},
  projectRoots: {},
  queueSearch: '',
  savedFilters: [],
  savedToday: false,
  forceQueueRender: false,
  queueSelection: new Set(),
  queueSelectAnchor: null,  // last clicked row key for shift-click range select
  kbdTaskKey: null,
  drawerTask: null,
  drawerMeta: null,
  docsCurrentId: null,
  docsSectionId: null,
  dagFocus: '',  // deps graph focus 'project/task' (ancestors + descendants only); '' = whole graph
  applyingUrl: false,
  queueSearchDebounce: null,
  historySearchDebounce: null,
  bootUi: null,
  drawerTab: 'info',
  drawerYamlMtime: null,
  queueExportRows: [],
  bulkBusy: false,
  sseState: 'connecting',
  logSearch: {},
  expandedLogs: {},      // run log panels, key = panel prefix + run_id (d:/q:/qc:/h:)
  logSseMap: {},         // live log EventSources by runId (queue panel)
  cardLogSseMap: {},     // live log EventSources by runId (run cards)
  expandedHistory: {},   // per-task run history panels, key = project/task_id
  _histGen: {},          // F-133: generation tokens for async history panels
  _groupChipScope: '',   // F-174: last project scope used for /api/groups chip fetch
  historySort: { field: 'run_id', dir: -1 },
  prevHistoryStr: '',    // owned by refresh.js identity key — do not clobber in renderHistory
  globalWorkerFilter: '',
  historyPageSize: 20,
  queueSort: { field: 'status', dir: 1 },
  prevQueueStr: '',
  queueFlashKey: null,    // key = project + NUL + task_id
  queueFlashTimer: null,
  refreshResolvers: [],
  prevRunningStr: '',     // structural identity of the running set (not live metrics)
  prevGaugeStructStr: '',
  fitsNowAt: 0,           // last /api/plan fetch for the dashboard "Fits now" strip (ms)
  prevWorkersStr: '',
  dashboardEtag: '',
  dashboardEtagUrl: '',
  lastRefreshTime: null,
  lastDataVersion: null,
  fleetRunning: null,       // running tasks of every project (live stream), for the sidebar load
  // Per-view state (every S field is declared here; views only assign).
  systemAlerts: [],       // alerts tab: /api/alerts/system rows
  auditRows: [],          // audit tab rows (for export)
  schedKey: '',           // schedule tab: selected row, JSON [project, task_id]
  taskStatsRows: [],      // tasks tab rows
  tasksSearchDebounce: null,
  usageData: null,        // last /api/usage answer
  usageSort: { field: 'cpu_hours', dir: -1 },
  usageToggle: {},        // usage legend: project -> false when hidden
  usageGraphs: null,      // last /api/usage/graphs answer (null while it loads)
  usageMetric: 'cpu',     // cpu | gpu | time
  usageView: 'hours',     // hours | share
  usageAllRows: false,
  usageChart: null,       // what the main chart shows, for the hover values
  bulkRows: {},          // queue: status by selection key for rows selected via 'select all matching'
  drawerSeries: null,     // drawer: TQ_METRIC sparkline samples of the task's latest run ({key: [[ts, v], ...]})
  drawerSeriesAt: 0,
  drawerPrevSeries: null, // drawer: previous run's TQ_METRIC series, dashed under each sparkline ({runId, series})
  drawerPeakRam: null,    // drawer: [[run_id, peak_ram_gib], ...] across recent runs (sparkline)
};

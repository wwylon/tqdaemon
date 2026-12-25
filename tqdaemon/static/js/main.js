// @ts-check
// ES-module entry + UI boot (F-207: classic app.js boot folded here; F-288: typed).
// Helpers are exposed on window as shims for templates / data-click and for Node tests.
import { escHtml, jsq, taskKey, qrowId, domIdPart, fmt, dur, appendLog, LOG_CAP_CHARS } from './util/format.js';
import { dismissOnOutsideClick } from './util/popover.js';
import { tqEventSource, openStream, fetchJson, fetchJsonEtag, tqPerfEnabled, tqDominantTimingPhase } from './core/api.js';
import { act, installActions, registerActions, THIS, EVENT } from './core/actions.js';
import { applyLogSearch, searchLog, logSearchNav, openLogStream, logTailText, toggleHistoryLog, toggleHistoryCardLog, tailHistoryCardLog, tailHistoryLog, toggleQueueLog, tailQueueLog } from './components/logpanel.js';
import { logLineHtml, classifyLogLine, trackLogSse, LOG_SSE_MAX } from './components/logview.js';
import { loadAudit, tqRollbackConfig, tqExportAudit } from './views/audit.js';
import { loadMessages, tqAckMessage, tqAckMessageKind, tqToggleMessageGroup, groupMessages, messageRowHtml, tqAckAllMessages, tqToggleMessagesAll, loadSubscriptions, tqSaveSubscription } from './views/messages.js';
import { loadApiTokens, tqCreateToken, tqRevokeToken, tqRotateToken, tqCopyOnceToken } from './views/tokens.js';
import { loadSchedules, tqSelectSchedule, tqNewSchedule, tqSchedRun, tqSchedPause, tqSchedResume } from './views/schedule.js';
import { loadAlerts, tqPatchSystemAlert, tqPatchTaskToasts, tqRequestNotifPermission } from './views/alerts.js';
import { tqOpenMetricChart, tqOpenPeakRamChart, tqMetricPick, tqMetricAxis, tqMetricSmooth, tqMetricLog, tqMetricWhole, tqMetricClose, tqMetricCompare } from './components/metricchart.js';
import { loadSteering, tqSteerLevel, tqSteerTasks, tqSteerEnd, tqSteerCustomEnd, tqSteerSearch, tqSteerShowAll, tqSteerPick, tqSteerPickSet, tqSteerPickNone, tqSteerSelected, tqSteerDiscard, tqSteerApply, tqSteerReset, tqOpenSteering } from './views/steering.js';
import { loadUsage, setUsageMetric, setUsageSort, setUsageView, tqToggleUsageSeries, tqUsageAllRows, tqUsageProject } from './views/usage.js';
import { onHistorySearchInput, clearHistorySearch, setHistoryFilter, sortHistory, loadMoreHistory, loadPrevHistory, renderHistory, toggleHistoryPageHist, toggleHistoryCardHist, searchAllLogs, tqExportHistory, openLogSearchRun } from './views/history.js';
import { foldedTotal, tqLoadQueueFolds, tqToggleQueueGroup, inGroupOrder, syncQueueColspans, queueGroupOf, sharedWait, _queueActions, onQueueSearchInput, _syncQueueSearchClear, _resetQueueSearchForFilter, clearQueueSearch, setQueueFilter, setQueueProject, sortQueue, renderQueue, goQueuePage, _depMeta, _depTagsHtml, _queueDepHtml, blockerActionHtml, tqShowVramHolders, _queueSelKey, _progressPct, _lastRunProgressHtml, _flashQueueRow, _reapplyQueueFlash, gotoQueueDep, gotoQueueProject } from './views/queue.js';
import { renderGauges, renderWorkers } from './views/machine.js';
import { _fitsNowHtml, tqRefreshFitsNow } from './components/fitsnow.js';
import { loadDeps, renderDag, showDagTip, hideDagTip, dagNodeClick, hideDagCtxMenu, showDagCtxMenu, _dagRefreshAfterAction, _dagResetView, dagCtxStop, dagCtxRetry, dagCtxForce, dagCtxMarkProcessed, dagCtxEnable, tqDagZoomBy, tqDagScaleFrom, tqDagFocus, tqDagClearFocus } from './views/deps.js';
import { loadGroups, groupStop, groupRetry, _populateGroupChips, _updateGroupChips, _toggleGroupBar, setGroupFilter, viewGroupInQueue } from './views/groups.js';
import { loadResources, loadHardware, renderClusterUsage, renderResourceBars, limitBarHtml, hostCapacity, renderHardware, gpuProcessesHtml, saveResLimits, toggleResPanel } from './views/resources.js';
import { _closeGenModal, openModal, openAlert, openConfirm, openYamlModal, closeYamlModal, yamlModalToggleEdit, yamlModalSave, yamlModalCheck, yamlModalLoadPrevious, getResourceModalRunId, _resourceModalBodyHtml, showResourceModal, compareRun, closeResourceModal, yamlModalCopy, showToast, showAnchorToast, showUndoToast, openNewTaskModal, closeNewTaskModal, newTaskApplyPreset, newTaskSubmit, openCloneTaskModal, NEW_TASK_PRESETS } from './components/modals.js';
import { _pageSize, setQueueActive, _captureLogScrollStates, _restoreLogScrollStates, tab, tqSyncNav, tqToggleNavMore, jumpToStatus, _isRestartStatus, _requeueLabel } from './core/nav.js';
import { tqHeaderProject, tqProjectQuery, tqLoadTab, tqLoop, tqSetLang, tqRefreshBusy, tqTimelineBusy, tqMobSearchInput, tqSelectVisibleFrom, tqBusy, tqRefreshActivePage, _showPageEmpty } from './core/loader.js';
import { tqAppendLogText, tqCloseLog, tqClearLogView, tqOpenLogPanel, tqLoadStaticLog, tqSetLogFilter, tqSetLogLevel, tqToggleLogWrap, tqDownloadLog, tqLogFilterRegex, tqLogJumpFirstError, tqToggleLogPause } from './components/logdock.js';
import { _loadTaskRunHistoryHtml, _renderTaskRunHistoryHtml, toggleCardLog, _panelKey, _sseAppend, _ansiToHtml, _fetchLog, copyTaskName, copyLogTail, _resolveLogPanel, openLogIssue, _trackLogSse } from './components/runlogs.js';
import { _etaRemainingSec, fmtCpu, _runningIdentity, _gaugeStructureKey, _gpuBadgeHtml, _logChipsHtml, _usageHtml, _computeGaugeModel, _patchDashboardLive, _updateRunningTimes } from './components/runmetrics.js';
import { badge, _waitKind, friendlyErrorText, blockerChip, waitReasonHtml, res, _taskCopyIconBtn, _updateSortTh } from './util/labels.js';
import { _populateProjectSelect, _populateWorkerSelect, onProjectChange, onWorkerChange, _populateProjectChips, tqToggleProjectBar, tqFilterProjectChips, _updateProjectChipStates, isAllProjectsScope, syncQueueProjects, _updateTagChips, _toggleTagBar, toggleTagFilter, _updateBrokenDepsBanner, dismissBrokenDepsBanner } from './components/filterbars.js';
import { projectsInSetFilter, _populateSetBar, tqToggleSetNode, setProjectSet, _updateSetBulkBar, tqSetBulk, _renderCfgProjectSets, tqAssignProjectSet, tqRenameProjectSet, tqAddSetNode, tqRemoveSetNode } from './components/setfilter.js';
import { onTasksSearchInput, clearTasksSearch, _renderTaskStatsTable, loadTaskStats } from './views/taskstats.js';
import { openMobTaskPicker, closeMobTaskPicker, renderMobTaskList, mobForceTask } from './components/mobpicker.js';
import { tqQueueActive, tqCloseShortcuts, tqToggleShortcuts, tqHeaderMark, tqSyncHeaderMark, tqHighlightedTask, tqMoveQueueRow, tqTypingTarget, tqHandleKey } from './components/shortcuts.js';
import { tqLoadSavedFilters, tqFilterLabel, tqRenderSavedFilters, tqToggleSavedFilters, tqSyncStatusChips, tqToggleMobFilters, queueStatusParam, noteOpenViewMissing, tqSyncStatusChipCounts, tqApplySavedFilter, tqDeleteSavedFilter, tqCopyViewLink, tqSaveCurrentFilter, tqClearQueueFilter, tqRenderFilterSummary, tqSyncQueueChrome, tqSyncSelectAll, tqSetRowSelected, tqToggleSelectVisible, tqClearSelection, tqRenderBulkBar, tqBulkAction, tqSelectAllMatching, tqRetryAllFailed, _csvCell, tqExportQueue } from './components/queuefilters.js';
import { openCfg, closeCfg, _postJson, _pollJob, saveCfg, _sendJson, toastResult, tqCfgFocusSet, openCfgAt, tqOpenProjectLimits, tqArchiveProject, tqRenameProject, tqCfgDiscard, tqCfgTab, tqCfgFilter, tqCfgRetentionPreset, tqCfgSet, tqLimSelect, tqLimSet, tqLimParent, tqLimAddSet, tqLimDelSet } from './components/cfgmodal.js';
import { retryTaskNew, startPrioEdit, _btnPending, _btnDone, _optimisticQueueStatus, stopTask, killTask, holdTask, unholdTask, retryTask, approveTask, forceTask, startNowTask, markProcessed, enableTask, setPriority, _updateFreezeBtn, _showProjectRoot, toggleProjectFreeze, toggleProjectPause, tqRerunRun, tqDropDeps, stopAllProject, workerSync, tqSetPriority, tqPromptPriority, tqSetEnabled, ownershipUrl, postWithOwnership } from './components/taskactions.js';
import { tqLoadTabBusy, _setLifecycle, _applyMessagesBadge, _updateStatusPill, _updatePageTitle, _statusScopeProject, _scopeStatusPayload, refresh, startLiveUpdates, _dataVersionChanged, _queueStructuralKey, _patchQueueLiveFromRunning, tqRetryNow } from './core/refresh.js';
import { UI_TABS, _readUiUrl, _mergedUiState, tqViewLink, _buildUiSearchParams, _syncUrl, _activateTabFromUrl, _applyUiVars, setProject, toggleProjectChip, _syncProjSelect, setProjectAndWait } from './core/url.js';
import { tqRestoreViewFilters, tqSaveViewFilters } from './core/viewstate.js';
import { _isFirstRun, _onboardHtml, tqCopyFirstRun } from './components/onboard.js';
import { renderSideLoad, sideLoadModel } from './components/sideload.js';
import { renderNeedsYou, idleText, silentRuns } from './components/needsyou.js';
import { loadFailureSummary, renderFailureSummary, tqRetryFailureCode } from './components/failsummary.js';
import { installWhyHover } from './components/whyhover.js';
import { _sparkScale, _sparkUnit, _sparkFmt, _sparkCaption, tqClearSparks, tqRecordSparks, _sparkPoints, _drawSparklineOnCanvas, _drawSparkline } from './components/sparks.js';
import { _tlClock, _tlAt, _tlTicks, loadTimeline, _loadTimelineNow } from './views/timeline.js';
import { _activePageTab, _helpTopicHtml, openHelp, closeHelp, tqOpenGuide, loadDocsPage, tqDocsJump, loadDoc } from './views/docs.js';
import { tqApplyQueueColumns, tqToggleColumnsMenu, tqSetQueueColumn, tqSetQueueColumnFromBox, tqHiddenQueueCols, tqQueueColumnClasses, tqSetHiddenQueueCols } from './components/columns.js';
import { tqPaletteItems, tqPaletteFilter, tqPaletteSearch, tqPaletteMerge } from './components/palette.js';
import { tqFindTask, tqOnTaskCellClick, tqOpenDrawer, tqCloseDrawer, tqSyncDrawerLive, tqPaintDrawerHead, tqDrawerPrio, tqDrawerToggleEnabled, tqDrawerTab, tqPaintDrawerBody, tqDrawerToggleYaml, tqDrawerSaveYaml, tqDrawerCopyYaml, tqDrawerAction, tqDrawerWhy, tqDrawerLoadCheckpoints, tqDrawerRestoreCheckpoint, metricSparkSvg } from './components/drawer.js';
import { tqApplyTheme, tqApplyFont, togglePrefs, tqSyncPrefs, tqSetQuietHours, tqInQuietHours, tqSetOperator, tqSetMineScope, tqSetApiToken } from './components/prefs.js';
import { toggleNotifPanel, _notifMarkRead, tqAlertDetailHtml, tqToggleAlertDetail, _openAlertsTab, _fetchNotifications, _renderNotifPanel, tqSetNotifTypeFilter, tqSetNotifProjectFilter, tqSyncQuietIndicator, tqNotifKey, tqDedupeAlertToasts } from './components/notifications.js';

const _exports = {
  tqRetryNow,
  tqDagFocus, tqDagClearFocus,
  loadFailureSummary, renderFailureSummary, tqRetryFailureCode,
  _trackLogSse,
  metricSparkSvg,
  tqSetLogFilter, tqSetLogLevel, tqToggleLogWrap, tqDownloadLog, tqLogFilterRegex, tqToggleLogPause,
  tqApplyQueueColumns, tqToggleColumnsMenu, tqSetQueueColumn, tqSetQueueColumnFromBox, tqHiddenQueueCols, tqQueueColumnClasses, tqSetHiddenQueueCols,
  showUndoToast,
  tqPaletteItems, tqPaletteFilter, tqPaletteSearch, tqPaletteMerge,
  loadResources, loadHardware, renderClusterUsage, renderResourceBars, limitBarHtml, hostCapacity, renderHardware, gpuProcessesHtml, saveResLimits, toggleResPanel,
  _closeGenModal, openModal, openAlert, openConfirm, openYamlModal, closeYamlModal, yamlModalToggleEdit, yamlModalSave, yamlModalCheck, yamlModalLoadPrevious, getResourceModalRunId, _resourceModalBodyHtml, showResourceModal, compareRun, closeResourceModal, yamlModalCopy, showToast, showAnchorToast,
  openNewTaskModal, closeNewTaskModal, newTaskApplyPreset, newTaskSubmit, openCloneTaskModal, NEW_TASK_PRESETS,
  _pageSize, setQueueActive, _captureLogScrollStates, _restoreLogScrollStates, tab, tqToggleNavMore, jumpToStatus, _isRestartStatus, _requeueLabel,
  tqHeaderProject, tqProjectQuery, tqLoadTab, tqLoop, tqSetLang, tqRefreshBusy, tqTimelineBusy, tqMobSearchInput, tqSelectVisibleFrom, tqBusy, tqRefreshActivePage, _showPageEmpty,
  tqAppendLogText, tqCloseLog, tqClearLogView, tqOpenLogPanel, tqLoadStaticLog, tqLogJumpFirstError,
  _loadTaskRunHistoryHtml, _renderTaskRunHistoryHtml, toggleCardLog, _panelKey, _sseAppend, _ansiToHtml, _fetchLog, copyTaskName, copyLogTail, _resolveLogPanel, openLogIssue,
  _etaRemainingSec, fmtCpu, _runningIdentity, _gaugeStructureKey, _gpuBadgeHtml, _logChipsHtml, _usageHtml, _computeGaugeModel, _patchDashboardLive, _updateRunningTimes,
  badge, _waitKind, friendlyErrorText, blockerChip, waitReasonHtml, res, _taskCopyIconBtn, _updateSortTh,
  _populateProjectSelect, _populateWorkerSelect, onProjectChange, onWorkerChange, _populateProjectChips, tqToggleProjectBar, tqFilterProjectChips, _updateProjectChipStates, isAllProjectsScope, syncQueueProjects, _updateTagChips, _toggleTagBar, toggleTagFilter, _updateBrokenDepsBanner, dismissBrokenDepsBanner,
  projectsInSetFilter, _populateSetBar, tqToggleSetNode, setProjectSet, _updateSetBulkBar, tqSetBulk, _renderCfgProjectSets, tqAssignProjectSet, tqRenameProjectSet, tqAddSetNode, tqRemoveSetNode,
  onTasksSearchInput, clearTasksSearch, _renderTaskStatsTable, loadTaskStats,
  openMobTaskPicker, closeMobTaskPicker, renderMobTaskList, mobForceTask,
  tqQueueActive, tqCloseShortcuts, tqToggleShortcuts, tqHeaderMark, tqSyncHeaderMark, tqHighlightedTask, tqMoveQueueRow, tqTypingTarget, tqHandleKey,
  tqLoadSavedFilters, tqFilterLabel, tqRenderSavedFilters, tqToggleSavedFilters, tqSyncStatusChips, tqToggleMobFilters, queueStatusParam, noteOpenViewMissing, tqSyncStatusChipCounts, tqApplySavedFilter, tqDeleteSavedFilter, tqCopyViewLink, tqSaveCurrentFilter, tqClearQueueFilter, tqRenderFilterSummary, tqSyncQueueChrome, tqSyncSelectAll, tqSetRowSelected, tqToggleSelectVisible, tqClearSelection, tqRenderBulkBar, tqBulkAction, tqSelectAllMatching, tqRetryAllFailed, _csvCell, tqExportQueue,
  openCfg, closeCfg, _postJson, _pollJob, saveCfg, _sendJson, toastResult, tqCfgFocusSet, openCfgAt, tqOpenProjectLimits, tqArchiveProject, tqRenameProject, tqCfgDiscard, tqCfgTab, tqCfgFilter, tqCfgRetentionPreset, tqCfgSet, tqLimSelect, tqLimSet, tqLimParent, tqLimAddSet, tqLimDelSet,
  retryTaskNew, startPrioEdit, _btnPending, _btnDone, _optimisticQueueStatus, stopTask, killTask, holdTask, unholdTask, retryTask, approveTask, forceTask, startNowTask, markProcessed, enableTask, setPriority, _updateFreezeBtn, _showProjectRoot, toggleProjectFreeze, toggleProjectPause, tqRerunRun, tqDropDeps, stopAllProject, workerSync, tqSetPriority, tqPromptPriority, tqSetEnabled, ownershipUrl, postWithOwnership,
  tqLoadTabBusy, _setLifecycle, _applyMessagesBadge, _updateStatusPill, _updatePageTitle, _statusScopeProject, _scopeStatusPayload, refresh, startLiveUpdates,
  UI_TABS, _readUiUrl, _mergedUiState, tqViewLink, _buildUiSearchParams, _syncUrl, _activateTabFromUrl, _applyUiVars, setProject, toggleProjectChip, _syncProjSelect, setProjectAndWait,
  _sparkScale, _sparkUnit, _sparkFmt, _sparkCaption, tqClearSparks, tqRecordSparks, _sparkPoints, _drawSparklineOnCanvas, _drawSparkline,
  _tlClock, _tlAt, _tlTicks, loadTimeline, _loadTimelineNow,
  _activePageTab, _helpTopicHtml, openHelp, closeHelp, tqOpenGuide, loadDocsPage, tqDocsJump, loadDoc,
  tqFindTask, tqOnTaskCellClick, tqOpenDrawer, tqCloseDrawer, tqSyncDrawerLive, tqPaintDrawerHead, tqDrawerPrio, tqDrawerToggleEnabled, tqDrawerTab, tqPaintDrawerBody, tqDrawerToggleYaml, tqDrawerSaveYaml, tqDrawerCopyYaml, tqDrawerAction, tqDrawerWhy, tqDrawerLoadCheckpoints, tqDrawerRestoreCheckpoint,
  tqApplyTheme, tqApplyFont, togglePrefs, tqSyncPrefs, tqSetQuietHours, tqInQuietHours, tqSetOperator, tqSetMineScope, tqSetApiToken,
  toggleNotifPanel, _notifMarkRead, tqAlertDetailHtml, tqToggleAlertDetail, _openAlertsTab, _fetchNotifications, _renderNotifPanel, tqSetNotifTypeFilter, tqSetNotifProjectFilter, tqSyncQuietIndicator, tqNotifKey, tqDedupeAlertToasts,
  loadGroups, groupStop, groupRetry, _populateGroupChips, _updateGroupChips, _toggleGroupBar, setGroupFilter, viewGroupInQueue,
  loadDeps, renderDag, showDagTip, hideDagTip, dagNodeClick, hideDagCtxMenu, showDagCtxMenu, _dagRefreshAfterAction, _dagResetView, dagCtxStop, dagCtxRetry, dagCtxForce, dagCtxMarkProcessed, dagCtxEnable, tqDagZoomBy, tqDagScaleFrom,
  renderGauges, renderWorkers, 
  _fitsNowHtml, tqRefreshFitsNow,
  renderNeedsYou, idleText, silentRuns, _isFirstRun, _onboardHtml, tqCopyFirstRun, renderSideLoad, sideLoadModel, tqSyncNav, tqRestoreViewFilters, tqSaveViewFilters,
  toggleQueueLog, tailQueueLog,
  onQueueSearchInput, _syncQueueSearchClear, foldedTotal, tqLoadQueueFolds, tqToggleQueueGroup, inGroupOrder, syncQueueColspans, queueGroupOf, sharedWait, _queueActions, _resetQueueSearchForFilter, clearQueueSearch, setQueueFilter, setQueueProject, sortQueue, renderQueue, goQueuePage, _depMeta, _depTagsHtml, _queueDepHtml, blockerActionHtml, tqShowVramHolders, _queueSelKey, _progressPct, _lastRunProgressHtml, _flashQueueRow, _reapplyQueueFlash, gotoQueueDep, gotoQueueProject,
  toggleHistoryLog, toggleHistoryCardLog, tailHistoryCardLog, tailHistoryLog,
  onHistorySearchInput, clearHistorySearch, setHistoryFilter, sortHistory, loadMoreHistory, loadPrevHistory, renderHistory,
  toggleHistoryPageHist, toggleHistoryCardHist, searchAllLogs, tqExportHistory, openLogSearchRun,
  tqOpenMetricChart, tqOpenPeakRamChart, tqMetricPick, tqMetricAxis, tqMetricSmooth, tqMetricLog, tqMetricWhole, tqMetricClose, tqMetricCompare,
  loadSteering, tqSteerLevel, tqSteerTasks, tqSteerEnd, tqSteerCustomEnd, tqSteerSearch, tqSteerShowAll, tqSteerPick, tqSteerPickSet, tqSteerPickNone, tqSteerSelected, tqSteerDiscard, tqSteerApply, tqSteerReset, tqOpenSteering,
  loadUsage, setUsageMetric, setUsageSort, setUsageView, tqToggleUsageSeries, tqUsageAllRows, tqUsageProject,
  loadAudit, tqRollbackConfig, tqExportAudit,
  loadMessages, tqAckMessage, tqAckMessageKind, tqToggleMessageGroup, groupMessages, messageRowHtml, tqAckAllMessages, tqToggleMessagesAll, loadSubscriptions, tqSaveSubscription,
  loadApiTokens, tqCreateToken, tqRevokeToken, tqRotateToken, tqCopyOnceToken,
  loadSchedules, tqSelectSchedule, tqNewSchedule, tqSchedRun, tqSchedPause, tqSchedResume,
  loadAlerts, tqPatchSystemAlert, tqPatchTaskToasts, tqRequestNotifPermission,
  escHtml, jsq, taskKey, qrowId, domIdPart, fmt, dur,
  _appendLog: appendLog, _LOG_CAP_CHARS: LOG_CAP_CHARS,
  tqEventSource, openStream, _fetchJson: fetchJson, _fetchJsonEtag: fetchJsonEtag,
  tqPerfEnabled, tqDominantTimingPhase,
  _dataVersionChanged, _queueStructuralKey, _patchQueueLiveFromRunning,
  tqAct: act, TQ_THIS: THIS, TQ_EVENT: EVENT,
  _applyLogSearch: applyLogSearch, searchLog, logSearchNav, openLogStream, logTailText,
  tqLogLineHtml: logLineHtml, classifyLogLine, trackLogSse, LOG_SSE_MAX,
};
// Names used only as data-* click actions: registered for the action dispatcher, kept off window.
const _ACTION_ONLY = new Set([
  'tqDownloadLog',
  'tqApplyQueueColumns',
  'tqToggleColumnsMenu',
  'tqSetQueueColumnFromBox',
  'loadHardware',
  'renderClusterUsage',
  '_closeGenModal',
  'tqSetLang',
  'tqRefreshBusy',
  'tqTimelineBusy',
  'tqMobSearchInput',
  'tqSelectVisibleFrom',
  'tqToggleSetNode',
  'tqSetBulk',
  'tqAssignProjectSet',
  'tqRenameProjectSet',
  'tqAddSetNode',
  'tqRemoveSetNode',
  'tqToggleSavedFilters',
  'tqRenderFilterSummary',
  'tqCfgFocusSet',
  'startLiveUpdates',
  'toggleProjectChip',
  'tqOnTaskCellClick',
  'tqSetQuietHours',
  'tqSetApiToken',
  'tqToggleAlertDetail',
  '_openAlertsTab',
  '_renderNotifPanel',
  'tqSetNotifTypeFilter',
  'tqSetNotifProjectFilter',
  '_toggleGroupBar',
  'setGroupFilter',
  'renderDag',
  'showDagTip',
  'hideDagTip',
  'dagNodeClick',
  'hideDagCtxMenu',
  '_dagResetView',
  'dagCtxStop',
  'dagCtxRetry',
  'dagCtxForce',
  'dagCtxMarkProcessed',
  'dagCtxEnable',
  '_fitsNowHtml',
  'tailQueueLog',
  'onQueueSearchInput',
  'clearQueueSearch',
  'setQueueProject',
  'sortQueue',
  'goQueuePage',
  '_reapplyQueueFlash',
  'gotoQueueDep',
  'gotoQueueProject',
  'tailHistoryCardLog',
  'tailHistoryLog',
  'onHistorySearchInput',
  'clearHistorySearch',
  'setHistoryFilter',
  'sortHistory',
  'loadMoreHistory',
  'loadPrevHistory',
  'toggleHistoryPageHist',
  'toggleHistoryCardHist',
  'searchAllLogs',
  'tqExportHistory',
  'openLogSearchRun',
  'tqOpenMetricChart',
  'tqOpenPeakRamChart',
  'tqMetricPick',
  'tqMetricAxis',
  'tqMetricSmooth',
  'tqMetricLog',
  'tqMetricWhole',
  'tqMetricClose',
  'tqMetricCompare',
  'loadSteering',
  'tqSteerLevel',
  'tqSteerTasks',
  'tqSteerEnd',
  'tqSteerCustomEnd',
  'tqSteerSearch',
  'tqSteerShowAll',
  'tqSteerPick',
  'tqSteerPickSet',
  'tqSteerPickNone',
  'tqSteerSelected',
  'tqSteerDiscard',
  'tqSteerApply',
  'tqSteerReset',
  'tqOpenSteering',
  'setUsageMetric',
  'setUsageSort',
  'setUsageView',
  'tqUsageAllRows',
  'tqUsageProject',
  'tqToggleUsageSeries',
  'tqRollbackConfig',
  'tqCreateToken',
  'tqRevokeToken',
  'tqRotateToken',
  'tqCopyOnceToken',
  'tqSelectSchedule',
  'tqNewSchedule',
  'tqSchedRun',
  'tqSchedPause',
  'tqSchedResume',
  'tqPatchSystemAlert',
  'tqRequestNotifPermission',
  'jsq',
  '_appendLog',
  '_LOG_CAP_CHARS',
  '_dataVersionChanged',
  '_queueStructuralKey',
  'searchLog',
  'logSearchNav',
  'classifyLogLine',
  'LOG_SSE_MAX',
]);
for (const [name, fn] of Object.entries(_exports)) {
  if (!_ACTION_ONLY.has(name)) /** @type {any} */ (window)[name] = fn;
}
registerActions(_exports);
// refresh.js defines these on window; data-click dispatch is registry-only, so register them too
// (the health pill / acknowledge buttons were dead clicks before).
registerActions({ tqHealthClick: /** @type {any} */ (window).tqHealthClick, tqHealthAck: /** @type {any} */ (window).tqHealthAck });

import { S } from './core/state.js';
import { installA11y } from './util/a11y.js';
import { watchDataStyles } from './util/inlinestyle.js';
window.tqState = S;

/** Full UI boot (was classic app.js). Idempotent. */
if (typeof document !== 'undefined') watchDataStyles(document);

export function tqBootApp() {
  if (typeof document === 'undefined' || window.__tqBooted) return;
  window.__tqBooted = true;
  installActions(document);
  installA11y(document);
  installWhyHover(document);

  S.historyLimit = S.historyPageSize;
  S.bootUi = _mergedUiState();
  _applyUiVars(S.bootUi);
  tqLoadQueueFolds();
  tqRestoreViewFilters(!!S.bootUi.sort);
  window.addEventListener('pagehide', tqSaveViewFilters);
  tqSyncPrefs();
  document.addEventListener('keydown', tqHandleKey);

  const name = _activateTabFromUrl((S.bootUi && S.bootUi.tab) || 'queue');
  tqLoadTabBusy(name);
  _syncUrl({ replace: true });

  window.addEventListener('popstate', function () {
    const fromUrl = _readUiUrl();
    S.applyingUrl = true;
    let tabName;
    try {
      _applyUiVars({
        project: fromUrl.project || 'all',
        projects: fromUrl.projects || null,
        status: fromUrl.status || 'open',
        q: Object.prototype.hasOwnProperty.call(fromUrl, 'q') ? fromUrl.q : '',
        group: fromUrl.group || null,
        set: fromUrl.set || null,
        tag: fromUrl.tag || null,
        doc: fromUrl.doc || null,
        sort: fromUrl.sort || null,
        hide: fromUrl.hide || null,
      });
      tabName = _activateTabFromUrl(fromUrl.tab || 'queue');
    } finally {
      S.applyingUrl = false;
    }
    tqLoadTabBusy(tabName);
    _syncUrl({ replace: true });
  });

  startLiveUpdates();

  const _mobPicker = document.getElementById('mob-task-picker');
  if (_mobPicker) {
    _mobPicker.addEventListener('click', function (e) {
      if (e.target === this) closeMobTaskPicker();
    });
  }

  tqLoadSavedFilters();
  tqApplyQueueColumns();
  const _queueRoot = document.getElementById('queue');
  if (_queueRoot) {
    // Shift-click selects a contiguous range of visible rows (anchor = last plain click).
    _queueRoot.addEventListener('click', function (e) {
      const tgt = /** @type {Element} */ (e.target);
      const cb = tgt.closest && tgt.closest('.q-row-check');
      if (!cb || !e.shiftKey || !S.queueSelectAnchor) return;
      const rows = S.queueExportRows || S.queue || [];
      const keys = rows.map(t => _queueSelKey(t.project, t.task_id));
      const a = keys.indexOf(S.queueSelectAnchor);
      const cur = _queueSelKey(cb.getAttribute('data-project'), cb.getAttribute('data-task'));
      const b = keys.indexOf(cur);
      if (a < 0 || b < 0) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      const [lo, hi] = a < b ? [a, b] : [b, a];
      for (let i = lo; i <= hi; i++) {
        const k = keys[i];
        const sep = k.indexOf('\0');
        tqSetRowSelected(k.slice(0, sep), k.slice(sep + 1), true);
      }
      document.querySelectorAll('#queue .q-row-check').forEach(el => {
        const k = _queueSelKey(el.getAttribute('data-project'), el.getAttribute('data-task'));
        /** @type {HTMLInputElement} */ (el).checked = S.queueSelection.has(k);
      });
    }, true);
    _queueRoot.addEventListener('change', function (e) {
      const tgt = /** @type {Element} */ (e.target);
      const cb = tgt.closest && tgt.closest('.q-row-check');
      if (!cb) return;
      const project = cb.getAttribute('data-project');
      const task = cb.getAttribute('data-task');
      tqSetRowSelected(project, task, /** @type {HTMLInputElement} */ (cb).checked);
      S.queueSelectAnchor = _queueSelKey(project, task);
    });
  }
  dismissOnOutsideClick('saved-filters-pop', 'saved-filters-btn');

  (function () {
    let _notifInFlight = false;
    async function _pollNotif() {
      if (_notifInFlight || document.hidden) return;  // hidden tab: catch up on visibilitychange
      _notifInFlight = true;
      try { await _fetchNotifications(false); }
      finally { _notifInFlight = false; }
    }
    // A burst of finished tasks sends one transition event each; coalesce them into one fetch per second.
    let _notifSoon = null;
    window.tqNotifOnLiveEvent = function () {
      if (_notifSoon) return;
      _notifSoon = setTimeout(() => { _notifSoon = null; _pollNotif(); }, 1000);
    };
    document.addEventListener('visibilitychange', () => { if (!document.hidden) _pollNotif(); });
    _pollNotif();
    let _notifTimer = null;
    function _scheduleNotifPoll() {
      if (_notifTimer) clearTimeout(_notifTimer);
      const live = typeof S !== 'undefined' && S.sseState === 'live';
      _notifTimer = setTimeout(async () => {
        await _pollNotif();
        _scheduleNotifPoll();
      }, live ? 30000 : 10000);
    }
    _scheduleNotifPoll();
  })();

  (function () {
    if ('serviceWorker' in navigator && location.protocol !== 'file:') {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
    function sync() {
      const b = document.getElementById('offline-banner');
      if (!b) return;
      if (navigator.onLine) {
        if (b.dataset.pwaOffline === '1') {
          b.style.display = 'none';
          delete b.dataset.pwaOffline;
        }
        return;
      }
      b.dataset.pwaOffline = '1';
      b.style.display = '';
      const msg = b.querySelector('[data-i18n="status.offline"]') || b;
      if (typeof i18n !== 'undefined') {
        try { msg.textContent = i18n.t('pwa.offline') || i18n.t('status.offline'); } catch (_) {}
      }
    }
    window.addEventListener('online', sync);
    window.addEventListener('offline', sync);
    sync();
  })();
}

window.tqBootApp = tqBootApp;
registerActions({ tqBootApp });

if (typeof document !== 'undefined') {
  const boot = () => { try { tqBootApp(); } catch (e) { console.error('[tq] boot failed', e); } };
  // Wait for the locale catalog (capped, so a hung fetch never blocks the UI).
  const go = () => {
    const ready = window.i18n && window.i18n.ready;
    if (!ready) { boot(); return; }
    Promise.race([ready, new Promise(r => setTimeout(r, 3000))]).catch(() => {}).then(boot);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go, { once: true });
  else go();
}

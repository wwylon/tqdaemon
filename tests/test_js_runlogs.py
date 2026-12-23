"""Behavior tests for components/runlogs.js (log fetch/ANSI, copy helpers, history toggles, log-issue jumps)."""

from __future__ import annotations

from tests.test_js_app import run_js
from tests.test_js_smoke import EV

PRE = """
const { g, doc, S } = await setup({ app: true, routes: {} });
await g.flush();
const alerts = []; g.openAlert = (m, t) => alerts.push([m, t]);
const r = {};
const $ = (id, o) => doc.getElementById(id) || doc.add(id, o);
"""


def _js(body: str) -> str:
    return EV + PRE + body + "\nconsole.log('RESULT:' + JSON.stringify(r));\n"


def test_panel_key_prefixes_and_ansi_rendering_escapes_html():
    out = run_js(
        _js("""
r.keys = ['qc-log-pre-1', 'q-log-pre-1', 'hc-x', 'h-x', 'zzz'].map(p => g._panelKey(p, 9));
r.esc = g._ansiToHtml('<b>&</b>');
r.color = g._ansiToHtml('\\x1b[31mred\\x1b[0m plain');
r.kw = [g._ansiToHtml('ERROR boom'), g._ansiToHtml('WARN x'), g._ansiToHtml('DEBUG y'), g._ansiToHtml('fine')];
r.unclosed = g._ansiToHtml('\\x1b[31mred');
""")
    )
    assert out["keys"] == ["qc:9", "q:9", "h:9", "h:9", "q:9"]
    assert out["esc"] == "&lt;b&gt;&amp;&lt;/b&gt;"
    assert "red</span>" in out["color"] and out["color"].endswith(" plain")
    assert "#e74c3c" in out["kw"][0] and "#f39c12" in out["kw"][1] and "0.6" in out["kw"][2] and out["kw"][3] == "fine"
    assert out["unclosed"].endswith("</span>")


def test_sse_append_counts_and_skips_trim_for_small_logs():
    out = run_js(
        _js("""
const pre = { _t: '', _n: 0, insertAdjacentHTML(p, h) { this._t += h; }, get textContent() { return this._t; } };
for (let i = 0; i < 40; i++) g._sseAppend(pre, 'a\\n');
r.len = pre._t.length; r.count = pre._sseCount;
""")
    )
    assert out["len"] == 80 and out["count"] == 40


def test_fetch_log_renders_banner_stores_content_and_reports_errors():
    out = run_js(
        _js("""
const pre = $('q-log-pre-3');
S.expandedLogs['q:3'] = { content: '' };
const hdr = { 'X-Log-Size': String(3 * 1024 * 1024), 'X-Log-Truncated': '1' };
g.fetch = async () => ({ ok: true, headers: { get: k => hdr[k] || null }, text: async () => 'hello <x>\\nERROR bad' });
await g._fetchLog(3, 'q-log-pre-3');
r.html = [pre.innerHTML.includes('hello &lt;x&gt;'), pre.innerHTML.includes('runlog.largeBanner'), S.expandedLogs['q:3'].content];
hdr['X-Log-Truncated'] = '0';
await g._fetchLog(3, 'q-log-pre-3');
r.noBanner = !pre.innerHTML.includes('runlog.largeBanner');
g.fetch = async () => { throw new Error('offline'); };
await g._fetchLog(3, 'q-log-pre-3');
r.err = pre.textContent;
""")
    )
    assert out["html"] == [True, True, "hello <x>\nERROR bad"]
    assert out["noBanner"] is True and out["err"].startswith("log.loadError")


def test_copy_log_tail_prefers_stored_content_and_alerts_when_empty():
    out = run_js(
        _js("""
const copied = []; g.navigator.clipboard.writeText = async t => copied.push(t);
const lines = Array.from({ length: 150 }, (_, i) => 'l' + i).join('\\n');
S.expandedLogs['q:5'] = { content: lines };
await g.copyLogTail(5, 'q-log-pre-5', null);
const tail = copied[0].split('\\n');
r.tail = [tail.length <= 100, tail[tail.length - 1]];
S.expandedLogs['q:7'] = { content: '' }; $('q-log-pre-7').textContent = '   ';
await g.copyLogTail(7, 'q-log-pre-7', null);
r.empty = [copied.length, alerts.length];
await g.copyTaskName('p', 't', null);
r.name = copied[1];
g.navigator.clipboard.writeText = async () => { throw new Error('denied'); };
await g.copyTaskName('p', 't', null);
r.fail = alerts.slice(-1)[0][0];
""")
    )
    assert out["tail"] == [True, "l149"]
    assert out["empty"] == [1, 1] and out["name"] == "p/t"
    assert out["fail"].startswith("modal.copyFailedMsg")


def test_history_helpers_render_rows_limit_and_fallbacks():
    out = run_js(
        _js("""
r.empty = g._renderTaskRunHistoryHtml('p', 't', [], null);
r.many = g._renderTaskRunHistoryHtml('p', 't', Array.from({ length: 25 }, (_, i) => ({ run_id: i, status: 'x' })), null).includes('runlog.showingLatest');
const one = g._renderTaskRunHistoryHtml('p', 't', [{ run_id: 4, status: 'failed', worker_id: 'w<1>', exit_code: 1 }], null);
r.one = [one.includes('w&lt;1&gt;'), one.includes('#4')];
g.fetch = async () => { throw new Error('down'); };
r.failed = (await g._loadTaskRunHistoryHtml('p', 't')).includes('runlog.loadFailed');
""")
    )
    assert "runlog.none" in out["empty"]
    assert out["many"] is True and out["one"] == [True, True] and out["failed"] is True


def test_resolve_log_panel_and_open_log_issue_prefills_search():
    out = run_js(
        _js("""
r.none = g._resolveLogPanel(1);
$('qc-log-wrap-2'); $('q-log-row-3');
r.panels = [g._resolveLogPanel(2).panel, g._resolveLogPanel(3, { rowId: 'x' }).panel];
const applied = []; g._applyLogSearch = (...a) => applied.push(a);
const inp = $('log-search-inp-q-log-pre-2');
S.expandedLogs['q:2'] = { content: 'ERROR here' };
await g.openLogIssue(2, 'q', 'err', 'p', 't', '', true);
r.issue = [S.logSearch['q-log-pre-2'], inp.value];
await g.openLogIssue(0, 'q', 'warn'); r.noRun = S.logSearch['q-log-pre-0'] === undefined;
""")
    )
    assert out["none"] is None and out["panels"] == ["qc", "q"]
    assert out["issue"] == [{"query": "error", "current": 0}, "ERROR"]
    assert out["noRun"] is True


def test_fetch_log_drops_a_response_that_arrives_after_a_newer_request():
    out = run_js(
        _js("""
const pre = $('q-log-pre-4');
const pending = [];
g.fetch = url => new Promise(res => pending.push(t => res({ ok: true, headers: { get: () => null }, text: async () => t })));
const older = g._fetchLog(4, 'q-log-pre-4'); const newer = g._fetchLog(4, 'q-log-pre-4');
pending[1]('NEW'); await newer;
pending[0]('OLD'); await older;
r.html = pre.innerHTML;
""")
    )
    assert "NEW" in out["html"] and "OLD" not in out["html"]


def test_fetch_log_incremental_appends_from_offset():
    out = run_js(
        _js("""
const pre = $('q-log-pre-4');
const urls = [];
let hdr = { 'X-Log-Next': '6' }, body = 'a\\nb\\nc\\n';
g.fetch = async u => (urls.push(u), { ok: true, headers: { get: k => hdr[k] || null }, text: async () => body });
await g._fetchLog(4, 'q-log-pre-4');
hdr = { 'X-Log-From': '6', 'X-Log-Next': '8' }; body = 'd\\n';
await g._fetchLog(4, 'q-log-pre-4');
r.after = pre.innerHTML.includes('a') && pre.innerHTML.includes('d');
const before = pre.innerHTML;
hdr = { 'X-Log-From': '8', 'X-Log-Next': '8' }; body = '';
await g._fetchLog(4, 'q-log-pre-4');
r.same = pre.innerHTML === before;
g._sseAppend(pre, 'x\\n');
await g._fetchLog(4, 'q-log-pre-4');
r.urls = urls;
""")
    )
    assert out["urls"] == ["/api/logs/4", "/api/logs/4?from=6", "/api/logs/4?from=8", "/api/logs/4"]
    assert out["after"] and out["same"]


def test_log_stream_cap_spans_every_map():
    """F-347: one LOG_SSE_MAX across all maps, so views cannot each keep their own streams."""
    out = run_js(
        _js("""
const mk = () => ({ closed: false, close() { this.closed = true; } });
const es = [mk(), mk(), mk(), mk()];
g._trackLogSse(S.logSseMap, 1, es[0]);
g._trackLogSse(S.cardLogSseMap, 2, es[1]);
g._trackLogSse(S.logSseMap, 3, es[2]);
g._trackLogSse(S.cardLogSseMap, 4, es[3]);   // 4th stream across ALL maps: the oldest must be evicted
r.closed = es.map(e => e.closed);
""")
    )
    assert out["closed"] == [True, False, False, False]


def test_messages_badge_follows_the_status_payload_and_is_labelled():
    out = run_js(
        _js("""
const b = $('nav-messages-badge', { hidden: true, textContent: '' });
g._applyMessagesBadge(3);
r.on = [b.textContent, b.hidden, b.attrs && b.attrs['aria-label']];
g._applyMessagesBadge(0);
r.off = [b.textContent, b.hidden];
g._applyMessagesBadge(undefined);   // an old daemon without the field: leave it alone
r.untouched = b.textContent;
""")
    )
    assert out["on"][:2] == ["3", False]
    assert out["off"] == ["0", True] and out["untouched"] == "0"


def test_banner_warns_when_every_live_stream_slot_is_taken():
    out = run_js(
        _js("""
const b = $('lifecycle-banner', { style: {}, textContent: '' });
g._setLifecycle({ sse_full: true }, 0);
r.full = [b.textContent.includes('lifecycle.sseFull'), b.style.display];
g._setLifecycle({ sse_full: false }, 0);
r.free = b.style.display;
g._setLifecycle({ draining: true, sse_full: true }, 3);
r.drainWins = b.textContent.includes('lifecycle.draining');  // a stronger state keeps priority
""")
    )
    assert out["full"] == [True, ""] and out["free"] == "none" and out["drainWins"] is True


def test_token_rows_show_expiry_and_rotate():
    out = run_js(
        _js("""
const past = new Date(Date.now() - 86400000).toISOString(), future = new Date(Date.now() + 5 * 86400000).toISOString();
g.fetch = async (url) => ({ ok: true, json: async () => ({ tokens: [
  { id: 1, name: 'live', prefix: 'tq_live_a', scope: 'read', created_at: past, expires_at: future, revoked_at: null },
  { id: 2, name: 'old', prefix: 'tq_live_b', scope: 'read', created_at: past, expires_at: past, revoked_at: null },
  { id: 3, name: 'forever', prefix: 'tq_live_c', scope: 'write', created_at: past, expires_at: null, revoked_at: null },
  { id: 4, name: 'gone', prefix: 'tq_live_d', scope: 'read', created_at: past, expires_at: null, revoked_at: past },
] }), headers: { get: () => null } });
await g.loadApiTokens();
const html = doc.getElementById('tokens-tbody').innerHTML;
r.rotateButtons = (html.match(/tqRotateToken/g) || []).length;   // not for the revoked one
r.expired = html.includes('api.expired');
r.rows = doc.getElementById('tokens-tbody').innerHTML.split('<tr>').length - 1;
""")
    )
    assert out["rotateButtons"] == 3 and out["expired"] is True and out["rows"] == 4

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import Mock

from fastapi.testclient import TestClient

from api.app import app


ROOT = Path(__file__).resolve().parents[1]
APP_SOURCE = (ROOT / "DASHBOARD" / "app.js").read_text(encoding="utf-8")
THEME_GUARD_SOURCE = (ROOT / "DASHBOARD" / "theme_guard.js").read_text(encoding="utf-8")
CSS_SOURCE = (ROOT / "DASHBOARD" / "dashboard.css").read_text(encoding="utf-8")
INDEX_SOURCE = (ROOT / "DASHBOARD" / "index.html").read_text(encoding="utf-8")


def test_request_json_records_redacted_fetch_diagnostics():
    out = run_node(
        """
        import {requestJson} from './DASHBOARD/utils.js';
        globalThis.__dreamerolFetchDiagnostics = [];
        const originalFetch = globalThis.fetch;
        const originalWarn = console.warn;
        const warnings = [];
        const result = {thrown: null};
        try {
            console.warn = (...args) => { warnings.push(args); };
            globalThis.fetch = async () => {
                const error = new TypeError('Failed for Bearer abc123 token=xyz789');
                error.cause = new Error('cause secret=hide-me');
                throw error;
            };
            try { await requestJson('/api/sync?token=leak=123'); } catch (e) {
                result.thrown = {kind:e.kind, message:e.message};
            }
        } finally {
            globalThis.fetch = originalFetch;
            console.warn = originalWarn;
        }
        console.log(JSON.stringify({
            thrown: result.thrown,
            entries: globalThis.__dreamerolFetchDiagnostics,
            warnings: warnings.map(w => w[0]),
        }));
        """
    )
    assert out["thrown"] == {"kind": "network", "message": "Could not reach the server."}
    assert len(out["entries"]) == 1
    entry = out["entries"][0]
    assert entry["endpoint"] == "/api/sync"
    assert entry["name"] == "TypeError"
    assert "Bearer [redacted]" in entry["message"]
    assert "token=[redacted]" in entry["message"]
    assert "secret=[redacted]" in entry["cause"]
    assert out["warnings"] == ["[requestJson] fetch failure"]


def theme_guard_css_source():
    return CSS_SOURCE[CSS_SOURCE.index("@layer dreamerol-guard"):]


def run_node(script):
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    stdout = result.stdout.strip()
    return json.loads(stdout) if stdout else None


def test_three_selected_repositories_are_ready_then_confirmed():
    out = run_node(
        """
        import {isReadyCandidate,isSyncConfirmedRepository} from './DASHBOARD/utils.js';
        const names=['u/a','u/b','u/c'];
        const ready=names.map(repository=>({repository,fork:true,status:'pending',check_status:'pending',ahead_by:0,behind_by:1}));
        const confirmed=ready.map(repo=>({...repo,status:'behind',check_status:'ok'}));
        console.log(JSON.stringify({
            ready:ready.filter(isReadyCandidate).map(r=>r.repository),
            confirmed:confirmed.filter(isSyncConfirmedRepository).map(r=>r.repository),
        }));
        """
    )
    assert out == {
        "ready": ["u/a", "u/b", "u/c"],
        "confirmed": ["u/a", "u/b", "u/c"],
    }


def test_repo_display_order_groups_ready_before_synced_before_unsyncable():
    out = run_node(
        """
        import {sortReposForDisplay} from './DASHBOARD/utils.js';
        const repos=[
            {repository:'u/synced-first',fork:true,status:'up-to-date',ahead_by:0,behind_by:0},
            {repository:'u/ready-first',fork:true,status:'behind',ahead_by:0,behind_by:2},
            {repository:'u/unsyncable',fork:true,status:'diverged',ahead_by:1,behind_by:1},
            {repository:'u/ready-second',fork:true,status:'behind',ahead_by:0,behind_by:1},
            {repository:'u/synced-second',fork:true,status:'up-to-date',ahead_by:0,behind_by:0},
            {repository:'u/pending',fork:true,status:'pending'},
        ];
        console.log(JSON.stringify(sortReposForDisplay(repos).map(r=>r.repository)));
        """
    )
    assert out == [
        "u/ready-first",
        "u/ready-second",
        "u/synced-first",
        "u/synced-second",
        "u/unsyncable",
        "u/pending",
    ]


def test_unverified_checks_sort_after_all_normal_groups():
    out = run_node(
        """
        import {sortReposForDisplay} from './DASHBOARD/utils.js';
        const repos=[
            {repository:'u/unverified-behind',fork:true,status:'behind',ahead_by:0,behind_by:1,preview_error:'Could not reach the server.',check_status:'error'},
            {repository:'u/synced',fork:true,status:'up-to-date',ahead_by:0,behind_by:0,check_status:'ok'},
            {repository:'u/ready',fork:true,status:'behind',ahead_by:0,behind_by:2,check_status:'ok'},
            {repository:'u/unverified-unknown',fork:true,status:'error',preview_error:'Could not reach the server.',check_status:'error'},
            {repository:'u/pending',fork:true,status:'pending'},
        ];
        console.log(JSON.stringify(sortReposForDisplay(repos).map(r=>r.repository)));
        """
    )
    assert out == [
        "u/ready",
        "u/synced",
        "u/pending",
        "u/unverified-behind",
        "u/unverified-unknown",
    ]


def test_unverified_checks_are_not_counted_as_ready_or_synced():
    out = run_node(
        """
        import {computeDashboardCounts} from './DASHBOARD/utils.js';
        const repos=[];
        for(let i=0;i<3;i++) repos.push({repository:`u/count-${i}`,fork:true,status:'behind',ahead_by:0,behind_by:1,preview_error:'Could not reach the server.',check_status:'error'});
        for(let i=0;i<5;i++) repos.push({repository:`u/unknown-${i}`,fork:true,status:'error',preview_error:'Could not reach the server.',check_status:'error'});
        console.log(JSON.stringify(computeDashboardCounts(repos)));
        """
    )
    assert out["total"] == 8
    assert out["to_be_synced"] == 0
    assert out["up_to_date"] == 0
    assert out["check_errors"] == 8
    assert out["complete"] is False


def test_ready_to_sync_is_visible_before_background_checks_finish():
    out = run_node(
        """
        import {isReadyCandidate,isSyncableRepository,isSyncConfirmedRepository} from './DASHBOARD/utils.js';
        const repo={repository:'u/fast',fork:true,status:'pending',check_status:'pending',ahead_by:0,behind_by:2};
        console.log(JSON.stringify({
            ready:isReadyCandidate(repo),
            syncable:isSyncableRepository(repo),
            confirmed:isSyncConfirmedRepository(repo),
        }));
        """
    )
    assert out == {"ready": True, "syncable": False, "confirmed": False}


def test_one_success_and_one_failure_keep_per_repository_results():
    out = run_node(
        """
        import {summarizeSyncResults} from './DASHBOARD/utils.js';
        const results=[
            {repository:'u/ok',status:'synced',message:'Synced 1 upstream commit.'},
            {repository:'u/fail',status:'error',message:'HTTP 403'},
        ];
        console.log(JSON.stringify({summary:summarizeSyncResults(results),results}));
        """
    )
    assert out["summary"] == {"success": 1, "skipped": 0, "failed": 1, "manual": 1}
    assert [item["repository"] for item in out["results"]] == ["u/ok", "u/fail"]


def test_timeout_and_retry_do_not_make_repository_ready():
    out = run_node(
        """
        import {isReadyCandidate} from './DASHBOARD/utils.js';
        const base={repository:'u/slow',fork:true,status:'pending',ahead_by:0,behind_by:1};
        console.log(JSON.stringify({
            timeout:isReadyCandidate({...base,check_status:'timeout'}),
            error:isReadyCandidate({...base,check_status:'error'}),
            retryable:isReadyCandidate(base),
        }));
        """
    )
    assert out == {"timeout": False, "error": False, "retryable": True}


def test_request_json_errors_have_network_http_timeout_categories():
    out = run_node(
        """
        import {requestJson} from './DASHBOARD/utils.js';
        const out = {};
        const originalFetch = globalThis.fetch;
        try {
            globalThis.fetch = async () => { const e = new Error('aborted'); e.name = 'AbortError'; throw e; };
            try { await requestJson('/x'); } catch (e) { out.timeout = {kind:e.kind, name:e.name, message:e.message}; }
            globalThis.fetch = async () => { throw new Error('offline'); };
            try { await requestJson('/x'); } catch (e) { out.network = {kind:e.kind, message:e.message}; }
            globalThis.fetch = async () => ({ok:false, status:403, json:async()=>({detail:'Forbidden'})});
            try { await requestJson('/x'); } catch (e) { out.http = {kind:e.kind, status:e.status, message:e.message}; }
            globalThis.fetch = async () => ({ok:true, status:200, json:async()=>{ throw new Error('bad json'); }});
            try { await requestJson('/x'); } catch (e) { out.httpInvalid = {kind:e.kind, status:e.status, message:e.message}; }
        } finally { globalThis.fetch = originalFetch; }
        console.log(JSON.stringify(out));
        """
    )
    assert out == {
        "timeout": {"kind": "timeout", "name": "AbortError", "message": "Check timeout"},
        "network": {"kind": "network", "message": "Could not reach the server."},
        "http": {"kind": "http", "status": 403, "message": "Forbidden"},
        "httpInvalid": {"kind": "http", "status": 200, "message": "The server returned an invalid response."},
    }


def test_request_error_messages_are_categorized_and_redacted():
    out = run_node(
        """
        import {requestErrorMessage, listErrorMessage} from './DASHBOARD/utils.js';
        console.log(JSON.stringify({
            timeout:requestErrorMessage({kind:'timeout',message:'Check timeout'}),
            network:requestErrorMessage({kind:'network',message:'Could not reach the server.'}),
            http:requestErrorMessage({kind:'http',status:403,message:'Forbidden'}),
            redacted:requestErrorMessage({kind:'http',status:500,message:'Failed for Bearer abc123 token=xyz789'}),
            fallback:requestErrorMessage({}, 'Could not load forks from GitHub.'),
            list:listErrorMessage({kind:'network',message:'Could not reach the server.'}),
        }));
        """
    )
    assert out == {
        "timeout": "Check timeout",
        "network": "Network error: Could not reach the server.",
        "http": "HTTP 403: Forbidden",
        "redacted": "HTTP 500: Failed for Bearer [redacted] token=[redacted]",
        "fallback": "Could not load forks from GitHub.",
        "list": "Network error: Could not reach the server.",
    }


def test_thirty_five_batched_results_keep_full_counter_set():
    out = run_node(
        """
        import {computeDashboardCounts, mergePreviewResult, mergePreviewError} from './DASHBOARD/utils.js';
        const names = Array.from({length:35}, (_, i) => `owner/repo-${i + 1}`);
        let repositories = names.map(repository => ({repository, fork:true, status:'pending', check_status:'pending', ahead_by:null, behind_by:null}));
        const results = names.map((repository, i) => ({repository, status:i === 0 ? 'behind' : 'up-to-date', ahead_by:0, behind_by:i === 0 ? 1 : 0}));
        const byName = new Map(results.map(result => [result.repository, result]));
        for (let i = 0; i < names.length; i += 10) {
            for (const name of names.slice(i, i + 10)) {
                const index = repositories.findIndex(r => r.repository === name);
                const result = byName.get(name) || null;
                if (result) {
                    repositories[index] = mergePreviewResult(repositories[index], result, name);
                    repositories[index].check_status = 'ok';
                } else {
                    repositories[index] = mergePreviewError(repositories[index], 'No matching result returned.', name);
                    repositories[index].check_status = 'error';
                }
            }
        }
        const counts = computeDashboardCounts(repositories);
        console.log(JSON.stringify({counts, checked:repositories.filter(r => r.check_status === 'ok').length}));
        """
    )
    assert out["counts"]["total"] == 35
    assert out["counts"]["up_to_date"] == 34
    assert out["counts"]["to_be_synced"] == 1
    assert out["counts"]["check_errors"] == 0
    assert out["checked"] == 35


def test_dry_run_does_not_create_operation_or_expose_operation_id(
    monkeypatch, tmp_path
):
    from api.sync_history import SyncHistoryStore

    client = TestClient(app)
    client.app.state.sync_history = SyncHistoryStore(tmp_path / "history.json")

    github = Mock()
    github.session = Mock()
    github.get_authenticated_user.return_value = {"login": "demo-user"}
    monkeypatch.setattr("api.routes.GitHubClient", lambda token: github)

    synchronizer = Mock()
    synchronizer.get_forks.return_value = [
        {"full_name": "demo/a", "fork": True},
    ]
    synchronizer.preview_fork.return_value = {
        "repository": "demo/a",
        "status": "behind",
        "ahead_by": 0,
        "behind_by": 1,
    }
    monkeypatch.setattr("api.routes.ForkSynchronizer", lambda client: synchronizer)

    response = client.post(
        "/api/sync",
        json={"dry_run": True, "mode": "list"},
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200
    assert "operation_id" not in response.json()

    history = client.get("/api/history", headers={"Authorization": "Bearer test-token"})
    assert history.status_code == 200
    assert history.json()["operations"] == []


def test_live_sync_returns_backend_operation_id_and_authoritative_history(
    monkeypatch, tmp_path
):
    from api.sync_history import SyncHistoryStore

    client = TestClient(app)
    client.app.state.sync_history = SyncHistoryStore(tmp_path / "history.json")

    github = Mock()
    github.session = Mock()
    github.get_authenticated_user.return_value = {"login": "demo-user"}
    monkeypatch.setattr("api.routes.GitHubClient", lambda token: github)

    forks = [
        {"full_name": "demo/a", "fork": True},
        {"full_name": "demo/b", "fork": True},
        {"full_name": "demo/current", "fork": True},
    ]
    synchronizer = Mock()
    synchronizer.get_forks.return_value = forks
    synchronizer.preview_fork.side_effect = [
        {"repository": "demo/a", "status": "behind", "ahead_by": 0, "behind_by": 1},
        {"repository": "demo/b", "status": "behind", "ahead_by": 0, "behind_by": 2},
        {"repository": "demo/current", "status": "up-to-date", "ahead_by": 0, "behind_by": 0},
    ]
    synchronizer.sync_all.return_value = [
        {"repository": "demo/a", "status": "synced", "message": "Synced 1 upstream commit.", "behind_by": 1},
        {"repository": "demo/b", "status": "error", "message": "HTTP 403"},
    ]
    monkeypatch.setattr("api.routes.ForkSynchronizer", lambda client: synchronizer)

    response = client.post(
        "/api/sync",
        json={
            "dry_run": False,
            "confirmation": "SYNC",
            "repositories": ["demo/a", "demo/b", "demo/current"],
        },
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200
    payload = response.json()
    operation_id = payload.get("operation_id")
    assert isinstance(operation_id, str) and len(operation_id) == 36
    assert [item["status"] for item in payload["results"]] == ["synced", "error", "up-to-date"]

    history = client.get("/api/history", headers={"Authorization": "Bearer test-token"})
    assert history.status_code == 200
    data = history.json()
    assert data["account"] == "demo-user"
    assert data["last_successful_sync"].get("demo/a")
    assert "demo/b" not in data["last_successful_sync"]
    assert len(data["operations"]) == 1
    operation = data["operations"][0]
    assert operation["operation_id"] == operation_id
    assert operation["targets"] == ["demo/a", "demo/b", "demo/current"]
    assert [item["repository"] for item in operation["results"]] == [
        "demo/a",
        "demo/b",
        "demo/current",
    ]
    assert operation["summary"] == {
        "success": 1,
        "skipped": 1,
        "failed": 1,
        "manual": 1,
    }


def test_completed_operation_moves_counters_from_ready_to_up_to_date():
    out = run_node(
        """
        import {mergeOperationResults,operationCountsAfter} from './DASHBOARD/utils.js';
        const before={total:4,up_to_date:1,to_be_synced:2,unsyncable:1,complete:true};
        const results=[
            {repository:'u/a',status:'synced',behind_by:1},
            {repository:'u/b',status:'error',message:'HTTP 403'},
        ];
        const summary={success:1,skipped:0,failed:1,manual:1};
        const repos=[
            {repository:'u/a',fork:true,status:'behind',ahead_by:0,behind_by:2,check_status:'ok'},
            {repository:'u/b',fork:true,status:'behind',ahead_by:0,behind_by:1,check_status:'ok'},
            {repository:'u/c',fork:true,status:'up-to-date',ahead_by:0,behind_by:0,check_status:'ok'},
            {repository:'u/d',fork:true,status:'ahead',ahead_by:1,behind_by:0,check_status:'ok'},
        ];
        const merged=mergeOperationResults(repos,results,'2026-11-19T23:00:00Z');
        console.log(JSON.stringify({
            synced:merged.repositories.find(r=>r.repository==='u/a'),
            counts:operationCountsAfter(before,summary,results,'2026-11-19T23:00:00Z'),
        }));
        """
    )
    assert out["synced"]["status"] == "synced"
    assert out["synced"]["behind_by"] == 0
    assert out["synced"]["last_successful_sync"] == "2026-11-19T23:00:00Z"
    assert out["counts"]["total"] == 4
    assert out["counts"]["up_to_date"] == 2
    assert out["counts"]["to_be_synced"] == 1
    assert out["counts"]["unsyncable"] == 1
    assert out["counts"]["from_operation"] is True


def test_page_assets_exist_and_carry_a_version():
    folders = {"/dashboard/static/": ROOT / "DASHBOARD", "/static/": ROOT / "web"}
    for page in (ROOT / "DASHBOARD" / "index.html", ROOT / "web" / "index.html"):
        assets = re.findall(r'(?:src|href)="(/(?:dashboard/)?static/)([^"?]+)(\?v=\w+)?"', page.read_text(encoding="utf-8"))
        assert assets
        for prefix, name, version in assets:
            assert (folders[prefix] / name).is_file(), name
            assert version, f"{name} has no version, so browsers may keep an old copy"
    assert re.search(r'from "\./utils\.js\?v=\w+";', APP_SOURCE)


def test_both_pages_have_the_bookmark_picture():
    for page in (ROOT / "DASHBOARD" / "index.html", ROOT / "web" / "index.html"):
        assert '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg?v=' in page.read_text(encoding="utf-8")


def test_sync_results_section_removed_but_history_preserved():
    html = (ROOT / "DASHBOARD" / "index.html").read_text(encoding="utf-8")
    for marker in (
        "SYNC RESULTS",
        "SUCCESSFULLY SYNCHRONIZED",
        "SKIPPED",
        "FAILED",
        "MANUAL ATTENTION",
        'id="sync-summary"',
        'id="sync-success"',
        'id="sync-skipped"',
        'id="sync-failed"',
        'id="sync-manual"',
    ):
        assert marker not in html
    assert "Sync history and last result" in html
    assert 'id="sync-history"' in html


def test_history_timestamp_uses_local_time_in_dd_mm_yyyy_hh_mm_format():
    out = run_node(
        """
        import {formatHistoryTimestamp} from './DASHBOARD/utils.js';
        const local = new Date(2026, 10, 21, 16, 42, 0, 0);
        console.log(JSON.stringify(formatHistoryTimestamp(local.toISOString())));
        """
    )
    assert out == "21.11.2026, 16:42"


def test_missing_history_timestamp_shows_placeholder():
    out = run_node(
        """
        import {formatHistoryTimestamp} from './DASHBOARD/utils.js';
        const values = [null, undefined, "", "   ", "not-a-date", 123, {}];
        console.log(JSON.stringify(values.map(formatHistoryTimestamp)));
        """
    )
    assert out == ["Time unavailable"] * 7


def test_null_compare_values_are_selectable_but_not_confirmed():
    out = run_node(
        """
        import {isSelectableCandidate,isReadyCandidate,isSyncConfirmedRepository,computeDashboardCounts} from './DASHBOARD/utils.js';
        const names=['u/a','u/b','u/c'];
        const repos=names.map(repository=>({repository,fork:true,status:'pending',check_status:'pending',ahead_by:null,behind_by:null}));
        console.log(JSON.stringify({
            selectable:repos.filter(isSelectableCandidate).map(r=>r.repository),
            ready:repos.filter(isReadyCandidate).map(r=>r.repository),
            confirmed:repos.filter(isSyncConfirmedRepository).map(r=>r.repository),
            counts:computeDashboardCounts(repos),
        }));
        """
    )
    assert out["selectable"] == ["u/a", "u/b", "u/c"]
    assert out["ready"] == []
    assert out["confirmed"] == []
    assert out["counts"]["total"] == 3
    assert out["counts"]["pending"] == 3


def test_list_403_is_shown_instead_of_zero_counters():
    out = run_node(
        """
        import {listErrorMessage} from './DASHBOARD/utils.js';
        console.log(JSON.stringify({
            message:listErrorMessage({status:403,message:'Could not load forks from GitHub (HTTP 403).'}),
            fallback:listErrorMessage({status:403}),
        }));
        """
    )
    assert out["message"] == "Could not load forks from GitHub (HTTP 403)."
    assert out["fallback"] == "Could not load forks from GitHub."


def test_background_timeout_and_stale_response_do_not_block_selection():
    out = run_node(
        """
        import {isSelectableCandidate,mergePreviewError} from './DASHBOARD/utils.js';
        const base={repository:'u/a',fork:true,status:'pending',ahead_by:null,behind_by:null};
        const timeout={...base,check_status:'timeout'};
        const stale=mergePreviewError(base,'Unexpected check response for this repository.','u/other');
        console.log(JSON.stringify({
            timeoutSelectable:isSelectableCandidate(timeout),
            retryableSelectable:isSelectableCandidate(base),
            staleError:stale.preview_error||'',
        }));
        """
    )
    assert out["timeoutSelectable"] is False
    assert out["retryableSelectable"] is True
    assert "Unexpected check response" in out["staleError"]


def test_preflight_failure_excludes_only_that_repository():
    out = run_node(
        """
        import {isSyncConfirmedRepository} from './DASHBOARD/utils.js';
        const repos={
            'u/a':{repository:'u/a',fork:true,status:'behind',ahead_by:0,behind_by:1,check_status:'ok'},
            'u/b':{repository:'u/b',fork:true,status:'error',ahead_by:0,behind_by:2,check_status:'error',preview_error:'HTTP 403'},
            'u/c':{repository:'u/c',fork:true,status:'behind',ahead_by:0,behind_by:3,check_status:'ok'},
        };
        console.log(JSON.stringify({
            accepted:Object.keys(repos).filter(name=>isSyncConfirmedRepository(repos[name])),
        }));
        """
    )
    assert out["accepted"] == ["u/a", "u/c"]


def test_theme_guard_strips_only_external_theme_blocks():
    out = run_node(
        """
        import {stripExternalThemeStyle} from './DASHBOARD/theme_guard.js';
        console.log(JSON.stringify({
            mixed: stripExternalThemeStyle('color:red;/*startDM*/background:#222 !important;color:#eee !important;/*endDM*/padding:4px'),
            plain: stripExternalThemeStyle('color:red'),
            undefinedBlock: stripExternalThemeStyle('/*startDM*/undefined/*endDM*/'),
            multiple: stripExternalThemeStyle('/*startDM*/a:1/*endDM*/b:2;/*startDM*/c:3/*endDM*/'),
            nullValue: stripExternalThemeStyle(null),
        }));
        """
    )
    assert out == {
        "mixed": "color:red;padding:4px",
        "plain": "color:red",
        "undefinedBlock": "",
        "multiple": "b:2;",
        "nullValue": "",
    }


def test_theme_guard_cleans_only_foreign_styles_and_steps_aside_for_high_contrast():
    out = run_node(
        """
        const guarded = (style) => ({
            style, getAttribute() { return this.style; },
            setAttribute(name, value) { this.style = value; }, removeAttribute() { this.style = null; },
        });
        const open = async (forcedColors, load) => {
            const root = {...guarded('color:red'), dataset: {}}, body = guarded('/*startDM*/background:#222/*endDM*/');
            const button = guarded('/*startDM*/color:#eee/*endDM*/padding:4px'), log = [], frames = [], events = {};
            let changed = null;
            globalThis.document = {documentElement: root, body, addEventListener() {},
                querySelectorAll: () => [button].filter((e) => (e.style || '').includes('startDM'))};
            globalThis.window = {matchMedia: () => ({matches: forcedColors}), addEventListener: (type, handler) => { events[type] = handler; }};
            globalThis.requestAnimationFrame = (run) => frames.push(run);
            globalThis.MutationObserver = class {
                constructor(handler) { changed = handler; }
                observe(target, options) { log.push(['observe', target === root, options.attributeFilter, options.childList]); }
                disconnect() { log.push(['disconnect']); }
            };
            await import(`./DASHBOARD/theme_guard.js?load=${load}`);
            return {root, body, button, log, frames, events, change: () => changed()};
        };
        const page = await open(false, 1);
        const styles = () => [page.root.style, page.body.style, page.button.style];
        const first = {styles: styles(), guard: page.root.dataset.themeGuard};
        page.log.length = 0;
        page.button.style = '/*startDM*/color:#111/*endDM*/padding:4px';
        page.change(); page.change(); page.change();
        const waiting = page.frames.length;
        page.frames.pop()();
        const second = {styles: styles(), log: page.log};
        page.events.pageshow();
        const contrast = await open(true, 2);
        console.log(JSON.stringify({first, waiting, second, again: page.frames.length,
            contrast: [contrast.root.dataset.themeGuard, contrast.button.style, contrast.log]}));
        """
    )
    clean = ["color:red", None, "padding:4px"]
    assert out["first"] == {"styles": clean, "guard": "on"}
    assert out["waiting"] == 1  # Many changes at once are cleaned in one frame.
    # The guard does not watch its own changes, or it would never stop.
    assert out["second"] == {"styles": clean, "log": [["disconnect"], ["observe", True, ["style"], True]]}
    assert out["again"] == 1
    assert out["contrast"] == ["off", "/*startDM*/color:#eee/*endDM*/padding:4px", []]


def test_theme_guard_styles_are_layered_and_loaded_before_the_dashboard():
    guard_css = theme_guard_css_source()
    assert ':root[data-theme-guard="on"]' in guard_css
    assert "!important" in guard_css
    assert "display:" not in guard_css
    assert INDEX_SOURCE.index("theme_guard.js") < INDEX_SOURCE.index("app.js?v=")


def test_welcome_uses_theme_guard_with_dashboard_green_signin():
    welcome_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    welcome_css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
    welcome_app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "/static/style.css?v=20261228a" in welcome_html
    assert "/static/app.js?v=20261228a" in welcome_html
    assert "/static/assets/hero-welcome.jpg?v=20261122r" in welcome_html
    assert (ROOT / "web" / "assets" / "hero-welcome.jpg").is_file()
    assert 'width="1321" height="880"' in welcome_html
    assert "/dashboard/static/theme_guard.js?v=20261121a" in welcome_html
    assert 'href="/?switch=1&v=20261121j"' in INDEX_SOURCE
    assert welcome_html.index("theme_guard.js") < welcome_html.index("app.js?v=")
    assert "@layer dreamerol-guard" in welcome_css
    assert ':root[data-theme-guard="on"] .auth-block button' in welcome_css
    assert 'class="github-button"' in welcome_html
    assert 'class="github-icon"' in welcome_html
    assert "--welcome-action-width: min(400px, calc(100vw - 96px))" in welcome_css
    assert ".welcome-shell {\n    width: 100%;\n    max-width: 880px;" in welcome_css
    assert ".sync-panel {\n    width: 100%;\n    max-width: none;" in welcome_css
    assert "width: 100%;\n    max-width: none;\n    height: auto;\n    object-fit: contain;" in welcome_css
    assert "align-items: center" in welcome_css
    assert "mix-blend-mode: screen" in welcome_css
    assert "mask-image: radial-gradient(ellipse 78% 85% at 50% 50%, #000 60%, rgba(0, 0, 0, 0.85) 78%, transparent 100%)" in welcome_css
    assert 'class="brand-mark"' not in welcome_html
    assert ".heading-line:last-child" in welcome_css
    assert "font-size: 0.75em" in welcome_css
    assert "font-size: clamp(42px, 7.5vw, 60px)" in welcome_css
    assert "min-height: 92px" in welcome_css
    assert "font-size: 34px" in welcome_css
    assert ".button-label {\n    white-space: nowrap;\n}" in welcome_css
    assert "width: 34px;\n    height: 34px;" in welcome_css
    assert "margin: 15px 0 45px" in welcome_css
    assert "font-size: clamp(24px, 3.9vw, 27.5px)" in welcome_css
    assert "font-weight: 600" in welcome_css
    assert "padding-bottom: clamp(40px, 6vw, 56px)" in welcome_css
    assert "font-size: 21px" in welcome_css
    assert "color: #d0dcf2" in welcome_css
    assert welcome_html.count('class="heading-line"') == 2
    assert "background-color: #060913 !important" in welcome_css
    assert "radial-gradient(circle at 10% 5%, rgba(88, 28, 135, 0.32), transparent 34%)" in welcome_css
    assert "linear-gradient(180deg, #0b1020, #060913) !important" in welcome_css
    assert "background: linear-gradient(180deg, rgba(14, 20, 34, 0.96), rgba(8, 13, 27, 0.94)) !important" in welcome_css
    assert "--sign-in-green: #3DB31A" in welcome_css
    assert "background: var(--sign-in-green) !important" in welcome_css
    assert '<span class="heading-line">WELCOME TO</span>' in welcome_html
    assert '<span class="heading-line">DREAMEROL SYNC</span>' in welcome_html
    assert "Click. Any fork. Always up-to-date" in welcome_html
    assert "Click. Any fork. Always up-to-date." not in welcome_html
    assert "preview and synchronize" not in welcome_html
    assert "<footer>" not in welcome_html
    assert "choose a different account" not in welcome_app
    assert "switchIntent" not in welcome_app
    assert 'setAuthStatus("Not signed in", "muted");' in welcome_app


def test_theme_guard_never_touches_sync_or_extension_stylesheet():
    for word in ("/api/sync", "fetch(", "dark-mode", "stylesheet", "disabled", "removeChild", "hidden"):
        assert word not in THEME_GUARD_SOURCE


def test_disabled_sync_buttons_have_no_hover_or_moving_shine():
    assert ".hero-sync-button:hover:not(:disabled)" in CSS_SOURCE
    assert ".hero-sync-button--all:hover:not(:disabled)" in CSS_SOURCE
    sheen_start = CSS_SOURCE.index(".hero-sync-button:disabled::after")
    sheen_end = CSS_SOURCE.index("\n}", sheen_start)
    assert "animation: none;" in CSS_SOURCE[sheen_start:sheen_end]

    guard_start = CSS_SOURCE.index(':root[data-theme-guard="on"] .hero-sync-button--all:disabled')
    guard_end = CSS_SOURCE.index("\n    }", guard_start)
    guard = CSS_SOURCE[guard_start:guard_end]
    assert "box-shadow:" in guard
    assert "!important" in guard
    assert "background:" not in guard
    assert "border-color:" not in guard
    assert "color:" not in guard


def test_no_client_side_redirect_to_broker_healthz():
    client_files = [
        ROOT / "DASHBOARD" / "app.js",
        ROOT / "DASHBOARD" / "index.html",
        ROOT / "web" / "app.js",
        ROOT / "web" / "index.html",
    ]
    for path in client_files:
        assert "healthz" not in path.read_text(encoding="utf-8").lower()


def test_sync_confirmation_modal_allows_single_live_submission():
    out = run_node(
        """
        import {createSyncConfirmation} from './DASHBOARD/utils.js';

        async function runCancelled() {
            const confirmation = createSyncConfirmation();
            const { decision } = confirmation.open();
            let sends = 0;
            const flow = (async () => {
                if (!(await decision)) return { sent: false };
                return confirmation.submit(async () => { sends += 1; return { ok: true }; });
            })();
            confirmation.cancel();
            const outcome = await flow;
            return { sends, sent: outcome.sent, phase: confirmation.phase };
        }

        async function runConfirmed() {
            const confirmation = createSyncConfirmation();
            const { decision } = confirmation.open();
            let sends = 0;
            const send = async () => { sends += 1; return { ok: true }; };
            const flow = (async () => {
                if (!(await decision)) return { sent: false };
                return confirmation.submit(send);
            })();
            const first = confirmation.confirm();
            const second = confirmation.confirm();
            const outcome = await flow;
            const repeat = await confirmation.submit(send);
            return {
                sends,
                first,
                second,
                submitted: outcome.submitted,
                repeatSubmitted: repeat.submitted,
                phase: confirmation.phase,
            };
        }

        const cancelled = await runCancelled();
        const confirmed = await runConfirmed();
        console.log(JSON.stringify({ cancelled, confirmed }));
        """
    )
    assert out["cancelled"] == {"sends": 0, "sent": False, "phase": "cancelled"}
    assert out["confirmed"] == {
        "sends": 1,
        "first": True,
        "second": False,
        "submitted": True,
        "repeatSubmitted": False,
        "phase": "confirmed",
    }


def test_sync_confirmation_is_an_accessible_dialog():
    assert 'role="dialog"' in INDEX_SOURCE
    assert 'aria-modal="true"' in INDEX_SOURCE
    assert 'aria-labelledby="sync-confirm-title"' in INDEX_SOURCE
    assert 'aria-describedby="sync-confirm-message"' in INDEX_SOURCE
    assert 'aria-hidden="true"' in INDEX_SOURCE

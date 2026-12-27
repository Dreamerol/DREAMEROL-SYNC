"""Behavior of the real dashboard script, run in Node against a fake API."""

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run_dashboard(script):
    process = subprocess.run(
        ["node", "--input-type=module", "-e",
         "import {openDashboard, fakeApi, clock, gate, later, newTab} from './tests/dashboard_harness.mjs';\n" + script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout.strip().splitlines()[-1])


def test_reload_checks_github_again_when_the_saved_results_are_old():
    out = run_dashboard("""
        const forks = {'me/a': 0};
        const first = await openDashboard(fakeApi(forks));
        const before = first.status('me/a');
        first.leave();
        forks['me/a'] = 5;
        later(11);
        const second = await openDashboard(fakeApi(forks));
        console.log(JSON.stringify({before, after: second.status('me/a'), text: second.text('me/a')}));
    """)
    assert out["before"] == "UP TO DATE"
    assert out["after"] == "READY TO SYNC"
    assert "5 behind" in out["text"]


def test_old_results_of_a_sync_are_checked_again_after_a_reload():
    out = run_dashboard("""
        const forks = {'me/a': 1};
        const first = await openDashboard(fakeApi(forks));
        await first.syncAll();
        const synced = first.status('me/a');
        first.leave();
        forks['me/a'] = 2;
        later(11);
        const second = await openDashboard(fakeApi(forks));
        console.log(JSON.stringify({synced, after: second.status('me/a')}));
    """)
    assert out == {"synced": "UP TO DATE", "after": "READY TO SYNC"}


def test_refresh_button_rechecks_all_forks_even_after_a_sync():
    out = run_dashboard("""
        const forks = {'me/a': 1, 'me/b': 0};
        const page = await openDashboard(fakeApi(forks));
        await page.syncAll();
        forks['me/a'] = 3;
        forks['me/b'] = 4;
        const enabled = !page.byId('refresh-button').disabled;
        await page.click('refresh-button');
        console.log(JSON.stringify({enabled, a: page.status('me/a'), b: page.status('me/b')}));
    """)
    assert out == {"enabled": True, "a": "READY TO SYNC", "b": "READY TO SYNC"}


def test_retry_check_works_after_a_failed_sync():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 2}, {merge: () => 'HTTP 422: workflow scope missing'});
        let synced = false;
        let down = true;
        const page = await openDashboard((url, body) => {
            if (synced && down && body && body.dry_run) return {status: 502, data: {detail: 'Could not reach GitHub.'}};
            if (body && body.dry_run === false) synced = true;
            return api(url, body);
        });
        await page.syncAll();
        down = false;
        const failed = {status: page.status('me/a'), text: page.text('me/a'), retry: page.hasRetry('me/a')};
        await page.retry('me/a');
        console.log(JSON.stringify({
            failed,
            after: page.status('me/a'),
            canSync: !page.byId('sync-all-button').disabled,
        }));
    """)
    assert out["failed"]["status"] == "UNVERIFIED!!!"
    assert "workflow scope missing" in out["failed"]["text"]
    assert out["failed"]["retry"] is True
    assert out["after"] == "READY TO SYNC"
    assert out["canSync"] is True


def test_fork_whose_sync_failed_stays_in_the_counters_also_after_a_reload():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 2, 'me/b': 0}, {merge: () => 'HTTP 422: workflow scope missing'});
        let release = null;
        const slowList = (url, body) => (release && body && body.mode === 'list'
            ? new Promise((resolve) => { release = () => resolve(api(url, body)); })
            : api(url, body));
        const counters = (page) => ['stat-total', 'stat-up-to-date', 'stat-to-be-synced', 'stat-unsyncable'].map((id) => page.byId(id).textContent);
        const first = await openDashboard(slowList);
        await first.syncAll();
        const failed = {counters: counters(first), status: first.status('me/a'), text: first.text('me/a'),
            message: first.byId('status-message').textContent, canSync: !first.byId('sync-all-button').disabled};
        first.leave();
        release = () => {};
        later(11);
        const page = await openDashboard(slowList);
        const loading = {counters: counters(page), message: page.byId('status-message').textContent};
        release();
        await page.settle();
        console.log(JSON.stringify({failed, loading, done: counters(page)}));
    """)
    assert out["failed"]["counters"] == ["2", "1", "1", "0"]
    assert out["failed"]["status"] == "READY TO SYNC"
    assert "Last sync failed: HTTP 422: workflow scope missing" in out["failed"]["text"]
    assert out["failed"]["message"] == "SYNC ALL: 0 synchronized, 0 skipped, 1 failed, 1 need attention."
    assert out["failed"]["canSync"] is True
    assert out["loading"]["message"].startswith("Loading fork list")
    assert out["loading"]["counters"] == ["2", "1", "1", "0"]
    assert out["done"] == ["2", "1", "1", "0"]


def test_failed_check_shows_its_reason_and_can_be_retried():
    out = run_dashboard("""
        const forks = {'me/a': 'HTTP 403: blocked by policy'};
        const page = await openDashboard(fakeApi(forks));
        const failed = {text: page.text('me/a'), retry: page.hasRetry('me/a')};
        forks['me/a'] = 0;
        await page.retry('me/a');
        console.log(JSON.stringify({failed, after: page.status('me/a')}));
    """)
    assert "blocked by policy" in out["failed"]["text"]
    assert out["failed"]["retry"] is True
    assert out["after"] == "UP TO DATE"


def test_only_the_check_after_a_list_may_reuse_the_listed_details():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi({'me/a': 1}));
        const start = page.calls.length;
        await page.syncAll();
        const modes = (calls) => calls.filter((c) => c.url === '/api/sync' && c.body.dry_run).map((c) => c.body.mode ?? null);
        console.log(JSON.stringify({opened: modes(page.calls.slice(0, start)), beforeSync: modes(page.calls.slice(start))}));
    """)
    assert out == {"opened": ["list", "check"], "beforeSync": [None]}


def test_safety_check_before_sync_runs_in_small_batches():
    out = run_dashboard("""
        const forks = Object.fromEntries(Array.from({length: 25}, (_, i) => [`me/r${i}`, 1]));
        const page = await openDashboard(fakeApi(forks));
        const start = page.calls.length;
        await page.syncAll();
        const sync = page.calls.slice(start).filter((c) => c.url === '/api/sync').map((c) => c.body);
        console.log(JSON.stringify({
            checks: sync.filter((b) => b.dry_run).map((b) => b.repositories.length),
            synced: sync.filter((b) => !b.dry_run).map((b) => b.repositories.length),
        }));
    """)
    assert out == {"checks": [10, 10, 5], "synced": [25]}


def test_one_failed_safety_batch_does_not_stop_the_other_batches():
    out = run_dashboard("""
        const forks = Object.fromEntries(Array.from({length: 15}, (_, i) => [`me/r${i}`, 1]));
        const api = fakeApi(forks);
        let failing = false;
        const page = await openDashboard((url, body) => (
            failing && body && body.dry_run && body.repositories.includes('me/r0')
                ? {status: 502, data: {detail: 'Could not reach GitHub.'}}
                : api(url, body)));
        failing = true;
        await page.syncAll();
        const live = page.calls.filter((c) => c.body && c.body.dry_run === false).map((c) => c.body.repositories);
        console.log(JSON.stringify({live, first: page.status('me/r0')}));
    """)
    assert out["live"] == [[f"me/r{i}" for i in range(10, 15)]]
    assert out["first"] == "UNVERIFIED!!!"


def test_sync_result_is_kept_when_history_could_not_be_saved():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi({'me/a': 1}, {historySaved: false}));
        await page.syncAll();
        console.log(JSON.stringify({
            status: page.status('me/a'),
            message: page.byId('status-message').textContent,
        }));
    """)
    assert out["status"] == "UP TO DATE"
    assert "1 synchronized" in out["message"]
    assert "history file could not be saved" in out["message"]


def test_status_after_sync_does_not_claim_that_checks_are_running():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi({'me/a': 1}));
        await page.syncAll();
        console.log(JSON.stringify(page.byId('status-message').textContent));
    """)
    assert out == "SYNC ALL: 1 synchronized, 0 skipped, 0 failed, 0 need attention."


def test_upstream_is_linked_and_survives_checks_and_sync():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 1, 'me/b': 0});
        const page = await openDashboard((url, body) => {
            const response = api(url, body);
            if (body && body.mode === 'list') response.data.results[0].upstream_full_name = 'octo/original';
            return response;
        });
        const cell = (name) => {
            const link = page.find(name, (n) => n.tag === 'a');
            return link ? [link.textContent, link.href, link.rel] : page.find(name, (n) => n.className.includes('repo-upstream')).textContent;
        };
        const checked = cell('me/a');
        await page.syncAll();
        console.log(JSON.stringify({checked, synced: cell('me/a'), unknown: cell('me/b')}));
    """)
    link = ["octo/original", "https://github.com/octo/original", "noopener noreferrer"]
    assert out == {"checked": link, "synced": link, "unknown": "—"}


def test_sync_chosen_shows_how_many_forks_are_selected():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi({'me/a': 1, 'me/b': 2}));
        const button = page.byId('sync-button');
        const state = () => [button.querySelector('.sync-title').textContent, button.disabled];
        const toggle = (name, checked) => {
            const box = page.find(name, (n) => n.type === 'checkbox');
            box.checked = checked;
            for (const handler of box.listeners.change) handler({});
        };
        const steps = [state()];
        toggle('me/a', true); steps.push(state());
        toggle('me/b', true); steps.push(state());
        toggle('me/a', false); toggle('me/b', false); steps.push(state());
        console.log(JSON.stringify(steps));
    """)
    assert out == [
        ["SYNC CHOSEN", True],
        ["SYNC CHOSEN (1)", False],
        ["SYNC CHOSEN (2)", False],
        ["SYNC CHOSEN", True],
    ]


def test_upstream_link_uses_the_same_tab_except_during_a_sync():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 1});
        const page = await openDashboard((url, body) => {
            const response = api(url, body);
            if (body && body.mode === 'list') response.data.results[0].upstream_full_name = 'octo/original';
            return response;
        });
        const target = () => {
            const link = page.find('me/a', (n) => n.tag === 'a');
            link.click();
            return link.target;
        };
        const idle = target();
        await page.click('sync-all-button');
        const syncing = target();
        await page.click('sync-confirm-confirm');
        console.log(JSON.stringify({idle, syncing, after: target()}));
    """)
    assert out == {"idle": "", "syncing": "_blank", "after": ""}


# A server that is still working on a sync: `running` is what /api/history reports.
RUNNING_SYNC = """
    const forks = {'me/a': 1, 'me/b': 1, 'me/c': 0};
    const api = fakeApi(forks);
    const server = {running: null, operations: [], down: false};
    const withSync = (url, body) => {
        if (url !== '/api/history') return api(url, body);
        if (server.down) throw new TypeError('Failed to fetch');
        return {data: {account: 'me', last_successful_sync: {}, operations: server.operations, active_sync: server.running}};
    };
    const start = (processed) => { server.running = {operation_id: 'op-9', total: 2, processed}; };
    const finish = () => {
        forks['me/a'] = 0; forks['me/b'] = 0;
        const results = ['me/a', 'me/b'].map((repository) => ({repository, status: 'synced', message: 'Synced.'}));
        server.operations = [{operation_id: 'op-9', created_at: new Date(Date.now()).toISOString(), targets: ['me/a', 'me/b'], results,
            summary: {success: 2, skipped: 0, failed: 0, manual: 0}}];
        server.running = null;
    };
    const buttons = ['sync-button', 'sync-all-button', 'refresh-button', 'signout-button'];
    const locked = (page) => buttons.every((id) => page.byId(id).disabled);
    const message = (page) => page.byId('status-message').textContent;
    const count = (page) => page.byId('sync-progress-count').textContent;
"""


def test_reload_during_a_sync_keeps_showing_it_until_the_result_arrives():
    out = run_dashboard(RUNNING_SYNC + """
        const first = await openDashboard(withSync);
        first.leave();
        start(0);
        const page = await openDashboard(withSync);
        await page.until(() => count(page) === '0 / 2');
        const early = {locked: locked(page), panel: !page.byId('sync-progress').hidden, message: message(page), rows: page.status('me/a')};
        start(1);
        await page.until(() => count(page) === '1 / 2');
        const middle = {locked: locked(page), checks: page.calls.filter((c) => c.url === '/api/sync').length};
        finish();
        await page.until(() => message(page).startsWith('Saved results'));
        await page.settle();
        console.log(JSON.stringify({early, middle, after: {
            panel: !page.byId('sync-progress').hidden, message: message(page), a: page.status('me/a'),
            history: page.byId('sync-history').textContent, signout: page.byId('signout-button').disabled,
            counters: page.counters(), requests: page.sent().length,
        }}));
    """)
    assert out["early"]["locked"] is True
    assert out["early"]["panel"] is True
    assert out["early"]["message"].startswith("SYNC IN PROGRESS... 0 of 2")
    assert out["early"]["rows"] == "READY TO SYNC"
    assert out["middle"] == {"locked": True, "checks": 0}
    after = out["after"]
    assert after["panel"] is False
    assert after["message"].endswith(": 3 forks. Last sync result: 2 synchronized, 0 failed. Press REFRESH to check GitHub again.")
    assert after["counters"] == ["3", "3", "0", "0"]
    assert after["a"] == "UP TO DATE"
    assert "me/a: synced" in after["history"]
    assert after["signout"] is False
    assert after["requests"] == 0  # The result is kept: no fork is checked or synchronized again.


@pytest.mark.parametrize("ends", ["while the page reloads", "after a long time"])
def test_reload_during_the_own_sync_keeps_its_result_without_counting_again(ends):
    out = run_dashboard(RUNNING_SYNC + "const quick = " + json.dumps(ends == "while the page reloads") + ";" + """
        const first = await openDashboard((url, body) => (body && body.dry_run === false ? new Promise(() => {}) : withSync(url, body)));
        await first.syncAll();
        const syncing = message(first);
        start(0);
        first.leave();
        if (quick) finish();
        const page = await openDashboard(withSync);
        if (!quick) {
            await page.until(() => count(page) === '0 / 2');
            later(25);
            finish();
        }
        await page.until(() => message(page).startsWith('Saved results'));
        const look = (p) => ({counters: p.counters(), a: p.status('me/a'), requests: p.sent().length, checking: !p.byId('preview-progress').hidden,
            refresh: !p.byId('refresh-button').disabled, result: message(p).includes('2 synchronized, 0 failed')});
        const kept = look(page);
        page.leave();
        const again = look(await openDashboard(withSync));
        console.log(JSON.stringify({syncing, kept, again}));
        process.exit(0);  // The first page still waits for its sync.
    """)
    kept = {"counters": ["3", "3", "0", "0"], "a": "UP TO DATE", "requests": 0, "checking": False, "refresh": True, "result": True}
    assert out["syncing"].startswith("SYNC IN PROGRESS")
    assert out["kept"] == kept
    assert out["again"] == kept


def test_reload_during_a_sync_checks_only_the_fork_that_failed():
    out = run_dashboard(RUNNING_SYNC + """
        const first = await openDashboard(withSync);
        start(0);
        first.leave();
        const page = await openDashboard(withSync);
        await page.until(() => count(page) === '0 / 2');
        finish();
        forks['me/b'] = 1;
        server.operations[0].results[1] = {repository: 'me/b', status: 'error', message: 'HTTP 403: blocked'};
        server.operations[0].summary = {success: 1, skipped: 0, failed: 1, manual: 1};
        await page.until(() => message(page).startsWith('Saved results'));
        console.log(JSON.stringify({sent: page.sent(), counters: page.counters(), b: page.status('me/b'), text: page.text('me/b'),
            canSync: !page.byId('sync-all-button').disabled}));
    """)
    assert out["sent"] == [{"dry_run": True, "repositories": ["me/b"]}]
    assert out["counters"] == ["3", "2", "1", "0"]
    assert out["b"] == "READY TO SYNC"
    assert "Last sync failed: HTTP 403: blocked" in out["text"]
    assert out["canSync"] is True


def test_sync_whose_result_is_unknown_after_a_reload_is_checked_again():
    out = run_dashboard(RUNNING_SYNC + """
        const first = await openDashboard((url, body) => (body && body.dry_run === false ? new Promise(() => {}) : withSync(url, body)));
        await first.syncAll();
        first.leave();
        forks['me/a'] = 0;
        const page = await openDashboard(withSync);
        await page.until(() => message(page).startsWith('Check complete'));
        console.log(JSON.stringify({a: page.status('me/a'), b: page.status('me/b')}));
        process.exit(0);
    """)
    assert out == {"a": "UP TO DATE", "b": "READY TO SYNC"}


def test_reload_keeps_the_results_of_a_finished_check_until_refresh_is_pressed():
    out = run_dashboard("""
        const forks = {'me/a': 1, 'me/b': 0};
        const api = fakeApi(forks);
        const old = {operation_id: 'op-old', created_at: '2026-12-01T10:00:00Z', targets: ['me/a'],
            results: [{repository: 'me/a', status: 'synced', message: 'Synced.'}], summary: {success: 1, skipped: 0, failed: 0, manual: 0}};
        let operations = [];
        const answer = (url, body) => (url === '/api/history' ? {data: {account: 'me', last_successful_sync: {}, operations}} : api(url, body));
        const first = await openDashboard(answer);
        first.leave();
        forks['me/b'] = 3;
        operations = [old];
        const page = await openDashboard(answer);
        const kept = {message: page.message(), counters: page.counters(), a: page.status('me/a'), requests: page.sent().length, canSync: !page.byId('sync-all-button').disabled};
        await page.click('refresh-button');
        console.log(JSON.stringify({kept, refreshed: page.counters(), message: page.message()}));
    """)
    kept = out["kept"]
    assert kept.pop("message").startswith("Saved results from ")
    # A sync from before the check does not change the newer rows.
    assert kept == {"counters": ["2", "1", "1", "0"], "a": "READY TO SYNC", "requests": 0, "canSync": True}
    assert out["refreshed"] == ["2", "0", "2", "0"]
    assert out["message"].startswith("Check complete: 2 forks checked.")


def test_reload_while_refresh_is_loading_still_checks_every_fork():
    out = run_dashboard("""
        const forks = {'me/a': 1, 'me/b': 0};
        const api = fakeApi(forks);
        let stuck = false;
        const first = await openDashboard((url, body) => (stuck && body ? new Promise(() => {}) : api(url, body)));
        stuck = true;
        await first.click('refresh-button');
        const loading = first.message();
        first.leave();
        forks['me/b'] = 2;
        const page = await openDashboard(api);
        console.log(JSON.stringify({loading, counters: page.counters()}));
        process.exit(0);  // The first page still waits for its fork list.
    """)
    assert out["loading"].startswith("Loading fork list")
    assert out["counters"] == ["2", "0", "2", "0"]


# 25 forks are checked in groups of 10, 10 and 5; the page is reloaded after the first group.
INTERRUPTED_CHECK = """
    const forks = Object.fromEntries(Array.from({length: 25}, (_, i) => [`me/r${i}`, i % 2]));
    const api = fakeApi(forks);
    const old = {operation_id: 'op-old', created_at: '2026-12-01T10:00:00Z', targets: ['me/r0'],
        results: [{repository: 'me/r0', status: 'synced', message: 'Synced.'}], summary: {success: 1, skipped: 0, failed: 0, manual: 0}};
    let operations = [];
    const answer = (url, body) => (url === '/api/history' ? {data: {account: 'me', last_successful_sync: {}, operations}} : api(url, body));
    const stopAfter = (groups) => (url, body) => (
        body && body.repositories && (groups -= 1) < 0 ? new Promise(() => {}) : answer(url, body));
    const progress = (page) => page.byId('preview-progress-count').textContent;
    const asked = (page) => page.sent().map((body) => (body.mode === 'list' ? 'list' : body.repositories.length));
    const first = await openDashboard(stopAfter(1));
"""


def test_reload_during_a_check_continues_from_where_it_was():
    out = run_dashboard(INTERRUPTED_CHECK + """
        const before = progress(first);
        first.leave();
        const second = await openDashboard(stopAfter(1));
        const middle = {progress: progress(second), asked: asked(second), done: second.status('me/r1')};
        second.leave();
        const third = await openDashboard(answer);
        const end = {asked: asked(third), counters: third.counters(), message: third.message(), canSync: !third.byId('sync-all-button').disabled};
        third.leave();
        const again = await openDashboard(answer);
        console.log(JSON.stringify({before, middle, end, again: {asked: asked(again), counters: again.counters()}}));
        process.exit(0);  // The first pages still wait for their checks.
    """)
    assert out["before"] == "10 / 25 checked, 15 pending"
    # The second page asked for the next two groups and got an answer for one of them.
    assert out["middle"] == {"progress": "20 / 25 checked, 5 pending", "asked": [10, 5], "done": "READY TO SYNC"}
    assert out["end"]["message"].startswith("Check complete: 25 forks checked.")
    assert {**out["end"], "message": ""} == {"asked": [5], "counters": ["25", "13", "12", "0"], "message": "", "canSync": True}
    assert out["again"] == {"asked": [], "counters": ["25", "13", "12", "0"]}


def test_continued_check_shows_the_finished_forks_at_once():
    out = run_dashboard(INTERRUPTED_CHECK + """
        first.leave();
        const page = await openDashboard(stopAfter(0));
        console.log(JSON.stringify({progress: progress(page), message: page.message(), rows: page.rows().length,
            done: page.status('me/r1'), waiting: page.status('me/r24'), locked: page.byId('sync-all-button').disabled}));
        process.exit(0);
    """)
    assert out["message"].startswith("Continuing the check: 10 of 25 forks are already checked.")
    assert {**out, "message": ""} == {
        "progress": "10 / 25 checked, 15 pending", "message": "", "rows": 25,
        "done": "READY TO SYNC", "waiting": "PENDING", "locked": True,
    }


@pytest.mark.parametrize("change", [
    "later(11);",
    "operations = [{...old, operation_id: 'op-new', created_at: new Date(Date.now()).toISOString()}];",
    "newTab();",
])
def test_interrupted_check_starts_again_when_its_answers_may_be_wrong(change):
    out = run_dashboard(INTERRUPTED_CHECK + "first.leave();" + change + """
        const page = await openDashboard(answer);
        console.log(JSON.stringify(asked(page)));
        process.exit(0);
    """)
    assert out == ["list", 10, 10, 5]


def test_an_older_sync_does_not_restart_an_interrupted_check():
    out = run_dashboard(INTERRUPTED_CHECK + """
        operations = [old];
        first.leave();
        const page = await openDashboard(answer);
        console.log(JSON.stringify({asked: asked(page), counters: page.counters()}));
        process.exit(0);
    """)
    assert out == {"asked": [10, 5], "counters": ["25", "13", "12", "0"]}


def test_results_of_a_continued_check_are_as_old_as_its_start():
    out = run_dashboard(INTERRUPTED_CHECK + """
        first.leave();
        later(6);
        const second = await openDashboard(answer);
        second.leave();
        later(6);
        const third = await openDashboard(answer);
        console.log(JSON.stringify([asked(second), asked(third)]));
        process.exit(0);
    """)
    assert out == [[10, 5], ["list", 10, 10, 5]]


def test_reload_after_a_failed_check_reads_only_the_failed_fork():
    out = run_dashboard("""
        const forks = {'me/a': 1, 'me/b': 'HTTP 502: down', 'me/c': 0};
        const first = await openDashboard(fakeApi(forks));
        const failed = first.status('me/b');
        first.leave();
        forks['me/b'] = 0;
        const page = await openDashboard(fakeApi(forks));
        console.log(JSON.stringify({failed, sent: page.sent().map((b) => b.repositories), counters: page.counters()}));
    """)
    assert out == {"failed": "UNVERIFIED!!!", "sent": [["me/b"]], "counters": ["3", "2", "1", "0"]}


def test_expired_sign_in_during_a_check_starts_a_full_check_next_time():
    out = run_dashboard(INTERRUPTED_CHECK + """
        first.leave();
        const page = await openDashboard((url, body) => (body && body.repositories ? {status: 401, data: {detail: 'expired'}} : answer(url, body)));
        const told = page.message();
        page.leave();
        const next = await openDashboard(answer);
        console.log(JSON.stringify({told, asked: asked(next)}));
        process.exit(0);
    """)
    assert out["told"].startswith("SESSION EXPIRED")
    assert out["asked"] == ["list", 10, 10, 5]


def test_following_a_sync_survives_a_lost_connection():
    out = run_dashboard(RUNNING_SYNC + """
        start(1);
        const page = await openDashboard(withSync);
        server.down = true;
        await page.until(() => message(page).startsWith('Could not reach the server'));
        const offline = locked(page);
        finish();
        server.down = false;
        await page.until(() => message(page).startsWith('Check complete'));
        console.log(JSON.stringify({offline, message: message(page)}));
    """)
    assert out["offline"] is True
    assert "2 synchronized, 0 failed" in out["message"]


def test_sync_that_ends_without_a_saved_result_is_explained():
    out = run_dashboard(RUNNING_SYNC + """
        start(1);
        const page = await openDashboard(withSync);
        server.running = null;
        await page.until(() => message(page).startsWith('Check complete'));
        console.log(JSON.stringify(message(page)));
    """)
    assert "ended without a saved result" in out


def test_reload_during_the_safety_check_says_that_nothing_started():
    out = run_dashboard(RUNNING_SYNC + """
        let hold = false;
        const slow = (url, body) => (hold && body && body.dry_run && body.repositories ? new Promise(() => {}) : withSync(url, body));
        const first = await openDashboard(slow);
        hold = true;
        await first.syncAll();
        const preparing = message(first);
        first.leave();
        hold = false;
        const page = await openDashboard(slow);
        await page.until(() => message(page).startsWith('Saved results'));
        const told = message(page);
        page.leave();
        const again = await openDashboard(slow);
        console.log(JSON.stringify({preparing, told, again: message(again), canSync: !again.byId('sync-all-button').disabled}));
        process.exit(0);  // The first page still waits for its check.
    """)
    assert out["preparing"].startswith("PREPARING SYNC")
    assert "the synchronization did not start" in out["told"]
    assert "did not start" not in out["again"]
    assert out["canSync"] is True


def test_second_tab_follows_the_running_sync_instead_of_starting_another():
    out = run_dashboard(RUNNING_SYNC + """
        const page = await openDashboard((url, body) => (
            body && body.dry_run === false
                ? {status: 409, data: {detail: 'A synchronization is already running for this account.'}}
                : withSync(url, body)));
        start(1);
        await page.syncAll();
        await page.until(() => count(page) === '1 / 2');
        const following = locked(page);
        finish();
        await page.until(() => message(page).startsWith('Saved results'));
        console.log(JSON.stringify({following, message: message(page)}));
    """)
    assert out["following"] is True
    assert "2 synchronized, 0 failed" in out["message"]


def test_broken_connection_during_a_sync_does_not_report_it_as_failed():
    out = run_dashboard(RUNNING_SYNC + """
        let stillRunning = true;
        const page = await openDashboard((url, body) => {
            if (!body || body.dry_run !== false) return withSync(url, body);
            if (stillRunning) start(1);
            throw new TypeError('Failed to fetch');
        });
        await page.syncAll();
        await page.until(() => count(page) === '1 / 2');
        const followed = message(page);
        server.running = null;
        await page.until(() => message(page).startsWith('Check complete'));
        stillRunning = false;
        await page.syncAll();
        console.log(JSON.stringify({followed, unreachable: message(page), usable: !page.byId('sync-all-button').disabled}));
    """)
    assert out["followed"].startswith("SYNC IN PROGRESS")
    assert out["unreachable"].startswith("Sync failed: Could not reach the server.")
    assert out["usable"] is True


EXPIRING_SIGN_IN = """
    const forks = Object.fromEntries(Array.from({length: 25}, (_, i) => [`me/f${i}`, 1]));
    const api = fakeApi(forks);
    let expired = false;
    const page = await openDashboard((url, body) => (expired && body
        ? {status: 401, data: {state: 'REAUTH_REQUIRED', detail: 'The GitHub token is invalid.'}}
        : api(url, body)));
    const message = () => page.byId('status-message').textContent;
"""


def test_sign_in_that_expires_in_the_final_safety_check_asks_to_sign_in_again():
    out = run_dashboard(EXPIRING_SIGN_IN + """
        const before = page.calls.length;
        expired = true;
        await page.syncAll();
        const sent = page.calls.slice(before).filter((call) => call.body);
        console.log(JSON.stringify({
            message: message(),
            checks: sent.filter((call) => call.body.dry_run).length,
            syncs: sent.filter((call) => !call.body.dry_run).length,
            fork: page.status('me/f0'),
            text: page.text('me/f0'),
            syncOff: page.byId('sync-all-button').disabled,
            accountOff: page.byId('signout-button').disabled,
        }));
    """)
    assert out["message"] == "SESSION EXPIRED — PLEASE SIGN IN. Nothing was synchronized."
    assert out["checks"] == 1  # The other batches are not tried with a rejected sign-in.
    assert out["syncs"] == 0
    assert out["fork"] == "READY TO SYNC"
    assert "network" not in out["text"].lower()
    assert out["syncOff"] is True
    assert out["accountOff"] is False


def test_sign_in_that_expires_after_the_sync_does_not_say_that_nothing_was_synchronized():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 1, 'me/b': 1}, {merge: (name) => (name === 'me/b' ? 'HTTP 422: refused' : null)});
        let synced = false;
        const page = await openDashboard((url, body) => {
            if (synced && body) return {status: 401, data: {detail: 'The GitHub token is invalid.'}};
            if (body && body.dry_run === false) synced = true;
            return api(url, body);
        });
        await page.syncAll();
        console.log(JSON.stringify({message: page.byId('status-message').textContent, a: page.status('me/a')}));
    """)
    assert out == {"message": "SESSION EXPIRED — PLEASE SIGN IN", "a": "UP TO DATE"}


# Counts the locked controls the user sees: the buttons and every checkbox.
CONTROLS = """
    const buttons = (page) => ['sync-button', 'sync-all-button', 'refresh-button', 'signout-button'].map((id) => !page.byId(id).disabled);
    const boxes = (page) => page.rows().map((name) => page.checkbox(name)).filter(Boolean).map((box) => [!box.disabled, box.title || '']);
"""


def test_buttons_and_checkboxes_wait_until_the_checks_finish():
    out = run_dashboard(CONTROLS + """
        const api = fakeApi({'me/a': 1, 'me/b': 0});
        const hold = gate();
        const page = await openDashboard(async (url, body) => {
            if (body && body.repositories) await hold.opened;
            return api(url, body);
        });
        const look = () => ({buttons: buttons(page), boxes: boxes(page), message: page.message(),
            progress: page.byId('preview-progress').hidden ? null : page.byId('preview-progress-count').textContent});
        const checking = {...look(), status: page.status('me/a')};
        hold.open();
        await page.settle();
        console.log(JSON.stringify({checking, done: look(), selectable: page.byId('sync-eligible-count').textContent}));
    """)
    checking = out["checking"]
    assert checking["buttons"] == [False, False, False, True]
    assert checking["boxes"] == [[False, "Available after checks finish."]] * 2
    assert checking["progress"] == "0 / 2 checked, 2 pending"
    assert checking["status"] == "CHECKING"
    assert "Background checks continue" in checking["message"]
    assert out["done"] == {
        "buttons": [False, True, True, True],  # Nothing is selected yet, so SYNC CHOSEN stays off.
        "boxes": [[True, ""]],
        "message": "Check complete: 2 forks checked. No repositories were modified.",
        "progress": None,
    }
    assert out["selectable"] == "1 SELECTABLE FORK"


def test_checks_run_in_batches_and_a_missing_answer_is_unverified():
    out = run_dashboard("""
        const api = fakeApi(Object.fromEntries(Array.from({length: 25}, (_, i) => [`me/r${i}`, 1])));
        const page = await openDashboard((url, body) => {
            const response = api(url, body);
            if (body && body.repositories) response.data.results = response.data.results.filter((r) => r.repository !== 'me/r3');
            return response;
        });
        console.log(JSON.stringify({
            batches: page.sent().filter((b) => b.repositories).map((b) => b.repositories.length),
            missing: [page.status('me/r3'), page.text('me/r3'), !!page.checkbox('me/r3')],
            other: page.status('me/r4'),
            counters: page.counters(),
            message: page.message(),
        }));
    """)
    assert out["batches"] == [10, 10, 5]
    assert out["missing"][0] == "UNVERIFIED!!!"
    assert "No matching result returned." in out["missing"][1]
    assert out["missing"][2] is False
    assert out["other"] == "READY TO SYNC"
    assert out["counters"] == ["25", "0", "24", "0"]
    assert "1 check(s) unverified" in out["message"]


def test_check_that_takes_too_long_shows_a_timeout_and_can_be_retried():
    out = run_dashboard("""
        const api = fakeApi({'me/slow': 1});
        let stuck = true;
        clock.fast = true;
        const page = await openDashboard((url, body) => (stuck && body && body.repositories ? new Promise(() => {}) : api(url, body)));
        await page.until(() => page.message().startsWith('Check incomplete'));
        const timedOut = {status: page.status('me/slow'), text: page.text('me/slow'), canSync: !page.byId('sync-all-button').disabled};
        stuck = false;
        await page.retry('me/slow');
        console.log(JSON.stringify({timedOut, after: page.status('me/slow'), canSync: !page.byId('sync-all-button').disabled}));
    """)
    assert out["timedOut"]["status"] == "UNVERIFIED!!!"
    assert "Check timeout" in out["timedOut"]["text"]
    assert out["timedOut"]["canSync"] is False
    assert out["after"] == "READY TO SYNC"
    assert out["canSync"] is True


def test_lost_connection_during_the_checks_is_shown_on_the_fork():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 1});
        const page = await openDashboard((url, body) => { if (body && body.repositories) throw new TypeError('Failed to fetch'); return api(url, body); });
        console.log(JSON.stringify([page.status('me/a'), page.text('me/a'), page.hasRetry('me/a')]));
    """)
    assert out[0] == "UNVERIFIED!!!"
    assert "Network error: Could not reach the server." in out[1]
    assert out[2] is True


def test_time_limit_grows_with_the_batch_and_is_a_minute_before_a_sync():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi(Object.fromEntries(Array.from({length: 12}, (_, i) => [`me/r${i}`, 1]))));
        const checks = clock.limits.splice(0);
        await page.syncAll();
        console.log(JSON.stringify({checks, safety: clock.limits}));
    """)
    assert out == {"checks": [200000, 40000], "safety": [60000, 60000]}


def test_each_kind_of_fork_gets_its_label_counter_and_place_in_the_list():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi({
            'me/diverged': {ahead: 1, behind: 2}, 'me/ahead': {ahead: 3}, 'me/current': 0, 'me/behind': 4,
        }));
        console.log(JSON.stringify({
            rows: page.rows().map((name) => [name, page.status(name), !!page.checkbox(name)]),
            counters: page.counters(),
            note: page.byId('ahead-note').hidden ? null : page.byId('ahead-note').textContent,
        }));
    """)
    assert out["rows"][:2] == [["me/behind", "READY TO SYNC", True], ["me/current", "UP TO DATE", False]]
    assert sorted(out["rows"][2:]) == [["me/ahead", "UNSYNCABLE", False], ["me/diverged", "UNSYNCABLE", False]]
    assert out["counters"] == ["4", "1", "1", "2"]
    assert out["note"] == "1 AHEAD-only fork(s) included in UNSYNCABLE; not auto-synced."


def test_search_and_status_filter_choose_the_rows():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi({'me/app': 1, 'me/site': 1, 'me/old': 0, 'me/mine': {ahead: 1}, 'me/failed': 'HTTP 403'}));
        const menu = page.byId('status-filter-menu');
        const choose = async (value) => {
            await page.click('status-filter-trigger');
            const opened = !menu.hidden;
            menu.children.find((option) => option.dataset.value === value).click();
            return [opened, menu.hidden, page.byId('status-filter-value').textContent, page.rows()];
        };
        const steps = {ready: await choose('to-be-synced'), current: await choose('up-to-date'), unsyncable: await choose('unsyncable'), all: await choose('all')};
        page.byId('repo-search').value = 'SIT';
        page.byId('repo-search').fire('input');
        steps.search = page.rows();
        await page.click('status-filter-trigger');
        menu.fire('keydown', {key: 'Escape'});
        steps.escape = [menu.hidden, document.activeElement === page.byId('status-filter-trigger')];
        console.log(JSON.stringify(steps));
    """)
    assert out["ready"] == [True, True, "READY TO SYNC", ["me/app", "me/site"]]
    assert out["current"] == [True, True, "UP TO DATE", ["me/old"]]
    assert out["unsyncable"] == [True, True, "UNSYNCABLE", ["me/mine"]]
    assert out["all"][:3] == [True, True, "ALL"] and len(out["all"][3]) == 5  # A failed check is only under ALL.
    assert out["search"] == ["me/site"]
    assert out["escape"] == [True, True]


@pytest.mark.parametrize(
    "detail, shown",
    [
        # The server answers 502 and names GitHub's own code: only that one is shown.
        ("Could not load forks from GitHub (HTTP 403).", "Could not load forks from GitHub (HTTP 403)."),
        ("Could not load forks from GitHub.", "HTTP 502: Could not load forks from GitHub."),
    ],
)
def test_fork_list_error_is_shown_instead_of_zero_counters(detail, shown):
    out = run_dashboard("const detail = " + json.dumps(detail) + ";" + """
        const api = fakeApi({'me/a': 1});
        const page = await openDashboard((url, body) => (body ? {status: 502, data: {detail}} : api(url, body)));
        console.log(JSON.stringify({message: page.message(), counters: page.counters(), attention: page.byId('summary-attention').textContent,
            shown: !page.byId('summary-attention').hidden, canSync: !page.byId('sync-all-button').disabled, visited: page.visited}));
    """)
    assert out == {"message": shown, "attention": shown, "counters": ["—"] * 4, "shown": True, "canSync": False, "visited": []}


def test_sign_in_that_expires_during_the_checks_keeps_the_rows_and_the_selection():
    out = run_dashboard("""
        const api = fakeApi(Object.fromEntries(Array.from({length: 25}, (_, i) => [`me/r${i}`, 1])));
        let expired = false;
        const answer = (url, body) => (expired && body && body.repositories && body.repositories.includes('me/r10')
            ? {status: 401, data: {detail: 'The GitHub token is invalid.'}} : api(url, body));
        const page = await openDashboard(answer);
        page.tick('me/r1'); page.tick('me/r12');
        const before = page.calls.length;
        expired = true;
        await page.click('refresh-button');
        const told = {message: page.message(), checks: page.sent(before).filter((b) => b.repositories).length, rows: page.rows().length,
            first: page.status('me/r1'), sync: !page.byId('sync-all-button').disabled, signOut: !page.byId('signout-button').disabled, visited: page.visited};
        page.leave();
        expired = false;
        const again = await openDashboard(answer);
        console.log(JSON.stringify({told, chosen: again.byId('sync-button').querySelector('.sync-title').textContent}));
    """)
    assert out["told"] == {
        "message": "SESSION EXPIRED — PLEASE SIGN IN",
        "checks": 2,  # The third batch is not tried with a rejected sign-in.
        "rows": 25,
        "first": "READY TO SYNC",
        "sync": False,
        "signOut": True,
        "visited": [],
    }
    assert out["chosen"] == "SYNC CHOSEN (2)"


def test_reload_shows_the_saved_rows_search_and_filter_while_checking_again():
    out = run_dashboard("""
        const forks = {'me/a': 1, 'me/b': 0, 'you/c': 1};
        const first = await openDashboard(fakeApi(forks));
        first.byId('repo-search').value = 'me/';
        first.byId('repo-search').fire('input');
        await first.click('status-filter-trigger');
        first.byId('status-filter-menu').children.find((o) => o.dataset.value === 'to-be-synced').click();
        first.leave();
        forks['me/b'] = 2;
        later(11);
        const api = fakeApi(forks);
        const hold = gate();
        const page = await openDashboard(async (url, body) => { if (body) await hold.opened; return api(url, body); });
        const look = () => ({rows: page.rows(), search: page.byId('repo-search').value, filter: page.byId('status-filter-value').textContent});
        const loading = {...look(), message: page.message()};
        hold.open();
        await page.settle();
        console.log(JSON.stringify({loading, done: look()}));
    """)
    kept = {"search": "me/", "filter": "READY TO SYNC"}
    assert out["loading"] == {"rows": ["me/a"], "message": "Loading fork list — no repositories will be modified.", **kept}
    assert out["done"] == {"rows": ["me/a", "me/b"], **kept}


def test_counters_of_the_last_sync_are_replaced_when_the_new_checks_finish():
    out = run_dashboard("""
        const forks = {'me/a': 1, 'me/b': 0};
        const first = await openDashboard(fakeApi(forks));
        await first.syncAll();
        first.leave();
        forks['me/a'] = 4;
        later(11);
        const api = fakeApi(forks);
        const hold = gate();
        const page = await openDashboard(async (url, body) => { if (body && body.repositories) await hold.opened; return api(url, body); });
        const checking = page.counters();
        hold.open();
        await page.settle();
        console.log(JSON.stringify({checking, done: page.counters()}));
    """)
    assert out == {"checking": ["2", "2", "0", "0"], "done": ["2", "1", "1", "0"]}


def test_page_shown_by_the_back_button_does_not_check_again():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 1, 'me/b': 0});
        const look = (page) => [page.calls.length, page.message(), page.counters(), !page.byId('preview-progress').hidden];
        const page = await openDashboard(api);
        const before = look(page);
        await page.back(true);
        const after = look(page);
        const hold = gate();
        newTab();
        const busy = await openDashboard(async (url, body) => { if (body && body.repositories) await hold.opened; return api(url, body); });
        const checking = look(busy);
        await busy.back(true);
        const stillChecking = look(busy);
        hold.open();
        await busy.settle();
        console.log(JSON.stringify({before, after, checking, stillChecking, done: busy.message()}));
    """)
    assert out["after"] == out["before"]
    assert out["stillChecking"] == out["checking"]
    assert out["checking"][3] is True
    assert out["done"].startswith("Check complete: 2 forks checked.")


def test_cancelled_confirmation_sends_nothing_and_unlocks_the_page():
    out = run_dashboard(CONTROLS + """
        const page = await openDashboard(fakeApi({'me/a': 1, 'me/b': 1}));
        const before = page.calls.length;
        const modal = page.byId('sync-confirm-modal');
        const focused = (id) => document.activeElement === page.byId(id);
        const ways = {button: () => page.click('sync-confirm-cancel'), outside: () => page.click('sync-confirm-backdrop'), escape: () => page.key('Escape')};
        const steps = {};
        for (const [name, cancel] of Object.entries(ways)) {
            await page.click('sync-all-button');
            const open = [!modal.hidden, focused('sync-confirm-confirm'), buttons(page), boxes(page)];
            await page.key('a');
            const otherKey = !modal.hidden;
            await cancel();
            steps[name] = {open, otherKey, closed: [modal.hidden, focused('sync-all-button'), buttons(page), boxes(page)]};
        }
        console.log(JSON.stringify({steps, text: page.byId('sync-confirm-message').textContent, sent: page.calls.length - before}));
    """)
    locked = [[False, "Available after sync finishes."]] * 2
    for way in ("button", "outside", "escape"):
        assert out["steps"][way] == {
            "open": [True, True, [False] * 4, locked],
            "otherKey": True,
            "closed": [True, True, [False, True, True, True], [[True, ""]] * 2],
        }, way
    assert out["text"] == (
        "You are about to synchronize all 2 eligible fork repositories.\n\n"
        "This will update each fork from its upstream repository.\n\nProceed with synchronization?"
    )
    assert out["sent"] == 0


def test_sync_chosen_checks_the_selected_fork_and_sends_one_live_request():
    out = run_dashboard("""
        const page = await openDashboard(fakeApi({'me/a': 1, 'me/b': 1}));
        page.tick('me/a');
        const before = page.calls.length;
        await page.click('sync-button');
        const text = page.byId('sync-confirm-message').textContent;
        page.byId('sync-confirm-confirm').click();
        page.byId('sync-confirm-confirm').click();
        page.byId('sync-all-button').fire('click');
        await page.settle();
        console.log(JSON.stringify({text, sent: page.sent(before), message: page.message(), a: page.status('me/a'), b: page.status('me/b')}));
    """)
    assert out["text"].startswith("You are about to synchronize 1 selected eligible fork repositories.")
    assert out["sent"] == [
        {"dry_run": True, "repositories": ["me/a"]},
        {"dry_run": False, "confirmation": "SYNC", "repositories": ["me/a"]},
    ]
    assert out["message"] == "SYNC CHOSEN: 1 synchronized, 0 skipped, 0 failed, 0 need attention."
    assert (out["a"], out["b"]) == ("UP TO DATE", "READY TO SYNC")


def test_sync_without_an_eligible_fork_explains_why_and_sends_nothing():
    out = run_dashboard("""
        const attempt = async (forks, button) => {
            newTab();
            const page = await openDashboard(fakeApi(forks));
            const before = page.calls.length;
            page.byId(button).fire('click');
            await page.settle();
            return [page.message(), page.calls.length - before, page.byId('sync-confirm-modal').hidden];
        };
        console.log(JSON.stringify([await attempt({'me/a': 1}, 'sync-button'), await attempt({'me/a': {ahead: 1}}, 'sync-all-button')]));
    """)
    assert out == [
        ["Select at least one READY TO SYNC fork. UNSYNCABLE forks cannot be auto-synced.", 0, True],
        ["No READY TO SYNC forks are available. UNSYNCABLE forks cannot be auto-synced.", 0, True],
    ]


def test_everything_stays_locked_from_the_safety_check_to_the_end_of_the_sync():
    out = run_dashboard(CONTROLS + """
        const run = async (fails) => {
            newTab();
            const api = fakeApi({'me/a': 1, 'me/b': 1});
            const check = gate(), live = gate();
            let syncing = false;
            const page = await openDashboard(async (url, body) => {
                if (syncing && body) await (body.dry_run ? check : live).opened;
                if (fails && body && body.dry_run === false) return {status: 502, data: {detail: 'Could not reach GitHub.'}};
                return api(url, body);
            });
            const look = () => ({buttons: buttons(page), boxes: boxes(page).every(([on]) => !on), message: page.message(),
                panel: page.byId('sync-progress').hidden ? null : page.byId('sync-progress-count').textContent});
            syncing = true;
            await page.syncAll();
            const preparing = look();
            check.open();
            await page.settle();
            const running = look();
            live.open();
            await page.settle();
            return {preparing, running, done: {...look(), boxes: boxes(page)}};
        };
        console.log(JSON.stringify({good: await run(false), bad: await run(true)}));
    """)
    for way in ("good", "bad"):
        out[way]["preparing"].pop("panel")
        assert out[way]["preparing"] == {
            "buttons": [False] * 4, "boxes": True,
            "message": "PREPARING SYNC... Safety check: 0/2 repositories.",
        }
        assert out[way]["running"] == {
            "buttons": [False] * 4, "boxes": True, "panel": "0 / 2",
            "message": "SYNC IN PROGRESS... SYNC ALL: 2 eligible fork(s).",
        }
    assert out["good"]["done"] == {
        "buttons": [False, False, True, True], "boxes": [], "panel": None,
        "message": "SYNC ALL: 2 synchronized, 0 skipped, 0 failed, 0 need attention.",
    }
    assert out["bad"]["done"].pop("message").startswith("Sync failed: Could not reach GitHub.")
    assert out["bad"]["done"] == {"buttons": [False, True, True, True], "boxes": [[True, ""]] * 2, "panel": None}


@pytest.mark.parametrize("detail", ["Could not reach GitHub.", "Could not reach GitHub"])
def test_failed_sync_message_has_one_full_stop_after_the_reason(detail):
    out = run_dashboard("const detail = " + json.dumps(detail) + ";" + """
        const api = fakeApi({'me/a': 1});
        const page = await openDashboard((url, body) => (body && body.dry_run === false ? {status: 502, data: {detail}} : api(url, body)));
        await page.syncAll();
        console.log(JSON.stringify(page.message()));
    """)
    assert out == "Sync failed: Could not reach GitHub. No UNSYNCABLE forks were auto-synced."


def test_fork_that_disappeared_is_left_out_and_the_others_are_checked_one_by_one():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 1, 'me/gone': 1, 'me/b': 1});
        const live = gate();
        let gone = false;
        const page = await openDashboard(async (url, body) => {
            if (gone && body && body.dry_run && body.repositories.includes('me/gone')) {
                return {status: 400, data: {detail: 'A selected repository is no longer an available fork for this account. Preview again.'}};
            }
            if (body && body.dry_run === false) await live.opened;
            return api(url, body);
        });
        const before = page.calls.length;
        gone = true;
        await page.syncAll();
        const message = page.message();
        live.open();
        await page.settle();
        const sent = page.sent(before);
        console.log(JSON.stringify({message, text: page.text('me/gone'),
            checks: sent.filter((b) => b.dry_run).map((b) => b.repositories), live: sent.filter((b) => !b.dry_run).map((b) => b.repositories)}));
    """)
    assert sorted(out["checks"][0]) == ["me/a", "me/b", "me/gone"]
    assert sorted(out["checks"][1:]) == [["me/a"], ["me/b"], ["me/gone"]]
    assert [sorted(names) for names in out["live"]] == [["me/a", "me/b"]]
    assert "Excluded before sync: me/gone [stale]." in out["message"]
    assert "Safety rejection (stale selection)" in out["text"]


def test_sync_does_not_start_when_no_fork_passes_the_safety_check():
    out = run_dashboard("""
        const attempt = async (answer) => {
            newTab();
            const api = fakeApi({'me/a': 1, 'me/b': 1});
            let syncing = false;
            const page = await openDashboard((url, body) => (syncing && body ? answer() : api(url, body)));
            const before = page.calls.length;
            syncing = true;
            await page.syncAll();
            await page.until(() => page.message().startsWith('No selected'));
            return {message: page.message(), sent: page.sent(before).map((b) => b.dry_run), panel: !page.byId('sync-progress').hidden};
        };
        const refused = await attempt(() => ({status: 502, data: {detail: 'Could not reach GitHub.'}}));
        clock.fast = true;
        const slow = await attempt(() => new Promise(() => {}));
        console.log(JSON.stringify({refused, slow}));
    """)
    start = "No selected repository passed the final safety check (2 API/network/timeout check failure(s))."
    for answer, reason in (
        (out["refused"], "GitHub API/network error: HTTP 502: Could not reach GitHub."),
        (out["slow"], "Network/timeout error: Check timeout"),
    ):
        assert answer["message"].startswith(start)
        assert f"me/a: {reason}" in answer["message"]
        assert answer["sent"] == [True]  # One check for the whole batch and no live request.
        assert answer["panel"] is False


def test_history_shows_only_the_latest_sync_with_every_result_and_its_time():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 0, 'me/b': 1});
        const operation = (id, created_at, results) => ({operation_id: id, created_at, targets: results.map((r) => r.repository), results,
            summary: {success: 1, skipped: 0, failed: 1, manual: 1}});
        const operations = [
            operation('op-2', new Date(2026, 11, 26, 16, 5).toISOString(), [
                {repository: 'me/a', status: 'synced', message: 'Synced 1 upstream commit.'}, {repository: 'me/b', status: 'error', message: 'HTTP 403'}]),
            operation('op-1', new Date(2026, 11, 20, 9, 0).toISOString(), [{repository: 'me/older', status: 'synced', message: 'Synced.'}]),
        ];
        const page = await openDashboard((url, body) => (url === '/api/history'
            ? {data: {account: 'me', last_successful_sync: {}, operations}} : api(url, body)));
        console.log(JSON.stringify({rows: page.byId('sync-history').children.map((li) => li.textContent), summary: page.byId('summary-status').textContent}));
    """)
    assert out["rows"] == [
        "me/a: synced - Synced 1 upstream commit. (26.12.2026, 16:05)",
        "me/b: error - HTTP 403 (26.12.2026, 16:05)",
    ]
    assert out["summary"] == "2 forks checked; last sync 1 synchronized, 1 failed."


def test_answer_that_arrives_after_signing_out_changes_nothing():
    out = run_dashboard("""
        const api = fakeApi({'me/a': 1});
        const hold = gate();
        const page = await openDashboard(async (url, body) => {
            if (url === '/api/auth/logout') return {data: {}};
            if (body && body.repositories) await hold.opened;
            return api(url, body);
        });
        await page.click('signout-button');
        hold.open();
        await page.settle();
        console.log(JSON.stringify({visited: page.visited, rows: page.rows(), counters: page.counters()}));
    """)
    assert out == {"visited": ["http://localhost/?switch=1"], "rows": [], "counters": ["0"] * 4}


def test_visitor_without_a_sign_in_is_sent_to_the_welcome_page():
    out = run_dashboard("""
        const page = await openDashboard(() => ({data: {state: 'SIGNED_OUT'}}));
        console.log(JSON.stringify({visited: page.visited, calls: page.calls.map((c) => c.url)}));
    """)
    assert out == {"visited": ["http://localhost/?switch=1"], "calls": ["/api/auth/status"]}


def test_only_a_fork_with_its_own_commits_links_to_the_comparison():
    out = run_dashboard("""
        const forks = {
            'me/ahead': {ahead: 2}, 'me/diverged': {ahead: 1, behind: 2}, 'me/current': 0, 'me/behind': 4, 'me/failed': 'HTTP 403',
            'me/unsafe': {ahead: 1, url: 'javascript:alert(1)'},
        };
        const page = await openDashboard(fakeApi(forks));
        const rows = page.byId('repo-list').children;
        console.log(JSON.stringify(Object.fromEntries(page.rows().map((name, i) => {
            const link = rows[i].find((n) => n.className === 'repo-compare');
            return [name, [link ? link.href : null, rows[i].find((n) => n.className === 'repo-status').title || '']];
        }))));
    """)
    own = "This fork has its own commits, so it is never synchronized automatically."
    address = "https://github.com/original/app/compare/main...me:"
    assert out["me/ahead"] == [address + "ahead:main", own]
    assert out["me/diverged"] == [address + "diverged:main", own]
    assert out["me/unsafe"] == [None, own]
    assert out["me/current"] == out["me/behind"] == [None, ""]
    assert out["me/failed"] == [None, "The check did not finish, so the state of this fork is not known."]

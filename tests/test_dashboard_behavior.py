"""Behavior of the real dashboard script, run in Node against a fake API."""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_dashboard(script):
    process = subprocess.run(
        ["node", "--input-type=module", "-e",
         "import {openDashboard, fakeApi} from './tests/dashboard_harness.mjs';\n" + script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout.strip().splitlines()[-1])


def test_reload_checks_github_again_instead_of_showing_saved_state():
    out = run_dashboard("""
        const forks = {'me/a': 0};
        const first = await openDashboard(fakeApi(forks));
        const before = first.status('me/a');
        first.leave();
        forks['me/a'] = 5;
        const second = await openDashboard(fakeApi(forks));
        console.log(JSON.stringify({before, after: second.status('me/a'), text: second.text('me/a')}));
    """)
    assert out["before"] == "UP TO DATE"
    assert out["after"] == "READY TO SYNC"
    assert "5 behind" in out["text"]


def test_reload_after_sync_also_rechecks_the_synced_forks():
    out = run_dashboard("""
        const forks = {'me/a': 1};
        const first = await openDashboard(fakeApi(forks));
        await first.syncAll();
        const synced = first.status('me/a');
        first.leave();
        forks['me/a'] = 2;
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
        server.operations = [{operation_id: 'op-9', created_at: '2026-12-26T12:00:00Z', targets: ['me/a', 'me/b'], results,
            summary: {success: 2, skipped: 0, failed: 0, manual: 0}}];
        server.running = null;
    };
    const buttons = ['sync-button', 'sync-all-button', 'refresh-button', 'signout-button', 'switch-account-button'];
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
        await page.until(() => message(page).startsWith('Check complete'));
        await page.settle();
        console.log(JSON.stringify({early, middle, after: {
            panel: !page.byId('sync-progress').hidden, message: message(page), a: page.status('me/a'),
            history: page.byId('sync-history').textContent, signout: page.byId('signout-button').disabled,
            live: page.calls.filter((c) => c.body && c.body.dry_run === false).length,
        }}));
    """)
    assert out["early"]["locked"] is True
    assert out["early"]["panel"] is True
    assert out["early"]["message"].startswith("SYNC IN PROGRESS... 0 of 2")
    assert out["early"]["rows"] == "READY TO SYNC"
    assert out["middle"] == {"locked": True, "checks": 0}
    after = out["after"]
    assert after["panel"] is False
    assert after["message"] == "Check complete: 3 forks checked. Last sync result: 2 synchronized, 0 failed."
    assert after["a"] == "UP TO DATE"
    assert "me/a: synced" in after["history"]
    assert after["signout"] is False
    assert after["live"] == 0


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
        await page.until(() => message(page).startsWith('Check complete'));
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
        await page.until(() => message(page).startsWith('Check complete'));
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

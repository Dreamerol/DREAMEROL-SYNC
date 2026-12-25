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
        const page = await openDashboard(fakeApi({'me/a': 2}, {merge: () => 'HTTP 422: workflow scope missing'}));
        await page.syncAll();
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

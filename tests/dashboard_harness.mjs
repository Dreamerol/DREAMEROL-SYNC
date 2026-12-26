// Runs the real DASHBOARD/app.js in Node against a minimal page and a fake API.
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

class FakeElement {
    constructor(tag = "div") {
        this.tag = tag;
        this.children = [];
        this.listeners = {};
        this.dataset = {};
        this.attributes = {};
        this.className = "";
        this.value = "";
        this.hidden = false;
        this.disabled = false;
        this.text = "";
        const element = this;
        const names = () => element.className.split(" ").filter(Boolean);
        this.classList = {
            add: (...n) => { element.className = [...new Set([...names(), ...n])].join(" "); },
            remove: (...n) => { element.className = names().filter((x) => !n.includes(x)).join(" "); },
            toggle(n, on) { if (on ?? !names().includes(n)) this.add(n); else this.remove(n); },
            contains: (n) => names().includes(n),
        };
    }
    get textContent() { return this.text + this.children.map((c) => c.textContent).join(""); }
    set textContent(value) { this.text = String(value); this.children = []; }
    append(...nodes) { this.children.push(...nodes); }
    appendChild(node) { this.children.push(node); return node; }
    replaceChildren(...nodes) { this.text = ""; this.children = nodes; }
    setAttribute(name, value) { this.attributes[name] = value; }
    removeAttribute(name) { delete this.attributes[name]; }
    addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
    removeEventListener(type, handler) { this.listeners[type] = (this.listeners[type] || []).filter((h) => h !== handler); }
    querySelector(selector) { return ((this.queried ||= {})[selector] ||= new FakeElement()); }
    querySelectorAll() { return []; }
    contains() { return false; }
    focus() {}
    click() { if (!this.disabled) for (const h of [...(this.listeners.click || [])]) h({ target: this }); }
    find(predicate) {
        for (const child of this.children) {
            if (predicate(child)) return child;
            const nested = child.find(predicate);
            if (nested) return nested;
        }
        return null;
    }
}

function fakeStorage() {
    const items = new Map();
    return {
        getItem: (k) => (items.has(k) ? items.get(k) : null),
        setItem: (k, v) => { items.set(k, String(v)); },
        removeItem: (k) => { items.delete(k); },
    };
}

const copies = mkdtempSync(join(tmpdir(), "dashboard-"));
process.on("exit", () => rmSync(copies, { recursive: true, force: true }));
writeFileSync(join(copies, "utils.mjs"), readFileSync("DASHBOARD/utils.js", "utf8"));
writeFileSync(join(copies, "app.mjs"), readFileSync("DASHBOARD/app.js", "utf8").replace(/\.\/utils\.js\?v=\w+/, "./utils.mjs")
    .replace(/SYNC_POLL_MS = \d+/, "SYNC_POLL_MS = 1"));

const storage = { localStorage: fakeStorage(), sessionStorage: fakeStorage() };
let loads = 0;

/** Load the dashboard. Loading again keeps browser storage, like pressing F5. */
export async function openDashboard(api) {
    const elements = new Map();
    const byId = (id) => {
        if (!elements.has(id)) elements.set(id, new FakeElement());
        return elements.get(id);
    };
    globalThis.HTMLElement = FakeElement;
    globalThis.document = Object.assign(new FakeElement("document"), {
        getElementById: byId,
        createElement: (tag) => new FakeElement(tag),
        activeElement: null,
    });
    globalThis.window = Object.assign(new FakeElement("window"), storage, {
        location: { origin: "http://localhost", assign() {} },
    });
    const calls = [];
    globalThis.fetch = async (url, options = {}) => {
        const body = options.body ? JSON.parse(options.body) : null;
        calls.push({ url, body });
        const { status = 200, data } = await api(url, body);
        return { ok: status < 400, status, json: async () => structuredClone(data) };
    };
    await import(`${pathToFileURL(join(copies, "app.mjs")).href}?load=${loads += 1}`);

    const row = (name) => byId("repo-list").children.find((li) => li.find((n) => n.className.startsWith("repo-name") && n.textContent === name));
    const retry = (name) => row(name).find((n) => n.className === "check-retry");
    const page = {
        calls,
        byId,
        settle: async () => { for (let i = 0; i < 200; i += 1) await new Promise((r) => setImmediate(r)); },
        until: async (ready) => {
            const limit = Date.now() + 10000;
            while (!ready()) {
                if (Date.now() > limit) throw new Error(`Timed out: ${byId("status-message").textContent}`);
                await new Promise((r) => setTimeout(r, 1));
            }
        },
        find: (name, predicate) => row(name).find(predicate),
        status: (name) => row(name).find((n) => n.className === "repo-status").textContent,
        text: (name) => row(name).textContent,
        hasRetry: (name) => !!retry(name),
        retry: async (name) => { retry(name).click(); await page.settle(); },
        click: async (id) => { byId(id).click(); await page.settle(); },
        syncAll: async () => { await page.click("sync-all-button"); await page.click("sync-confirm-confirm"); },
        leave: () => { for (const h of globalThis.window.listeners.pagehide || []) h({}); },
    };
    await page.settle();
    return page;
}

/** A small stand-in for the API. `forks` maps a name to commits behind, or to an error text. */
export function fakeApi(forks, { merge = () => null, historySaved = true } = {}) {
    const check = (name) => (typeof forks[name] === "string"
        ? { repository: name, status: "error", message: forks[name] }
        : { repository: name, status: forks[name] ? "behind" : "up-to-date", message: "", ahead_by: 0, behind_by: forks[name] });
    let operations = 0;
    return (url, body) => {
        if (url === "/api/auth/status") return { data: { state: "AUTHENTICATED", account: "me" } };
        if (url === "/api/history") return { data: { account: "me", last_successful_sync: {}, operations: [] } };
        if (body.mode === "list") {
            return { data: { account: "me", results: Object.keys(forks).map((repository) => ({ repository, status: "pending", fork: true })) } };
        }
        if (body.dry_run) return { data: { account: "me", results: body.repositories.map(check) } };
        const results = body.repositories.map((name) => {
            const failure = merge(name);
            if (failure) return { repository: name, status: "error", message: failure };
            forks[name] = 0;
            return { repository: name, status: "synced", message: "Synced.", ahead_by: 0, behind_by: 1 };
        });
        operations += 1;
        return { data: { account: "me", results, operation_id: `op-${operations}`, ...(historySaved ? {} : { history_saved: false }) } };
    };
}

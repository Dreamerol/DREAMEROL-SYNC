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
    querySelectorAll(selector) { return this.children.filter((c) => c.classList.contains(selector.slice(1))); }
    contains() { return false; }
    focus() { globalThis.document.activeElement = this; }
    fire(type, event = {}) { for (const h of [...(this.listeners[type] || [])]) h({ target: this, preventDefault() {}, ...event }); }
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

// The elements that index.html really has, with the state they start in.
const markup = readFileSync("DASHBOARD/index.html", "utf8");
const attribute = (tag, name) => tag.match(new RegExp(`\\s${name}="([^"]*)"`))?.[1];
function buildPage() {
    const elements = new Map();
    for (const [tag, name] of markup.matchAll(/<(\w+)\s[^>]*>/g)) {
        const id = attribute(tag, "id");
        if (!id) continue;
        const element = new FakeElement(name);
        element.className = attribute(tag, "class") || "";
        element.hidden = /\shidden\b/.test(tag);
        element.disabled = /\sdisabled\b/.test(tag);
        if (attribute(tag, "data-value")) element.dataset.value = attribute(tag, "data-value");
        elements.set(id, element);
    }
    for (const [tag, text] of markup.matchAll(/<li role="option"[^>]*>([^<]*)/g)) {
        const option = new FakeElement("li");
        option.className = attribute(tag, "class");
        option.dataset.value = attribute(tag, "data-value");
        option.textContent = text;
        elements.get("status-filter-menu").append(option);
    }
    return elements;
}

/** Request time limits that the dashboard set. With `fast` they run out at once. */
export const clock = { limits: [], fast: false };
const realSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = (handler, delay, ...rest) => {
    if (!(delay >= 10000)) return realSetTimeout(handler, delay, ...rest);
    clock.limits.push(delay);
    return clock.fast ? realSetTimeout(handler, 5, ...rest) : realSetTimeout(handler, delay, ...rest).unref();
};

/** Holds an answer back until the test opens the gate. */
export function gate() {
    let open;
    const opened = new Promise((resolve) => { open = resolve; });
    return { open, opened };
}

const storage = { localStorage: fakeStorage(), sessionStorage: fakeStorage() };
let loads = 0;

/** Load the dashboard. Loading again keeps browser storage, like pressing F5. */
export async function openDashboard(api) {
    const elements = buildPage();
    const byId = (id) => {
        if (!elements.has(id)) throw new Error(`index.html has no element with id "${id}"`);
        return elements.get(id);
    };
    const visited = [];
    globalThis.HTMLElement = FakeElement;
    globalThis.document = Object.assign(new FakeElement("document"), {
        getElementById: (id) => elements.get(id) || null,
        createElement: (tag) => new FakeElement(tag),
        activeElement: null,
    });
    globalThis.window = Object.assign(new FakeElement("window"), storage, {
        location: { origin: "http://localhost", assign: (url) => { visited.push(url); } },
    });
    const calls = [];
    globalThis.fetch = (url, options = {}) => new Promise((resolve, reject) => {
        const body = options.body ? JSON.parse(options.body) : null;
        calls.push({ url, body });
        options.signal?.addEventListener("abort", () => reject(options.signal.reason));
        (async () => {
            const { status = 200, data } = await api(url, body);
            return { ok: status < 400, status, json: async () => structuredClone(data) };
        })().then(resolve, reject);
    });
    await import(`${pathToFileURL(join(copies, "app.mjs")).href}?load=${loads += 1}`);

    const row = (name) => byId("repo-list").children.find((li) => li.find((n) => n.className.startsWith("repo-name") && n.textContent === name));
    const retry = (name) => row(name).find((n) => n.className === "check-retry");
    const checkbox = (name) => row(name).find((n) => n.type === "checkbox");
    const page = {
        calls,
        visited,
        byId,
        message: () => byId("status-message").textContent,
        counters: () => ["stat-total", "stat-up-to-date", "stat-to-be-synced", "stat-unsyncable"].map((id) => byId(id).textContent),
        rows: () => byId("repo-list").children.map((li) => li.find((n) => n.className.startsWith("repo-name")).textContent),
        checkbox,
        tick: (name, on = true) => { const box = checkbox(name); box.checked = on; box.fire("change"); },
        /** What the page sent to /api/sync: checks and live syncs. */
        sent: (from = 0) => calls.slice(from).filter((c) => c.url === "/api/sync").map((c) => c.body),
        back: async (persisted) => { globalThis.window.fire("pageshow", { persisted }); await page.settle(); },
        key: async (key) => { globalThis.document.fire("keydown", { key }); await page.settle(); },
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
        leave: () => globalThis.window.fire("pagehide"),
    };
    await page.settle();
    return page;
}

/** A small stand-in for the API. `forks` maps a name to commits behind, to {ahead, behind}, or to an error text. */
/** The next page opens in a new browser tab, which starts without the saved results. */
export function newTab() { storage.sessionStorage = fakeStorage(); }

/** Move the clock forward. */
export function later(minutes) {
    const now = Date.now;
    Date.now = () => now() + minutes * 60000;
}

export function fakeApi(forks, { merge = () => null, historySaved = true } = {}) {
    const check = (name) => {
        if (typeof forks[name] === "string") return { repository: name, status: "error", message: forks[name] };
        const { ahead = 0, behind = 0 } = typeof forks[name] === "object" ? forks[name] : { behind: forks[name] };
        const status = ahead ? (behind ? "diverged" : "ahead") : (behind ? "behind" : "up-to-date");
        return { repository: name, status, message: "", ahead_by: ahead, behind_by: behind };
    };
    let operations = 0;
    return (url, body) => {
        if (url === "/api/auth/status") return { data: { state: "AUTHENTICATED", account: "me" } };
        if (url === "/api/history") return { data: { account: "me", last_successful_sync: {}, operations: [] } };
        if (body.mode === "list") {
            return { data: { account: "me", results: Object.keys(forks).map((repository) => ({
                repository, status: "pending", fork: true, compare_url: forks[repository]?.url || `https://github.com/original/app/compare/main...${repository.replace("/", ":")}:main`,
            })) } };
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

import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { HEARTBEAT_INTERVAL_MS } from "../index.js";
import plugin from "../tui.js";

function harness({ roots = {}, status = {}, permissions = {}, forms = {}, families = {}, listMessages = async () => ({ data: [] }) } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "mux15-opencode-tui-"));
  const old = process.env.MUX15_AGENTS_DIR;
  process.env.MUX15_AGENTS_DIR = dir;
  let route = { type: "home" };
  let handler;
  const ctx = {
    location: { directory: "/work/tree" },
    ui: { router: { current: () => route } },
    client: { message: { list: listMessages } },
    data: {
      listen(fn) { handler = fn; return () => { handler = undefined; }; },
      session: {
        status: id => status[id] || "idle",
        root: id => roots[id] || id,
        family: id => families[id] || [id],
        permission: { list: id => permissions[id] },
        form: { list: id => forms[id] },
      },
    },
  };
  const cleanup = plugin.setup(ctx);
  return {
    dir,
    read() {
      const files = fs.readdirSync(dir).filter(file => file.endsWith(".json"));
      assert.equal(files.length, 1);
      return JSON.parse(fs.readFileSync(path.join(dir, files[0]), "utf8"));
    },
    route(sessionID) { route = { type: "session", sessionID }; },
    home() { route = { type: "home" }; },
    emit(type, data) { handler?.({ details: { type, data } }); },
    done() {
      cleanup();
      if (old === undefined) delete process.env.MUX15_AGENTS_DIR;
      else process.env.MUX15_AGENTS_DIR = old;
    },
  };
}
const settle = () => new Promise(resolve => setImmediate(resolve));

test("exports the TUI plugin id", () => assert.equal(plugin.id, "mux15.tui"));

test("home route writes an idle record", () => {
  const h = harness();
  try {
    const record = h.read();
    assert.equal(record.schema_version, "mux15/v1alpha1");
    assert.match(record.agent_id, /^opencode-[0-9a-f-]+$/);
    assert.equal(record.agent_name, "opencode");
    assert.equal(record.runtime.workspace, path.resolve("/work/tree"));
    assert.equal(record.runtime.pid, process.pid);
    assert.equal("task" in record, false);
    assert.equal("session_id" in record.x_meta.opencode, false);
    assert.equal("session" in record.x_meta, false);
  } finally { h.done(); }
});

test("routing to a session restores the goal from messages", async () => {
  const calls = [];
  const h = harness({ listMessages: async input => { calls.push(input); return { data: [{ type: "user", text: "Original goal" }] }; } });
  try {
    h.route("s1");
    h.emit("noop", {});
    await settle();
    assert.deepEqual(calls, [{ sessionID: "s1", order: "asc", type: "user", limit: 1 }]);
    const record = h.read();
    assert.equal(record.x_meta.opencode.session_id, "s1");
    assert.equal(record.x_meta.session, "s1");
    assert.deepEqual({ ...record.goal, updated_at: undefined }, { summary: "Original goal", updated_at: undefined, source: "initial-prompt" });
  } finally { h.done(); }
});

test("follow-up enqueued during a pending message fetch does not replace the original goal", async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const h = harness({ listMessages: () => pending });
  try {
    h.route("s1");
    h.emit("session.inbox.enqueued", { sessionID: "s1", item: { type: "user", payload: { text: "Follow-up" } } });
    release({ data: [{ type: "user", text: "Original" }] });
    await settle();
    const record = h.read();
    assert.equal(record.goal.summary, "Original");
    assert.equal(record.task.summary, "Follow-up");
  } finally { h.done(); }
});

test("prompt sets goal and working; success clears the task", () => {
  const h = harness();
  try {
    h.route("s1");
    h.emit("session.inbox.enqueued", { sessionID: "s1", item: { type: "user", payload: { text: "Build thing" } } });
    let record = h.read();
    assert.equal(record.goal.summary, "Build thing");
    assert.deepEqual([record.task.state, record.task.summary, record.task.context_id], ["working", "Build thing", "s1"]);
    assert.ok(record.runtime.last_activity_at);
    h.emit("session.inbox.enqueued", { sessionID: "s1", item: { type: "user", payload: { text: "Then more" } } });
    h.emit("session.execution.succeeded", { sessionID: "s1" });
    record = h.read();
    assert.equal(record.goal.summary, "Build thing");
    assert.equal("task" in record, false);
  } finally { h.done(); }
});

test("status_timestamp holds until the task state changes", t => {
  t.mock.timers.enable({ apis: ["Date", "setInterval"] });
  const h = harness();
  try {
    h.route("s1");
    h.emit("session.inbox.enqueued", { sessionID: "s1", item: { type: "user", payload: { text: "Build" } } });
    const first = h.read();
    t.mock.timers.tick(HEARTBEAT_INTERVAL_MS + 1_000);
    h.emit("session.step.started", { sessionID: "s1" });
    const second = h.read();
    assert.equal(second.task.status_timestamp, first.task.status_timestamp);
    assert.notEqual(second.runtime.updated_at, first.runtime.updated_at);
    t.mock.timers.tick(1_000);
    h.emit("permission.asked", { id: "p", sessionID: "s1" });
    const third = h.read();
    assert.equal(third.task.state, "input-required");
    assert.notEqual(third.task.status_timestamp, first.task.status_timestamp);
  } finally { h.done(); }
});

test("execution failure gives failed", () => {
  const h = harness();
  try {
    h.route("s1");
    h.emit("session.execution.failed", { sessionID: "s1", error: { type: "x", message: "boom" } });
    assert.deepEqual([h.read().task.state, h.read().task.summary], ["failed", "boom"]);
  } finally { h.done(); }
});

test("subagent question blocks the parent until replied", () => {
  const h = harness({ roots: { child: "s1" } });
  try {
    h.route("s1");
    h.emit("session.execution.started", { sessionID: "s1" });
    h.emit("form.created", { form: { id: "f", sessionID: "child", title: "Q", fields: [{ key: "a", title: "A", description: "Pick one?" }] } });
    assert.deepEqual([h.read().task.state, h.read().task.summary], ["input-required", "Pick one?"]);
    h.emit("form.replied", { id: "f", sessionID: "child", answer: {} });
    assert.equal(h.read().task.state, "working");
    h.emit("permission.asked", { id: "p", sessionID: "s1" });
    assert.equal(h.read().task.state, "input-required");
    h.emit("permission.replied", { sessionID: "s1", requestID: "p", reply: "once" });
    assert.equal(h.read().task.state, "working");
  } finally { h.done(); }
});

test("a queued prompt keeps a pending form blocking", () => {
  const forms = { s1: [{ id: "f", sessionID: "s1", title: "Q", fields: [{ description: "Pick one?" }] }] };
  const h = harness({ forms });
  try {
    h.route("s1");
    h.emit("form.created", { form: forms.s1[0] });
    h.emit("session.inbox.enqueued", { sessionID: "s1", item: { type: "user", payload: { text: "Also this" } } });
    assert.deepEqual([h.read().task.state, h.read().task.summary], ["input-required", "Pick one?"]);
    forms.s1 = [];
    h.emit("form.replied", { id: "f", sessionID: "s1", answer: {} });
    assert.equal(h.read().task.state, "working");
  } finally { h.done(); }
});

test("replying to one blocker keeps the parent blocked on the others", () => {
  const forms = {};
  const permissions = {};
  const h = harness({ roots: { child: "s1" }, families: { s1: ["s1", "child"] }, forms, permissions });
  try {
    h.route("s1");
    h.emit("session.execution.started", { sessionID: "s1" });
    const f1 = { id: "f1", sessionID: "child", title: "Q1", fields: [{ description: "First?" }] };
    const f2 = { id: "f2", sessionID: "child", title: "Q2", fields: [{ description: "Second?" }] };
    forms.child = [f1, f2];
    h.emit("form.created", { form: f1 });
    h.emit("form.created", { form: f2 });
    // Store not yet updated: the replied ID must still be excluded.
    h.emit("form.replied", { id: "f1", sessionID: "child", answer: {} });
    assert.deepEqual([h.read().task.state, h.read().task.summary], ["input-required", "Second?"]);
    forms.child = [];
    permissions.child = [{ id: "p", sessionID: "child" }];
    h.emit("form.replied", { id: "f2", sessionID: "child", answer: {} });
    assert.deepEqual([h.read().task.state, h.read().task.summary], ["input-required", "Waiting for permission"]);
    h.emit("permission.replied", { sessionID: "child", requestID: "p", reply: "once" });
    assert.equal(h.read().task.state, "working");
  } finally { h.done(); }
});

test("route change keeps agent id and started_at and picks up live state", () => {
  const h = harness({ status: { s2: "running" }, permissions: { s2: [{ id: "p" }] } });
  try {
    h.route("s1");
    h.emit("session.inbox.enqueued", { sessionID: "s1", item: { type: "user", payload: { text: "One" } } });
    const first = h.read();
    h.route("s2");
    h.emit("noop", {});
    const second = h.read();
    assert.equal(second.agent_id, first.agent_id);
    assert.equal(second.runtime.started_at, first.runtime.started_at);
    assert.equal(second.x_meta.opencode.session_id, "s2");
    assert.equal(second.x_meta.session, "s2");
    assert.equal("goal" in second, false);
    assert.equal(second.task.state, "input-required");
  } finally { h.done(); }
});

test("route change restores pending forms and subagent permissions", () => {
  const h = harness({
    roots: { child: "s2", sub: "s3" },
    families: { s2: ["s2", "child"], s3: ["s3", "sub"] },
    forms: { child: [{ id: "f", title: "T", fields: [{ description: "Pick a branch" }] }] },
    permissions: { sub: [{ id: "p" }] },
  });
  try {
    h.route("s1");
    h.emit("noop", {});
    h.route("s2");
    h.emit("noop", {});
    let record = h.read();
    assert.equal(record.task.state, "input-required");
    assert.equal(record.task.summary, "Pick a branch");
    h.route("s3");
    h.emit("noop", {});
    record = h.read();
    assert.equal(record.task.state, "input-required");
    assert.equal(record.task.summary, "Waiting for permission");
  } finally { h.done(); }
});

test("returning home clears the previous session", () => {
  const h = harness();
  try {
    h.route("s1");
    h.emit("session.inbox.enqueued", { sessionID: "s1", item: { type: "user", payload: { text: "One" } } });
    h.home();
    h.emit("noop", {});
    let record = h.read();
    assert.equal("goal" in record, false);
    assert.equal("task" in record, false);
    assert.equal("session_id" in record.x_meta.opencode, false);
    assert.equal("session" in record.x_meta, false);
    h.emit("session.execution.started", { sessionID: "s1" });
    record = h.read();
    assert.equal("task" in record, false);
  } finally { h.done(); }
});

test("events for other sessions are ignored", () => {
  const h = harness();
  try {
    h.route("s1");
    h.emit("session.execution.started", { sessionID: "other" });
    h.emit("form.created", { form: { id: "f", sessionID: "other", title: "Q" } });
    assert.equal("task" in h.read(), false);
  } finally { h.done(); }
});

test("cleanup deletes the record", () => {
  const h = harness();
  h.done();
  assert.deepEqual(fs.readdirSync(h.dir), []);
});

test("cleanup during a pending message fetch leaves no record", async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const h = harness({ listMessages: () => pending });
  h.route("s1");
  h.emit("noop", {});
  h.done();
  release({ data: [{ type: "user", text: "Goal" }] });
  await settle();
  assert.deepEqual(fs.readdirSync(h.dir), []);
});

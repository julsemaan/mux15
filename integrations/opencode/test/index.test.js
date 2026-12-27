import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import plugin, {
  HEARTBEAT_INTERVAL_MS,
  buildStatusPath,
  buildTempPath,
  createAgentId,
  getStatusDir,
  parseTmuxEnvironment,
  sanitizeAgentId,
  writeStatusFile,
} from "../index.js";

function tempDir() { return fs.mkdtempSync(path.join(os.tmpdir(), "mux15-opencode-")); }

test("directory resolution, ID sanitization, and unique random names", () => {
  assert.equal(getStatusDir({ MUX15_AGENTS_DIR: "~/custom" }, "/home/me"), "/home/me/custom");
  assert.equal(getStatusDir({ XDG_STATE_HOME: "/state" }, "/home/me"), "/state/mux15/agents");
  assert.equal(getStatusDir({}, "/home/me"), "/home/me/.local/state/mux15/agents");
  assert.equal(sanitizeAgentId("open code / one"), "open-code-one");
  assert.equal(buildStatusPath("x / y", { MUX15_AGENTS_DIR: "/tmp/s" }), "/tmp/s/x-y.json");
  const ids = new Set(Array.from({ length: 10 }, () => createAgentId()));
  assert.equal(ids.size, 10);
  for (const id of ids) assert.match(id, /^opencode-[0-9a-f-]+$/);
  assert.notEqual(buildTempPath("/tmp/a.json"), buildTempPath("/tmp/a.json"));
});

test("atomic writes stay parseable and leave no temp files", () => {
  const dir = tempDir();
  const file = path.join(dir, "agent.json");
  for (let i = 0; i < 5; i++) writeStatusFile(file, { value: i });
  assert.deepEqual(JSON.parse(fs.readFileSync(file)), { value: 4 });
  assert.deepEqual(fs.readdirSync(dir), ["agent.json"]);
});

test("tmux metadata requires valid socket and pane pair", () => {
  assert.deepEqual(parseTmuxEnvironment({ TMUX: "/tmp/a,b,12,3", TMUX_PANE: "%4" }), { tmux_socket: "/tmp/a,b", tmux_pane: "%4" });
  assert.equal(parseTmuxEnvironment({ TMUX: "/tmp/a,12,3", TMUX_PANE: "4" }), undefined);
  assert.equal(parseTmuxEnvironment({ TMUX: "/tmp/a,no,3", TMUX_PANE: "%4" }), undefined);
});

test("server part is a stub so OpenCode loads the TUI part", () => {
  assert.equal(plugin.id, "mux15");
  assert.equal(typeof plugin.setup, "function");
  assert.equal(HEARTBEAT_INTERVAL_MS, 20_000);
});

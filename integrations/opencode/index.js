import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export const SCHEMA_VERSION = "mux15/v1alpha1";
export const HEARTBEAT_INTERVAL_MS = 20_000;

export function nowUtc() { return new Date().toISOString().replace(/\.\d{3}Z$/, "Z"); }

function expandHome(value, homeDir) {
  if (value === "~") return homeDir;
  return value.startsWith("~/") ? path.join(homeDir, value.slice(2)) : value;
}

export function getStatusDir(env = process.env, homeDir = os.homedir()) {
  if (env.MUX15_AGENTS_DIR) return path.resolve(expandHome(env.MUX15_AGENTS_DIR, homeDir));
  if (env.XDG_STATE_HOME) return path.resolve(expandHome(env.XDG_STATE_HOME, homeDir), "mux15", "agents");
  return path.resolve(homeDir, ".local", "state", "mux15", "agents");
}

export function sanitizeAgentId(value) {
  return String(value || "").trim().replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "") || "opencode";
}

export function createAgentId() { return `opencode-${crypto.randomUUID()}`; }
export function buildStatusPath(agentId, env = process.env, homeDir = os.homedir()) {
  return path.join(getStatusDir(env, homeDir), `${sanitizeAgentId(agentId)}.json`);
}
export function buildTempPath(filePath) {
  return path.join(path.dirname(filePath), `.${path.basename(filePath)}.${crypto.randomUUID()}.tmp`);
}

export function writeStatusFile(filePath, record) {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  const tempPath = buildTempPath(filePath);
  const fd = fs.openSync(tempPath, "wx", 0o600);
  try {
    try {
      fs.writeFileSync(fd, `${JSON.stringify(record, null, 2)}\n`);
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    fs.renameSync(tempPath, filePath);
  } catch (error) {
    fs.rmSync(tempPath, { force: true });
    throw error;
  }
}

export function parseTmuxEnvironment(env = process.env) {
  const match = String(env.TMUX || "").match(/^(.+),(\d+),(\d+)$/);
  if (!match || !/^%\d+$/.test(String(env.TMUX_PANE || ""))) return undefined;
  return { tmux_socket: match[1], tmux_pane: env.TMUX_PANE };
}

export function summarize(value, max = 120) {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  if (!text) return undefined;
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}
// ponytail: OpenCode 2 loads a package's TUI part only when its server part loads, so this stub must stay.
export default { id: "mux15", setup() {} };

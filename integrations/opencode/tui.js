import fs from "node:fs";
import path from "node:path";

import {
  HEARTBEAT_INTERVAL_MS,
  SCHEMA_VERSION,
  createAgentId,
  getStatusDir,
  nowUtc,
  parseTmuxEnvironment,
  summarize,
  writeStatusFile,
} from "./index.js";

const ROUTE_POLL_MS = 1_000;
const BLOCK_CLEARED = new Set(["form.replied", "form.cancelled", "permission.replied"]);

const formSummary = form => summarize(form.fields?.[0]?.description || form.title) || "Waiting for user input";

// One TUI process writes one record for the session on screen. New chats reuse it, so started_at survives /new.
function setup(ctx) {
  const agentId = createAgentId();
  const startedAt = nowUtc();
  const file = path.join(getStatusDir(), `${agentId}.json`);
  const workspace = path.resolve(ctx.location?.directory || process.cwd());
  const state = {};

  const flush = () => {
    const time = nowUtc();
    const record = {
      schema_version: SCHEMA_VERSION,
      agent_id: agentId,
      agent_name: "opencode",
      runtime: {
        lifecycle: "running",
        started_at: startedAt,
        updated_at: time,
        pid: process.pid,
        workspace,
        ...(state.lastActivity ? { last_activity_at: state.lastActivity } : {}),
      },
      x_meta: { opencode: { session_id: state.sessionID }, session: state.sessionID, ...parseTmuxEnvironment() },
    };
    if (state.goal) record.goal = state.goal;
    const summary = state.blocked || state.error || state.active;
    const taskState = state.blocked ? "input-required" : state.error ? "failed" : state.active ? "working" : undefined;
    // Keep status_timestamp while the state holds: mux15 derives the working duration from it.
    if (taskState !== state.taskState) Object.assign(state, { taskState, taskSince: time });
    if (taskState) record.task = { state: taskState, ...(summary ? { summary } : {}), status_timestamp: state.taskSince, context_id: state.sessionID };
    writeStatusFile(file, record);
  };

  const setGoal = summary => {
    if (summary && !state.goal) state.goal = { summary, updated_at: nowUtc(), source: "initial-prompt" };
  };

  const restoreGoal = async id => {
    try {
      // The synced cache holds only the newest page, so ask the server for the oldest prompt.
      const { data } = await ctx.client.message.list({ sessionID: id, order: "asc", type: "user", limit: 1 });
      if (state.sessionID !== id) return;
      const summary = summarize(data[0]?.text);
      // The earliest prompt replaces a follow-up enqueued while the sync was pending.
      if (!summary || summary === state.goal?.summary) return;
      state.goal = { summary, updated_at: nowUtc(), source: "initial-prompt" };
      flush();
    } catch {}
  };

  // Blocked state for the session and its subagents (family() includes the whole tree).
  // `resolved` drops an ID just replied to, in case the store hasn't removed it yet.
  const pendingBlock = (id, resolved) => {
    const sessions = [id, ...ctx.data.session.family(id).filter(s => s !== id && ctx.data.session.root(s) === id)];
    const pending = list => sessions.flatMap(s => list(s) ?? []).filter(x => x.id !== resolved);
    const form = pending(s => ctx.data.session.form.list(s))[0];
    if (form) return formSummary(form);
    if (pending(s => ctx.data.session.permission.list(s)).length) return "Waiting for permission";
  };

  const sync = () => {
    const route = ctx.ui.router.current();
    const id = route?.type === "session" ? route.sessionID : undefined;
    if (id === state.sessionID) return;
    for (const key of Object.keys(state)) delete state[key];
    if (!id) return flush();
    state.sessionID = id;
    if (ctx.data.session.status(id) === "running") state.active = "Working";
    state.blocked = pendingBlock(id);
    flush();
    void restoreGoal(id);
  };

  const onEvent = ({ details: e }) => {
    sync();
    const cur = state.sessionID;
    if (!cur) return;
    const sid = e.data?.sessionID ?? e.data?.form?.sessionID;
    const type = e.type;

    if (sid === cur && type.startsWith("session.")) {
      if (type === "session.inbox.enqueued") {
        if (e.data.item?.type !== "user") return;
        const text = summarize(e.data.item.payload?.text);
        setGoal(text);
        state.active = text || "Working";
        state.error = undefined;
        state.blocked = pendingBlock(cur);
        state.lastActivity = nowUtc();
      } else if (type === "session.execution.started" || type === "session.retry.scheduled"
        || type.startsWith("session.step.") || type.startsWith("session.tool.")) {
        state.active ||= "Working";
        state.error = undefined;
        state.lastActivity = nowUtc();
      } else if (type === "session.execution.succeeded" || type === "session.execution.interrupted") {
        state.active = state.error = undefined;
      } else if (type === "session.execution.failed") {
        state.error = summarize(e.data.error?.message) || "Session failed";
        state.active = undefined;
      } else return;
      flush();
      return;
    }

    if (!sid || ctx.data.session.root(sid) !== cur) return;
    if (type === "form.created") {
      state.blocked = formSummary(e.data.form);
    } else if (type === "permission.asked") state.blocked = "Waiting for permission";
    // form.replied/cancelled carry `id`; permission.replied carries `requestID`.
    else if (BLOCK_CLEARED.has(type)) state.blocked = pendingBlock(cur, e.data.id ?? e.data.requestID);
    else return;
    flush();
  };

  flush();
  sync();
  const unlisten = ctx.data.listen(onEvent);
  const heartbeat = setInterval(flush, HEARTBEAT_INTERVAL_MS);
  const poll = setInterval(sync, ROUTE_POLL_MS);
  heartbeat.unref?.();
  poll.unref?.();
  const cleanup = () => {
    unlisten?.();
    clearInterval(heartbeat);
    clearInterval(poll);
    process.removeListener("exit", cleanup);
    delete state.sessionID;
    fs.rmSync(file, { force: true });
  };
  process.once("exit", cleanup);
  return cleanup;
}

export default { id: "mux15.tui", setup };

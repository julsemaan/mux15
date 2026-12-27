// Scripted "demo/scripted" model for the demo recording. DEMO_AGENT picks the script.
// Load after the mux15 extension: before_agent_start must set "working" before the bridge clears.
import { existsSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import { fauxAssistantMessage, fauxProvider, fauxText, fauxToolCall } from "@earendil-works/pi-ai";

const ASK_FILE = "/tmp/demo/ask";
const QUESTION = "Migration 0042 is ready. Run it against staging?";

const say = (text) => fauxAssistantMessage(text);
const run = (text, command) =>
  fauxAssistantMessage([fauxText(text), fauxToolCall("bash", { command })], { stopReason: "toolUse" });

// One entry per assistant turn. The last command of each script outlasts the video,
// so the agent stays "working" and never rings a bell.
const AGENTS = {
  api: {
    goal: "Rate-limit the public API",
    turns: [
      () => run("I'll start with the current limiter.", "cat src/ratelimit.py"),
      () => run("The limiter uses a fixed window, so bursts at the edge get through. I'll measure it under load before changing it.", "make load-test"),
    ],
  },
  web: {
    goal: "Add currency to orders",
    turns: [
      () => run("I'll check the migration first.", "cat src/0042_currency.sql"),
      async () => {
        while (!existsSync(ASK_FILE)) await sleep(50);
        return say(`The column is nullable, so the table stays online during the backfill.\n\n**${QUESTION}**`);
      },
      () => run("Running it on staging now.", "make migrate"),
    ],
  },
  infra: {
    goal: "Upgrade the node pool to 1.34",
    turns: [
      () => run("I'll read the node pool config.", "cat src/cluster.yaml"),
      () => run("12 nodes to upgrade. I'll drain them one at a time.", "make rollout"),
    ],
  },
};

const textOf = (message) =>
  typeof message.content === "string" ? message.content : message.content.map((block) => block.text ?? "").join("");

export default function demoProvider(pi) {
  const agent = AGENTS[process.env.DEMO_AGENT ?? "api"];
  const faux = fauxProvider({
    provider: "demo",
    models: [{ id: "scripted", name: "scripted" }],
    tokensPerSecond: 60,
  });
  const reply = ({ messages }) => {
    // The mux15 extension asks the session model for a goal summary.
    if (textOf(messages.at(-1)).startsWith("One-line summary of the user's request:")) return say(agent.goal);
    return agent.turns[messages.filter((message) => message.role === "assistant").length]();
  };
  faux.setResponses(Array(20).fill(reply));
  pi.registerProvider(faux.provider);

  // Only web ever ends a turn, and only to ask its question.
  pi.on("agent_end", () => {
    pi.events.emit("mux15:profile", { task: { state: "input-required", summary: QUESTION } });
  });
  pi.on("before_agent_start", () => {
    pi.events.emit("mux15:profile", undefined);
  });
}

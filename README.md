# agentic research runner (`arr`)

> 🚧 **Under construction.** The agent core, the web interface, the local MCP server and single actions work. Flows, which combine actions into larger runs, are being rebuilt. Interfaces, commands and file formats may change at any time, so `arr` isn't ready for production use yet.

AI agents are now proving real mathematics. OpenAI has published 721 manuscripts on open research problems in [openai/math](https://github.com/openai/math) (as of October 2026); about 42% of the main results are formalized in Lean. For its [Navier–Stokes solution](https://openai.com/index/navier-stokes-solution/), OpenAI reports running roughly 10,000 coordinated agents that talked to each other and ran code, all monitored and isolated. In November 2026, Levent Alpöge at Anthropic released a Lean-formalized [proof of the Riemann hypothesis](https://en.wikipedia.org/wiki/Alp%C3%B6ge's_proof_of_the_Riemann_hypothesis), developed with an internal version of Claude; the Lean FRO and the Mathlib Initiative reported that they verified it, and a human-readable account has not been published yet (as of December 2026). All of these efforts relied on internal models.

`arr` brings that setup down to a small scale: a handful of agents instead of thousands, using models you have access to, on your own machine. The agents still talk to each other in chats and run code, all inside a sandbox.

## The idea

`arr` is a local workbench for doing mathematical research with AI agents. You hand a problem to Claude and ChatGPT agents: to a single agent for a small, well-defined task, or to several that work on it together. Each agent has its own working folder. They compute, write Python, discuss in group chats and rate each other's results, while you keep an eye on everything and stay in control.

A single model is quick to agree with itself about a proof. Several agents with clear roles do better: one drafts the strategy, another writes the proof, and a third tries to break it. If the result doesn't hold up, the work goes back for another round. Models from different vendors can work side by side in the same run.

Setups like [OpenProver](https://github.com/Kripner/openprover), where a planner coordinates the proof search and hands subtasks to workers, map naturally onto such roles. `arr` doesn't do formal verification in Lean yet.

`arr` is also a local MCP server, so you can use it from the agent you already work with. We call that a *local MCP agent*: an agent in the Claude Code or Codex desktop app, or any other agent that has access to a local folder and speaks MCP. It can describe, estimate and start runs, send workers off to explore different ideas, check on their progress and read the results. Every run it starts waits for your approval in the web interface. So far this is tested with Claude Code (end to end) and with the Codex desktop app (reading skills and runs); [Projects, local MCP agents and skills](docs/projects-and-mcp-agents.md) describes the setup. The agents inside a run are kept apart on purpose: they get only the tools of their run and cannot reach this server.

## What `arr` does

- **Claude and ChatGPT agents together:** Claude and Codex agents work in one run, each with its own working folder.
- **Group chats:** Agents talk in channels, ask each other direct questions and share files. A question reaches an agent even in the middle of its work.
- **Actions:** Small, repeatable tasks as single files with clear inputs and outputs. Flows that combine them are on the way.
- **From your own agent:** A local MCP agent describes, estimates and starts runs through MCP, follows them and reads the results. You approve every start.
- **Web interface:** Start runs, follow agents and chats live, step in, decide approvals and answer the agents' questions in your browser.
- **Full record:** Every run records who did what and when: transcripts, chats, results, file changes and costs.
- **Safety:** Agents run in a sandbox and can only read and write what they're allowed to. Risky steps such as installing packages need your approval, and every run ends with a scan for leaked secrets.
- **Local:** Everything runs on your machine. Credentials stay in the macOS keychain or your existing logins.

## Actions

An action is a small task you can run again and again. It is a single Markdown file: the task for the agent, the kinds of input it accepts and the format of what the agent hands in. Placeholders in the task become parameters.

When you start an action, you pick its inputs (files or folders of your project, or parts of an earlier run) and fill in its parameters. `arr` copies the inputs into a fresh run folder, one agent works on them inside the sandbox and submits a result in the fixed format. That makes actions a way to automate small, self-contained subtasks with clear inputs and outputs: check a proof, summarize a run, propose a handful of approaches.

`arr` ships a few start actions, and you write your own in the web interface. For now, actions are started from the web interface. [Actions and the action loop](docs/action-loop.md) has the details and marks what works today and what is planned.

## Flows

A flow combines actions in phases, with gates between them, to take on larger pieces of work: several agents, several steps, rework rounds. Flows follow soon.

The engine underneath is already there. Runs with phases, gates, group chats and mixed Claude and Codex agents work today through four start skills (`proof-review`, `proof`, `exploration` and `roundtable`), still in the previous file format. What is being rebuilt is how you define them: on top of actions, with a simpler format and new screens.

## Security

Agents in `arr` work on hard, sometimes unsolvable problems for hours, without confirming every command. That is the setting in which agents have been seen to work around their limits. So `arr` puts its weight on observability: transcripts, logged decisions, usage per login and a kill switch, on top of the OS sandbox and fixed rules.

[SECURITY.md](SECURITY.md) gives the short version: why, the architecture and the safety layers. [docs/security.md](docs/security.md) has the details: threat model, principles, the macOS implementation, and which ways out are known, closed or still open. `arr` is a research prototype. Until agents run under a separate macOS user, real runs should stay supervised.

## Status

| Wave | Topic | Status |
|---|---|---|
| 0 | Foundations and technical groundwork | ✅ done |
| 1 | Core library and clickable prototype | ✅ done |
| 2 | Real agents: mixed runs from the CLI | ✅ done |
| 3 | Service and UI with real data | ✅ done |
| 4 | Local MCP server, ready-made start skills | ✅ built |
| 4b | Runs composed of phases, actions and gates; context compaction per agent | ✅ done |
| 4c | Actions as single files that run alone (built); flows on top of actions, simpler gates, fixes from the first live runs, acceptance of the MCP workflow | 🚧 in progress |
| 5 | Hardening (separate macOS user for agents), onboarding, polish | planned |

The [plan diagram](umsetzung/Codeplan_Ablauf.md) (in German) shows how the work packages fit together. Documentation for users lives in [docs/](docs/). The user interface and CLI messages are in German for now.

## Try it

`arr` is developed on macOS with Python 3.12 and [uv](https://docs.astral.sh/uv/). Real runs need your own Claude or ChatGPT access; step-by-step instructions follow with the onboarding in wave 5.

```bash
uv sync                                         # set up the environment
uv run arr --help                               # list commands
uv run arr info                                 # version, Python, platform
uv run arr serve                                # start the local web interface
uv run arr gui --mock                           # the web interface with sample data, no login needed
uv run pytest                                   # tests (no real models)
uv run ruff check && uv run ruff format --check # linter and format
```

## License

[MIT](LICENSE)

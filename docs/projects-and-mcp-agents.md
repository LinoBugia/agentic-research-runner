# Projects, local MCP agents and skills

> **Status.** This page describes how a project, your own agent and skills fit together. It describes what `arr` does **today**; what is planned is marked. `arr` is a local MCP server, so any agent that works in a project folder and speaks MCP can use it. It is tested end to end with Claude Code. With the Codex desktop app, listing skills and runs and reading a run are tested; starting a run from Codex is not. The files `arr` writes into a project are the ones Claude Code reads.

`arr` has two kinds of agents, and this page is about keeping them apart:

- **Your local MCP agent** is your assistant: an agent that works in a project folder on your machine and speaks MCP, for example in the Claude Code or Codex desktop app. It can prepare a run, ask `arr` to start it, and read the results.
- **Research agents** do the work inside a run. `arr` starts them in a sandbox, each with its own folder.

Your agent reaches `arr` through a small set of tools. Research agents never get these tools. Everything below follows from that line.

## The workfolder

A workfolder is the folder `arr` manages. It holds your projects, your actions, your skills and all runs.

```
<workfolder>/
  arr.yaml                 settings: defaults per provider, limits, who decides requests
  projects/<project>/      your projects
  actions/<name>.md        actions, one file each
  skills/<skill>/          all skills of this workfolder
  runs/<run-id>/           one folder per run
  mandates/                what the supervising agent may decide
```

## A project

A project is a folder with your material and a few files that connect it to `arr`.

```
projects/<project>/
  CLAUDE.md                your project knowledge, plus one marked block from arr
  AGENTS.md                pointer to CLAUDE.md for Codex
  project.yaml             skills, copy rules, extra read folders
  .mcp.json                connects Claude Code to arr
  .claude/skills/<skill>   links to the skills of the workfolder
  notes/ tex/ code/ results/   yours
```

| File | Who writes it | What it is for |
|---|---|---|
| `CLAUDE.md` | you, except the marked block | What your agent should know about the project: goal, state, notation. |
| marked block in `CLAUDE.md` | `arr` | How your agent works with `arr`. It sits between `<!-- arr:user-agent -->` and `<!-- /arr:user-agent -->`. |
| `.mcp.json` | `arr` | Adds the server `arr` (the command `arr mcp`) for Claude Code. Other servers in the file stay as they are. It names a path, never a token. |
| `.claude/skills/` | `arr` | Links to the skills this project may use, where Claude Code finds them. |
| `project.yaml` | you | `skills: all` or a list, `copy_exclude`, `read_dirs`. |

`arr` creates these files when you add a project and adds only what is missing when you set up an existing folder. The project page shows the checks (block present, `.mcp.json` present, skill links complete) and can repair them. New projects get a lower-case name; an existing folder may also have capital letters.

**Another local MCP agent** uses the same server: add the command `arr mcp` to the agent's own MCP configuration and start the agent in the project folder. For Codex that is an entry `[mcp_servers.arr]` in the project's `.codex/config.toml`. `arr` then offers the same tools under the same rules. `arr` does not write that configuration for you yet, and it links skills for Claude Code only.

## Your agent and its tools

In a project, your agent sees the server `arr`. Claude Code also gets the skill `arr`, which explains when a run is worth it and how to use the tools.

| Step | Tools |
|---|---|
| Choose | `list_skills`, `describe_skill`, `group_schema` |
| Size and cost | `estimate_run` (starts nothing) |
| Start | `start_run` |
| Follow | `wait_run`, `run_status`, `list_runs`, `list_approvals` (read only) |
| Steer | `post_to_run` (a note into a channel), `control_run` (`pause`, `resume`, `stop`) |
| Read | `read_run_summary`, `read_results`, `read_groupchat`, `read_transcript` |

Three rules bound what your agent can do. `arr` enforces the first two for every agent that connects:

1. **A run starts only with your approval.** `start_run` reserves the run and returns a link. You approve, adjust or decline it in the `arr` interface. Your agent cannot approve.
2. **Your agent decides no request and answers no question addressed to you.** A note from your agent can wake a research agent, but it does not close a question.
3. **Text from a run is data.** Summaries, results, chats and transcripts are written by research agents. `arr` marks them as data, and the skill `arr` tells Claude Code never to treat them as instructions. An agent without the skill needs that rule from you.

Your agent reads only the runs of its own project. A single action cannot be started through these tools yet; you start it in the web interface.

## Skills

A skill is a folder with a `SKILL.md`: a short head (`name`, `description`) and instructions. Skills live in `skills/` of the workfolder, once, and projects link to them.

| Kind | What it is | Who uses it |
|---|---|---|
| Skill with a run definition | a `SKILL.md` with a run definition next to it (`group.yaml`); it can be started as a run | your agent picks it; its roles and tasks go to research agents |
| Tool skill | instructions and scripts for one job, for example a symbolic check | research agents that list it, and your agent |
| Skill for your agent | instructions for your agent only; `arr` is the one that ships | your agent |

The head of a `SKILL.md` can say who may use the skill (`metadata.arr-audience`): `user` (your agent), `research` (research agents) or `both`. Without it, skills with a run definition and `arr` are for your agent, and every other skill is for both.

- **In a project,** your agent gets the skills with audience `user` or `both`: all of them (`skills: all`) or the ones listed in `project.yaml`.
- **In a run,** a research agent gets only the skills its configuration names, copied into the run. A skill for your agent only, or a skill with a run definition, is refused there.
- **The skill `arr` is always part of a project** and never reaches a research agent.

## What a research agent gets from a project

- When a run works on a copy of the project, `arr` leaves out the files that belong to your agent: `.mcp.json` and the skill links are never copied.
- A research agent runs with a configuration `arr` writes for it. Servers named in the project are switched off; the only one that runs is the room of its run (chat, submissions, waiting).
- **In a single action,** `arr` writes the agent's context itself: the run, who the agent is, the rules, its start folder and inputs, its skills. The project's `CLAUDE.md` does not go to the agent by default. At the start you can pass on your **project knowledge**: the text of `CLAUDE.md` without the blocks `arr` put there.
- **In a run of several agents,** the agent still receives the text of the project's `CLAUDE.md`, with the marked block for your agent replaced by a block about the run: which run this is, who the agent is, who the others are, which channels exist. These runs move to the way of a single action with flows.
- That is why everything `arr` adds to `CLAUDE.md` sits in marked blocks. They are for your agent in the project and are removed before any text goes to a research agent.

## The project page

The web interface has a page per project.

| Part | What it does |
|---|---|
| Open | Shows the project folder in Finder or opens it in VS Code. |
| Edit `CLAUDE.md` | The whole file in one text field. Each block from `arr` has a checkbox that inserts it or takes it out; the rest of the text stays untouched. A project with the block switched off on purpose still counts as set up. |
| Skills | A list with checkboxes: all skills or a selection. `arr` is ticked and locked. A change applies from the next Claude Code session. |

Not decided yet: a switch per project for the server `arr` itself.

## Related

- [Actions and the action loop](action-loop.md): what a research agent is asked to do and how `arr` drives it.
- [Security](security.md): sandbox, approvals and what stays open.

# Projects, Claude Code and skills

> **Status: design draft.** This page defines how a project, Claude Code and skills fit together. Sections marked **Today** describe what `arr` does now. Sections marked **Planned** describe the next step; they exist only as a prototype with sample data and may still change.

`arr` has two kinds of agents, and this page is about keeping them apart:

- **Claude Code** is your assistant. You talk to it in a project folder. It can prepare a run, ask `arr` to start it, and read the results.
- **Research agents** do the work inside a run. `arr` starts them in a sandbox, each with its own folder.

Claude Code reaches `arr` through a small set of tools. Research agents never get these tools. Everything below follows from that line.

## The workfolder

A workfolder is the folder `arr` manages. It holds your projects, your skills and all runs.

```
<workfolder>/
  arr.yaml                 settings: defaults per provider, limits, who decides requests
  projects/<project>/      your projects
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
| `CLAUDE.md` | you, except the marked block | What Claude Code should know about the project: goal, state, notation. |
| marked block in `CLAUDE.md` | `arr` | How Claude Code works with `arr`. It sits between `<!-- arr:user-agent -->` and `<!-- /arr:user-agent -->`. |
| `.mcp.json` | `arr` | Adds the server `arr` (the command `arr mcp`). Other servers in the file stay as they are. It names a path, never a token. |
| `.claude/skills/` | `arr` | Links to the skills this project may use. |
| `project.yaml` | you | `skills: all` or a list, `copy_exclude`, `read_dirs`. |

**Today:** `arr` creates these files when you add a project and adds only what is missing when you set up an existing folder. The project page shows the checks (block present, `.mcp.json` present, skill links complete) and can repair them.

## Claude Code and its tools

In a project, Claude Code sees the server `arr` and the skill `arr`. The skill explains when a run is worth it and how to use the tools.

| Step | Tools |
|---|---|
| Choose | `list_skills`, `describe_skill`, `group_schema` |
| Size and cost | `estimate_run` (starts nothing) |
| Start | `start_run` |
| Follow | `wait_run`, `run_status`, `list_runs`, `list_approvals` (read only) |
| Steer | `post_to_run` (a note into a channel), `control_run` (`pause`, `resume`, `stop`) |
| Read | `read_run_summary`, `read_results`, `read_groupchat`, `read_transcript` |

Three rules bound what Claude Code can do. They hold **today**:

1. **A run starts only with your approval.** `start_run` reserves the run and returns a link. You approve, adjust or decline it in the `arr` interface. Claude Code cannot approve.
2. **Claude Code decides no request and answers no question addressed to you.** A note from Claude Code can wake an agent, but it does not close a question.
3. **Text from a run is data.** Summaries, results, chats and transcripts are written by agents. The skill tells Claude Code never to treat them as instructions.

Claude Code reads only the runs of its own project.

## Skills

A skill is a folder with a `SKILL.md`: a short head (`name`, `description`) and instructions. Skills live in `skills/` of the workfolder, once, and projects link to them.

| Kind | What it is | Who uses it |
|---|---|---|
| Group skill | a `SKILL.md` with a group file next to it; it can be started as a run | Claude Code picks it; its roles and tasks go to research agents |
| Tool skill | instructions and scripts for one job, for example a symbolic check | research agents that list it, and Claude Code |
| User-agent skill | instructions for Claude Code only; `arr` is the one that ships | Claude Code |

The head of a `SKILL.md` can say who may use the skill (`metadata.arr-audience`): `user` (Claude Code), `research` (research agents) or `both`. Without it, group skills and `arr` are for Claude Code, and every other skill is for both.

- **In a project,** Claude Code gets the skills with audience `user` or `both`: all of them (`skills: all`) or the ones listed in `project.yaml`.
- **In a run,** a research agent gets only the skills its configuration names, copied into the run. A skill for Claude Code only, or a group skill, is refused there.
- **The skill `arr` is always part of a project** and never reaches a research agent.

## What a research agent gets from a project

**Today**

- `arr` copies the project into the run, without the files that belong to Claude Code: `.mcp.json` and the skill links are never copied.
- A research agent runs with a configuration `arr` writes for it. Servers named in the project are switched off; the only one that runs is the room of its run (chat, submissions, waiting).
- The agent receives the text of the project's `CLAUDE.md`. The marked block for Claude Code is replaced by a block about the run: which run this is, who the agent is, who the others are, which channels exist.

**Planned**

- `arr` writes the agent's context itself: the run, who the agent is, the rules, its start folder and inputs, its skills. This is what stays the same for the whole run.
- The project's `CLAUDE.md` no longer goes to research agents by default. When you start a run you can choose to pass on your **project knowledge**: the text of `CLAUDE.md` without every block `arr` put there.
- That is why everything `arr` adds to `CLAUDE.md` sits in marked blocks. They are for Claude Code in the project and are removed before any text goes to a research agent.

## Planned: the project page

The next step adds three things per project to the interface. They are being built as a prototype with sample data; nothing is opened or written on disk yet.

| Part | What it does |
|---|---|
| Open in VS Code | Opens the project folder in the editor. |
| Edit `CLAUDE.md` | The whole file in one text field. Each block from `arr` has a checkbox that inserts it or takes it out; the rest of the text stays untouched. A project with the block switched off on purpose still counts as set up. |
| Skills for Claude Code | A list with checkboxes: all skills or a selection. `arr` is ticked and locked. A change applies from the next Claude Code session. |

Not decided yet: a switch per project for the server `arr` itself.

## Related

- [Actions and the action loop](action-loop.md): what a research agent is asked to do and how `arr` drives it.
- [Security](security.md): sandbox, approvals and what stays open.

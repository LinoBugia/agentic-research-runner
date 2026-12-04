# Actions and the action loop

> **Status.** This page defines what an action is, how a single action is started as a run, and how `arr` drives an agent through it. The action file with its parameters, the start of a single action, the input kinds and the loop **work today**. Flows, which connect several actions, are **planned** and get their own page.

An **action** is the smallest unit of work in `arr`: one agent gets one task and hands in one submission. Everything larger is built from actions.

## What an action is

| Part | What it is | Example |
|---|---|---|
| **Task** | what the agent is asked to do | "Check the proof step by step. Write down every gap as an objection." |
| **Submission** | what the agent hands in at the end, in a format `arr` checks | a `review`: a verdict and a list of objections |
| **Input kinds** | what the action accepts as material | a file from the project, a submission of an earlier run |
| **Parameters** | values you fill in at the start; the task names them as placeholders | how many approaches to propose |

An action also has a name, a one-line description for you, the number of turns it may take, and the names of the skills it needs. It does not say which model runs it or where; that is chosen at the start.

An action is a file of its own, and it can run alone. Inside a run of several agents an action is still an entry in a phase, with its task in a separate text file. Flows will use action files there too.

## The action file

One action is one Markdown file with a short head. The head describes the action; the text below it is the task.

```markdown
---
name: check-proof
description: Check a proof independently and hand in a review
submission: { format: review }
inputs: [file, submission]
skills: [sympy-check]
turns: 1
---
Check the newest version of the proof step by step. …
```

| Key | Meaning | Values |
|---|---|---|
| `name` | name of the action, also the file name | lower-case letters, digits, `-` |
| `description` | one line for you; the agent does not see it | text |
| `submission.format` | the format of the submission (required) | `text`, `artifact`, `review`, `rating`, `list`, `decision` |
| `submission.name` | optional; submissions under the same name are versions of one thing | text |
| `submission.choices` | the options, only for `decision` | list |
| `inputs` | the input kinds the action accepts; may be empty | see "Inputs" |
| `skills` | names of tool skills; the skills themselves live in the workfolder | list, may be empty |
| `turns` | how many turns `arr` gives the action before it asks for the submission | 1 to 20, default 3 |
| `params` | optional details for the parameters of the action | see "Parameters" |

Actions live in the folder `actions/` of the workfolder, one file each. `arr` ships a few start actions. They are copied into the workfolder on request and never overwrite a file that is already there. In the interface the whole file is edited in one text field, with the check right below it. A file with an error can be saved but not started.

Why Markdown with a head and not plain YAML: most of an action is text for the model, and `arr` already reads and checks skill files of the same shape.

### Parameters

A placeholder in the task is a parameter of the action. The start asks for its value.

```markdown
---
name: ideas
description: Propose several different approaches to a question
submission: { format: list }
inputs: []
skills: []
turns: 1
params:
  n: { default: 5, min: 1, max: 10, doc: "How many approaches" }
---
Propose {{n}} different approaches to the question in the addition. …
```

- A placeholder is `{{name}}`; blanks inside the braces are allowed. A name is made of lower-case letters, digits and `_`, starts with a letter and has at most 32 characters. Every name in the task is a parameter, with or without an entry in the head. An action has at most 20 parameters.
- The head key `params` is optional. Per parameter it can give a `default`, the limits `min` and `max`, and a line of help, `doc`. An entry whose name does not appear in the task is reported as a hint and is not a parameter.
- A parameter with a numeric default or with limits is a number; any other is text. If the default and the limits are all whole numbers, the value must be whole too. A parameter without a default must be filled in at the start.
- Numbers are finite and at most 10^15 in absolute value. A comma is read as a decimal comma: `2,5` means 2.5.
- A text value is a single line of at most 2,000 characters without control characters.
- Anything else in double braces stays text, so a formula like `e^{{a+b}}` is left alone. A single name in double braces is always a placeholder, also in a formula such as `e^{{x}}` or inside a code block; there is no way yet to write it literally.
- `{{ params.n }}` is the spelling of run files. In an action it stays text, and the check tells you to write `{{n}}`.
- The values are put into the task once, before the run starts, and only into the task of the action: not into the addition and not into the list of inputs. A value that itself contains `{{x}}` stays as it is. The run keeps the values, the unchanged action file and the task as the agent got it.

## Starting an action

A single action can be started as a run with one agent, from the web interface. The action gives the task and the submission; the start decides the rest.

| Group | Parameter | Default |
|---|---|---|
| **What runs** | action | – |
| | project | – |
| | name of the run | optional |
| | addition to the task | optional; without it the action runs with its own task only |
| | parameters of the action | the defaults from the action file; a parameter without a default must be filled in |
| **With what** | inputs | none; only kinds the action accepts |
| | start folder | `empty`; or `project` (a copy of the project) |
| | extra read folders | none |
| | project knowledge | off; on passes the text of the project's `CLAUDE.md` without the blocks `arr` put there |
| **Who** | provider, model, login profile, effort | from the settings of the workfolder |
| | skills | the ones the action names; more can be added |
| | tools | terminal on, web off |
| | automatic compaction | at 60 % of the context |
| **Limits** | run time | 2 h |
| | turns per agent | 40 |
| | budget | 20 $ |
| | who decides requests, and how long a request waits | from the settings; 20 min |

The start has two steps. The first checks everything and shows what would run: the task as the agent will get it, each input with its origin and its target folder, the agent and the limits. Only the second starts exactly that. Any change in the form discards the preview.

For now only you start a single action, in the web interface. It cannot be started through MCP or from a run file.

The role of an agent, several agents, a shared folder, channels and gates are not part of a single start. They come with flows.

## Inputs

An input points to something that is already stored. At the start `arr` **copies** it into the agent's start folder. The agent gets no new read access; the walls between agents and between runs stay where they are.

| Family | Kind | You choose | `arr` copies |
|---|---|---|---|
| Project | `file` | one or more files | the files |
| Project | `folder` | a folder | the folder |
| Run | `run` | a whole run | its task, its summary, all submissions, all channels as text |
| Run | `phase` | one phase of a run | the submissions of that phase and its task |
| Run | `submission` | one submission, also a named version | summary, text, fields, files |
| Run | `channel` | one channel | the conversation as text, with attachments |
| Run | `transcript` | the transcript of one agent | the readable version |

- Everything from a run has one address: first the run, then the part.
- Only a finished run of the same project can be a source, and only once its scan for leaked secrets is on record. A part in which the scan found something, or which holds a file the scan could not read, is locked.
- A whole run comes without transcripts unless you add them.
- The copies sit in their own folder inside the start folder, one subfolder per input. The task names each input with its kind, origin and path.
- Links and special files are not copied, and there are limits on the number and size of inputs. The preview lists what was left out.
- The project's own `CLAUDE.md` is not an input. Its text reaches the agent only through *project knowledge*.
- Text from a run was written by agents. The task marks inputs as material, not as instructions.

## What the agent sees

For a single action the agent gets two parts. The rules of `arr` come as the system prompt.

| Part | Content | When |
|---|---|---|
| **Context** (written by `arr`) | what does not change during the run: the run, who the agent is, the start folder and its inputs, the skills; if chosen, the project knowledge | once, when a session starts |
| **Assignment** | the task from the action file with its parameters filled in, the optional addition from the start, the list of inputs, the expected submission | for every action |

The agent can read its current assignment again at any time (`get_assignment`).

Runs of several agents still work the older way for now: the context carries the text of the project's `CLAUDE.md` and a block about the run, and every assignment also carries the research question of the run and a package of inputs from earlier phases. They move to the two parts above with flows.

## The loop

This is how `arr` takes one agent through one action. It works this way **today** and does not change.

1. **Build the assignment:** the task, the expected submission, the inputs and, on a repeat, the feedback. If the agent has done an action before, `arr` first applies the transition its phase asks for: keep the session, start a new one or compact it, and keep the folder or start with a fresh one.
2. **Turn 1** starts with the whole assignment.
3. **After every turn** `arr` looks for a new submission of this action. If there is one, the action is done.
4. **No submission yet:** if the agent asked to wait (`wait_until`: a deadline, a file, another agent's submission, a message), `arr` waits for that. Then the next turn starts: "Continue your action, turn n of N."
5. **After `turns` turns** `arr` asks once for the submission. If none comes, the action counts as `not_solved`.
6. A turn that hits a limit of the run ends the action at once. So does a stop.

### How a submission is recognised

The agent hands in through a tool (`submit`). `arr` checks the fields in the same call. If they do not fit the format, the agent gets the error back in the same turn and corrects it. A submission that is stored therefore always has valid fields. The check is about form, not quality: "not solved", with a reason, is a valid submission.

Every submission has the same head:

| Field | Content |
|---|---|
| `status` | `done` or `not_solved` |
| `summary` | one to three sentences, used in overviews and as the default input of later steps |
| `body`, `files` | the content: text, files from the agent's folder, or both |
| `note_next` | optional note to the agent's future self, used when its context is compacted |

The format adds its own fields:

| Format | Extra fields | Used for |
|---|---|---|
| `text` | – | notes, summaries |
| `artifact` | none, but `files` are required | a proof, a script, a data set |
| `review` | `verdict` (`accept`, `minor`, `major`, `reject`), `objections` | judging |
| `rating` | `score`, `criteria`, `comment` | rating, ranking |
| `list` | `items` | a list of ideas |
| `decision` | `choice` from the options the action names | branching |

### Where it is stored

Each run has its own folder and its own copy of everything it uses, so a later change in the workfolder never changes an old run.

```
runs/<run-id>/
  task.md                      the task of the run; for a single action the assignment
  action/<name>.md             the action file as it was at the start (single action)
  inputs/                      the copies of the inputs and their list (single action)
  skills/                      copies of the skills the run uses
  agents/<id>/work/            the agent's folder
  agents/<id>/transcript.md    what the agent did
  groupchats/<channel>.md      the channels
  output/submissions/<nr>-<phase>-<agent>/    one folder per submission
  output/<name>/v<n>/          named submissions as versions, with a diff from the second on
```

## Open points

- How a flow sets the parameters of its actions.
- A way to write a literal `{{n}}` in a task.
- Starting a single action through MCP.
- The headings inside an assignment; today they still name a phase and a pass.
- A third start folder besides `empty` and `project`.
- Accepting an agent's changes back into the project, and choosing what a run keeps. This is planned as a later step.

## Related

- [Projects, Claude Code and skills](projects-and-claude-code.md): what a project is and what a local MCP agent such as Claude Code may do.
- [Security](security.md): sandbox, approvals and what stays open.

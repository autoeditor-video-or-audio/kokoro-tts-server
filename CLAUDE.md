<!-- OPENSPEC:START -->
# OpenSpec Instructions

These instructions are for AI assistants working in this project.

Always open `@/openspec/AGENTS.md` when the request:
- Mentions planning or proposals (words like proposal, spec, change, plan)
- Introduces new capabilities, breaking changes, architecture shifts, or big performance/security work
- Sounds ambiguous and you need the authoritative spec before coding

Use `@/openspec/AGENTS.md` to learn:
- How to create and apply change proposals
- Spec format and conventions
- Project structure and guidelines

Keep this managed block so 'openspec update' can refresh the instructions.

<!-- OPENSPEC:END -->

# Contra

Contra, also called "Agente Frio", is the `devils-advocate` agent of the `ai-skills-workflow` plugin: a
cold reader who gets only the request and the delivery, and asks whether one answers the other. In this
project, call it before the user sees:

- a recommendation, or a choice between options, that changes the project;
- a proposal to operate a server in use: a version swap, another number of instances, a rollback, or
  the removal of images or volumes;
- a backlog item, a plan or the result of a change, whatever its size.

When the user orders such an operation directly, call Contra before running it, and also before handing
over the commands for the user to run. With no question left open, go on. With one open, show it and
wait for the user's word.

Do not call it for a question, a lookup, a status, or any other command that leaves nothing to decide.
When a server is down, do not wait for Contra to bring it back: call it on the result. That skips only
Contra, never an approval the user has to give.

How to call it, and what to do with each question, is `references/devils-advocate.md` of the
`execute-backlog` skill, with two differences here:

- its exemptions for the smallest size, for the `local` check level and for an analysis the user did
  not ask to be deep do not apply;
- an operation is one call, as a `plan`: the commands, what stops meanwhile and how to go back.

Contra advises and the user decides. The user turns it off for a request by saying so. Without the
plugin, go on and say that Contra was not called.

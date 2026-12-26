# Plan: per-board guidance and skills

Status: research only, nothing is built. Read on 2026-12-26 from Hermes main `e690392011af`; not run.

## Idea

A board already decides which memory its workers use. It could also decide how they work:

1. **Rules:** text that every worker on the board gets, such as house style, limits, or who to ask.
2. **Skills:** a set of skills that only this board's workers see.

## Why it looks feasible

Both have a public Hermes API, in the current plugin API and in the new Python SDK:

| Feature | Current API | SDK |
|---|---|---|
| Rules | `ctx.register_system_prompt_section(id, content, position, max_chars)` | `plugin.system_prompt_section` |
| Skills | `ctx.register_skill(name, path, description)` | `plugin.skill` |

Hermes runs each card in its own worker process with `HERMES_KANBAN_BOARD` set before plugins load. So `register()` can add
only that board's rules and skills, as it already does for the memory bank. Chats and other boards are unaffected.

Neither feature depends on the memory system.

## Sketch

```
<kanban home>/plugin-data/<plugin>/boards/<board>/
    rules.md
    skills/<skill>/SKILL.md
```

- Shared by every profile on the machine, like the present mapping.
- Commands: show, edit and check a board's rules and skills.
- `check` reports an empty or oversized rules file and a skill without a valid `SKILL.md`.

## Limits to design for

- Rules are fixed when a card's session starts. A change applies to the next card.
- All plugin sections share one size limit in Hermes. Over it, the text is replaced by a pointer to a file.
- Registered skills are offered to the agent, not forced. A card can force skills through its own `skills` field; setting that
  from the board needs a separate look.
- Skills registered by a plugin are named `<plugin>:<skill>`, so a rename of the plugin changes them.
- Rules go into every worker's instructions. Decide whether agents may edit them or only the operator.

## Plan

1. Rules first: smallest, and useful without skills.
2. End-to-end test: two boards with different rules and one without; check the prompt that the stub model receives.
3. Skills next, tested the same way through the list of available skills.
4. Then decide on forced skills.

## Open questions

- Should a board inherit common rules, with its own added?
- Do the features work with `plugins.isolation: host`? To be tested.
- Should rules be saved to the board's memory too? Probably not: they would then exist twice.

## Other ideas already raised

- Automatic setup of new boards by a naming rule.
- Recording cards that Hermes parks after repeated failures.
- Catch-up on a schedule.
- Richer records: comments, review results, parent cards.
- Recall banks shared between boards.

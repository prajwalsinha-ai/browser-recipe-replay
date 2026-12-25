# browser-recipe-replay

Learn a browser task once, replay it forever with zero model calls.

An AI agent doing the same browser task every day burns tokens every
time. The first run is the expensive one. After that, the steps are
known, so why ask a model again?

This tool saves those steps as a recipe, a small JSON file. Replay runs
the recipe directly in the browser. No model, no tokens, and it is
much faster than an agent thinking through every click.

## How it works

1. Your AI agent does the task once and you save its action trace.
2. `record` turns the trace into a recipe. Passwords and other secret
   looking values are never saved, they become env var references.
3. `replay` runs the recipe in Chromium through Playwright.
4. If a site changed a button, replay tries fallback ways to find it:
   CSS selector, then aria label, then role and name, then visible
   text. If a fallback works, the fix is saved back into the recipe.
5. Steps that pay or delete stop and ask for `--approve` first.

If every locator fails, replay stops and names the exact step. That is
the one step an AI would need to repair, not the whole task.

## Try it

No dependencies for the demo and tests:

```sh
python3 replay.py demo
python3 -m pytest test_replay.py -v
```

The demo replays a fake app release flow. One button selector is
broken on purpose, so you can see the text fallback heal it. The
report shows 0 model calls and the tokens saved versus the first run.

## Real browser replay

```sh
pip install playwright
playwright install chromium
python3 replay.py validate examples/prepare-release.json
python3 replay.py replay examples/prepare-release.json --headed
```

## Record a recipe from an agent trace

```sh
python3 replay.py record trace.json --name prepare-release --tokens 110000 --out recipe.json
```

A trace is a JSON list of actions: `goto`, `click`, `fill`, `select`,
`wait_for`, `extract`, `assert_text`. Each click or fill carries a
target with any of `selector`, `aria`, `role` plus `name`, and `text`.
More locators saved means better healing later.

## Recipe format

```json
{
  "name": "prepare-app-release",
  "first_run": {"tokens": 110000, "seconds": 46},
  "steps": [
    {"action": "goto", "url": "https://example.com/console"},
    {"action": "click", "label": "Open app",
     "target": {"selector": "#open-app", "text": "Open app"}},
    {"action": "fill", "label": "Release notes",
     "target": {"selector": "#notes", "aria": "Release notes"},
     "value": "Fixes and new levels"}
  ]
}
```

## Honest limits

- This does not include the AI agent for the first run. Bring your own
  agent, save its trace, replay from there.
- Healing is deterministic fallbacks, not a model. A big redesign will
  still break a step, and replay tells you which one.
- Real replay needs Playwright and Chromium. The core, demo and tests
  are standard library only.
- Captchas, logins with 2FA and sites that block automation are out of
  scope. Use it on your own accounts and tasks you are allowed to
  automate.

## License

MIT

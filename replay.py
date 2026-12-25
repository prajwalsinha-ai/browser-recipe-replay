"""Learn a browser task once, replay it with zero model calls.

An AI agent does a task the first time and its actions are saved as a
recipe. After that this tool replays the recipe directly in the browser,
with no model in the loop. If a button moved, it tries fallback locators
(text, aria label, role) and saves the fix back into the recipe.
"""
import argparse
import json
import os
import re
import sys
import time

ACTIONS = {"goto", "click", "fill", "select", "wait_for", "extract", "assert_text"}
DESTRUCTIVE_WORDS = ("pay", "checkout", "delete", "remove account", "purchase", "buy now")
SECRET_HINTS = ("password", "passwd", "secret", "token", "api_key", "apikey")


class RecipeError(Exception):
    pass


class ApprovalNeeded(Exception):
    pass


def validate_recipe(recipe):
    if not isinstance(recipe, dict):
        raise RecipeError("recipe must be a JSON object")
    if not recipe.get("name"):
        raise RecipeError("recipe needs a name")
    steps = recipe.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RecipeError("recipe needs a non-empty steps list")
    for i, step in enumerate(steps):
        action = step.get("action")
        if action not in ACTIONS:
            raise RecipeError(f"step {i}: unknown action {action!r}")
        if action == "goto" and not step.get("url"):
            raise RecipeError(f"step {i}: goto needs url")
        if action in ("click", "fill", "select", "wait_for", "extract") and not step.get("target"):
            raise RecipeError(f"step {i}: {action} needs target")
        if action == "fill" and "value" not in step and "env" not in step:
            raise RecipeError(f"step {i}: fill needs value or env")
    return recipe


def load_recipe(path):
    with open(path, encoding="utf-8") as f:
        return validate_recipe(json.load(f))


def save_recipe(path, recipe):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(recipe, f, indent=2)
        f.write("\n")


def trace_to_recipe(name, trace, first_run_tokens=0, first_run_seconds=0):
    """Turn an AI agent action trace into a replayable recipe.

    Secret-looking fill values are never saved. They become an env var
    reference the user fills in at replay time.
    """
    steps = []
    for entry in trace:
        step = dict(entry)
        if step.get("action") == "fill":
            target = json.dumps(step.get("target", {})).lower()
            if any(hint in target for hint in SECRET_HINTS):
                env_name = "RECIPE_" + re.sub(r"[^A-Z0-9]+", "_", step.get("label", "secret").upper()).strip("_")
                step.pop("value", None)
                step["env"] = env_name
        steps.append(step)
    recipe = {
        "name": name,
        "version": 1,
        "first_run": {"tokens": first_run_tokens, "seconds": first_run_seconds, "model_calls": 1},
        "steps": steps,
    }
    return validate_recipe(recipe)


def locator_chain(target):
    """Ordered ways to find an element, best first."""
    chain = []
    if target.get("selector"):
        chain.append(("selector", target["selector"]))
    if target.get("aria"):
        chain.append(("aria", target["aria"]))
    if target.get("role") and target.get("name"):
        chain.append(("role", f"{target['role']}:{target['name']}"))
    if target.get("text"):
        chain.append(("text", target["text"]))
    return chain


def is_destructive(step):
    if step.get("destructive"):
        return True
    label = " ".join(str(step.get(k, "")) for k in ("label",)).lower()
    label += " " + json.dumps(step.get("target", {})).lower()
    return any(word in label for word in DESTRUCTIVE_WORDS)


class MockDriver:
    """In-memory page for tests and dry runs. Elements keyed by any locator."""

    def __init__(self, elements=None):
        self.elements = elements or {}
        self.url = None
        self.log = []
        self.filled = {}

    def goto(self, url):
        self.url = url
        self.log.append(("goto", url))

    def find(self, kind, value):
        return self.elements.get((kind, value)) or self.elements.get(value)

    def click(self, element):
        self.log.append(("click", element.get("label", "?")))

    def fill(self, element, value):
        self.filled[element.get("label", "?")] = value
        self.log.append(("fill", element.get("label", "?")))

    def select(self, element, value):
        self.log.append(("select", element.get("label", "?"), value))

    def text_of(self, element):
        return element.get("text", "")

    def page_text(self):
        return " ".join(str(e.get("text", "")) for e in self.elements.values())


class PlaywrightDriver:
    """Real browser replay. Playwright is optional and imported lazily."""

    def __init__(self, headless=True):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RecipeError(
                "Playwright is not installed. Install it with: pip install playwright && playwright install chromium"
            ) from exc
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(headless=headless)
        self.page = self.browser.new_page()

    def goto(self, url):
        self.page.goto(url)

    def find(self, kind, value):
        try:
            if kind == "selector":
                loc = self.page.locator(value).first
            elif kind == "aria":
                loc = self.page.get_by_label(value).first
            elif kind == "role":
                role, name = value.split(":", 1)
                loc = self.page.get_by_role(role, name=name).first
            else:
                loc = self.page.get_by_text(value).first
            loc.wait_for(state="visible", timeout=3000)
            return loc
        except Exception:
            return None

    def click(self, element):
        element.click()

    def fill(self, element, value):
        element.fill(value)

    def select(self, element, value):
        element.select_option(value)

    def text_of(self, element):
        return element.inner_text()

    def page_text(self):
        return self.page.inner_text("body")

    def close(self):
        self.browser.close()
        self._pw.stop()


def replay(recipe, driver, approve=False, recipe_path=None):
    """Replay every step. Returns a report with zero model calls."""
    validate_recipe(recipe)
    started = time.time()
    results = []
    healed = []
    extracted = {}
    for i, step in enumerate(recipe["steps"]):
        action = step["action"]
        if is_destructive(step) and not approve:
            raise ApprovalNeeded(
                f"step {i} ({step.get('label', action)}) looks destructive. "
                "Re-run with --approve if you want it to go ahead."
            )
        if action == "goto":
            driver.goto(step["url"])
            results.append({"step": i, "action": action, "ok": True})
            continue
        if action == "assert_text":
            ok = step["text"] in driver.page_text()
            results.append({"step": i, "action": action, "ok": ok})
            if not ok:
                raise RecipeError(f"step {i}: text not found: {step['text']!r}")
            continue
        element, used = None, None
        for kind, value in locator_chain(step["target"]):
            element = driver.find(kind, value)
            if element is not None:
                used = (kind, value)
                break
        if element is None:
            raise RecipeError(
                f"step {i} ({step.get('label', action)}): element not found by any locator. "
                "This is the one step an AI would need to repair."
            )
        if used[0] != "selector" and step["target"].get("selector"):
            healed.append({"step": i, "label": step.get("label", ""), "fixed_by": used[0]})
            step["target"]["healed_locator"] = {"kind": used[0], "value": used[1]}
        if action == "click":
            driver.click(element)
        elif action == "fill":
            value = os.environ.get(step["env"], "") if "env" in step else step["value"]
            if "env" in step and not value:
                raise RecipeError(f"step {i}: env var {step['env']} is not set")
            driver.fill(element, value)
        elif action == "select":
            driver.select(element, step["value"])
        elif action == "extract":
            extracted[step.get("label", f"step{i}")] = driver.text_of(element)
        results.append({"step": i, "action": action, "ok": True, "locator": used[0]})
    if healed and recipe_path:
        save_recipe(recipe_path, recipe)
    first = recipe.get("first_run", {})
    return {
        "recipe": recipe["name"],
        "steps_run": len(results),
        "model_calls": 0,
        "tokens_used": 0,
        "tokens_saved_vs_first_run": first.get("tokens", 0),
        "seconds": round(time.time() - started, 3),
        "healed_steps": healed,
        "extracted": extracted,
        "results": results,
    }


DEMO_RECIPE = {
    "name": "prepare-app-release",
    "version": 1,
    "first_run": {"tokens": 110000, "seconds": 46, "model_calls": 1},
    "steps": [
        {"action": "goto", "url": "https://example.com/console", "label": "Open console"},
        {"action": "click", "label": "Open app",
         "target": {"selector": "#open-app", "text": "Open app", "aria": "Open app"}},
        {"action": "fill", "label": "Release notes",
         "target": {"selector": "#notes", "aria": "Release notes"},
         "value": "Fixes and new levels"},
        {"action": "click", "label": "Review release",
         "target": {"selector": "#review-old", "text": "Review release"}},
        {"action": "extract", "label": "status",
         "target": {"selector": "#status"}},
    ],
}


def demo_driver():
    return MockDriver({
        "#open-app": {"label": "Open app", "text": "Open app"},
        "#notes": {"label": "Release notes", "text": ""},
        # The old #review-old selector is gone, the button text still works.
        "Review release": {"label": "Review release", "text": "Review release"},
        "#status": {"label": "status", "text": "In Review"},
    })


def main(argv=None):
    parser = argparse.ArgumentParser(description="Replay a saved browser recipe with zero model calls.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="run the built-in demo recipe against a mock page")
    p_val = sub.add_parser("validate", help="check a recipe file")
    p_val.add_argument("recipe")
    p_run = sub.add_parser("replay", help="replay a recipe in a real browser (needs Playwright)")
    p_run.add_argument("recipe")
    p_run.add_argument("--approve", action="store_true", help="allow pay/delete steps")
    p_run.add_argument("--headed", action="store_true", help="show the browser window")
    p_rec = sub.add_parser("record", help="turn an AI action trace JSON into a recipe")
    p_rec.add_argument("trace")
    p_rec.add_argument("--name", required=True)
    p_rec.add_argument("--tokens", type=int, default=0)
    p_rec.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    try:
        if args.cmd == "demo":
            recipe = json.loads(json.dumps(DEMO_RECIPE))
            report = replay(recipe, demo_driver())
            print(json.dumps(report, indent=2))
        elif args.cmd == "validate":
            recipe = load_recipe(args.recipe)
            print(f"ok: {recipe['name']} ({len(recipe['steps'])} steps)")
        elif args.cmd == "replay":
            recipe = load_recipe(args.recipe)
            driver = PlaywrightDriver(headless=not args.headed)
            try:
                report = replay(recipe, driver, approve=args.approve, recipe_path=args.recipe)
            finally:
                driver.close()
            print(json.dumps(report, indent=2))
        elif args.cmd == "record":
            with open(args.trace, encoding="utf-8") as f:
                trace = json.load(f)
            recipe = trace_to_recipe(args.name, trace, first_run_tokens=args.tokens)
            save_recipe(args.out, recipe)
            print(f"saved {args.out} ({len(recipe['steps'])} steps)")
    except (RecipeError, ApprovalNeeded) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

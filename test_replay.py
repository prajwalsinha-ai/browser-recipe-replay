import copy
import json
import os

import pytest

from replay import (
    DEMO_RECIPE,
    ApprovalNeeded,
    MockDriver,
    RecipeError,
    demo_driver,
    is_destructive,
    locator_chain,
    replay,
    trace_to_recipe,
    validate_recipe,
)


def test_demo_replay_zero_model_calls():
    report = replay(copy.deepcopy(DEMO_RECIPE), demo_driver())
    assert report["model_calls"] == 0
    assert report["tokens_used"] == 0
    assert report["tokens_saved_vs_first_run"] == 110000
    assert report["extracted"]["status"] == "In Review"


def test_broken_selector_heals_by_text():
    recipe = copy.deepcopy(DEMO_RECIPE)
    report = replay(recipe, demo_driver())
    assert report["healed_steps"][0]["fixed_by"] == "text"
    assert recipe["steps"][3]["target"]["healed_locator"]["kind"] == "text"


def test_missing_element_reports_step():
    recipe = {"name": "x", "steps": [
        {"action": "click", "label": "Nope", "target": {"selector": "#nope"}}]}
    with pytest.raises(RecipeError, match="element not found"):
        replay(recipe, MockDriver())


def test_destructive_step_needs_approval():
    recipe = {"name": "x", "steps": [
        {"action": "click", "label": "Pay now", "target": {"text": "Pay now"}}]}
    driver = MockDriver({"Pay now": {"label": "Pay now", "text": "Pay now"}})
    with pytest.raises(ApprovalNeeded):
        replay(recipe, driver)
    report = replay(recipe, driver, approve=True)
    assert report["steps_run"] == 1


def test_is_destructive_words():
    assert is_destructive({"label": "Delete account", "target": {}})
    assert not is_destructive({"label": "Open app", "target": {"text": "Open app"}})


def test_trace_to_recipe_strips_secrets():
    trace = [
        {"action": "goto", "url": "https://example.com/login"},
        {"action": "fill", "label": "Password",
         "target": {"selector": "#password"}, "value": "hunter2"},
        {"action": "fill", "label": "Username",
         "target": {"selector": "#user"}, "value": "prajwal"},
    ]
    recipe = trace_to_recipe("login", trace, first_run_tokens=5000)
    blob = json.dumps(recipe)
    assert "hunter2" not in blob
    assert recipe["steps"][1]["env"].startswith("RECIPE_")
    assert recipe["steps"][2]["value"] == "prajwal"


def test_fill_from_env(monkeypatch):
    monkeypatch.setenv("RECIPE_PASSWORD", "s3cret")
    recipe = {"name": "x", "steps": [
        {"action": "fill", "label": "Password",
         "target": {"selector": "#password"}, "env": "RECIPE_PASSWORD"}]}
    driver = MockDriver({"#password": {"label": "Password", "text": ""}})
    replay(recipe, driver)
    assert driver.filled["Password"] == "s3cret"


def test_fill_missing_env_errors(monkeypatch):
    monkeypatch.delenv("RECIPE_PASSWORD", raising=False)
    recipe = {"name": "x", "steps": [
        {"action": "fill", "label": "Password",
         "target": {"selector": "#password"}, "env": "RECIPE_PASSWORD"}]}
    driver = MockDriver({"#password": {"label": "Password", "text": ""}})
    with pytest.raises(RecipeError, match="not set"):
        replay(recipe, driver)


def test_validate_rejects_bad_recipes():
    with pytest.raises(RecipeError):
        validate_recipe({"name": "x", "steps": []})
    with pytest.raises(RecipeError):
        validate_recipe({"name": "x", "steps": [{"action": "teleport"}]})
    with pytest.raises(RecipeError):
        validate_recipe({"name": "x", "steps": [{"action": "click"}]})


def test_locator_chain_order():
    chain = locator_chain({"selector": "#a", "aria": "A", "role": "button",
                           "name": "Go", "text": "Go"})
    assert [kind for kind, _ in chain] == ["selector", "aria", "role", "text"]


def test_assert_text():
    recipe = {"name": "x", "steps": [
        {"action": "assert_text", "text": "In Review"}]}
    driver = MockDriver({"#s": {"label": "s", "text": "In Review"}})
    assert replay(recipe, driver)["steps_run"] == 1
    with pytest.raises(RecipeError):
        replay({"name": "x", "steps": [{"action": "assert_text", "text": "Nope"}]}, driver)

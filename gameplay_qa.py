"""Replay the game's real controls and verify read-only Cocos state in Chromium."""

import hashlib
import json
import re
import time
from urllib.parse import urlencode, urlsplit


PLAN_FILES = {"graybox": "qa/graybox-playtest.json", "standard": "qa/standard-playtest.json"}
OUTCOMES = ("win", "loss")
EVIDENCE = ("gameplay-regression.json", "gameplay-playing.png", "gameplay-win.png", "gameplay-loss.png")
VIEWPORT = {"width": 430, "height": 850}
KEY = re.compile(r"(?:[A-Za-z0-9]|Arrow(?:Up|Down|Left|Right)|Enter|Space|Escape|Tab)")
PHASES = {"menu", "playing", *OUTCOMES}


class GameplayRegressionError(RuntimeError):
    """A build's playback contract or an observed gameplay result failed QA."""


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def load_plan(path):
    with path.open("rb") as source:
        content = source.read(65537)
    if len(content) > 65536:
        raise ValueError("玩法脚本超过 64 KiB。")
    plan = json.loads(content.decode("utf-8-sig"))
    if (not isinstance(plan, dict) or not _integer(plan.get("schema"), 1, 1)
            or set(plan) != {"schema", *OUTCOMES}):
        raise ValueError("玩法脚本需包含 schema: 1、win 和 loss。")
    for outcome in OUTCOMES:
        route = plan[outcome]
        if (not isinstance(route, dict) or set(route) != {"seed", "level", "steps"}
                or not _integer(route["seed"], 0, 2**32 - 1)
                or not isinstance(route["level"], str)
                or not re.fullmatch(r"[\w.-]{1,64}", route["level"])
                or not isinstance(route["steps"], list) or not 2 <= len(route["steps"]) <= 40):
            raise ValueError(f"{outcome} 需包含有效的 seed、level 和 2–40 步操作。")
        steps = route["steps"]
        for number, step in enumerate(steps, 1):
            if not _valid_step(step, outcome):
                raise ValueError(f"{outcome} 第 {number} 步格式无效。")
        if (not any(step.get("phase") == "playing" and step.get("minMoves", 0) > 0 for step in steps[:-1])
                or steps[-1].get("phase") != outcome or steps[-1].get("minMoves", 0) < 1):
            raise ValueError(f"{outcome} 需断言局内核心操作已生效，再断言真实结算状态。")
    return plan


def _valid_step(step, outcome):
    if not isinstance(step, dict):
        return False
    action = step.get("input")
    fields = {"click": ("x", "y"), "tap": ("x", "y"), "drag": ("x", "y", "toX", "toY"),
              "swipe": ("x", "y", "toX", "toY"), "key": ("key",), "wait": ()}
    if not isinstance(action, str) or action not in fields:
        return False
    params = fields[action]
    if set(step) - {"input", "phase", "minMoves", *params} or not all(field in step for field in params):
        return False
    if "phase" in step and step["phase"] not in ("menu", "playing", outcome):
        return False
    if "minMoves" in step and not _integer(step["minMoves"], 0, 10000):
        return False
    if action == "wait":
        return "phase" in step or "minMoves" in step
    if action == "key":
        return isinstance(step["key"], str) and bool(KEY.fullmatch(step["key"]))
    return all(type(step[field]) in (int, float) and 0 <= step[field] <= 1 for field in params)


def plan_digest(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


READ_STATE = """() => {
    const s = window.__zaoqPlaytestState?.();
    if (!s) return null;
    return {phase: s.phase, moves: s.moves, seed: s.seed, level: s.level};
}"""


def _observe(page, route, expected, deadline, evidence):
    while True:
        state = page.evaluate(READ_STATE)
        evidence["observed"] = state
        if (isinstance(state, dict) and state.get("seed") == route["seed"]
                and state.get("level") == route["level"]
                and _integer(state.get("moves"), expected.get("minMoves", 0), 10000)
                and state.get("phase") == expected.get("phase", state.get("phase"))
                and state.get("phase") in PHASES):
            return state
        if time.monotonic() >= deadline:
            raise RuntimeError(f"状态断言超时，预期 {expected}，实际 {state}。")
        page.wait_for_timeout(80)


def _apply(page, step):
    action = step["input"]
    if action == "wait":
        return
    if action == "key":
        page.keyboard.press(step["key"])
        return
    box = page.locator("canvas").first.bounding_box(timeout=3000)
    if not box or not box["width"] or not box["height"]:
        raise RuntimeError("找不到可操作的画布。")
    x = box["x"] + step["x"] * (box["width"] - 1)
    y = box["y"] + step["y"] * (box["height"] - 1)
    if action == "click":
        page.mouse.click(x, y)
    elif action == "tap":
        page.touchscreen.tap(x, y)
    else:
        end_x = box["x"] + step["toX"] * (box["width"] - 1)
        end_y = box["y"] + step["toY"] * (box["height"] - 1)
        if action == "drag":
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(end_x, end_y, steps=8)
            page.mouse.up()
        else:
            session = page.context.new_cdp_session(page)
            try:
                session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
                for fraction in range(1, 9):
                    point = {"x": x + (end_x - x) * fraction / 8, "y": y + (end_y - y) * fraction / 8}
                    session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
                session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            finally:
                session.detach()


def monitor_page(page, url, errors):
    build_url = url.rsplit("/", 1)[0] + "/"

    def record(message):
        if len(errors) < 30:
            errors.append(str(message)[:500])

    def asset_error(url, detail):
        if url.startswith(build_url):
            record(f"{detail} {urlsplit(url).path}")

    page.on("pageerror", record)
    page.on("console", lambda message: record(f"console.error: {message.text}") if message.type == "error" else None)
    page.on("response", lambda response: asset_error(response.url, f"HTTP {response.status}") if response.status >= 400 else None)
    page.on("requestfailed", lambda request: asset_error(request.url, request.failure) if request.failure != "net::ERR_ABORTED" else None)


def run_routes(browser, url, plan, evidence_dir):
    results = {}
    for outcome in OUTCOMES:
        route = plan[outcome]
        case = results[outcome] = {"seed": route["seed"], "level": route["level"], "steps": [], "errors": []}
        touch = any(step["input"] in ("tap", "swipe") for step in route["steps"])
        context = browser.new_context(viewport=VIEWPORT, has_touch=touch, service_workers="block", accept_downloads=False)
        try:
            page = context.new_page()
            monitor_page(page, url, case["errors"])
            query = urlencode({"zaoqQa": "1", "seed": route["seed"], "level": route["level"]})
            response = page.goto(f"{url}?{query}", wait_until="load", timeout=20000)
            if not response or not response.ok:
                raise RuntimeError("玩法脚本无法打开当前构建。")
            deadline = time.monotonic() + 45
            initial = _observe(page, route, {}, min(deadline, time.monotonic() + 12), case)
            if initial["moves"] != 0 or initial["phase"] in OUTCOMES:
                raise RuntimeError(f"玩法回放没有从干净的初始状态开始：{initial}。")
            captured_playing = False
            for step in route["steps"]:
                if time.monotonic() >= deadline:
                    raise RuntimeError("玩法回放超过 45 秒。")
                evidence = {"instruction": step}
                case["steps"].append(evidence)
                _apply(page, step)
                expected = {key: step[key] for key in ("phase", "minMoves") if key in step}
                if expected:
                    state = _observe(page, route, expected, min(deadline, time.monotonic() + 8), evidence)
                    if outcome == "win" and state["phase"] == "playing" and state["moves"] and not captured_playing:
                        page.screenshot(path=evidence_dir / "gameplay-playing.png", timeout=5000)
                        captured_playing = True
            page.screenshot(path=evidence_dir / f"gameplay-{outcome}.png", timeout=5000)
            case["passed"] = not case["errors"]
        except Exception as error:
            case["errors"].append(str(error)[:1000])
            case["passed"] = False
        finally:
            context.close()
    return results

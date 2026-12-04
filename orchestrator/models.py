"""Model catalog and the build-task ladder.

Sources: Claude (native, via the claude CLI), every model 9Router serves (its own combos, OpenRouter
`openrouter/...` ids and other providers), and OpenRouter's public price list. Which models build
tasks may use is set by routing.json, not by price alone: free gateway models are not all fit to
write code, so an unlisted model is shown as available but unused until someone adds it.

Usage: python -m orchestrator.models [--check]
"""
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROUTING = Path(__file__).resolve().parents[1] / "routing.json"
# USD per million tokens (input, output), Anthropic first-party rates, from the claude-api reference.
CLAUDE = {"haiku": ("claude-haiku-5-5", 0.10, 0.50), "sonnet": ("claude-sonnet-5-5", 2.00, 10.00),
          "opus": ("claude-opus-5-5", 4.00, 20.00), "fable": ("claude-fable-5-2", 8.00, 40.00)}
NOT_CHAT = re.compile(r"guard|translate|asr|parakeet|riva|whisper|tts|embed", re.I)


def config() -> dict:
    return json.loads(ROUTING.read_text())


def _get(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def gateway_models(gateway) -> list[dict]:
    """Tool-capable chat models 9Router serves. Empty if the gateway is down."""
    try:
        data = _get(gateway.rstrip("/") + "/v1/models", timeout=5)["data"]
    except Exception:
        return []
    return [m for m in data if (m.get("capabilities") or {}).get("tools") and not NOT_CHAT.search(m["id"])]


def openrouter_prices() -> dict:
    """{model id: (in $/Mtok, out $/Mtok)} from OpenRouter's public list (no key needed)."""
    try:
        data = _get("https://openrouter.ai/api/v1/models")["data"]
    except Exception:
        return {}
    out = {}
    for m in data:
        p = m.get("pricing") or {}
        try:
            out[m["id"]] = (float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6)
        except (KeyError, TypeError, ValueError):
            pass
    return out


def catalog() -> list[dict]:
    """Every available model: {name, backend, model, in, out, status}. Prices None when unknown
    (9Router combos and subscription-backed ids)."""
    cfg = config()
    ladder, disabled = cfg["ladder"], set(cfg["disabled"])
    status = lambda name: "disabled" if name in disabled else ("ladder" if name in ladder else "available, unused")
    rows = [{"name": k, "backend": "claude", "model": mid, "in": i, "out": o, "status": status(k)}
            for k, (mid, i, o) in CLAUDE.items()]
    prices = openrouter_prices()
    gw = gateway_models(cfg["gateway"])
    for m in gw:
        mid = m["id"]
        i, o = prices.get(mid.removeprefix("openrouter/"), (None, None)) if mid.startswith("openrouter/") else (None, None)
        rows.append({"name": "gw:" + mid, "backend": "gateway", "model": mid, "in": i, "out": o, "status": status("gw:" + mid)})
    if gw:  # 9Router also routes OpenRouter ids it does not list (probed live 2026-12-04)
        listed = {m["id"] for m in gw}
        for oid in openrouter_tool_models():
            mid = "openrouter/" + oid
            if mid not in listed:
                i, o = prices.get(oid, (None, None))
                rows.append({"name": "gw:" + mid, "backend": "gateway", "model": mid, "in": i, "out": o,
                             "status": status("gw:" + mid)})
    return rows


def openrouter_tool_models() -> list[str]:
    """OpenRouter ids that support tool calls (an agent needs them)."""
    try:
        data = _get("https://openrouter.ai/api/v1/models")["data"]
    except Exception:
        return []
    return sorted(m["id"] for m in data if "tools" in (m.get("supported_parameters") or []))


def resolve(name) -> dict:
    """Ladder name -> how to run it."""
    if name.startswith("gw:"):
        mid = name[3:]
        i, o = openrouter_prices().get(mid.removeprefix("openrouter/"), (None, None)) if mid.startswith("openrouter/") else (None, None)
        return {"backend": "gateway", "model": mid, "gateway": config()["gateway"], "in": i, "out": o}
    mid, i, o = CLAUDE[name]
    return {"backend": "claude", "model": name, "in": i, "out": o}


def start(task_type, tags=()) -> str:
    cfg = config()
    if set(tags) & set(cfg["claude_only_tags"]):
        return "opus"  # sensitive code never leaves for a third-party gateway
    first = cfg["task_types"].get(task_type, "sonnet")
    return first if first not in cfg["disabled"] else next_rung(first) or "sonnet"


def next_rung(current, tags=()) -> str | None:
    cfg = config()
    ladder = [m for m in cfg["ladder"] if m not in cfg["disabled"]]
    if set(tags) & set(cfg["claude_only_tags"]):
        ladder = [m for m in ladder if not m.startswith("gw:")]
    after = ladder[ladder.index(current) + 1:] if current in ladder else []
    return after[0] if after else None


def gateway_key() -> str:
    """9Router token from the macOS keychain (service named in ~/.nadav-kit/models.json). Never printed."""
    svc = json.loads((Path.home() / ".nadav-kit" / "models.json").read_text())["keychain_service"]
    r = subprocess.run(["security", "find-generic-password", "-a", subprocess.getoutput("id -un"), "-s", svc, "-w"],
                       capture_output=True, text=True)
    if r.returncode or not r.stdout.strip():
        raise RuntimeError("no 9Router key in the keychain")
    return r.stdout.strip()


def main():
    rows = catalog()
    fmt = lambda v: "?" if v is None else f"{v:.2f}"
    for r in sorted(rows, key=lambda r: (r["status"] != "ladder", r["backend"], r["name"])):
        print(f"{r['status']:18} {r['backend']:8} {r['name']:55} in ${fmt(r['in'])}/M out ${fmt(r['out'])}/M")
    if "--check" in sys.argv:
        names = {r["name"] for r in rows}
        missing = [m for m in config()["ladder"] if m not in names]
        gw = sum(r["backend"] == "gateway" for r in rows)
        print(f"\n{len(rows)} models ({gw} via 9Router); ladder missing: {missing or 'none'}")
        sys.exit(1 if missing or not gw else 0)


if __name__ == "__main__":
    main()

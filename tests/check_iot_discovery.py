#!/usr/bin/env python3
"""Check the public repository routes to the managed OCI IoT skill."""

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def mentions_managed_flow(text):
    return all(term in text.casefold() for term in ("managed", "flow runtime", "node-red"))


def main():
    marketplace = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    entries = [plugin for plugin in marketplace["plugins"] if plugin["name"] == "oci"]
    if len(entries) != 1 or entries[0]["source"] != "./oci":
        raise SystemExit("Expected one OCI marketplace entry pointing to ./oci.")
    entry = entries[0]
    if (not mentions_managed_flow(entry["description"])
            or not {"flow-runtime", "node-red"} <= set(entry["keywords"])):
        raise SystemExit("OCI marketplace entry is missing its managed Flow Runtime description or keywords.")

    domain = ROOT / entry["source"]
    router = (domain / "SKILL.md").read_text(encoding="utf-8")
    skill = domain / "iot-platform" / "SKILL.md"
    # Category routes are relative to the repository root. Check the target
    # in the managed topic's row so a link elsewhere cannot mask misrouting.
    routes = router.partition("## Category Routing\n")[2].split("\n## ", 1)[0]
    for line in routes.splitlines():
        cells = line.strip("|").split("|")
        if len(cells) == 2 and mentions_managed_flow(cells[0]):
            target = re.search(r"`([^`]+)`", cells[1])
            if target and (ROOT / target[1]).resolve() == skill:
                break
    else:
        raise SystemExit("Managed Flow Runtime category must route to oci/iot-platform/SKILL.md.")

    description = next((line for line in skill.read_text(encoding="utf-8").splitlines()
                        if line.startswith("description:")), "")
    card = (skill.parent / "agents/openai.yaml").read_text(encoding="utf-8")
    card_summary = next((line for line in card.splitlines() if line.lstrip().startswith("short_description:")), "")
    if not mentions_managed_flow(description) or not mentions_managed_flow(card_summary):
        raise SystemExit("Skill description and agent card must identify managed Flow Runtime (Node-RED).")
    if ("self-hosted node-red remains outside" not in router.casefold()
            or "not for self-hosted node-red" not in description.casefold()):
        raise SystemExit("The parent router and IoT skill must explicitly exclude self-hosted Node-RED.")
    print("OCI marketplace, parent route and managed IoT skill metadata agree.")


if __name__ == "__main__":
    main()

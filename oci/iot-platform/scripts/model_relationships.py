#!/usr/bin/env python3
"""Trace declared DTDL v3 references in selected local exports, without OCI."""

import argparse
import re
import sys
from collections import Counter, defaultdict, deque

from model_spec_index import CATALOG_JSON, MAX_VISITS, Catalog, CatalogLimit, context_issue, is_dtmi


MAX_EDGES = 256
MAX_BASE_MATCHES = 16
MAX_DEPTH = 8
NAME = re.compile(r"[A-Za-z](?:[A-Za-z0-9_]{0,510}[A-Za-z0-9])?")
CONTENT_TYPES = {"Telemetry", "Property", "Command", "Component", "Relationship"}


def content_type(content):
    value = content.get("@type")
    if isinstance(value, list) and not all(isinstance(entry, str) for entry in value):
        return None
    types = CONTENT_TYPES.intersection(Catalog.type_names(value))
    return types.pop() if len(types) == 1 else None


class RelationshipCatalog(Catalog):
    """Register inline definitions only where DTDL accepts an Interface."""

    @staticmethod
    def is_interface(item):
        if not Catalog.is_interface(item):
            return False
        # A malformed entry must not establish v3 context for array siblings.
        context = item.get("@context", [])
        kind = item["@type"]
        return ((isinstance(context, str) or
                 isinstance(context, list) and all(isinstance(v, str) for v in context))
                and (kind == "Interface" or
                     all(isinstance(v, str) and v not in CONTENT_TYPES for v in kind)))

    def add_interface(self, item, source, array_v3_context=False):
        # The shared reader already bounded the JSON tree's depth and size.
        # Never descend into arbitrary objects, extensions, or Relationship.target.
        if (not self.is_interface(item) or not is_dtmi(item.get("@id"))
                or context_issue(item.get("@context"), array_v3_context)
                or not isinstance(item.get("contents", []), list)):
            super().add_interface(item, source, array_v3_context)
            return None
        def register(value):
            if isinstance(value, dict):
                return self.add_interface(value, source, True)
            return value

        if "extends" in item:
            parents = item["extends"]
            item["extends"] = ([register(p) for p in parents] if isinstance(parents, list)
                               else register(parents))
        for content in item.get("contents", []):
            if (isinstance(content, dict) and content_type(content) == "Component"
                    and isinstance(content.get("schema"), dict)):
                content["schema"] = register(content["schema"])
        super().add_interface(item, source, array_v3_context)
        return item["@id"]


def declarations(interface, issues):
    """Return only typed interface references. Never interpret free text."""
    parents = interface.get("extends", [])
    if not isinstance(parents, list):
        parents = [parents]
    for parent in parents:
        if is_dtmi(parent):
            yield "extends", None, parent
        else:
            issues["unsupported_parent"] += 1

    contents = interface.get("contents", [])
    names = Counter(c["name"] for c in contents
                    if isinstance(c, dict) and isinstance(c.get("name"), str))
    for content in contents:
        if not isinstance(content, dict):
            issues["invalid_content"] += 1
            continue
        kind = content_type(content)
        if kind is None:
            issues["unsupported_content"] += 1
            continue
        if kind not in ("Relationship", "Component"):
            continue
        name = content.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            issues["invalid_name"] += 1
        elif names[name] != 1:
            issues["ambiguous_name"] += 1
        elif kind == "Relationship" and "target" not in content:
            yield kind, name, None
        else:
            target = content.get("target" if kind == "Relationship" else "schema")
            if is_dtmi(target):
                yield kind, name, target
            else:
                issues["unsupported_target"] += 1


def index_references(catalog, issues):
    # A reverse lookup must inspect the selected declarations, including
    # interfaces unreachable by following outgoing links from the root.
    index = defaultdict(list)
    inputs = {}
    for position, path in enumerate(catalog.args.inputs, 1):
        inputs.setdefault(path, position)
    remaining = MAX_VISITS
    for source, definition in sorted(catalog.definitions.items()):
        item = definition["item"]
        parents = item.get("extends", [])
        remaining -= 1 + len(item.get("contents", []))
        remaining -= len(parents) if isinstance(parents, list) else 1
        if remaining < 0:
            catalog.truncated = True
            issues["index_limit_exceeded"] += 1
            break
        for kind, name, target in declarations(item, issues):
            if target is None:
                resolution = "unconstrained"
            elif target in catalog.conflicted_interfaces:
                resolution = "conflict"
            elif target not in catalog.definitions:
                resolution = "not_selected"
            else:
                resolution = "resolved"
            index[source].append({
                "source": source, "input": inputs[definition["source"]],
                "kind": kind, "name": name, "target": target, "resolution": resolution,
            })
    return index


def reverse_index(outgoing):
    incoming = defaultdict(list)
    for edges in outgoing.values():
        for edge in edges:
            # An untargeted relationship is not a link to every model.
            if edge["resolution"] == "resolved":
                incoming[edge["target"]].append(edge)
    return incoming


def compare_targets(index, source, candidate, catalog, issues):
    """A -> Base <- B is useful context, never a directed A -> B path."""
    parents = {edge["target"]: edge for edge in index.get(candidate, ())
               if edge["kind"] == "extends" and edge["target"] != candidate
               and edge["resolution"] != "conflict"}
    matches = []
    for edge in index.get(source, ()):
        if edge["kind"] != "Relationship" or edge["target"] not in parents:
            continue
        if len(matches) == MAX_BASE_MATCHES:
            issues["base_match_limit_exceeded"] += 1
            catalog.truncated = True
            break
        matches.append({"relationship": edge, "extends": parents[edge["target"]]})
        if edge["resolution"] == "not_selected":
            issues["base_definition_unavailable"] += 1
    return matches


def trace(args):
    catalog = RelationshipCatalog(args)
    issues = Counter()
    incoming = args.direction == "incoming"
    edges = []
    base_matches = []
    paths = {}
    boundary = 0
    try:
        catalog.read_inputs()
    except CatalogLimit:
        # An interrupted load could miss a conflicting definition.
        catalog.truncated = True
        issues["catalog_byte_limit_exceeded"] += 1
    issues.update(item["code"] for item in catalog.issues)
    if not is_dtmi(args.model) or args.model not in catalog.definitions:
        issues["root_unavailable"] += 1
    if args.to is not None and (not is_dtmi(args.to) or args.to not in catalog.definitions):
        issues["destination_unavailable"] += 1

    if not catalog.truncated and args.model in catalog.definitions:
        index = index_references(catalog, issues)
        if args.depth >= 2 and args.to in catalog.definitions and args.to != args.model:
            source, candidate = (args.to, args.model) if incoming else (args.model, args.to)
            base_matches = compare_targets(index, source, candidate, catalog, issues)
        if incoming:
            index = reverse_index(index)
        paths[args.model] = []
        pending = deque([args.model])
        while pending:
            current = pending.popleft()
            path = paths[current]
            if len(path) == args.depth:
                if index.get(current):
                    boundary += 1
                continue
            for edge in index.get(current, ()):
                if len(edges) == MAX_EDGES:
                    catalog.truncated = True
                    issues["edge_limit_exceeded"] += 1
                    pending.clear()
                    break
                neighbor = edge["source" if incoming else "target"]
                revisit = neighbor in paths
                if edge["resolution"] in ("not_selected", "conflict"):
                    issues["unresolved_reference"] += 1
                elif edge["resolution"] == "resolved" and not revisit:
                    paths[neighbor] = path + [len(edges)]
                    pending.append(neighbor)
                edges.append(dict(edge, depth=len(path) + 1, revisit=revisit))

    return {
        "evidence": "declared", "source_freshness": "unknown",
        "model": args.model if is_dtmi(args.model) else None,
        "direction": args.direction, "depth": args.depth,
        "to": args.to if is_dtmi(args.to) else None, "path": paths.get(args.to),
        "coverage": {
            "selected_files": catalog.selected_files, "loaded_files": catalog.loaded_files,
            "loaded_interfaces": len(catalog.definitions), "reached_interfaces": len(paths),
            "boundary_nodes": boundary, "truncated": catalog.truncated,
        },
        "edges": edges, "base_matches": base_matches,
        "issues": [{"code": code, "count": count} for code, count in sorted(issues.items())],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--model", required=True, help="Exact starting interface DTMI")
    parser.add_argument("--direction", choices=("outgoing", "incoming"), default="outgoing")
    parser.add_argument("--depth", type=int, choices=range(1, MAX_DEPTH + 1), default=2)
    parser.add_argument("--to", help="Show one shortest reference path to this interface DTMI")
    parser.add_argument("inputs", nargs="+", metavar="INPUT", help="Raw Interface or array file")
    result = trace(parser.parse_args())
    sys.stdout.write(CATALOG_JSON.encode(result) + "\n")
    return 2 if result["issues"] or result["coverage"]["truncated"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

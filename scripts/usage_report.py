"""Count tool, skill, sub-agent, hook and rule events in local Claude Code transcripts.

Only names and counts are printed, never message or tool content.
"""

import collections
import json
import pathlib

root = pathlib.Path.home() / ".claude" / "projects"
C = collections.Counter
tools, skills, agents, mcp, hooks, memory, attach, slash = C(), C(), C(), C(), C(), C(), C(), C()
tool_sessions, skill_sessions = collections.defaultdict(set), collections.defaultdict(set)
sessions, errors, results, seen = set(), C(), {}, set()
first, last = "9999", "0"

for path in root.rglob("*.jsonl"):
    sid = path.relative_to(root).parts[1].removesuffix(".jsonl")
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            uid = row.get("uuid")
            if uid:  # forked sessions repeat rows
                if uid in seen:
                    continue
                seen.add(uid)
            sessions.add(sid)
            ts = row.get("timestamp")
            if ts:
                first, last = min(first, ts[:10]), max(last, ts[:10])
            att = row.get("attachment")
            if isinstance(att, dict):
                kind = str(att.get("type"))
                attach[kind] += 1
                if kind.startswith("hook"):
                    hooks[(att.get("hookEvent"), att.get("hookName"), kind)] += 1
                if kind == "nested_memory":
                    memory[pathlib.PurePath(str(att.get("path"))).name] += 1
            for info in row.get("hookInfos") or []:
                cmd = str(info.get("command", "")).replace("\\", "/")
                hooks[("Stop", cmd.split("/")[-1].strip('"')[:60], "stop_summary")] += 1
            content = (row.get("message") or {}).get("content") if isinstance(row.get("message"), dict) else None
            if isinstance(content, str) and "<command-name>" in content:
                slash[content.split("<command-name>")[1].split("</command-name>")[0][:40]] += 1
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_result" and block.get("is_error"):
                    errors[results.get(block.get("tool_use_id"), "?")] += 1
                if block.get("type") != "tool_use":
                    continue
                name, args = block.get("name", "?"), block.get("input") or {}
                results[block.get("id")] = name
                tools[name] += 1
                tool_sessions[name].add(sid)
                if name.startswith("mcp__"):
                    mcp[name.split("__")[1]] += 1
                elif name == "Skill":
                    skills[args.get("skill", "?")] += 1
                    skill_sessions[args.get("skill", "?")].add(sid)
                elif name in ("Agent", "Task"):
                    agents[args.get("subagent_type", "default")] += 1


def show(title, counter, n=25):
    print(f"\n== {title} (distinct {len(counter)}, total {sum(counter.values())})")
    for key, val in counter.most_common(n):
        print(f"{val:7d}  {key}")


print(f"sessions={len(sessions)} from={first} to={last}")
print("\n== top tools: calls, sessions, errors")
for name, val in tools.most_common(20):
    print(f"{val:7d} {len(tool_sessions[name]):5d} {errors[name]:6d}  {name}")
print(f"total tool calls={sum(tools.values())} errors={sum(errors.values())}")
print("\n== skills: calls, sessions")
for name, val in skills.most_common(40):
    print(f"{val:7d} {len(skill_sessions[name]):5d}  {name}")
show("MCP servers", mcp)
show("sub-agents", agents)
show("hooks", hooks)
show("rule/memory files loaded on demand", memory)
show("slash commands", slash, 15)
show("attachment types", attach, 30)

cat = pathlib.Path.home() / ".asrax" / "skills"
installed = {p.parent.name for p in cat.glob("*/SKILL.md")}
used = {s.split(":")[-1] for s in skills}
print(f"\n== AM catalog skills installed={len(installed)} ever used={len(installed & used)}")
print("used:", ", ".join(sorted(installed & used)) or "none")
print("never used:", ", ".join(sorted(installed - used)))

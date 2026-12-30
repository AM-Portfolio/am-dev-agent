cd /tmp
echo "== sign-in"
claude auth status 2>&1 | grep loggedIn
cursor-agent status 2>&1 | head -3
agy login --status 2>&1 | head -2
echo "== MCP"
echo "-- claude"; timeout 60 claude mcp list 2>&1 | tail -4
echo "-- cursor"; timeout 60 cursor-agent mcp list 2>&1 | tail -4
echo "-- antigravity"; timeout 60 agy mcp list 2>&1 | tail -6
echo "== skills"
for d in .claude/skills .cursor/skills .gemini/skills .gemini/config/skills .gemini/antigravity/skills .gemini/antigravity-cli/skills .agents/skills; do
  [ -d "$HOME/$d" ] && echo "$d: $(ls "$HOME/$d" | wc -l)"
done
#
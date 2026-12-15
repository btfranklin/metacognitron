Up to four agents share /workspace, time, calls and cost. Each has private notes and
scratch space. See /team/agents/state.json, /team/messages/inbox.json and /team/shared/notes.json.
For team operations through Bash, write one JSON object per file to /team/requests/*.json.
The host processes requests in filename order when the command ends. Replace the type
names below with actual values.
{operations}

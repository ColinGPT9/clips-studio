"""A stand-in for the editor's MCP server in front of a window
(`clips-kitty-editor --mcp window`), for tests.

MCP (JSON-RPC 2.0, one message a line) on standard input and output. As the
real one does, it finds the window by CONCAT_API_ADDRESS and CONCAT_API_TOKEN,
shows the token first, and turns each tool call into one call of the window's
API (project.get, edit.apply {command}, edit.undo); its answer is a summary
of the document that call returned. It writes its process id to
FAKE_MCP_PID when that names a file.

    FAKE_MCP_DROP      tools left out of tools/list (comma separated)
    FAKE_MCP_NO_PATH   the tools take no `path`
    FAKE_MCP_DIE       ends instead of answering this tool
"""

import json
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kitty_editor import doc

IDS = {"type": "array", "items": {"type": "string"}}
NUMBER, WORD = {"type": "number"}, {"type": "string"}
TOOLS = {
    "timeline_read": ("The timeline.", {}, None),
    "clip_trim": ("Not offered by AI Chat.", {"clipId": WORD, "edge": WORD, "delta": NUMBER}, "trimClip"),
    "export_start": ("Not offered by AI Chat.", {"output": WORD}, None),
    "clip_speed": ("Speed, in the editor's own words.",
                   {"clipId": WORD, "speed": NUMBER, "ripple": {"type": "boolean"}}, "setClipSpeed"),
    "clip_update": ("Change a clip.", {"clipId": WORD, "patch": {"type": "object"}}, "updateClip"),
    "clips_remove": ("Deletes clips.", {"clipIds": IDS, "ripple": {"type": "boolean"}}, "removeClips"),
    "clips_split": ("Cuts each named clip in two.", {"clipIds": IDS, "time": NUMBER}, "splitClips"),
    "title_add": ("Places a title.", {"start": NUMBER, "duration": NUMBER, "style": {"type": "object"}},
                  "addTextClip"),
    "edit_apply": ("One of the editor's own commands.", {"command": {"type": "object"}}, None),
    "edit_undo": ("Undo.", {}, None),
}


def listed() -> list:
    dropped = os.environ.get("FAKE_MCP_DROP", "").split(",")
    path = {} if os.environ.get("FAKE_MCP_NO_PATH") else {"path": {"type": "string", "description": "The folder."}}
    return [{"name": n, "description": text,
             "inputSchema": {"type": "object", "properties": {**path, **props}, "required": [*path, *props]}}
            for n, (text, props, _) in TOOLS.items() if n not in dropped]


class Window:
    def __init__(self):
        host, port = os.environ["CONCAT_API_ADDRESS"].split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=5)
        self.lines = self.sock.makefile("rb")
        self.sock.settimeout(30)
        self.call("auth", {"token": os.environ["CONCAT_API_TOKEN"]})

    def call(self, method, params):
        self.sock.sendall((json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n").encode())
        answer = json.loads(self.lines.readline())
        if "error" in answer:
            raise ValueError(answer["error"]["message"])
        return answer["result"]


def summary(got: dict) -> dict:
    view = doc.view(got["project"])
    tab = next(t for t in view["timelines"] if t["id"] == view["activeTimelineId"])
    clips = [{"id": c["id"], "kind": c["kind"], "track": c["trackId"], "start": round(c["start"], 4),
              "duration": round(c["duration"], 4), "end": round(c["start"] + c["duration"], 4), "name": c["name"]}
             for c in sorted(tab["clips"], key=lambda c: c["start"])]
    out = {"canUndo": got["canUndo"], "media": view["media"],
           "timeline": {"id": tab["id"], "duration": max((c["end"] for c in clips), default=0.0), "clips": clips}}
    if got.get("createdId"):
        out["createdId"] = got["createdId"]
    return out


def tool(window: Window, name: str, args: dict) -> dict:
    if name == os.environ.get("FAKE_MCP_DIE"):
        os._exit(3)
    path = args.pop("path")
    if name == "timeline_read":
        return summary(window.call("project.get", {"path": path}))
    if name == "edit_undo":
        return summary(window.call("edit.undo", {"path": path}))
    if name == "export_start":
        return window.call("export.start", {"path": path, **args})
    if name == "edit_apply":
        return summary(window.call("edit.apply", {"path": path, "command": args["command"]}))
    missing = [k for k in ("clipId", "clipIds") if k in TOOLS[name][1] and k not in args]
    if missing:
        raise ValueError(f"missing field `{missing[0]}`")
    return summary(window.call("edit.apply", {"path": path, "command": {"op": TOOLS[name][2], **args}}))


def main() -> int:
    if os.environ.get("FAKE_MCP_PID"):
        Path(os.environ["FAKE_MCP_PID"]).write_text(json.dumps({"pid": os.getpid(), "env": dict(os.environ)}),
                                                    encoding="utf-8")
    window = Window()
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        method, params = message["method"], message.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}}}
        elif method == "tools/list":
            result = {"tools": listed()}
        else:
            try:
                got = tool(window, params["name"], dict(params.get("arguments") or {}))
                result = {"structuredContent": got, "content": [{"type": "text", "text": json.dumps(got)}]}
            except ValueError as e:
                said = {"code": "failed", "message": str(e)}
                result = {"isError": True, "structuredContent": said,
                          "content": [{"type": "text", "text": json.dumps(said)}]}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

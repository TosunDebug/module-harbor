#!/usr/bin/env python3
"""Opt-in stdio MCP prototype. Paths are administrator launch arguments."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent
SANDBOX = ROOT / ".synthetic"
LOCAL_SANDBOX = ROOT / ".local"
TIMEOUT = 15
CONSENT_TIMEOUT = 120
LIMIT = 256 * 1024
EOF = object()


def safe_path(raw, sandbox=SANDBOX):
    path = Path(raw)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError("absolute sandbox paths required")
    sandbox = sandbox.absolute()
    path = path.absolute()
    if not path.is_relative_to(sandbox) or path == sandbox:
        raise ValueError("outside synthetic sandbox")
    current = ROOT
    for part in path.relative_to(ROOT).parts:
        current = current / part
        if current.is_symlink() or (hasattr(os.path, 'isjunction') and os.path.isjunction(current)):
            raise ValueError("links are unsupported")
        if not current.exists():
            raise ValueError("path unavailable")
    if not path.is_dir():
        raise ValueError("directories required")
    return path


def output(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def answer(request_id, result):
    output({"jsonrpc": "2.0", "id": request_id, "result": result})


def failure(request_id, message):
    answer(request_id, {"isError": True, "content": [{"type": "text", "text": message}]})


def run_core(source, archive, extra, profile="synthetic", module=None):
    cmd = [sys.executable, "-I", "-B", str(ROOT / "reuse_tool.py"), "snapshot",
           str(source), str(archive)]
    if profile == "local":
        cmd.extend(["--profile", "local", "--module", module])
    cmd.extend(extra)
    result = subprocess.run(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=TIMEOUT, check=False)
    if result.returncode != 0 or len(result.stdout) > LIMIT:
        raise ValueError("snapshot failed")
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise ValueError("invalid core output")
    return value


def input_lines(inbox):
    try:
        while True:
            line = sys.stdin.buffer.readline(LIMIT + 1)
            if not line:
                break
            if len(line) > LIMIT:
                inbox.put(None)
                break
            try:
                inbox.put(json.loads(line))
            except (ValueError, UnicodeDecodeError, RecursionError):
                inbox.put(None)
    finally:
        inbox.put(EOF)


def main(source, archive, profile="synthetic", module=None):
    inbox = queue.Queue(maxsize=16)
    threading.Thread(target=input_lines, args=(inbox,), daemon=True).start()
    initialized = False
    form = False
    while True:
        msg = inbox.get()
        if msg is EOF:
            return
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            continue
        method, request_id = msg.get("method"), msg.get("id")
        if method == "initialize" and request_id is not None and not initialized:
            params = msg.get("params", {})
            caps = params.get("capabilities", {}) if isinstance(params, dict) else {}
            elicitation = caps.get("elicitation") if isinstance(caps, dict) else None
            form = isinstance(elicitation, dict) and (not elicitation or isinstance(elicitation.get("form"), dict))
            initialized = True
            answer(request_id, {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                                "serverInfo": {"name": "module-harbor", "version": "0.1.0-alpha.2"}})
        elif method == "tools/list" and request_id is not None and initialized:
            answer(request_id, {"tools": [{"name": "propose", "description": "Request explicit user approval of the preconfigured module snapshot.",
                   "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}]})
        elif method == "tools/call" and request_id is not None and initialized:
            params = msg.get("params")
            if not isinstance(params, dict) or params.get("name") != "propose" or params.get("arguments", {}) != {}:
                failure(request_id, "Invalid tool arguments. Nothing was saved.")
                continue
            if not form:
                failure(request_id, "The client does not support form elicitation. Nothing was saved.")
                continue
            try:
                before = run_core(source, archive, ["--preview"], profile, module)
                manifest, inventory, revision = before["manifest"], before["inventory"], before["revision"]
                current_module = manifest["module"]
                if not isinstance(current_module, str) or not isinstance(inventory, dict) or not isinstance(revision, str) or (module is not None and current_module != module):
                    raise ValueError("invalid preview")
                description = json.dumps({"module": current_module, "revision": revision, "files": inventory},
                                         ensure_ascii=True, sort_keys=True)
                if len(description) > LIMIT // 2:
                    raise ValueError("preview too large")
                elicitation_id = "consent-" + os.urandom(16).hex()
                output({"jsonrpc": "2.0", "id": elicitation_id, "method": "elicitation/create",
                        "params": {"mode": "form", "message": "Approve this " + profile + " snapshot? Review the module, revision and file hashes: " + description,
                                   "requestedSchema": {"type": "object", "properties": {
                                       "module": {"type": "string", "title": "Type the exact module name"},
                                       "approve": {"type": "boolean", "title": "Approve this exact snapshot", "default": False}},
                                       "required": ["module", "approve"]}}})
                deadline = time.monotonic() + CONSENT_TIMEOUT
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise queue.Empty()
                    response = inbox.get(timeout=remaining)
                    if response is EOF:
                        failure(request_id, "Snapshot was not confirmed. Nothing is claimed saved.")
                        return
                    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                        raise ValueError("invalid response")
                    inbound = response.get("method")
                    if inbound is None:
                        if response.get("id") != elicitation_id:
                            raise ValueError("invalid response")
                        break
                    inbound_id = response.get("id")
                    if inbound == "notifications/cancelled" and isinstance(response.get("params"), dict) and response["params"].get("requestId") == request_id:
                        raise ValueError("request cancelled")
                    if inbound_id is None:
                        continue
                    if inbound == "ping":
                        answer(inbound_id, {})
                    else:
                        output({"jsonrpc": "2.0", "id": inbound_id, "error": {"code": -32000, "message": "Another request is awaiting approval"}})
                result = response.get("result")
                content = result.get("content") if isinstance(result, dict) else None
                if not isinstance(result, dict) or result.get("action") != "accept" or not isinstance(content, dict) or content.get("approve") is not True or content.get("module") != current_module:
                    raise ValueError("approval declined")
                after = run_core(source, archive, ["--expected-revision", revision], profile, module)
                if after.get("revision") != revision or after.get("manifest") != manifest or after.get("inventory") != inventory:
                    raise ValueError("snapshot mismatch")
                answer(request_id, {"content": [{"type": "text", "text": json.dumps({"status": "saved", "module": current_module, "revision": revision, "created": after.get("created")}, ensure_ascii=True)}]})
            except (ValueError, KeyError, OSError, subprocess.SubprocessError, queue.Empty):
                failure(request_id, "Snapshot was not confirmed. Nothing is claimed saved.")
        elif method == "ping" and request_id is not None and initialized:
            answer(request_id, {})
        elif method and request_id is not None:
            output({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not supported"}})


if __name__ == "__main__":
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "--enable-synthetic":
            profile, module, sandbox = "synthetic", None, SANDBOX
        elif len(sys.argv) == 5 and sys.argv[1] == "--enable-local":
            profile, module, sandbox = "local", sys.argv[4], LOCAL_SANDBOX
            if not module or len(module) > 100 or not module.isascii() or not all(c.isalnum() or c in "-_" for c in module):
                raise ValueError("invalid module name")
        else:
            raise ValueError("explicit opt-in required")
        source, archive = safe_path(sys.argv[2], sandbox), safe_path(sys.argv[3], sandbox)
        if source == archive or source.is_relative_to(archive) or archive.is_relative_to(source):
            raise ValueError("overlapping paths")
        main(source, archive, profile, module)
    except (ValueError, OSError):
        print("Bridge could not start.", file=sys.stderr)
        sys.exit(2)

# Module Harbor local approval bridge

This is a local, opt-in prototype. It exposes one MCP tool, `propose`, over stdio. It does not install itself into a client or access a connected library. In synthetic mode the operator provides two existing directories under this checkout's `.synthetic` directory, initialized as synthetic source and archive by the local tool.

```text
python -I -B mcp_bridge.py --enable-synthetic ABSOLUTE_SOURCE ABSOLUTE_ARCHIVE
```

The separate local profile is an explicit operator opt-in. Its two initialized roots must be under this checkout's `.local` directory, and the module name is fixed at startup:

```text
python -I -B mcp_bridge.py --enable-local ABSOLUTE_SOURCE ABSOLUTE_ARCHIVE MODULE
```

The local source reads selected files from its `inbox` directory. Both markers must identify the local profile and the manifest module must exactly match the operator-specified name. It cannot browse, initialize, or select another path through MCP. Real project roots and production libraries are outside this prototype's allowed roots.

The paths are fixed at launch. Tool calls accept no arguments. The bridge requests a read-only snapshot preview and shows the module name, selected paths and their hashes, and the revision in an MCP form elicitation. The user must explicitly accept, check the approval field, and type the exact module name. The subsequent snapshot call supplies that same expected revision. A changed source is rejected by the core.

A client that does not declare form elicitation, a declined/cancelled or malformed response, a changed source, a form timeout, and an attempt to put approval or paths in the tool call do not start an approved snapshot. No model-generated `approved` argument authorizes a save. One consent is used for one invocation only. Ping and notifications are handled while the form is open, without extending its fixed 120-second deadline. The bridge sends file names, sizes and hashes in the form, and never sends file contents to the model.

The approved snapshot runs in a separate process. If that process times out or is interrupted after approval, its final write state is unknown. Inspect the archive with the local tool before retrying. The bridge never reports an unconfirmed operation as saved.

This prototype trusts the local MCP host to obtain the elicitation result from its user and to route protocol replies correctly. It cannot prove who answered a compromised or simulated host. It does not run a supplied module, read real project roots, or authorize installation. The synthetic core's source checks remain responsible for rejecting unsupported file types, unsafe paths, and invalid manifests. A successful snapshot is a recorded copy, not evidence that the selected tests ran or passed.

No real host integration has been exercised. The test suite uses synthetic JSON-RPC messages and synthetic fixture files.

Protocol reference: https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation

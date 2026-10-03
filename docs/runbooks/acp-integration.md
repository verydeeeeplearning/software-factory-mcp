# Running behind the ACP gateway

In production the seven Software Factory tools are reached only through the ACP ContextForge gateway, so every call passes ACP's ToolGate decision and is recorded in `tool_call_event`. The gateway calls `factory-bridge`, a Streamable HTTP MCP server on the Mac mini host, and the bridge calls the engine over the existing local IPC. The decision and its open questions are in [the ACP integration ADR](../decisions/acp-integration.md); the ACP-side changes are proposed in [the T-013 draft](../acp/T-013_소프트웨어_팩토리_연동_초안.md).

```
ACP gateway (Colima VM) --Bearer origin token--> factory-bridge (host, own user) --local IPC--> factory-engine (host, engine user)
```

## 1. Identities

The engine maps OS-verified peer UIDs to principals, so the bridge runs as its own non-root user. Install refuses a bridge user equal to the engine user.

Bind the bridge user to one principal in the engine settings and give that principal read and operate access on each project it may use:

```yaml
principals:
  - {principal_id: acp-gateway, roles: [engineering], peer_uids: [<uid of the bridge user>]}
```

```yaml
# project file
read_principals: [local-operator, acp-gateway]
delegations:
  - {principal: acp-gateway, allowed_paths: ["src/**", "tests/**"], expires_at: "2026-12-31T00:00:00Z"}
```

A binding needs at least one role. Because `acp-gateway` has no GitHub IDs, its role never fills a Council approval slot. Every gateway call reaches the engine as `acp-gateway`. The person or automation behind a call is recorded by ACP, not by the engine. Do not grant this principal the `operator` role; operator controls stay with the engine's OS identity.

## 2. Origin token

Create the token as the bridge user, readable by that user only, and give the same value to ACP as `MCP_ORIGIN_TOKEN_FACTORY`. Never print it, commit it or paste it into chat.

```bash
umask 077 && python3 -c "import secrets; print(secrets.token_urlsafe(48))" > ~/origin.token
```

The bridge refuses tokens shorter than 32 characters, tokens with spaces or non-ASCII text, files in another encoding, and (on Unix) files readable by group or others. A UTF-8 byte order mark is ignored.

To rotate: write a new file, update ACP's value, restart the bridge service, then delete the old file. Calls made between the two updates fail with 401 and can be retried.

## 3. Install

Prepare both launchd definitions in one idempotent command. Without `--profile` no Hermes entry is written; only the client connection file is created.

```bash
opsctl --config /opt/factory/settings.yaml install \
  --service-file /Library/LaunchDaemons/com.software-factory.engine.plist \
  --engine-executable /opt/factory/bin/factory-engine --service-settings /opt/factory/settings.yaml \
  --service-state /var/db/software-factory --user agentops --group agentops --home /Users/agentops \
  --bridge-file /Library/LaunchDaemons/com.software-factory.bridge.plist \
  --bridge-executable /opt/factory/bin/factory-bridge --bridge-token-file /Users/factorybridge/origin.token \
  --bridge-host <address reachable from the Colima VM only> --bridge-port 8765 \
  --bridge-user factorybridge --bridge-group factorybridge --bridge-home /Users/factorybridge \
  --bridge-allowed-host <Host header the gateway sends>
```

The bridge refuses wildcard bind addresses (including spellings that resolve to one). Which host address the Colima VM can reach, and the Host header the gateway then sends, must be measured on the Mac mini before go-live; this is an open question in the ADR. Re-running the command reports `ALREADY_PREPARED`; a changed existing file is a `CONFIG_CONFLICT`.

Load both services as an administrator with `launchctl bootstrap system <plist>`, then check:

```bash
opsctl --config /opt/factory/settings.yaml doctor
opsctl --config /opt/factory/settings.yaml installation
```

## 4. Register in ACP

Follow T-013 once it is approved in the ACP repository: add `mcp-factory` with the bridge URL (`http://<host>:<port>/mcp`) and `MCP_ORIGIN_TOKEN_FACTORY`, add the seven tools to the catalog with write tools locked, and create a virtual server holding only these tools. Then confirm from ACP that a wrong token is refused and that `factory_doctor` is recorded in `tool_call_event`.

## 5. Adding repositories

Register each repository's project file and apply it without a restart:

```bash
opsctl --config /opt/factory/settings.yaml register /opt/factory/projects/<name>.yaml
opsctl --config /opt/factory/settings.yaml reload
```

Set `autonomy: {level: 0, human_merge_required: true}` for repositories whose own rules reserve merging for people, such as the ACP repository.

## 6. Remove or roll back

Disable `mcp-factory` in ACP first, then unload the bridge (`launchctl bootout system/com.software-factory.bridge`) and run:

```bash
opsctl --config /opt/factory/settings.yaml uninstall
```

Uninstall removes only the files install wrote and keeps changed ones as `PRESERVED_CHANGED`. Without `--profile` it uses the Hermes profile recorded at install time, if any. Engine state, artifacts and backups are preserved.

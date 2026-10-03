# GitHub App and test repository

The engine publishes branches, Draft PRs and plan Issues only through a GitHub App installation token. Workers never receive the token. This runbook creates the App for live acceptance (S04, S07, S19) against the private test repository [verydeeeeplearning/factory-sandbox](https://github.com/verydeeeeplearning/factory-sandbox).

## Test repository

`factory-sandbox` holds a small standard-library Python module, unit tests and a CI workflow (`ci`, job `test`). Issue #1 describes a known bug: `slugify` turns repeated spaces into repeated hyphens. A full S04 run plans the fix, edits `sandbox/text.py` and `tests/test_text.py`, opens a Draft PR and waits for the `test` check on the exact result SHA.

## 1. Create the App (operator, in the browser)

Done on 2026-10-03: App `sw-factory-verydeeeeplearning` (App ID `5173017`), installed on `factory-sandbox` only (installation ID `167450393`). The steps below remain for rotation or re-creation.

Open <https://github.com/settings/apps/new> while signed in as the repository owner and set:

| Field | Value |
|---|---|
| GitHub App name | `sw-factory-<owner>` (unique on GitHub, at most 34 characters) |
| Homepage URL | `https://github.com/verydeeeeplearning/software-factory-mcp` |
| Webhook | Uncheck **Active**. The engine polls; it has no public endpoint. |
| Repository permissions | Contents: Read and write. Issues: Read and write. Pull requests: Read and write. Checks: Read-only. Actions: Read-only. Metadata: Read-only (required). |
| Where can this App be installed | Only on this account |

Leave every other permission at **No access**. The engine requests only these permissions for development tokens (`opsctl.github.PERMISSIONS["development"]`). Release tokens additionally need Actions: Read and write and Deployments: Read-only; add them only when a Release environment is enabled, because changing permissions makes the installation ask for approval again.

After creating the App, note the **App ID** on its settings page. App IDs and installation IDs are identifiers, not secrets.

## 2. Install it on the test repository only

On the App page choose **Install App**, select the owner account, choose **Only select repositories** and pick `factory-sandbox`. The installation ID is the number at the end of the resulting URL (`https://github.com/settings/installations/<installation_id>`).

## 3. Private key (operator, on the Mac mini)

On the App settings page choose **Generate a private key**. The browser downloads a `.pem` file. Move it directly to the engine user's configuration directory and restrict it:

```bash
sudo install -o agentops -g agentops -m 600 ~/Downloads/<app-name>.*.private-key.pem /Users/agentops/.config/software-factory/github-app.pem
```

Then delete the downloaded copy. Never commit the key, paste it into chat or place it inside a repository or worker workspace. To rotate, generate a new key, replace the file, then delete the old key on the App page.

## 4. Local source repository (engine user)

The engine works from a local clone whose `origin` must equal the registered `allowed_remote` exactly:

```bash
git clone https://github.com/verydeeeeplearning/factory-sandbox.git /Users/agentops/repos/factory-sandbox
```

The clone needs read access to the private repository. Use the engine user's own Git credential (for example `gh auth login` as the engine user); the App key is not used for cloning.

## 5. Secret scanner

Publishing requires a registered `publication_scanner` that checks every introduced commit. [gitleaks](https://github.com/gitleaks/gitleaks) works with the substitutions the engine provides:

```bash
brew install gitleaks
```

## 6. Project file

```yaml
schema_version: '1'
project_id: factory-sandbox
repository: /Users/agentops/repos/factory-sandbox
base_branch: main
allowed_remote: https://github.com/verydeeeeplearning/factory-sandbox.git
allowed_paths: ["sandbox/**", "tests/**"]
read_principals: [local-operator, acp-gateway]
operate_principals: [local-operator]
test_commands:
  - {id: unit, argv: [python3, -m, unittest, discover, -s, tests], timeout_seconds: 120}
publication_scanner:
  id: gitleaks
  argv: [gitleaks, git, "{repository}", "--log-opts={base_sha}..{result_sha}", --no-banner, --redact]
  timeout_seconds: 300
worker: {provider: claude, executable: claude, mode: native-development}
github:
  owner: verydeeeeplearning
  repository: factory-sandbox
  app_id: 5173017
  installation_id: 167450393
  private_key_file: /Users/agentops/.config/software-factory/github-app.pem
  required_checks: [test]
  plan_approver_ids: [35017251]
autonomy: {level: 0, human_merge_required: true}
```

`plan_approver_ids` holds numeric GitHub user IDs (`gh api user -q .id`); `35017251` is the repository owner. `operate_principals` leaves `acp-gateway` read-only, which matches stage 1 of the [Discord multi-user decision](../acp/council/2026-10-03_discord-multiuser/decision-packet.json): Discord users may see this project's Jobs but cannot plan or start them. Register and apply the file:

```bash
opsctl --config /opt/factory/settings.yaml register /opt/factory/projects/factory-sandbox.yaml
opsctl --config /opt/factory/settings.yaml reload
opsctl --config /opt/factory/settings.yaml doctor --project factory-sandbox
```

## 7. Acceptance

Run S04 by planning Issue #1 through Hermes or `factory_plan`, approving the plan Issue with `/factory-approve <payload_digest>` from the approver account, and starting the Job. Record the Draft PR URL, the `test` check result on the result SHA and the evidence path in [acceptance.md](acceptance.md). S07 and S19 use the same project.

# Implementation environment

Date: 2026-10-02, Asia/Seoul. Implementation has started from the approved plan.

- Windows workspace had no existing opsctl source or Git repository. A new local repository is being created.
- User steering: implement before connecting the Mac mini; use the currently installed local Hermes Agent for tests.
- Hermes version: v0.21.5+3698.g6f7a799; existing custom home: `C:/Users/aquap/hermes-cal`.
- The existing config selects `openai-codex`. Credential values are not printed or copied into this repository.
- Official Codex login status reports ChatGPT sign-in, with no API-key login reported.
- Hermes `--version` works, but normal CLI startup currently fails because `ruamel.yaml` is absent from its prepared runtime. Repair its recorded package environment before integration testing.
- macOS Unix identity, launchd, Colima isolation, actual Store OS repository and production gates remain final environment acceptance work. They are not grounds to stop independent local implementation.
- Windows native execution is development-only. It cannot certify the Mac's credential and filesystem isolation or authorize production deployment.

Dependency choices are locked in uv.lock and tested against the installed Hermes, rather than inferred from upstream documentation alone.

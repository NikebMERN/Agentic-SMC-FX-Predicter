# Secret scan

Tool: gitleaks 8.21.2 (`gitleaks detect` against full git history).

Date: 2026-12-07 (Africa/Addis_Ababa).

Result: **CLEAN** after allowlisting false positives in `.gitleaks.toml`
(threshold config key names and `.env.example` placeholders such as
`replace_with_64_hex_chars`). No live API keys, tokens, or credentials were found.
No rotation required.

Re-run before each release:

```bash
gitleaks detect --source . --config .gitleaks.toml
```

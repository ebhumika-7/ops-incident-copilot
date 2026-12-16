# Setup

## 1. Install (once)

| Tool | Why | Get it |
|---|---|---|
| Git | version control | https://git-scm.com/downloads |
| GitHub CLI (`gh`) | create the repo, issues and PRs from the terminal | https://cli.github.com |
| Docker Desktop | runs Postgres + the API via Compose | https://www.docker.com/products/docker-desktop |
| uv | Python and dependency manager; downloads Python 3.12 itself if missing | https://docs.astral.sh/uv/getting-started/installation/ |
| Editor | VS Code or similar | |
| DB client (optional) | DBeaver or `psql`, to inspect tables | |

Windows: Docker Desktop uses WSL 2. Its installer sets this up, but it may need a restart and
virtualization enabled in BIOS. Run the commands in this repo from PowerShell or Git Bash.

Check everything is installed:

```bash
git --version
gh --version
docker --version
docker compose version
uv --version
```

## 2. Connect

1. **GitHub login:** `gh auth login` (GitHub.com, HTTPS, log in via browser).
2. **Git identity** (so commits show on your GitHub profile; GitHub offers a no-reply email if you
   prefer not to expose yours):

   ```bash
   git config --global user.name "Your Name"
   git config --global user.email "you@example.com"
   ```
3. **LLM API key (needed at M4, not before):** create one key with the provider you will use and put
   it in `.env`. Never commit `.env`. Free tiers are rate-limited, so multi-agent runs may need
   pacing or a paid key.
4. **Embeddings:** run locally, so no second key is needed.

## 3. First run

See the Quickstart in the [README](../README.md).

## 4. Publish to GitHub

```bash
git init -b main
git add .
git commit -m "chore: scaffold repo, schema, docker compose, health endpoints"
gh repo create ops-incident-copilot --public --source=. --push
bash scripts/create_issues.sh
```

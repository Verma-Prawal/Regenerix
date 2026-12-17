# Deploying the dashboard

One image runs the dashboard, the agent and Chromium (`Dockerfile`).

## Render / Railway / Fly.io

1. Push to GitHub. Create a **Docker** web service from the repo.
2. Instance: **2 GB RAM or more**. Chromium, the app under test and 2 mutation workers run together.
3. Environment:
   - `APP_API_KEY`: a long random string. **Required on a public URL.** Visitors can then only run the free rules mode, and LLM runs need the key.
   - `ANTHROPIC_API_KEY` (or `OPENAI_API_KEY`)
   - `REGENERIX_MUTATION_WORKERS=1` on small instances
4. Health check path: `/api/health`. Optional: a persistent disk at `/data` so runs survive restarts.
5. Metrics: `/metrics` (Prometheus format). Set `METRICS_TOKEN` on a public URL so it needs a bearer token; see [Monitoring](MONITORING.md).

## Local

```bash
docker compose up --build          # dashboard :8000, Prometheus :9090, Grafana :3000
docker compose up --build regenerix   # the dashboard alone
```

## Demo tips

- Before sharing the link, run one rules run and one LLM run, and trigger "Run on UI v2" on both. Reviewers can then open finished reports without waiting.
- A full run takes about 2–4 minutes (UI tests plus two mutation passes over 46 mutants). Untick "Compare with hand-written suite" for a faster run.

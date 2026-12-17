.PHONY: install test test-all coverage lint format sut dashboard demo heal graph docker up down logs check-monitoring

install:
	python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m playwright install chromium

test:            ## fast unit + integration tests (~15 s)
	pytest -m "not slow"

test-all:        ## includes end-to-end mutation hardening (~1-2 min)
	pytest

coverage:        ## all tests with branch coverage of the regenerix package -> htmlcov/index.html
	coverage run --branch --source=regenerix -m pytest
	coverage report --skip-empty --sort=cover
	coverage html --skip-empty -q

lint:
	ruff check regenerix tests sut && ruff format --check regenerix tests sut

format:
	ruff format regenerix tests sut

sut:             ## run ClaimDesk by itself on :8001 (UI_VERSION=v2 for the redesign)
	cd sut && CLAIMDESK_TEST_MODE=1 CLAIMDESK_TODAY=2026-06-30 CLAIMDESK_UI_VERSION=$${UI_VERSION:-v1} uvicorn claimdesk.app:app --port 8001

dashboard:
	# Watch only the source: runs/ gets new .py files during a run, and a reload would kill that run.
	uvicorn regenerix.api.app:app --reload --reload-dir regenerix --port 8000

demo:            ## full offline run: generate, execute, compare, mutation-test
	python -m regenerix run sut --provider rules --out runs/demo

heal:            ## re-run the demo suite on the redesigned UI and write proven heals back
	python -m regenerix heal runs/demo --ui-version v2 --accept

graph:
	python -m regenerix graph

docker:          ## whole stack in the foreground: dashboard :8000, Prometheus :9090, Grafana :3000
	docker compose up --build

up:              ## whole stack in the background
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f regenerix

check-monitoring: ## validate compose, Prometheus config + alert rules, and the Grafana dashboard JSON
	docker compose config -q
	docker run --rm -v "$(CURDIR)/monitoring/prometheus:/etc/prometheus:ro" --entrypoint promtool prom/prometheus:v3.1.0 check config /etc/prometheus/prometheus.yml
	python -c "import json; json.load(open('monitoring/grafana/dashboards/regenerix.json', encoding='utf-8'))"

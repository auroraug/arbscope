.PHONY: run dev refresh aggregate scan monitor setup clean

# ── Quick Start ─────────────────────────────
setup:
	python3 -m venv .venv
	.venv/bin/pip install -r requirements.txt
	@echo "✅ Setup complete. Run: source .venv/bin/activate"

# ── Run Application ─────────────────────────
run:
	streamlit run arbscope/app.py

dev:
	streamlit run arbscope/app.py --server.runOnSave true

# ── Data Operations ─────────────────────────
aggregate:
	python3 -m arbscope.collectors.aggregator

refresh:
	python3 -m arbscope.collectors.refresher

import:
	python3 -m arbscope.core.importer

scan:
	python3 -m arbscope.arbitrage.scanner

optimize:
	python3 -m arbscope.arbitrage.optimizer

# ── On-chain Monitor ────────────────────────
monitor:
	python3 -m arbscope.monitor.chain --threshold 100 --price 0.8

monitor-alert:
	python3 -m arbscope.monitor.chain --threshold 100 --price 0.8 --alert

# ── Maintenance ─────────────────────────────
clean:
	find . -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
	find . -name '*.pyc' -delete 2>/dev/null || true

help:
	@echo "╔══════════════════════════════════════════════╗"
	@echo "║           ArbScope — Command Reference      ║"
	@echo "╠══════════════════════════════════════════════╣"
	@echo "║  make setup          Setup virtual env       ║"
	@echo "║  make run            Launch Streamlit UI     ║"
	@echo "║  make dev            Dev mode (auto-reload)  ║"
	@echo "║  make aggregate      Full market crawl       ║"
	@echo "║  make refresh        Quick outcomes update   ║"
	@echo "║  make scan           Scan arb opportunities  ║"
	@echo "║  make optimize       Run arb optimizer       ║"
	@echo "║  make monitor        Start chain monitor     ║"
	@echo "║  make clean          Remove cache files      ║"
	@echo "╚══════════════════════════════════════════════╝"

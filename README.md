<div align="center">

# 🔭 ArbScope

**Cross-platform prediction market arbitrage detection system**

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![Streamlit](https://img.shields.io/badge/Streamlit-FF4B4B?style=for-the-badge&logo=streamlit&logoColor=white)](https://streamlit.io)
[![SQLite](https://img.shields.io/badge/SQLite-003B57?style=for-the-badge&logo=sqlite&logoColor=white)](https://sqlite.org)
[![Redis](https://img.shields.io/badge/Redis-DC382D?style=for-the-badge&logo=redis&logoColor=white)](https://redis.io)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow?style=for-the-badge)](LICENSE)

*Real-time data aggregation, cross-platform event matching, orderbook-depth arbitrage calculation, and on-chain trade monitoring — all in one system.*

</div>

---

## ✨ Features

| Feature | Description |
|---|---|
| 📡 **Multi-platform Crawling** | Concurrent data collection from Polymarket, Opinion, and Limitless |
| 🔗 **Event Matching Engine** | Link identical events across platforms with multi-strategy matching |
| 📊 **Arbitrage Scanner** | Detect YES+NO price inefficiencies below 1.0 across platforms |
| 📈 **Orderbook Optimizer** | Calculate optimal arbitrage quantities using real orderbook depth |
| 🔍 **On-chain Monitor** | Real-time BNB Chain OrderFilled event tracking with push alerts |
| 🖥️ **Management Dashboard** | Streamlit-based UI for data management, mapping, and analysis |

## 🏗️ Architecture

```
                        ┌──────────────────────────────────────┐
                        │     Streamlit Dashboard (app.py)     │
                        └─────────────────┬────────────────────┘
                                          │
              ┌───────────────────────────┼───────────────────────────┐
              ▼                           ▼                           ▼
     ┌────────────────┐         ┌─────────────────┐         ┌────────────────┐
     │   collectors/  │         │      core/      │         │   arbitrage/   │
     │                │         │                 │         │                │
     │  aggregator    │────────▶│   database      │◀────────│   scanner      │
     │  refresher     │         │   importer      │         │   optimizer    │
     └────────────────┘         │   cleaner       │         │   calculator   │
              │                 └────────┬────────┘         │   orderbook    │
              │                          │                  └───────┬────────┘
              ▼                          ▼                          ▼
     ┌────────────────┐         ┌─────────────────┐         ┌────────────────┐
     │  Polymarket    │         │  SQLite (WAL)   │         │  Redis Cache   │
     │  Opinion       │         │  arbscope.db    │         │  (orderbooks)  │
     │  Limitless     │         └─────────────────┘         └────────────────┘
     └────────────────┘
                            ┌─────────────────┐
                            │    monitor/     │──── Polygon/Base
                            │  chain.py       │──── BNB Chain RPC
                            │  alerts.py      │──── Pushover API
                            └─────────────────┘
```

## 📁 Project Structure

```
arbscope/
├── arbscope/                    # Main Python package
│   ├── config.py                # Centralized configuration
│   ├── app.py                   # Streamlit UI entry point
│   ├── scheduler.py             # Background task scheduler
│   │
│   ├── collectors/              # Data collection layer
│   │   ├── aggregator.py        # Full market data crawl (8h cycle)
│   │   └── refresher.py         # Quick outcomes refresh (1min cycle)
│   │
│   ├── core/                    # Database & data processing
│   │   ├── database.py          # SQLite DDL, connections, CRUD
│   │   ├── importer.py          # Data import + event matching
│   │   └── cleaner.py           # Expired data cleanup
│   │
│   ├── arbitrage/               # Arbitrage engine
│   │   ├── scanner.py           # Opportunity detection + orderbook fetch
│   │   ├── optimizer.py         # Auto optimal arb calculation
│   │   ├── calculator.py        # Manual fixed-qty calculation
│   │   ├── orderbook.py         # Orderbook visualization
│   │   └── price_diff.py        # Cross-platform price diff scan
│   │
│   └── monitor/                 # On-chain monitoring
│       ├── chain.py             # BNB Chain OrderFilled monitor
│       └── alerts.py            # Push notification alerts
│
├── data/                        # Runtime data (gitignored)
│   ├── arbscope.db              # SQLite database
│   └── markets/                 # JSON market data cache
│
├── docs/                        # Documentation
│   ├── solution.md              # Arbitrage calculation design
│   ├── strategy.md              # Trading strategy notes
│   └── rules.md                 # Event naming conventions
│
├── logs/                        # Application logs
├── .env.example                 # Environment variable template
├── requirements.txt             # Python dependencies
├── pyproject.toml               # Project metadata
├── Makefile                     # Command shortcuts
└── LICENSE                      # MIT License
```

## 🚀 Quick Start

### Prerequisites

- Python 3.10+
- Redis (for orderbook caching)

### Installation

```bash
# Clone your repository (replace with your actual repo URL after pushing)
git clone https://github.com/your-username/arbscope.git
cd arbscope

# Setup virtual environment & install dependencies
make setup
source .venv/bin/activate

# Configure environment
cp .env.example .env
# Edit .env with your API keys
```

### GitHub Setup (Initial Push)

```bash
# Initialize git if not already done
git init
git add .
git commit -m "Initial commit of ArbScope professional structure"

# Link to your GitHub repository and push
git remote add origin https://github.com/your-username/arbscope.git
git branch -M main
git push -u origin main
```

### Running

```bash
# Launch the full dashboard (includes background scheduler)
make run

# Or run individual components
make aggregate      # Full market data crawl
make refresh        # Quick outcomes update
make scan           # Scan for arbitrage opportunities
make optimize       # Calculate optimal arbitrage
make monitor        # Start on-chain monitoring
```

## ⚙️ Configuration

All configuration is centralized in `arbscope/config.py` and can be overridden via environment variables:

| Variable | Default | Description |
|---|---|---|
| `OPINION_API_KEY` | — | Opinion platform API key |
| `REDIS_URL` | `redis://localhost:6379` | Redis connection URL |
| `REDIS_OB_TTL` | `600` | Orderbook cache TTL (seconds) |
| `INTERVAL_REFRESH` | `60` | Outcomes refresh interval (seconds) |
| `INTERVAL_FULL` | `28800` | Full market crawl interval (seconds) |

## 📐 How Arbitrage Works

In prediction markets, for any outcome: **buying YES + buying NO = $1.00** (guaranteed payout regardless of result).

If Platform A's YES price + Platform B's NO price **< $1.00**, a risk-free profit exists:

```
Example:
  Platform A — YES @ $0.45
  Platform B — NO  @ $0.50
  Total cost:       $0.95
  Guaranteed payout: $1.00
  Profit:            $0.05 (5.3% ROI)
```

ArbScope automates detection of these opportunities across Polymarket, Opinion, and Limitless, then calculates optimal quantities using real orderbook depth.

## 📝 License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.

   The codebase is a prototype for cross-platform prediction market arbitrage with these components:

   Component               │ Files                                        │ Status                                      
   ------------------------+----------------------------------------------+---------------------------------------------
   **Data Crawling**       │ `aggregate.py`,                              │ 3 platforms (Polymarket, Opinion, Limitless)
                           │ `aggregate_predict_markets.py`,              │ - **Working**
                           │ `refresh_outcomes.py`                        │
   **Data Storage**        │ `db/` (SQLite + utilities)                   │ Basic event/market schema - **Working**
   **Event Matching**      │ `utils/matcher.py`, `utils/execute.py`       │ Semantic matching with embeddings -
                           │                                              │ **Partial**
   **Arbitrage Detection** │ `app.py`, `db/scan_price_diffs.py`           │ Basic price diff scanner - **Working**
   **UI Dashboard**        │ `app.py` (Streamlit)                         │ Manual event mapping, arbitrage display -
                           │                                              │ **Working**
   **Automation**          │ `auto_execution.py`                          │ Background scheduler for data refresh -
                           │                                              │ **Working**

   Gaps for Fully Automated Arbitrage System

   1. No Trade Execution - Missing wallet integration, order placement APIs, position management
   2. No Risk Management - No capital allocation, position limits, P&L tracking
   3. Weak Event Matching - Relies heavily on manual mapping via UI; ML matcher exists but not integrated
   4. No Alerting/Notifications - No real-time alerts when arbitrage opportunities appear
   5. No Historical Analytics - No tracking of arbitrage execution history, success rates
   6. Code Duplication - aggregate.py and aggregate_predict_markets.py have duplicate cleaner logic
   7. Flat Structure - Files scattered at root level without clear domain separation

   Proposed Directory Reorganization

     prediction_market_arbitrage/
     ├── src/
     │   ├── __init__.py
     │   ├── crawlers/                    # Data collection layer
     │   │   ├── __init__.py
     │   │   ├── base.py                  # Base crawler class
     │   │   ├── polymarket.py
     │   │   ├── opinion.py
     │   │   ├── limitless.py
     │   │   └── aggregator.py            # Orchestrates all crawlers (from aggregate.py)
     │   │
     │   ├── matching/                    # Event matching layer
     │   │   ├── __init__.py
     │   │   ├── semantic_matcher.py      # ML-based matching (from utils/execute.py)
     │   │   ├── rule_matcher.py          # Rule-based matching
     │   │   └── title_normalizer.py      # Text normalization utilities
     │   │
     │   ├── arbitrage/                   # Arbitrage detection & execution
     │   │   ├── __init__.py
     │   │   ├── scanner.py               # Arbitrage opportunity detector
     │   │   ├── calculator.py            # Profit/cost calculations
     │   │   └── executor.py              # Trade execution (TO BE BUILT)
     │   │
     │   ├── db/                          # Database layer
     │   │   ├── __init__.py
     │   │   ├── models.py                # Schema definitions
     │   │   ├── repository.py            # CRUD operations (from db_utils.py)
     │   │   └── migrations/
     │   │
     │   ├── scheduler/                   # Background jobs
     │   │   ├── __init__.py
     │   │   └── jobs.py                  # (from auto_execution.py)
     │   │
     │   └── api/                         # REST API layer (future)
     │       ├── __init__.py
     │       └── routes.py
     │
     ├── web/                             # Frontend
     │   └── app.py                       # Streamlit dashboard
     │
     ├── data/
     │   ├── markets/                     # Raw & cleaned JSON cache
     │   └── db/
     │       └── prediction.sqlite
     │
     ├── logs/
     ├── tests/
     ├── config/
     │   └── settings.py                  # Centralized config (API keys, thresholds)
     │
     ├── scripts/                         # One-off utility scripts
     │   └── unique.py
     │
     ├── requirements.txt
     └── README.md

   Would you like me to proceed with the reorganization? This will involve:
   1. Creating the new directory structure
   2. Moving and refactoring files into appropriate modules
   3. Updating import paths throughout the codebase
   4. Consolidating duplicate code (cleaners, crawlers)






      New Directory Structure

     prediction_market_arbitrage/
     ├── main.py                    # CLI entry point
     ├── config/
     │   └── settings.py            # Centralized configuration
     ├── src/
     │   ├── crawlers/              # Market data crawlers
     │   │   ├── base.py            # Abstract base + CleanedMarket dataclass
     │   │   ├── polymarket.py
     │   │   ├── opinion.py
     │   │   ├── limitless.py
     │   │   └── aggregator.py      # Orchestrates all crawlers
     │   ├── matching/              # Event matching
     │   │   ├── normalizer.py      # Text normalization
     │   │   ├── rule_matcher.py    # Rule-based matching
     │   │   └── semantic_matcher.py # ML embedding matcher
     │   ├── arbitrage/             # Arbitrage detection
     │   │   ├── scanner.py         # Opportunity scanner
     │   │   └── calculator.py      # Profit calculations
     │   ├── db/                    # Database layer
     │   │   ├── models.py          # Schema definitions
     │   │   └── repository.py      # CRUD operations
     │   ├── scheduler/             # Background jobs
     │   │   └── jobs.py
     │   └── api/                   # Future REST API
     ├── web/
     │   └── app.py                 # Streamlit dashboard
     ├── data/
     │   ├── markets/               # JSON cache
     │   └── db/                    # SQLite database
     ├── scripts/
     │   └── migrate_data.py        # Migration helper
     └── tests/

import time
import threading
import subprocess
import sys
import datetime
import os
from arbscope.core.cleaner import delete_expired_markets

# Locks to ensure thread safety and prevent overlapping executions
outcomes_lock = threading.Lock()
full_refresh_lock = threading.Lock()

def run_script(script_name, module=False, cwd=None):
    """
    Helper to run a python script.
    :param script_name: Name of the script or module.
    :param module: If True, runs as 'python -m script_name'.
    :param cwd: Working directory.
    """
    cmd = [sys.executable]
    if module:
        cmd.append('-m')
    cmd.append(script_name)
    
    # If using -m, script_name should be dot notation (e.g. db.import_cleaned_to_db)
    # If not using -m, it's a file path.
    
    if cwd is None:
        cwd = os.getcwd()
        
    print(f"[{datetime.datetime.now()}] [AutoExec] Starting {script_name}...")
    try:
        # Using subprocess to run the script in a separate process
        result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
        if result.returncode == 0:
            print(f"[{datetime.datetime.now()}] [AutoExec] Finished {script_name}.")
        else:
            print(f"[{datetime.datetime.now()}] [AutoExec] Error in {script_name}: {result.stderr}")
    except Exception as e:
        print(f"[{datetime.datetime.now()}] [AutoExec] Exception running {script_name}: {e}")

def job_refresh_outcomes():
    """
    Job 1: Refresh Outcomes
    Frequency: Every 1 minute
    Steps:
    1. refresh_outcomes.py
    2. db.import_cleaned_to_db
    3. db.delete_expired_markets
    """
    if outcomes_lock.acquire(blocking=False):
        try:
            print(f"[{datetime.datetime.now()}] [AutoExec] Triggering Refresh Outcomes Job")
            run_script('arbscope.collectors.refresher', module=True)
            run_script('arbscope.core.importer', module=True)
            run_script('arbscope.core.cleaner', module=True)
        finally:
            outcomes_lock.release()
    else:
        print(f"[{datetime.datetime.now()}] [AutoExec] Refresh Outcomes Job already running, skipping.")

def job_full_market_refresh():
    """
    Job 2: Full Market Refresh
    Frequency: Every 8 hours
    Steps:
    1. aggregate.py
    2. db.import_cleaned_to_db
    3. db.delete_expired_markets
    """
    if full_refresh_lock.acquire(blocking=False):
        try:
            print(f"[{datetime.datetime.now()}] [AutoExec] Triggering Full Market Refresh Job")
            run_script('arbscope.collectors.aggregator', module=True)
            run_script('arbscope.core.importer', module=True)
            run_script('arbscope.core.cleaner', module=True)
        finally:
            full_refresh_lock.release()
    else:
        print(f"[{datetime.datetime.now()}] [AutoExec] Full Market Refresh Job already running, skipping.")

def scheduler_loop():
    print(f"[{datetime.datetime.now()}] [AutoExec] Scheduler loop started.")
    
    # Initialize timestamps
    # Set to current time so they don't run immediately on startup, or set to 0 to run immediately.
    # Usually "periodic" implies starting the cycle.
    # Let's set them to 0 so they run shortly after startup (first check).
    last_outcomes_run = 0
    last_full_run = 0
    
    # Intervals in seconds
    INTERVAL_OUTCOMES = 60         # 1 minute
    INTERVAL_FULL = 8 * 60 * 60    # 8 hours

    while True:
        now = time.time()
        
        # Check Task 1
        if now - last_outcomes_run > INTERVAL_OUTCOMES:
            # Run in a separate thread so the scheduler loop doesn't block?
            # Or run sequentially in the scheduler thread?
            # Since these are subprocess calls that wait, running in separate threads is better 
            # so one long job doesn't delay the check for the other (though unlikely to overlap much with these intervals).
            threading.Thread(target=job_refresh_outcomes).start()
            last_outcomes_run = now
            
        # Check Task 2
        if now - last_full_run > INTERVAL_FULL:
            threading.Thread(target=job_full_market_refresh).start()
            last_full_run = now
            
        time.sleep(10) # Check every 10 seconds

_scheduler_thread = None

def start_scheduler():
    global _scheduler_thread
    if _scheduler_thread is None or not _scheduler_thread.is_alive():
        _scheduler_thread = threading.Thread(target=scheduler_loop, daemon=True)
        _scheduler_thread.start()

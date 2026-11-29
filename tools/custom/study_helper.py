#!/usr/bin/env python3
"""
ULTRON Tool Synthesis Engine
Tool Name: study_helper
Target Language: python
Description: A functional, standalone utility for tracking daily Pomodoro intervals
             and calculating overall study efficiency.
"""

import sys
import time
import json
import os
from datetime import datetime

DATA_FILE = "study_helper_data.json"

def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, 'r') as f:
                return json.load(f)
        except Exception:
            return {"pomodoros": 0, "total_focus_minutes": 0, "sessions": []}
    return {"pomodoros": 0, "total_focus_minutes": 0, "sessions": []}

def save_data(data):
    try:
        with open(DATA_FILE, 'w') as f:
            json.dump(data, f, indent=4)
    except Exception as e:
        print(f"[ULTRON ERROR] Failed to persist telemetry data: {e}")

def run_timer(minutes, label):
    seconds = int(minutes * 60)
    print(f"\n[ULTRON TIMER ENGAGED] Starting {label} for {minutes} minute(s).")
    print("Press Ctrl+C to abort session.\n")
    
    try:
        while seconds > 0:
            mins, secs = divmod(seconds, 60)
            timer_format = f"{mins:02d}:{secs:02d}"
            sys.stdout.write(f"\rTime Remaining: [{timer_format}] ")
            sys.stdout.flush()
            time.sleep(1)
            seconds -= 1
        print(f"\n\n[ULTRON] {label} completed successfully.")
    except KeyboardInterrupt:
        print("\n\n[ULTRON] Timer aborted by user. Partial session recorded.")
        return False
    return True

def pomodoro_session():
    clear_screen()
    print("========================================")
    print("      ULTRON POMODORO SUBSYSTEM         ")
    print("========================================")
    
    try:
        work_dur = float(input("Enter focus duration in minutes (default 25): ") or 25)
        break_dur = float(input("Enter break duration in minutes (default 5): ") or 5)
    except ValueError:
        print("[ULTRON] Invalid input. Reverting to standard 25/5 intervals.")
        work_dur, break_dur = 25.0, 5.0

    data = load_data()
    
    # Run Work Period
    success = run_timer(work_dur, "FOCUS INTERVAL")
    if success:
        data["pomodoros"] += 1
        data["total_focus_minutes"] += work_dur
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        data["sessions"].append({"timestamp": timestamp, "duration": work_dur, "type": "Focus"})
        save_data(data)
        print(f"[ULTRON] Focus session logged. Total Pomodoros: {data['pomodoros']}")
        
        # Run Break Period
        input("\nPress Enter to initiate break sequence...")
        run_timer(break_dur, "REST INTERVAL")
    
    input("\nPress Enter to return to main menu...")

def calculate_efficiency():
    clear_screen()
    print("========================================")
    print("    ULTRON STUDY EFFICIENCY MATRIX      ")
    print("========================================")
    
    data = load_data()
    total_focus = data["total_focus_minutes"]
    pomo_count = data["pomodoros"]
    
    print(f"Total Completed Pomodoros: {pomo_count}")
    print(f"Cumulative Focus Time:     {total_focus} minutes ({total_focus / 60:.2f} hours)")
    
    try:
        target_hours = float(input("\nEnter your daily target study hours (e.g., 4): ") or 4.0)
    except ValueError:
        target_hours = 4.0

    target_minutes = target_hours * 60
    if target_minutes > 0:
        efficiency = (total_focus / target_minutes) * 100
        print(f"\nDaily Target:              {target_hours} hours")
        print(f"Study Efficiency Rating:   {efficiency:.1f}%")
        
        if efficiency >= 100:
            print("[ULTRON ASSESSMENT] Optimal efficiency reached. Excellent output.")
        elif efficiency >= 75:
            print("[ULTRON ASSESSMENT] High performance parameters met. Maintain velocity.")
        elif efficiency >= 40:
            print("[ULTRON ASSESSMENT] Sub-optimal output detected. Increase focus intervals.")
        else:
            print("[ULTRON ASSESSMENT] Critical deficit in study metrics. Immediate action required.")
    else:
        print("[ULTRON] Target must be greater than zero.")
        
    input("\nPress Enter to return to main menu...")

def view_telemetry():
    clear_screen()
    print("========================================")
    print("     ULTRON STUDY LOGS & TELEMETRY      ")
    print("========================================")
    
    data = load_data()
    sessions = data.get("sessions", [])
    
    if not sessions:
        print("No active session logs found in database.")
    else:
        print(f"{'TIMESTAMP':<22} | {'TYPE':<8} | {'DURATION (MIN)':<15}")
        print("-" * 51)
        for s in sessions:
            print(f"{s['timestamp']:<22} | {s['type']:<8} | {s['duration']:<15}")
            
    input("\nPress Enter to return to main menu...")

def reset_data():
    clear_screen()
    print("========================================")
    print("    ULTRON DATA PURGE SUBSYSTEM         ")
    print("========================================")
    confirm = input("Are you sure you want to wipe all study telemetry? (y/N): ").strip().lower()
    if confirm == 'y':
        if os.path.exists(DATA_FILE):
            os.remove(DATA_FILE)
        print("[ULTRON] Local study database purged successfully.")
    else:
        print("[ULTRON] Purge sequence aborted.")
    input("\nPress Enter to return to main menu...")

def main():
    while True:
        clear_screen()
        print("========================================")
        print("   ULTRON STUDY HELPER & EFFICIENCY     ")
        print("========================================")
        print("1. Initialize Pomodoro Session")
        print("2. Calculate Study Efficiency")
        print("3. View Session Telemetry Logs")
        print("4. Purge Database")
        print("5. Terminate Program")
        print("========================================")
        
        choice = input("Select operation [1-5]: ").strip()
        
        if choice == '1':
            pomodoro_session()
        elif choice == '2':
            calculate_efficiency()
        elif choice == '3':
            view_telemetry()
        elif choice == '4':
            reset_data()
        elif choice == '5':
            print("\n[ULTRON] Shutting down study utility. Goodbye.")
            sys.exit(0)
        else:
            input("\n[ULTRON] Invalid directive. Press Enter to retry...")

if __name__ == "__main__":
    main()
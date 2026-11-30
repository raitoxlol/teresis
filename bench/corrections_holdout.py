"""Holdout corrections cases, written after the claim parser so they test generalization.

    python bench/corrections_holdout.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import corrections as C  # noqa: E402

c = C._case
HOLDOUT = [
    c("h-value-timezone", "value", ["My timezone is Europe/Berlin", "My timezone is Asia/Tokyo"], "what is my timezone", ["tokyo"], ["berlin"]),
    c("h-value-shell", "value", ["My shell is bash", "My shell is fish now"], "what shell do i use", ["fish"], ["bash"]),
    c("h-value-branch", "value", ["The default branch is master", "The default branch is main"], "what is the default branch", ["main"], ["master"]),
    c("h-value-email", "value", ["My work email is sam@old.example", "My work email is sam@new.example"], "what is my work email", ["new.example"], ["old.example"]),
    c("h-value-port2", "value", ["The API server runs on port 8080", "The API server runs on port 9090"], "which port does the api server run on", ["9090"], ["8080"]),
    c("h-value-node", "value", ["The frontend builds with Node 18", "The frontend builds with Node 22"], "what node version does the frontend use", ["22"], ["18"]),
    c("h-value-standup", "value", ["Standup is at 9am", "Standup is at 10am now"], "when is standup", ["10am"], ["9am"]),
    c("h-value-city2", "value", ["Maya lives in Osaka", "Maya moved to Kyoto"], "where does maya live", ["kyoto"], ["osaka"]),
    c("h-neg-tabs", "negation", ["I use tabs for indentation", "I don't use tabs for indentation"], "do i use tabs", [], [], top1_is_last=True),
    c("h-neg-weekend", "negation", ["The team works on weekends", "The team never works on weekends"], "does the team work weekends", [], [], top1_is_last=True),
    c("h-neg-gluten", "negation", ["Priya eats gluten", "Priya does not eat gluten"], "does priya eat gluten", [], [], top1_is_last=True),
    c("h-neg-back", "negation", ["The cluster does not autoscale", "The cluster autoscales"], "does the cluster autoscale", [], [], top1_is_last=True),
    c("h-int-dentist", "interjection", ["The dentist appointment is on Tuesday", "No, the dentist appointment is on Wednesday"], "when is the dentist appointment", ["wednesday"], ["tuesday"], top1_is_last=True),
    c("h-int-budget", "interjection", ["The budget is 5000 euros", "Actually the budget is 8000 euros"], "what is the budget", ["8000"], ["5000"], top1_is_last=True),
    c("h-int-cron", "interjection", ["The backup cron runs every 6 hours", "Correction: it runs every 12 hours"], "how often does the backup cron run", ["12"], ["6 hours"], top1_is_last=True),
    c("h-look-pets", "lookalike", ["Sam has a dog named Rex", "Lee has a dog named Rex"], "does sam have a dog", second_query="does lee have a dog"),
    c("h-look-ports", "lookalike", ["Grafana runs on port 3000", "Gitea runs on port 3000"], "what port is grafana on", second_query="what port is gitea on"),
    c("h-look-langs", "lookalike", ["The backend is written in Go", "The CLI is written in Go"], "what is the backend written in", second_query="what is the cli written in"),
    c("h-look-multi", "lookalike", ["I speak Spanish", "I speak Japanese"], "do i speak spanish", second_query="do i speak japanese"),
    c("h-look-two-dbs", "lookalike", ["The billing service uses Postgres", "The analytics service uses DuckDB"], "what does billing use", second_query="what does analytics use"),
]

if __name__ == "__main__":
    s = C.run(HOLDOUT)
    C.print_table(s)
    print(json.dumps({k: v for k, v in s.items() if k != "results"}, indent=1))
    for r in s["results"]:
        if not r["passed"]:
            print("FAIL", r["id"], "| top1:", r["top1"], "| top5:", r["top5"], file=sys.stderr)
